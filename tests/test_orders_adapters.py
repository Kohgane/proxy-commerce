"""tests/test_orders_adapters.py — 마켓 어댑터 fetch_orders_unified / update_tracking 테스트."""
from __future__ import annotations

import os
import sys
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.seller_console.orders.models import OrderStatus, UnifiedOrder


# ---------------------------------------------------------------------------
# CoupangAdapter
# ---------------------------------------------------------------------------

class TestCoupangOrdersUnified:
    @pytest.mark.parametrize("dry_run", [False, True])
    def test_unavailable_never_returns_fake_orders(self, monkeypatch, dry_run):
        from src.seller_console.market_adapters.coupang_adapter import CoupangAdapter
        for name in ("COUPANG_VENDOR_ID", "COUPANG_ACCESS_KEY", "COUPANG_SECRET_KEY"):
            monkeypatch.setenv(name, "test" if dry_run else "")
        monkeypatch.setenv("ADAPTER_DRY_RUN", "1" if dry_run else "0")
        with patch("src.seller_console.market_adapters.coupang_adapter.relay_request") as request:
            with pytest.raises(RuntimeError):
                CoupangAdapter().fetch_orders_unified()
            request.assert_not_called()

    @pytest.mark.parametrize("response", [None, {"code": 500, "data": []},
        {"code": 200}, {"code": 200, "data": [], "nextToken": "more"}])
    def test_incomplete_response_is_not_empty_success(self, monkeypatch, response):
        from src.seller_console.market_adapters.coupang_adapter import CoupangAdapter
        for name in ("COUPANG_VENDOR_ID", "COUPANG_ACCESS_KEY", "COUPANG_SECRET_KEY"):
            monkeypatch.setenv(name, "test")
        monkeypatch.setenv("ADAPTER_DRY_RUN", "0")
        with patch("src.seller_console.market_adapters.coupang_adapter.relay_request") as request:
            request.return_value.json.return_value = response
            with pytest.raises(RuntimeError, match="완료되지"):
                CoupangAdapter().fetch_orders_unified()
            assert request.call_count == 1

    def test_transport_failure_is_redacted(self, monkeypatch):
        from src.seller_console.market_adapters.coupang_adapter import CoupangAdapter
        for name in ("COUPANG_VENDOR_ID", "COUPANG_ACCESS_KEY", "COUPANG_SECRET_KEY"):
            monkeypatch.setenv(name, "test")
        monkeypatch.setenv("ADAPTER_DRY_RUN", "0")
        with patch("src.seller_console.market_adapters.coupang_adapter.relay_request", side_effect=RuntimeError("signed-secret")):
            with pytest.raises(RuntimeError) as error:
                CoupangAdapter().fetch_orders_unified()
            assert "signed-secret" not in str(error.value)

    def test_update_tracking_dry_run(self, monkeypatch):
        """ADAPTER_DRY_RUN=1 → 전송 없이 미반영 (API 미호출).

        ※ F45: 반환이 bool → dict(`{ok, http_status, body, error}`)이다. 실패 사유(응답 원문)를
          로그로만 흘리지 않기 위해서다.
        """
        monkeypatch.setenv("COUPANG_VENDOR_ID", "V001")
        monkeypatch.setenv("COUPANG_ACCESS_KEY", "AK001")
        monkeypatch.setenv("COUPANG_SECRET_KEY", "SK001")
        monkeypatch.setenv("ADAPTER_DRY_RUN", "1")

        from src.seller_console.market_adapters.coupang_adapter import CoupangAdapter
        result = CoupangAdapter().update_tracking("ORDER-001", courier="CJ", tracking_no="123456")
        assert result["ok"] is False
        monkeypatch.delenv("ADAPTER_DRY_RUN", raising=False)

    def test_update_tracking_no_api_keys(self, monkeypatch):
        """API 키 없음 → 실패 + **사유**(F45: 예전엔 사유 없는 False)."""
        monkeypatch.delenv("COUPANG_VENDOR_ID", raising=False)
        monkeypatch.delenv("COUPANG_ACCESS_KEY", raising=False)
        monkeypatch.delenv("COUPANG_SECRET_KEY", raising=False)

        from src.seller_console.market_adapters.coupang_adapter import CoupangAdapter
        result = CoupangAdapter().update_tracking("ORDER-001", courier="CJ", tracking_no="123456")
        assert result["ok"] is False
        assert "자격증명" in result["error"]

    # ★ 실제 호출 경로는 `relay_request`다(고정 IP 릴레이 경유). `requests.put/post`를
    #   가로채면 **아무것도 안 막힌다** — 이 테스트들은 그동안 이웃 테스트가 남긴
    #   ADAPTER_DRY_RUN 때문에 통과했고, 단독 실행하면 실 네트워크를 때리고 실패했다.
    #   (F45 작업 중 발견. 공허한 그린 — 「통과했지만 아무것도 안 쟀다」.)
    @patch("src.seller_console.market_adapters.coupang_adapter.relay_request")
    def test_update_tracking_active_success(self, mock_put, monkeypatch):
        monkeypatch.delenv("ADAPTER_DRY_RUN", raising=False)
        monkeypatch.setenv("COUPANG_VENDOR_ID", "V001")
        monkeypatch.setenv("COUPANG_ACCESS_KEY", "AK001")
        monkeypatch.setenv("COUPANG_SECRET_KEY", "SK001")
        mock_put.return_value = MagicMock(status_code=200, text="ok")
        mock_put.return_value.json.return_value = {"code": "200", "data": {"responseCode": 0,
            "responseList": [{"shipmentBoxId": 456, "succeed": True}]}}

        from src.seller_console.market_adapters.coupang_adapter import CoupangAdapter
        adapter = CoupangAdapter()
        assert adapter.is_active is True
        assert adapter.update_tracking("123", shipment_box_id="456", vendor_item_ids=["789"],
                                       courier="CJGLS", tracking_no="1234567890")["ok"] is True
        assert mock_put.call_args.args[0] == "POST"
        assert mock_put.call_args.args[1].endswith("/vendors/V001/orders/invoices")
        assert mock_put.call_args.kwargs["json"]["orderSheetInvoiceApplyDtos"][0]["shipmentBoxId"] == 456


# ---------------------------------------------------------------------------
# SmartStoreAdapter
# ---------------------------------------------------------------------------

class TestSmartStoreOrdersUnified:
    def test_no_api_returns_empty(self, monkeypatch):
        """API 키 미설정 → 빈 목록."""
        monkeypatch.delenv("NAVER_COMMERCE_CLIENT_ID", raising=False)
        monkeypatch.delenv("NAVER_COMMERCE_CLIENT_SECRET", raising=False)

        from src.seller_console.market_adapters.smartstore_adapter import SmartStoreAdapter
        with pytest.raises(RuntimeError):
            SmartStoreAdapter().fetch_orders_unified()

    def test_dry_run_returns_empty(self, monkeypatch):
        monkeypatch.setenv("NAVER_COMMERCE_CLIENT_ID", "NAVER_ID")
        monkeypatch.setenv("NAVER_COMMERCE_CLIENT_SECRET", "NAVER_SECRET")
        monkeypatch.setenv("ADAPTER_DRY_RUN", "1")

        from src.seller_console.market_adapters.smartstore_adapter import SmartStoreAdapter
        with pytest.raises(RuntimeError):
            SmartStoreAdapter().fetch_orders_unified()
        monkeypatch.delenv("ADAPTER_DRY_RUN", raising=False)

    def test_backward_compat_fetch_orders(self, monkeypatch):
        """구 fetch_orders()가 내부적으로 동작 확인."""
        monkeypatch.delenv("NAVER_COMMERCE_CLIENT_ID", raising=False)
        monkeypatch.delenv("NAVER_COMMERCE_CLIENT_SECRET", raising=False)

        from src.seller_console.market_adapters.smartstore_adapter import SmartStoreAdapter
        with pytest.raises(RuntimeError):
            SmartStoreAdapter().fetch_orders()

    def test_update_tracking_dry_run(self, monkeypatch):
        monkeypatch.setenv("NAVER_COMMERCE_CLIENT_ID", "NAVER_ID")
        monkeypatch.setenv("NAVER_COMMERCE_CLIENT_SECRET", "NAVER_SECRET")
        monkeypatch.setenv("ADAPTER_DRY_RUN", "1")

        from src.seller_console.market_adapters.smartstore_adapter import SmartStoreAdapter
        result = SmartStoreAdapter().update_tracking("ORDER-001", courier="CJ", tracking_no="123456")
        assert result is False
        monkeypatch.delenv("ADAPTER_DRY_RUN", raising=False)

    def test_update_tracking_no_keys(self, monkeypatch):
        monkeypatch.delenv("NAVER_COMMERCE_CLIENT_ID", raising=False)
        monkeypatch.delenv("NAVER_COMMERCE_CLIENT_SECRET", raising=False)

        from src.seller_console.market_adapters.smartstore_adapter import SmartStoreAdapter
        result = SmartStoreAdapter().update_tracking("ORDER-001", courier="CJ", tracking_no="123456")
        assert result is False

    @patch("src.seller_console.market_adapters.smartstore_adapter.relay_request")
    def test_update_tracking_active_success(self, mock_post, monkeypatch):
        monkeypatch.delenv("ADAPTER_DRY_RUN", raising=False)
        monkeypatch.setenv("NAVER_COMMERCE_CLIENT_ID", "NAVER_ID")
        monkeypatch.setenv("NAVER_COMMERCE_CLIENT_SECRET", "NAVER_SECRET")
        mock_post.return_value = MagicMock(status_code=200)

        from src.seller_console.market_adapters.smartstore_adapter import SmartStoreAdapter
        adapter = SmartStoreAdapter()
        assert adapter.is_active is True
        with patch("src.seller_console.market_adapters.smartstore_adapter._get_access_token", return_value="token"):
            mock_post.return_value.json.return_value = {"data": {"successProductOrderIds": ["ORDER-001"]}}
            assert adapter.update_tracking("ORDER-001", courier="CJ", tracking_no="123456") is True
            assert mock_post.call_args.kwargs["json"]["dispatchProductOrders"][0]["dispatchDate"].endswith("+09:00")


# ---------------------------------------------------------------------------
# ElevenAdapter
# ---------------------------------------------------------------------------

class TestElevenOrdersUnified:
    def test_no_api_returns_empty(self, monkeypatch):
        monkeypatch.delenv("ELEVENST_API_KEY", raising=False)

        from src.seller_console.market_adapters.eleven_adapter import ElevenAdapter
        with pytest.raises(RuntimeError):
            ElevenAdapter().fetch_orders_unified()

    def test_dry_run_returns_empty(self, monkeypatch):
        monkeypatch.setenv("ELEVENST_API_KEY", "ELEVEN_KEY")
        monkeypatch.setenv("ADAPTER_DRY_RUN", "1")

        from src.seller_console.market_adapters.eleven_adapter import ElevenAdapter
        with pytest.raises(RuntimeError):
            ElevenAdapter().fetch_orders_unified()
        monkeypatch.delenv("ADAPTER_DRY_RUN", raising=False)

    def test_backward_compat_fetch_orders(self, monkeypatch):
        monkeypatch.delenv("ELEVENST_API_KEY", raising=False)

        from src.seller_console.market_adapters.eleven_adapter import ElevenAdapter
        with pytest.raises(RuntimeError):
            ElevenAdapter().fetch_orders()

    def test_parse_orders_xml(self):
        """XML 파싱 → UnifiedOrder 목록."""
        from src.seller_console.market_adapters.eleven_adapter import ElevenAdapter
        xml = """<OrderList>
            <Order>
                <ordNo>11ST-001</ordNo>
                <ordStatus>PAYMENT_DONE</ordStatus>
                <ordDt>20240115</ordDt>
                <buyerNm>홍길동</buyerNm>
                <buyerTel>010-1234-5678</buyerTel>
                <dlvrAdrs>서울시 강남구 테헤란로 123</dlvrAdrs>
                <prdNm>테스트 상품</prdNm>
                <ordQty>2</ordQty>
                <ordAmt>39000</ordAmt>
                <prdCd>SKU-001</prdCd>
            </Order>
        </OrderList>"""
        adapter = ElevenAdapter()
        orders = adapter._parse_orders_xml(xml)
        assert len(orders) == 1
        assert orders[0].order_id == "11ST-001"
        assert orders[0].marketplace == "11st"
        assert orders[0].status == OrderStatus.PAID
        assert "*" in (orders[0].buyer_name_masked or "")

    def test_update_tracking_dry_run(self, monkeypatch):
        monkeypatch.setenv("ELEVENST_API_KEY", "ELEVEN_KEY")
        monkeypatch.setenv("ADAPTER_DRY_RUN", "1")

        from src.seller_console.market_adapters.eleven_adapter import ElevenAdapter
        result = ElevenAdapter().update_tracking("ORDER-001", courier="04", tracking_no="123456")
        assert result is False
        monkeypatch.delenv("ADAPTER_DRY_RUN", raising=False)

    def test_update_tracking_no_key(self, monkeypatch):
        monkeypatch.delenv("ELEVENST_API_KEY", raising=False)

        from src.seller_console.market_adapters.eleven_adapter import ElevenAdapter
        result = ElevenAdapter().update_tracking("ORDER-001", courier="04", tracking_no="123456")
        assert result is False

    @patch("src.seller_console.market_adapters.eleven_adapter.relay_request")
    def test_update_tracking_active_success(self, mock_post, monkeypatch):
        monkeypatch.delenv("ADAPTER_DRY_RUN", raising=False)
        monkeypatch.setenv("ELEVENST_API_KEY", "ELEVEN_KEY")
        mock_post.return_value = MagicMock(status_code=200)

        from src.seller_console.market_adapters.eleven_adapter import ElevenAdapter
        adapter = ElevenAdapter()
        assert adapter.is_active is True
        # 11번가 응답 규격 검증 전에는 전송을 보류한다.
        assert adapter.update_tracking("ORDER-001", courier="04", tracking_no="123456") is False
        mock_post.assert_not_called()


# ---------------------------------------------------------------------------
# KohganeMultishopAdapter
# ---------------------------------------------------------------------------

class TestKohganeMultishopOrdersUnified:
    def test_fetch_orders_unified_stub(self):
        from src.seller_console.market_adapters.kohgane_multishop_adapter import KohganeMultishopAdapter
        orders = KohganeMultishopAdapter().fetch_orders_unified()
        assert orders == []

    def test_update_tracking_stub(self):
        from src.seller_console.market_adapters.kohgane_multishop_adapter import KohganeMultishopAdapter
        result = KohganeMultishopAdapter().update_tracking("ORDER-001", courier="CJ", tracking_no="123456")
        assert result is False
