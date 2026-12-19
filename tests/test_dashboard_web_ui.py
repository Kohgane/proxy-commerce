"""tests/test_dashboard_web_ui.py — 대시보드 웹 UI Blueprint 테스트.

Phase 20: 수집/업로드/주문 통합 관리 화면 라우트 검증.
"""

from unittest.mock import patch

import pytest


# ---------------------------------------------------------------------------
# 픽스처
# ---------------------------------------------------------------------------

@pytest.fixture
def web_client(mock_env, monkeypatch):
    """웹 UI Blueprint이 등록된 Flask 테스트 클라이언트(관리자 세션).

    v87 S1.5: /dashboard/* 가 관리자 전용 게이트 뒤로 들어가서, 화면 계약 테스트는
    관리자 세션을 세워두고 호출한다. **비인증 차단 계약은 test_v87_dashboard_auth_gate.py** 담당.
    """
    monkeypatch.setenv("DASHBOARD_WEB_UI_ENABLED", "1")
    monkeypatch.setenv("GOOGLE_SHEET_ID", "test-sheet-id")

    # 공용 order_webhook.app 대신 격리 앱을 쓴다 — 공용 앱에 세션을 심으면 시트 기반
    # SECRET_KEY/자격증명 초기화가 걸려 뒤에 도는 다른 테스트(test_billing 등)를 오염시킨다.
    from flask import Flask
    from src.dashboard.web_ui import web_ui_bp
    app = Flask(__name__)
    app.secret_key = "test-secret-v87"
    app.config["TESTING"] = True
    app.register_blueprint(web_ui_bp)

    with app.test_client() as c:
        with c.session_transaction() as sess:
            sess["user_id"] = "admin-test"
            sess["user_role"] = "admin"
            sess["user_email"] = "admin@example.com"
        yield c


@pytest.fixture
def sample_products():
    # v87-S3: 실제 소스(PG collect_history) 어휘로 교정. 종전 픽스처는 죽은 Sheets 워크시트 모양
    #   (sku/marketplace/country)이라 **프로덕션에서 절대 나오지 않는 행**을 검증하고 있었다.
    return [
        {
            "title_original": "Backpack Pro", "title_ko": "백팩 프로",
            "domain": "amazon.com", "source": "extension", "price_original": "99.99",
            "currency": "USD", "status": "active", "collected_at": "2026-03-01",
            "url": "https://amazon.com/dp/A",
        },
        {
            "title_original": "夹克外套", "title_ko": "",
            "domain": "taobao.com", "source": "extension", "price_original": "180.0",
            "currency": "CNY", "status": "active", "collected_at": "2026-03-02",
            "url": "https://taobao.com/item/B",
        },
    ]


@pytest.fixture
def sample_upload_history():
    return [
        {
            "sku": "AMZ-001", "market": "coupang", "status": "success",
            "price_krw": 139000, "uploaded_at": "2026-03-05T10:00:00Z",
        },
        {
            "sku": "AMZ-001", "market": "naver", "status": "failed",
            "price_krw": 139000, "uploaded_at": "2026-03-05T10:01:00Z",
        },
    ]


@pytest.fixture
def sample_orders():
    return [
        {
            "order_id": "10001", "order_number": "#1001",
            "customer_name": "홍길동", "sku": "AMZ-001",
            "sell_price_krw": 139000, "margin_pct": 20.0,
            "status": "paid", "order_date": "2026-03-01T10:00:00Z",
        },
        {
            "order_id": "10002", "order_number": "#1002",
            "customer_name": "김영희", "sku": "TAO-001",
            "sell_price_krw": 45000, "margin_pct": 15.0,
            "status": "shipped", "order_date": "2026-03-02T11:00:00Z",
        },
    ]


# ---------------------------------------------------------------------------
# 메인 대시보드 (/)
# ---------------------------------------------------------------------------

class TestDashboardIndex:
    def test_index_returns_200(self, web_client, sample_orders, sample_products):
        with patch("src.dashboard.web_ui._load_orders", return_value=sample_orders), \
             patch("src.dashboard.web_ui._load_collected_products", return_value=sample_products), \
             patch("src.dashboard.web_ui._get_fx_rates", return_value={"USDKRW": 1350.0}):
            resp = web_client.get("/dashboard/")
        assert resp.status_code == 200

    def test_index_contains_order_counts(self, web_client, sample_orders, sample_products):
        with patch("src.dashboard.web_ui._load_orders", return_value=sample_orders), \
             patch("src.dashboard.web_ui._load_collected_products", return_value=sample_products), \
             patch("src.dashboard.web_ui._get_fx_rates", return_value={}):
            resp = web_client.get("/dashboard/")
        html = resp.data.decode("utf-8")
        assert "전체 주문" in html

    def test_index_contains_product_count(self, web_client, sample_orders, sample_products):
        with patch("src.dashboard.web_ui._load_orders", return_value=sample_orders), \
             patch("src.dashboard.web_ui._load_collected_products", return_value=sample_products), \
             patch("src.dashboard.web_ui._get_fx_rates", return_value={}):
            resp = web_client.get("/dashboard/")
        html = resp.data.decode("utf-8")
        assert "수집 상품" in html

    def test_index_shows_fx_section(self, web_client, sample_orders, sample_products):
        with patch("src.dashboard.web_ui._load_orders", return_value=sample_orders), \
             patch("src.dashboard.web_ui._load_collected_products", return_value=sample_products), \
             patch("src.dashboard.web_ui._get_fx_rates", return_value={"USDKRW": 1350.0}):
            resp = web_client.get("/dashboard/")
        html = resp.data.decode("utf-8")
        assert "환율" in html


# ---------------------------------------------------------------------------
# 요약 JSON (/summary)
# ---------------------------------------------------------------------------

class TestDashboardSummaryJson:
    def test_summary_json_returns_200(self, web_client, sample_orders, sample_products):
        with patch("src.dashboard.web_ui._load_orders", return_value=sample_orders), \
             patch("src.dashboard.web_ui._load_collected_products", return_value=sample_products), \
             patch("src.dashboard.web_ui._get_fx_rates", return_value={"USDKRW": 1350.0}):
            resp = web_client.get("/dashboard/summary")
        assert resp.status_code == 200

    def test_summary_json_has_expected_keys(self, web_client, sample_orders, sample_products):
        with patch("src.dashboard.web_ui._load_orders", return_value=sample_orders), \
             patch("src.dashboard.web_ui._load_collected_products", return_value=sample_products), \
             patch("src.dashboard.web_ui._get_fx_rates", return_value={"USDKRW": 1350.0}):
            resp = web_client.get("/dashboard/summary")
        data = resp.get_json()
        assert "orders" in data
        assert "revenue_krw" in data
        assert "products" in data
        assert "fx" in data

    def test_summary_order_counts(self, web_client, sample_orders, sample_products):
        with patch("src.dashboard.web_ui._load_orders", return_value=sample_orders), \
             patch("src.dashboard.web_ui._load_collected_products", return_value=sample_products), \
             patch("src.dashboard.web_ui._get_fx_rates", return_value={}):
            resp = web_client.get("/dashboard/summary")
        data = resp.get_json()
        assert data["orders"]["total"] == 2
        assert data["orders"]["pending"] == 1
        assert data["orders"]["shipped"] == 1

    def test_summary_product_counts(self, web_client, sample_orders, sample_products):
        with patch("src.dashboard.web_ui._load_orders", return_value=sample_orders), \
             patch("src.dashboard.web_ui._load_collected_products", return_value=sample_products), \
             patch("src.dashboard.web_ui._get_fx_rates", return_value={}):
            resp = web_client.get("/dashboard/summary")
        data = resp.get_json()
        assert data["products"]["total"] == 2
        # v87-S3: 고정 amazon/taobao 키는 존재하지 않는 필드를 세어 항상 0이었다 → 실제 소싱처별 집계.
        assert data["products"]["by_domain"] == {"amazon.com": 1, "taobao.com": 1}
        assert data["products"]["translated"] == 1

    def test_summary_revenue(self, web_client, sample_orders, sample_products):
        with patch("src.dashboard.web_ui._load_orders", return_value=sample_orders), \
             patch("src.dashboard.web_ui._load_collected_products", return_value=sample_products), \
             patch("src.dashboard.web_ui._get_fx_rates", return_value={}):
            resp = web_client.get("/dashboard/summary")
        data = resp.get_json()
        assert data["revenue_krw"] == 139000 + 45000


# ---------------------------------------------------------------------------
# 상품 수집 (/products)
# ---------------------------------------------------------------------------

class TestProductsPage:
    def test_products_returns_200(self, web_client, sample_products):
        with patch("src.dashboard.web_ui._load_collected_products", return_value=sample_products):
            resp = web_client.get("/dashboard/products")
        assert resp.status_code == 200

    def test_products_shows_title(self, web_client, sample_products):
        # v87-S3: SKU는 등록 전 수집 상품에 존재하지 않는다 — 상품명으로 판정한다.
        with patch("src.dashboard.web_ui._load_collected_products", return_value=sample_products):
            resp = web_client.get("/dashboard/products")
        html = resp.data.decode("utf-8")
        assert "백팩 프로" in html

    def test_products_domain_filter_amazon(self, web_client, sample_products):
        with patch("src.dashboard.web_ui._load_collected_products", return_value=sample_products):
            resp = web_client.get("/dashboard/products?domain=amazon.com")
        html = resp.data.decode("utf-8")
        assert "백팩 프로" in html
        assert "夹克外套" not in html

    def test_products_domain_filter_taobao(self, web_client, sample_products):
        with patch("src.dashboard.web_ui._load_collected_products", return_value=sample_products):
            resp = web_client.get("/dashboard/products?domain=taobao.com")
        html = resp.data.decode("utf-8")
        assert "夹克外套" in html
        assert "백팩 프로" not in html

    def test_products_json_format(self, web_client, sample_products):
        with patch("src.dashboard.web_ui._load_collected_products", return_value=sample_products):
            resp = web_client.get("/dashboard/products?format=json")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["count"] == 2
        assert len(data["products"]) == 2

    def test_products_translation_filter_yes(self, web_client, sample_products):
        with patch("src.dashboard.web_ui._load_collected_products", return_value=sample_products):
            resp = web_client.get("/dashboard/products?format=json&translated=yes")
        data = resp.get_json()
        # 첫 행만 title_ko가 있다.
        assert data["count"] == 1
        assert data["products"][0]["title_ko"] == "백팩 프로"

    def test_products_translation_filter_no(self, web_client, sample_products):
        with patch("src.dashboard.web_ui._load_collected_products", return_value=sample_products):
            resp = web_client.get("/dashboard/products?format=json&translated=no")
        data = resp.get_json()
        assert data["count"] == 1
        assert data["products"][0]["domain"] == "taobao.com"

    def test_products_empty_returns_200(self, web_client):
        with patch("src.dashboard.web_ui._load_collected_products", return_value=[]):
            resp = web_client.get("/dashboard/products")
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# 업로드 이력 (/uploads)
# ---------------------------------------------------------------------------

class TestUploadsPage:
    def test_uploads_returns_200(self, web_client, sample_upload_history):
        with patch("src.dashboard.web_ui._load_upload_history", return_value=sample_upload_history):
            resp = web_client.get("/dashboard/uploads")
        assert resp.status_code == 200

    def test_uploads_shows_sku(self, web_client, sample_upload_history):
        with patch("src.dashboard.web_ui._load_upload_history", return_value=sample_upload_history):
            resp = web_client.get("/dashboard/uploads")
        html = resp.data.decode("utf-8")
        assert "AMZ-001" in html

    def test_uploads_market_filter_coupang(self, web_client, sample_upload_history):
        with patch("src.dashboard.web_ui._load_upload_history", return_value=sample_upload_history):
            resp = web_client.get("/dashboard/uploads?format=json&market=coupang")
        data = resp.get_json()
        assert data["count"] == 1
        assert data["history"][0]["market"] == "coupang"

    def test_uploads_market_filter_naver(self, web_client, sample_upload_history):
        with patch("src.dashboard.web_ui._load_upload_history", return_value=sample_upload_history):
            resp = web_client.get("/dashboard/uploads?format=json&market=naver")
        data = resp.get_json()
        assert data["count"] == 1
        assert data["history"][0]["market"] == "naver"

    def test_uploads_json_format(self, web_client, sample_upload_history):
        with patch("src.dashboard.web_ui._load_upload_history", return_value=sample_upload_history):
            resp = web_client.get("/dashboard/uploads?format=json")
        data = resp.get_json()
        assert data["count"] == 2

    def test_uploads_empty_returns_200(self, web_client):
        with patch("src.dashboard.web_ui._load_upload_history", return_value=[]):
            resp = web_client.get("/dashboard/uploads")
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# 주문 현황 (/orders)
# ---------------------------------------------------------------------------

class TestOrdersPage:
    def test_orders_returns_200(self, web_client, sample_orders):
        with patch("src.dashboard.web_ui._load_orders", return_value=sample_orders):
            resp = web_client.get("/dashboard/orders")
        assert resp.status_code == 200

    def test_orders_shows_order_id(self, web_client, sample_orders):
        with patch("src.dashboard.web_ui._load_orders", return_value=sample_orders):
            resp = web_client.get("/dashboard/orders")
        html = resp.data.decode("utf-8")
        assert "10001" in html

    def test_orders_status_filter_paid(self, web_client, sample_orders):
        with patch("src.dashboard.web_ui._load_orders", return_value=sample_orders):
            resp = web_client.get("/dashboard/orders?format=json&status=paid")
        data = resp.get_json()
        assert data["count"] == 1
        assert data["orders"][0]["status"] == "paid"

    def test_orders_status_filter_shipped(self, web_client, sample_orders):
        with patch("src.dashboard.web_ui._load_orders", return_value=sample_orders):
            resp = web_client.get("/dashboard/orders?format=json&status=shipped")
        data = resp.get_json()
        assert data["count"] == 1
        assert data["orders"][0]["status"] == "shipped"

    def test_orders_json_format(self, web_client, sample_orders):
        with patch("src.dashboard.web_ui._load_orders", return_value=sample_orders):
            resp = web_client.get("/dashboard/orders?format=json")
        data = resp.get_json()
        assert data["count"] == 2

    def test_orders_empty_returns_200(self, web_client):
        with patch("src.dashboard.web_ui._load_orders", return_value=[]):
            resp = web_client.get("/dashboard/orders")
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# 환율·마진 (/fx)
# ---------------------------------------------------------------------------

class TestFxPage:
    def test_fx_returns_200(self, web_client):
        with patch("src.dashboard.web_ui._get_fx_rates", return_value={"USDKRW": 1350.0, "JPYKRW": 9.0}):
            resp = web_client.get("/dashboard/fx")
        assert resp.status_code == 200

    def test_fx_shows_rate(self, web_client):
        with patch("src.dashboard.web_ui._get_fx_rates", return_value={"USDKRW": 1350.0}):
            resp = web_client.get("/dashboard/fx")
        html = resp.data.decode("utf-8")
        assert "USDKRW" in html

    def test_fx_json_format(self, web_client):
        with patch("src.dashboard.web_ui._get_fx_rates", return_value={"USDKRW": 1350.0}):
            resp = web_client.get("/dashboard/fx?format=json")
        assert resp.status_code == 200
        data = resp.get_json()
        assert "rates" in data
        assert data["rates"]["USDKRW"] == 1350.0

    # v87-S4: 마진 계산기가 GET 쿼리 왕복 → 인라인 계산으로 바뀌었다. 종전 두 테스트는
    #   `?buy_price=…` 왕복을 **계약으로 고정**하고 있었는데, 그 왕복이 바로 오너가 실기기에서
    #   본 '계산 눌러도 무동작'(빈 매입가가 쿼리로 실려 왕복만 함)의 형태다. 새 계약으로 교체한다.
    def test_fx_margin_calculator_is_inline_not_a_query_roundtrip(self, web_client):
        with patch("src.dashboard.web_ui._get_fx_rates", return_value={"USDKRW": 1350.0}):
            resp = web_client.get("/dashboard/fx")
        html = resp.data.decode("utf-8")
        assert 'id="fxCalcBtn"' in html and 'id="fxCalcOut"' in html
        assert 'method="get"' not in html, "폼 제출이 남아 빈 값이 쿼리로 실려 왕복한다"

    def test_fx_calc_uses_the_shared_pricing_function(self, web_client):
        """계산은 가격 정책과 **같은 함수**로 — 화면이 식을 두 벌 들고 있지 않다."""
        with patch("src.dashboard.web_ui._get_fx_rates", return_value={"USDKRW": 1350.0}):
            resp = web_client.get("/dashboard/fx")
        assert "/dashboard/fx/policy/preview" in resp.data.decode("utf-8")

    def test_fx_empty_buy_price_disables_the_button(self, web_client):
        with patch("src.dashboard.web_ui._get_fx_rates", return_value={"USDKRW": 1350.0}):
            resp = web_client.get("/dashboard/fx")
        html = resp.data.decode("utf-8")
        assert "매입가를 입력" in html, "왜 못 누르는지 말해주지 않으면 죽은 버튼과 같다"

    def test_fx_no_rates_returns_200(self, web_client):
        with patch("src.dashboard.web_ui._get_fx_rates", return_value={}):
            resp = web_client.get("/dashboard/fx")
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# 수집 작업 시작 (POST /collect/start)
# ---------------------------------------------------------------------------

class TestCollectStart:
    # v87-S3: 이 라우트는 수집 잡을 만들지 않는다. 종전 테스트는 202 'started'를 못박아
    #   **가짜 성공을 계약으로 고정**하고 있었다 — 정직한 501로 교정한다.
    def test_collect_start_json_returns_501(self, web_client):
        resp = web_client.post(
            "/dashboard/collect/start?format=json",
            json={"source": "amazon"},
        )
        assert resp.status_code == 501

    def test_collect_start_json_is_honest_about_doing_nothing(self, web_client):
        resp = web_client.post(
            "/dashboard/collect/start?format=json",
            json={"source": "taobao"},
        )
        data = resp.get_json()
        assert data["status"] == "not_implemented"
        # 안내문이 '시작'이라는 낱말을 쓰는 건 괜찮다 — 금지하는 건 **시작했다고 주장하는 것**이다.
        assert "시작되었습니다" not in data["message"]
        assert data["collect_url"] == "/seller/collect"
        assert "source" in data
        assert "timestamp" in data

    def test_collect_start_default_source(self, web_client):
        resp = web_client.post(
            "/dashboard/collect/start?format=json",
            json={},
        )
        data = resp.get_json()
        assert data["source"] == "all"

    def test_collect_start_form_redirects(self, web_client):
        resp = web_client.post(
            "/dashboard/collect/start",
            data={"source": "amazon"},
        )
        # HTML 폼 제출은 302 리디렉션
        assert resp.status_code in (302, 200)


# ---------------------------------------------------------------------------
# 업로드 실행 (POST /upload/run)
# ---------------------------------------------------------------------------

class TestUploadRun:
    def test_upload_run_json_returns_202(self, web_client):
        resp = web_client.post(
            "/dashboard/upload/run?format=json",
            json={"market": "coupang", "skus": [], "dry_run": True},
        )
        assert resp.status_code == 202

    def test_upload_run_json_has_status(self, web_client):
        resp = web_client.post(
            "/dashboard/upload/run?format=json",
            json={"market": "naver", "skus": [], "dry_run": True},
        )
        data = resp.get_json()
        assert data["market"] == "naver"
        assert "status" in data
        assert "timestamp" in data

    def test_upload_run_with_skus(self, web_client):
        mock_result = {"total": 1, "success": 1, "failed": 0, "results": []}
        with patch("src.uploaders.upload_manager.UploadManager") as MockMgr:
            MockMgr.return_value.upload_to_market.return_value = mock_result
            resp = web_client.post(
                "/dashboard/upload/run?format=json",
                json={"market": "coupang", "skus": ["AMZ-001"], "dry_run": False},
            )
        assert resp.status_code == 202
        data = resp.get_json()
        assert data["status"] == "completed"

    def test_upload_run_form_redirects(self, web_client):
        resp = web_client.post(
            "/dashboard/upload/run",
            data={"market": "coupang"},
        )
        assert resp.status_code in (302, 200)

    def test_upload_run_upload_manager_error(self, web_client):
        with patch("src.uploaders.upload_manager.UploadManager") as MockMgr:
            MockMgr.return_value.upload_to_market.side_effect = RuntimeError("연결 실패")
            resp = web_client.post(
                "/dashboard/upload/run?format=json",
                json={"market": "coupang", "skus": ["SKU-ERR"]},
            )
        data = resp.get_json()
        assert data["status"] == "error"
        assert "연결 실패" in data["error"]


# ---------------------------------------------------------------------------
# 비활성화 상태 테스트
# ---------------------------------------------------------------------------

class TestWebUiDisabled:
    def test_disabled_index_returns_503(self, web_client, monkeypatch):
        monkeypatch.setenv("DASHBOARD_WEB_UI_ENABLED", "0")
        import src.dashboard.web_ui as wui
        original = wui._WEB_UI_ENABLED
        wui._WEB_UI_ENABLED = False
        try:
            resp = web_client.get("/dashboard/")
            assert resp.status_code == 503
        finally:
            wui._WEB_UI_ENABLED = original

    def test_disabled_summary_returns_503(self, web_client, monkeypatch):
        import src.dashboard.web_ui as wui
        original = wui._WEB_UI_ENABLED
        wui._WEB_UI_ENABLED = False
        try:
            resp = web_client.get("/dashboard/summary")
            assert resp.status_code == 503
        finally:
            wui._WEB_UI_ENABLED = original


def test_real_order_status_and_fallback_fx(web_client, monkeypatch):
    from src.dashboard import web_ui as ui
    from src.seller_console.orders.models import OrderStatus
    rows = [dict(status=s.value, sell_price_krw=1000) for s in OrderStatus]
    monkeypatch.setattr(ui, "_load_orders", lambda: rows)
    monkeypatch.setattr(ui, "_load_collected_products", lambda: [])
    monkeypatch.setattr(ui, "_get_fx_rates", lambda: {"provider": "env", "USDKRW": 1350})
    data = web_client.get("/dashboard/summary").get_json()
    assert data["orders"] == dict(total=len(rows), pending=3, shipped=1, completed=1)
    assert data["revenue_krw"] == 6000 and data["fx_fallback"]
    assert data["timestamp"].endswith("+09:00")
    h = web_client.get("/dashboard/").get_data(as_text=True)
    assert "₩6,000" in h and "미처리 3 · 배송 1 · 완료 1" in h
    assert "기본 환율" in h and " KST" in h


@pytest.mark.parametrize("bad", ["", None, "NaN", "Infinity", "오류", "-100"])
def test_bad_revenue_is_not_zero(web_client, monkeypatch, bad):
    monkeypatch.setattr("src.dashboard.web_ui._load_orders", lambda: [
        dict(status="paid", sell_price_krw=bad), dict(status="paid", sell_price_krw="12000")])
    data = web_client.get("/dashboard/summary").get_json()
    assert data["revenue_krw"] is None and data["orders"]["missing_revenue"] == 1
    assert data["orders"]["total"] == 2
    page = web_client.get("/dashboard/")
    assert page.status_code == 200 and "금액 확인 필요 1건" in page.get_data(as_text=True)


def test_delivered_order_tab_uses_kst(web_client, monkeypatch):
    monkeypatch.setattr("src.dashboard.web_ui._load_orders", lambda: [
        dict(status="delivered", order_id="test", order_date="2026-01-31T15:00:00Z")])
    html = web_client.get("/dashboard/orders?status=delivered").get_data(as_text=True)
    assert "?status=delivered" in html and "02-01 00:00" in html
    assert 'data-date="2026-02-01"' in html and " KST" in html
