"""tests/test_v34_analytics_editorial.py — v34 디자인 실집행: BI 분석 에디토리얼 격상."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

ANALYTICS = Path("src/seller_console/templates/analytics.html").read_text(encoding="utf-8")


@pytest.fixture
def client():
    os.environ["SELLER_CONSOLE_AUTH"] = "0"
    from src.order_webhook import app
    with app.test_client() as c:
        yield c


def test_analytics_editorial_markup():
    # 다른 개편 화면과 같은 문법: 오버라인 라벨 + 금 헤어라인 + 세리프 h1 + 가는 줄 숫자 띠(카드 아님)
    assert "console-kpi-label" in ANALYTICS
    assert "pc-hairline" in ANALYTICS
    assert '<h1 class="h4 mb-0 fw-bold">매출 분석</h1>' in ANALYTICS
    assert 'class="an-strip"' in ANALYTICS and 'class="an-v"' in ANALYTICS   # 세리프 대형 매출 숫자(띠)
    for key in ("today_krw", "week_krw", "month_krw"):
        assert key in ANALYTICS, f"매출 칸 {key} 누락"
    assert "console-kpi-card" not in ANALYTICS               # 떠 있는 카드 제거
    assert "fs-4 fw-bold" not in ANALYTICS                   # 제네릭 KPI 제거


def test_analytics_renders(client, tmp_path, monkeypatch):
    monkeypatch.setenv("ANALYTICS_FALLBACK_PATH", str(tmp_path / "empty.jsonl"))
    monkeypatch.setattr("src.analytics.bi_engine.BIEngine._load_orders", lambda self: [])
    html = client.get("/seller/analytics").get_data(as_text=True)
    assert "매출 분석" in html and "집계할 주문이 없어요" in html
    assert "오늘 매출" in html
