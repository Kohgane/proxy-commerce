"""오너 12-16 — 스스 주문 기록 채우기가 「결제완료로 남은 주문」만 읽어 기록이 비던 것(팔린 줄 수 0).

`lastChangedType` 은 그 주문의 **마지막** 변경이다. 결제 뒤 발송·취소로 넘어간 주문은 PAYED 로 물으면 안 나온다
(12-16 실측: PAYED 로만 0건 · 구분 없이 1건·3건). 채우기는 구분 없이 읽고, 새 주문 알림은 PAYED 그대로.
"""
import time
from datetime import datetime, timedelta, timezone

import pytest

KST = timezone(timedelta(hours=9))


@pytest.fixture
def state(monkeypatch):
    from src.db import image_translate_queue_pg as st
    mem = {}
    monkeypatch.setattr(st, "state_get", lambda k: mem.get(k))
    monkeypatch.setattr(st, "state_set", lambda k, v: mem.__setitem__(k, v))
    return mem


@pytest.fixture
def no_bg(monkeypatch):
    from src.services import durable_job as DJ
    monkeypatch.setattr(DJ, "_spawn", lambda *a, **k: None, raising=False)


def _poller(monkeypatch, changed):
    """네이버 흉내 — 변경 내역은 `lastChangedType` 을 실제처럼 「마지막 변경」으로 거른다."""
    from urllib.parse import parse_qs, urlsplit
    from src.order_alerts.naver_order_poller import NaverOrderPoller
    asked = []

    def api(self, method, path, data=None):
        if "last-changed-statuses" in path:
            q = {k: v[0] for k, v in parse_qs(urlsplit(path).query).items()}
            asked.append(q)
            if len(asked) > 1:
                return {"data": {"lastChangeStatuses": []}}
            want = q.get("lastChangedType")
            return {"data": {"lastChangeStatuses": [c for c in changed if not want or c["lastChangedType"] == want]}}
        ids = set((data or {}).get("productOrderIds") or [])
        return {"data": [{"order": {"paymentDate": "2026-12-09T10:00:00.0+09:00"},
                          "productOrder": {"productOrderId": c["productOrderId"], "productId": c["ch"], "quantity": 1,
                                           "totalPaymentAmount": 48200, "productOrderStatus": c["status"]}}
                         for c in changed if c["productOrderId"] in ids]}
    monkeypatch.setattr(NaverOrderPoller, "_api", api)
    return NaverOrderPoller(client_id="x", client_secret="y"), asked


CHANGED = [
    {"productOrderId": "P1", "lastChangedType": "DISPATCHED", "ch": "13523168644", "status": "DELIVERED"},
    {"productOrderId": "P2", "lastChangedType": "CLAIM_REQUESTED", "ch": "777", "status": "CANCELED"},
    {"productOrderId": "P3", "lastChangedType": "PAYED", "ch": "888", "status": "PAYED"},
]


def test_alert_path_still_asks_only_paid(monkeypatch):
    p, asked = _poller(monkeypatch, CHANGED)
    now = datetime(2026, 12, 10, tzinfo=KST)
    assert p.changed_product_order_ids(now - timedelta(hours=1), now) == ["P3"]
    assert asked[0]["lastChangedType"] == "PAYED"


def test_no_type_reads_orders_that_moved_past_paid(monkeypatch):
    p, asked = _poller(monkeypatch, CHANGED)
    now = datetime(2026, 12, 10, tzinfo=KST)
    assert p.changed_product_order_ids(now - timedelta(hours=1), now, changed_type=None) == ["P1", "P2", "P3"]
    assert "lastChangedType" not in asked[0]


def test_backfill_records_shipped_order_and_counts_it_sold(state, no_bg, monkeypatch):
    from src.services import durable_job as DJ, ss_orders as SO
    p, asked = _poller(monkeypatch, CHANGED)
    since = (datetime.now(KST) - timedelta(days=1)).date().isoformat()
    assert SO.start_backfill("gocosmos", since=since)["ok"]
    key = SO.RUN_KEY.format("gocosmos")
    rec = SO._step(key, DJ.get(key), time.time() + 5, poller=p)
    assert rec["state"] == "done" and rec["n"] == 3
    assert all("lastChangedType" not in q for q in asked)          # 채우기는 구분 없이 묻는다
    sold = SO.sold_index("gocosmos")
    assert sold == {"13523168644": 1, "888": 1}                    # 발송된 줄이 팔린 줄로 · 취소 줄은 안 셈
