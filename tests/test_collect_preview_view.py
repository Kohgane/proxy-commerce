"""tests/test_collect_preview_view.py — 수집 미리보기 페이지 테스트 (Phase 135.2).

GET /seller/collect/preview/<item_id> — 존재 ID → 200, 미존재 → 404.
"""
from __future__ import annotations

import os
import sys
from unittest.mock import patch

import pytest

os.environ.setdefault("ADAPTER_DRY_RUN", "1")
os.environ.setdefault("GOOGLE_SHEET_ID", "")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

_MOCK_ITEM = {
    "id": "abc123",
    "collected_at": "2026-05-06T10:00:00+00:00",
    "source": "extension",
    "domain": "aloyoga.com",
    "url": "https://www.aloyoga.com/products/legging",
    "title": "Alo Legging",
    "image_url": "https://cdn.aloyoga.com/legging.jpg",
    "price": "98.00",
    "currency": "USD",
    "status": "ok",
    "preview_url": "/seller/collect/preview/abc123",
    "extra_json": '{"description": "test desc"}',
}


@pytest.fixture
def app():
    from src.order_webhook import app as flask_app
    flask_app.config["TESTING"] = True
    flask_app.config["SECRET_KEY"] = "test-secret"
    return flask_app


@pytest.fixture
def client(app):
    return app.test_client()


class TestCollectPreviewView:
    def test_preview_existing_id_200(self, client):
        """존재하는 ID → 200 OK."""
        with patch("src.seller_console.collect_history_store.get", return_value=_MOCK_ITEM):
            resp = client.get("/seller/collect/preview/abc123")
        assert resp.status_code == 200

    def test_mobile_registration_shortcuts_only_navigate(self, client):
        with patch("src.seller_console.views._check_auth", return_value=True), \
                patch("src.seller_console.views._get_owned_item", return_value=_MOCK_ITEM):
            resp = client.get("/seller/m/item/abc123")
        assert resp.status_code == 200
        body = resp.get_data(as_text=True)
        nav = body.split('<nav class="edit-jumps"', 1)[1].split("</nav>", 1)[0]
        assert "onclick" not in nav and "<button" not in nav
        for target in ("m5Markets", "m5Check"):
            assert f'href="#{target}"' in nav
            assert body.count(f'id="{target}"') == 1

    def test_preview_shows_title(self, client):
        """상품 제목이 미리보기 페이지에 표시됨."""
        with patch("src.seller_console.collect_history_store.get", return_value=_MOCK_ITEM):
            resp = client.get("/seller/collect/preview/abc123")
        assert b"Alo Legging" in resp.data

    def test_preview_nonexistent_id_shows_failure_state(self, client):
        """v39 F: 존재하지 않는 ID → 404 아님, '수집 실패' 빈 상태(200)."""
        with patch("src.seller_console.collect_history_store.get", return_value=None):
            resp = client.get("/seller/collect/preview/nonexistent999")
        assert resp.status_code == 200
        assert "상품을 찾지 못했어요".encode() in resp.data
        assert "다시 수집하기".encode() in resp.data

    def test_preview_shows_price(self, client):
        """가격 정보가 표시됨."""
        with patch("src.seller_console.collect_history_store.get", return_value=_MOCK_ITEM):
            resp = client.get("/seller/collect/preview/abc123")
        assert b"98.00" in resp.data
        assert b"USD" in resp.data

    def test_preview_injects_fx_and_krw_calculator(self, client):
        """원화 환산 계산기(환율 주입 + 환산 버튼)가 페이지에 포함됨."""
        with patch("src.seller_console.collect_history_store.get", return_value=_MOCK_ITEM):
            resp = client.get("/seller/collect/preview/abc123")
        body = resp.data
        assert "원화로 환산".encode() in body
        assert b"const _FX" in body
        assert b"updateKrwPreview" in body
        # 환율 맵에 KRW 기준(1.0) 포함
        assert b'"KRW"' in body or b"'KRW'" in body

    def test_preview_has_larger_description_editor(self, client):
        """상세 설명 에디터가 확대됨(rows 14 + 글자수 카운터)."""
        with patch("src.seller_console.collect_history_store.get", return_value=_MOCK_ITEM):
            resp = client.get("/seller/collect/preview/abc123")
        body = resp.data
        assert b'rows="14"' in body
        assert b"descCharCount" in body

    def test_preview_has_keywords_and_thumbnail_controls(self, client):
        """키워드/태그 입력 + 대표(썸네일) 지정 컨트롤이 포함됨 (Phase 213)."""
        with patch("src.seller_console.collect_history_store.get", return_value=_MOCK_ITEM):
            resp = client.get("/seller/collect/preview/abc123")
        body = resp.data
        assert b'id="editKeywords"' in body
        assert "키워드 / 태그".encode() in body
        assert b"btn-make-primary" in body       # 대표 이미지 지정 버튼
        assert b"refreshImageBadges" in body
