from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

from src.pricing.engine import PricingEngine


def test_engine_supports_landed_cost_margin_action(monkeypatch):
    monkeypatch.setenv("MARKET_COMMISSION_PCT_COUPANG", "10.8")
    engine = PricingEngine()
    rule = SimpleNamespace(action_kind="landed_cost_margin", action_value=Decimal("30"))
    price = engine._apply_action(rule, {"market": "coupang", "landed_krw": 100000}, Decimal("1000"), {"USDKRW": 1000})
    from src.price import send_guard
    assert send_guard(price, "coupang", landed_krw=100000, min_margin_pct=30)["ok"]


def test_engine_supports_competitor_minus_pct_action(monkeypatch):
    engine = PricingEngine()
    monkeypatch.setattr(engine, "_get_competitor_min_price", lambda sku: Decimal("300000"))
    rule = SimpleNamespace(action_kind="competitor_minus_pct", action_value=Decimal("3"))
    price = engine._apply_action(rule, {"sku": "SKU-1"}, Decimal("1000"), {})
    assert price == Decimal("291000")
