"""옵션별 입력가 보존과 실제 채널 전송 직전 보류."""
from copy import deepcopy
from decimal import Decimal

import pytest

from src.channel_sync import coupang_uploader as cp, smartstore_uploader as ss
from src.channel_sync._channel_bridge import ChannelUploadError
from src.uploaders import naver_options


@pytest.fixture(params=[cp, ss], ids=["coupang", "smartstore"])
def channel(request, monkeypatch):
    mod = request.param
    sent = []
    monkeypatch.setattr(mod, "make_uploader", lambda: (object(), "") if mod is cp else object())
    monkeypatch.setattr(mod, "run_upload", lambda up, pd, **kw: sent.append(pd) or {"product_id": "1"})
    monkeypatch.setattr("src.price.sell_fx_rates", lambda: (
        {"USDKRW": Decimal(1350), "JPYKRW": Decimal(9)}, {"USD": {"source": "live"}, "JPY": {"source": "live"}}))
    monkeypatch.setenv("MARKET_COMMISSION_PCT_SMARTSTORE", "6")
    return mod, sent


def product():
    return {"currency": "USD", "price": 5, "sell_price_krw": 290000,
            "options": [{"name": "색상", "values": ["검정", "흰색"]}],
            "skus": [{"sku_id": "a", "spec": ["검정"], "price": 100, "sell_price_krw": 240000},
                     {"sku_id": "b", "spec": ["흰색"], "price": 100}]}


def test_manual_and_auto_do_not_overwrite_each_other(channel):
    mod, sent = channel
    pd = product()
    before = deepcopy(pd)
    mod.upload(pd)
    assert pd == before
    a, b = sent[0]["skus"]
    assert a["sell_price_krw"] == 240000 and "_auto_sell_price_krw" not in a
    assert b["sell_price_krw"] == b["_auto_sell_price_krw"] > 240000
    if mod is ss:
        plan = naver_options.plan(sent[0])
        combo = plan["option_info"]["optionCombinations"][0]
        assert plan["sale_price"] + combo["price"] == 240000


@pytest.mark.parametrize("bad", [{"price": None}, {"currency": "KRW"}, {"sell_price_krw": 175000},
                                 {"sell_price_krw": 200000}, {"sell_price_krw": 240001},
                                 {"sell_price_krw": "NaN"}, {"sell_price_krw": -1}, {"sell_price_krw": 0}])
def test_invalid_sku_never_uses_parent_price_or_cost(channel, bad):
    mod, sent = channel
    pd = product()
    pd["skus"][0].update(bad)
    with pytest.raises(ChannelUploadError) as exc:
        mod.upload(pd)
    assert exc.value.held and not sent


def test_editing_a_generated_price_makes_it_manual(channel):
    mod, sent = channel
    pd = cp.with_sku_prices(product())
    pd["skus"][1]["sell_price_krw"] = 260000
    mod.upload(pd)
    assert sent[0]["skus"][1]["sell_price_krw"] == 260000


def test_single_sku_uses_its_own_price(channel):
    mod, sent = channel
    pd = product()
    pd["skus"].pop()
    mod.upload(pd)
    if mod is ss:
        assert sent[0]["sell_price_krw"] == 240000
    else:
        assert sent[0]["skus"][0]["sell_price_krw"] == 240000


def test_auto_price_never_falls_back_to_parent_when_sku_cost_missing(channel):
    mod, sent = channel
    pd = product()
    del pd["skus"][0]["sell_price_krw"]
    del pd["skus"][1]["price"]
    with pytest.raises(ChannelUploadError) as exc:
        mod.upload(pd)
    assert exc.value.held and not sent


@pytest.mark.parametrize("channel", [ss], indirect=True)
def test_smartstore_auto_single_checks_representative_price(channel):
    mod, sent = channel
    pd = product()
    pd["skus"].pop(0)
    mod.upload(pd)
    assert sent[0]["sell_price_krw"] == 290000
    pd["sell_price_krw"] = 170000
    with pytest.raises(ChannelUploadError):
        mod.upload(pd)
    assert len(sent) == 1
