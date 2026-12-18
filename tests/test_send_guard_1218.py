"""오너 12-18 「손해보는건 절대 안돼」 — 값 보내기 직전 공통 관문(`price.send_guard`)과 등록 관문."""
import pytest

from src import price
from src.seller_console.upload_dispatcher import UploadDispatcher

FX = {"USDKRW": price.Decimal("1350"), "JPYKRW": price.Decimal("9"),
      "EURKRW": price.Decimal("1470"), "CNYKRW": price.Decimal("185")}


@pytest.fixture(autouse=True)
def _fixed(monkeypatch):
    for k in ("MARKET_COMMISSION_PCT_COUPANG", "MARKET_COMMISSION_PCT_SMARTSTORE", "DOMESTIC_SHIPPING_FEE_KRW",
              "SHIPPING_FEE_DEFAULT", "FORWARDER_FEE_JPY", "CUSTOMS_THRESHOLD_KRW", "CUSTOMS_RATE_DEFAULT"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(price, "sell_fx_rates", lambda: (FX, {c: {"source": "env"} for c in ("USD", "JPY", "EUR", "CNY")}))


@pytest.mark.parametrize("cost,cur", [(100, "USD"), (300, "CNY"), (150, "EUR")])
@pytest.mark.parametrize("margin", [0, 22, 25])
def test_price_from_the_formula_passes_at_its_own_margin(cost, cur, margin):
    sell = price.calc_sell_price(cost, cur, "coupang", margin, fx_rates=FX)
    g = price.send_guard(sell + 1, "coupang", buy_price=cost, buy_currency=cur, min_margin_pct=margin)
    assert g["ok"] and abs(g["net_pct"] - margin) < 0.05


def test_the_floor_is_the_lowest_price_that_passes():
    g = price.send_guard(100000, "coupang", buy_price=100, buy_currency="usd")
    assert (g["ok"], g["code"]) == (False, "loss") and g["net_krw"] < 0
    assert price.send_guard(g["floor_krw"], "coupang", buy_price=100, buy_currency="USD")["ok"]
    assert not price.send_guard(g["floor_krw"] - 10, "coupang", buy_price=100, buy_currency="USD")["ok"]


def test_below_minimum_margin_is_held_with_its_own_code():
    sell = price.calc_sell_price(100, "USD", "coupang", 5, fx_rates=FX)
    assert price.send_guard(sell, "coupang", buy_price=100, buy_currency="USD", min_margin_pct=10)["code"] == "below_min"


@pytest.mark.parametrize("kw,code", [
    ({}, "cost_unknown"), ({"buy_price": 0, "buy_currency": "USD"}, "cost_unknown"),
    ({"buy_price": "nan", "buy_currency": "USD"}, "cost_unknown"), ({"buy_price": 10}, "cost_unknown"),
    ({"buy_price": 10, "buy_currency": "XXX"}, "cost_unknown"), ({"landed_krw": 0}, "cost_unknown"),
])
def test_unknown_cost_never_passes(kw, code):
    g = price.send_guard(999999, "coupang", **kw)
    assert (g["ok"], g["code"]) == (False, code)


@pytest.mark.parametrize("sell", [0, -1, None, "abc", "nan", "inf"])
def test_bad_price_never_passes(sell):
    assert price.send_guard(sell, "coupang", landed_krw=1000)["code"] == "bad_price"


def test_unknown_fee_never_passes():
    assert price.send_guard(999999, "smartstore", buy_price=10, buy_currency="USD")["code"] == "fee_unknown"


def _pd(**kw):
    return {"price_original": 100, "currency": "USD", **kw}


def test_registration_holds_a_typed_price_that_loses_money(monkeypatch):
    monkeypatch.setattr(UploadDispatcher, "_engine_shipping_fee", staticmethod(lambda pd: None))
    hold = UploadDispatcher._price_gate(_pd(sell_price_krw=145500), "coupang")
    assert hold is not None and hold.success is False and hold.error_code == "loss_price"
    assert UploadDispatcher._price_gate(_pd(sell_price_krw=300000), "coupang") is None


@pytest.mark.parametrize("sell", [100000, 300000])
def test_registration_unknown_fee_blocks_manual_price(sell):
    assert UploadDispatcher._price_gate(_pd(sell_price_krw=sell), "smartstore").error_code == "commission_unknown"


@pytest.mark.parametrize("currency", ["KRW", "", "XXX"])
def test_registration_unknown_cost_is_held(currency):
    assert UploadDispatcher._price_gate(_pd(currency=currency, sell_price_krw=30000), "coupang").error_code == "cost_unknown"


@pytest.mark.parametrize("key", ["recommended_price_krw", "recommended_price", "price_krw"])
def test_registration_checks_fallback_prices(key):
    assert UploadDispatcher._price_gate(_pd(**{key: 1000}), "coupang").error_code == "loss_price"


@pytest.mark.parametrize("rate", ["nan", "-5", "100", "inf"])
def test_invalid_fee_cannot_reduce_safe_price(rate, monkeypatch):
    monkeypatch.setenv("MARKET_COMMISSION_PCT_COUPANG", rate)
    assert price.commission_pct("coupang")[0] is None
    assert price.send_guard(100000, "coupang", landed_krw=5000, commission=rate)["code"] == "fee_unknown"


@pytest.mark.parametrize("cur", ["USD", "JPY"])
@pytest.mark.parametrize("source,rate", [
    ("default", "1350"), ("stale", "1350"), ("", "1350"),
    ("env", "0"), ("live", "-1"), ("env", "NaN"), ("live", "Infinity"),
])
def test_bad_purchase_or_forwarder_rate_blocks_both_paths(monkeypatch, cur, source, rate):
    from src.ai_listing.price_suggester import listing_guard
    rates = {**FX, cur + "KRW": price.Decimal(rate)}
    info = {"USD": {"source": "live"}, "JPY": {"source": "env"}}
    info[cur]["source"] = source
    monkeypatch.setattr(price, "sell_fx_rates", lambda: (rates, info))
    result = UploadDispatcher._price_gate(_pd(sell_price_krw=999999), "coupang")
    assert result.error_code == "cost_unknown" and cur in result.message
    with pytest.raises(ValueError, match=cur):
        listing_guard({"source_price": {"amount": 100, "currency": "USD"}}, "coupang", sell=999999)


def test_explicit_empty_rates_never_fall_back():
    assert not price.send_guard(999999, "coupang", buy_price=100, buy_currency="USD", fx_rates={})["ok"]


def test_non_jpy_cost_without_forwarder_needs_only_purchase_rate(monkeypatch):
    monkeypatch.setenv("FORWARDER_FEE_JPY", "0")
    assert price.send_guard(999999, "coupang", buy_price=100, buy_currency="USD",
                            fx_rates={"USDKRW": 1350})["ok"]


def test_extended_currency_uses_same_fresh_rate_and_rejects_expired_cache(monkeypatch):
    from src.fx import extra
    from src.ai_listing import price_suggester
    from unittest.mock import MagicMock
    import time

    st = MagicMock()
    now = time.time()
    st.state_get.return_value = {"ts": now, "rates": {"TWD": "45"}}
    monkeypatch.setattr(extra, "_st", lambda: st)
    monkeypatch.setattr(extra, "_MEM", {"at": 0, "rates": {}, "fail_at": 0})
    monkeypatch.setenv("FX_DISABLE_NETWORK", "1")
    monkeypatch.setattr(price, "sell_fx_rates", lambda: ({**FX, **extra.pairs()}, {"JPY": {"source": "env"}}))
    monkeypatch.setattr("src.pricing.calculator._to_krw_rate", lambda cur: pytest.fail("second FX lookup"))
    analysis = {"source_price": {"currency": "TWD", "amount": 790}}
    assert price_suggester.listing_guard(analysis, "coupang").cost_krw == 790 * 45
    extra._MEM["at"] = st.state_get.return_value["ts"] = now - extra.TTL_SEC - 5
    assert extra.pairs()["TWDKRW"] == 45
    with pytest.raises(ValueError, match="TWD"):
        price_suggester.listing_guard(analysis, "coupang")


def test_partial_api_table_never_promotes_sample_rate(monkeypatch):
    from src.seller_console import data_aggregator as agg
    from src.fx.provider import FXProvider
    monkeypatch.setattr(agg, "_FX_DISABLE_NETWORK", False)
    monkeypatch.setattr(FXProvider, "get_rates", lambda self: {
        "USDKRW": 1350, "JPYKRW": 9, "EURKRW": 1460, "provider": "frankfurter",
    })
    result = agg._compute_fx_rates()
    assert result["source"] in {"env", "default"}


@pytest.mark.parametrize("field", ["DOMESTIC_SHIPPING_FEE_KRW", "FORWARDER_FEE_JPY", "SHIPPING_FEE_DEFAULT",
                                   "CUSTOMS_RATE_DEFAULT", "CUSTOMS_THRESHOLD_KRW"])
@pytest.mark.parametrize("invalid", ["-1", "nan", "inf"])
def test_bad_cost_component_never_reduces_registration_cost(monkeypatch, field, invalid):
    monkeypatch.setenv(field, invalid)
    result = price.send_guard(999999, "coupang", buy_price=150, buy_currency="USD")
    assert not result["ok"] and result["code"] == "cost_unknown"


def test_negative_shipping_cannot_turn_loss_into_profit():
    result = price.send_guard(110000, "coupang", buy_price=100, buy_currency="USD", shipping_fee=-50000)
    assert not result["ok"] and "배송비" in result["reason"]


def test_floor_does_not_round_down_before_ten_won_ceiling():
    params = dict(landed_krw="7000.001", commission=0)
    denied = price.send_guard(10000, "coupang", **params)
    assert not denied["ok"] and denied["floor_krw"] == 10010
    assert "0원 손해" not in denied["reason"]
    assert price.send_guard(10010, "coupang", **params)["ok"]


@pytest.mark.parametrize("sell,code", [(175000, "loss_price"), (200000, "below_min"), (240000, None)])
def test_registration_deducts_payment_ads_and_minimum(monkeypatch, sell, code):
    monkeypatch.setattr(UploadDispatcher, "_engine_shipping_fee", staticmethod(lambda pd: None))
    monkeypatch.setenv("PRICING_PAYMENT_FEE", "0.033")
    monkeypatch.setenv("PRICING_DEFAULT_AD_BUDGET_PCT", "5")
    monkeypatch.setenv("PRICING_MIN_MARGIN_GUARD_PCT", "15")
    monkeypatch.setenv("PRICING_FEE_COUPANG", "0.108")
    hold = UploadDispatcher._price_gate(_pd(sell_price_krw=sell), "coupang")
    assert (hold.error_code if hold else None) == code
    if code == "loss_price":
        assert "11,125원" in hold.message


def test_seller_policy_load_error_blocks_both_registrations(monkeypatch):
    from flask import Flask, session
    from src.ai_listing.price_suggester import listing_guard
    from src.db import settings_pg

    def broken(uid):
        raise RuntimeError("db unavailable")

    app = Flask(__name__)
    app.secret_key = "test"
    with app.test_request_context():
        session["user_id"] = "seller"
        monkeypatch.setattr(settings_pg, "get_policy", broken)
        hold = UploadDispatcher._price_gate(_pd(sell_price_krw=999999), "coupang")
        assert hold.error_code == "policy_unknown"
        with pytest.raises(ValueError, match="정책"):
            listing_guard({"source_price": {"amount": 100, "currency": "USD"}}, "coupang", sell=999999)


@pytest.mark.parametrize("invalid", [-1, "NaN", "inf", 100])
def test_registration_policy_rejects_invalid_component(invalid):
    from src.pricing.policy import merge_policy, registration_terms
    for section, key in [("fees", "card_pct"), ("margin", "ad_budget_pct"), ("margin", "min_margin_guard_pct")]:
        with pytest.raises(ValueError):
            registration_terms(merge_policy({section: {key: invalid}}), "coupang", 10.8)


def test_saved_seller_policy_is_used_without_trusting_payload(monkeypatch):
    from flask import Flask, session
    from src.db import settings_pg
    from src.ai_listing.price_suggester import listing_guard

    app = Flask(__name__)
    app.secret_key = "test"
    monkeypatch.setattr(UploadDispatcher, "_engine_shipping_fee", staticmethod(lambda pd: None))
    monkeypatch.setattr(settings_pg, "get_policy", lambda uid: {
        "policy": {"margin": {"min_margin_guard_pct": 50 if uid == "owner" else 0}}})
    with app.test_request_context():
        session["user_id"] = "owner"
        hold = UploadDispatcher._price_gate(_pd(seller_id="other", sell_price_krw=240000), "coupang")
        assert hold.error_code == "below_min" and "50%" in hold.message
        with pytest.raises(ValueError, match="50%"):
            listing_guard({"source_price": {"amount": 100, "currency": "USD"}}, "coupang", sell=240000)


def test_registration_percentage_has_no_binary_rounding_at_floor(monkeypatch):
    from src.pricing.policy import default_policy, registration_terms
    monkeypatch.setenv("PRICING_PAYMENT_FEE", "0.033")
    monkeypatch.setenv("PRICING_DEFAULT_AD_BUDGET_PCT", "5")
    monkeypatch.setenv("PRICING_FEE_COUPANG", "0.108")
    fee, _ = registration_terms(default_policy(), "coupang", 10.8)
    assert fee == price.Decimal("19.1")
    guard = price.send_guard(10000, "coupang", landed_krw=3590, commission=fee, min_margin_pct=15)
    assert guard["ok"] and guard["floor_krw"] == 10000


@pytest.mark.parametrize("target,expected", [(5, 231720), (25, 273170)])
def test_registration_quote_matches_preview_options_and_gate(target, expected):
    from src.seller_console.upload_dispatcher import price_parts_for

    pd = {"price_original": 100, "currency": "USD", "target_margin_pct": target}
    single = UploadDispatcher._ensure_sell_price_krw(pd, "coupang")
    combo, why = UploadDispatcher._landed_krw(pd, "coupang")
    parts = price_parts_for(pd, "coupang:shop")
    assert not why
    assert single["sell_price_krw"] == combo == parts["sell_krw"] == expected
    assert parts["total_fee_pct"] == 19.1 and parts["margin_pct"] == max(target, 15)
    assert "결제 수수료" in parts["line"] and "광고비" in parts["line"]
    assert UploadDispatcher._price_gate(single, "coupang") is None
    manual = dict(pd, sell_price_krw=175000)
    assert UploadDispatcher._ensure_sell_price_krw(manual, "coupang") == manual
    assert UploadDispatcher._price_gate(manual, "coupang").error_code == "loss_price"


def test_registration_quote_no_policy_no_suggestion(monkeypatch):
    from src.pricing import policy
    from src.seller_console.upload_dispatcher import price_parts_for

    def broken():
        raise ValueError("정책 조회 실패")

    monkeypatch.setattr(policy, "registration_policy", broken)
    pd = {"price_original": 100, "currency": "USD"}
    assert "sell_price_krw" not in UploadDispatcher._ensure_sell_price_krw(pd, "coupang")
    assert UploadDispatcher._landed_krw(pd, "coupang")[0] == 0
    parts = price_parts_for(pd, "coupang")
    assert parts["sell_krw"] is None and "정책 조회 실패" in parts["line"]
