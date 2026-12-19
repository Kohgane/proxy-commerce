from __future__ import annotations

from src.pricing.calculator import calculate_listing_price


def test_pricing_decision_prefers_actual_market_median(monkeypatch):
    monkeypatch.setenv("FALLBACK_USD_KRW", "1350")
    monkeypatch.setenv("PRICING_ACTUAL_DISCOUNT", "0.97")
    breakdown = calculate_listing_price(
        source_price=120,
        source_currency="USD",
        weight_kg=0.5,
        market="coupang",
        category="의류",
        competitor_prices_krw=[280000, 320000, 360000],
        actual_market_prices_krw=[209000, 215000, 220000],
    )
    from src.price import commission_pct, send_guard
    from src.pricing.policy import merge_policy, registration_terms
    fee, least = registration_terms(merge_policy(None), "coupang", commission_pct("coupang")[0])
    terms = dict(landed_krw=breakdown.total_landed, commission=fee, min_margin_pct=least)
    assert breakdown.decision_source == "minimum_margin"
    assert breakdown.suggested_price == breakdown.minimum_margin_price > breakdown.total_landed
    assert send_guard(breakdown.suggested_price, "coupang", **terms)["ok"]
    assert breakdown.suggested_price == send_guard(208600, "coupang", **terms)["floor_krw"]
    assert not send_guard(breakdown.suggested_price - 10, "coupang", **terms)["ok"]


def test_safe_market_median_still_precedes_competitors(monkeypatch):
    monkeypatch.setenv("PRICING_ACTUAL_DISCOUNT", "0.97")
    quote = calculate_listing_price(source_price=120, source_currency="USD", verified_rate_krw=1350,
                                    weight_kg=0.5, market="coupang", category="의류",
                                    competitor_prices_krw=[450000], actual_market_prices_krw=[400000])
    assert quote.decision_source == "actual_market_median"
    assert quote.suggested_price == 388000
