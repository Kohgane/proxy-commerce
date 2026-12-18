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
    monkeypatch.setattr(price, "sell_fx_rates", lambda: (FX, {}))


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
