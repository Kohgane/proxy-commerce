"""tests/test_collect_oneclick_markets.py — 수집 페이지 원클릭 수집 지원 마켓 (퍼센티 벤치마킹).

GET /seller/collect 가 '원클릭 수집 지원 마켓' 버튼 행 + 크롬확장 인페이지 수집 안내를 렌더한다.
"""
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


def test_collect_page_renders_oneclick_markets(client):
    resp = client.get("/seller/collect")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    # 2026-12-23 수집 화면 다시 짬: 제목을 쉬운 말로 바꿨다(「마켓」은 이 화면에서 파는 곳을 뜻한다 — 사 오는 곳은 「소싱처」).
    assert "소싱처 바로가기" in html and 'id="oneclickCard"' in html
    # 대표 소싱 마켓 링크가 포함됨
    assert "taobao.com" in html
    assert "aliexpress.com" in html
    assert "1688.com" in html
    # 크롬 확장 안내 — 「인페이지 수집」이라는 내부 용어 대신 무엇을 하면 되는지 한 줄 + 설치 링크
    assert "크롬 확장을 설치하면" in html and 'href="/seller/extension"' in html
    # 6-f: 소싱처 링크는 **이동 수단**이라 채운/외곽선 버튼에서 알약 칩으로 바뀌었다.
    #   이 핀이 지키는 건 스타일이 아니라 `oneclick-market` 훅의 생존이다.
    assert 'class="mc-chip oneclick-market"' in html
    assert "btn-outline-primary" not in html, "단계 CTA와 경쟁하는 외곽선 버튼이 되살아났다"


def test_collect_page_mentions_listing_multi_collect(client):
    """목록/검색 페이지 여러 상품 한 번에 수집(크롬확장 v1.4) 안내 노출."""
    html = client.get("/seller/collect").get_data(as_text=True)
    assert "검색·목록 페이지" in html
    assert "여러 상품" in html
