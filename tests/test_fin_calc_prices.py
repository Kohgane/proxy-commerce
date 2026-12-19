"""판매가 계산과 AI 제안·전송이 같은 손해 기준을 지킨다."""
import math

import pytest

from src import price
from src.ai_listing import multi_publisher as publisher
from src.ai_listing.price_suggester import listing_guard


@pytest.fixture(autouse=True)
def fixed_costs(monkeypatch):
    monkeypatch.setattr(price, "sell_fx_rates", lambda: (price.DEFAULT_FX_RATES, {c: {"source": "env"} for c in ("USD", "JPY", "EUR", "CNY")}))
    monkeypatch.setattr("src.pricing.calculator._to_krw_rate", lambda c: float(price.DEFAULT_FX_RATES[c + "KRW"]))
    monkeypatch.delenv("MARKET_COMMISSION_PCT_SMARTSTORE", raising=False)


@pytest.mark.parametrize("currency", ["USD", "JPY", "EUR"])
@pytest.mark.parametrize("target", [10, 22, 45])
def test_compare_matches_registration(currency, target):
    from src.order_webhook import app

    with app.test_client() as client:
        response = client.post("/seller/pricing/compare", json={
            "currency": currency, "buy_price": 125, "target_margin_pct": target,
            "marketplaces": ["coupang", "smartstore"],
        })
    known, unknown = response.get_json()["results"]
    raw = price.calc_sell_price(125, currency, "coupang", target, fx_rates=price.DEFAULT_FX_RATES)
    assert known["recommended_price"] == math.ceil(raw / 10) * 10
    assert known["actual_margin_pct"] == pytest.approx(target, abs=0.05)
    assert not unknown["fee_known"] and unknown["commission_pct"] is None


def test_market_median_cannot_undercut_floor():
    analysis = {"source_price": {"amount": 100, "currency": "USD"}}
    quote = listing_guard(analysis, "coupang", actual=[150000])
    assert quote.suggested_price == quote.minimum_margin_price > 150000
    assert quote.margin_actual_pct >= 15
    assert not quote.loss_warning
    listing_guard(analysis, "coupang", sell=quote.suggested_price)
    with pytest.raises(ValueError):
        listing_guard(analysis, "coupang", sell=145500)


@pytest.mark.parametrize("source,market", [({}, "coupang"), ({"amount": 100, "currency": "USD"}, "smartstore"),
                                             ({"amount": 100, "currency": "USD"}, "coupang")])
def test_invalid_edited_price_is_held_without_retry(monkeypatch, source, market):
    monkeypatch.setattr("src.seller_console.upload_dispatcher.UploadDispatcher",
                        lambda: pytest.fail("검증 전 전송 시도"))
    monkeypatch.setattr(publisher, "_enqueue_retry", lambda *args: pytest.fail("잘못된 가격 재시도"))
    result = publisher.publish_to_markets("job", {
        "analysis": {"source_price": source},
        "market_data": {market: {"price_krw": 1, "suggested_price_krw": 999999}},
    }, [market])
    assert result.failed_count == 1


def test_margin_defaults_come_from_server(monkeypatch):
    from src.order_webhook import app
    from flask import template_rendered
    monkeypatch.setenv("IMPORT_MARGIN_PCT", "31")
    contexts = {}
    def capture(sender, template, context, **extra):
        contexts[template.name] = context
    with template_rendered.connected_to(capture, app), app.test_client() as client:
        assert client.get("/seller/pricing").status_code == 200
        assert client.get("/seller/collect/history").status_code == 200
    assert contexts["pricing_console.html"]["default_target_margin"] == 31
    assert contexts["collect_history.html"]["default_margin_pct"] == 31
