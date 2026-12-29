"""tests/test_orders_views.py — 주문 관리 라우트 테스트 (Phase 129)."""
from __future__ import annotations

import os
import sys
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


@pytest.fixture
def client():
    """셀러 콘솔이 등록된 Flask 앱 테스트 클라이언트."""
    from src.order_webhook import app
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


@pytest.fixture
def mock_sync_service():
    """OrderSyncService mock."""
    from src.seller_console.orders.models import OrderStatus, UnifiedOrder
    from datetime import datetime
    from decimal import Decimal

    svc = MagicMock()
    svc.list_orders.return_value = [
        UnifiedOrder(
            order_id="CP-001",
            marketplace="coupang",
            status=OrderStatus.PAID,
            placed_at=datetime(2024, 1, 15, 10, 0),
            total_krw=Decimal("39000"),
        )
    ]
    svc.kpi_summary.return_value = {
        "today_new": 3,
        "pending_ship": 5,
        "shipped": 12,
        "returned_exchanged": 1,
        "source": "mock",
    }
    svc.sync_all.return_value = {
        "coupang": {"fetched": 3, "upserted": 3, "status": "ok"},
        "smartstore": {"fetched": 0, "upserted": 0, "status": "ok"},
        "11st": {"fetched": 0, "upserted": 0, "status": "ok"},
        "kohganemultishop": {"fetched": 0, "upserted": 0, "status": "ok"},
    }
    # F45: update_tracking은 이제 **dict**을 낸다 — `ok`(마켓 반영)와 `local_ok`(우리 기록)가
    #   다른 칸이다. 예전엔 bool 하나가 두 뜻을 겸했다.
    svc.update_tracking.return_value = {
        "ok": True, "local_ok": True, "market_supported": True,
        "error": "", "error_body": "", "http_status": 200,
    }
    return svc


class TestOrdersViews:
    def test_get_orders_returns_200(self, client, mock_sync_service):
        """GET /seller/orders → 200."""
        with patch("src.seller_console.views._get_order_sync_service", return_value=mock_sync_service):
            resp = client.get("/seller/orders")
        assert resp.status_code == 200
        data = resp.data.decode("utf-8")
        assert "주문 관리" in data
        assert 'id="tm-courier"' in data
        assert 'id="tm-courier-listbox"' in data
        assert 'id="tm-courier-catalog"' in data

    def test_get_orders_renders_bulk_action_ui_elements(self, client, mock_sync_service):
        """체크박스/일괄 액션/모달 UI가 렌더링된다."""
        with patch("src.seller_console.views._get_order_sync_service", return_value=mock_sync_service):
            resp = client.get("/seller/orders")
        html = resp.get_data(as_text=True)
        assert "주문·배송 관리 화면" in html          # v13: 개발 표식(Phase NNN) 제거, 사용자 카피
        assert 'id="ordersSelectAll"' in html
        assert "order-row-chk" in html
        assert 'id="bulkTrackingButton"' in html
        assert 'id="bulkStatusModal"' in html
        assert 'id="statusModal"' in html
        assert 'id="bulkActionConfirmModal"' in html
        assert 'data-order-feedback="coupang::CP-001"' in html

    def test_get_orders_removes_prompt_based_status_change(self, client, mock_sync_service):
        """주문 페이지에 window.prompt 기반 상태 변경이 남아 있지 않다."""
        with patch("src.seller_console.views._get_order_sync_service", return_value=mock_sync_service):
            resp = client.get("/seller/orders")
        html = resp.get_data(as_text=True)
        assert "prompt(" not in html

    def test_get_orders_has_kpi_data(self, client, mock_sync_service):
        """GET /seller/orders → KPI 카드 포함."""
        with patch("src.seller_console.views._get_order_sync_service", return_value=mock_sync_service):
            resp = client.get("/seller/orders")
        assert resp.status_code == 200
        data = resp.data.decode("utf-8")
        assert "발송대기" in data or "신규" in data

    def test_get_orders_shows_service_unavailable_diagnostics_hint(self, client):
        """서비스 미가용이면 재시도를 안내하고 관리자 링크는 숨긴다."""
        with patch("src.seller_console.views._get_order_sync_service", return_value=None):
            resp = client.get("/seller/orders")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert "주문 서비스 연결이 지연되고 있어요. 잠시 후 새로고침해 주세요." in html
        assert "/admin/diagnostics" not in html
        assert "주문 목록 내려받기 (서비스 준비 중)" in html
        assert "disabled" in html

    def test_post_orders_sync_success(self, client, mock_sync_service):
        """POST /seller/orders/sync → {"ok": true, "results": {...}}."""
        with patch("src.seller_console.views._get_order_sync_service", return_value=mock_sync_service):
            resp = client.post("/seller/orders/sync")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert "results" in data
        assert "coupang" in data["results"]

    @pytest.mark.parametrize("results", [{}, {"coupang": {"status": "fail", "error": "조회 실패"}},
        {"coupang": {"status": "fail"}, "smartstore": {"status": "ok", "fetched": 2}},
        {"coupang": {"fetched": 0}}])
    def test_post_orders_sync_incomplete(self, client, mock_sync_service, results):
        mock_sync_service.sync_all.return_value = results
        with patch("src.seller_console.views._get_order_sync_service", return_value=mock_sync_service):
            resp = client.post("/seller/orders/sync")
        assert resp.status_code == 200
        assert resp.get_json()["ok"] is False
        assert resp.get_json()["results"] == results

    def test_post_orders_sync_service_unavailable(self, client):
        """OrderSyncService 로드 실패 → 503."""
        with patch("src.seller_console.views._get_order_sync_service", return_value=None):
            resp = client.post("/seller/orders/sync")
        assert resp.status_code == 503

    def test_get_order_detail_found(self, client, mock_sync_service):
        """GET /seller/orders/<mp>/<id> → {"ok": true, "order": {...}}."""
        with patch("src.seller_console.views._get_order_sync_service", return_value=mock_sync_service):
            resp = client.get("/seller/orders/coupang/CP-001")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert data["order"]["order_id"] == "CP-001"

    def test_get_order_detail_not_found(self, client, mock_sync_service):
        """주문 없음 → 404."""
        mock_sync_service.list_orders.return_value = []
        with patch("src.seller_console.views._get_order_sync_service", return_value=mock_sync_service):
            resp = client.get("/seller/orders/coupang/NONEXISTENT-999")
        assert resp.status_code == 404

    def test_post_tracking_success(self, client, mock_sync_service):
        """POST /seller/orders/<mp>/<id>/tracking → {"ok": true}."""
        with patch("src.seller_console.views._get_order_sync_service", return_value=mock_sync_service):
            resp = client.post(
                "/seller/orders/coupang/CP-001/tracking",
                json={"courier": "CJ대한통운", "tracking_no": "1234567890"},
            )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True

    def test_unknown_tracking_is_preserved_for_single_and_bulk(self, client, mock_sync_service):
        mock_sync_service.update_tracking.return_value = {
            "ok": False, "tracking_unknown": True, "error": "마켓 확인 필요"}
        fields = {"courier": "CJ", "tracking_no": "1234567890"}
        with patch("src.seller_console.views._get_order_sync_service", return_value=mock_sync_service):
            single = client.post("/seller/orders/coupang/CP-001/tracking", json=fields).get_json()
            bulk = client.post("/seller/orders/bulk/tracking", json={
                "items": [dict(fields, marketplace="coupang", order_id="CP-001")]}).get_json()
        for row in (single, bulk["results"][0]):
            assert row["tracking_unknown"] and not row["ok"] and not row["local_ok"]
            assert row["error"] == "마켓 확인 필요"

    def test_post_tracking_allows_free_text_courier(self, client, mock_sync_service):
        """목록에 없는 택배사 입력도 **라우트는** 막지 않는다.

        ※ F45(2026-09-21) 이후 쿠팡 전송은 **서비스 안 단일 관문**이 막는다
          (코드 모양이 아니면 보류). 라우트는 그대로 통과시키고, 관문이 하나뿐이어야
          단일·일괄 두 경로를 다 덮는다. 그래서 여기서는 **관문이 없는 마켓**으로 잰다 —
          쿠팡의 보류는 `test_f45_tracking_honesty.py`가 전송 0회로 확인한다.
        """
        with patch("src.seller_console.views._get_order_sync_service", return_value=mock_sync_service):
            resp = client.post(
                "/seller/orders/smartstore/SS-001/tracking",
                json={"courier": "신규택배", "tracking_no": "1234567890"},
            )
        assert resp.status_code == 200
        mock_sync_service.update_tracking.assert_called_with("SS-001", "smartstore", "신규택배", "1234567890")

    def test_post_tracking_missing_fields(self, client, mock_sync_service):
        """운송장 정보 누락 → 400."""
        with patch("src.seller_console.views._get_order_sync_service", return_value=mock_sync_service):
            resp = client.post(
                "/seller/orders/coupang/CP-001/tracking",
                json={"courier": "CJ대한통운"},
            )
        assert resp.status_code == 400

    def test_post_order_status_success(self, client, mock_sync_service):
        """POST /seller/orders/<mp>/<id>/status → 상태 변경 성공."""
        from src.seller_console.orders.models import OrderStatus, UnifiedOrder
        from datetime import datetime
        from decimal import Decimal

        mock_sync_service.list_orders.return_value = [
            UnifiedOrder(
                order_id="CP-001",
                marketplace="coupang",
                status=OrderStatus.PREPARING,
                placed_at=datetime(2024, 1, 15, 10, 0),
                total_krw=Decimal("39000"),
            )
        ]
        mock_sync_service.update_status.return_value = {"ok": True, "status": "shipped"}

        with patch("src.seller_console.views._get_order_sync_service", return_value=mock_sync_service):
            resp = client.post(
                "/seller/orders/coupang/CP-001/status",
                json={"next_status": "shipped", "reason": "출고 완료"},
            )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert data["status"] == "shipped"

    def test_post_order_status_invalid_transition(self, client, mock_sync_service):
        """허용되지 않은 상태 전이는 400으로 거절한다."""
        from src.seller_console.orders.models import OrderStatus, UnifiedOrder
        from datetime import datetime
        from decimal import Decimal

        mock_sync_service.list_orders.return_value = [
            UnifiedOrder(
                order_id="CP-001",
                marketplace="coupang",
                status=OrderStatus.NEW,
                placed_at=datetime(2024, 1, 15, 10, 0),
                total_krw=Decimal("39000"),
            )
        ]

        with patch("src.seller_console.views._get_order_sync_service", return_value=mock_sync_service):
            resp = client.post(
                "/seller/orders/coupang/CP-001/status",
                json={"next_status": "shipped"},
            )
        assert resp.status_code == 400
        data = resp.get_json()
        assert data["ok"] is False

    def test_post_order_status_service_unavailable(self, client):
        """서비스 미가용 시 503을 반환한다."""
        with patch("src.seller_console.views._get_order_sync_service", return_value=None):
            resp = client.post(
                "/seller/orders/coupang/CP-001/status",
                json={"next_status": "shipped"},
            )
        assert resp.status_code == 503

    def test_post_order_status_internal_error(self, client, mock_sync_service):
        """상태 조회/변경 중 예외가 나면 500으로 복구한다."""
        mock_sync_service.list_orders.side_effect = RuntimeError("boom")

        with patch("src.seller_console.views._get_order_sync_service", return_value=mock_sync_service):
            resp = client.post(
                "/seller/orders/coupang/CP-001/status",
                json={"next_status": "shipped"},
            )
        assert resp.status_code == 500
        data = resp.get_json()
        assert data["ok"] is False

    def test_post_bulk_tracking_success(self, client, mock_sync_service):
        """POST /seller/orders/bulk/tracking → 일괄 결과."""
        with patch("src.seller_console.views._get_order_sync_service", return_value=mock_sync_service):
            resp = client.post(
                "/seller/orders/bulk/tracking",
                json={
                    "items": [
                        {"order_id": "CP-001", "marketplace": "coupang", "courier": "CJ", "tracking_no": "111"},
                        {"order_id": "SS-001", "marketplace": "smartstore", "courier": "한진", "tracking_no": "222"},
                    ]
                },
            )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert len(data["results"]) == 2

    def test_post_bulk_tracking_partial_failure_on_empty_item(self, client, mock_sync_service):
        """빈 항목이 섞이면 부분 실패로 처리한다."""
        with patch("src.seller_console.views._get_order_sync_service", return_value=mock_sync_service):
            resp = client.post(
                "/seller/orders/bulk/tracking",
                json={
                    "items": [
                        {"order_id": "CP-001", "marketplace": "coupang", "courier": "CJ", "tracking_no": "111"},
                        {"order_id": "CP-002", "marketplace": "coupang", "courier": "CJ", "tracking_no": ""},
                    ]
                },
            )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is False
        assert data["success_count"] == 1
        assert data["failed_count"] == 1
        assert any((not row["ok"]) for row in data["results"])
        mock_sync_service.update_tracking.assert_called_once_with("CP-001", "coupang", "CJ", "111")

    def test_post_bulk_tracking_empty(self, client, mock_sync_service):
        """빈 items → 400."""
        with patch("src.seller_console.views._get_order_sync_service", return_value=mock_sync_service):
            resp = client.post("/seller/orders/bulk/tracking", json={"items": []})
        assert resp.status_code == 400

    def test_post_bulk_tracking_service_unavailable(self, client):
        """서비스 없음 → 503."""
        with patch("src.seller_console.views._get_order_sync_service", return_value=None):
            resp = client.post(
                "/seller/orders/bulk/tracking",
                json={"items": [{"order_id": "CP-001", "marketplace": "coupang", "courier": "CJ", "tracking_no": "111"}]},
            )
        assert resp.status_code == 503

    def test_post_bulk_status_success(self, client, mock_sync_service):
        """POST /seller/orders/bulk/status → 선택 주문 상태가 일괄 변경된다."""
        from src.seller_console.orders.models import OrderStatus, UnifiedOrder
        from datetime import datetime
        from decimal import Decimal

        mock_sync_service.list_orders.side_effect = [
            [
                UnifiedOrder(
                    order_id="CP-001",
                    marketplace="coupang",
                    status=OrderStatus.PREPARING,
                    placed_at=datetime(2024, 1, 15, 10, 0),
                    total_krw=Decimal("39000"),
                )
            ],
            [
                UnifiedOrder(
                    order_id="CP-002",
                    marketplace="coupang",
                    status=OrderStatus.PREPARING,
                    placed_at=datetime(2024, 1, 15, 10, 5),
                    total_krw=Decimal("41000"),
                )
            ],
        ]
        mock_sync_service.update_status.return_value = {"ok": True, "status": "shipped", "adapter": {"applied": True, "simulated": False}}

        with patch("src.seller_console.views._get_order_sync_service", return_value=mock_sync_service):
            resp = client.post(
                "/seller/orders/bulk/status",
                json={
                    "items": [
                        {"order_id": "CP-001", "marketplace": "coupang"},
                        {"order_id": "CP-002", "marketplace": "coupang"},
                    ],
                    "next_status": "shipped",
                    "reason": "일괄 출고",
                },
            )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert data["success_count"] == 2
        assert data["failed_count"] == 0
        assert mock_sync_service.update_status.call_count == 2

    def test_post_bulk_status_empty_selection(self, client, mock_sync_service):
        """선택 주문이 없으면 400."""
        with patch("src.seller_console.views._get_order_sync_service", return_value=mock_sync_service):
            resp = client.post("/seller/orders/bulk/status", json={"items": [], "next_status": "shipped"})
        assert resp.status_code == 400

    def test_post_bulk_status_service_unavailable(self, client):
        """서비스 없음 → 503."""
        with patch("src.seller_console.views._get_order_sync_service", return_value=None):
            resp = client.post(
                "/seller/orders/bulk/status",
                json={"items": [{"order_id": "CP-001", "marketplace": "coupang"}], "next_status": "shipped"},
            )
        assert resp.status_code == 503

    def test_post_bulk_status_rejects_invalid_transition(self, client, mock_sync_service):
        """공통 상태 전이가 불가능한 주문은 실패로 반환된다."""
        from src.seller_console.orders.models import OrderStatus, UnifiedOrder
        from datetime import datetime
        from decimal import Decimal

        mock_sync_service.list_orders.return_value = [
            UnifiedOrder(
                order_id="CP-001",
                marketplace="coupang",
                status=OrderStatus.NEW,
                placed_at=datetime(2024, 1, 15, 10, 0),
                total_krw=Decimal("39000"),
            )
        ]

        with patch("src.seller_console.views._get_order_sync_service", return_value=mock_sync_service):
            resp = client.post(
                "/seller/orders/bulk/status",
                json={"items": [{"order_id": "CP-001", "marketplace": "coupang"}], "next_status": "shipped"},
            )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is False
        assert data["failed_count"] == 1

    def test_get_export_csv(self, client, mock_sync_service):
        """GET /seller/orders/export.csv → 기본 CSV 포맷을 반환한다."""
        with patch("src.seller_console.views._get_order_sync_service", return_value=mock_sync_service):
            resp = client.get("/seller/orders/export.csv")
        assert resp.status_code == 200
        assert "text/csv" in resp.content_type
        rows = resp.get_data(as_text=True).splitlines()
        assert rows[0].startswith("\ufeff")
        header = rows[0].lstrip("\ufeff").split(",")
        for field in ["주문번호", "마켓", "상태", "주문일시(한국)", "구매자", "결제액", "상품 종류", "택배사", "운송장번호", "메모"]:
            assert field in header
        assert "CP-001,coupang,paid" in rows[1]

    def test_get_export_csv_service_unavailable(self, client):
        """서비스 미가용 시 CSV 대신 503 안내를 반환한다."""
        with patch("src.seller_console.views._get_order_sync_service", return_value=None):
            resp = client.get("/seller/orders/export.csv")
        assert resp.status_code == 503
        assert "잠시 후 다시 시도" in resp.get_data(as_text=True)


def test_pending_scan_restricted_and_read_only(client, mock_sync_service):
    path = "/seller/orders/coupang-pending"
    with patch("src.seller_console.views._get_order_sync_service", return_value=mock_sync_service), \
            patch("src.seller_console.orders.pending_scan.scan", return_value={"ok": True}) as scan:
        mock_sync_service.can_sync = False
        assert client.post(path, json={"index": 0}).status_code == 403
        assert "pendingScan" not in client.get("/seller/orders").get_data(as_text=True)
        scan.assert_not_called()
        mock_sync_service.can_sync = True
        assert "pendingScan" in client.get("/seller/orders").get_data(as_text=True)
        response = client.post(path, json={"index": 0})
        assert response.json["ok"] and response.cache_control.no_store
        scan.assert_called_once_with(0, None)
        mock_sync_service.sync_all.assert_not_called()
        mock_sync_service.update_tracking.assert_not_called()
