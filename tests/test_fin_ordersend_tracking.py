"""판매자센터 대신 릴레이 응답 대역으로 송장 처리의 끝까지 검증한다."""
import json
from unittest.mock import MagicMock

import pytest

from src.seller_console.market_adapters import coupang_adapter as cp, smartstore_adapter as ss
from src.seller_console.orders import sheets_adapter as sheets
from src.seller_console.orders.sync_service import OrderSyncService


@pytest.fixture
def service(monkeypatch):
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
