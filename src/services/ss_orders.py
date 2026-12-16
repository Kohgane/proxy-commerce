"""오너 12-03 감독 2 — 스마트스토어 주문 기록을 앱에(두 스토어 · 05-17부터).

12-02 오후 원문: 「우리 주문 기록에 스마트스토어 주문이 없어요」 — 원인은 **수집 자체가 없었다**. 앱 주문 폴러(`naver_order_poller`)는
띄우는 곳이 없고(크론·서비스 0), 운영 주문 알림은 블루호스트 `order_notify_all_v1.py`(15분 크론)가 텔레그램으로만 보낸다 — 앱 표엔 안 넣는다.

여기서 하는 것:
  · 채우기(`start_backfill`): 커머스 API `last-changed-statuses`(변경 구분 없이 · 24시간 창) → `product-orders/query`로 05-17부터 지금까지.
    긴 작업(`durable_job` — 10분 틱·재시작에도 커서부터 잇는다 · 창 하나 = 한 걸음).
  · 받기(`load`): 새 주문은 기존 주문 알림 길에 얹은 줄이 오라클 큐(`ops:oneshot:queue` · op `ss_orders_load`)로 넘긴다(새 폴링 없음).
  · **싣는 칸 = 상품주문번호 · 채널 상품번호 · 수량 · 결제 금액 · 결제일 · 주문 상태뿐.** 손님 이름·연락처·주소는 응답에 있어도 읽지 않는다.
  · 저장 = `app_state ss_orders:<store>`(주문 표와 따로 — 손님 칸이 있는 표에 섞지 않음).
판매 수(`sold_index`)는 판매 재개·판매중 판정·다시 등록이 같이 쓴다. 덮은 기간(`cover`)이 05-17부터면 「판매 미확인」이 실제 값이 된다.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, Iterable, List, Optional

logger = logging.getLogger(__name__)

KEY = "ss_orders:{}"
RUN_KEY = "ss_orders:backfill:{}"
KIND = "ss_orders_backfill"
REG_FROM = "2026-05-17"
_KST = timezone(timedelta(hours=9))
WINDOW_H = 24
HISTORY_DAYS = 30
_KEEP = ("po", "ch", "origin", "qty", "amt", "paid", "status")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _st():
    from src.db import image_translate_queue_pg as st
    return st


def minimal(row: Dict) -> Optional[Dict]:
    """주문 한 줄(`{order, productOrder}` 또는 이미 줄인 줄) → 허용 칸만. 손님 칸은 읽지 않는다. 상품주문번호 없으면 None."""
    if not isinstance(row, dict):
        return None
    if "productOrder" in row or "order" in row:
        po = row.get("productOrder") or {}
        od = row.get("order") or {}
        out = {"po": str(po.get("productOrderId") or row.get("productOrderId") or ""),
               "ch": str(po.get("productId") or ""), "origin": str(po.get("originalProductId") or ""),
               "qty": po.get("quantity"), "amt": po.get("totalPaymentAmount"),
               "paid": str(od.get("paymentDate") or ""), "status": str(po.get("productOrderStatus") or "")}
    else:
        out = {k: row.get(k) for k in _KEEP}
    try:
        out["qty"] = max(1, int(out.get("qty") or 1))
    except (TypeError, ValueError):
        out["qty"] = 1
    try:
        out["amt"] = int(float(out.get("amt") or 0))
    except (TypeError, ValueError):
        out["amt"] = 0
    for k in ("po", "ch", "origin", "paid", "status"):
        out[k] = str(out.get(k) or "")[:40]
    return out if out["po"] else None


def load(store: str, rows: Iterable, *, cover_to: str = "") -> Dict:
    """줄 합치기(같은 상품주문번호면 새 줄이 이긴다 — 상태가 바뀜). 마켓 전송 0."""
    from src.seller_console import smartstore_routing as R
    if store not in R.STORES:
        return {"ok": False, "why": "그런 스토어가 없어요"}
    got = [m for m in (minimal(r) for r in rows or []) if m]
    cur = dict(_st().state_get(KEY.format(store)) or {})
    idx = dict(cur.get("rows") or {})
    for m in got:
        idx[m["po"]] = m
    cur.update(store=store, at=_now(), rows=idx)
    if cover_to:
        cov = dict(cur.get("cover") or {})
        cov["to"] = max(str(cov.get("to") or ""), cover_to)
        cur["cover"] = cov
    _st().state_set(KEY.format(store), cur)
    return {"ok": True, "store": store, "kept": len(got), "total": len(idx)}


def record(store: str) -> Dict:
    return dict(_st().state_get(KEY.format(store)) or {})


def cover(store: str) -> Dict:
    """덮은 기간 — 채우기가 끝난 범위(`from`~`to`). `covers` = 등록 시작일(05-17)부터 덮음."""
    c = dict(record(store).get("cover") or {})
    rows = list((record(store).get("rows") or {}).values())
    c["n"] = len(rows)
    yday = (datetime.now(_KST) - timedelta(days=1)).date().isoformat()
    old = (datetime.now(_KST) - timedelta(days=HISTORY_DAYS)).date().isoformat()
    # 12-03 실측: 커머스 API 주문 변경 조회는 지난 기간 창에 0건을 준다(10-14 고코스모스 주문이 있었는데 0 · nvord_probe_1203a).
    #   창을 다 돌았어도 30일 넘은 주문이 하나도 안 잡혔으면 「덮음」을 인정하지 않는다(그 전 판매 수 = 미확인).
    c["history_ok"] = any(str(r.get("paid") or "")[:10] and str(r.get("paid"))[:10] < old for r in rows if isinstance(r, dict))
    c["covers"] = bool(c.get("from")) and str(c.get("from")) <= REG_FROM and str(c.get("to") or "") >= yday and c["history_ok"]
    return c


def sold_index(store: str) -> Dict[str, int]:
    """채널 상품번호 → 팔린 수량(취소·반품 빼고)."""
    out: Dict[str, int] = {}
    for m in (record(store).get("rows") or {}).values():
        if not isinstance(m, dict) or not m.get("ch"):
            continue
        if any(w in str(m.get("status") or "") for w in ("CANCEL", "RETURN")):
            continue
        out[m["ch"]] = out.get(m["ch"], 0) + int(m.get("qty") or 1)
    return out


# ── 채우기(긴 작업) ───────────────────────────────────────────────────────────

def start_backfill(store: str, *, by_uid: str = "", since: str = REG_FROM) -> Dict:
    from src.services import durable_job as DJ
    key = RUN_KEY.format(store)
    if DJ.status(key).get("state") == "running":
        return {"ok": True, "already": True}
    t0 = datetime.fromisoformat(since).replace(tzinfo=_KST)
    r = DJ.begin(key, KIND, {"store": store, "cursor": t0.isoformat(), "since": since, "n": 0, "windows": 0, "errors": [],
                             "progress": {"n": 0, "total": None, "label": f"주문 채우기 {since}부터"}}, by_uid=by_uid)
    return {"ok": True, "started": r.get("started")}


def _poller(store: str):
    from src.order_alerts.naver_order_poller import NaverOrderPoller
    return NaverOrderPoller(store=store)


def _window(poller, since: datetime, until: datetime) -> List[Dict]:
    # 12-16: 구분 없이 읽는다 — PAYED 로만 물으면 이미 발송·취소로 넘어간 주문이 빠져 기록이 비었다(팔린 줄 수 0).
    ids = poller.changed_product_order_ids(since, until, changed_type=None)
    return poller.product_orders(ids) if ids else []


def _step(key: str, rec: Dict, deadline: float, *, poller=None) -> Dict:
    store = str(rec.get("store") or "")
    p = poller or _poller(store)
    end = datetime.now(_KST)
    while time.time() < deadline:
        cur = datetime.fromisoformat(str(rec["cursor"]))
        if cur >= end:
            rec["state"] = "done"
            rec["push"] = {"title": f"주문 채우기 끝 — {rec.get('since')}부터 {rec.get('n', 0)}건",
                           "body": "판매 재개·판매중 판정이 이 주문 기록으로 「팔린 줄」을 셉니다.",
                           "path": f"/seller/admin/smartstore-relist?store={store}"}
            return rec
        nxt = min(cur + timedelta(hours=WINDOW_H), end)
        try:
            raw = _window(p, cur, nxt)
        except Exception as exc:                                   # noqa: BLE001 — 원문을 남기고 멈춘다(조용한 0건 금지)
            rec.setdefault("errors", []).append({"at": cur.isoformat(), "raw": f"{type(exc).__name__}: {str(exc)[:300]}"})
            rec.update(state="stopped", halt_why=f"{cur.date()} 창에서 네이버 조회 실패 — 원문을 남겼어요(이어하기로 그 창부터)",
                       halt_raw=rec["errors"][-1]["raw"])
            return rec
        out = load(store, raw, cover_to=nxt.date().isoformat())
        rec["n"] = int(rec.get("n") or 0) + int(out.get("kept") or 0)
        rec["windows"] = int(rec.get("windows") or 0) + 1
        rec["cursor"] = nxt.isoformat()
        cov = dict(record(store).get("cover") or {})
        if not cov.get("from") or str(rec.get("since")) < str(cov.get("from")):
            cov["from"] = str(rec.get("since"))
            r2 = record(store)
            r2["cover"] = dict(r2.get("cover") or {}, **cov)
            _st().state_set(KEY.format(store), r2)
        rec["progress"] = {"n": rec["windows"], "total": None, "label": f"주문 채우기 {nxt.date()}까지 · {rec['n']}건"}
    return rec


def run_state(store: str) -> Dict:
    from src.services import durable_job as DJ
    return DJ.status(RUN_KEY.format(store))


def _register():
    from src.services import durable_job as DJ
    DJ.register(KIND, lambda key, rec, deadline: _step(key, rec, deadline))


_register()
