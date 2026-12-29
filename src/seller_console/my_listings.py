"""내 상품 · 마켓 현황 · 등록 이력이 같이 읽는 **등록 목록** 한 자리.

원천은 실제 등록 기록이다: 수집 상품의 `extra.uploaded[]`(마켓 상태는 `review`) + 쿠팡 등록 대장(`market_registrations`).
옛 시트(`catalog`)는 자료가 있을 때만 「옛 기록」으로 보탠다 — 마켓에서 확인한 값이 아니라 건수에는 넣지 않는다.

마켓에 묻는 건 사람이 「상태 확인」을 눌렀을 때만(`check_rows`). 확인에 성공한 값만 저장하고, 실패하면
예전 값과 예전 확인 시각을 그대로 둔다.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from . import listing_status as LS
from .attention import _ts, kst

logger = logging.getLogger(__name__)

#: 화면 탭 순서 — (코드, 이름, 뱃지 색)
BUCKETS = (("sale", "판매중", "on"), ("wait", "승인대기", "muted"), ("rejected", "반려", "danger"),
           ("soldout", "품절", "off"), ("stopped", "판매중지", "muted"), ("unchecked", "확인 전", "muted"))
BUCKET_NAMES = {k: n for k, n, _t in BUCKETS}
_TONE = {k: t for k, _n, t in BUCKETS}
#: 예전 주소(`?state=active` 등)로 들어와도 같은 뜻으로 거른다
STATE_ALIAS = {"active": "sale", "out_of_stock": "soldout", "error": "rejected", "suspended": "stopped"}
_SHEET_WORD = {"active": "활성", "out_of_stock": "품절", "error": "오류", "price_anomaly": "가격 이상", "suspended": "정지"}
#: 지금 상태를 물어볼 수 있는 마켓(`listing_status.query`가 실제로 조회하는 곳)
_CHECKABLE = ("coupang", "smartstore")

#: 한 번에 묻는 개수 — 병렬 8 · 마켓당 12초 상한이라 한 요청이 길어지지 않는다(나머지는 화면이 이어서 부른다)
CHECK_BATCH = 8


def _int(v) -> int:
    try:
        return int(float(v or 0))
    except (TypeError, ValueError):
        return 0


def bucket_of(market: str, review: dict) -> str:
    """마지막으로 확인한 상태 → 탭. 확인한 적 없으면 `unchecked`(승인대기로 짐작하지 않는다)."""
    st = str((review or {}).get("state") or "")
    raw = str((review or {}).get("status_raw") or "").upper()
    if str(market).startswith("smartstore"):
        if raw == "OUTOFSTOCK":
            return "soldout"
        if raw in ("SUSPENSION", "CLOSE", "DELETE"):
            return "stopped"
    return {"approved": "sale", "rejected": "rejected", "deleted": "stopped", "pending": "wait", "saved": "wait"}.get(st, "unchecked")


def store_of(market: str, shared: bool) -> str:
    """등록 기록의 마켓 코드 → 화면의 스토어 코드. 공개 가입자는 계정 구분 없이 마켓 하나."""
    m = str(market or "")
    return (LS.slot_of(m) or m) if shared else m.split(":")[0]


def store_name(store: str, shared: bool) -> str:
    """「쿠팡 고가네」·「스마트스토어 셰고가」 — 오너 스토어 이름은 공유 사용자에게만."""
    base, _, acct = str(store or "").partition(":")
    market = "자사몰" if base == "woocommerce" else (LS.BADGE_NAMES.get(base) or base)
    return f"{market} {LS.BADGE_NAMES.get(store) or acct}" if shared and acct else market


def _row(rec: dict, *, item_id: str, title: str, thumb: str, shared: bool, origin: str) -> Dict:
    m, rv = rec["market"], rec.get("review") or {}
    base = m.split(":")[0]
    b = bucket_of(m, rv)
    db = LS.db_row(rec)
    checked = str(rv.get("checked_at") or "")
    return {"key": f"{origin}|{item_id}|{m}|{rec['product_id']}", "origin": origin, "item_id": item_id, "title": title, "thumb": thumb,
            "market": m, "base": base, "store": store_of(m, shared), "store_name": store_name(store_of(m, shared), shared),
            "product_id": rec["product_id"], "product_no": rec.get("shown_no") or rec["product_id"],
            "price": _int(rv.get("price")) or _int((rec.get("sent") or {}).get("sale_price")) or _int((rec.get("price") or {}).get("sell_krw")),
            "bucket": b, "tone": _TONE[b],
            "word": (LS.state_word(m, rv.get("state"), rv.get("status_raw")) if rv.get("state") else "") or
                    ("확인 전" if base in _CHECKABLE else "등록됨"),
            "comment": str(rv.get("comment") or ""),
            "reason": LS.reject_summary(rv.get("comment") or "") if b == "rejected" else "",
            "at": rec.get("at") or "", "at_kst": kst(rec.get("at")), "checked_at": checked, "checked_kst": kst(checked),
            "link": db["link"], "manage_url": db["manage_url"], "manage_label": db["manage_label"],
            "can_check": base in _CHECKABLE and bool(rec["product_id"]) and (shared or not rec.get("account"))}


def _thumb(r: dict) -> str:
    ex = r.get("extra") or {}
    for k in ("images_stored", "images"):
        v = ex.get(k)
        v = v[0] if isinstance(v, list) and v else None
        v = (v.get("url") or v.get("stored") or "") if isinstance(v, dict) else v
        if isinstance(v, str) and v.startswith("http"):
            return v
    return str(r.get("image_url") or "")


def _title(r: dict) -> str:
    from src.collectors.ko_polish import unbrace_title
    t = str((r.get("extra") or {}).get("title_ko") or r.get("title") or "").strip()
    return unbrace_title(t).strip() or t or "(제목 없음)"


def _ledger_review(r: dict) -> dict:
    """대장 상태 → `review` 모양. 사유가 「임시저장」인 반려는 반려가 아니다(`ops_snapshot._reject_words`와 같은 판정)."""
    from src.db.market_registrations_pg import _held
    st = str(r.get("status") or "")
    state = {"approved": "approved", "selling": "approved", "saved": "saved", "deleted": "deleted",
             "brand_fix": "rejected", "doc_required": "rejected", "rejected": "rejected"}.get(st, "")
    if _held(r):
        state = "saved"
    at = r.get("checked_at")
    if not state and at and st == "submitted":
        state = "pending"
    return {"state": state, "comment": str(r.get("reject_comment") or "") if state == "rejected" else "",
            "checked_at": at.isoformat() if hasattr(at, "isoformat") else str(at or "")}


def _ledger_rows(seller_ids, shared: bool, seen: set) -> List[Dict]:
    from src.db import market_registrations_pg as ledger
    out = []
    from .market_credentials import seller_shared_reason
    owners = set(seller_ids or ())
    allowed = {}
    for r in ledger.list_rows(owners=None if shared else sorted(owners)):
        # 공유 계정은 서버와 가족 등록분만 함께 본다. 공개 가입자 행은 제외한다.
        owner = str(r.get("owner_seller_id") or "")
        if owner not in owners:
            if owner not in allowed:
                allowed[owner] = shared and bool(seller_shared_reason(owner))
            if not allowed[owner]:
                continue
        if (r["marketplace"], str(r["product_id"])) in seen:
            continue
        m = f"{r['marketplace']}:{r['account']}" if r.get("account") else r["marketplace"]
        created = r.get("created_at")
        recs = LS.records({"uploaded": [{"market": m, "product_id": r["product_id"], "review": _ledger_review(r),
                                         "at": created.isoformat() if hasattr(created, "isoformat") else str(created or "")}]})
        row = _row(recs[0], item_id="", title=r.get("title") or r["product_id"], thumb="", shared=shared, origin="ledger")
        row["group"] = "ledger:" + (r.get("vendor_sku") or r["product_id"])
        out.append(row)
    return out


_SHEET_TTL = 300
_sheet = {"fn": None, "at": 0.0, "items": []}


def sheet_items() -> list:
    """옛 시트의 마켓 줄(수집만 한 줄 제외). 5분 기억 — 목록을 이어 부를 때마다 시트를 다시 읽지 않는다."""
    from .market_status_sheets import MarketStatusSheetsAdapter
    fn = MarketStatusSheetsAdapter.fetch_all                      # 읽는 함수가 바뀌면(시험의 가짜) 기억을 쓰지 않는다
    if _sheet["fn"] is fn and time.monotonic() - _sheet["at"] < _SHEET_TTL:
        return _sheet["items"]
    res = MarketStatusSheetsAdapter().fetch_all()
    items = [] if getattr(res, "source", "") == "mock" else [i for i in res.items if (i.marketplace or "") not in ("", "collected")]
    _sheet.update(fn=fn, at=time.monotonic(), items=items)
    return items


def _sheet_rows(shared: bool, seen: set) -> List[Dict]:
    from .views import _market_price_display, _marketplace_label, _marketplace_meta, _select_localized_field
    out = []
    for i in sheet_items():
        pid = str(i.product_id or "")
        if (i.marketplace, pid) in seen:
            continue
        meta = _marketplace_meta(i.marketplace)
        title, _fb = _select_localized_field(i, str(meta.get("locale") or "ko-KR"), "title")
        market = {"11st": "elevenst", "kohganemultishop": "woocommerce"}.get(i.marketplace, i.marketplace)
        out.append({"key": f"sheet||{market}|{pid}", "group": f"sheet:{market}:{pid}", "origin": "sheet", "item_id": "",
                    "title": title or i.title or "(제목 없음)", "thumb": "", "market": market, "base": market,
                    "store": market, "store_name": _marketplace_label(i.marketplace), "product_id": pid, "product_no": pid,
                    "price": _int(i.price_krw), "price_text": _market_price_display(i, str(meta.get("currency") or "KRW"))[0],
                    "sku": i.sku, "is_localization_fallback": _fb, "sheet_state": i.state,
                    "bucket": "unchecked", "tone": "muted", "word": "옛 기록 · " + _SHEET_WORD.get(i.state, "상태 모름"),
                    "comment": i.error_message or "", "reason": "", "at": "", "at_kst": "", "checked_at": "", "checked_kst": "",
                    "link": "", "manage_url": "", "manage_label": "", "can_check": False})
    return out


def load(seller_ids, *, shared: bool, sheet: bool = True) -> List[Dict]:
    """등록 한 건 = 한 줄(최근 등록 먼저 · 옛 시트 줄은 맨 뒤). 등록 기록을 못 읽으면 예외를 올린다(빈 목록으로 숨기지 않는다)."""
    from . import collect_history_store as store
    rows: List[Dict] = []
    for r in store.registered_rows(seller_ids=seller_ids):
        title, thumb = _title(r), _thumb(r)
        for rec in LS.records(r.get("extra") or {}):
            row = _row(rec, item_id=str(r["id"]), title=title, thumb=thumb, shared=shared, origin="record")
            row["group"] = "item:" + str(r["id"])
            rows.append(row)
    seen = {(r["base"], str(r["product_id"])) for r in rows if r["product_id"]}
    rows += _ledger_rows(seller_ids, shared, seen)
    rows.sort(key=lambda r: (_ts(r["at"]) or datetime.min.replace(tzinfo=timezone.utc), r["key"]), reverse=True)
    if sheet:
        try:
            rows += _sheet_rows(shared, {(r["base"], str(r["product_id"])) for r in rows if r["product_id"]})
        except Exception as exc:                                 # noqa: BLE001 — 옛 시트는 보탬이라 목록을 막지 않는다
            logger.warning("[내 상품] 옛 시트 읽기 실패: %s", exc)
    from .views import _marketplace_meta
    for r in rows:
        meta = _marketplace_meta({"elevenst": "11st"}.get(r["base"], r["base"]))
        r.update(country=meta.get("country"), currency=meta.get("currency"), region=meta.get("region"),
                 is_ready=meta.get("is_ready", True), marketplace=r["store"], marketplace_label=r["store_name"],
                 state=r["bucket"], last_synced_at=r["checked_kst"], error_message=r["comment"],
                 price_display=r.get("price_text") or (f"{r['price']:,}원" if r["price"] else "확인 전"))
        if not shared and ":" in r["market"]:
            r["can_check"] = False
    return rows


def failures(seller_ids, *, shared: bool) -> List[Dict]:
    """등록 실패 기록(`extra.upload_fails`) — 등록 이력에만 보인다."""
    from . import collect_history_store as store
    out = []
    for r in store.registered_rows(seller_ids=seller_ids):
        for f in (r.get("extra") or {}).get("upload_fails") or []:
            if not isinstance(f, dict) or not f.get("market"):
                continue
            s = store_of(f["market"], shared)
            out.append({"origin": "fail", "item_id": str(r["id"]), "title": _title(r), "thumb": _thumb(r), "market": f["market"],
                        "store": s, "store_name": store_name(s, shared), "product_no": "", "price": 0, "bucket": "failed", "tone": "danger",
                        "word": "등록 실패", "reason": str(f.get("reason") or "이유가 기록되지 않았어요"), "comment": "",
                        "at": str(f.get("at") or ""), "at_kst": kst(f.get("at")), "checked_kst": "", "link": "", "manage_url": "",
                        "manage_label": "", "can_check": False})
    return out


def note_failures(item_id, results, seller_ids) -> None:
    """마켓이 거절한 등록 시도를 상품 기록에 남긴다(최근 10건) — 등록 이력의 「등록 실패」 재료."""
    # 「준비됨 · 아직 등록 안 됨」은 마켓이 거절한 것이 아니다 — 등록 실패로 적지 않는다. 자동 등록이 안 되는 마켓은
    # 준비가 보류돼도 마켓에 아무것도 보내지 않았다(그 사유는 그 마켓 화면이 바로 보인다) — 스토어 줄을 만들지 않는다.
    from src.markets import registry as _reg
    bad = [r for r in results or [] if isinstance(r, dict) and r.get("market") and not r.get("success")
           and not r.get("prepared") and _reg.hand_market(str(r["market"])) is None]
    for r in results or []:
        if isinstance(r, dict) and r.get("success") and r.get("market"):
            bad.extend({"market": r["market"], "message": label} for label in r.get("split_failures") or [])
    if not (item_id and bad):
        return
    now = datetime.now(timezone.utc).isoformat()
    new = [{"market": str(r["market"]), "at": now,
            "reason": str(r.get("message") or r.get("error") or r.get("error_message") or "")[:300]} for r in bad]
    from . import collect_history_store as store

    def _apply(ex):
        old = ex.get("upload_fails") if isinstance(ex.get("upload_fails"), list) else []
        ex["upload_fails"] = (new + old)[:10]
    store.merge_extra(str(item_id), _apply, seller_ids=seller_ids)


# ── 자동 등록이 안 되는 마켓: 준비 · 직접 등록 ─────────────────────────────────────────────────────
#   `extra.prepared[]`(준비)와 `extra.hand_listed[]`(셀러가 적은 상품번호)는 등록 기록(`uploaded`)과 **다른 칸**이다.
#   `uploaded`를 읽는 화면(수집 목록 칩 · 홈 「등록 완료」 · 마켓 현황 건수 · 등록 이력 · 내 상품 · 상태 조회)은 이 둘을 보지 않는다 —
#   마켓이 확인해 준 적 없는 번호가 「등록됨」으로 읽히는 길이 없다. 그 마켓 화면만 「직접 등록」이라고 보인다.
PRODUCT_NO_MAX = 64
#: 셀러가 마켓 화면에 직접 올리고 상품번호를 적은 기록의 낱말 — API로 올린 「등록됨」과 다른 말.
BY_HAND_WORD = "직접 등록"
PREPARED_KEY = "prepared"
HAND_LISTED_KEY = "hand_listed"


def clean_product_no(value) -> str:
    """셀러가 적은 마켓 상품번호 — 글자·숫자·`-_.`만, 64자까지. 맞지 않으면 빈 글자(저장하지 않는다)."""
    import re
    s = str(value or "").strip()
    return s if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._\-]{0,%d}" % (PRODUCT_NO_MAX - 1), s) else ""


def _dict_rows(ex: dict, key: str) -> List[Dict]:
    return [p for p in (ex.get(key) if isinstance(ex.get(key), list) else []) if isinstance(p, dict) and p.get("market")]


def _clean_options(options) -> List[Dict]:
    """옵션별 판매가 — `[{label, sell_krw}]`. 이름과 양수 판매가가 둘 다 있는 줄만."""
    out = []
    for o in options if isinstance(options, list) else []:
        if isinstance(o, dict) and str(o.get("label") or "").strip() and _int(o.get("sell_krw")) > 0:
            out.append({"label": str(o["label"]).strip()[:120], "sell_krw": _int(o["sell_krw"])})
    return out


def note_prepared(item_id, results, seller_ids) -> int:
    """「준비됨」 결과를 상품 기록 `prepared[]`에 남긴다(마켓당 한 줄 · 다시 준비하면 시각·가격만 새로). 적은 줄 수.
    옵션마다 판매가가 다른 상품은 옵션별 판매가(`options`)를 함께 남긴다 — 판매가 한 값만 남기지 않는다."""
    rows = [r for r in results or [] if isinstance(r, dict) and r.get("market") and r.get("prepared")
            and not r.get("success")]
    if not (item_id and rows):
        return 0
    now = datetime.now(timezone.utc).isoformat()
    from . import collect_history_store as store

    def _apply(ex):
        old = _dict_rows(ex, PREPARED_KEY)
        for r in rows:
            code = str(r["market"]).strip().lower()
            old = [p for p in old if p.get("market") != code]
            price = r.get("price") if isinstance(r.get("price"), dict) else {}
            old.append({"market": code, "at": now, "price": {"sell_krw": price.get("sell_krw")},
                        "options": _clean_options(price.get("options"))})
        ex[PREPARED_KEY] = old
    return len(rows) if store.merge_extra(str(item_id), _apply, seller_ids=seller_ids) else 0


def mark_listed_by_hand(item_id, market: str, product_no: str, seller_ids) -> str:
    """준비된 줄을 「직접 등록」(`hand_listed[]`)으로 옮긴다 → "" 성공 · 그 밖은 까닭 코드(`bad_no` · `not_prepared` · `save_failed`).
    준비된 줄이 있을 때만 받는다(판매가 관문을 지난 상품만). 마켓에 묻지 않는다 — 셀러가 적은 번호 그대로 「직접 등록」이라 적는다.
    등록 기록(`uploaded`)에는 넣지 않는다."""
    no = clean_product_no(product_no)
    if not no:
        return "bad_no"
    from . import collect_history_store as store
    state = {"why": "not_prepared"}

    def _apply(ex):
        prep = _dict_rows(ex, PREPARED_KEY)
        hit = next((p for p in prep if p.get("market") == market), None)
        if hit is None:
            return
        ex[PREPARED_KEY] = [p for p in prep if p is not hit]
        done = [u for u in _dict_rows(ex, HAND_LISTED_KEY) if u.get("market") != market]
        done.append({"market": market, "product_no": no, "at": datetime.now(timezone.utc).isoformat(),
                     "prepared_at": str(hit.get("at") or ""),
                     "price": hit.get("price") if isinstance(hit.get("price"), dict) else {},
                     "options": _clean_options(hit.get("options"))})
        ex[HAND_LISTED_KEY] = done
        state["why"] = ""
    if not store.merge_extra(str(item_id), _apply, seller_ids=seller_ids):
        return "save_failed" if not state["why"] else state["why"]
    return state["why"]


def change_hand_no(item_id, market: str, product_no: str, seller_ids) -> str:
    """「직접 등록」 줄의 상품번호를 고친다 → "" 성공 · `bad_no` · `not_listed` · `save_failed`."""
    no = clean_product_no(product_no)
    if not no:
        return "bad_no"
    from . import collect_history_store as store
    state = {"why": "not_listed"}

    def _apply(ex):
        for u in _dict_rows(ex, HAND_LISTED_KEY):
            if u.get("market") == market:
                u["product_no"] = no
                u["changed_at"] = datetime.now(timezone.utc).isoformat()
                state["why"] = ""
    if not store.merge_extra(str(item_id), _apply, seller_ids=seller_ids):
        return "save_failed" if not state["why"] else state["why"]
    return state["why"]


def remove_hand_row(item_id, market: str, kind: str, seller_ids) -> str:
    """준비 줄(`kind="prepared"`)이나 「직접 등록」 줄(`kind="listed"`)을 뺀다 → "" 성공 · `not_found` · `save_failed`.
    우리 기록만 지운다 — 마켓에 올린 상품은 그대로다(마켓에 아무것도 보내지 않는다)."""
    key = {"prepared": PREPARED_KEY, "listed": HAND_LISTED_KEY}.get(kind)
    if key is None:
        return "not_found"
    from . import collect_history_store as store
    state = {"why": "not_found"}

    def _apply(ex):
        rows = _dict_rows(ex, key)
        keep = [p for p in rows if p.get("market") != market]
        if len(keep) != len(rows):
            ex[key] = keep
            state["why"] = ""
    if not store.merge_extra(str(item_id), _apply, seller_ids=seller_ids):
        return "save_failed" if not state["why"] else state["why"]
    return state["why"]


def _hand_price(p: dict) -> Dict:
    options = _clean_options(p.get("options"))
    prices = [o["sell_krw"] for o in options]
    return {"price": _int((p.get("price") or {}).get("sell_krw")) if isinstance(p.get("price"), dict) else 0,
            "options": options, "price_min": min(prices) if prices else 0, "price_max": max(prices) if prices else 0}


def hand_rows(seller_ids, market: str) -> Dict[str, List[Dict]]:
    """자동 등록 불가 마켓 한 곳의 줄 — `{"prepared": [...], "listed": [...]}`(최근 먼저). 건수 집계에는 쓰지 않는다."""
    from . import collect_history_store as store
    out: Dict[str, List[Dict]] = {"prepared": [], "listed": []}
    for r in store.registered_rows(seller_ids=seller_ids):
        ex = r.get("extra") or {}
        title, thumb = _title(r), _thumb(r)
        for p in _dict_rows(ex, PREPARED_KEY):
            if p.get("market") == market:
                out["prepared"].append({"item_id": str(r["id"]), "title": title, "thumb": thumb, "at": str(p.get("at") or ""),
                                        "at_kst": kst(p.get("at")), **_hand_price(p)})
        for u in _dict_rows(ex, HAND_LISTED_KEY):
            if u.get("market") == market:
                out["listed"].append({"item_id": str(r["id"]), "title": title, "thumb": thumb, "at": str(u.get("at") or ""),
                                      "at_kst": kst(u.get("at")), "product_no": str(u.get("product_no") or ""),
                                      "prepared_at": str(u.get("prepared_at") or ""), "prepared_kst": kst(u.get("prepared_at")),
                                      **_hand_price(u)})
    for rows in out.values():
        rows.sort(key=lambda x: x["at"], reverse=True)
    return out


# ── 거르기 · 묶기 · 세기 ────────────────────────────────────────────────────────────────────────────
def norm_state(v) -> str:
    v = STATE_ALIAS.get(str(v or "").strip(), str(v or "").strip())
    return v if v in BUCKET_NAMES or v == "failed" else ""


def pick(rows: List[Dict], *, store: str = "", state: str = "", q: str = "", days: int = 0) -> List[Dict]:
    q = str(q or "").strip().lower()
    cut = datetime.now(timezone.utc) - timedelta(days=days) if days else None

    def _ok(r):
        if store and store not in (r["store"], r["market"].split(":")[0]):   # 「쿠팡」만 고르면 쿠팡 계정 전부
            return False
        if state and r["bucket"] != state:
            return False
        if q and q not in str(r.get("sku") or "").lower() and q not in r["title"].lower() and q not in str(r["product_no"]).lower() and q not in str(r.get("product_id") or "").lower():
            return False
        if cut:
            d = _ts(r["at"])
            if not d or d < cut:
                return False
        return True
    return [r for r in rows if _ok(r)]


def tabs(rows: List[Dict]) -> List[Dict]:
    """상태 탭 — 전체 + 상태별 건수."""
    n: Dict[str, int] = {}
    for r in rows:
        n[r["bucket"]] = n.get(r["bucket"], 0) + 1
    return [{"code": "", "name": "전체", "n": len(rows)}] + [{"code": k, "name": v, "n": n.get(k, 0)} for k, v, _t in BUCKETS]


def products(rows: List[Dict]) -> List[Dict]:
    """상품 한 개 = 한 줄(스토어마다 칩). 순서는 들어온 줄 순서."""
    by: Dict[str, Dict] = {}
    for r in rows:
        p = by.setdefault(r["group"], {"group": r["group"], "item_id": r["item_id"], "title": r["title"], "thumb": r["thumb"],
                                       "at": r["at"], "listings": []})
        p["listings"].append(r)
    for p in by.values():
        ls = p["listings"]
        prices = sorted({r["price"] for r in ls if r["price"]})
        p["price_min"], p["price_max"] = (prices[0], prices[-1]) if prices else (0, 0)
        p["price_text"] = next((r["price_text"] for r in ls if r.get("price_text")), "")
        last = max((r["checked_at"] for r in ls), default="")
        p["checked_at"], p["checked_kst"] = last, kst(last)
        p["at_kst"] = kst(p["at"])
        p["can_check"] = any(r["can_check"] for r in ls)
        p["keys"] = [r["key"] for r in ls if r["can_check"]]
        p["sheet"] = all(r["origin"] == "sheet" for r in ls)
    return list(by.values())


def stores(rows: List[Dict], *, shared: bool, seller_id: str = "") -> List[Dict]:
    """스토어별 현황 — 등록 기록이 있거나 키가 연결된 스토어만. 옛 시트 줄은 세지 않는다."""
    acc: Dict[str, Dict] = {}

    def _slot(code, connected=None):
        return acc.setdefault(code, {"store": code, "base": code.split(":")[0], "name": store_name(code, shared),
                                     "connected": connected, "total": 0, "checked_at": "", "n": {k: 0 for k in BUCKET_NAMES}})
    if shared:
        conn = {}
        try:
            from src.pipeline.ops_snapshot import account_tiles
            conn = {f"{t['market']}:{t['account']}": bool(t.get("connected")) for t in account_tiles()}
        except Exception as exc:                                 # noqa: BLE001 — 연결 표시만 「모름」
            logger.warning("[마켓 현황] 계정 연결 확인 실패: %s", exc)
        for code, _ms in LS.BADGE_SLOTS:
            _slot(code, conn.get(code))
    bases = ("elevenst", "woocommerce", "shopify") if shared else ("coupang", "smartstore", "elevenst", "woocommerce", "shopify")
    try:
        from . import market_credentials as mc
        for b, on in mc.connected_markets(seller_id or "default", list(bases)).items():
            if on:
                _slot(b, True)
            elif any(r["store"] == b and r["origin"] != "sheet" for r in rows):
                _slot(b, False)
    except Exception as exc:                                     # noqa: BLE001
        logger.warning("[마켓 현황] 마켓 연결 확인 실패: %s", exc)
    for r in rows:
        if r["origin"] == "sheet":
            continue
        a = _slot(r["store"])
        a["total"] += 1
        a["n"][r["bucket"]] += 1
        a["checked_at"] = max(a["checked_at"], r["checked_at"])
    order = {m: i for i, (m, _l) in enumerate(LS.CHIP_LABELS)}
    out = sorted(acc.values(), key=lambda a: order.get(a["store"], 99))
    for a in out:
        a["checked_kst"] = kst(a["checked_at"])
        a["can_check"] = a["base"] in _CHECKABLE and a["total"] > 0
    return out


def last_checked(rows: List[Dict]) -> str:
    return kst(max((r["checked_at"] for r in rows), default=""))


# ── 상태 확인(실제로 마켓을 읽는다) ─────────────────────────────────────────────────────────────────────
def plain_error(raw: str) -> str:
    """조회 실패 원문 → 사람 말 한 줄. 응답에 포함된 연결 정보는 노출하지 않는다."""
    s = str(raw or "")
    low = s.lower()
    if "ip_not_allowed" in low or "not allowed for this ip" in low or "허용되지 않은 ip" in low:
        return "이 서버 주소가 마켓에 등록돼 있지 않아요. 마켓 연결에서 허용 주소를 확인해 주세요"
    if "미설정" in s or "missing" in low or "not configured" in low or "자격" in s:
        return "마켓 API 키가 없어요. 마켓 연결에서 키를 넣어 주세요"
    if "401" in s or "403" in s or "unauthorized" in low or "invalid_client" in low:
        return "마켓이 API 키를 받아 주지 않았어요. 마켓 연결에서 키를 확인해 주세요"
    if "404" in s or "not_found" in low or "not found" in low:
        return "마켓에서 이 상품번호를 찾지 못했어요"
    if "timeout" in low or "timed out" in low or "답하지 않았어요" in s:
        return "마켓이 제때 답하지 않았어요. 잠시 뒤 다시 눌러 주세요"
    return "마켓 응답을 확인하지 못했어요. 잠시 뒤 다시 시도해 주세요."


def _rec_of(r: Dict, seller_ids) -> Optional[Dict]:
    """화면 줄 → `listing_status.query`가 받는 등록 기록(지금 DB 값)."""
    import json
    from . import collect_history_store as store
    if r["origin"] == "ledger":
        return LS.records({"uploaded": [{"market": r["market"], "product_id": r["product_id"], "at": r["at"],
                                         "review": {"state": "", "checked_at": r["checked_at"]}}]})[0]
    item = store.get(r["item_id"], seller_ids=seller_ids)
    if not item:
        return None
    ex = json.loads(item.get("extra_json") or "{}") or {}
    return next((x for x in LS.records(ex) if x["market"] == r["market"] and x["product_id"] == r["product_id"]), None)


def _save(r: Dict, res: Dict, seller_ids) -> bool:
    from . import collect_history_store as store
    if r["origin"] == "ledger":
        from src.db import market_registrations_pg as ledger
        from src.pipeline.reject_watch import classify_rejection
        st = "submitted" if res.get("state") == "pending" else res["state"]
        kind = classify_rejection(res.get("comment") or "", title=r["title"])["kind"] if st == "rejected" else ""
        return ledger.mark_checked(r["product_id"], marketplace=r["base"], status=st, reject_kind=kind, reject_comment=res.get("comment") or "")
    done = {"ok": False}

    def _apply(ex):
        done["ok"] = LS.remember(ex, res)
    return store.merge_extra(r["item_id"], _apply, seller_ids=seller_ids) and done["ok"]


def check_rows(rows: List[Dict], seller_ids, *, shared: bool) -> List[Dict]:
    """고른 줄들의 지금 상태를 마켓에 묻고 저장한다. 줄마다 `{key, ok, changed, word, bucket, tone, price, checked_kst, message|reason}`."""
    todo, out = [], {}
    for r in rows:
        rec = _rec_of(r, seller_ids) if r["can_check"] else None
        if rec is None:
            out[r["key"]] = {"key": r["key"], "ok": False, "reason": "등록 기록에서 상품번호를 찾지 못했어요"}
        else:
            todo.append((r, dict(rec, force_check=True)))
    from . import market_credentials as mc
    from .views import _seller_id
    with mc.seller_market_env(_seller_id(), [r["market"] for r, _ in todo]):
        responses = LS.query_many([rec for _r, rec in todo])
    for (r, _rec), res in zip(todo, responses):
        who = r["store_name"]
        if res.get("stale") or res.get("error") or res.get("state") not in ("approved", "saved", "rejected", "deleted", "pending"):
            why = ("쿠팡이 바뀐 내용을 심사하는 동안 조회를 막았어요. 심사가 끝나면 확인돼요"
                   if "심사하는 동안" in str(res.get("stale_note") or "") or res.get("state") == "reviewing"
                   else plain_error(res.get("error") or str(res.get("stale_note") or "").replace("상태를 묻지 못했어요 — ", "")))
            out[r["key"]] = {"key": r["key"], "ok": False, "title": r["title"], "store_name": who, "reason": why}
            continue
        if not _save(r, res, seller_ids):
            out[r["key"]] = {"key": r["key"], "ok": False, "title": r["title"], "store_name": who, "reason": "확인한 값을 저장하지 못했어요"}
            continue
        b = bucket_of(r["market"], res)
        price = _int(res.get("price")) or r["price"]
        word = LS.state_word(r["market"], res.get("state"), res.get("status_raw")) or BUCKET_NAMES[b]
        out[r["key"]] = {"key": r["key"], "ok": True, "changed": word != r["word"] or (bool(r["price"]) and price != r["price"]),
                         "word": word, "bucket": b, "tone": _TONE[b], "price": price, "checked_kst": kst(res.get("checked_at")),
                         "reason": LS.reject_summary(res.get("comment") or "") if b == "rejected" else "",
                         "message": f"{who} · {word}" + (f" · {price:,}원" if price else "") + "으로 확인했어요"}
    return [out[r["key"]] for r in rows]
