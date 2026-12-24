"""M6(오너 2026-10-08) — listing_status: 등록한 상품의 **마켓 검토·판매 상태** 한 자리(쿠팡·스마트스토어·11번가·멀티샵).

실측(오너 폰 16:26 KST, 플리츠 세트): 쿠팡 우주대행 16407690349 등록 성공 → 「검토 상태 보기」가 아무것도 안 보여 줌.
상태는 이 모듈 하나에서 묻고, 마지막으로 알려진 값은 수집 행 `uploaded[].review`에 남긴다(M7 칩이 목록을 그릴 때
마켓에 묻지 않고 그 값만 쓴다). 마켓에 묻는 건 **팝업을 열 때만** — 같은 상품·마켓은 60초 캐시.

- 쿠팡: `GET seller-products/{sellerProductId}`의 `statusName`(승인대기중·승인완료·승인반려 …) + 반려 사유(이력).
  WING 딥링크는 오너가 준 실제 주소 형식 — `…/vendor-inventory/modify?vendorInventoryId={sellerProductId}`.
- 스마트스토어(Y7-J 오너 2026-10-10): **채널 상품번호 기준** — `GET /v2/products/channel-products/{channelProductNo}`의
  `originProduct.statusType`(채널 번호가 없는 예전 기록만 `origin-products/{originProductNo}`). 구매자 주소도 채널 번호로
  `smartstore.naver.com/{스토어}/products/{channelProductNo}`. 등록 기록은 두 번호를 다 가진다(`product_id`=원상품번호 ·
  `channel_product_no`). 예전 기록은 주소(`…/products/{채널번호}`)에서 읽어 소급한다.
- (옛) 스마트스토어: `GET /v2/products/origin-products/{originProductNo}`의 `originProduct.statusType`
  (문서 값: WAIT·SALE·OUTOFSTOCK·UNADMISSION·REJECTION·SUSPENSION·CLOSE·PROHIBITION·DELETE). 판매자센터는
  상품별 주소 형식을 확인하지 못해 **홈**으로만 연다(추측 주소 금지).
- 11번가·멀티샵·Shopify: 상태 조회를 붙이지 않았다 — 「상태 조회 미연동」이라고 그대로 말한다(지어내지 않음).
- 못 물어보면 그 원문(HTTP·본문 앞부분)을 그대로 싣는다.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional

CACHE_SEC = 60
_CACHE: Dict[tuple, tuple] = {}
_LOCK = threading.Lock()

#: 칩 표기(M7) — 등록 레코드의 market 코드 → 짧은 이름. 순서 = 화면 순서.
CHIP_LABELS = (
    ("coupang:gogane", "쿠팡·고가네"), ("coupang:woojoo", "쿠팡·우주대행"), ("coupang", "쿠팡"),
    ("smartstore:chezgoga", "셰고가"), ("smartstore:gocosmos", "고코스모스"), ("smartstore", "스마트스토어"),
    ("elevenst", "11번가"), ("woocommerce", "멀티샵"), ("shopify", "Shopify"),
)
_CHIP = dict(CHIP_LABELS)
_ORDER = {m: i for i, (m, _l) in enumerate(CHIP_LABELS)}

COUPANG_WING_MODIFY = "https://wing.coupang.com/tenants/seller-web/vendor-inventory/modify?vendorInventoryId={sid}"
#: Y11-U — 편집 링크가 첫 화면으로 떨어질 때(로그인·앱 가로채기) 바로 그 상품을 찾는 길(오너 스크린샷 실측 형식 · reject_watch와 같은 주소).
#:   Wing 앱(쿠팡 윙 판매자센터) 상품 수정 딥링크는 공개 문서에서 찾지 못했다 — 웹 편집 화면으로 연다.
COUPANG_WING_SEARCH = "https://wing.coupang.com/vendor-inventory/list?searchKeywords={sid}"
NAVER_SELLER_HOME = "https://sell.smartstore.naver.com/"
ELEVENST_SELLER_HOME = "https://soffice.11st.co.kr/"

#: 스마트스토어 statusType → (state, 화면 이름)
NAVER_STATES = {
    "SALE": ("approved", "판매중"), "WAIT": ("pending", "판매대기"), "OUTOFSTOCK": ("approved", "품절"),
    "UNADMISSION": ("pending", "승인대기"), "REJECTION": ("rejected", "승인거부"), "SUSPENSION": ("pending", "판매중지"),
    "CLOSE": ("deleted", "판매종료"), "PROHIBITION": ("rejected", "판매금지"), "DELETE": ("deleted", "삭제"),
}
#: 칩 색(M7): 승인대기 회색 · 승인완료 초록 · 반려 빨강 · 실패(조회 실패·확인 못 함) 주황
CHIP_TONE = {"approved": "ok", "pending": "wait", "saved": "wait", "rejected": "bad", "deleted": "bad",
             "unknown": "fail", "unsupported": "wait", "reviewing": "wait", "": "wait"}


#: `uploaded[].by` — 셀러가 마켓 화면에 직접 올리고 상품번호를 적은 기록(자동 등록이 안 되는 마켓).
BY_HAND = "manual"
BY_HAND_WORD = "직접 등록"


def chip_label(market: str) -> str:
    if market in _CHIP:
        return _CHIP[market]
    from src.markets import registry          # 칩 표에 없는 마켓(자동 등록 불가 마켓)은 등록부 이름으로
    entry = registry.hand_market(market)
    return entry.label if entry is not None else market


# ── Y12-A(오너 2026-10-17): 상태 낱말 하나 · 뱃지 이름·약자 ─────────────────────────────────────────────────────
#: 쿠팡 상태 → Wing 표기(하나만). 「검토중」「심사 중」「승인」 같은 우리말 변주는 쓰지 않는다.
COUPANG_WORDS = {"approved": "승인완료", "pending": "승인대기", "saved": "임시저장", "rejected": "승인반려", "deleted": "상품삭제"}
#: 목록 뱃지 이름(데스크톱) · 약자(모바일 390px — 4개가 한 줄)
BADGE_NAMES = {"coupang:gogane": "고가네", "coupang:woojoo": "우주대행", "coupang": "쿠팡",
               "smartstore:chezgoga": "셰고가", "smartstore:gocosmos": "고코스모스", "smartstore": "스마트스토어",
               "elevenst": "11번가", "woocommerce": "멀티샵", "shopify": "Shopify"}
BADGE_SHORT = {"coupang:gogane": "고", "coupang:woojoo": "우", "coupang": "쿠", "smartstore:chezgoga": "셰",
               "smartstore:gocosmos": "코", "smartstore": "스", "elevenst": "11", "woocommerce": "멀", "shopify": "S"}


#: Y12-C(오너 2026-10-18): 목록 뱃지 = **계정별 고정 자리** 고·우·셰·코(항상 이 순서) — 미등록 계정은 빈 테두리로 자리만.
#:   계정이 안 적힌 옛 쿠팡 기록(`coupang`, U0 2계정 전 10-02 등록)은 고가네 자리다 — W0(오너 10-03): 무접두 쿠팡 키 = 고가네
#:   (실측: 플리츠 「쿠」 = 쿠팡 고가네 16401838524). 계정 모르는 옛 스마트스토어(`smartstore`)는 자리를 짐작하지 않고 뒤에 붙인다.
BADGE_SLOTS = (("coupang:gogane", ("coupang:gogane", "coupang")), ("coupang:woojoo", ("coupang:woojoo",)),
               ("smartstore:chezgoga", ("smartstore:chezgoga",)), ("smartstore:gocosmos", ("smartstore:gocosmos",)))
_SLOT_OF = {m: slot for slot, ms in BADGE_SLOTS for m in ms}


def show_account_names() -> bool:
    """오너 12-04 저녁: 계정 자리 이름(고가네·우주대행·셰고가·고코스모스 · 코가네멀티샵)은 **공유 사용자(오너·가족)에게만**.
    공개 가입자 화면엔 마켓 이름(쿠팡·스마트스토어·WooCommerce)만 — 시험 계정 스크린샷에 오너 가게 이름이 찍혔다.
    요청 밖(배치·텔레그램 요약 = 오너 운영)은 예전대로 계정 이름. 판정이 깨지면 닫는다(이름을 숨긴다)."""
    try:
        from flask import has_request_context
        if not has_request_context():
            return True
        from .market_pick import session_is_shared
        return bool(session_is_shared())
    except Exception:
        return False


def account_name(market: str) -> str:
    """등록 기록 한 줄의 이름 — 공유 사용자 = 계정 자리 이름 · 그 밖 = 마켓 이름(쿠팡·스마트스토어…)."""
    m = str(market or "")
    s = slot_of(m)
    if s and show_account_names():
        return BADGE_NAMES[s]
    base = m.split(":")[0]
    return BADGE_NAMES.get(base) or chip_label(base)


def woo_label() -> str:
    """WooCommerce 타일·표 이름 — 오너 자사몰 이름(코가네멀티샵)은 공유 사용자에게만."""
    return "코가네멀티샵" if show_account_names() else "WooCommerce"


def slot_of(market: str) -> str:
    """등록 기록의 마켓 코드 → 고정 자리(고가네·우주대행·셰고가·고코스모스). 자리 밖이면 ""."""
    return _SLOT_OF.get(str(market or ""), "")


def badge_slots(extra: dict, fixed: bool = True) -> List[Dict]:
    """Y12-C — 목록 한 줄 뱃지: 고·우·셰·코 네 자리(빈 자리는 `empty`) + 자리 밖 마켓(11번가·멀티샵 등)은 뒤에.
    자리마다 가장 최근 등록 하나 · 같은 자리에 2건 이상이면 `dup_count`(옛 `coupang`과 `coupang:gogane`도 같은 자리).
    12-04 저녁 감독 1a: 네 자리는 오너 서버 공유 계정 이름 — `fixed=False`(공개 가입자)면 자리 없이 **등록한 마켓만**, 이름은 마켓 이름."""
    if not fixed:
        out = []
        for r in chips(extra):
            base = str(r["market"]).split(":")[0]
            out.append(dict(r, name=BADGE_NAMES.get(base, r.get("label") or base), short=BADGE_SHORT.get(base, "")))
        return out
    by: Dict[str, List[Dict]] = {}
    extra_chips: List[Dict] = []
    for r in chips(extra):
        s = slot_of(r["market"])
        (by.setdefault(s, []) if s else extra_chips).append(r)
    allrec = records(extra)
    out: List[Dict] = []
    for slot, _ms in BADGE_SLOTS:
        hit = sorted(by.get(slot) or [], key=lambda r: r["at"])
        if not hit:
            out.append({"empty": True, "market": slot, "name": BADGE_NAMES[slot], "short": BADGE_SHORT[slot], "kind": "none"})
            continue
        r = dict(hit[-1], name=BADGE_NAMES[slot], short=BADGE_SHORT[slot])
        n = sum(1 for x in allrec if slot_of(x["market"]) == slot)
        r["dup_count"] = n if n > 1 else 0
        out.append(r)
    return out + extra_chips


def state_word(market: str, state: str, status_raw: str = "") -> str:
    """화면에 쓰는 상태 낱말 하나 — 쿠팡 = Wing 표기 · 네이버 = 판매자센터 표기(statusType) · 그 밖 = 「등록됨」. 모르면 ""."""
    m, st, raw = str(market or ""), str(state or ""), str(status_raw or "").strip()
    if m.startswith("coupang"):
        return COUPANG_WORDS.get(st, "")
    if m.startswith("smartstore"):
        hit = NAVER_STATES.get(raw.upper())
        return hit[1] if hit else ({"approved": "판매중", "pending": "판매대기", "rejected": "승인거부"}.get(st, ""))
    return "등록됨" if st in ("", "unsupported", "approved") else ""


def badge_kind(state: str, send_fail: bool = False) -> str:
    """뱃지 모양(색만으로 구분하지 않는다): done = 채움(승인완료·판매중) · wait = 테두리만(승인대기·판매대기·임시저장·모름)
    · bad = 「반려」 글자(승인반려·판매금지·삭제) · fail = 「실패」 글자(보내기 실패)."""
    st = str(state or "")
    if st in ("rejected", "deleted"):
        return "bad"
    if send_fail:
        return "fail"
    return "done" if st == "approved" else "wait"


def send_failed(extra: dict, market: str) -> bool:
    """이 마켓에 마지막으로 보낸 상세가 실패했나 — 쿠팡 `coupang_detail_sync[m].ok` · 네이버 `uploaded[].detail_sync.ok`."""
    ex = extra or {}
    if str(market).startswith("coupang"):
        s = (ex.get("coupang_detail_sync") or {}).get(market) if isinstance(ex.get("coupang_detail_sync"), dict) else None
        return isinstance(s, dict) and s.get("ok") is False and bool(s.get("at"))
    for u in ex.get("uploaded") or []:
        if isinstance(u, dict) and u.get("market") == market and isinstance(u.get("detail_sync"), dict):
            ds = u["detail_sync"]
            return ds.get("ok") is False and bool(ds.get("at"))
    return False


def records(extra: dict) -> List[Dict]:
    """수집 행의 등록 기록(마켓별 1건, 화면 순서) — 상품번호가 없으면 예전 주소에서 읽는다(소급)."""
    import re
    out = []
    for u in (extra or {}).get("uploaded") or []:
        if not isinstance(u, dict) or not u.get("market"):
            continue
        m = str(u["market"])
        pid = str(u.get("product_id") or "").strip()
        if not pid:
            hit = re.search(r"/(?:vp/products|products)/(\d+)", str(u.get("external_url") or ""))
            pid = hit.group(1) if hit else ""
        rv = u.get("review") if isinstance(u.get("review"), dict) else {}
        acct = str(u.get("account") or m.partition(":")[2])
        ch, url = channel_no_of(u), str(u.get("external_url") or "")
        if m.startswith("smartstore") and ch:
            url = naver_product_url(acct, ch)                    # Y7-J: 스토어 주소로(예전 기록의 `main`도 바로잡아 보인다)
        out.append({"market": m, "chip": chip_label(m), "label": str(u.get("market_label") or chip_label(m)),
                    "product_id": pid, "channel_product_no": ch, "shown_no": ch or pid,     # 칩·「이미 등록됨」 번호(네이버 = 채널 번호)
                    "at": str(u.get("at") or ""), "account": acct,
                    "external_url": url, "review": rv,
                    "price": u.get("price") if isinstance(u.get("price"), dict) else {},   # M8-8: 등록 때 판매가 재료
                    "sent": u.get("sent") if isinstance(u.get("sent"), dict) else {},      # Y11-S: 실제로 나간 판매가·이름
                    "name_fix": u.get("name_fix") if isinstance(u.get("name_fix"), dict) else {},   # Y11-S: 상품명 고침 결과
                    "tone": CHIP_TONE.get(str(rv.get("state") or ""), "wait"),
                    # 셀러가 마켓에 직접 올리고 번호를 적은 기록은 「직접 등록」 — API로 올린 「등록됨」과 다른 말
                    "by": str(u.get("by") or ""),
                    "state_label": state_word(m, rv.get("state"), rv.get("status_raw"))
                                   or (BY_HAND_WORD if u.get("by") == BY_HAND else "등록됨"),
                    "name": BADGE_NAMES.get(m) or chip_label(m), "short": BADGE_SHORT.get(m) or chip_label(m)[:1],
                    "send_fail": send_failed(extra, m)})
        out[-1]["kind"] = badge_kind(rv.get("state"), out[-1]["send_fail"])
    out.sort(key=lambda r: (_ORDER.get(r["market"], 99), r["at"]))
    # Y7-K: 같은 상품·같은 마켓 등록이 2건 이상 — 카드 「중복 n건 — 정리」 재료
    cnt: Dict[str, int] = {}
    for r in out:
        cnt[r["market"]] = cnt.get(r["market"], 0) + 1
    for r in out:
        r["dup_count"] = cnt[r["market"]] if cnt[r["market"]] > 1 else 0
    return out


def chips(extra: dict) -> List[Dict]:
    """M7 칩 — 마켓당 **한 개**(가장 최근 등록). 같은 마켓 등록이 2건 이상이면 `dup_count`로 카드가 「중복 n건 — 정리」를 단다."""
    last: Dict[str, Dict] = {}
    for r in records(extra):
        last[r["market"]] = r                     # records는 (마켓 순서, 등록 시각) 정렬 — 마지막이 최근
    return sorted(last.values(), key=lambda r: _ORDER.get(r["market"], 99))


def duplicates(extra: dict) -> List[Dict]:
    """Y7-K — 마켓별 중복 등록 `[{market, chip, count, numbers}]`(2건 이상만)."""
    by: Dict[str, Dict] = {}
    for r in records(extra):
        if r["dup_count"]:
            d = by.setdefault(r["market"], {"market": r["market"], "chip": r["chip"], "count": r["dup_count"], "numbers": []})
            d["numbers"].append(r.get("shown_no") or r.get("product_id") or "")
    return list(by.values())


def channel_no_of(u: dict) -> str:
    """네이버 등록 기록의 채널 상품번호 — 기록에 있으면 그것, 없으면 예전 주소(`…/products/{채널번호}`)에서(소급).
    네이버 외 마켓은 ''."""
    import re
    if not str((u or {}).get("market") or "").startswith("smartstore"):
        return ""
    ch = str((u or {}).get("channel_product_no") or "").strip()
    if ch:
        return ch
    hit = re.search(r"smartstore\.naver\.com/[^/]+/products/(\d+)", str((u or {}).get("external_url") or ""))
    return hit.group(1) if hit else ""


def naver_product_url(account: str, channel_no: str) -> str:
    from src.uploaders.naver_uploader import NaverSmartStoreUploader
    try:
        return NaverSmartStoreUploader(account=account or None).product_url(channel_no)
    except Exception:
        return f"https://smartstore.naver.com/main/products/{channel_no}" if channel_no else ""


def _coupang(rec: dict) -> dict:
    from .views import _coupang_up_for
    sid = rec["product_id"]
    up = _coupang_up_for(rec["account"])
    st = up.review_status(sid)
    st["manage_url"] = COUPANG_WING_MODIFY.format(sid=sid)
    st["manage_label"] = "Wing 상품 수정"
    st["wing_search_url"] = COUPANG_WING_SEARCH.format(sid=sid)
    st["live_line"] = live_line(st.get("live"))
    st["price"] = int((st.get("live") or {}).get("sale_price") or 0)      # 지금 쿠팡에 올라간 판매가(옵션 중 가장 낮은 값)
    return st


def _naver(rec: dict) -> dict:
    from src.uploaders.naver_uploader import NaverSmartStoreUploader
    pid = rec["product_id"]
    ch = str(rec.get("channel_product_no") or "").strip()
    up = NaverSmartStoreUploader(account=rec["account"] or None)
    out = {"sid": ch or pid, "state": "unknown", "label": "확인 못 함", "status_raw": "", "comment": "", "link": "",
           "manage_url": NAVER_SELLER_HOME, "manage_label": "판매자센터 열기", "error": "",
           "origin_product_no": pid, "channel_product_no": ch}
    # Y7-J: 채널 상품번호 기준(구매자 화면 번호) — 없으면(예전 기록) 원상품번호로
    res = up._api_request("GET", f"/v2/products/channel-products/{ch}" if ch else f"/v2/products/origin-products/{pid}")
    if not isinstance(res, dict) or "error" in res:
        out["error"] = str((res or {}).get("error") if isinstance(res, dict) else res)[:300]
        return out
    raw = str(((res.get("originProduct") or {}).get("statusType")) or "").strip()
    out["live_name"] = str(((res.get("originProduct") or {}).get("name")) or "")   # Y11-S: 지금 네이버에 올라간 상품명
    out["price"] = int((res.get("originProduct") or {}).get("salePrice") or 0)      # 지금 네이버에 올라간 판매가
    state, label = NAVER_STATES.get(raw, ("unknown", raw or "확인 못 함"))
    out.update(state=state, label=label, status_raw=raw)
    ch = ch or str(((res.get("smartstoreChannelProduct") or {}).get("channelProductNo")) or "").strip()
    out["channel_product_no"] = ch
    # Y11-R(오너 2026-10-16): 네이버 배지 = 「상품 페이지 열기」 + 판매자센터 상태 — 채널 번호가 있으면 늘 연다
    #   (판매중이 아니면 네이버가 「판매 중지」 화면을 보인다 — 그 자체가 상태 확인이다)
    if ch:
        out["link"] = up.product_url(ch)
    return out


def live_line(live) -> str:
    """Y11-R — 쿠팡에 **지금 올라가 있는** 내용 한 줄(조회 원문의 상세·이미지·옵션 개수). 없으면 빈 줄."""
    if not isinstance(live, dict) or not live:
        return ""
    bits = [f"상세 글 {int(live.get('detail_lines') or 0)}줄", f"상세 이미지 {int(live.get('detail_images') or 0)}장",
            f"옵션 {int(live.get('items') or 0)}개", f"대표·추가 이미지 {int(live.get('images') or 0)}장"]
    if live.get("category"):
        bits.append(f"카테고리 {live['category']}")
    return "지금 쿠팡에 올라간 내용: " + " · ".join(bits)


def _unsupported(rec: dict) -> dict:
    home = ELEVENST_SELLER_HOME if rec["market"] == "elevenst" else ""
    return {"sid": rec["product_id"], "state": "unsupported", "label": "상태 조회 미연동 — 등록 기록만",
            "status_raw": "", "comment": "", "link": rec.get("external_url") or "", "error": "",
            "manage_url": home, "manage_label": "셀러오피스 열기" if home else ""}


def query(rec: dict, *, now: Optional[float] = None) -> dict:
    """한 마켓의 지금 상태 — 60초 캐시. 결과에 `cached`(캐시에서 왔나)와 `checked_at`을 싣는다."""
    now = time.time() if now is None else now
    key = (rec["market"], rec["product_id"], rec.get("channel_product_no") or "")
    with _LOCK:
        hit = None if rec.get("force_check") else _CACHE.get(key)
        if hit and now - hit[0] < CACHE_SEC:
            return dict(hit[1], cached=True)
    m = rec["market"]
    if not rec["product_id"]:
        row = {"state": "unknown", "label": "확인 못 함", "error": "등록 기록에 마켓 상품번호가 없어요", "sid": ""}
    else:
        try:
            if m.startswith("coupang"):
                row = _coupang(rec)
            elif m.startswith("smartstore"):
                row = _naver(rec)
            else:
                row = _unsupported(rec)
        except Exception as exc:                            # noqa: BLE001 — 원문 그대로(C 규칙)
            row = {"sid": rec["product_id"], "state": "unknown", "label": "확인 못 함",
                   "error": f"{type(exc).__name__}: {str(exc)[:200]}"}
    # Y12-A(오너 2026-10-17 결정 8): 조회가 막히거나(쿠팡 수정 심사 중 400 DEFAULT) 실패하면 **마지막으로 성공한 조회 값**을
    #   그대로 보인다 — 「승인대기」로 바꾸지 않는다(반례: VRSUK 고가네 승인완료 → 재심사 400 → 승인대기로 보이면 거짓).
    #   조회 시각도 마지막 성공 시각 그대로(갱신 안 됨). 막힌 사유는 접힘 한 줄(`stale_note`).
    rv = rec.get("review") or {}
    stale = row.get("state") == "reviewing" or (row.get("state") == "unknown" and row.get("error") and rv.get("state"))
    if stale:
        note = ("쿠팡이 바뀐 내용을 심사하는 동안 조회를 잠시 막았어요" if row.get("state") == "reviewing"
                else "상태를 묻지 못했어요 — " + str(row.get("error") or "")[:160])
        row.update(state=str(rv.get("state") or "unknown"), status_raw=str(rv.get("status_raw") or ""), comment=str(rv.get("comment") or ""),
                   error="", stale=True, stale_note=note, link=row.get("link") or str(rv.get("link") or ""))
    if row.get("state") == "unsupported":                   # 「등록됨」 하나 + 조회 미연동은 접힘 한 줄(정직 표기 유지)
        row["unsupported_note"] = str(row.get("label") or "")
    row["label"] = state_word(m, row.get("state"), row.get("status_raw")) or row.get("label") or ""
    row.update(market=m, chip=rec["chip"], market_label=rec["label"], product_id=rec["product_id"],
               dup_count=rec.get("dup_count") or 0,                     # Y7-K: 같은 마켓 2건 이상 — 팝업 「이 기록 빼기」
               registered_at=rec["at"],
               checked_at=(str(rv.get("checked_at") or "") if stale else datetime.now(timezone.utc).isoformat()),
               registered_price=_price_line(rec), list_price_line=list_price_line(rec), name_fix_line=_name_fix_line(rec),
               tone=CHIP_TONE.get(str(row.get("state") or ""), "fail"))
    if not rec.get("force_check"):
        with _LOCK:
            _CACHE[key] = (now, row)
    return dict(row, cached=False)


#: M8(오너 2026-10-10) — 마켓 하나에 상태를 묻는 시간 상한. 넘으면 그 칸만 「상태 확인 실패」(다른 마켓은 기다리지 않는다).
STATUS_TIMEOUT_SEC = 12.0


def _name_fix_line(rec: dict) -> str:
    try:
        from src.services.naver_name_fix import line
        return line(rec)
    except Exception:                                            # noqa: BLE001 — 한 줄 재료
        return ""


NO_RECORD_LINE = "등록 당시 값 기록 없음"
_HOW_LABEL = {"option": "옵션가 맞춤", "calc": "계산값", "min": "가장 싼 옵션가"}


def _price_line(rec: dict) -> str:
    """등록 때 판매가 한 줄 — Y11-S(오너 2026-10-16 07:46): **실제로 보낸 값**(`uploaded[].sent.sale_price`)이 기준.

    팝업이 지금 마진(기본 25%)으로 다시 계산해 「3,013,210원」을 보였다 — 네이버엔 4,784,940원(옵션가 맞춤)이 나갔다.
    계산 재료(`price`)가 있으면 그 값 기준으로 붙이고, 보낸 값과 다르면 무엇이 바꿨는지 말한다. 둘 다 없으면 「등록 당시 값 기록 없음」.
    M8-8 축소: 계산 줄은 「→ 10원 올림 n원」에서 끝(예전 꼬리 「 · 마진 n%는 실수령…」은 화면에서 뗀다).
    """
    price = rec.get("price") or {}
    sent = rec.get("sent") or {}
    line = str(price.get("line") or "")
    i = line.find(" · 마진 ")
    line = line[:i] if i >= 0 else line
    try:
        sp = int(sent.get("sale_price") or 0)
    except (TypeError, ValueError):
        sp = 0
    if not sp:
        return line or NO_RECORD_LINE
    how = _HOW_LABEL.get(str(sent.get("price_how") or ""), "")
    out = f"보낸 판매가 {sp:,}원" + (f"({how})" if how else "")
    try:
        calc = int(price.get("sell_krw") or 0)
    except (TypeError, ValueError):
        calc = 0
    if calc and calc != sp:
        m = price.get("margin_pct")
        out += f" · 계산값 {calc:,}원" + (f"(마진 {m}%)" if m not in (None, "") else "") + "에서 바뀜"
    elif line:
        out += " · " + line
    return out


def list_price_line(rec: dict) -> str:
    """Y11-U 번복(오너 2026-10-16): 쿠팡 「표시 정가 n원 (할인 n%)」 — 정가 = 판매가 × (1 + 표시 할인율 · 오너 설정 기본 15%).
    판매가는 보낸 값(없으면 계산값). 둘 다 없으면 빈 줄."""
    if not str(rec.get("market") or "").startswith("coupang"):
        return ""
    sent, price = rec.get("sent") or {}, rec.get("price") or {}
    try:
        sp = int(sent.get("sale_price") or price.get("sell_krw") or 0)
    except (TypeError, ValueError):
        sp = 0
    if sp <= 0:
        return ""
    from src.uploaders.coupang_uploader import CoupangUploader as CU
    lp = CU.list_price(sp)
    off = round((lp - sp) * 100 / lp) if lp > sp else 0
    return f"표시 정가 {lp:,}원 (할인 {off}%)"


def db_row(rec: dict) -> dict:
    """M8 — **DB만으로** 그린 팝업 한 줄(마켓에 묻지 않음). 상태는 마지막으로 알던 값(`uploaded[].review`) — 없으면 「상태 확인 중」.
    등록 기록이 있는 마켓은 전부 즉시 보인다(번호·링크·「본문 다시 보내기」)."""
    rv = rec.get("review") or {}
    m = rec["market"]
    manage = ""
    if m.startswith("coupang") and rec.get("product_id"):
        manage, mlabel = COUPANG_WING_MODIFY.format(sid=rec["product_id"]), "Wing 상품 수정"
    elif m.startswith("smartstore"):
        manage, mlabel = NAVER_SELLER_HOME, "판매자센터 열기"
    elif m == "elevenst":
        manage, mlabel = ELEVENST_SELLER_HOME, "셀러오피스 열기"
    else:
        mlabel = ""
    return {"market": m, "chip": rec["chip"], "market_label": rec["label"], "product_id": rec["product_id"],
            "channel_product_no": rec.get("channel_product_no") or "", "sid": rec.get("shown_no") or rec["product_id"],
            "dup_count": rec.get("dup_count") or 0, "registered_at": rec["at"],
            "state": str(rv.get("state") or ""),
            "label": state_word(m, rv.get("state"), rv.get("status_raw")) or str(rv.get("label") or ""),
            "comment": str(rv.get("comment") or ""), "status_raw": str(rv.get("status_raw") or ""),
            "last_checked_at": str(rv.get("checked_at") or ""),
            # 쿠팡 구매자 주소는 승인 뒤에만 생긴다(마지막 조회값) · 그 밖은 등록 기록의 주소(네이버 = 채널 번호 주소)
            "link": str(rv.get("link") or "") if m.startswith("coupang") else str(rec.get("external_url") or ""),
            "manage_url": manage, "manage_label": mlabel, "pending": True,
            "wing_search_url": COUPANG_WING_SEARCH.format(sid=rec["product_id"]) if m.startswith("coupang") and rec.get("product_id") else "",
            "registered_price": _price_line(rec),
            "list_price_line": list_price_line(rec),
            "name_fix_line": _name_fix_line(rec),
            "tone": CHIP_TONE.get(str(rv.get("state") or ""), "wait")}


def query_many(recs: List[dict], *, timeout: float = None, extra_fn=None) -> List[dict]:
    """M8 — 마켓별 상태를 **병렬로** 묻는다. 마켓 하나가 `timeout`(기본 12초)을 넘기면 그 칸만 실패 줄 — 나머지는 기다리지 않는다.

    22:13 KST 실측: 등록 기록 4건을 하나씩 물어 3.6초(릴레이 2.5초 × 직렬). `extra_fn(rec, row)`는 같은 일꾼 안에서
    줄에 덧붙일 재료(네이버 판매가 구성 등). 요청 문맥(계정 키 선택 등 contextvars)은 일꾼마다 복사한다.
    """
    import contextvars
    from concurrent.futures import ThreadPoolExecutor, wait
    timeout = STATUS_TIMEOUT_SEC if timeout is None else float(timeout)
    if not recs:
        return []

    def _one(rec):
        row = query(rec)
        if extra_fn is not None:
            try:
                extra_fn(rec, row)
            except Exception as exc:                        # noqa: BLE001 — 덧붙일 한 줄이라 상태를 막지 않는다
                row.setdefault("extra_error", f"{type(exc).__name__}: {str(exc)[:120]}")
        return row

    pool = ThreadPoolExecutor(max_workers=min(8, len(recs)), thread_name_prefix="mkt-status")
    futs = [pool.submit(contextvars.copy_context().run, _one, r) for r in recs]
    wait(futs, timeout=timeout)
    out = []
    for rec, f in zip(recs, futs):
        if f.done() and f.exception() is None:
            out.append(f.result())
            continue
        why = (f"{int(timeout)}초 안에 마켓이 답하지 않았어요" if not f.done()
               else f"{type(f.exception()).__name__}: {str(f.exception())[:200]}")
        row = db_row(rec)
        if row.get("state"):
            # Y12-A: 마켓이 답하지 않으면 마지막 성공 값 그대로(조회 시각 갱신 안 함) — 사유는 접힘 한 줄
            row.update(pending=False, stale=True, stale_note="상태를 묻지 못했어요 — " + why, checked_at=row.get("last_checked_at") or "",
                       cached=False, timed_out=not f.done())
        else:
            row.update(state="unknown", label="상태 확인 실패", error=why, pending=False, tone="fail",
                       checked_at=datetime.now(timezone.utc).isoformat(), cached=False, timed_out=not f.done())
        out.append(row)
    pool.shutdown(wait=False, cancel_futures=True)        # 늦은 일꾼은 혼자 끝난다(캐시에만 남음) — 응답은 기다리지 않는다
    return out


def remember(extra: dict, row: dict) -> bool:
    """마지막으로 알려진 상태를 `uploaded[].review`에 — 조회가 실패했으면 예전 값을 덮지 않는다(실패도 칩 색으로는 안 바꾼다)."""
    if (row.get("state") in ("unknown",) and row.get("error")) or row.get("stale"):
        return False                                        # Y12-A: 막힌 조회는 마지막 성공 값을 덮지 않는다
    for u in (extra or {}).get("uploaded") or []:
        if isinstance(u, dict) and u.get("market") == row.get("market") and (
                not row.get("product_id") or not u.get("product_id")
                or str(u.get("product_id")) == str(row.get("product_id"))):   # Y7-K: 같은 마켓 2건이면 번호로 짝짓기
            u["review"] = {k: row.get(k) for k in ("state", "label", "comment", "link", "status_raw", "checked_at")}
            if row.get("price"):
                u["review"]["price"] = row["price"]
            if row.get("product_id") and not u.get("product_id"):
                u["product_id"] = row["product_id"]
            if row.get("channel_product_no") and not u.get("channel_product_no"):
                u["channel_product_no"] = row["channel_product_no"]          # Y7-J: 조회로 알게 된 채널 번호도 남긴다
            return True
    return False


def reset_cache() -> None:
    with _LOCK:
        _CACHE.clear()


# ── 오너 11-25 15:56 ③ — 쿠팡이 **실제로** 반려한 상품 · 반쪽 등록(남은 마켓) ───────────────────────────────
#: 반려 사유 원문 → 사람 말 한 줄(무엇 때문에 · 무엇을 고치면 되나). 원문은 그대로 따로 보인다 — 이건 요약일 뿐이다.
_REJECT_HINTS = (
    (("상품명", "노출상품명", "title", "productname"), "상품명 때문에 반려됐어요 — 금지어·과장·중복 낱말을 고쳐 다시 올려요."),
    (("이미지", "사진", "대표", "image", "썸네일"), "사진 때문에 반려됐어요 — 대표 사진(글자·크기·배경)을 바꿔 다시 올려요."),
    (("카테고리", "category"), "카테고리가 맞지 않아 반려됐어요 — 카테고리를 다시 골라 올려요."),
    (("옵션", "option", "단위"), "옵션 때문에 반려됐어요 — 옵션 이름·값을 고쳐 다시 올려요."),
    (("상표", "브랜드", "지식재산", "trademark", "brand"), "상표·브랜드 문제로 반려됐어요 — 상표 낱말을 빼고 다시 올려요."),
    (("표시광고", "광고", "효능", "의료", "과장"), "광고 문구 때문에 반려됐어요 — 효능·과장 표현을 빼고 다시 올려요."),
    (("고시", "인증", "kc", "필수"), "필수 정보(고시·인증)가 빠져 반려됐어요 — 빠진 칸을 채워 다시 올려요."),
    (("가격", "price"), "가격 때문에 반려됐어요 — 판매가를 확인해 다시 올려요."),
)


def reject_summary(comment: str) -> str:
    """반려 사유 원문 → 한 줄. 못 가르면 「반려 사유(원문)를 보고 고쳐 다시 올려요」 — 지어내지 않는다."""
    low = str(comment or "").lower()
    if not low.strip():
        return "쿠팡이 사유를 보내지 않았어요 — WING에서 반려 사유를 확인해 주세요."
    for keys, line in _REJECT_HINTS:
        if any(k.lower() in low for k in keys):
            return line
    return "반려 사유(원문)를 보고 고쳐 다시 올려요."


def rejected(extra: dict) -> List[Dict]:
    """마켓마다 **가장 최근 등록이 반려**인 것 — `[{market, label, product_id, comment, summary, checked_at}]`."""
    out = []
    for r in chips(extra):
        rv = r.get("review") or {}
        if str(rv.get("state") or "") == "rejected":
            out.append({"market": r["market"], "label": r["label"], "product_id": r.get("shown_no") or r.get("product_id") or "",
                        "comment": str(rv.get("comment") or ""), "summary": reject_summary(rv.get("comment") or ""),
                        "checked_at": str(rv.get("checked_at") or "")})
    return out


def left_markets(extra: dict) -> List[str]:
    """반쪽 등록 — 고른 마켓 중 아직 안 올라간 곳(`extra.left_markets`). 그 마켓에 등록 기록이 생기면 빠진다."""
    done = {r["market"] for r in records(extra)}
    return [m for m in ((extra or {}).get("left_markets") or []) if isinstance(m, str) and m and m not in done]


def left_label(markets: List[str]) -> str:
    """「쿠팡 남음」 · 「쿠팡·스마트스토어 남음」 — 사람 이름으로(계정은 묶는다)."""
    names = []
    for m in markets:
        n = {"coupang": "쿠팡", "smartstore": "스마트스토어", "elevenst": "11번가", "shopify": "Shopify",
             "woocommerce": "멀티샵"}.get(str(m).partition(":")[0], str(m))
        if n not in names:
            names.append(n)
    return ("·".join(names) + " 남음") if names else ""
