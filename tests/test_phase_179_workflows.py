from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture
def client():
    from src.order_webhook import app

    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


@pytest.mark.parametrize("fields", [{}, {"product_id": "P-001", "sku": "SKU-001"}])
def test_calculator_cannot_change_market_or_local_price(client, fields):
    # 계산기에 입력한 원가로는 실제 판매 상품과 계정을 확인할 수 없다.
    with patch("src.seller_console.market_status_sheets.MarketStatusSheetsAdapter.fetch_all") as fetch, \
         patch("src.seller_console.market_adapters.coupang_adapter.CoupangAdapter.update_price") as send, \
         patch("src.pricing.history_store.PriceHistoryStore.append") as history:
        resp = client.post("/seller/pricing/apply", json={"marketplace": "coupang", "price": 1, **fields})
    assert resp.status_code == 409 and resp.get_json()["ok"] is False
    fetch.assert_not_called()
    send.assert_not_called()
    history.assert_not_called()


def test_order_status_transition_endpoint_updates_status(client):
    from src.seller_console.orders.models import OrderStatus, UnifiedOrder

    svc = MagicMock()
    svc.list_orders.return_value = [
        UnifiedOrder(
            order_id="CP-001",
            marketplace="coupang",
            status=OrderStatus.PAID,
            placed_at=datetime(2024, 1, 1, 10, 0, 0),
            total_krw=Decimal("12000"),
        )
    ]
    svc.update_status.return_value = {"ok": True, "status": "preparing", "adapter": {"applied": False, "simulated": True}}

    with patch("src.seller_console.views._get_order_sync_service", return_value=svc):
        resp = client.post(
            "/seller/orders/coupang/CP-001/status",
            json={"next_status": "preparing"},
        )

    assert resp.status_code == 200
    data = resp.get_json()
    assert data["ok"] is True
    assert data["status"] == "preparing"
    svc.update_status.assert_called_once()


def test_order_status_transition_rejects_invalid_path(client):
    from src.seller_console.orders.models import OrderStatus, UnifiedOrder

    svc = MagicMock()
    svc.list_orders.return_value = [
        UnifiedOrder(
            order_id="CP-001",
            marketplace="coupang",
            status=OrderStatus.NEW,
            placed_at=datetime(2024, 1, 1, 10, 0, 0),
            total_krw=Decimal("12000"),
        )
    ]

    with patch("src.seller_console.views._get_order_sync_service", return_value=svc):
        resp = client.post(
            "/seller/orders/coupang/CP-001/status",
            json={"next_status": "delivered"},
        )

    assert resp.status_code == 400
    data = resp.get_json()
    assert data["ok"] is False
    assert "신규접수" in data["error"] and "배송완료" in data["error"]
    assert "변경할 수 없습니다" in data["error"]
    assert set(data["allowed"]) == {"paid", "canceled"}

    with patch("src.seller_console.views._get_order_sync_service", return_value=svc):
        bulk = client.post("/seller/orders/bulk/status", json={
            "items": [{"order_id": "CP-001", "marketplace": "coupang"}],
            "next_status": "delivered",
        }).get_json()
    assert not bulk["ok"] and bulk["failed_count"] == 1 and bulk["success_count"] == 0
    assert bulk["results"][0]["error"] == data["error"]
    assert bulk["results"][0]["allowed"] == data["allowed"]
    svc.update_status.assert_not_called()
