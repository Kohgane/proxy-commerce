"""오너 11-26 11:58 「셰고가 다시 켜라」 — 판매중지(SUSPENSION) 상품을 골라 **판매 재개**. 목록은 읽기만, 실행은 오너 탭.

한도 1,000(판매중·판매대기·품절 합) − 지금 그 합 = 빈자리. 판매중지 전수를 읽어 줄마다:
  상품번호 · 상품명 · 판매가 · 우리 원가/마진(있으면) · 마지막 수정 시각(네이버가 판매중지 시각을 따로 주지 않는다) ·
  우리 기록의 판매중지 사유(없으면 「기록 없음」) · 누적 판매(우리 주문 기록 — 스스 + 같은 상품의 쿠팡) · 조회수(네이버 커머스 API에 없음 — 「모름」).
켜지 않을 것(줄마다 사유):
  · 마진이 하한 미만(팔린 적 있으면 15% · 그 외 기본 목표 마진 — 관부가세·배송비 포함 실수령) 또는 원가 미확인
  · 취급 중단: 도검(허가 필요 — risk_tokens `cert:knife` 낱말) · 도수 안경렌즈 · 금지 브랜드(블랙리스트, 스노우피크 예외)
  · 반려·소명·상표로 내린 것(우리 기록에 그 상품만 — 같은 브랜드를 묶어 빼지 않는다)
  · 소싱처 품절·단종 · 원본 주소 없음
  · 사진 전부 500px 미만(대표 사진을 재고, 작으면 그 상품 사진을 더 읽어 확인)
켤 순서: ① 팔린 적 있는 것(쿠팡에서 팔린 같은 상품 포함) ② 조회 많은데 안 팔린 것 — **조회수가 API에 없어 건너뜀(표시)** ·
  ③ 셰고가 주제(라우팅 표의 그 스토어 낱말 — 데스크·키보드·EDC·캠핑·아웃도어·충전 …) ④ 나머지 최신 순. 빈자리만큼 「켤 것」.
실행: `PUT /v1/products/origin-products/{no}/change-status {statusType: SALE}` — 50건씩 끊어, 진행 n/N, 실패는 네이버 응답 원문,
중간 「멈춤」, 끝나면 상태별 수를 다시 읽는다. 가격이 정책가와 다르면 **표시만**(바꾸지 않는다 — 오너 확인 따로).
고코스모스는 같은 화면에서 보기만(실행은 오너가 말할 때 — `RUN_STORES`).
"""
from __future__ import annotations

import csv
import io
import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Callable, Dict, List, Optional

from src.services.sale_margin_guard import DOMESTIC_HOLD, domestic_krw

logger = logging.getLogger(__name__)

RUN_STORES = ("chezgoga", "gocosmos")      # 오너 11-26: 셰고가만 → 11-30 감독 2: 고코스모스도 같은 규칙으로(전송은 오너 탭)
STALE_DAYS = 2                             # 오너 11-30 ⑦: 목록이 이틀 넘게 묵었으면 재개 전에 다시 만들기 먼저
SWITCH_ON_RESUME = ("chezgoga", "gocosmos")  # 오너 11-30 21:07·21:11: 국내 출고지 판매중지 줄도 켤 때 해외 출고지로 맞춰서 켠다
CHUNK = 50
SOLD_FLOOR_PCT = 15.0
PAGE_SIZE = 100
MAX_PAGES = 40                             # 4,000건까지 — 넘으면 「다 못 읽음」으로 말한다
_PLAN_KEY = "smartstore_relist:plan:{}"
_RUN_KEY = "smartstore_relist:run:{}"
LENS_WORDS = ("도수 안경", "도수안경", "도수 렌즈", "도수렌즈", "안경렌즈", "안경 렌즈", "시력교정 렌즈", "근시 렌즈",
              "近视镜片", "处方镜片", "配镜", "prescription lens")
BRAND_EXCEPT = ("snow peak", "snowpeak", "스노우피크", "스노우 피크")
VIEWS_NOTE = "조회수는 네이버 커머스 API로 읽을 수 없어요 — ② 단계(조회 많은데 안 팔린 것)는 건너뛰었어요"

REASON_KO = {
    "domestic_krw": DOMESTIC_HOLD,
    "margin_low": "마진 하한 미만", "cost_unknown": "원가 미확인", "knife": "도검(허가 필요)", "lens": "도수 안경렌즈",
    "brand": "금지 브랜드", "brand_golf": "브랜드 차단(골프)", "brand_apparel": "브랜드 차단(고가 의류)", "ours_reject": "반려·소명·상표로 내림(우리 기록)", "src_soldout": "소싱처 품절·단종",
    "no_source": "원본 주소 없음", "photos_small": "사진 전부 500px 미만", "no_room": "빈자리 없음(대기)",
    "mirror": "원가 미확인 · 쿠팡 미러",
    "vault_hard": "볼트 기록: 반려·상표·KC·카테고리 오매칭으로 내림",
    "rejected_hist": "반려 이력",
    "cost_name_only": "원가 이름 일치 — 확인 필요",
    "price_odd": "실측 가격 이상(확인 필요)",
    "dup_selling": "중복 — 같은 상품이 판매중", "cat_check": "카테고리 확인 필요(켜기 전에 고치기)",
    "replaced": "대체됨 — 새 줄로 다시 등록",
    "rep_check": "대표 사진 확인 필요(상품 사진이 아님)",
    # 오너 12-04 오후 감독 2: 오너가 줄마다 뺀 것(다음 목록에도 빠진 채 · 「되돌리기」로만) · 원가가 90일 넘었고 오늘 실측이 없는 줄
    "owner_drop": "오너가 뺌",
    "resumed": "방금 켬 — 이 목록으로 판매 재개를 보낸 줄",             # 감독 12-08 후속 4
    "cert_needed": "인증 정보 필요(생활화학제품)",                    # 감독 12-08 밤 14a — 네이버가 인증 정보 없이는 수정을 안 받는 줄
    "cost_stale": "현재가 확인 필요(원가 90일 넘음 · 오늘 실측 없음)",
}
#: 오너 12-04 오후 감독 2: 원가 날짜가 이만큼 넘었고 오늘 실측이 없으면 켤 목록이 아니라 「현재가 확인 필요」
COST_STALE_DAYS = 90
#: 오너 11-27 11:51 ③: 오너가 「켤 목록으로」 골라도 못 옮기는 사유(도검·렌즈·금지 브랜드 · 볼트에 반려·상표로 내린 기록)
LOCKED = ("knife", "lens", "brand", "brand_golf", "brand_apparel", "vault_hard", "rejected_hist", "dup_selling", "replaced",
          "owner_drop",                                            # 12-04 오후: 오너가 뺀 줄은 「되돌리기」로만 돌아온다
          "resumed",                                               # 12-08: 방금 켠 줄을 다시 「켤 목록으로」 옮기지 않는다
          "cert_needed")                                           # 12-08 밤: 인증 정보가 필요한 줄은 손으로도 켤 목록에 못 옮긴다


def _vf_why() -> str:
    from src.services import first_verify as _FV
    return _FV.HALT_WHY


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _state_get(key):
    from src.db import image_translate_queue_pg as st
    return st.state_get(key)


def _state_set(key, val):
    from src.db import image_translate_queue_pg as st
    st.state_set(key, val)


def plan(store: str) -> Dict:
    p = dict(_state_get(_PLAN_KEY.format(store)) or {})
    if p.get("rows"):
        _hold_krw_rows(p)
        _apply_resumed(p, _state_get(_RUN_KEY.format(store)) or {})       # 감독 12-08 후속 4 — 방금 켠 줄은 「켤 것」이 아니다(읽을 때도 같은 규칙)
        _apply_cert(p, cert_needed(store))                                  # 감독 12-08 밤 14a — 인증 정보가 없어 네이버가 거부한 줄
    return p


def _hold_krw_rows(p: Dict) -> None:
    """옛 목록의 해외식 마진·맞춘가가 진단, CSV, 다시 등록으로 넘어가지 않게 읽을 때도 보류한다(오너 확인 줄은 켤 목록에 그대로)."""
    if any(domestic_krw(x) and (x.get("margin") is not None or x.get("fit_price")
                                or "margin_low" in (x.get("exclude") or [])
                                or (x.get("action") == "on" and not x.get("owner_ok"))) for x in p.get("rows") or []):
        p["rows"] = [_hold_old_krw(x) if domestic_krw(x) else x for x in p["rows"]]
        p["fit"] = _fit_counts(p["rows"])
        recount(p)


def _hold_old_krw(x: Dict) -> Dict:
    reasons = list(x.get("exclude") or [])
    details = list(x.get("exclude_detail") or [])
    if "margin_low" in reasons:
        i = reasons.index("margin_low")
        reasons[i] = "domestic_krw"
        if i < len(details):
            details[i] = ""
    elif not x.get("owner_ok") and "domestic_krw" not in reasons:
        reasons.append("domestic_krw")
        details.append("")
    action = x.get("action") if x.get("owner_ok") else ("skip" if x.get("action") == "on" else x.get("action"))
    return dict(x, action=action, margin=None, policy_price=None, loss_price=None, fit_price=None, fit_up=None, fit_pct=None,
                price_diff=False, ship_unknown=False, cost_note=DOMESTIC_HOLD, exclude=reasons, exclude_detail=details)


def _fit_counts(rows: List[Dict]) -> Dict:
    fits = [x for x in rows if x.get("fit_price") and not domestic_krw(x)]
    live = sum(1 for x in fits if x.get("cost_live"))
    return {"n": len(fits), "live": live, "unmeasured": len(fits) - live}


CERT_KEY = "smartstore_relist:cert_needed:{}"
#: 네이버 거부 원문에서 「인증 정보가 필요하다」를 알아보는 글(12-08 셰고가 7건 원문 그대로):
#:   `originProduct.detailAttribute.productCertificationInfos — 값 확인(생활화학/살생물제 인증대상 인증 종류를 선택하셔야 합니다.)`
CERT_MARK = ("productCertificationInfos", "인증대상 인증 종류")
_CERT_RUN_KEYS = ("smartstore_relist:run:{}", "ss_price_relist:run:{}")


def is_cert_reject(raw) -> bool:
    t = str(raw or "")
    return any(m in t for m in CERT_MARK)


def _cert_rows_of(rec: Dict) -> Dict[str, Dict]:
    out: Dict[str, Dict] = {}
    at = str((rec or {}).get("finished_at") or (rec or {}).get("stopped_at") or "")
    for d in (rec or {}).get("done") or []:
        if isinstance(d, dict) and not d.get("ok") and d.get("channel_no") and is_cert_reject(str(d.get("raw") or "") + str(d.get("naver_full") or "")):
            out[str(d["channel_no"])] = {"origin_no": str(d.get("origin_no") or ""), "name": str(d.get("name") or "")[:60], "at": at,
                                         "raw": str(d.get("raw") or "")[:240]}
    return out


def remember_cert(store: str, rec: Dict) -> int:
    """실행 기록에서 인증 거부 줄을 골라 스토어 기록에 더한다(다음 실행이 실행 기록을 덮어써도 남게). 새로 더한 줄 수."""
    new = _cert_rows_of(rec)
    if not new:
        return 0
    cur = dict(_state_get(CERT_KEY.format(store)) or {})
    rows = dict(cur.get("rows") or {})
    n = sum(1 for k in new if k not in rows)
    rows.update({k: v for k, v in new.items() if k not in rows})
    if n:
        _state_set(CERT_KEY.format(store), {"rows": rows, "at": _now()})
    return n


def cert_needed(store: str) -> Dict[str, Dict]:
    """`{채널 번호: {origin_no, name, at, raw}}` — 인증 정보가 없어 네이버가 수정을 거부한 줄. 적어 둔 기록 + 지금 남아 있는 실행 기록(읽기만)."""
    rows = dict((_state_get(CERT_KEY.format(store)) or {}).get("rows") or {})
    for k in _CERT_RUN_KEYS:
        for c, v in _cert_rows_of(_state_get(k.format(store)) or {}).items():
            rows.setdefault(c, v)
    return rows


def _apply_cert(p: Dict, cert: Dict[str, Dict]) -> int:
    """인증 거부 줄을 켤 목록·값 올려 켜기 후보에서 뺀다 — 사유 `cert_needed`를 맨 앞에 붙인다(값 올려 켜기 후보는 사유가 마진 하나뿐인 줄만 본다)."""
    if not cert:
        return 0
    n = 0
    for x in p.get("rows") or []:
        c = cert.get(str(x.get("channel_no")))
        if not c or "cert_needed" in (x.get("exclude") or []):
            continue
        x["exclude"] = ["cert_needed"] + list(x.get("exclude") or [])
        x["exclude_detail"] = [f"네이버 거부 {str(c.get('at') or '')[:10]} — {str(c.get('raw') or '')[-60:]}".strip()] + list(x.get("exclude_detail") or [])
        x["action"] = "skip"
        n += 1
    if n:
        recount(p)
    return n


COUNTS_KEY = "smartstore_relist:counts:{}"
COUNT_STATUSES = ("SALE", "WAIT", "OUTOFSTOCK", "SUSPENSION", "CLOSE", "PROHIBITION")
LIMIT_STATUSES = ("SALE", "WAIT", "OUTOFSTOCK")                   # 스토어 한도(1,000)에 드는 상태 — 판매중·판매대기·품절


def refresh_counts(store: str, up=None, why: str = "") -> Dict:
    """감독 12-08 오후 12 — 상태별 상품 수를 **지금 다시 읽어** 적는다(네이버 검색 조회만 · 전송 0). `{at, why, counts}`.

    요약의 「상태별 수」는 목록을 만든 때 값이라, 판매 재개·값 올려 켜기가 끝난 뒤에도 옛 수(판매중 370)로 남았다.
    실행이 끝날 때와 켠 줄 지켜보기 틱(10분)마다 다시 읽는다 — 보낸 직후 수는 한두 건 늦게 잡힐 수 있어서 틱이 한 번 더 읽는다.
    못 센 상태는 None(지어내지 않음)."""
    if up is None:
        from src.uploaders.naver_uploader import NaverSmartStoreUploader
        up = NaverSmartStoreUploader(account=store)
    counts: Dict = {}
    for s in COUNT_STATUSES:
        try:
            counts[s] = up.count_products([s])
        except Exception as exc:                                   # noqa: BLE001
            logger.warning("[상태별 수] %s %s 못 읽음: %s", store, s, type(exc).__name__)
            counts[s] = None
    out = {"at": _now(), "why": str(why or "")[:60], "counts": counts}
    if any(v is not None for v in counts.values()):
        _state_set(COUNTS_KEY.format(store), out)
    return out


def counts_live(store: str, p: Optional[Dict] = None) -> Dict:
    """화면용 — 목록을 만든 **뒤에** 다시 읽은 상태별 수가 있으면 `{at, why, counts, in_limit, room}`, 없으면 {}.
    `in_limit` = 판매중+판매대기+품절(한도에 드는 수) · `room` = 한도 − in_limit(셋 중 못 센 게 있으면 None)."""
    c = dict(_state_get(COUNTS_KEY.format(store)) or {})
    p = p if p is not None else dict(_state_get(_PLAN_KEY.format(store)) or {})
    if not c.get("counts") or str(c.get("at") or "") <= str(p.get("at") or ""):
        return {}
    vals = [c["counts"].get(s) for s in LIMIT_STATUSES]
    in_limit = None if any(v is None for v in vals) else sum(int(v) for v in vals)
    lim = p.get("limit")
    return {**c, "in_limit": in_limit, "room": (max(0, int(lim) - in_limit) if (in_limit is not None and lim is not None) else None)}


def _apply_resumed(p: Dict, rec: Dict) -> int:
    """이 목록으로 돈 판매 재개에서 **실제로 켠 줄**을 「켤 것」에서 뺀다(사유 `resumed`). 바뀐 줄 수를 돌려준다.

    감독 12-08 후속 4: 목록은 판매중지 줄을 읽어 만든 것이라 다시 만들기 전까지 켠 줄이 「켤 것」에 남았다 —
    「판매 재개 4건」이 실행 뒤에도 그대로 떠서 다시 누르면 같은 줄을 또 싣는다. 실패·건너뜀 줄은 남긴다(다시 보낼 수 있어야 한다).
    1건 시험은 끝나면 목록을 통째로 다시 만드니 여기서 안 건드린다. 도는 중인 실행도 안 건드린다(건수가 중간에 바뀌면 안 된다)."""
    if not isinstance(rec, dict) or rec.get("probe") or rec.get("state") not in ("finished", "stopped"):
        return 0
    if not rec.get("plan_at") or str(rec.get("plan_at")) != str(p.get("at") or ""):
        return 0
    sent = {str(d.get("channel_no")) for d in rec.get("done") or [] if isinstance(d, dict) and d.get("ok") and not d.get("skipped")}
    if not sent:
        return 0
    at = str(rec.get("finished_at") or rec.get("stopped_at") or "")
    n = 0
    for x in p.get("rows") or []:
        if x.get("action") == "on" and str(x.get("channel_no")) in sent:
            x.update(action="skip", exclude=["resumed"], exclude_detail=[f"{at[:16].replace('T', ' ')} UTC 실행에서 켬"], resumed_at=at)
            n += 1
    if n:
        recount(p)
        if p.get("room") is not None:
            p["room"] = max(0, int(p["room"]) - n)                         # 켠 만큼 빈자리가 줄었다
    return n


def run_state(store: str) -> Dict:
    return dict(_state_get(_RUN_KEY.format(store)) or {})


# ── 읽기 ────────────────────────────────────────────────────────────────────

def fetch_suspended(up) -> Dict:
    """판매중지 전수 — `{ok, rows, total, complete, error}`. 줄: origin_no·channel_no·name·sale_price·reg·modified·rep_image·stock·category."""
    rows, total, err = [], None, ""
    for page in range(1, MAX_PAGES + 1):
        res = up._api_request("POST", "/v1/products/search",
                              data={"productStatusTypes": ["SUSPENSION"], "page": page, "size": PAGE_SIZE})
        if not isinstance(res, dict) or "error" in res:
            err = str((res or {}).get("error") if isinstance(res, dict) else res)[:300]
            break
        total = res.get("totalElements", total)
        contents = res.get("contents") or []
        for c in contents:
            for ch in (c or {}).get("channelProducts") or []:
                if str(ch.get("statusType") or "SUSPENSION") != "SUSPENSION":
                    continue
                rows.append({
                    "origin_no": str((c or {}).get("originProductNo") or ch.get("originProductNo") or ""),
                    "channel_no": str(ch.get("channelProductNo") or ""),
                    "name": str(ch.get("name") or ""),
                    "sale_price": ch.get("discountedPrice") or ch.get("salePrice"),
                    "list_price": ch.get("salePrice"),
                    "reg": str(ch.get("regDate") or ""),
                    "modified": str(ch.get("modifiedDate") or ""),
                    "rep_image": str(((ch.get("representativeImage") or {}).get("url")) or ""),
                    "stock": ch.get("stockQuantity"),
                    "category": str(ch.get("wholeCategoryName") or ""),
                })
        if len(contents) < PAGE_SIZE:
            break
    complete = (not err) and total is not None and len(rows) >= int(total)
    return {"ok": not err, "rows": rows, "total": total, "complete": complete, "error": err}


def _ours_index(store: str) -> Dict[str, Dict]:
    """우리 수집 행 중 이 스토어에 올린 기록이 있는 것 — 채널 상품번호 → {item_id, url, ex}."""
    from src.seller_console import collect_history_store as chs
    keys = ["uploaded", "takedowns", "risk_skip", "monitor", "price", "currency", "images", "target_margin_pct", "title_ko"]
    out: Dict[str, Dict] = {}
    for r in chs.list_items(days=3650, extra_keys=keys) or []:
        try:
            ex = json.loads(r.get("extra_json") or "{}") if isinstance(r.get("extra_json"), str) else (r.get("extra_json") or {})
        except Exception:                                          # noqa: BLE001
            continue
        for u in ex.get("uploaded") or []:
            if not isinstance(u, dict):
                continue
            m = str(u.get("market") or "")
            if not m.startswith("smartstore"):
                continue
            st = m.partition(":")[2] or "chezgoga"
            if st != store:
                continue
            for no in (u.get("channel_product_no"), u.get("product_id")):
                if str(no or "").strip():
                    out[str(no).strip()] = {"item_id": str(r.get("id") or ""), "url": str(r.get("url") or ""), "ex": ex,
                                            "at": str(r.get("collected_at") or "")}
    return out


def _sales_index(ours: Dict[str, Dict]) -> Dict[str, Dict[str, int]]:
    """채널 상품번호 → `{ss, cp}` 판매 건수(우리 주문 기록). 쿠팡은 같은 수집 행의 쿠팡 등록번호로 잇는다."""
    from src.seller_console.orders.sheets_adapter import _order_backend
    ss: Dict[str, int] = {}
    cp_sku: Dict[str, int] = {}
    for o in _order_backend().all_row_dicts() or []:
        if o.get("user_id"):                                        # 다른 셀러의 판매는 우리 판매 건수가 아니다
            continue
        mk = str(o.get("marketplace") or "").lower()
        try:
            items = json.loads(str(o.get("items_json") or "[]"))
        except Exception:                                          # noqa: BLE001
            items = []
        for it in items if isinstance(items, list) else []:
            sku = str((it or {}).get("sku") or "").strip()
            if not sku:
                continue
            q = int((it or {}).get("qty") or 1)
            if mk.startswith("smartstore") or mk.startswith("naver"):
                ss[sku] = ss.get(sku, 0) + q
            elif mk.startswith("coupang"):
                cp_sku[sku] = cp_sku.get(sku, 0) + q
    out = {}
    for ch, row in ours.items():
        cp = 0
        for u in row["ex"].get("uploaded") or []:
            if isinstance(u, dict) and str(u.get("market") or "").startswith("coupang"):
                for k in [u.get("product_id"), u.get("seller_product_id"), *(u.get("vendor_item_ids") or [])]:
                    cp += cp_sku.get(str(k or "").strip(), 0)
        out[ch] = {"ss": ss.get(ch, 0), "cp": cp}
    for ch, n in ss.items():
        out.setdefault(ch, {"ss": n, "cp": 0})
    # 오너 12-03 감독 2: 스마트스토어 주문 기록(앱 · 05-17부터 채움 · 새 주문은 주문 알림 길에서) — 주문 표와 겹치면 큰 쪽
    try:
        from src.services import ss_orders as _so
        from src.seller_console import smartstore_routing as _R
        for _store in _R.STORES:
            for ch, n in _so.sold_index(_store).items():
                cur = out.setdefault(ch, {"ss": 0, "cp": 0})
                cur["ss"] = max(int(cur.get("ss") or 0), int(n))
    except Exception as exc:                                       # noqa: BLE001 — 못 읽으면 주문 표만
        logger.warning("[판매 수] 스마트스토어 주문 기록 못 읽음: %s", exc)
    return out


def _words_hit(text: str, words) -> str:
    t = " " + str(text or "").lower() + " "
    for w in words:
        w2 = str(w).strip().lower()
        if not w2:
            continue
        if re.match(r"^[a-z0-9 .'-]+$", w2):
            if re.search(r"(?<![a-z0-9])" + re.escape(w2) + r"(?![a-z0-9])", t):
                return str(w)
        elif w2 in t:
            return str(w)
    return ""


def _is_mirror(x: Dict) -> bool:
    from src.services.relist_ledger import norm_code
    return norm_code(x.get("seller_code")).startswith("CP-")


def _rules():
    from src.services import risk_gate as RG
    knife = []
    for c in (RG.tokens().get("cert") or []):
        if isinstance(c, dict) and c.get("key") == "knife":
            knife = list(c.get("names") or [])
    brands = [b for b in RG.active_blacklist() if str(b).strip().lower() not in BRAND_EXCEPT]   # 허용 목록 반영(등록과 같은 목록)
    return knife, brands


def _margin(row: Dict, ours: Optional[Dict], sold: bool, ledger: Optional[Dict] = None) -> Dict:
    """지금 원가로 그 판매가의 실수령 마진(%) — 원가가 없으면 None. 소싱처 재확인가(monitor)가 있으면 그것.
    오너 11-27 11:51 ①: 우리 수집 기록에 원가가 없으면 볼트 장부(오너 입력 먼저)의 원가 — 출처를 그 장부 이름으로 적는다."""
    from src.price import calc_sell_price, landed_cost_krw, net_margin_pct, target_margin_pct
    floor = SOLD_FLOOR_PCT if sold else float(target_margin_pct((ours or {}).get("ex")))
    out = {"cost": None, "currency": "", "cost_src": "", "margin": None, "floor": floor, "policy_price": None}
    ex = (ours or {}).get("ex") or {}
    mon = ex.get("monitor") if isinstance(ex.get("monitor"), dict) else {}
    cost, src = (mon.get("current_price"), "소싱처 재확인") if mon.get("current_price") else (ex.get("price"), "수집 때")
    cur = str(ex.get("currency") or "")
    if ledger and ledger.get("cost") and (ledger.get("src") in ("오너 입력", "소싱처 실측", "품번 일치(공식몰)", "이름+사진 일치(공식몰)")
                                          or not (cost and cur)):
        from src.services.relist_ledger import src_label
        cost, cur, src = ledger["cost"], str(ledger.get("currency") or ""), src_label(ledger) or "볼트 장부"
    if not (cost and cur):
        if (ledger or {}).get("cost_doubt"):                      # 12-04 별건: 거꾸로 계산한 원가는 뺐다 — 화면에 그렇게 적는다
            out["cost_note"] = str(ledger["cost_doubt"])
        return out
    try:
        c = Decimal(str(cost).replace(",", ""))
        if c <= 0 or not cur:
            return out
    except Exception:                                              # noqa: BLE001
        return out
    out.update(cost=float(c), currency=cur, cost_src=src)
    # 오너 11-28 감독 2: 현재가를 아직 못 잰 원가는 그렇다고 적는다 — 「원가: 장부(날짜) · 현재가 미확인」
    live = src in ("소싱처 재확인", "오너 입력") or str(src).startswith(("소싱처 실측", "품번 일치", "이름+사진 일치"))
    out["cost_live"] = live
    if not live:
        when = str((ledger or {}).get("updated") or "")[:10] if ledger and ledger.get("cost") and src != "수집 때" else ""
        out["cost_note"] = f"원가: {src}({when or '날짜 없음'}) · 현재가 미확인"
    if domestic_krw(out):
        out["cost_note"] = " · ".join(filter(None, (out.get("cost_note"), DOMESTIC_HOLD)))
        # 배송비 원자료는 보존하되 해외 직구 식(실측·기본 운임 모두)은 적용하지 않는다.
        for key in ("ship_krw", "ship_src", "ship_at"):
            if (ledger or {}).get(key) is not None:
                out[key] = ledger[key]
        return out
    try:
        ship = (ledger or {}).get("ship_krw")
        if ship is not None:
            # 감독 12-15 14:25 편지 1·2: 줄별로 잰 해외배송이 있으면 오너 정책 식(카드 1.02 · 관부가세 150/200 USD 18% 또는 화면의 수입 예치금)
            from src.price import loss_raise_margin_pct, policy_landed_cost_krw, policy_sell_price
            landed = policy_landed_cost_krw(c, cur, ship, duty_krw=(ledger or {}).get("duty_krw"))
            if (ledger or {}).get("duty_krw") is not None:
                out["duty_krw"] = float(ledger["duty_krw"])
            out.update(ship_krw=float(ship), ship_src=str((ledger or {}).get("ship_src") or "운임 실측"), ship_at=str((ledger or {}).get("ship_at") or ""))
            out["loss_price"] = int(policy_sell_price(landed, "smartstore", loss_raise_margin_pct()))
        else:
            landed = landed_cost_krw(c, cur)
            out["ship_unknown"] = True                              # 해외배송을 줄별로 못 잰 줄 — 마진은 예전 식(기본 운임) 값이라 판매중 값 맞추기에서 뺀다
        m = net_margin_pct(Decimal(str(row.get("sale_price") or 0)), landed, "smartstore")
        out["margin"] = None if m is None else float(round(m, 1))
        out["policy_price"] = (int(policy_sell_price(landed, "smartstore", float(target_margin_pct(ex)))) if ship is not None
                               else int(calc_sell_price(c, cur, "smartstore", float(target_margin_pct(ex)))))
    except Exception as exc:                                       # noqa: BLE001 — 계산 못 하면 원가 미확인과 같게(지어내지 않음)
        logger.warning("[셰고가 재개] 마진 계산 실패 %s: %s", row.get("channel_no"), exc)
        out["cost"] = None
    return out


def _photo_small(row: Dict, up, size_of) -> Optional[bool]:
    """사진 전부 500px 미만인가 — 대표가 500 이상이면 False, 작으면 그 상품 사진을 더 읽어 확인. 못 재면 None."""
    rep = size_of(row.get("rep_image")) if row.get("rep_image") else {"why": "주소 없음"}
    if rep.get("long_side") is None:
        return None
    if int(rep["long_side"]) >= 500:
        return False
    got = up._api_request("GET", f"/v2/products/channel-products/{row['channel_no']}") if up else {}
    imgs = ((got or {}).get("originProduct") or {}).get("images") or {} if isinstance(got, dict) else {}
    for o in imgs.get("optionalImages") or []:
        s = size_of((o or {}).get("url"))
        if s.get("long_side") and int(s["long_side"]) >= 500:
            return False
    return True


_BUILD_KEY = "smartstore_relist:build:{}"
PHOTO_WORKERS = 2                          # 오너 11-27: 켤 후보만 · 동시 2 · 머리 바이트만
PHOTO_SAVE_EVERY = 20


_BRIEF_KEYS = ("state", "phase", "progress", "stalled", "idle_sec", "started_at", "heartbeat_at", "error", "rss_peak_mb",
               "result", "finished_at", "steps")


def build_state(store: str) -> Dict:
    """화면용 요약 — 줄에는 판매중지 행 전부가 들어 있어(중간 단계) 그건 빼고 진행만."""
    from src.services import durable_job as DJ
    st = DJ.status(_BUILD_KEY.format(store))
    return {k: st.get(k) for k in _BRIEF_KEYS if k in st}


STALE_REG_MONTHS = ("05", "06")


def cost_date(mg: Dict, L: Optional[Dict], o: Optional[Dict]) -> str:
    """판정에 쓴 원가의 날짜(YYYY-MM-DD) — 장부 원가면 장부 「updated」, 우리 수집 기록이면 수집한 날. 모르면 빈칸."""
    src = str(mg.get("cost_src") or "")
    if L and L.get("cost") and src not in ("수집 때", "소싱처 재확인"):
        return str(L.get("updated") or "")[:10]
    if src == "수집 때":
        return str((o or {}).get("at") or "")[:10]
    return ""


def cost_age_days(mg: Dict, L: Optional[Dict], o: Optional[Dict], *, today: Optional[str] = None) -> Optional[int]:
    d = cost_date(mg, L, o)
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", d):
        return None
    try:
        t = datetime.fromisoformat(today) if today else datetime.now(timezone.utc)
        return (t.replace(tzinfo=None) - datetime.fromisoformat(d)).days
    except ValueError:
        return None


def _stale_unmeasured(x: Dict) -> int:
    """5~6월 등록분인데 현재가를 아직 못 잰 줄이면 1(같은 단계 안에서 뒤로) — 오너 11-28 감독 2."""
    reg = str(x.get("reg") or "")
    return 1 if (reg[5:7] in STALE_REG_MONTHS and not x.get("cost_live")) else 0


PRICE_RATIO_MIN, PRICE_RATIO_MAX = 0.5, 2.0


def price_ratio(L: Optional[Dict]) -> Optional[float]:
    """실측 원가 ÷ 옛 장부 원가(원화로 맞춰) — 둘 다 있을 때만. 환율 표 밖 통화면 None(판정 안 함)."""
    pv = (L or {}).get("prev") if isinstance((L or {}).get("prev"), dict) else None
    if not (pv and L.get("cost") and pv.get("cost")):
        return None
    try:
        from src.price import _build_fx_rates, _to_krw
        fx = _build_fx_rates()
        a = Decimal(str(_to_krw(Decimal(str(L["cost"])), str(L.get("currency") or ""), fx)))
        b = Decimal(str(_to_krw(Decimal(str(pv["cost"])), str(pv.get("currency") or ""), fx)))
        return None if b <= 0 else float(a / b)
    except Exception:                                              # noqa: BLE001
        return None


def _ctx_brands(name: str, category: str, brands) -> List[str]:
    from src.services.risk_gate import context_brands
    return context_brands(name, brands, context=category)


#: 오너 11-29 감독 3: 켤 것 중 품목 주의(향수·캔들·화장품·건강식품) — 등록에선 「주의」(막지 않음) · 판매 재개에 걸지는 오너 결정
_POLICY_CATS = (("향수", ("향수",), ("eau de parfum", "eau de toilette", "edp", "edt", "parfum", "오 드 퍼퓸", "오드퍼퓸", "퍼퓸", "향수", "cologne")),
                ("캔들·향초", ("캔들", "향초"), ("candle", "캔들", "향초")),
                ("건강식품", ("건강식품", "건강기능"), ("건강기능식품", "건기식", "영양제", "supplement")),
                ("화장품", ("화장품",), ()))


def policy_cat(name: str, category: str) -> str:
    """품목 주의 묶음 — 네이버 카테고리 먼저, 없으면 이름 낱말(EDP · Eau de Parfum · 오 드 퍼퓸 …)."""
    cat = str(category or "")
    for lab, cats, _w in _POLICY_CATS:
        if any(c in cat for c in cats):
            return lab
    low = str(name or "").lower()
    for lab, _c, words in _POLICY_CATS:
        if any(re.search(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])", low) for w in words):
            return lab
    return ""


def policy_on(rows) -> Dict:
    out, by = [], {}
    for x in rows or []:
        if x.get("action") != "on":
            continue
        lab = policy_cat(x.get("name") or "", x.get("category") or "")
        if lab:
            by[lab] = by.get(lab, 0) + 1
            out.append({"channel_no": x.get("channel_no"), "name": str(x.get("name") or "")[:80], "category": str(x.get("category") or "")[:60],
                        "group": lab, "by": "카테고리" if any(c in str(x.get("category") or "") for c in dict((a, b) for a, b, _ in _POLICY_CATS)[lab]) else "이름 낱말"})
    return {"n": len(out), "by": by, "rows": out}


_ML_NAME = re.compile(r"(\d+(?:\.\d+)?)\s*ml\b", re.I)
_ML_URL = re.compile(r"(?<![0-9])(\d+(?:-\d+)?)-?ml(?![a-z])", re.I)
_SAMPLE_URL = re.compile(r"sample|vial|tester|miniature|travel-size|discovery-set", re.I)


def live_mismatch(name: str, url: str) -> str:
    """실측한 소싱처 주소가 그 상품이 아닌 꼴 — 견본(sample·vial)이거나 용량(ml)이 상품명과 다르면 사유, 아니면 빈 글자.
    오너 11-29 감독 3: 「MEMO Odéon 30ml」을 `…odeon-luxurious-vial-sample-5ml`(28 USD)로 잰 줄."""
    path = str(url or "").split("?")[0].lower()
    nm = str(name or "")
    if _SAMPLE_URL.search(path) and not _SAMPLE_URL.search(nm):
        return "실측 주소가 견본(sample·vial)"
    a = {m.replace(".0", "") for m in _ML_NAME.findall(nm)}
    b = {m.replace("-", ".") for m in _ML_URL.findall(path)}
    if a and b and not (a & b):
        return f"용량 다름(상품 {'/'.join(sorted(a))}ml · 실측 주소 {'/'.join(sorted(b))}ml)"
    return ""


def _drop_mismatched_live(r: Dict, L: Optional[Dict]) -> Optional[Dict]:
    """실측 줄이 다른 상품(견본·용량 다름)이면 그 실측은 버리고 옛 장부 원가로 — 「현재가 미확인」(지어내지 않음)."""
    from src.services.relist_ledger import _base_src
    if not (L and L.get("cost") and _base_src(L.get("src")) in ("소싱처 실측", "품번 일치")):
        return L
    why = live_mismatch(r.get("name") or "", L.get("url") or "")
    if not why:
        return L
    pv = L.get("prev") if isinstance(L.get("prev"), dict) else None
    out = {k: v for k, v in L.items() if k not in ("cost", "currency", "src", "prev", "src_state")}
    if pv:
        out.update(cost=pv["cost"], currency=pv.get("currency", ""), src=pv.get("src", ""), updated=pv.get("updated", ""))
    out["live_dropped"] = why
    return out


def _judge_row(r: Dict, o: Optional[Dict], s: Dict, knife, brands, theme, L: Optional[Dict] = None) -> Dict:
    """한 줄 판정(사진 빼고) — 사유·마진·켤 순서 단계. 사진은 켤 후보에만 따로 잰다.
    `L` = 볼트 장부 줄(오너 11-27 11:51 — 원가·소싱처·볼트 사유·쿠팡 판매 건수)."""
    from src.services import relist_ledger as RL
    L = _drop_mismatched_live(r, L)
    s = {"ss": int(s.get("ss") or 0), "cp": max(int(s.get("cp") or 0), int((L or {}).get("cp_sold") or 0))}
    sold = (s["ss"] + s["cp"]) > 0
    mg = _margin(r, o, sold, L)
    why = []
    if (k := _words_hit(r["name"], knife)):
        why.append(("knife", k))
    if (k := _words_hit(r["name"], LENS_WORDS)):
        why.append(("lens", k))
    from src.services.risk_gate import blacklist_words as _bl_words   # 등록 사전검증과 같은 규칙(호환 액세서리 자리는 빼고)
    _bw = [w for w in _bl_words(r["name"], brands, context=r.get("category") or "")
           if _words_hit(r["name"], [w]) or w in _ctx_brands(r["name"], r.get("category") or "", brands)]
    if _bw:
        # 오너 11-28 08:34: 골프·고가 의류 브랜드는 브랜드째 막고 사유를 따로(「브랜드 차단(골프/고가 의류)」)
        from src.services.risk_gate import brand_group as _bgroup
        _g = _bgroup(_bw[0])
        why.append(({"golf": "brand_golf", "apparel": "brand_apparel"}.get(_g, "brand"), _bw[0]))
    ex = (o or {}).get("ex") or {}
    rej = [u for u in (ex.get("uploaded") or []) if isinstance(u, dict) and ((u.get("review") or {}).get("state") == "rejected")]
    if ex.get("risk_skip") or rej or ex.get("takedowns"):
        why.append(("ours_reject", (ex.get("risk_skip") or {}).get("reason") if isinstance(ex.get("risk_skip"), dict) else
                    ("반려: " + str(((rej[0].get("review") or {}).get("comment")) or "")[:60] if rej else "「이 마켓에서 내리기」 기록")))
    from src.services.risk_gate import rejected_match, rejected_line
    _rj = rejected_match(str((o or {}).get("url") or (L or {}).get("url") or ""),
                         [r.get("channel_no"), r.get("origin_no"), r.get("seller_code")])
    if _rj:                                                        # 오너 11-27 15:18 0-2: 반려·소명 났던 그 상품만 — 「반려 이력(날짜·사유)」
        why.append(("rejected_hist", rejected_line(_rj) or "반려·소명 이력"))
    if (hv := RL.hard_vault_reason(L)):
        why.append(("vault_hard", f"{hv}{(' · ' + L['vault_job']) if L.get('vault_job') else ''}"))
    if (pr := price_ratio(L)) is not None and not (PRICE_RATIO_MIN <= pr <= PRICE_RATIO_MAX):
        # 오너 11-29 감독 3: 실측 가격이 옛 장부 원가의 0.5~2배 밖이면 다른 상품(샘플·리필·묶음)을 잰 것일 수 있다 — 켜지 않는다
        pv = L["prev"]
        why.append(("price_odd", f"실측 {L['cost']:g} {L.get('currency', '')} ÷ 장부 {pv['cost']:g} {pv.get('currency', '')}"
                                 f"({str(pv.get('src') or '')[:12]}) = {pr:.2f}배"))
    if (L or {}).get("src_state") in ("soldout", "gone"):          # 오너 11-27 15:18 0-3: 소싱처 현재가 확인에서 품절·단종
        why.append(("src_soldout", f"소싱처 실측 {'품절' if L['src_state'] == 'soldout' else '내려감'}({str(L.get('updated') or '')[5:10]})"))
    mon = ex.get("monitor") if isinstance(ex.get("monitor"), dict) else {}
    if mon.get("in_stock") is False or str(mon.get("change") or "") in ("soldout", "gone", "removed"):
        why.append(("src_soldout", str(mon.get("summary") or "품절")))
    code = RL.norm_code(r.get("seller_code"))
    has_url = bool(str((o or {}).get("url") or "").startswith("http") or (L or {}).get("url"))
    if mg["cost"] is not None and not o:
        pass                                                       # 볼트 장부에서 원가를 찾았다 — 원본 기록 없음·미러는 사유가 아니다
    elif not o and code.startswith("CP-"):
        # 오너 11-27 ⑤ 표본 검수: 1,679건 전부 「원본 주소 없음」이었다 — 대부분 오라클이 쿠팡에서 옮겨 깐 미러라 우리 수집 기록에 없다.
        #   원본이 없는 게 아니라 **앱이 못 읽는 장부**에 있다 — 사유를 그렇게 말한다(원가 미확인이라 켜지 않는 건 그대로).
        why.append(("mirror", f"쿠팡 {code} 미러 — 원가가 우리 기록·볼트 장부에 없어요(「원가 넣기」로 이 줄만 다시 판정)"))
    elif not o or not has_url:
        why.append(("no_source", "우리 수집 기록에 원본 주소가 없어요" if not o else "원본 주소 없음"))
    if mg["cost"] is not None and not o and "이름" in str(mg.get("cost_src") or "") and "사진" not in str(mg.get("cost_src") or ""):
        # 오너 11-27 15:18 0-3: 이름만으로 맞춘 원가는 따로 — 틀린 상품의 원가로 켜지 않는다(오너가 확인하고 골라 켤 수 있음)
        why.append(("cost_name_only", f"{mg['cost_src']} · {mg['cost']:g} {mg['currency']}"))
    if mg["cost"] is None:
        if o:
            why.append(("cost_unknown", ""))
    elif domestic_krw(mg):
        why.append(("domestic_krw", ""))
    elif mg["margin"] is None or mg["margin"] < mg["floor"]:
        why.append(("margin_low", f"{mg['margin']}% < {mg['floor']:g}%"))
    if mg["cost"] is not None and not mg.get("cost_live"):
        age = cost_age_days(mg, L, o)
        if age is not None and age > COST_STALE_DAYS:
            why.append(("cost_stale", f"원가 날짜 {age}일 전({cost_date(mg, L, o)}) · 오늘 실측 없음"))
    name_l = (r["name"] + " " + r["category"]).lower()
    tier = 1 if sold else (3 if any(str(w).lower() in name_l for w in theme) else 4)
    pp = mg["policy_price"]
    try:
        sp = int(float(r.get("sale_price") or 0))
    except (TypeError, ValueError):
        sp = 0
    return {**r, "item_id": (o or {}).get("item_id", ""), "sold_ss": s["ss"], "sold_cp": s["cp"], "views": None,
            "cost": mg["cost"], "currency": mg["currency"], "cost_src": mg["cost_src"], "margin": mg["margin"],
            "cost_live": bool(mg.get("cost_live")),
            "cost_note": (f"실측 버림 — {L['live_dropped']} · " if (L or {}).get("live_dropped") else "") + str(mg.get("cost_note") or ""),
            "vault_reason": str((L or {}).get("vault_reason") or ""), "vault_job": str((L or {}).get("vault_job") or ""),
            # 12-02 오후 감독 2: 인상 30%↑ 줄의 「값이 틀렸나」 판정 재료 — 실측 ÷ 장부 옛 원가 · 실측이 어떻게 골랐나(변형 최고 원가 등)
            "price_ratio": price_ratio(L), "cost_via": str((L or {}).get("via") or "")[:60],
            "prev_currency": str((((L or {}).get("prev") or {}) if isinstance((L or {}).get("prev"), dict) else {}).get("currency") or ""),
            "src_url": str((o or {}).get("url") or (L or {}).get("url") or "")[:300],
            "src_title": str((L or {}).get("title") or "")[:160],          # 12-03 감독 1: 실측 주소 상품명(묶음·세트 판정)
            "url_by_name": bool((L or {}).get("url_by_name")),              # 12-03 오후 감독 2: 실측 주소를 이름으로만 찾음(같은 상품 대조 전)
            "owner_ok": bool(r.get("owner_ok")),
            "floor": mg["floor"], "policy_price": pp,
            # 감독 12-15 14:25 편지 1·2: 줄별 해외배송(있을 때) · 못 잰 줄 표시 · 손해일 때 올릴 값(27%)
            "ship_krw": mg.get("ship_krw"), "ship_src": str(mg.get("ship_src") or ""), "ship_at": str(mg.get("ship_at") or ""),
            "duty_krw": mg.get("duty_krw"), "ship_unknown": bool(mg.get("ship_unknown")), "loss_price": mg.get("loss_price"),
            # 오너 12-01 감독 3: 마진 미달 줄 — 하한을 채우는 판매가(지금 손계산식 그대로 · 100원 올림) · 지금가 대비 인상 폭
            **_fit(mg, sp),
            "price_diff": (pp is not None and sp > 0 and abs(pp - sp) / sp >= 0.01),
            "our_reason": "기록 없음" if not (ex.get("takedowns") or ex.get("risk_skip") or rej) else
                          (dict(why).get("ours_reject") or "기록 있음"),
            "photo_small": None, "tier": tier, "exclude": [k for k, _ in why], "exclude_detail": [d for _, d in why]}


def _fit(mg: Dict, sale: int) -> Dict:
    """마진 하한(`floor`)을 채우는 판매가 — `calc_sell_price`(등록 판매가와 같은 식: 관부가세·배송·수수료 포함) → 100원 올림.
    원가가 없거나 마진이 이미 하한 이상이면 빈칸."""
    if domestic_krw(mg) or mg.get("cost") is None or mg.get("margin") is None or mg["margin"] >= mg["floor"] or sale <= 0:
        return {"fit_price": None, "fit_up": None, "fit_pct": None}
    try:
        from src.price import calc_sell_price
        if mg.get("ship_krw") is not None:
            # 줄별 운임이 있는 줄은 같은 정책 식으로 하한을 채우는 값(「값 올려 켜기」 후보용 — 판매중 줄은 ss_sale_margin 이 손해일 때만 27% 값으로 바꾼다)
            from src.price import policy_landed_cost_krw, policy_sell_price
            fp = int(policy_sell_price(policy_landed_cost_krw(mg["cost"], mg["currency"], mg["ship_krw"], duty_krw=mg.get("duty_krw")),
                                       "smartstore", float(mg["floor"])))
        else:
            fp = int(calc_sell_price(mg["cost"], mg["currency"], "smartstore", float(mg["floor"])))
    except Exception:                                              # noqa: BLE001 — 못 내면 빈칸(지어내지 않음)
        return {"fit_price": None, "fit_up": None, "fit_pct": None}
    fp = -(-fp // 100) * 100
    return {"fit_price": fp, "fit_up": fp - sale, "fit_pct": round((fp - sale) / sale * 100, 1)}


_DUP_TAG = re.compile(r"\[[^\]]*\]|\([^)]*\)")


def dup_key(name: str) -> str:
    t = _DUP_TAG.sub(" ", str(name or "").lower().replace("&amp;", "&"))
    return re.sub(r"[^0-9a-z가-힣]+", "", t)


def rereg_channels(store: str) -> Dict[str, Dict]:
    """12-02 감독 7: 「다시 등록」 묶음 줄(네일아트 반려용품 · 보드게임 기본 리프 · 쟁반 TRAYVAX — 손검수로 대분류 틀림) → 켤 목록에서
    「카테고리 확인 필요」로 뺀다. 고코스모스 켤 11줄 중 7줄이 이 묶음이었다(쿠팡 예측 다리 전수는 이 줄들을 확신으로 못 잡음).
    다시 등록 목록을 아직 안 만들었으면 카테고리 고칠 목록(redo·none)에서 같은 묶음 규칙으로. 못 읽으면 빈 사전."""
    try:
        from src.services import ss_reregister as RR
        rows = RR.plan(store).get("rows")
        if rows is None:
            from src.services import ss_category_fix as CF
            cf = CF.plan(store)
            rows = [dict(r, group=RR.group_of(r)) for r in list(cf.get("redo") or []) + list(cf.get("none") or [])]
    except Exception as exc:                                       # noqa: BLE001
        logger.warning("[재개 목록] 다시 등록 묶음 못 읽음(계속): %s", exc)
        return {}
    out = {}
    for r in rows or []:
        c, g = str(r.get("channel_no") or ""), str(r.get("group") or "")
        if not c or not g:
            continue
        out[c] = {"now": str(r.get("now") or ""), "want_root": str(r.get("to_path") or "").split(">")[0].strip() or "다시 등록",
                  "suggest_id": str(r.get("to_id") or ""), "suggest_path": str(r.get("to_path") or ""),
                  "why": "다시 등록 묶음 — " + RR.GROUP_KO.get(g, g), "src": "rereg"}
    return out


def _same_group(x: Dict) -> Optional[Dict]:
    """12-02 오후 감독 7: 손검수 목록 밖이어도 그 줄 자기 카테고리가 다시 등록 묶음 규칙(보드게임 기본 리프 · 쟁반에 앉은 TRAYVAX)에
    걸리면 「카테고리 확인 필요」. 운영 12-02 05:50 고코스모스 켤 20줄 중 8줄이 이 형제 줄(TRAYVAX Venture 4 · 에델크로네·아웃인·
    토라스·ONO 보드게임 4)이었다. 반려 네일아트 묶음은 소싱처 단서가 있어야 해서 여기서 안 건다."""
    try:
        from src.services import ss_reregister as RR
        g = RR.group_of({"now": x.get("category"), "name": x.get("name")})
    except Exception:                                              # noqa: BLE001
        return None
    if g not in ("boardgame", "trayvax"):
        return None
    return {"now": str(x.get("category") or ""), "want_root": "다시 등록(같은 묶음 규칙)", "suggest_id": "", "suggest_path": "",
            "why": "다시 등록 묶음과 같은 규칙(손검수 목록 밖) — " + RR.GROUP_KO.get(g, g), "src": "rereg_rule"}


def _apply_census(store: str, judged: List[Dict], cr: Optional[Dict] = None, bad: Optional[Dict] = None) -> str:
    """오너 11-30 감독 1·3: 출고지 전수 집계 줄로 — 줄마다 출고지(국내·해외) · 같은 상품이 판매중이면 「중복」 · 카테고리 어긋남이면
    「카테고리 확인 필요」. 집계가 없으면 출고지 「모름」으로 두고 그렇다고 말한다(지어내지 않음)."""
    from src.services import ss_address_audit as A
    cr = cr if cr is not None else A.census_rows(store)
    if not cr.get("ok"):
        for x in judged:
            x["ship"], x["ship_id"] = "unknown", ""
        return cr.get("why") or "출고지 집계 없음"
    by_origin = {t["o"]: t for t in cr["rows"]}
    sale = [t for t in cr["rows"] if t.get("s") == "SALE"]
    sale_name = {dup_key(t.get("n")): t.get("c") for t in sale if dup_key(t.get("n"))}
    sale_code = {str(t.get("k")).strip(): t.get("c") for t in sale if str(t.get("k") or "").strip()}
    if bad is None:
        try:
            from src.services import ss_category_audit as CA
            bad = {r["channel_no"]: r for r in (CA.audit(store, cr=cr, limit=10 ** 6).get("rows") or [])}
        except Exception as exc:                                   # noqa: BLE001
            logger.warning("[재개 목록] 카테고리 전수 실패(계속): %s", exc)
            bad = {}
        try:                                                       # 12-01 감독 2: 반려동물 말고 전부 — 쿠팡 예측 다리 전수의 확신한 어긋남도
            from src.services import ss_category_scan as CS
            for c, r in CS.bad_channels(store).items():
                bad.setdefault(c, r)
        except Exception as exc:                                   # noqa: BLE001
            logger.warning("[재개 목록] 카테고리 전수(다리) 못 읽음(계속): %s", exc)
        for c, r in rereg_channels(store).items():                 # 12-02 감독 7: 다시 등록 묶음(손검수로 대분류 틀림) — 켜지 말고 다시 등록
            bad.setdefault(c, r)
    oid =(cr.get("overseas_ids") or [""])[0] if len(cr.get("overseas_ids") or []) == 1 else ""
    try:                                                           # 12-02 감독 3: 다시 등록으로 대체된 옛 줄 — 켤 목록·중복 판정에서 영구히 뺀다
        from src.services import ss_reregister as _RR
        repl = _RR.replaced(store)
    except Exception:                                              # noqa: BLE001
        repl = {}
    try:
        from src.services import ss_rep_photo as _RP
        rep_bad = _RP.bad_channels(store)
    except Exception:                                              # noqa: BLE001
        rep_bad = {}
    for x in judged:
        if str(x.get("channel_no") or "") in repl:
            x["exclude"].append("replaced")
            x["exclude_detail"].append(f"새 줄로 다시 등록됨(채널 {repl[str(x['channel_no'])].get('new_channel_no')})")
            continue
        t = by_origin.get(x.get("origin_no")) or {}
        x["ship_id"] = t.get("sh") or ""
        x["ship"] = A.ship_scope(x["ship_id"], cr)
        x["switch_to"] = oid if (store in SWITCH_ON_RESUME and x["ship"] == "domestic" and oid) else ""
        same = sale_code.get(str(x.get("seller_code") or "").strip()) or sale_name.get(dup_key(x.get("name")))
        if same:
            x["exclude"].append("dup_selling")
            x["exclude_detail"].append(f"같은 상품이 판매중(채널 {same})")
        if str(x.get("channel_no") or "") in rep_bad:          # 12-02 오후 감독 4: 안내 카드 사진으로 켜지 않게(고치면 풀림)
            x["exclude"].append("rep_check")
            x["exclude_detail"].append(str(rep_bad[str(x["channel_no"])].get("why") or "대표 사진이 상품이 아님")[:120])
        b = bad.get(x.get("channel_no")) or _same_group(x)
        if b:
            x["exclude"].append("cat_check")
            x["exclude_detail"].append(f"{b['now']} → {b['want_root']}" + (f" · 제안 {b['suggest_path']}" if b.get("suggest_id") else ""))
    return ""


def needs_authority(x: Dict) -> bool:
    """이 줄을 켜려면 해외상품 판매권한이 필요한가 — 해외 출고지 줄 · 켤 때 해외 출고지로 맞출 줄 · 출고지 모름(보수적으로)."""
    return x.get("ship") != "domestic" or bool(x.get("switch_to"))


def _advance(store: str, rec: Dict, deadline: float, *, up, size_of, now_count=None, save=None) -> Dict:
    """목록 만들기 한 걸음 — 단계(fetch → judge → photos → final)와 커서를 rec에 적는다. `save(rec)`는 100건마다 부른다.
    읽기만(마켓 전송 0). 끝나면 `plan(store)`에 결과 · rec.state=done."""
    from src.seller_console import smartstore_routing as R
    save = save or (lambda _r: None)
    phase = rec.get("phase") or "fetch"
    if phase == "fetch":
        rows = rec.setdefault("fetched", [])
        while time.time() < deadline:
            page = int(rec.get("page_next") or 1)
            if page > MAX_PAGES:
                rec["phase"] = "judge"
                break
            res = up._api_request("POST", "/v1/products/search",
                                  data={"productStatusTypes": ["SUSPENSION"], "page": page, "size": PAGE_SIZE})
            if not isinstance(res, dict) or "error" in res:
                rec["fetch_error"] = str((res or {}).get("error") if isinstance(res, dict) else res)[:300]
                rec["phase"] = "judge"
                break
            rec["total"] = res.get("totalElements", rec.get("total"))
            contents = res.get("contents") or []
            for c in contents:
                for ch in (c or {}).get("channelProducts") or []:
                    if str(ch.get("statusType") or "SUSPENSION") != "SUSPENSION":
                        continue
                    rows.append({
                        "origin_no": str((c or {}).get("originProductNo") or ch.get("originProductNo") or ""),
                        "channel_no": str(ch.get("channelProductNo") or ""), "name": str(ch.get("name") or ""),
                        "sale_price": ch.get("discountedPrice") or ch.get("salePrice"), "list_price": ch.get("salePrice"),
                        "reg": str(ch.get("regDate") or ""), "modified": str(ch.get("modifiedDate") or ""),
                        "rep_image": str(((ch.get("representativeImage") or {}).get("url")) or ""),
                        "stock": ch.get("stockQuantity"), "category": str(ch.get("wholeCategoryName") or ""),
                        # 오너 11-27 ⑤: 오라클 미러(쿠팡→스스)는 판매자 관리 코드 `CP-<쿠팡 상품번호>`를 남긴다 — 원본·원가는 쿠팡 장부
                        "seller_code": str(ch.get("sellerManagementCode") or (c or {}).get("sellerManagementCode") or "")})
            rec["page_next"] = page + 1
            rec["progress"] = {"n": len(rows), "total": rec.get("total"), "label": f"판매중지 읽는 중 {len(rows):,}/{int(rec.get('total') or 0):,}"}
            save(rec)                                              # 100건(한 쪽)마다 저장 — 재시작 뒤 이 쪽부터
            if len(contents) < PAGE_SIZE:
                rec["phase"] = "judge"
                break
        return rec
    if phase == "judge":
        limit = int(R.rules().get("limit") or 1000)
        if now_count is None:
            now_count = up.count_products(["SALE", "WAIT", "OUTOFSTOCK"])
        room = None if now_count is None else max(0, limit - int(now_count))
        status_counts = {}
        for _s in ("SALE", "WAIT", "OUTOFSTOCK", "SUSPENSION", "CLOSE", "PROHIBITION"):
            try:
                status_counts[_s] = up.count_products([_s])
            except Exception:                                      # noqa: BLE001 — 못 세면 비움(지어내지 않음)
                status_counts[_s] = None
        ours = _ours_index(store)
        sales = _sales_index(ours)
        knife, brands = _rules()
        theme = [str(w) for w in (((R.rules().get("stores") or {}).get(store) or {}).get("keywords") or [])]
        from src.services import relist_ledger as RL
        led = RL.index(store)
        judged = [_judge_row(r, ours.get(r["channel_no"]), sales.get(r["channel_no"], {"ss": 0, "cp": 0}), knife, brands, theme,
                             RL.find(led, r)) for r in rec.get("fetched") or []]
        rec["ledger"] = RL.summary(store)
        rec["census_note"] = _apply_census(store, judged)
        apply_drops(store, judged)
        elig = [x for x in judged if not x["exclude"]]
        # 오너 11-28 감독 2: 5~6월 등록분은 원가가 오래됐다 — 같은 단계 안에서 현재가를 잰 줄을 앞에(못 잰 줄은 뒤로)
        elig.sort(key=lambda x: (x["tier"], _stale_unmeasured(x), -(x["sold_ss"] + x["sold_cp"]), _neg(x["reg"])))
        rec.update(rows=judged, fetched=[], elig=[x["channel_no"] for x in elig], photo_i=0, on=[], limit=limit,
                   now_count=now_count, room=room, status_counts=status_counts, phase="photos",
                   complete=(not rec.get("fetch_error")) and rec.get("total") is not None and len(judged) >= int(rec["total"]))
        rec["progress"] = {"n": 0, "total": len(elig) if room is None else min(len(elig), room),
                           "label": f"판정 끝 — 켤 후보 사진 확인 0/{len(elig) if room is None else min(len(elig), room):,}"}
        save(rec)
        return rec
    if phase == "photos":
        by = {x["channel_no"]: x for x in rec.get("rows") or []}
        elig, on, room = rec.get("elig") or [], rec.setdefault("on", []), rec.get("room")
        want = len(elig) if room is None else min(len(elig), int(room))
        with ThreadPoolExecutor(max_workers=PHOTO_WORKERS) as pool:
            while time.time() < deadline and len(on) < want and int(rec.get("photo_i") or 0) < len(elig):
                i = int(rec.get("photo_i") or 0)
                need = want - len(on)
                batch = [by[c] for c in elig[i:i + max(1, min(PHOTO_WORKERS, need))] if c in by]
                res = list(pool.map(lambda r: _photo_small(r, up, size_of), batch))
                for r, sm in zip(batch, res):
                    r["photo_small"] = sm
                    if sm is True:
                        r["exclude"] = ["photos_small"]
                        r["exclude_detail"] = [""]
                    elif len(on) < want:
                        on.append(r["channel_no"])
                rec["photo_i"] = i + len(batch)
                rec["progress"] = {"n": len(on), "total": want, "label": f"켤 후보 사진 확인 {len(on):,}/{want:,}(확인 {rec['photo_i']:,}건)"}
                if rec["photo_i"] // PHOTO_SAVE_EVERY != i // PHOTO_SAVE_EVERY:
                    save(rec)                                      # 줄이 1MB 안팎이라 20장마다만 저장(재시작 땐 최대 20장 다시 잼)
        if len(on) >= want or int(rec.get("photo_i") or 0) >= len(elig):
            rec["phase"] = "final"
        return rec
    # final — 예전 build()와 같은 모양의 결과
    rows = rec.get("rows") or []
    on_ids = set(rec.get("on") or [])
    order = {c: i for i, c in enumerate(rec.get("elig") or [])}
    by_reason: Dict[str, int] = {}
    for x in rows:
        if x["channel_no"] in on_ids:
            x["action"] = "on"
            continue
        x["action"] = "skip"
        if not x["exclude"]:
            x["exclude"] = ["no_room"]
            x["exclude_detail"] = ["빈자리 없음 — 다음 차례"]
        for k in x["exclude"]:
            by_reason[k] = by_reason.get(k, 0) + 1
    rows.sort(key=lambda x: (x["action"] != "on", order.get(x["channel_no"], 10 ** 6)))
    out = {"store": store, "at": _now(), "secs": round(time.time() - float(rec.get("t0") or time.time()), 1),
           "complete": bool(rec.get("complete")), "total": rec.get("total"), "read": len(rows), "error": rec.get("fetch_error") or "",
           "limit": rec.get("limit"), "now_count": rec.get("now_count"), "room": rec.get("room"),
           "on": len(on_ids), "skip": len(rows) - len(on_ids), "by_reason": by_reason,
           "tiers": {str(t): sum(1 for x in rows if x["action"] == "on" and x["tier"] == t) for t in (1, 3, 4)},
           "price_diff": sum(1 for x in rows if x["action"] == "on" and x["price_diff"]),
           # 오너 12-01 감독 3: 마진 미달 중 값 맞추면 켤 수 있는 줄(현재가 확인된 것만 — 옛 원가 줄은 실측 들어오면 다시)
           "fit": _fit_counts(rows),
           "on_unmeasured": sum(1 for x in rows if x["action"] == "on" and not x.get("cost_live")),   # 11-28 감독 2: 현재가 미확인으로 켜는 줄
           # 오너 11-30 감독 1: 잠금은 줄 단위 — 지금 켤 수 있음(국내 출고지 · 맞추기 없음) / 권한 뒤
           "on_now": sum(1 for x in rows if x["action"] == "on" and not needs_authority(x)),
           "on_after_auth": sum(1 for x in rows if x["action"] == "on" and needs_authority(x)),
           "on_switch": sum(1 for x in rows if x["action"] == "on" and x.get("switch_to")),
           "census_note": rec.get("census_note") or "",
           "photos_checked": int(rec.get("photo_i") or 0), "rss_peak_mb": rec.get("rss_peak_mb"),
           "mirrors": sum(1 for x in rows if _is_mirror(x)),
           "ours": sum(1 for x in rows if x.get("item_id")),
           "ledger_hit": sum(1 for x in rows if not x.get("item_id") and x.get("cost") is not None),
           "ledger": rec.get("ledger") or {},
           "views_note": VIEWS_NOTE, "status_counts": rec.get("status_counts") or {}, "rows": rows}
    out["owner_ok"] = 0
    _state_set(_PLAN_KEY.format(store), out)
    from src.seller_console import smartstore_routing as R2
    rec.update(state="done", phase="done", rows=[], elig=[], on=[], result={k: v for k, v in out.items() if k != "rows"},
               progress={"n": out["on"], "total": out["on"], "label": f"끝 — 켤 {out['on']:,} · 뺄 {out['skip']:,}"},
               push={"title": f"{R2.store_label(store)} 목록 완료 — 켤 {out['on']:,} · 뺄 {out['skip']:,}",
                     "body": "눌러서 켤 것·뺄 것(사유)을 확인해요.", "path": f"/seller/admin/smartstore-relist?store={store}"})
    logger.info("[셰고가 재개] 목록 %s — 판매중지 %s 읽음 · 켤 %d · 뺄 %d · 빈자리 %s · 사진 확인 %s · %s", store, len(rows), out["on"],
                out["skip"], rec.get("room"), out["photos_checked"], by_reason)
    return rec


def _build_step(key: str, rec: Dict, deadline: float) -> Dict:
    """durable_job 걸음 — 운영 경로(네이버 키 · 머리 바이트 크기 재기)."""
    from src.services import durable_job as DJ
    from src.services.coupang_image_check import head_size
    from src.uploaders.naver_uploader import NaverSmartStoreUploader
    store = str(rec.get("store") or "")
    return _advance(store, rec, deadline, up=NaverSmartStoreUploader(account=store), size_of=head_size,
                    save=lambda r: DJ.save(key, r))


def start_build(store: str, by_uid: str = "") -> Dict:
    """「목록 만들기」 — 줄에 세우고 바로 시작(재시작돼도 틱·부팅이 저장한 쪽부터 잇는다). 이미 돌면 그대로."""
    from src.services import durable_job as DJ
    key = _BUILD_KEY.format(store)
    cur = DJ.status(key)
    if cur.get("state") == "running":
        if cur.get("stalled"):
            r = DJ.resume(key)
            return {"ok": True, "resumed": True, "started": r.get("started")}
        return {"ok": True, "already": True}
    r = DJ.begin(key, "relist_build", {"store": store, "phase": "fetch", "page_next": 1, "fetched": [], "t0": time.time(),
                                       "progress": {"n": 0, "total": None, "label": "판매중지 읽는 중 0"}}, by_uid=by_uid)
    return {"ok": True, "started": r["started"]}


def build(store: str, *, up=None, size_of: Optional[Callable] = None, now_count: Optional[int] = None) -> Dict:
    """한 번에 끝까지(시험·스크립트용) — 운영 화면은 `start_build`(줄·이어하기). 같은 걸음 함수를 쓴다."""
    if up is None:
        from src.uploaders.naver_uploader import NaverSmartStoreUploader
        up = NaverSmartStoreUploader(account=store)
    if size_of is None:
        from src.services.coupang_image_check import head_size as size_of
    rec = {"store": store, "phase": "fetch", "page_next": 1, "fetched": [], "t0": time.time(), "state": "running"}
    while rec.get("state") == "running":
        rec = _advance(store, rec, time.time() + 3600, up=up, size_of=size_of, now_count=now_count)
    return plan(store)


def _neg(s: str) -> str:
    """문자열 내림차순 정렬 키(등록일 최신 먼저)."""
    return "".join(chr(0x10FFFF - ord(ch)) for ch in str(s or ""))


def csv_text(p: Dict) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["판정", "켤순서단계", "상품번호", "원상품번호", "상품명", "판매가", "정책가", "가격다름", "우리원가", "통화", "원가출처", "마진%", "하한%",
                "마지막수정", "등록일", "우리기록사유", "판매_스스", "판매_쿠팡", "조회수", "사진전부500미만", "뺄사유",
                "관리코드", "볼트사유", "볼트작업", "소싱처주소", "오너확인"])
    for x in p.get("rows") or []:
        w.writerow(["켤 것" if x.get("action") == "on" else "뺌", x.get("tier"), x.get("channel_no"), x.get("origin_no"), x.get("name"),
                    x.get("sale_price"), x.get("policy_price") or "", "예" if x.get("price_diff") else "", x.get("cost") or "", x.get("currency"),
                    x.get("cost_src"), "" if x.get("margin") is None else x.get("margin"), x.get("floor"), x.get("modified"), x.get("reg"),
                    x.get("our_reason"), x.get("sold_ss"), x.get("sold_cp"), "모름(API 없음)",
                    {True: "예", False: "아니오"}.get(x.get("photo_small"), "못 잼"),
                    " · ".join(f"{REASON_KO.get(k, k)}{(' — ' + d) if d else ''}" for k, d in zip(x.get("exclude") or [], x.get("exclude_detail") or [])),
                    x.get("seller_code") or "", x.get("vault_reason") or "", x.get("vault_job") or "", x.get("src_url") or "",
                    "예" if x.get("owner_ok") else ""])
    return "﻿" + buf.getvalue()


# ── 오너 11-27 11:51 ②③①: 왜 0인지 · 골라 켜기 · 원가 넣기 ─────────────────────────

def recount(p: Dict) -> Dict:
    """줄을 고친 뒤 요약 숫자를 다시 센다(켤·뺄·사유별·단계·가격 다름·오너 확인)."""
    rows = p.get("rows") or []
    by: Dict[str, int] = {}
    for x in rows:
        if x.get("action") == "on":
            continue
        for k in x.get("exclude") or []:
            by[k] = by.get(k, 0) + 1
    on = [x for x in rows if x.get("action") == "on"]
    p.update(on=len(on), skip=len(rows) - len(on), by_reason=by,
             tiers={str(t): sum(1 for x in on if x.get("tier") == t) for t in (1, 3, 4)},
             price_diff=sum(1 for x in on if x.get("price_diff")), owner_ok=sum(1 for x in on if x.get("owner_ok")),
             ledger_hit=sum(1 for x in rows if not x.get("item_id") and x.get("cost") is not None))
    # 권한이 잠긴 스토어의 버튼 건수(`on_now`) 등 — 목록에 있는 칸만 같이 맞춘다(안 맞추면 「건수가 바뀌었어요」가 새로 고쳐도 되풀이된다)
    for key, ok in (("on_now", lambda x: not needs_authority(x)), ("on_after_auth", needs_authority),
                    ("on_switch", lambda x: x.get("switch_to")), ("on_unmeasured", lambda x: not x.get("cost_live"))):
        if p.get(key) is not None:
            p[key] = sum(1 for x in on if ok(x))
    return p


def why_zero(p: Dict) -> str:
    """켤 것이 0일 때 한 줄 — 가장 큰 사유를 숫자로(「1,679건 중 1,600건이 우리 기록에 없어요」)."""
    rows = p.get("rows") or []
    if not rows or int(p.get("on") or 0) > 0:
        return ""
    n = len(rows)
    no_cost = [x for x in rows if x.get("cost") is None and not x.get("item_id")]
    if len(no_cost) * 2 >= n:
        mir = sum(1 for x in no_cost if _is_mirror(x))
        return (f"{n:,}건 중 {len(no_cost):,}건이 우리 기록·볼트 장부에 원가가 없어요"
                f"(쿠팡 미러 {mir:,} · 그 밖 {len(no_cost) - mir:,}) — 원가를 모르면 켜지 않아요. "
                "줄마다 「원가 넣기」로 넣거나, 아는 상품은 골라 「켤 목록으로」.")
    by = dict(p.get("by_reason") or {})
    if not by:
        return f"{n:,}건 모두 켤 조건을 못 채웠어요."
    k, c = max(by.items(), key=lambda kv: kv[1])
    return f"{n:,}건 중 {c:,}건이 「{REASON_KO.get(k, k)}」 — 가장 큰 사유예요."


def _busy(store: str) -> str:
    from src.services import durable_job as DJ
    if DJ.status(_BUILD_KEY.format(store)).get("state") == "running":
        return "목록을 새로 만드는 중이에요 — 끝난 뒤에 고쳐 주세요(만든 목록이 덮어써요)."
    if DJ.status(_RUN_KEY.format(store)).get("state") == "running":
        return "판매 재개가 도는 중이에요 — 끝난 뒤에 고쳐 주세요."
    return ""


def owner_pick(store: str, channel_nos, by: str = "") -> Dict:
    """뺄 줄을 골라 켤 목록으로 — 사유 「오너 확인」. 도검·렌즈·금지 브랜드·볼트 반려 기록은 못 옮긴다.
    빈자리보다 많이 고르면 하나도 안 옮긴다(네이버 1,000칸 한도). 마켓에는 아무것도 안 보낸다(목록만 고침)."""
    if (b := _busy(store)):
        return {"ok": False, "error": b}
    p = plan(store)
    want = {str(c) for c in (channel_nos or []) if str(c).strip()}
    if not want:
        return {"ok": False, "error": "고른 상품이 없어요."}
    by_no = {str(x.get("channel_no")): x for x in p.get("rows") or []}
    locked, moved, missing = [], [], []
    for c in sorted(want):
        x = by_no.get(c)
        if not x:
            missing.append(c)
        elif x.get("action") == "on":
            continue
        elif set(x.get("exclude") or []) & set(LOCKED):
            locked.append({"channel_no": c, "name": str(x.get("name") or "")[:60],
                           "why": REASON_KO.get(next(k for k in x["exclude"] if k in LOCKED), "")})
        else:
            moved.append(x)
    room = p.get("room")
    on_now = sum(1 for x in p.get("rows") or [] if x.get("action") == "on")
    if room is not None and on_now + len(moved) > int(room):
        return {"ok": False, "error": f"빈자리 {int(room):,}칸인데 켤 것이 {on_now + len(moved):,}건이 돼요 — {on_now + len(moved) - int(room):,}건 덜 골라 주세요.",
                "locked": locked}
    at = _now()
    for x in moved:
        x["owner_prev"] = {"exclude": list(x.get("exclude") or []), "exclude_detail": list(x.get("exclude_detail") or []),
                           "our_reason": x.get("our_reason")}
        x.update(action="on", owner_ok=True, owner_at=at, owner_by=str(by or "")[:120], exclude=[], exclude_detail=[],
                 our_reason="오너 확인")
    recount(p)
    _state_set(_PLAN_KEY.format(store), p)
    logger.info("[셰고가 재개] %s 오너 확인 %d건 켤 목록으로 · 못 옮김 %d", store, len(moved), len(locked))
    return {"ok": True, "moved": len(moved), "locked": locked, "missing": missing, "on": p["on"], "skip": p["skip"]}


def owner_unpick(store: str, channel_nos) -> Dict:
    """오너가 옮긴 줄을 뺄 목록으로 되돌린다(원래 사유 그대로)."""
    if (b := _busy(store)):
        return {"ok": False, "error": b}
    p = plan(store)
    want = {str(c) for c in (channel_nos or [])}
    n = 0
    for x in p.get("rows") or []:
        if str(x.get("channel_no")) in want and x.get("owner_ok"):
            prev = x.pop("owner_prev", None) or {}
            x.update(action="skip", owner_ok=False, exclude=prev.get("exclude") or ["no_room"],
                     exclude_detail=prev.get("exclude_detail") or [""], our_reason=prev.get("our_reason") or "기록 없음")
            n += 1
    recount(p)
    _state_set(_PLAN_KEY.format(store), p)
    return {"ok": True, "back": n, "on": p["on"], "skip": p["skip"]}


def apply_drops(store: str, rows: List[Dict]) -> int:
    """오너 12-04 오후 감독 2: 오너가 뺀 줄 — 사유 맨 앞에 「오너가 뺌 — …」(다른 사유는 그대로 뒤에). 목록을 새로 만들어도 빠진 채."""
    from src.services import row_drop as RD
    d = RD.rows(RD.scope("relist", store))
    n = 0
    for x in rows:
        e = d.get(str(x.get("channel_no")))
        if not e:
            continue
        ex = [k for k in (x.get("exclude") or []) if k != "owner_drop"]
        det = list(x.get("exclude_detail") or [""] * len(x.get("exclude") or []))
        det = [dd for k, dd in zip(x.get("exclude") or [], det) if k != "owner_drop"]
        x["exclude"] = ["owner_drop"] + ex
        x["exclude_detail"] = [RD.why_line(e)] + det
        x["owner_ok"] = False
        n += 1
    return n


def owner_drop(store: str, channel_nos, why: str, by: str = "") -> Dict:
    """켤 목록에서 한 줄 빼기 — 지금 목록에서 바로 빼고(빈자리 한 칸 비움) 저장소에 남겨 다음 목록에도 빠지게. 마켓 전송 0."""
    from src.services import row_drop as RD
    if (b := _busy(store)):
        return {"ok": False, "error": b}
    p = plan(store)
    want = {str(c) for c in (channel_nos or []) if str(c).strip()}
    names = {str(x.get("channel_no")): str(x.get("name") or "") for x in p.get("rows") or [] if str(x.get("channel_no")) in want}
    out = RD.drop(RD.scope("relist", store), want, why, by, names)
    if not out.get("ok"):
        return out
    for x in p.get("rows") or []:
        if str(x.get("channel_no")) in want:
            x.setdefault("drop_prev", {"action": x.get("action"), "exclude": list(x.get("exclude") or []),
                                       "exclude_detail": list(x.get("exclude_detail") or []), "owner_ok": bool(x.get("owner_ok"))})
            x["action"] = "skip"
    apply_drops(store, p.get("rows") or [])
    recount(p)
    _state_set(_PLAN_KEY.format(store), p)
    return {"ok": True, "dropped": out["dropped"], "on": p["on"], "skip": p["skip"]}


def owner_undrop(store: str, channel_nos) -> Dict:
    """뺀 줄 되돌리기 — 저장소에서 지우고, 지금 목록 줄은 뺀 앞의 모습으로(켤이었으면 켤로)."""
    from src.services import row_drop as RD
    if (b := _busy(store)):
        return {"ok": False, "error": b}
    want = {str(c) for c in (channel_nos or [])}
    out = RD.undrop(RD.scope("relist", store), want)
    p = plan(store)
    for x in p.get("rows") or []:
        if str(x.get("channel_no")) not in want:
            continue
        prev = x.pop("drop_prev", None)
        if prev:
            # 오너 확인도 되살린다 — 안 그러면 오너가 켠 원화 원가 줄이 되돌린 뒤 다시 보류된다. 이 칸이 없던 옛 기록은 `owner_prev`로 안다.
            ok = prev.get("owner_ok", prev.get("action") == "on" and "owner_prev" in x)
            x.update(action=prev.get("action") or "skip", exclude=prev.get("exclude") or [], exclude_detail=prev.get("exclude_detail") or [],
                     owner_ok=bool(ok))
        else:
            keep = [(k, d) for k, d in zip(x.get("exclude") or [], x.get("exclude_detail") or []) if k != "owner_drop"]
            x.update(exclude=[k for k, _ in keep], exclude_detail=[d for _, d in keep])
    _hold_krw_rows(p)
    recount(p)
    _state_set(_PLAN_KEY.format(store), p)
    return {"ok": True, "back": out["back"], "on": p["on"], "skip": p["skip"]}


def set_cost(store: str, channel_no: str, cost, currency: str, url: str = "", *, up=None, size_of=None) -> Dict:
    """「원가 넣기」 — 그 줄 하나만 다시 판정(마진·정책가·사진). 통과하고 빈자리가 있으면 켤 목록으로.
    원가는 장부(`relist:ledger`)에 출처 「오너 입력」으로 남아 다음 목록 만들기에도 쓰인다. 네이버에는 읽기만."""
    from src.services import relist_ledger as RL
    from src.seller_console import smartstore_routing as R
    if (b := _busy(store)):
        return {"ok": False, "error": b}
    p = plan(store)
    rows = p.get("rows") or []
    x = next((r for r in rows if str(r.get("channel_no")) == str(channel_no)), None)
    if not x:
        return {"ok": False, "error": "그 상품이 목록에 없어요 — 목록을 새로 만든 뒤 다시."}
    saved = RL.set_owner_cost(store, str(channel_no), cost, currency, url)
    if not saved.get("ok"):
        return saved
    o = _ours_index(store).get(str(channel_no)) if x.get("item_id") else None
    knife, brands = _rules()
    theme = [str(w) for w in (((R.rules().get("stores") or {}).get(store) or {}).get("keywords") or [])]
    base = {k: v for k, v in x.items() if k not in ("exclude", "exclude_detail", "owner_prev")}
    j = _judge_row(base, o, {"ss": x.get("sold_ss") or 0, "cp": x.get("sold_cp") or 0}, knife, brands, theme,
                   RL.find(RL.index(store), x))
    if not j["exclude"]:
        if up is None:
            from src.uploaders.naver_uploader import NaverSmartStoreUploader
            up = NaverSmartStoreUploader(account=store)
        if size_of is None:
            from src.services.coupang_image_check import head_size as size_of
        j["photo_small"] = _photo_small(j, up, size_of)
        if j["photo_small"] is True:
            j["exclude"], j["exclude_detail"] = ["photos_small"], [""]
    on_now = sum(1 for r in rows if r.get("action") == "on" and r is not x)
    room = p.get("room")
    if not j["exclude"] and room is not None and on_now >= int(room):
        j["exclude"], j["exclude_detail"] = ["no_room"], ["빈자리 없음 — 다음 차례"]
    j["action"] = "on" if not j["exclude"] else "skip"
    rows[rows.index(x)] = j
    recount(p)
    _state_set(_PLAN_KEY.format(store), p)
    verdict = ("켤 목록으로 옮겼어요" if j["action"] == "on" else
               "아직 뺄 것 — " + " · ".join(f"{REASON_KO.get(k, k)}{(' ' + d) if d else ''}" for k, d in zip(j["exclude"], j["exclude_detail"])))
    return {"ok": True, "row": {k: j.get(k) for k in ("channel_no", "name", "action", "cost", "currency", "cost_src", "margin",
                                                      "floor", "policy_price", "exclude", "exclude_detail")},
            "verdict": verdict, "on": p["on"], "skip": p["skip"]}


# ── 실행(오너 탭) ────────────────────────────────────────────────────────────

_RUNNER_OVERRIDE: Dict[str, Callable] = {}                 # 시험만 — 줄에는 함수를 저장할 수 없다


# ── 헛두드림 막기(오너 11-29 감독 2) ─────────────────────────────────────────
FIRST_PROBE = 1                  # 실행 첫머리에 이만큼만 먼저 보내고 결과를 본다
SAME_REASON_STOP = 5             # 같은 사유 실패가 연속 이만큼이면 멈춘다(남은 건 안 보냄)
_REASON_RE = re.compile(r"(?:NotValid|Invalid|NotFound|Forbidden|Duplicate|Exceed|Unauthorized|GW)\.[\w.]+")


def reason_code(raw) -> str:
    """실패 원문 → 사유 코드(같은 사유인지 비교용) — 네이버 코드(`NotValid.address.overseas.salesAuthority`)가 있으면 그것, 없으면 숫자 뺀 앞 60자."""
    t = str(raw or "")
    m = _REASON_RE.search(t)
    if m:
        return m.group(0)
    return re.sub(r"\d+", "#", t).strip()[:60]


def guide_line(raw, store: str = "chezgoga") -> str:
    """사람 말 한 줄 — salesAuthority면 권한 신청 길 안내, 아니면 원문 앞부분."""
    t = str(raw or "")
    if "salesAuthority" in t or "해외상품 판매권한" in t:
        from src.seller_console import smartstore_routing as R
        return f"{R.store_label(store)}에 해외상품 판매권한이 없어요 — 스마트스토어센터 판매자 정보 > 상품판매권한 신청"
    return t[:200]


def tally(rec: Dict) -> str:
    done = rec.get("done") or []
    a = sum(1 for d in done if d.get("ok"))
    sk = sum(1 for d in done if d.get("ok") and d.get("skipped"))
    total = int(rec.get("total") or len(rec.get("targets") or []) or 0)
    so = sum(1 for d in done if d.get("ok") and d.get("status_only"))
    if so and not sk:                                          # 12-05 오후 1: PUT 없이 상태만 바꾼 줄
        return (f"{len(done):,}건 보냄 · 성공 {a:,}(상태만 {so:,}) · 실패 {len(done) - a:,} · 안 보냄 {max(0, total - len(done)):,}")
    if sk:                                                     # 12-05: 건너뜀(보내지 않음)은 성공에 섞지 않는다
        return (f"{len(done) - sk:,}건 보냄 · 성공 {a - sk:,} · 실패 {len(done) - a:,} · 건너뜀 {sk:,} · "
                f"안 보냄 {max(0, total - len(done)):,}")
    return f"{len(done):,}건 보냄 · 성공 {a:,} · 실패 {len(done) - a:,} · 안 보냄 {max(0, total - len(done)):,}"


def authority(store: str) -> Dict:
    """판매 재개 잠금 — 마지막 실행의 **가장 최근 결과**가 salesAuthority 실패면 잠근다(네이버가 직접 「권한 없음」이라 답함).
    그 뒤 성공이 한 건이라도 있으면 풀린다(권한 승인 뒤 「1건만 시험」). 진단(주소록·출고지 분포)은 근거로 덧붙인다."""
    rec = run_state(store)
    last = None
    for d in reversed(rec.get("done") or []):
        last = d
        break
    if last is None or last.get("ok") or "salesAuthority" not in str(last.get("raw") or ""):
        return {"locked": False}
    n_auth = sum(1 for d in rec.get("done") or [] if "salesAuthority" in str(d.get("raw") or ""))
    return {"locked": True, "line": guide_line(last.get("raw"), store), "raw": str(last.get("raw") or "")[:300],
            "evidence": f"마지막 실행({str(rec.get('finished_at') or rec.get('started_at') or '')[:16].replace('T', ' ')} UTC) — "
                        f"{tally(rec)} · 권한 사유 {n_auth:,}건",
            "at": rec.get("finished_at") or rec.get("started_at")}


def start(store: str, confirm: int, by: str, *, runner=None, by_uid: str = "", probe: bool = False) -> Dict:
    from src.services import durable_job as DJ
    if store not in RUN_STORES:
        return {"ok": False, "error": "이 스토어는 보기만 해요 — 실행은 오너가 말할 때 열어요."}
    p = plan(store)
    targets = [x for x in p.get("rows") or [] if x.get("action") == "on"]
    if not targets:
        return {"ok": False, "error": "켤 상품이 없어요 — 목록을 먼저 만들어 주세요."}
    stale = _plan_age_days(p)
    if stale is not None and stale > STALE_DAYS and not probe:
        # 오너 11-30 ⑦: 이틀 넘게 묵은 목록으로 보내지 않는다(원가·재고·출고지가 바뀌었을 수 있음)
        return {"ok": False, "stale": True, "error": f"목록이 {stale:.1f}일 묵었어요 — 「목록 다시 만들기」를 먼저 눌러 주세요(이틀 넘으면 재개 안 함)."}
    auth = authority(store)
    if auth.get("locked") and not probe:
        # 오너 11-30 감독 1: 잠금은 줄 단위 — 권한이 필요한 줄(해외 출고지 · 켤 때 해외로 맞출 줄 · 출고지 모름)만 막고 나머지는 보낸다
        targets = [x for x in targets if not needs_authority(x)]
        if not targets:
            return {"ok": False, "locked": True, "error": auth["line"] + " — 지금 켤 수 있는 줄(국내 출고지 · 맞추기 없음)이 0건이에요",
                    "raw": auth.get("raw", "")}
    if probe:
        targets = (([x for x in targets if needs_authority(x)] or targets) if auth.get("locked") else targets)[:1]
        if int(confirm) != 1:
            return {"ok": False, "error": "1건 시험은 한 건만 보내요 — 화면을 새로 고친 뒤 다시 눌러 주세요."}
    elif confirm is not None and int(confirm) != len(targets):
        return {"ok": False, "error": f"건수가 바뀌었어요(지금 {len(targets)}건) — 화면을 새로 고친 뒤 다시 눌러 주세요."}
    key = _RUN_KEY.format(store)
    cur = DJ.status(key)
    if cur.get("state") == "running":
        if cur.get("stalled") or not cur.get("kind"):
            # 재시작에 끊긴 실행(예전 스레드 기록 포함) — 처음부터 다시 말고 끝낸 데서 잇는다
            cur["kind"] = "relist_run"
            DJ.save(key, cur)
            r = DJ.resume(key)
            return {"ok": True, "resumed": True, "total": cur.get("total"), "started": r.get("started")}
        return {"ok": False, "error": f"이미 도는 중이에요({len(cur.get('done') or [])}/{cur.get('total')})."}
    if runner is not None:
        _RUNNER_OVERRIDE[store] = runner
    try:                                                           # 감독 12-08 밤 14a: 새 실행이 지난 기록을 덮어쓰기 전에 인증 거부 줄을 적어 둔다
        remember_cert(store, cur)
    except Exception as exc:                                       # noqa: BLE001
        logger.warning("[셰고가 재개] 지난 인증 거부 줄 적기 실패(계속): %s", type(exc).__name__)
    rec = {"store": store, "total": len(targets), "by": str(by or "")[:200], "plan_at": p.get("at"),
           "targets": [{"origin_no": x["origin_no"], "channel_no": x["channel_no"], "name": x["name"][:60],
                        "sale_price": x.get("sale_price"), "switch_to": x.get("switch_to") or ""} for x in targets],
           "done": [], "stop": False, "probe": bool(probe)}
    r = DJ.begin(key, "relist_run", rec, by_uid=by_uid)
    if not r["started"]:
        return {"ok": True, "total": rec["total"], "queued": True,
                "note": "서버 메모리 여유가 없어 바로 못 시작했어요 — 줄에 세워 뒀고 10분 안에 저절로 시작해요."}
    return {"ok": True, "total": rec["total"]}


def stop(store: str) -> bool:
    rec = run_state(store)
    if rec.get("state") != "running":
        return False
    rec["stop"] = True
    _state_set(_RUN_KEY.format(store), rec)
    return True


def _plan_age_days(p: Dict) -> Optional[float]:
    try:
        at = datetime.fromisoformat(str(p.get("at")))
        return (datetime.now(timezone.utc) - at).total_seconds() / 86400
    except Exception:                                              # noqa: BLE001
        return None


def _resume_one(up, origin_no: str, switch_to: str = "", want: Optional[Dict] = None, dry: bool = False) -> Dict:
    """`dry=True`(감독 12-04 밤 4·5): 판매 재개와 **같은 가지·같은 인자**로 출고지 맞추기 몸통만 만든다 — PUT·상태 바꾸기 0."""
    sw: Dict = {}
    if switch_to or want:
        # 오너 11-30 21:07·21:11: 국내 출고지 판매중지 줄은 해외 출고지로 맞춘 뒤 켠다(반품·교환지는 그대로)
        #   12-01 감독 1: 출고지 id 하나가 아니라 6칸 — 출고지 맞추기와 같은 함수
        #   12-02 감독 1: 기준 = 판매중 해외 출고지 값(셰고가는 고코스모스 판매중 값) · 돈 칸은 낮추지 않음 ·
        #     이미 해외 출고지인 줄도 켤 때 같은 값으로(국내 재고로 남긴 줄은 출고지가 달라 안 건드림)
        from src.services.ss_ship_switch import _switch_one
        if not want:
            return {"ok": False, "raw": "해외 출고지 6칸 기준이 없어요 — 「맞추기 목록 만들기」로 스토어 기준을 먼저 읽어야 해요"}
        if switch_to:
            sw = _switch_one(up, origin_no, {**want, "shippingAddressId": switch_to}, floor=True, dry=dry)
        else:
            sw = _switch_one(up, origin_no, want, floor=True, only_if_sid=str(want.get("shippingAddressId") or ""), dry=dry)
        if dry:
            return {"ok": True, "dry": True, "ship": sw}
        if not sw.get("ok"):
            return {"ok": False, "raw": "출고지 맞추기 실패 — " + str(sw.get("raw") or "")[:380],
                    "sent": sw.get("sent") or {}, "naver_full": sw.get("naver_full") or ""}
    if dry:
        return {"ok": True, "dry": True, "ship": None}
    from src.uploaders import naver_tags as NT                     # 감독 12-10 오후 6: 출고지 몸통을 보낼 때 뺀 태그는 재개 줄에도 남긴다
    res = up._api_request("PUT", f"/v1/products/origin-products/{origin_no}/change-status", data={"statusType": "SALE"})
    if not isinstance(res, dict) or "error" in res:
        return NT.carry({"ok": False, "raw": str((res or {}).get("error") if isinstance(res, dict) else res)[:400]}, sw)
    # 감독 12-05 오후 1: 출고지 칸을 안 고치고(PUT 없이) 상태만 바꾼 줄은 따로 센다
    return NT.carry({"ok": True, "raw": "", **({"status_only": True} if sw.get("unchanged") else {})}, sw)


def _checked_resume(up, t, rec):
    from src.services.ss_relist_guard import check_sale

    res = up._api_request("GET", f"/v2/products/origin-products/{t['origin_no']}")
    hold = check_sale(res, dict(t, status="SUSPENSION"), rec)
    if hold:
        return hold
    return _resume_one(up, t["origin_no"], t.get("switch_to") or "", rec.get("want6"))


def _run_step(key: str, rec: Dict, deadline: float, *, runner=None, up=None) -> Dict:
    """판매 재개 한 걸음 — 끝낸 건 건너뛰고(재시작 뒤 이어서) 한 건씩 · 한 건마다 저장 · 멈춤 확인."""
    store = str(rec.get("store") or "")
    if up is None:
        from src.uploaders.naver_uploader import NaverSmartStoreUploader
        up = NaverSmartStoreUploader(account=store)
    custom = runner or _RUNNER_OVERRIDE.get(store)
    targets = rec.get("targets") or []
    while time.time() < deadline:
        cur = run_state(store)
        if cur.get("stop"):
            cur["state"] = "stopped"
            cur["stopped_at"] = _now()
            return _finish(store, cur, up)
        done = cur.get("done") or []
        if len(done) >= len(targets):
            cur["state"] = "finished"
            return _finish(store, cur, up)
        t = targets[len(done)]
        try:
            if "want6" not in cur and not custom:
                # 12-02 감독 1: 판매중 해외 출고지 값(셰고가는 고코스모스 판매중 값) — 실행마다 한 번 읽어 기록에 남김(줄마다 전수 안 읽음)
                from src.services import ss_ship_switch as _SW
                bw = _SW.base_want(store)
                cur["want6"] = bw.get("want") or {}
                cur["want6_from"] = bw.get("from") or bw.get("error") or ""
            if custom:
                r = custom(t["origin_no"]) or {}
            else:
                r = _checked_resume(up, t, cur)
        except Exception as exc:                                   # noqa: BLE001 — 한 건 실패가 나머지를 막지 않는다
            r = {"ok": False, "raw": f"{type(exc).__name__}: {str(exc)[:200]}"}
        cur = run_state(store)                                     # 보내는 사이 눌린 「멈춤」을 덮지 않게 다시 읽고 덧붙인다
        cur.setdefault("done", []).append({"channel_no": t["channel_no"], "name": t["name"], "ok": bool(r.get("ok")), "raw": r.get("raw", ""),
                                           "skipped": bool(r.get("skipped")), "code": "" if r.get("ok") else reason_code(r.get("raw")),
                                           **({"status_only": True} if r.get("status_only") else {}),
                                           **({"tags_dropped": r["tags_dropped"]} if r.get("tags_dropped") else {}),
                                           # 감독 12-04 밤 1: 거부된 줄은 보낸 통관·배송 칸 + 네이버 응답 원문 전체(키·손님 정보 없음)
                                           **({"origin_no": t.get("origin_no"), "sent": r["sent"], "naver_full": r.get("naver_full", ""),
                                               "fix_ver": __import__("src.services.ss_ship_switch", fromlist=["x"]).CUSTOMS_FIX_VER}
                                              if r.get("sent") else {})})
        cur["progress"] = {"n": len(cur["done"]), "total": len(targets), "label": f"판매 재개 {len(cur['done']):,}/{len(targets):,}"}
        cur["heartbeat_at"] = _now()
        # 오너 11-29 감독 2: 헛두드림 막기 — ① 첫 1건이 실패하면 멈춘다 ② 같은 사유 실패가 연속 5건이면 멈춘다(남은 건 안 보냄)
        dn = cur["done"]
        halt = ""
        if not dn[-1]["ok"] and sum(not d.get("skipped") for d in dn) == FIRST_PROBE and len(dn) < len(targets):
            halt = "first_fail"
        elif len(dn) >= SAME_REASON_STOP and all(not d.get("ok") for d in dn[-SAME_REASON_STOP:]) \
                and len({d.get("code") or reason_code(d.get("raw")) for d in dn[-SAME_REASON_STOP:]}) == 1 and len(dn) < len(targets):
            halt = "same_reason"
        if not halt:                                                 # 12-03 오후 감독 4: 첫 1건 다시 읽어 대조
            from src.services import first_verify as _FV
            halt = _FV.first_halt(store, "sale", t, dn, up=(None if custom else up), revert=False)
        if halt:
            cur.update(state="stopped", stopped_at=_now(), halt=halt, halt_raw=str(dn[-1].get("raw") or "")[:400],
                       halt_line=guide_line(dn[-1].get("raw"), store),
                       halt_why=(_vf_why() if halt == "verify_fail" else "첫 1건이 실패해서 멈췄어요" if halt == "first_fail"
                                 else f"같은 사유 실패가 연속 {SAME_REASON_STOP}건이라 멈췄어요"))
            _state_set(_RUN_KEY.format(store), cur)
            logger.warning("[셰고가 재개] %s 멈춤(%s) — %s · %s", store, halt, tally(cur), cur["halt_raw"][:160])
            return _finish(store, cur, up)
        _state_set(_RUN_KEY.format(store), cur)
        rec = cur
        if len(cur["done"]) % CHUNK == 0:
            logger.info("[셰고가 재개] %s %d/%d", store, len(cur["done"]), len(targets))
    return rec


def _run(store: str, runner=None) -> Dict:
    """한 번에 끝까지(시험용) — 운영은 durable_job 걸음."""
    rec = run_state(store)
    while rec.get("state") == "running":
        rec = _run_step(_RUN_KEY.format(store), rec, time.time() + 3600, runner=runner)
    return {"ok": True, "stopped": rec.get("state") == "stopped"}


def _finish(store: str, rec: Dict, up) -> Dict:
    rec["finished_at"] = _now()
    rec["ok_count"] = sum(1 for d in rec.get("done") or [] if d.get("ok") and not d.get("skipped"))
    rec["skip_count"] = sum(1 for d in rec.get("done") or [] if d.get("skipped"))
    try:                                                           # 끝나면 상태별 수를 다시 읽는다(요약의 「상태별 수」도 같이 갱신 — 12-08 오후 12)
        cnt = refresh_counts(store, up, "판매 재개 끝")["counts"]
        rec["after_counts"] = {s: cnt.get(s) for s in ("SALE", "WAIT", "OUTOFSTOCK", "SUSPENSION")}
    except Exception as exc:                                       # noqa: BLE001
        rec["after_counts"] = {"error": f"{type(exc).__name__}: {str(exc)[:120]}"}
    from src.seller_console import smartstore_routing as R
    word = "멈춤" if rec.get("state") == "stopped" else "완료"
    rec["tally"] = tally(rec)
    oks = [d for d in rec.get("done") or [] if d.get("ok") and not d.get("skipped")]
    if oks:
        # 오너 11-30 ⑦: 재개한 줄은 2시간 동안 판매중지·판매금지로 돌아가는지 본다(반려면 그 상품만 반려 목록에)
        try:
            from src.services import ss_relist_watch as W
            W.add(store, oks)
        except Exception as exc:                                   # noqa: BLE001
            logger.warning("[셰고가 재개] 지켜보기 등록 실패(계속): %s", exc)
        try:                                                       # 감독 12-08 오후 10: 켠 줄이 생겼으니 출고지 목록을 다시(전수 집계부터 · 읽기만)
            from src.services import ss_ship_switch as _SW2
            sw_by = {str(t.get("channel_no")): str(t.get("switch_to") or "") for t in rec.get("targets") or []}
            _SW2.request_rebuild(store, "판매 재개 끝", [{"channel_no": d.get("channel_no"), "switch_to": sw_by.get(str(d.get("channel_no")), "")} for d in oks])
        except Exception as exc:                                   # noqa: BLE001
            logger.warning("[셰고가 재개] 출고지 목록 다시 만들기 요청 실패(계속): %s", type(exc).__name__)
    if rec.get("probe") and oks:
        # 오너 11-30 ⑦: 「1건만 보내 보기」 성공 → 잠금 풀림 → 그 시점 판정으로 목록 다시 만들기(끝나면 그 줄이 푸시)
        try:
            rec["rebuild"] = start_build(store, by_uid=str(rec.get("by_uid") or ""))
        except Exception as exc:                                   # noqa: BLE001
            rec["rebuild"] = {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:120]}"}
    rec["push"] = {"title": f"{R.store_label(store)} 판매 재개 {word} — {rec['tally']}",
                   "body": (f"{rec.get('halt_why')} — {rec.get('halt_line')}" if rec.get("halt") else
                            ("1건 시험 성공 — 잠금이 풀렸어요. 목록을 지금 판정으로 다시 만드는 중이에요(끝나면 다시 알려요)."
                             if rec.get("probe") and oks else
                             f"건너뜀 {rec['skip_count']}건 · 실패 {len(rec.get('done') or []) - rec['ok_count'] - rec['skip_count']}건. 실행 기록에서 사유를 확인하세요.")),
                   "path": f"/seller/admin/smartstore-relist?store={store}"}
    _state_set(_RUN_KEY.format(store), rec)
    try:                                                           # 감독 12-08 밤 14a: 인증 정보가 없어 거부된 줄은 다음부터 후보에서 뺀다
        remember_cert(store, rec)
    except Exception as exc:                                       # noqa: BLE001
        logger.warning("[셰고가 재개] 인증 거부 줄 적기 실패(계속): %s", type(exc).__name__)
    try:                                                           # 감독 12-08 후속 4: 켠 줄을 목록에 적어 둔다(다음 실행이 이 기록을 덮어써도 남게)
        p0 = dict(_state_get(_PLAN_KEY.format(store)) or {})
        if p0.get("rows") and _apply_resumed(p0, rec):
            _state_set(_PLAN_KEY.format(store), p0)
    except Exception as exc:                                       # noqa: BLE001 — 표시용 · 실패해도 실행 결과는 그대로
        logger.warning("[셰고가 재개] 켠 줄 목록 반영 실패(계속): %s", type(exc).__name__)
    logger.warning("[셰고가 재개] %s 끝 — 성공 %d/%d · 다시 읽은 수 %s", store, rec["ok_count"], rec.get("total"), rec["after_counts"])
    return rec


def _register():
    from src.services import durable_job as DJ
    DJ.register("relist_build", _build_step)
    DJ.register("relist_run", lambda key, rec, deadline: _run_step(key, rec, deadline))


_register()
