"""기존 즐겨찾기는 실제 화면으로 보내고, 미연결 작업은 실행하지 않는다."""
from unittest.mock import patch

import pytest


REDIRECTS = {
    "orders/auto": "orders",
    "ads/campaigns": "analytics",
    "ads/keywords": "keywords",
    "inventory/reorder": "catalog",
    "inventory/omni": "catalog",
    "wholesale/tiers": "catalog",
    "wholesale/applications": "catalog",
    "subscriptions": "billing",
    "me/subscriptions": "billing",
}


@pytest.mark.parametrize("path,target", REDIRECTS.items())
def test_retired_page_redirects_and_leaves_all_menus(flask_client, path, target):
    from src.seller_console.nav import tree

    url = "/seller/" + path
    response = flask_client.get(url)
    assert response.status_code == 302
    assert response.location == "/seller/" + target
    for is_app in (True, False):
        groups = tree(is_admin=True, owner_ok=True, shared=True, advanced=True, is_app=is_app)
        assert all(item["href"] != url for group in groups for item in group["items"])


@pytest.mark.parametrize("path", [
    "orders/auto/process", "ads/recommend", "inventory/reorder/approve", "inventory/omni/sync",
    "wholesale/applications/x/approve", "wholesale/applications/x/reject",
    "me/subscriptions/x/pause", "me/subscriptions/x/resume",
    "me/subscriptions/x/cancel", "me/subscriptions/x/skip",
])
def test_retired_posts_never_simulate_success(flask_client, path):
    with patch("src.seller_console.views._get_order_sync_service") as load:
        response = flask_client.post("/seller/" + path, json={"skus": ["SKU-1"]})
    load.assert_not_called()
    assert response.status_code == 410
    data = response.get_json()
    assert data["ok"] is False and "연결되지 않았어요" in data["error"]


def test_purchase_order_cannot_claim_success_even_when_flags_enabled(monkeypatch):
    from src.orders.auto_processor import OrderAutoProcessor

    monkeypatch.setenv("ORDER_AUTO_PROCESS_ENABLED", "1")
    monkeypatch.setenv("ORDER_AUTO_PLACE_PO", "1")
    processor = OrderAutoProcessor()
    order = processor.enqueue("ORD-PAID-1")
    assert processor.auto_review(order)
    result = processor.create_purchase_order(order)
    assert result["ok"] is False and result["order_id"] == order.order_id
    assert "공급처" in result["error"]
