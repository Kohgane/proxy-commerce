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


@pytest.mark.parametrize("bad", [{"price": None}, {"sell_price_krw": 175000},
                                 {"sell_price_krw": 240001}, {"sell_price_krw": "NaN"}, None])
def test_prevalidation_matches_upload_hold(channel, monkeypatch, bad):
    from src.seller_console import upload_dispatcher as ud
    mod, sent = channel
    market = "coupang" if mod is cp else "smartstore"
    monkeypatch.setattr(ud, "smartstore_approved", lambda: True)
    monkeypatch.setattr("src.seller_console.market_cred_view.current_naver_account", lambda: "")
    monkeypatch.setattr("src.seller_console.smartstore_routing.price_hold", lambda pd: "")
    monkeypatch.setenv("NAVER_COMMERCE_CLIENT_ID", "test")
    monkeypatch.setenv("NAVER_COMMERCE_CLIENT_SECRET", "test")
    monkeypatch.setattr("src.seller_console.market_cred_view.coupang_api_state", lambda: {"missing": []})
    monkeypatch.setattr("src.seller_console.market_cred_view.coupang_shipping_state",
                        lambda account: {"missing": [], "source": ""})
    monkeypatch.setattr(ud.UploadDispatcher, "readiness_holds", staticmethod(lambda pd, m: []))
    pd = dict(product(), title="의자", _naver_option_plan={}, _naver_priced_skus=[])
    if bad is None:
        def unavailable(*args, **kwargs):
            raise RuntimeError("private error")
        # 전체 테스트 중 채널 모듈이 다시 로드돼도 사전검증이 실제로 참조하는 객체에 주입한다.
        from src.channel_sync import coupang_uploader as bridge
        monkeypatch.setattr(bridge, "checked_sku_prices", unavailable)
        result = ud.UploadDispatcher()._prevalidate_market(pd, market)
        assert result.hold and not result.ok and result.error_code == "sku_check_unavailable"
        assert "private error" not in result.message and not sent
        return
    pd["skus"][0].update(bad)
    result = ud.UploadDispatcher()._prevalidate_market(pd, market)
    assert result.hold and not result.ok and result.error_code == "sku_price_hold"
    assert result.fixes == ["price"] and not sent
    with pytest.raises(ChannelUploadError) as exc:
        mod.upload(pd)
    assert result.message == str(exc.value) and not sent


def test_preview_matches_final_option_prices_when_base_moves(monkeypatch):
    pd = product()
    pd["skus"][1]["sell_price_krw"] = 450000
    monkeypatch.setattr(naver_options, "pick_base", lambda prices: {
        "base": 300000, "how": "calc", "alt": 0, "alt_how": ""})
    plan = naver_options.plan(pd)
    combos = plan["option_info"]["optionCombinations"]
    assert [row["price"] for row in combos] == [-60000, 150000]
    assert naver_options.combo_price_lines(plan) == [
        "옵션 판매가 2개 · 240,000~450,000원", "검정 · 240,000원", "흰색 · 450,000원"]
    assert not naver_options.combo_price_lines({"mode": "hold"})
