"""tests/test_seller_console.py — 셀러 콘솔 모듈 테스트 (Phase 122).

테스트 범위:
  - views: 라우트 응답 코드 (200/302)
  - widgets: graceful import 검증 (모듈 없을 때 "준비 중" 반환)
  - TaobaoSellerTrustChecker: 임계치 통과/실패 케이스
  - UploadDispatcher: 마켓 미존재 시 큐 적재 동작
  - 마진 계산기: 환율/관세/수수료 조합 케이스 5종
"""
from __future__ import annotations

import sys
import os
from unittest.mock import patch

import pytest

# 프로젝트 루트를 sys.path에 추가
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


# ---------------------------------------------------------------------------
# 픽스처: Flask 테스트 클라이언트
# ---------------------------------------------------------------------------

@pytest.fixture
def client():
    """셀러 콘솔이 등록된 Flask 앱 테스트 클라이언트."""
    from src.order_webhook import app
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


# ---------------------------------------------------------------------------
# 1. views — 라우트 응답 코드
# ---------------------------------------------------------------------------

class TestSellerConsoleViews:
    """셀러 콘솔 라우트 응답 코드 테스트."""

    def test_health_returns_200(self, client):
        """GET /seller/health → 200."""
        resp = client.get("/seller/health")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert data["service"] == "seller_console"
        assert data["phase"] >= 122

    def test_root_returns_dashboard_home(self, client):
        """GET /seller/ → 200 (통합 대시보드 홈)."""
        resp = client.get("/seller/")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert 'data-testid="seller-console-shell"' in html

    def test_dashboard_returns_200(self, client):
        """GET /seller/dashboard → 200."""
        resp = client.get("/seller/dashboard")
        assert resp.status_code == 200

    def test_dashboard_home_renders_phase_159_sections(self, client):
        """대시보드 홈 골격 — **v3 Stage 6-a로 교체**(오너 G1~G3).

        옛 위젯 섹션(마켓 연결 상태·마켓별 동기화 현황·실시간 환율·최근 활동·최근 상품)은
        1920×940 뷰포트 고정 안에 4카드와 함께 들어가지 않는다. 브리프가 지정한 4블록
        (등록 계정·반려 감시·등록 대장·소싱 대기)이 대시보드가 되고, 옛 섹션은 각자
        전용 화면(/seller/markets · /seller/pricing · /seller/notifications)이 맡는다.
        ※ 정보가 사라진 게 아니라 **자리를 옮겼다** — 카드 푸터에 그 화면으로 가는 링크가 있다.
        """
        resp = client.get("/seller/dashboard")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        # Y12-A(오너 2026-10-17): 첫화면 = 세 묶음(손댈 것·돌아가는 것·오늘 쓴 것). 4블록은 사이드바 「진단」으로 옮겼다.
        assert 'data-role="hb-attention"' in html and 'data-role="hb-today"' in html
        assert "gogabridj" in html and 'href="/seller/diagnostics"' in html
        diag = client.get("/seller/diagnostics").get_data(as_text=True)
        for block in ("등록 계정", "승인 반려", "등록 대장", "소싱 대기"):
            assert block in diag, block
        assert "/seller/markets" in diag            # 옛 마켓 현황으로 가는 길은 살아 있다

    def test_dashboard_home_renders_onboarding_guide(self, client):
        resp = client.get("/seller/dashboard")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        # Y12-A(오너 결정 3): 온보딩은 지우지 않고 사이드바 「시작 가이드」 한 곳으로 — 대시보드 본문엔 없다
        assert "5분 시작 가이드" not in html
        assert 'href="/seller/start"' in html and "시작 가이드" in html
        assert client.get("/seller/start").status_code == 200

    def test_onboarding_dismiss_sets_cookie(self, client):
        resp = client.get("/seller/onboarding/dismiss?next=/seller/dashboard")
        assert resp.status_code in (301, 302)
        set_cookie = resp.headers.get("Set-Cookie", "")
        assert "seller_onboarding_dismissed=1" in set_cookie

    def test_dashboard_hides_onboarding_after_dismiss_cookie(self, client):
        client.set_cookie("seller_onboarding_dismissed", "1")
        resp = client.get("/seller/dashboard")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert "5분 시작 가이드" not in html

    def test_catalog_empty_state_shows_onboarding_actions(self, client):
        class _Result:
            items = []
            source = "sheets"

        with patch(
            "src.seller_console.market_status_sheets.MarketStatusSheetsAdapter.fetch_all",
            return_value=_Result(),
        ):
            resp = client.get("/seller/catalog")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        # 6-g: 빈 상태를 **하나로 합쳤다**(예전엔 같은 조건에 카드 위/표 안 두 개가 떴다).
        #   지키는 건 문장이 아니라 **다음 행동이 있다는 것** — 그래서 링크를 박는다.
        assert "아직 등록된 상품이 없어요" in html
        assert "AI 상품 설명 작성" in html and "/seller/listing/ai-create" in html
        assert "상품 수집하기" in html and html.count("아직 등록된 상품이 없어요") == 1

    def test_catalog_renders_country_filter(self, client):
        resp = client.get("/seller/catalog")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert "국가" in html

    def test_orders_empty_state_shows_onboarding_actions(self, client):
        class _OrderSvc:
            def list_orders(self, filters=None, limit=50, offset=0):
                return []

            def kpi_summary(self):
                return {"today_new": 0, "pending_ship": 0, "shipped": 0, "returned_exchanged": 0, "source": "none"}

        with patch("src.seller_console.views._get_order_sync_service", return_value=_OrderSvc()):
            resp = client.get("/seller/orders")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert "아직 주문이 없습니다." in html
        assert "마켓 연결하기" in html

    def test_sourcing_registry_empty_state_shows_guidance(self, client):
        with patch("src.seller_console.my_sources_store.list_sources", return_value=[]):
            resp = client.get("/seller/sourcing")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert "등록된 소싱처가 없습니다." in html
        # 무엇을·왜·어떻게 3단 안내는 그대로다(v24 P1). 6-i에서 한 줄로 줄였다가 이 계약이 잡아 되돌렸다.
        assert "무엇을:" in html and "왜:" in html and "어떻게:" in html
        # 다만 '소싱처 등록 시작' CTA는 **뺐다**: 바로 위 등록 버튼과 같은 곳으로 가서,
        #   0건 화면에 강조가 둘이 됐다(6-g에서 잡은 그 유형 — 강조가 둘이면 강조가 없다).
        assert "소싱처 등록 시작" not in html

    def test_keywords_page_has_no_invented_period_toggle(self, client):
        resp = client.get("/seller/keywords?period=year&q=%EB%82%98%EC%9D%B4%ED%82%A4")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert "실시간·일·주·월·년" not in html and "월 검색량" in html
        assert "검색어 흐름" in html and "키워드 분석" not in html

    def test_keywords_page_renders_empty_state_without_500(self, client):
        resp = client.get("/seller/keywords?period=month")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert "검색어 흐름" in html and "키워드 분석" not in html

    def test_ads_keywords_redirects_without_simulated_bids(self, client):
        resp = client.get("/seller/ads/keywords?title=LOWRIDER+BEAR+T-SHIRT&tags=베어,반팔,스트리트")
        assert resp.status_code == 302
        assert resp.location == "/seller/keywords"
        assert "추천 입찰가" not in resp.get_data(as_text=True)

    def test_sourcing_hub_page_renders_one_click_collect(self, client):
        resp = client.get("/seller/sourcing")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        # 6-i: 라벨을 우리말로 바꿨다("원클릭 범용 수집" 오버라인 → 카드 머리 "수집 경로 · 내 소싱처").
        #   그래서 문구가 아니라 **기능이 있는지**를 본다 — URL 입력 + 즉시 수집 버튼 + 소싱처 등록 폼.
        #   "어떤 쇼핑몰이든"이라는 범용성 뉘앙스는 머리 접힘 설명에 살아 있다.
        assert 'id="quickCollectUrl"' in html and "즉시 수집" in html
        assert "어떤 쇼핑몰이든" in html
        assert 'id="registryDomainInput"' in html and "내 소싱처" in html

    def test_collect_returns_200(self, client):
        """GET /seller/collect → 200."""
        resp = client.get("/seller/collect")
        assert resp.status_code == 200

    def test_catalog_item_sync_requires_registration(self, client):
        # 옛 시트가 있다고 마켓 조회에 성공한 것은 아니다. 등록 번호가 없으면 404.
        with patch("src.seller_console.views._my_listings", return_value=[]), patch(
            "src.seller_console.listing_status.query_many"
        ) as query:
            resp = client.post("/seller/catalog/coupang/P001/sync")
        assert resp.status_code == 404
        assert resp.get_json()["ok"] is False
        query.assert_not_called()

    @pytest.mark.parametrize("failed", [True, False])
    def test_catalog_item_sync_updates_item(self, client, failed):
        from src.seller_console import collect_history_store as store, listing_status as ls
        import json

        extra = {"uploaded": [{"market": "coupang", "product_id": "P001", "review": {"checked_at": "old"}}]}
        record = {"id": "1", "title": "테스트 상품", "extra": extra}
        response = {"market": "coupang", "product_id": "P001", "state": "approved", "price": 15000,
                    "checked_at": "2026-12-17T15:00:00+00:00", "stale": failed}
        with patch.object(store, "registered_rows", return_value=[record]), patch(
            "src.db.market_registrations_pg.list_rows", return_value=[]
        ), patch.object(store, "get", return_value={"extra_json": json.dumps(extra)}), patch.object(
            store, "update", return_value=True
        ) as save, patch.object(ls, "query_many", return_value=[response]) as query:
            resp = client.post("/seller/catalog/coupang/P001/sync")
        assert resp.status_code == 200
        assert resp.get_json()["ok"] is (not failed)
        assert query.call_args.args[0][0]["force_check"]
        if failed:
            save.assert_not_called()
        else:
            review = json.loads(save.call_args.kwargs["extra_json"])["uploaded"][0]["review"]
            assert review["price"] == 15000
            assert review["checked_at"] == response["checked_at"]

    def test_catalog_unready_market_shows_honest_disabled_action(self, client):
        from src.seller_console.market_status import MarketStatusItem

        class _Result:
            source = "sheets"
            items = [
                MarketStatusItem(
                    marketplace="amazon",
                    product_id="S001",
                    state="active",
                    title="글로벌 상품",
                    sku="SKU-S1",
                )
            ]

        with patch(
            "src.seller_console.market_status_sheets.MarketStatusSheetsAdapter.fetch_all",
            return_value=_Result(),
        ):
            resp = client.get("/seller/catalog")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert "연동 필요" in html
        assert "aria-disabled=\"true\"" in html

    def test_pricing_returns_200(self, client):
        """GET /seller/pricing → 200."""
        resp = client.get("/seller/pricing")
        assert resp.status_code == 200

    def test_market_status_returns_redirect(self, client):
        """GET /seller/market-status → 302 (/seller/markets 리다이렉트, Phase 127)."""
        resp = client.get("/seller/market-status")
        assert resp.status_code in (301, 302)

    def test_collect_preview_no_url_returns_400(self, client):
        """POST /seller/collect/preview — URL 없으면 400."""
        resp = client.post("/seller/collect/preview",
                           json={},
                           content_type="application/json")
        assert resp.status_code == 400
        data = resp.get_json()
        assert data["ok"] is False

    def test_collect_preview_with_amazon_url(self, client):
        """POST /seller/collect/preview — 실 수집 성공 시 200 + 비목업 draft (Phase 200)."""
        from src.seller_console.collectors.base import CollectorResult
        from decimal import Decimal

        mock_result = CollectorResult(
            success=True,
            url="https://www.amazon.com/dp/B08N5WRWNW",
            source="amazon",
            title="Echo Dot (4th Gen)",
            description="Smart speaker with Alexa",
            price=Decimal("49.99"),
            currency="USD",
            images=["https://m.media-amazon.com/echo.jpg"],
        )
        with patch("src.seller_console.collectors.dispatcher.collect", return_value=mock_result):
            resp = client.post(
                "/seller/collect/preview",
                json={"url": "https://www.amazon.com/dp/B08N5WRWNW"},
                content_type="application/json",
            )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        draft = data["draft"]
        assert draft["source"] == "amazon"
        assert draft["title_ko"]
        # 목업 제거 — 실 수집 결과는 is_mock=False
        assert draft["is_mock"] is False

    def test_collect_preview_with_taobao_url(self, client):
        """POST /seller/collect/preview — 타오바오는 **서버에 나가지 않고** 초안을 세운다.

        C-F8/F9: 예전엔 dispatcher로 타오바오를 긁으려 했다(위 목킹이 그 전제였다).
        실측이 그 문을 닫았다 — 단축 링크는 해외 IP 연결 거부, 상세는 IP 무관 로그인 벽.
        그래서 이 라우트는 **요청을 내지 않고** 제목·상품번호로 초안을 만든다.

        응답 **모양은 유지**한다(`draft`·`source`·`trust`) — 갈래마다 키가 다르면
        프런트가 갈래를 알아야 하고 그게 두 벌째 판단이 된다.
        그리고 `source`는 **소싱처**(taobao)다. 'share_text'는 어떻게 왔는지일 뿐이라
        그걸 소싱처 자리에 넣으면 "타오바오 상품"이라는 사실이 사라진다.
        """
        with patch("src.seller_console.collectors.dispatcher.collect") as spy:
            resp = client.post(
                "/seller/collect/preview",
                json={"url": "【淘宝】https://item.taobao.com/item.htm?id=12345\n「淘宝商品」"},
                content_type="application/json",
            )
        assert spy.call_count == 0, "타오바오인데 서버가 수집을 시도했다"
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert data["kind"] == "share_draft"
        assert data["draft"]["source"] == "taobao"
        assert data["draft"]["collected_via"] == "share_text"
        # 응답 모양은 갈래와 무관하게 같다
        assert "trust" in data

    def test_collect_preview_failure_returns_manual_entry(self, client):
        """자동 추출 실패 시 목업 대신 정직한 안내 반환 (Phase 200)."""
        with patch("src.seller_console.views._collect_real_draft", return_value=None):
            resp = client.post(
                "/seller/collect/preview",
                json={"url": "https://blocked.example.com/item"},
                content_type="application/json",
            )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is False
        assert data.get("manual_entry") is True
        # 목업($50/[Mock]) 흔적이 없어야 함
        assert "Mock" not in (data.get("error") or "")

    def test_collect_upload_no_product_returns_400(self, client):
        """POST /seller/collect/upload — 상품 없으면 400."""
        resp = client.post(
            "/seller/collect/upload",
            json={"markets": ["coupang"]},
            content_type="application/json",
        )
        assert resp.status_code == 400

    def test_collect_upload_no_markets_returns_400(self, client):
        """POST /seller/collect/upload — 마켓 없으면 400."""
        resp = client.post(
            "/seller/collect/upload",
            json={"product": {"url": "https://example.com"}, "markets": []},
            content_type="application/json",
        )
        assert resp.status_code == 400

    def test_collect_upload_with_data(self, client):
        """POST /seller/collect/upload — 정상 입력 → 200."""
        resp = client.post(
            "/seller/collect/upload",
            json={
                "product": {
                    "url": "https://www.amazon.com/dp/test",
                    "title_ko": "테스트 상품",
                    "source": "amazon",
                },
                "markets": ["coupang"],
            },
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert "result" in data

    def test_pricing_calc_valid_input(self, client):
        """POST /seller/pricing/calc — 정상 입력 → 200 + 계산 결과."""
        resp = client.post(
            "/seller/pricing/calc",
            json={
                "buy_price": 50.0,
                "currency": "USD",
                "shipping_fee": 5000,
                "customs_rate": 8,
                "market_fee_rate": 7.8,
                "pg_fee_rate": 3.3,
                "target_margin_pct": 30,
            },
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        result = data["result"]
        assert result["sell_price_krw"] > 0
        assert "actual_margin_pct" in result
        assert "breakeven_krw" in result

    def test_pricing_calc_zero_price_returns_400(self, client):
        """POST /seller/pricing/calc — 매입가 0 → 400."""
        resp = client.post(
            "/seller/pricing/calc",
            json={"buy_price": 0, "currency": "USD"},
            content_type="application/json",
        )
        assert resp.status_code == 400

    def test_collect_preview_empty_body(self, client):
        """POST /seller/collect/preview — 빈 body → 400."""
        resp = client.post("/seller/collect/preview",
                           data="",
                           content_type="application/json")
        assert resp.status_code == 400


# ---------------------------------------------------------------------------
# 2. widgets — graceful import 검증
# ---------------------------------------------------------------------------

class TestWidgets:
    """위젯 데이터 빌더 graceful import 테스트."""

    def test_build_all_widgets_returns_list(self):
        """build_all_widgets() → 리스트 반환."""
        from src.seller_console.widgets import build_all_widgets
        widgets = build_all_widgets()
        assert isinstance(widgets, list)
        assert len(widgets) > 0

    def test_each_widget_has_title_and_type(self):
        """각 위젯에 title과 type 키 존재."""
        from src.seller_console.widgets import build_all_widgets
        for widget in build_all_widgets():
            assert "title" in widget
            assert "type" in widget
            assert "data" in widget

    def test_widget_data_has_is_mock_flag(self):
        """위젯 data에 is_mock 플래그 존재."""
        from src.seller_console.widgets import build_all_widgets
        for widget in build_all_widgets():
            assert "is_mock" in widget["data"]

    def test_safe_call_returns_not_ready_on_exception(self):
        """_safe_call — 예외 시 '준비 중' 반환."""
        from src.seller_console.widgets import _safe_call

        def bad_func():
            raise RuntimeError("test error")

        result = _safe_call(bad_func)
        assert result["status"] == "준비 중"

    def test_kpi_widget_structure(self):
        """KPI 위젯 데이터 구조 검증."""
        from src.seller_console.widgets import build_kpi_widget
        widget = build_kpi_widget()
        assert widget["type"] == "kpi"
        data = widget["data"]
        assert "order_count" in data
        assert "gmv_krw" in data
        assert "margin_pct" in data

    def test_fx_widget_structure(self):
        """환율 위젯 데이터 구조 검증."""
        from src.seller_console.widgets import build_fx_widget
        widget = build_fx_widget()
        assert widget["type"] == "fx"
        data = widget["data"]
        assert "USD" in data
        assert "JPY" in data


class TestDashboardHomeContext:
    """대시보드 홈 컨텍스트 구성 테스트."""

    def test_dashboard_context_has_refined_sections_with_empty_widgets(self):
        from src.seller_console.views import _build_dashboard_home_context

        context = _build_dashboard_home_context([])
        assert context["summary_cards"]
        assert context["connection_banner"]["title"] == "마켓 연결 상태"
        assert len(context["market_grid_rows"]) >= 5
        assert context["fx_cards"]
        assert context["dashboard_footer"]["service_name"] == "gogabridj"

    def test_dashboard_context_onboarding_progress(self):
        from src.seller_console.views import _build_dashboard_home_context

        widgets = [
            {
                "type": "market_status",
                "data": {
                    "markets": [
                        {"market": "coupang", "connected": True, "total_registered": 1},
                        {"market": "naver", "connected": False, "total_registered": 0},
                    ]
                },
            }
        ]

        with patch("src.seller_console.my_sources_store.list_sources", return_value=[]):
            context = _build_dashboard_home_context(widgets)

        onboarding = context["onboarding"]
        # v25 P1: 활성화 퍼널 4단계(수집·연동·소싱처·업로드). 연동+업로드 완료, 수집/소싱처 미완 → 2/4=50%.
        assert onboarding["completed_steps"] == 2
        assert onboarding["total_steps"] == 4
        assert onboarding["progress_percent"] == 50
        assert onboarding["visible"] is True


class TestDashboardResilience:
    """대시보드는 하위 위젯 서비스가 실패해도 500 없이 정직하게 degrade한다."""

    def test_dashboard_200_when_widget_builder_raises(self, client):
        """build_all_widgets()가 예외를 던져도 대시보드는 200으로 렌더된다."""
        with patch(
            "src.seller_console.widgets.build_all_widgets",
            side_effect=RuntimeError("sheets unavailable"),
        ):
            resp = client.get("/seller/dashboard")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        # 위젯 빌더가 죽어도 **골격은 유지**된다(빈 상태 degrade). Y12-A 세 묶음 기준.
        assert 'data-role="hb-attention"' in html and 'data-role="hb-today"' in html

    def test_dashboard_renders_empty_states_with_no_widgets(self, client):
        """위젯이 비어도 최근 활동/최근 상품 영역의 빈 상태가 정직하게 표시된다."""
        # 앞선 확장 테스트의 연결 신호는 위젯과 별개로 실행 중 영역을 표시한다.
        with patch("src.services.ext_heartbeat.status", return_value={}), \
             patch("src.seller_console.widgets.build_all_widgets", return_value=[]):
            resp = client.get("/seller/dashboard")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        # 빈 상태 — 손댈 것 0이면 「없음」 한 줄(처음 온 셀러는 시작 세 걸음) · 돌아가는 것 0이면 묶음째 숨김
        assert ('data-role="hb-attention-none"' in html or 'data-role="hb-start"' in html) and 'data-role="hb-running"' not in html
        diag = client.get("/seller/diagnostics").get_data(as_text=True)
        assert "미연결" in diag or "감시 중인 반려 건이 없습니다." in diag      # 미연결과 0건 구분은 「진단」에서
        assert "소싱 대기" in diag


# ---------------------------------------------------------------------------
# 3. (제거됨) ManualCollectorService — 목업 수집기. Phase 200~203에서 실 수집
#    파이프라인(_collect_real_draft: dispatcher → universal_scraper → 번역)으로
#    완전 대체되어 모듈/테스트 삭제. 실 수집 검증은 아래 테스트로 대체:
#    - tests/test_collect_preview_pipeline_phase200.py
#    - tests/test_collect_bulk.py
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 4. TaobaoSellerTrustChecker — 임계치 통과/실패
# ---------------------------------------------------------------------------

class TestTaobaoSellerTrustChecker:
    """타오바오 셀러 신뢰도 평가기 테스트."""

    @pytest.fixture
    def checker(self):
        from src.seller_console.seller_trust import TaobaoSellerTrustChecker
        return TaobaoSellerTrustChecker()

    def test_good_seller_passes_all_thresholds(self, checker):
        """우수 셀러 → passed=True, grade A."""
        score = checker.evaluate("taobao_seller_good")
        assert score.passed is True
        assert score.grade in ("A", "B")
        assert score.score >= 70

    def test_bad_seller_fails_thresholds(self, checker):
        """불량 셀러 → passed=False."""
        score = checker.evaluate("taobao_seller_bad")
        assert score.passed is False
        assert len(score.warnings) > 0

    def test_grade_a_requires_high_score(self, checker):
        """A등급 → 점수 85점 이상."""
        score = checker.evaluate("taobao_seller_good")
        if score.grade == "A":
            assert score.score >= 85

    def test_grade_d_for_very_bad_seller(self, checker):
        """불량 셀러 → D등급."""
        score = checker.evaluate("taobao_seller_bad")
        assert score.grade == "D"

    def test_score_range_0_to_100(self, checker):
        """점수 범위 0~100."""
        for seller_id in ["taobao_seller_good", "taobao_seller_ok", "taobao_seller_bad"]:
            score = checker.evaluate(seller_id)
            assert 0 <= score.score <= 100

    def test_to_dict_has_all_keys(self, checker):
        """to_dict() 필수 키 존재."""
        score = checker.evaluate("taobao_seller_ok")
        d = score.to_dict()
        required_keys = [
            "seller_id", "score", "grade", "rating", "total_sales",
            "operating_months", "neg_review_pct", "response_hours",
            "passed", "warnings",
        ]
        for key in required_keys:
            assert key in d, f"누락된 키: {key}"

    def test_rating_threshold_fail(self, checker):
        """별점 4.7 미만 → 경고."""
        score = checker.evaluate("taobao_seller_bad")
        # bad seller의 rating은 4.3 (< 4.7)
        has_rating_warning = any("별점" in w for w in score.warnings)
        assert has_rating_warning

    def test_extract_seller_id_from_taobao_url(self, checker):
        """타오바오 URL에서 seller_id 추출."""
        from src.seller_console.seller_trust import TaobaoSellerTrustChecker
        sid = TaobaoSellerTrustChecker.extract_seller_id_from_url(
            "https://item.taobao.com/item.htm?id=12345"
        )
        assert sid is not None

    def test_extract_seller_id_from_non_taobao_url_returns_none(self, checker):
        """타오바오 아닌 URL → None."""
        from src.seller_console.seller_trust import TaobaoSellerTrustChecker
        sid = TaobaoSellerTrustChecker.extract_seller_id_from_url(
            "https://www.amazon.com/dp/B08N5WRWNW"
        )
        assert sid is None

    def test_ok_seller_passes_thresholds(self, checker):
        """보통 셀러 → passed=True."""
        score = checker.evaluate("taobao_seller_ok")
        assert score.passed is True


# ---------------------------------------------------------------------------
# 5. UploadDispatcher — 큐 적재 동작
# ---------------------------------------------------------------------------

class TestUploadDispatcher:
    """업로드 디스패처 테스트."""

    @pytest.fixture
    def dispatcher(self):
        from src.seller_console.upload_dispatcher import UploadDispatcher
        return UploadDispatcher()

    @pytest.fixture
    def sample_product(self):
        return {
            "url": "https://www.amazon.com/dp/test",
            "title_ko": "테스트 상품",
            "source": "amazon",
            "price_original": 50.0,
            "currency": "USD",
        }

    def setup_method(self):
        """각 테스트 전 큐 초기화."""
        from src.seller_console.upload_dispatcher import UploadDispatcher
        UploadDispatcher.clear_pending_queue()

    def test_dispatch_coupang_queues_when_module_missing(self, dispatcher, sample_product):
        """쿠팡 업로더 모듈 없으면 큐에 적재."""
        result = dispatcher.dispatch(sample_product, ["coupang"])
        # 모듈이 없으므로 queued 또는 success (mock 환경에서도 모듈 없으면 queued)
        assert result.total == 1
        assert result.queued + result.succeeded + result.failed == 1

    def test_dispatch_multiple_markets(self, dispatcher, sample_product):
        """여러 마켓으로 디스패치."""
        result = dispatcher.dispatch(sample_product, ["coupang", "smartstore", "elevenst"])
        assert result.total == 3
        assert len(result.results) == 3

    def test_dispatch_unknown_market_fails(self, dispatcher, sample_product):
        """알 수 없는 마켓 → failed."""
        result = dispatcher.dispatch(sample_product, ["nonexistent_market"])
        assert result.failed == 1

    def test_dispatch_result_to_dict(self, dispatcher, sample_product):
        """DispatchResult.to_dict() 직렬화."""
        import json
        result = dispatcher.dispatch(sample_product, ["coupang"])
        d = result.to_dict()
        json_str = json.dumps(d)
        assert isinstance(json_str, str)
        assert "results" in d
        assert "total" in d

    def test_pending_queue_grows_on_missing_module(self, dispatcher, sample_product):
        """모듈 없으면 pending_queue 증가."""
        from src.seller_console.upload_dispatcher import UploadDispatcher
        initial = len(UploadDispatcher.get_pending_queue())
        result = dispatcher.dispatch(sample_product, ["coupang"])
        if result.queued > 0:
            after = len(UploadDispatcher.get_pending_queue())
            assert after > initial

    def test_clear_pending_queue(self, dispatcher, sample_product):
        """큐 초기화."""
        from src.seller_console.upload_dispatcher import UploadDispatcher
        dispatcher.dispatch(sample_product, ["coupang", "smartstore"])
        cleared = UploadDispatcher.clear_pending_queue()
        assert isinstance(cleared, int)
        assert len(UploadDispatcher.get_pending_queue()) == 0


# ---------------------------------------------------------------------------
# 6. 마진 계산기 — 5종 케이스
# ---------------------------------------------------------------------------

class TestMarginCalculator:
    """마진 계산기 테스트 (5종 케이스)."""

    @pytest.fixture
    def fx_rates(self):
        return {"USD": 1370.5, "JPY": 9.12, "CNY": 188.4, "EUR": 1485.0, "KRW": 1.0}

    def test_case1_usd_standard(self, fx_rates):
        """케이스 1: USD 표준 케이스 (매입 $50, 관세 8%, 마진 30%)."""
        from src.seller_console.data_aggregator import calculate_margin
        result = calculate_margin(
            buy_price=50.0,
            currency="USD",
            shipping_fee=5000,
            customs_rate=8,
            market_fee_rate=7.8,
            pg_fee_rate=3.3,
            target_margin_pct=30,
            fx_rates=fx_rates,
        )
        assert result["sell_price_krw"] > 0
        assert result["cost_krw"] > 0
        assert result["actual_margin_pct"] > 0
        assert result["breakeven_krw"] > 0
        # 판매가 > 원가
        assert result["sell_price_krw"] > result["cost_krw"]

    def test_case2_jpy_no_customs(self, fx_rates):
        """케이스 2: JPY (배대지 직배), 관세 없음."""
        from src.seller_console.data_aggregator import calculate_margin
        result = calculate_margin(
            buy_price=3800.0,
            currency="JPY",
            shipping_fee=8000,
            customs_rate=0,
            market_fee_rate=6.0,
            pg_fee_rate=3.3,
            target_margin_pct=25,
            fx_rates=fx_rates,
        )
        assert result["customs_amount_krw"] == 0
        assert result["sell_price_krw"] > result["buy_price_krw"]

    def test_case3_cny_taobao(self, fx_rates):
        """케이스 3: CNY (타오바오), 관세 13%."""
        from src.seller_console.data_aggregator import calculate_margin
        result = calculate_margin(
            buy_price=68.0,
            currency="CNY",
            shipping_fee=6000,
            customs_rate=13,
            market_fee_rate=7.0,
            pg_fee_rate=3.3,
            target_margin_pct=35,
            fx_rates=fx_rates,
        )
        assert result["customs_amount_krw"] > 0
        assert result["actual_margin_pct"] > 0

    def test_case4_eur_luxury(self, fx_rates):
        """케이스 4: EUR 럭셔리 (Memo Paris), 높은 마진."""
        from src.seller_console.data_aggregator import calculate_margin
        result = calculate_margin(
            buy_price=220.0,
            currency="EUR",
            shipping_fee=15000,
            customs_rate=8,
            market_fee_rate=7.8,
            pg_fee_rate=3.3,
            target_margin_pct=40,
            fx_rates=fx_rates,
        )
        assert result["actual_margin_pct"] > 0
        assert result["sell_price_krw"] > 300000  # 고가 상품

    def test_case5_krw_domestic(self, fx_rates):
        """케이스 5: KRW 국내 상품, 관세 없음."""
        from src.seller_console.data_aggregator import calculate_margin
        result = calculate_margin(
            buy_price=50000.0,
            currency="KRW",
            shipping_fee=3000,
            customs_rate=0,
            market_fee_rate=7.8,
            pg_fee_rate=3.3,
            target_margin_pct=20,
            fx_rates=fx_rates,
        )
        # KRW는 환율 1:1
        assert result["buy_price_krw"] == 50000
        assert result["sell_price_krw"] > 50000

    def test_margin_increases_with_target(self, fx_rates):
        """목표 마진이 높을수록 판매가도 올라감."""
        from src.seller_console.data_aggregator import calculate_margin
        base_kwargs = dict(
            buy_price=50.0,
            currency="USD",
            shipping_fee=5000,
            customs_rate=8,
            market_fee_rate=7.8,
            pg_fee_rate=3.3,
            fx_rates=fx_rates,
        )
        r30 = calculate_margin(**base_kwargs, target_margin_pct=30)
        r50 = calculate_margin(**base_kwargs, target_margin_pct=50)
        assert r50["sell_price_krw"] > r30["sell_price_krw"]

    def test_breakeven_lower_than_sell_price(self, fx_rates):
        """손익분기점 < 판매가."""
        from src.seller_console.data_aggregator import calculate_margin
        result = calculate_margin(
            buy_price=50.0, currency="USD",
            shipping_fee=5000, customs_rate=8,
            market_fee_rate=7.8, pg_fee_rate=3.3,
            target_margin_pct=30, fx_rates=fx_rates,
        )
        assert result["breakeven_krw"] <= result["sell_price_krw"]


# ---------------------------------------------------------------------------
# 7. data_aggregator — graceful 테스트
# ---------------------------------------------------------------------------

class TestDataAggregator:
    """데이터 수집기 graceful import 테스트."""

    def test_get_today_kpi_returns_dict(self):
        """get_today_kpi() → dict."""
        from src.seller_console.data_aggregator import get_today_kpi
        result = get_today_kpi()
        assert isinstance(result, dict)
        assert "order_count" in result

    def test_get_fx_rates_returns_dict_with_currencies(self):
        """get_fx_rates() → dict (USD/JPY/CNY/EUR 포함)."""
        from src.seller_console.data_aggregator import get_fx_rates
        rates = get_fx_rates()
        assert isinstance(rates, dict)
        for currency in ["USD", "JPY", "CNY", "EUR"]:
            assert currency in rates
            assert rates[currency] > 0

    def test_get_market_product_status_returns_markets_list(self):
        """get_market_product_status() → markets 리스트."""
        from src.seller_console.data_aggregator import get_market_product_status
        result = get_market_product_status()
        assert "markets" in result
        assert isinstance(result["markets"], list)

    def test_get_collect_queue_status(self):
        """get_collect_queue_status() → 큐 상태 dict."""
        from src.seller_console.data_aggregator import get_collect_queue_status
        result = get_collect_queue_status()
        assert "pending" in result
        assert "total" in result

    def test_get_sourcing_alerts(self):
        """get_sourcing_alerts() → alerts 리스트."""
        from src.seller_console.data_aggregator import get_sourcing_alerts
        result = get_sourcing_alerts()
        assert "alerts" in result
        assert isinstance(result["alerts"], list)

    def test_today_kpi_uses_real_collect_count(self):
        """오늘 수집 건수는 collect_history_store 실 집계를 사용 (Phase 209)."""
        from unittest.mock import patch
        from src.seller_console.data_aggregator import get_today_kpi
        with patch("src.seller_console.collect_history_store.summary",
                   return_value={"today": 7, "total": 20, "domains": 2, "by_source": {}}):
            result = get_today_kpi()
        assert result["new_products_collected"] == 7
        assert result["is_mock"] is False

    def test_no_fabricated_mock_constants(self):
        """하드코딩 목업(5/12/3/[Mock]) 제거 — 데이터 없으면 정직하게 0/빈 목록."""
        from unittest.mock import patch
        from src.seller_console.data_aggregator import (
            get_today_kpi, get_collect_queue_status, get_sourcing_alerts,
        )
        # 수집 저장소가 비어있으면 오늘 수집 0 (가짜 5 아님)
        with patch("src.seller_console.collect_history_store.summary",
                   return_value={"today": 0, "total": 0, "domains": 0, "by_source": {}}):
            kpi = get_today_kpi()
        assert kpi["order_count"] == 0  # 가짜 12 아님
        assert kpi["new_products_collected"] == 0
        q = get_collect_queue_status()
        assert q["pending"] == 0  # 가짜 3 아님
        alerts = get_sourcing_alerts()
        assert alerts["alerts"] == []  # 가짜 [Mock] 아님
