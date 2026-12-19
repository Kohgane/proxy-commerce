"""tests/test_markets_guide.py — 인앱 마켓 API 키 발급 가이드 검증."""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


@pytest.fixture
def client():
    from src.order_webhook import app
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def test_guide_data_covers_all_connect_markets():
    from src.seller_console.market_guide import get_guide
    from src.seller_console.market_credentials import SUPPORTED_MARKETS
    keys = {g["key"] for g in get_guide()}
    assert set(SUPPORTED_MARKETS).issubset(keys)


def test_guide_includes_global_expansion_markets():
    from src.seller_console.market_guide import get_guide
    keys = {g["key"] for g in get_guide()}
    assert {"amazon", "ebay", "shopee"}.issubset(keys)
    planned = {g["key"] for g in get_guide() if g.get("status") == "planned"}
    assert planned == {"amazon", "ebay", "shopee"}


def test_guide_entries_have_required_shape():
    from src.seller_console.market_guide import get_guide
    for g in get_guide():
        assert g["official_url"].startswith("http")
        assert g["flow"] and g["steps"] and g["fields"]
        for fld in g["fields"]:
            assert fld["env"] and fld["label"]


class TestGuidePage:
    def test_guide_page_200_with_image_and_sections(self, client):
        resp = client.get("/seller/markets/guide")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert "<svg" in html  # 개념 일러스트(이미지)
        assert "guide-stepper" in html  # 시각 흐름
        for key in ("coupang", "smartstore", "elevenst", "shopify", "woocommerce"):
            assert f"guide-{key}" in html
        assert "COUPANG_ACCESS_KEY" not in html and "Access Key" in html
        assert "연결 확인" in html and "연결 테스트" not in html
        assert "ELEVENST_DISP_CTGR_NO" not in html and "입력칸 이름(env)" not in html

    def test_guide_page_shows_coupang_shipping_section(self, client):
        """쿠팡 출고지·반품지 안내가 그림+예시와 함께 노출되어야 한다."""
        html = client.get("/seller/markets/guide").get_data(as_text=True)
        for env in ("COUPANG_RETURN_CENTER_CODE", "COUPANG_OUTBOUND_SHIPPING_PLACE_CODE",
                    "COUPANG_VENDOR_USER_ID", "COUPANG_RETURN_CHARGE"):
            assert env not in html
        assert "Wing" in html and "반품배송비" in html
        assert "출고지" in html and "반품지" in html
        assert "1000274592" in html  # 예시 코드

    def test_markets_page_has_guide_button(self, client):
        html = client.get("/seller/markets").get_data(as_text=True)
        assert "/seller/markets/guide" in html

    def test_connect_page_has_guide_button(self, client):
        html = client.get("/seller/markets/connect").get_data(as_text=True)
        assert "/seller/markets/guide" in html
