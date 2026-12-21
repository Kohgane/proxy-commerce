"""tests/test_orders_sync_shopify.py — Shopify 주문수집·배송추적 (Phase 206).

- OrderSyncService.adapters에 shopify 포함
- ShopifyAdapter.fetch_orders_unified GraphQL mock 검증 + 상태 매핑
- update_tracking: fulfillmentOrders 조회 → fulfillmentCreateV2 성공/실패/userErrors
- 자격증명 미설정·ADAPTER_DRY_RUN 안전 처리
"""
from __future__ import annotations

import os
import sys
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


def _resp(status_code: int, payload: dict):
    r = MagicMock()
    r.status_code = status_code
    r.json.return_value = payload
    return r


MOCK_ORDERS_PAGE = {
    "data": {
        "orders": {
            "edges": [
                {
                    "node": {
                        "id": "gid://shopify/Order/450789469",
                        "name": "#1001",
                        "createdAt": "2026-06-10T10:00:00Z",
                        "processedAt": "2026-06-10T10:05:00Z",
                        "cancelledAt": None,
                        "displayFinancialStatus": "PAID",
                        "displayFulfillmentStatus": "UNFULFILLED",
                        "totalPriceSet": {"shopMoney": {"amount": "79000", "currencyCode": "KRW"}},
                        "totalShippingPriceSet": {"shopMoney": {"amount": "3000"}},
                        "customer": {"firstName": "철", "lastName": "수"},
                        "shippingAddress": {"phone": "010-1234-5678", "city": "서울"},
                        "lineItems": {
                            "edges": [
                                {"node": {"sku": "SHP-1", "title": "테스트 상품", "quantity": 2,
                                          "originalUnitPriceSet": {"shopMoney": {"amount": "38000"}}}}
                            ]
                        },
                    }
                }
            ],
            "pageInfo": {"hasNextPage": False, "endCursor": "c1"},
        }
    }
}


# ---------------------------------------------------------------------------
# 1. OrderSyncService 등록
# ---------------------------------------------------------------------------

class TestSyncServiceRegistration:
    def test_shopify_in_adapters(self):
        with patch("src.seller_console.orders.sheets_adapter.OrderSheetsAdapter") as MockSheets:
            MockSheets.return_value = MagicMock()
            from src.seller_console.orders.sync_service import OrderSyncService
            svc = OrderSyncService()
        assert "shopify" in svc.adapters


# ---------------------------------------------------------------------------
# 2. fetch_orders_unified
# ---------------------------------------------------------------------------

class TestShopifyOrdersFetch:
    @pytest.fixture
    def configured(self, monkeypatch):
        monkeypatch.setenv("SHOPIFY_SHOP", "testshop.myshopify.com")
        monkeypatch.setenv("SHOPIFY_CLIENT_ID", "cid_test")
        monkeypatch.setenv("SHOPIFY_CLIENT_SECRET", "shpss_test")
        monkeypatch.delenv("ADAPTER_DRY_RUN", raising=False)

    def test_fetch_orders_unified_mock(self, configured):
        from src.seller_console.market_adapters.shopify_adapter import ShopifyAdapter
        adapter = ShopifyAdapter()
        with patch.object(adapter, "_market") as m:
            m.return_value.is_configured.return_value = True
            m.return_value.graphql.return_value = _resp(200, MOCK_ORDERS_PAGE)
            orders = adapter.fetch_orders_unified()

        assert len(orders) == 1
        o = orders[0]
        assert o["order_id"] == "450789469"
        assert o["marketplace"] == "shopify"
        assert o["status"] == "paid"  # PAID + UNFULFILLED
        assert o["total_krw"] == "79000"
        assert o["order_name"] == "#1001"
        assert o["currency"] == "KRW"
        assert len(o["items"]) == 1
        assert o["items"][0]["sku"] == "SHP-1"
        assert o["items"][0]["qty"] == 2
        # 마스킹 검증
        assert o["buyer_phone_masked"].endswith("****")
        assert o["buyer_name_masked"][0] == "철"

    def test_fetch_orders_not_configured(self, monkeypatch):
        for k in ("SHOPIFY_SHOP", "SHOPIFY_CLIENT_ID", "SHOPIFY_CLIENT_SECRET",
                  "SHOPIFY_AUTO_TOKEN", "SHOPIFY_ACCESS_TOKEN", "SHOPIFY_ADMIN_TOKEN"):
            monkeypatch.delenv(k, raising=False)
        from src.seller_console.market_adapters.shopify_adapter import ShopifyAdapter
        with pytest.raises(RuntimeError):
            ShopifyAdapter().fetch_orders_unified()

    def test_fetch_orders_dry_run(self, configured, monkeypatch):
        monkeypatch.setenv("ADAPTER_DRY_RUN", "1")
        from src.seller_console.market_adapters.shopify_adapter import ShopifyAdapter
        with pytest.raises(RuntimeError):
            ShopifyAdapter().fetch_orders_unified()

    def test_fetch_orders_graphql_error_returns_empty(self, configured):
        from src.seller_console.market_adapters.shopify_adapter import ShopifyAdapter
        adapter = ShopifyAdapter()
        with patch.object(adapter, "_market") as m:
            m.return_value.is_configured.return_value = True
            m.return_value.graphql.return_value = _resp(200, {"errors": [{"message": "access denied"}]})
            with pytest.raises(RuntimeError):
                adapter.fetch_orders_unified()

    def test_status_mapping(self):
        from src.seller_console.market_adapters.shopify_adapter import ShopifyAdapter
        a = ShopifyAdapter()
        assert a._map_order_status("PAID", "UNFULFILLED", False) == "paid"
        assert a._map_order_status("PAID", "FULFILLED", False) == "delivered"
        assert a._map_order_status("REFUNDED", "FULFILLED", False) == "returned"
        assert a._map_order_status("PAID", "FULFILLED", True) == "canceled"
        assert a._map_order_status("PENDING", "UNFULFILLED", False) == "new"


# ---------------------------------------------------------------------------
# 3. update_tracking
# ---------------------------------------------------------------------------

FO_PAGE = {"data": {"order": {
    "cancelledAt": None, "displayFinancialStatus": "PAID",
    "netPaymentSet": {"shopMoney": {"amount": "45000", "currencyCode": "KRW"}},
    "fulfillmentOrders": {"pageInfo": {"hasNextPage": False}, "edges": [
        {"node": {"id": "gid://shopify/FulfillmentOrder/77", "status": "OPEN",
                  "lineItems": {"pageInfo": {"hasNextPage": False}, "nodes": [
                      {"id": "keep", "remainingQuantity": 1, "requiresShipping": True},
                      {"id": "removed", "remainingQuantity": 0, "requiresShipping": True},
                  ]}}}
    ]}
}}}
FULFILL_OK = {"data": {"fulfillmentCreateV2": {"fulfillment": {"id": "gid://shopify/Fulfillment/9", "status": "SUCCESS"}, "userErrors": []}}}
FULFILL_ERR = {"data": {"fulfillmentCreateV2": {"fulfillment": None, "userErrors": [{"field": ["x"], "message": "bad"}]}}}


class TestShopifyUpdateTracking:
    @pytest.fixture
    def configured(self, monkeypatch):
        monkeypatch.setenv("SHOPIFY_SHOP", "testshop.myshopify.com")
        monkeypatch.setenv("SHOPIFY_CLIENT_ID", "cid_test")
        monkeypatch.setenv("SHOPIFY_CLIENT_SECRET", "shpss_test")
        monkeypatch.delenv("ADAPTER_DRY_RUN", raising=False)

    @pytest.mark.parametrize("case, hint", [
        (401, "인증"), (503, "조회"), ("errors", "조회"), ("timeout", "조회"),
        ("cancel", "취소"), ("split", "여러 개"), ("empty", "발송 내역"), ("partial", "상품·수량"),
    ])
    def test_preflight_refusal_does_not_send_or_hold(self, configured, monkeypatch, caplog, case, hint):
        from copy import deepcopy
        from src.db import image_translate_queue_pg as state
        from src.seller_console.orders import sheets_adapter as sheets
        from src.seller_console.orders.sync_service import OrderSyncService
        monkeypatch.setattr(state, "_enabled", lambda: False)
        monkeypatch.setattr(state, "_MEM_STATE", {})
        db = sheets._InMemoryOrders()
        db.upsert_rows([{"marketplace": "shopify", "order_id": "42", "status": "preparing", "items_json": "[]"}])
        monkeypatch.setattr(sheets, "_order_backend", lambda: db)
        svc = OrderSyncService(viewer=None)
        page = deepcopy(FO_PAGE)
        order = page["data"]["order"]
        groups = order["fulfillmentOrders"]
        if case == "errors":
            page["errors"] = [{"message": "private-detail"}]
        elif case == "cancel":
            order["cancelledAt"] = "2026-01-01"
        elif case == "split":
            groups["edges"].append(deepcopy(groups["edges"][0]))
            groups["edges"][1]["node"]["id"] += "1"
        elif case == "empty":
            groups["edges"].clear()
        elif case == "partial":
            groups["pageInfo"]["hasNextPage"] = True
        query = MagicMock(return_value=_resp(case if isinstance(case, int) else 200, page))
        if case == "timeout":
            query.side_effect = TimeoutError("private-detail")
        monkeypatch.setattr(svc.adapters["shopify"]._market(), "graphql", query)
        for _ in range(2):
            result = svc.update_tracking("42", "shopify", "CJGLS", "1234567890")
            assert result.get("tracking_not_sent") and not result.get("tracking_unknown") and not result["ok"]
            assert hint in result["error"] and "private-detail" not in str(result) + caplog.text
        assert query.call_count == 2 and all("mutation" not in call.args[0] for call in query.call_args_list)
        assert db.rows[0]["status"] == "preparing" and not db.rows[0].get("tracking_no")

    @pytest.mark.parametrize("failure", ["timeout", "invalid", "pending", "mixed", "errors", 307, 408, 409, 503])
    def test_lost_creation_response_never_replays(self, configured, monkeypatch, failure):
        import requests
        from src.db import image_translate_queue_pg as state
        from src.seller_console.orders import sheets_adapter as sheets
        from src.seller_console.orders.sync_service import OrderSyncService
        monkeypatch.setattr(state, "_enabled", lambda: False)
        monkeypatch.setattr(state, "_MEM_STATE", {})
        monkeypatch.setenv("SHOPIFY_RETRY_MAX", "5")
        db = sheets._InMemoryOrders()
        db.upsert_rows([{"marketplace": "shopify", "order_id": "42", "status": "preparing", "items_json": "[]"}])
        monkeypatch.setattr(sheets, "_order_backend", lambda: db)
        svc = OrderSyncService(viewer=None)
        market = svc.adapters["shopify"]._market()
        monkeypatch.setattr(market, "_access_token", lambda: "test")
        monkeypatch.setattr(market, "_sleep", lambda _: None)
        response = _resp(failure if isinstance(failure, int) else 200, {})
        if failure == "timeout":
            response = requests.Timeout("lost")
        elif failure == "invalid":
            response.json.side_effect = ValueError("bad response")
        elif failure == "pending":
            response.json.return_value = {"data": {"fulfillmentCreateV2": {
                "fulfillment": {"id": "123", "status": "PENDING"}, "userErrors": []}}}
        elif failure == "mixed":
            response.json.return_value = {**FULFILL_OK, "errors": [{"message": "partial"}]}
        elif failure == "errors":
            response.json.return_value = {"errors": [{"message": "unknown"}]}
        request = MagicMock(side_effect=[requests.Timeout(), _resp(200, FO_PAGE), response, _resp(200, FULFILL_OK)])
        monkeypatch.setattr(market._session, "request", request)
        first = svc.update_tracking("42", "shopify", "CJGLS", "1234567890")
        assert first.get("tracking_unknown") and not first["ok"] and not first["local_ok"]
        assert "마켓 재조회" in first["error"] and "동기화" not in first["error"]
        assert not svc.update_tracking("42", "shopify", "CJGLS", "1234567890")["ok"]
        assert db.rows[0]["status"] == "preparing" and not db.rows[0].get("tracking_no")
        assert request.call_count == 3  # 조회 재시도 1회 포함, 생성 1회
        assert request.call_args.kwargs["allow_redirects"] is False
        assert "fulfillmentCreateV2" in request.call_args.kwargs["json"]["query"]

    @pytest.mark.parametrize("case", [
        "open", "sent", "synced", "approved", "cancel", "wrong_store", "wrong_order", "wrong_number",
        "partial", "missing", "multiple", "changed", "error", "private",
    ])
    def test_shopify_recheck_never_creates_fulfillment(self, configured, monkeypatch, case):
        import requests
        from src.db import image_translate_queue_pg as state
        from src.seller_console.orders import sheets_adapter as sheets, tracking_claim as tc
        from src.seller_console.orders.sync_service import OrderSyncService
        from src.seller_console.orders.tracking_recheck import recheck, ReviewRequired
        monkeypatch.setattr(state, "_enabled", lambda: False)
        monkeypatch.setattr(state, "_MEM_STATE", {})
        db = sheets._InMemoryOrders()
        db.upsert_rows([{"marketplace": "shopify", "order_id": "42", "status": "preparing", "items_json": "[]"}])
        monkeypatch.setattr(sheets, "_order_backend", lambda: db)
        svc = OrderSyncService(viewer=None)
        market = svc.adapters["shopify"]._market()
        request = MagicMock(side_effect=[_resp(200, FO_PAGE), requests.Timeout()])
        monkeypatch.setattr(market, "graphql", request)
        send = lambda: svc.update_tracking("42", "shopify", "CJGLS", "1234567890")
        assert send().get("tracking_unknown")
        key = tc._key("shopify", "42")
        tc.state_update(key, lambda cur: {**cur, "until": 1, "state": "approved" if case == "approved" else "unknown"})
        assert not send()["ok"] and request.call_count == 2
        row = db.rows[0]
        if case == "wrong_store":
            monkeypatch.setenv("SHOPIFY_SHOP", "another.myshopify.com")
        if case == "private":
            row["user_id"] = "private"
        if case == "synced":
            row["status"] = "delivered"
        held, ready = tc.order_tracking_snapshot(svc.list_orders())
        assert held and bool(ready) == (case not in ("wrong_store", "private"))
        shipment = {"id": "shipment", "status": "SUCCESS", "trackingInfo": [
            {"number": "other" if case == "wrong_number" else "1234567890", "company": "CJGLS"}]}
        order = {"id": "gid://shopify/Order/42", "cancelledAt": None, "displayFinancialStatus": "PAID",
                 "displayFulfillmentStatus": "UNFULFILLED", "fulfillments": []}
        if case in ("sent", "synced", "wrong_number", "multiple", "changed"):
            order.update(displayFulfillmentStatus="FULFILLED", fulfillments=[shipment] * (2 if case == "multiple" else 1))
        if case == "missing":
            del order["fulfillments"]
        if case == "wrong_order":
            order["id"] += "0"
        if case == "cancel":
            order["cancelledAt"] = "2026-01-01"
        if case == "partial":
            order["displayFulfillmentStatus"] = "PARTIALLY_FULFILLED"

        def read(query, variables):
            assert "mutation" not in query and variables == {"id": "gid://shopify/Order/42"}
            if case == "changed":
                row["status"] = "canceled"
            return _resp(200, {"data": {"order": order}, "errors": ["error"] if case == "error" else []})

        request.side_effect = read
        if case in ("open", "sent", "synced"):
            recheck(svc, "shopify", "42")
            if case == "open":
                assert not state.state_get(key) and not row.get("tracking_no")
            else:
                assert row["tracking_no"] == "1234567890"
                assert row["status"] == ("delivered" if case == "synced" else "shipped")
                assert state.state_get(key)["state"] == "approved"
        else:
            with pytest.raises(ReviewRequired):
                recheck(svc, "shopify", "42")
            assert state.state_get(key)["state"] in ("approved", "unknown") and not row.get("tracking_no")
        assert request.call_count == (2 if case in ("private", "wrong_store") else 3)

    @pytest.mark.parametrize("case", ["expired", "replaced", "cancel", "number", "account", "storage", "auth_failure", "slow"])
    def test_shopify_checks_lease_after_auth_before_create(self, configured, monkeypatch, case):
        from src.db import image_translate_queue_pg as state
        from src.seller_console.orders import sheets_adapter as sheets, tracking_claim as tc
        from src.seller_console.orders.sync_service import OrderSyncService
        monkeypatch.setattr(state, "_enabled", lambda: False)
        monkeypatch.setattr(state, "_MEM_STATE", {})
        monkeypatch.setenv("SHOPIFY_TIMEOUT_SEC", "999")
        clock = MagicMock()
        clock.time.return_value = 1000
        monkeypatch.setattr(tc, "time", clock)
        db = sheets._InMemoryOrders()
        db.upsert_rows([{"marketplace": "shopify", "order_id": "42", "status": "preparing", "items_json": "[]"}])
        monkeypatch.setattr(sheets, "_order_backend", lambda: db)
        svc = OrderSyncService(viewer=None)
        market = svc.adapters["shopify"]._market()
        key = tc._key("shopify", "42")

        def authenticate():
            if request.call_count:
                clock.time.return_value += tc._LEASE_SECONDS - 1
                if case == "expired":
                    clock.time.return_value += 1
                elif case == "replaced":
                    tc.state_update(key, lambda cur: {"token": "next", "until": 3000})
                elif case == "cancel":
                    db.rows[0]["status"] = "canceled"
                elif case == "number":
                    db.rows[0]["tracking_no"] = "other"
                elif case == "account":
                    monkeypatch.setenv("SHOPIFY_SHOP", "other.myshopify.com")
                elif case == "auth_failure":
                    raise RuntimeError("token unavailable")
                elif case == "storage":
                    monkeypatch.setattr(tc, "state_update", MagicMock(side_effect=RuntimeError("offline")))
            return "test"

        def respond(*args, **kwargs):
            if "mutation" not in kwargs["json"]["query"]:
                return _resp(200, FO_PAGE)
            claim = state.state_get(key)
            assert claim["state"] == "sending" and claim["until"] == clock.time() + tc._LEASE_SECONDS
            assert kwargs["timeout"] == 60
            return _resp(200, FULFILL_OK)

        request = MagicMock(side_effect=respond)
        monkeypatch.setattr(market, "_access_token", authenticate)
        monkeypatch.setattr(market._session, "request", request)
        result = svc.update_tracking("42", "shopify", "CJGLS", "1234567890")
        assert result["ok"] is (case == "slow") and not result.get("tracking_unknown")
        assert request.call_count == (2 if case == "slow" else 1)
        if case != "slow":
            assert result["tracking_not_sent"] and "송장을 보내지 않았습니다" in result["error"]
            hint = {"auth_failure": "인증", "storage": "기록", "account": "판매점",
                    "cancel": "주문 상태", "number": "송장 정보"}.get(case, "전송 시간")
            assert hint in result["error"] and not result.get("error_body")
        if case == "replaced":
            assert state.state_get(key)["token"] == "next"

    @pytest.mark.parametrize("sku", ["A", "B"])
    def test_forwarder_rejects_multiple_remaining_skus(self, configured, sku):
        from copy import deepcopy
        from src.seller_console.market_adapters.shopify_adapter import ShopifyAdapter
        adapter = ShopifyAdapter()
        payload = deepcopy(FO_PAGE)
        lines = payload["data"]["order"]["fulfillmentOrders"]["edges"][0]["node"]["lineItems"]["nodes"]
        lines[0]["sku"] = "A"
        lines[1].update(remainingQuantity=1, sku="B")
        with patch.object(adapter, "_market") as market:
            request = market.return_value.graphql
            request.return_value = _resp(200, payload)
            assert not adapter.update_tracking("42", "CJ", "111" if sku == "A" else "222", expected_sku=sku)
            request.assert_called_once()
            assert "requiresShipping sku" in request.call_args.args[0]

    def test_forwarder_shopify_single_sku_and_repeat(self, configured, monkeypatch):
        import json
        from copy import deepcopy
        from src.db import image_translate_queue_pg as state
        from src.seller_console.orders import sheets_adapter as sheets
        from src.orders.tracker import OrderTracker
        from src.markets.adapters.shopify import ShopifyAdapter
        monkeypatch.setattr(state, "_enabled", lambda: False)
        monkeypatch.setattr(state, "_MEM_STATE", {})
        db = sheets._InMemoryOrders()
        monkeypatch.setattr(sheets, "_order_backend", lambda: db)
        db.upsert_rows([{"marketplace": "shopify", "order_id": "42", "status": "preparing",
                         "items_json": json.dumps([{"sku": "A"}, {"sku": "B"}])}])
        payload = deepcopy(FO_PAGE)
        payload["data"]["order"]["fulfillmentOrders"]["edges"][0]["node"]["lineItems"]["nodes"][0]["sku"] = "A"
        event = dict(marketplace="shopify", order_id="42", carrier="cj", status="shipped",
                     sku="A", tracking_number="1234567890")
        tracker = OrderTracker()
        with patch.object(ShopifyAdapter, "_access_token", return_value="test"), patch(
            "requests.Session.request", side_effect=[_resp(200, payload), _resp(200, FULFILL_OK)]
        ) as request:
            assert not tracker.process_tracking(event)["ok"]
            assert not tracker.process_tracking(dict(event, sku="B", tracking_number="222"))["ok"]
            request.assert_not_called()
            db.rows[0]["items_json"] = json.dumps([{"sku": "A"}])
            assert tracker.process_tracking(event)["ok"]
            assert tracker.process_tracking(event)["duplicate"]
            assert not tracker.process_tracking(dict(event, tracking_number="222"))["ok"]
            assert request.call_count == 2

    @pytest.mark.parametrize("case", [
        "ok", "remaining_two", "local_two", "local_missing", "original_two", "previous_box",
        "previous_shipment", "partial", "missing_history", "other_sku", "truncated",
    ])
    def test_single_forwarder_webhook_checks_remaining_quantity(self, configured, monkeypatch, case):
        from copy import deepcopy
        from src.db import image_translate_queue_pg as state
        from src.seller_console.orders import sheets_adapter as sheets
        from src.markets.adapters.shopify import ShopifyAdapter
        from src.order_webhook import app
        monkeypatch.setenv("FORWARDER_TRACKING_SECRET", "test")
        monkeypatch.setattr(state, "_enabled", lambda: False)
        monkeypatch.setattr(state, "_MEM_STATE", {})
        db = sheets._InMemoryOrders()
        monkeypatch.setattr(sheets, "_order_backend", lambda: db)
        db.upsert_rows([{"marketplace": "shopify", "order_id": "42", "status": "preparing",
                         "items_json": '[{"sku":"A"}]'}])
        if case != "local_missing":
            db.rows[0]["items_json"] = '[{"sku":"A","qty":2}]' if case == "local_two" else '[{"sku":"A","qty":1}]'
        payload = deepcopy(FO_PAGE)
        order = payload["data"]["order"]
        order["displayFulfillmentStatus"] = "PARTIALLY_FULFILLED" if case == "partial" else "UNFULFILLED"
        if case != "missing_history":
            order["fulfillments"] = [{"id": "prior"}] if case == "previous_shipment" else []
        order["lineItems"] = {"pageInfo": {"hasNextPage": case == "truncated"}, "nodes": [
            {"sku": "B" if case == "other_sku" else "A", "quantity": 2 if case == "original_two" else 1}]}
        if case == "previous_box":
            order["fulfillmentOrders"]["edges"].append({"node": {"id": "old", "status": "CLOSED"}})
        line = payload["data"]["order"]["fulfillmentOrders"]["edges"][0]["node"]["lineItems"]["nodes"][0]
        line.update(sku="A", remainingQuantity=2 if case == "remaining_two" else 1)
        event = dict(marketplace="shopify", order_id="42", carrier="cj", status="shipped",
                     sku="A", tracking_number="001234567890", single_unit=False)
        with patch.object(ShopifyAdapter, "graphql", side_effect=[_resp(200, payload), _resp(200, FULFILL_OK)]) as api, \
                patch("src.order_webhook.status_tracker") as sheet, patch("src.order_webhook.notifier") as notify:
            res = app.test_client().post("/webhook/forwarder/tracking/single", json=event,
                                         headers={"Authorization": "Bearer test"})
            assert res.status_code == (200 if case == "ok" else 409)
            if case in ("local_two", "local_missing"):
                api.assert_not_called()
            else:
                assert api.call_count == (2 if case == "ok" else 1)
                assert api.call_args_list[0].args[1]["single"] is True
            assert sheet.update_status.called == notify.notify_tracking_update.called == (case == "ok")
            if case != "ok":
                assert res.json["tracking_not_sent"] and not db.rows[0].get("tracking_no")

    def test_update_tracking_success(self, configured):
        from src.seller_console.market_adapters.shopify_adapter import ShopifyAdapter
        adapter = ShopifyAdapter()
        with patch.object(adapter, "_market") as m:
            m.return_value.is_configured.return_value = True
            m.return_value.graphql.side_effect = [_resp(200, FO_PAGE), _resp(200, FULFILL_OK)]
            assert adapter.update_tracking("450789469", "CJ대한통운", "12345678") is True

    @pytest.mark.parametrize("financial", ["PARTIALLY_REFUNDED", "AUTHORIZED", "PENDING", "PARTIALLY_PAID", "REFUNDED"])
    def test_only_paid_remaining_units_can_ship(self, configured, financial):
        from copy import deepcopy
        from src.seller_console.market_adapters.shopify_adapter import ShopifyAdapter
        adapter = ShopifyAdapter()
        page = deepcopy(FO_PAGE)
        page["data"]["order"]["displayFinancialStatus"] = financial
        with patch.object(adapter, "_market") as m:
            request = m.return_value.graphql
            request.side_effect = [_resp(200, page), _resp(200, FULFILL_OK)]
            ok = adapter.update_tracking("42", "CJ", "123")
            if financial != "PARTIALLY_REFUNDED":
                assert not ok and request.call_count == 1
                return
            assert ok
            groups = request.call_args.args[1]["fulfillment"]["lineItemsByFulfillmentOrder"]
            assert groups[0]["fulfillmentOrderLineItems"] == [{"id": "keep", "quantity": 1}]

    @pytest.mark.parametrize("case", ["zero", "canceled", "truncated", "held", "split", "no_units"])
    def test_incomplete_or_ambiguous_fulfillment_does_not_mutate(self, configured, case):
        from copy import deepcopy
        from src.seller_console.market_adapters.shopify_adapter import ShopifyAdapter
        adapter = ShopifyAdapter()
        page = deepcopy(FO_PAGE)
        order = page["data"]["order"]
        edges = order["fulfillmentOrders"]["edges"]
        group = edges[0]["node"]
        if case == "zero":
            order["netPaymentSet"]["shopMoney"]["amount"] = "0"
        elif case == "canceled":
            order["cancelledAt"] = "2026-12-01T00:00:00Z"
        elif case == "truncated":
            group["lineItems"]["pageInfo"]["hasNextPage"] = True
        elif case == "held":
            group["status"] = "ON_HOLD"
        elif case == "split":
            edges.append({"node": {**group, "id": "second"}})
        else:
            group["lineItems"]["nodes"][0]["remainingQuantity"] = 0
        with patch.object(adapter, "_market") as m:
            request = m.return_value.graphql
            request.return_value = _resp(200, page)
            assert not adapter.update_tracking("42", "CJ", "123")
            assert request.call_count == 1

    def test_update_tracking_user_errors(self, configured):
        from src.seller_console.market_adapters.shopify_adapter import ShopifyAdapter
        adapter = ShopifyAdapter()
        with patch.object(adapter, "_market") as m:
            m.return_value.is_configured.return_value = True
            m.return_value.graphql.side_effect = [_resp(200, FO_PAGE), _resp(200, FULFILL_ERR)]
            assert adapter.update_tracking("450789469", "CJ", "123") is False

    def test_update_tracking_no_fulfillment_orders(self, configured):
        empty = {"data": {"order": {"fulfillmentOrders": {"edges": []}}}}
        from src.seller_console.market_adapters.shopify_adapter import ShopifyAdapter
        adapter = ShopifyAdapter()
        with patch.object(adapter, "_market") as m:
            m.return_value.is_configured.return_value = True
            m.return_value.graphql.return_value = _resp(200, empty)
            assert adapter.update_tracking("450789469", "CJ", "123") is False

    def test_update_tracking_not_configured(self, monkeypatch):
        for k in ("SHOPIFY_SHOP", "SHOPIFY_CLIENT_ID", "SHOPIFY_CLIENT_SECRET",
                  "SHOPIFY_AUTO_TOKEN", "SHOPIFY_ACCESS_TOKEN", "SHOPIFY_ADMIN_TOKEN"):
            monkeypatch.delenv(k, raising=False)
        from src.seller_console.market_adapters.shopify_adapter import ShopifyAdapter
        assert ShopifyAdapter().update_tracking("1", "CJ", "123") is False

    def test_update_tracking_dry_run(self, configured, monkeypatch):
        monkeypatch.setenv("ADAPTER_DRY_RUN", "1")
        from src.seller_console.market_adapters.shopify_adapter import ShopifyAdapter
        assert ShopifyAdapter().update_tracking("1", "CJ", "123") is True
