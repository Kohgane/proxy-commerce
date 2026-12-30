"""tests/test_v36_orders_markets_cards.py — v36 PART A: 주문·마켓 표→모바일 카드."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

ORDERS = Path("src/seller_console/templates/orders.html").read_text(encoding="utf-8")
MARKETS = Path("src/seller_console/templates/markets.html").read_text(encoding="utf-8")


@pytest.fixture
def client():
    os.environ["SELLER_CONSOLE_AUTH"] = "0"
    from src.order_webhook import app
    with app.test_client() as c:
        yield c


def test_orders_table_cards():
    assert "table-cards" in ORDERS
    # 주문일시는 카드 제목에 주문번호와 함께 표시되고 보조기기용 레이블을 갖는다.
    title = ORDERS.split('<td class="cardcell-title">', 1)[1].split("</td>", 1)[0]
    assert "주문일시" in title and "{{ o.placed_at|kst }}" in title
    for lbl in ("""data-label="{{ tx('상품') }}\"""", """data-label="{{ tx('금액') }}\"""",
                """data-label="{{ tx('상태') }}\"""", """data-label="{{ tx('운송장') }}\""""):
        assert lbl in ORDERS, f"{lbl} 누락"
    assert "cardcell-title" in ORDERS and "cardcell-actions" in ORDERS


def test_markets_table_cards():
    assert "table-cards" in MARKETS
    assert 'data-label="상품 ID"' not in MARKETS and 'data-label="국가/통화"' not in MARKETS
    # 12-30 2차 감독(24): 이 칸은 내부 관리번호(SKU)가 아니라 마켓 상품번호다 — 이름표도 PC 머리글과 같은 「상품번호」.
    assert 'data-label="SKU"' not in MARKETS and "data-label=\"{{ tx('상품번호') }}\"" in MARKETS
    # 2026-12-23 영어 1단계 b — 라벨이 사전(tx)을 거친다. 한국어 모드에서 그려지는 글자는 그대로다.
    for word in ("상태", "가격", "마지막 동기화"):
        assert f'data-label="{word}"' in MARKETS or "data-label=\"{{ tx('%s') }}\"" % word in MARKETS, f"{word} 누락"
    assert "cardcell-title" in MARKETS


def test_orders_and_markets_render(client):
    assert client.get("/seller/orders").status_code == 200
    assert client.get("/seller/markets").status_code == 200
