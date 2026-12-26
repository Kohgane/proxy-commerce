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
    from src.db import image_translate_queue_pg as state
    monkeypatch.setattr(state, "_enabled", lambda: False)
    monkeypatch.setattr(state, "_MEM_STATE", {})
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


@pytest.mark.parametrize("status", [OrderStatus.CANCELED, OrderStatus.RETURNED, OrderStatus.REFUND_REQUESTED])
def test_sync_while_waiting_for_tracking_approval(pair, status):
    from src.seller_console.net_profit import net_profit_summary
    svc, storage, _, a, b = pair
    a.fetch_orders_unified.return_value = []
    order = b.fetch_orders_unified.return_value[0]
    order.total_krw, order.landed_cost_krw = 50000, 20000
    assert svc.sync_one("smartstore")["status"] == "ok"

    def approve(*args, **kwargs):
        order.status = status
        assert svc.sync_one("smartstore")["status"] == "ok"
        return True

    b.update_tracking.side_effect = approve
    result = svc.update_tracking("two", "smartstore", "CJGLS", "123")
    assert result["ok"] and not result["local_ok"]
    assert not storage.rows[0]["tracking_no"] and storage.rows[0]["status"] == status.value
    summary = net_profit_summary([o.to_dict() for o in svc.list_orders()])
    assert summary["excluded_count"] == 1 and summary["order_sales_krw"] == 0


@pytest.mark.parametrize("market", ["woocommerce", "shopify"])
@pytest.mark.parametrize("status", ["canceled", "returned", "partial"])
def test_store_cancel_removes_existing_sales(pair, monkeypatch, market, status):
    from src.seller_console.net_profit import net_profit_summary
    svc, storage, *_ = pair
    monkeypatch.setattr(accounts, "linked", lambda m: [])
    response = MagicMock(status_code=200)
    created = "2025-01-01T00:00:00Z"
    if market == "woocommerce":
        monkeypatch.setenv("WC_KEY", "ck_test")
        monkeypatch.setenv("WC_SECRET", "cs_test")
        monkeypatch.setenv("WC_URL", "https://example.test")
        request = MagicMock(return_value=response)
        monkeypatch.setattr("requests.get", request)
        data = {"id": 42, "status": "processing", "currency": "KRW", "date_created_gmt": created,
                "total": "50000", "line_items": [{"sku": "sku", "price": 50000}]}
        response.json.return_value = [data]
    else:
        client = MagicMock()
        monkeypatch.setattr(svc.adapters[market], "_market", lambda: client)
        client.graphql.return_value = response
        data = {"id": "gid://shopify/Order/42", "createdAt": created, "displayFinancialStatus": "PAID",
                "totalPriceSet": {"shopMoney": {"amount": "50000", "currencyCode": "KRW"}}}
        response.json.return_value = {"data": {"orders": {"edges": [{"node": data}], "pageInfo": {"hasNextPage": False}}}}
    assert svc.sync_one(market)["status"] == "ok"
    row, = storage.rows
    assert row["status"] == "paid" and row["total_krw"] == "50000"
    row["landed_cost_krw"] = "20000"
    row["tracking_no"] = "existing"
    if market == "woocommerce":
        assert "modified_after" in request.call_args.kwargs["params"]
        if status == "partial":
            data["refunds"] = [{"total": "-3000"}, {"total": "-2000"}]
        else:
            data["status"] = "cancelled" if status == "canceled" else "refunded"
    else:
        assert "updated_at:>=" in client.graphql.call_args.args[1]["q"]
        if status == "partial":
            data.update(displayFinancialStatus="PARTIALLY_REFUNDED",
                        netPaymentSet={"shopMoney": {"amount": "45000", "currencyCode": "KRW"}})
        else:
            data.update({"cancelledAt": created} if status == "canceled" else {"displayFinancialStatus": "REFUNDED"})
    assert svc.sync_one(market)["upserted"] == 1
    if status == "partial":
        assert svc.sync_one(market)["upserted"] == 1
        assert row["status"] == "paid" and row["tracking_no"] == "existing"
        summary = net_profit_summary([o.to_dict() for o in svc.list_orders()])
        assert summary["excluded_count"] == 0 and summary["order_sales_krw"] == 45000
        return
    assert row["status"] == status and len(storage.rows) == 1
    assert row["tracking_no"] == "existing"
    summary = net_profit_summary([o.to_dict() for o in svc.list_orders()])
    assert summary["excluded_count"] == 1 and summary["order_sales_krw"] == 0


def test_concurrent_tracking_is_serialized_through_local_save(pair, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    svc, storage, _, a, b = pair
    svc.sync_one("smartstore")
    entered, release = Event(), Event()
    save = svc.sheets.update_tracking

    def slow_save(order_id, *args, **kwargs):
        if order_id == "one":
            entered.set()
            assert release.wait(5)
        return save(order_id, *args, **kwargs)

    monkeypatch.setattr(svc.sheets, "update_tracking", slow_save)
    a.update_tracking.return_value = True
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(svc.update_tracking, "one", "smartstore", "CJGLS", "123")
        try:
            assert entered.wait(5)
            other = OrderSyncService(viewer=None)
            blocked = other.update_tracking("one", "smartstore", "CJGLS", "456")
            assert not blocked["ok"] and "처리 중" in blocked["error"]
            assert other.update_tracking("two", "smartstore", "CJGLS", "789")["ok"]
        finally:
            release.set()
        assert first.result()["local_ok"]
    assert not svc.update_tracking("one", "smartstore", "CJGLS", "456")["ok"]
    a.update_tracking.assert_called_once()
    b.update_tracking.assert_called_once()


def test_tracking_claim_storage_failure_blocks_send(pair, monkeypatch):
    from src.seller_console.orders import tracking_claim

    svc, _, _, a, _ = pair
    svc.sync_one("smartstore")
    monkeypatch.setattr(tracking_claim, "state_update", MagicMock(side_effect=RuntimeError()))
    result = svc.update_tracking("one", "smartstore", "CJGLS", "123")
    assert not result["ok"] and "보내지 않았습니다" in result["error"]
    a.update_tracking.assert_not_called()


def test_expired_tracking_claim_cannot_release_successor(monkeypatch):
    from contextlib import ExitStack
    from src.seller_console.orders import tracking_claim as tc

    clock = MagicMock()
    monkeypatch.setattr(tc, "time", clock)
    clock.time.return_value = 100
    with ExitStack() as successor:
        with tc.claim_tracking("smartstore", "slow") as blocked:
            assert not blocked
            clock.time.return_value += tc._LEASE_SECONDS + 1
            assert not successor.enter_context(tc.claim_tracking("smartstore", "slow"))
        with tc.claim_tracking("smartstore", "slow") as blocked:
            assert blocked
        with tc.claim_tracking("coupang", "slow") as blocked:
            assert not blocked
    with tc.claim_tracking("smartstore", "slow") as blocked:
        assert not blocked


def test_market_approval_with_failed_local_save_blocks_immediate_retry(pair, monkeypatch):
    svc, _, _, a, _ = pair
    svc.sync_one("smartstore")
    a.update_tracking.return_value = True
    monkeypatch.setattr(svc.sheets, "update_tracking", MagicMock(return_value=False))
    result = svc.update_tracking("one", "smartstore", "CJGLS", "123")
    assert result["ok"] and not result["local_ok"]
    retry = svc.update_tracking("one", "smartstore", "CJGLS", "123")
    assert not retry["ok"] and "동기화" in retry["error"]
    a.update_tracking.assert_called_once()


def test_late_read_preserves_shipping_without_reporting_failure(pair):
    svc, storage, sources, a, b = pair
    assert svc.sync_one("smartstore")["upserted"] == 2
    assert svc.update_tracking("two", "smartstore", "CJGLS", "123")["ok"]
    result = svc.sync_one("smartstore")
    assert result["status"] == "ok" and result["protected"] == 1
    assert result["fetched"] == 2 and result["upserted"] == 1
    assert result["accounts"]["고코스모스"]["protected"] == 1
    assert storage.rows[1]["tracking_no"] == "123"
    b.split_ids = {"split"}
    result = svc.sync_one("smartstore")
    assert result["status"] == "fail"
    receipt = result["accounts"]["고코스모스"]
    assert receipt["status"] == "partial" and "1건 보류" in receipt["error"]
    assert b.update_tracking.call_count == 1


@pytest.mark.parametrize("change", ["none", "box", "seller", "account", "tracking", "hold", "cancel", "delivered", "no_tracking"])
def test_only_same_shipment_is_protected(change):
    db = sheets_adapter._InMemoryOrders()
    def items(tag, box, cancel=0):
        return json.dumps([{"order_account": tag, "options": {
            "shipment_box_id": box, "cancel_count": cancel, "hold_count_for_cancel": 0}}])
    shipped = dict(marketplace="coupang", order_id="1", user_id="seller", status="shipped",
                   items_json=items("account", 12), tracking_no="001")
    pending = dict(shipped, tracking_no="", status="preparing")
    if change == "box":
        pending["items_json"] = items("account", 13)
    elif change == "cancel":
        pending["items_json"] = items("account", 12, 1)
    elif change == "account":
        pending["items_json"] = items("other", 12)
    elif change == "seller":
        pending["user_id"] = "other"
    elif change == "tracking":
        pending["tracking_no"] = "002"
    elif change == "delivered":
        shipped["status"] = "delivered"
    elif change == "no_tracking":
        shipped["tracking_no"] = ""
    elif change == "hold":
        shipped["status"] = "split_hold"
        pending["_release_hold"] = "split_hold"
    db.upsert_rows([shipped])
    protected = []
    assert db.upsert_rows([pending], protected=protected) == 0
    assert protected == (["1"] if change == "none" else [])
    assert db.rows == [shipped]
