"""오너 11-30 감독 7 — 스마트스토어 판매 재개분 2시간 지켜보기(읽기만 · 전송 0).

쿠팡 반려 감시(`pipeline.reject_watch` · 2시간 회전)는 쿠팡 등록 줄만 본다 — 셰고가·고코스모스 **재개분은 안 봤다**(11-30 확인).
재개에 성공한 줄을 2시간 동안 10분 틱마다 `GET channel-products/{no}`로 다시 읽어, 판매중지·판매금지로 돌아가면
그 상품만 반려 상품 목록(`risk_gate.record_rejected` — 등록 사전검증·판매 재개가 같은 목록을 본다)에 넣는다.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Dict, List

logger = logging.getLogger(__name__)

KEY = "ss_relist_watch:rows"
WATCH_SEC = 2 * 3600
BAD = ("SUSPENSION", "PROHIBITION")
PER_TICK = 30


def _st():
    from src.db import image_translate_queue_pg as st
    return st


def _now() -> datetime:
    return datetime.now(timezone.utc)


def rows() -> List[Dict]:
    return [r for r in (_st().state_get(KEY) or {}).get("rows") or [] if isinstance(r, dict)]


def add(store: str, done: List[Dict]) -> int:
    cur = rows()
    have = {(r.get("store"), r.get("channel_no")) for r in cur}
    until = (_now() + timedelta(seconds=WATCH_SEC)).isoformat(timespec="seconds")
    new = [{"store": store, "channel_no": str(d.get("channel_no") or ""), "name": str(d.get("name") or "")[:60], "until": until,
            "checks": 0} for d in done if d.get("channel_no") and (store, str(d.get("channel_no"))) not in have]
    _st().state_set(KEY, {"rows": cur + new})
    return len(new)


def tick(*, up_for=None) -> Dict:
    """10분 틱 — 지켜볼 줄을 다시 읽는다. 끝난 줄(2시간 지남 · 반려 기록함)은 뺀다."""
    from src.services import risk_gate as RG
    from src.seller_console import smartstore_routing as R
    cur, keep, seen, bad = rows(), [], 0, []
    ups: Dict[str, object] = {}
    now = _now()
    for r in cur:
        try:
            until = datetime.fromisoformat(str(r.get("until")))
        except Exception:                                          # noqa: BLE001
            until = now
        if until <= now:
            continue                                               # 2시간 무사 — 뺀다
        if seen >= PER_TICK:
            keep.append(r)
            continue
        store = str(r.get("store") or "")
        if store not in ups:
            if up_for:
                ups[store] = up_for(store)
            else:
                from src.uploaders.naver_uploader import NaverSmartStoreUploader
                ups[store] = NaverSmartStoreUploader(account=store)
        res = ups[store]._api_request("GET", f"/v2/products/channel-products/{r['channel_no']}")
        seen += 1
        r["checks"] = int(r.get("checks") or 0) + 1
        op = (res or {}).get("originProduct") if isinstance(res, dict) else None
        st = str((op or {}).get("statusType") or "")
        if st in BAD:
            RG.record_rejected(market=f"스마트스토어({R.store_label(store)})", product_no=r["channel_no"], url="", title=r.get("name") or "",
                               reason=f"재개 뒤 {st}", kind="relist", evidence=f"재개 {r.get('checks')}번째 확인에서 {st}",
                               date=now.isoformat(timespec="seconds"))
            bad.append(r["channel_no"])
            continue
        keep.append(r)
    _st().state_set(KEY, {"rows": keep})
    # 감독 12-08 오후 11·12: 켠 줄을 지켜보는 동안 상태별 수도 다시 읽는다 — 실행 끝난 직후 센 수는 한두 건 늦게 잡힌 적이 있다
    #   (12-08 고코스모스 740 → 실제 741 · 셰고가 602 → 실제 603). 이번 틱에 실제로 다시 읽은 스토어만(검색 조회 6번 · 전송 0).
    for store, up in ups.items():
        try:
            from src.services import smartstore_relist as SR
            SR.refresh_counts(store, up, "켠 줄 지켜보기")
        except Exception as exc:                                   # noqa: BLE001
            logger.warning("[재개 지켜보기] %s 상태별 수 다시 읽기 실패(계속): %s", store, type(exc).__name__)
    if bad:
        logger.warning("[재개 지켜보기] 판매중지·금지로 돌아감 %s — 반려 목록에 넣음", bad)
    return {"checked": seen, "back_to_bad": bad, "left": len(keep)}
