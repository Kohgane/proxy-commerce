"""판매자센터 대신 릴레이 응답 대역으로 송장 처리의 끝까지 검증한다."""
import json
from unittest.mock import MagicMock

import pytest

from src.seller_console.market_adapters import coupang_adapter as cp, smartstore_adapter as ss
from src.seller_console.orders import sheets_adapter as sheets
from src.seller_console.orders.sync_service import OrderSyncService


@pytest.fixture
def service(monkeypatch):
    from src.db import image_translate_queue_pg as state
    monkeypatch.setattr(state, "_enabled", lambda: False)
    monkeypatch.setattr(state, "_MEM_STATE", {})
    monkeypatch.delenv("ADAPTER_DRY_RUN", raising=False)
    monkeypatch.setenv("COUPANG_VENDOR_ID", "A1234")
    db = sheets._InMemoryOrders()
    monkeypatch.setattr(sheets, "_order_backend", lambda: db)
    monkeypatch.setattr(cp, "_hmac_sign", lambda *args: {})
    db.upsert_rows([{"marketplace": "coupang", "order_id": "111", "status": "preparing",
                     "items_json": json.dumps([{"order_account": "test", "options": {"shipment_box_id": "222", "vendor_item_id": "333",
                                                            "cancel_count": 0, "hold_count_for_cancel": 0}}])}])
    svc = OrderSyncService(viewer=None)
    svc.adapters["coupang"].is_active = True
    monkeypatch.setattr("src.seller_console.orders.accounts.linked",
                        lambda market: [("test", "test", svc.adapters[market])])
    return svc, db


@pytest.mark.parametrize("code,box,success,expected", [
    (0, 222, True, True), (0, 222, False, False), (0, 111, True, False), (1, 222, True, False),
])
def test_response_must_approve_exact_box(service, monkeypatch, code, box, success, expected):
    svc, db = service
    relay = MagicMock()
    relay.return_value.status_code = 200
    relay.return_value.text = "response"
    relay.return_value.json.return_value = {"code": "200", "data": {"responseCode": code,
        "responseList": [{"shipmentBoxId": box, "succeed": success}]}}
    monkeypatch.setattr(cp, "relay_request", relay)
    result = svc.update_tracking("111", "coupang", "CJGLS", "1234567890")
    assert result["ok"] is result["local_ok"] is expected
    assert db.rows[0]["status"] == ("shipped" if expected else "preparing")
    assert relay.call_args.kwargs["json"]["orderSheetInvoiceApplyDtos"][0]["vendorItemId"] == 333
    assert relay.call_args.kwargs["retries"] == 0


def test_missing_box_does_not_guess_from_order(service, monkeypatch):
    svc, db = service
    relay = MagicMock()
    monkeypatch.setattr(cp, "relay_request", relay)
    db.rows[0]["items_json"] = "[]"
    assert not svc.update_tracking("111", "coupang", "CJGLS", "1234567890")["ok"]
    relay.assert_not_called()


@pytest.mark.parametrize("data", [{}, {"successProductOrderIds": ["another"]},
    {"successProductOrderIds": ["order"], "failProductOrderInfos": [{"productOrderId": "order"}]}])
def test_http_200_without_order_approval_does_not_ship(service, monkeypatch, data):
    svc, db = service
    db.rows[0].update(marketplace="smartstore", order_id="order")
    svc.adapters["smartstore"].is_active = True
    monkeypatch.setattr(ss, "_get_access_token", lambda: "test")
    relay = MagicMock()
    relay.return_value.status_code = 200
    relay.return_value.json.return_value = {"data": data}
    monkeypatch.setattr(ss, "relay_request", relay)
    assert not svc.update_tracking("order", "smartstore", "CJGLS", "1234567890")["ok"]
    assert db.rows[0]["status"] == "preparing"
    relay.assert_called_once()


@pytest.mark.parametrize("market,adapter", [("coupang", cp), ("smartstore", ss)])
@pytest.mark.parametrize("failure", ["timeout", "missing", "bad_json", "gateway", "rejected", "order_rejected", "wrong_order"])
def test_tracking_uncertainty_blocks_repeat_but_not_explicit_rejection(service, monkeypatch, market, adapter, failure):
    svc, db = service
    db.rows[0]["marketplace"] = market
    svc.adapters[market].is_active = True
    monkeypatch.setattr(ss, "_get_access_token", lambda: "test")
    relay = MagicMock()
    monkeypatch.setattr(adapter, "relay_request", relay)
    resp = relay.return_value
    resp.status_code = {"gateway": 502, "rejected": 400}.get(failure, 200)
    resp.text = "response"
    resp.json.return_value = {}
    if failure in ("order_rejected", "wrong_order"):
        same = failure == "order_rejected"
        if market == "coupang":
            resp.json.return_value = {"code": "200", "data": {"responseCode": 1, "responseList": [
                {"shipmentBoxId": 222 if same else 999, "succeed": False}]}}
        else:
            resp.json.return_value = {"data": {"failProductOrderInfos": [
                {"productOrderId": "111" if same else "999"}]}}
    if failure == "timeout":
        relay.side_effect = TimeoutError("private response")
    if failure == "bad_json":
        resp.json.side_effect = ValueError("private response")

    first = svc.update_tracking("111", market, "CJGLS", "1234567890")
    second = svc.update_tracking("111", market, "CJGLS", "1234567890")
    assert not first["ok"] and not second["ok"]
    assert db.rows[0]["status"] == "preparing"
    assert "private response" not in str(first)
    if failure in ("rejected", "order_rejected"):
        assert not first.get("tracking_unknown")
        assert relay.call_count == 2
    else:
        assert first["tracking_unknown"] and "판매자센터" in first["error"]
        assert "처리 중" in second["error"]
        relay.assert_called_once()


@pytest.mark.parametrize("market,adapter", [("coupang", cp), ("smartstore", ss)])
@pytest.mark.parametrize("cause", ["config", "host", "transport"])
def test_only_local_relay_rejections_release_tracking_claim(service, monkeypatch, market, adapter, cause):
    from src import market_relay as mr

    svc, db = service
    db.rows[0]["marketplace"] = market
    svc.adapters[market].is_active = True
    monkeypatch.setattr(ss, "_get_access_token", lambda: "test")
    if cause == "host":
        with pytest.raises(mr.RelayHostDenied) as caught:
            mr.assert_host_allowed("https://example.invalid/orders")
        error = caught.value
    else:
        error = (mr.RelayRequired if cause == "config" else mr.RelayError)("private details")
    relay = MagicMock(side_effect=error)
    monkeypatch.setattr(adapter, "relay_request", relay)
    first = svc.update_tracking("111", market, "CJGLS", "1234567890")
    second = svc.update_tracking("111", market, "CJGLS", "1234567890")
    assert not first["ok"] and not second["ok"]
    assert db.rows[0]["status"] == "preparing"
    assert "private details" not in str(first) and "example.invalid" not in str(first)
    if cause == "transport":
        assert first["tracking_unknown"] and relay.call_count == 1
    else:
        assert not first.get("tracking_unknown") and "보내지 않았습니다" in first["error"]
        assert relay.call_count == 2


@pytest.mark.parametrize("failed_write", [2, 3])
def test_tracking_attempt_is_durable_before_market_call(service, monkeypatch, failed_write):
    from src.seller_console.orders import tracking_claim as tc
    svc, db = service
    original = tc.state_update
    writes = []

    def update(key, callback):
        writes.append(key)
        if len(writes) == failed_write:
            raise RuntimeError("storage down")
        return original(key, callback)

    monkeypatch.setattr(tc, "state_update", update)
    relay = MagicMock(side_effect=TimeoutError())
    monkeypatch.setattr(cp, "relay_request", relay)
    assert not svc.update_tracking("111", "coupang", "CJGLS", "1234567890")["ok"]
    if failed_write == 2:
        relay.assert_not_called()
    else:
        saved = original(writes[0], lambda cur: cur)
        assert saved["state"] == "sending" and saved["account"] == "test" and saved["box"] == "222"
        original(writes[0], lambda cur: {**cur, "until": 1})
        assert not svc.update_tracking("111", "coupang", "CJGLS", "1234567890")["ok"]
        relay.assert_called_once()
