"""다계정 주문 동기화, 다른 계정으로의 송장 전송 차단, 분리배송 보류."""
from datetime import datetime
import json
from unittest.mock import MagicMock

import pytest

from src.seller_console.orders import accounts, sheets_adapter, coupang_reader
from src.seller_console.orders.models import OrderLineItem, OrderStatus, UnifiedOrder
from src.seller_console.orders.sync_service import OrderSyncService


def single(oid):
    return UnifiedOrder(order_id=oid, marketplace="smartstore", status=OrderStatus.PAID,
                        placed_at=datetime(2026, 12, 1), items=[OrderLineItem("sku", "상품", 1, 20)])


@pytest.fixture
def pair(monkeypatch):
    monkeypatch.delenv("ADAPTER_DRY_RUN", raising=False)
    storage = sheets_adapter._InMemoryOrders()
    monkeypatch.setattr(sheets_adapter, "_order_backend", lambda: storage)
    a, b = MagicMock(), MagicMock()
    a.fetch_orders_unified.return_value = [single("one")]
    b.fetch_orders_unified.return_value = [single("two")]
    b.update_tracking.return_value = True
    sources = [("셰고가", "account-a", a), ("고코스모스", "account-b", b)]
    monkeypatch.setattr(accounts, "linked", lambda market: sources)
    return OrderSyncService(viewer=None), storage, sources, a, b


def test_one_order_one_account(pair):
    svc, storage, sources, a, b = pair
    result = svc.sync_one("smartstore")
    assert result["upserted"] == 2 and result["status"] == "ok"
    assert accounts.saved_account(storage.rows[1]) == "account-b"
    assert "account-b" not in str(svc.list_orders()[1].to_dict())
    assert svc.update_tracking("two", "smartstore", "CJGLS", "123")["ok"]
    b.update_tracking.assert_called_once_with("two", courier="CJGLS", tracking_no="123")
    a.update_tracking.assert_not_called()


@pytest.mark.parametrize("mode", ["missing", "changed", "duplicate", "not_synced", "wrong_owner"])
def test_unknown_or_ambiguous_never_sends(pair, mode):
    svc, storage, sources, a, b = pair
    svc.sync_one("smartstore")
    row = storage.rows[1]
    if mode == "missing":
        row["items_json"] = "[{}]"
    elif mode == "changed":
        sources.pop()
    elif mode == "duplicate":
        sources.append(("다른 가게", "account-b", a))
    elif mode == "not_synced":
        storage.rows.clear()
    else:
        row["user_id"] = "someone"
    assert not svc.update_tracking("two", "smartstore", "CJGLS", "123")["ok"]
    a.update_tracking.assert_not_called()
    b.update_tracking.assert_not_called()


def test_conflicting_order_numbers_do_not_overwrite(pair):
    svc, storage, sources, a, b = pair
    b.fetch_orders_unified.return_value.append(single("one"))
    result = svc.sync_one("smartstore")
    assert result["status"] == "fail" and result["upserted"] == 1
    assert [r["order_id"] for r in storage.rows] == ["two"]


def test_read_failure_for_one_account_does_not_mix_credentials(pair):
    svc, storage, sources, a, b = pair
    a.fetch_orders_unified.side_effect = RuntimeError("private")
    result = svc.sync_one("smartstore")
    assert result["accounts"]["셰고가"]["status"] == "fail"
    assert "private" not in str(result)
    assert accounts.saved_account(storage.rows[0]) == "account-b"


def test_split_is_reported_without_losing_other_orders():
    def request(method, path, params):
        rows = [{"orderId": oid, "shipmentBoxId": box, "orderedAt": "2026-12-05T13:00:00+09:00",
                 "status": "ACCEPT"} for oid, box in ((10, 1), (10, 2), (20, 3))]
        return {"code": 200, "data": rows if params["status"] == "ACCEPT" else []}
    split = set()
    rows = coupang_reader.fetch(request, "example", since="2026-12-05", until="2026-12-06", split_ids=split)
    assert split == {"10"} and [r["orderId"] for r in rows] == [20]


@pytest.mark.parametrize("case", ["split", "collision", "moved"])
def test_previously_sendable_order_requires_clean_resync(pair, case):
    from src.seller_console.net_profit import net_profit_summary
    svc, storage, sources, a, b = pair
    a.fetch_orders_unified.return_value[0].total_krw = 50000
    svc.sync_one("smartstore")
    row = storage.rows[0]
    row.update(landed_cost_krw="12000", notes="keep")
    if case != "collision":
        a.fetch_orders_unified.return_value = []
    if case == "split":
        a.split_ids = {"one"}
    else:
        b.fetch_orders_unified.return_value.append(single("one"))
    assert svc.sync_one("smartstore")["status"] == "fail"
    assert row["status"] == ("split_hold" if case == "split" else "account_hold")
    held = next(o.to_dict() for o in svc.list_orders() if o.order_id == "one")
    assert not storage.update_status("one", "smartstore", "paid", "", "")
    assert not storage.update_tracking("one", "smartstore", "CJGLS", "123", "shipped")
    assert svc.sheets.bulk_upsert([single("one")]) == 0
    assert held["sync_hold"] and held["total_krw"] is None
    assert net_profit_summary([held])["order_sales_krw"] == 0
    assert svc.kpi_summary()["pending_ship"] == 1
    assert not svc.update_tracking("one", "smartstore", "CJGLS", "123")["ok"]
    assert not svc.update_status("one", "smartstore", "paid")["ok"]
    a.update_tracking.assert_not_called()
    b.update_tracking.assert_not_called()
    a.split_ids = set()
    a.fetch_orders_unified.return_value = [single("one")]
    b.fetch_orders_unified.side_effect = RuntimeError()
    svc.sync_one("smartstore")
    assert row["status"].endswith("_hold")
    b.fetch_orders_unified.side_effect = None
    b.fetch_orders_unified.return_value = [single("two")]
    assert svc.sync_one("smartstore")["status"] == "ok"
    assert row["status"] == "paid" and row["notes"] == "keep" and row["landed_cost_krw"] == "12000"
    a.update_tracking.return_value = True
    assert svc.update_tracking("one", "smartstore", "CJGLS", "123")["ok"]


def test_hold_during_account_lookup_prevents_send(pair, monkeypatch):
    svc, storage, sources, a, b = pair
    svc.sync_one("smartstore")

    def changed(market):
        storage.rows[0]["status"] = "split_hold"
        return sources

    monkeypatch.setattr(accounts, "linked", changed)
    assert not svc.update_tracking("one", "smartstore", "CJGLS", "123")["ok"]
    a.update_tracking.assert_not_called()


def test_failure_on_one_hold_does_not_skip_other_orders(pair, monkeypatch):
    svc, storage, sources, a, b = pair
    svc.sync_one("smartstore")
    a.split_ids = {"one", "two"}
    b.fetch_orders_unified.return_value = [single("one"), single("two")]
    original = storage.mark_sync_hold
    calls = []

    def fail_first(row, status):
        calls.append(row["order_id"])
        if len(calls) == 1:
            raise RuntimeError()
        return original(row, status)

    monkeypatch.setattr(storage, "mark_sync_hold", fail_first)
    assert svc.sync_one("smartstore")["status"] == "fail"
    assert len(calls) == 2
    assert storage._find(calls[1], "smartstore")["status"] == "account_hold"
