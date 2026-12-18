from decimal import Decimal
from unittest.mock import patch

import pytest

from src.pricing.engine import PricingEngine
from src.pricing.history_store import PriceHistoryStore
from src.pricing.rule import PricingRule, PricingRuleStore
from src.marketing.discount_campaign import DiscountCampaignEngine


def test_sheet_trigger_round_trip_and_invalid_json():
    rule = PricingRule.from_dict({"triggers_json": '[{"kind":"stock_qty","op":">","value":50}]'})
    assert not PricingEngine()._triggers_pass(rule, {"stock": 3}, {})
    with pytest.raises(ValueError):
        PricingRule.from_dict({"triggers_json": "broken"})


@pytest.mark.parametrize("dry", [True, False])
def test_loss_is_held_and_preview_never_writes(monkeypatch, dry):
    monkeypatch.setenv("PRICING_DRY_RUN", "0")
    monkeypatch.setenv("MARKET_COMMISSION_PCT_SMARTSTORE", "15")
    engine = PricingEngine()
    rule = PricingRule(name="테스트", action_kind="add", action_value=Decimal(-92550),
                       dry_run=dry, scope_type="category", scope_value="kitchen")
    row = dict(sku="X", market="smartstore", sell_price_krw=264000, landed_krw=160000,
               category="kitchen")
    monkeypatch.setattr(PricingRuleStore, "read_all", lambda self: [rule.to_dict()])
    monkeypatch.setattr(engine, "_get_catalog_rows", lambda: [row, dict(row, sku="Y", category="shoe")])
    monkeypatch.setattr(engine, "_get_fx_rates", lambda: {})
    with patch.object(PriceHistoryStore, "append") as history, patch("requests.sessions.Session.request") as http:
        result = engine.evaluate(dry_run=False)
        assert engine.evaluate(product_filter=set())["evaluated"] == 0
    assert not result["errors"]
    assert result["changed"] == result["applied"] == result["proposed"] == 0
    assert [r["sku"] for r in result["details"]] == ["X"]
    assert result["details"][0]["new"] == 171450
    assert result["details"][0]["net_pct"] < 0
    history.assert_not_called()
    http.assert_not_called()


def test_unverified_rollback_leaves_history_unchanged(monkeypatch):
    store = PriceHistoryStore()
    monkeypatch.setattr(store, "get_by_id", lambda _: {"sku": "X", "old_price_krw": 10, "new_price_krw": 100})
    with patch.object(store, "append") as history, patch("requests.sessions.Session.request") as http:
        assert not store.rollback("legacy")["ok"]
    history.assert_not_called()
    http.assert_not_called()


def test_discount_does_not_guess_landed_cost(monkeypatch):
    engine = DiscountCampaignEngine()
    monkeypatch.setattr(engine, "_get_overstocked_skus", lambda: [
        dict(sku="X", sell_price_krw=100000, margin_pct=80, buy_price_krw=20000)])
    assert engine.get_recommendations() == []
