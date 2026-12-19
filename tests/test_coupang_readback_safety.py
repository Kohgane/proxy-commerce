"""Missing responses are neither a price precondition nor proof of success."""
from unittest.mock import Mock

import pytest
import requests

from src.services import cp_sale_fix as CP


class Up:
    def __init__(self, prices):
        self.prices, self.puts = iter(prices), []

    def _api_request(self, method, path, data=None):
        if method == "PUT":
            self.puts.append(path)
            return {"code": "SUCCESS"}
        value = next(self.prices)
        return {"error": "unavailable"} if value is None else {"data": {"salePrice": value}}


@pytest.mark.parametrize("value", [None, True, 0, -1, 10.5])
def test_missing_or_invalid_pre_read_never_sends(value):
    up = Up([value])
    assert CP._go_one(up, {"vid": "1", "sale": 1000, "fit": 1100})["ok"] is False
    assert up.puts == []


def test_missing_post_read_is_not_success():
    up = Up([1000, None])
    result = CP._go_one(up, {"vid": "1", "sale": 1000, "fit": 1100})
    assert result["ok"] is False and result["after"] is None
    assert "미확인" in result["raw"] and len(up.puts) == 1


@pytest.mark.parametrize("price,expected", [(1200, 1100), (None, 1100), (1100, None)])
def test_rollback_requires_unchanged_verified_price(price, expected):
    up = Up([price])
    result = CP._revert_one(up, {"vid": "1", "before": 1000, "after": expected})
    assert not result["ok"] and up.puts == []


def test_rollback_missing_readback_is_not_success():
    up = Up([1100, None])
    result = CP._revert_one(up, {"vid": "1", "before": 1000, "after": 1100})
    assert not result["ok"] and "미확인" in result["raw"] and len(up.puts) == 1


@pytest.mark.parametrize("via", ["direct", "relay"])
@pytest.mark.parametrize("failure", ["timeout", "429", "503"])
@pytest.mark.parametrize("market", ["coupang", "naver"])
@pytest.mark.parametrize("create", [False, True])
def test_one_attempt_reaches_both_transport_layers(monkeypatch, via, failure, market, create):
    from src.uploaders.coupang_uploader import CoupangUploader
    from src import market_relay as MR, market_throttle as MT
    if market == "coupang":
        up = object.__new__(CoupangUploader)
        up.account, up.vendor_id, up.access_key, up.secret_key = None, "fixture", "fixture", "fixture"
        monkeypatch.setattr(up, "_count_options", lambda *a: None)
    else:
        from src.uploaders.naver_uploader import NaverSmartStoreUploader
        up = object.__new__(NaverSmartStoreUploader)
        up.account, up.client_id, up.client_secret = None, "fixture", "fixture"
        monkeypatch.setattr(up, "_get_access_token", lambda: "fixture-token")
    monkeypatch.setattr(MR, "route_for", lambda *a: {"via": via})
    monkeypatch.setattr(MR, "assert_host_allowed", lambda *a: None)
    monkeypatch.setattr(MR, "relay_enabled", lambda *a: False)
    monkeypatch.setattr(MT, "_acquire", lambda *a: None)
    send = Mock()
    if failure == "timeout":
        send.side_effect = requests.Timeout("fixture-timeout")
    else:
        send.return_value = MR.RelayResponse(int(failure), "fixture-error")
    monkeypatch.setattr(MR, "_api_relay_send", send)
    monkeypatch.setattr(MR.requests, "request", send)
    sleep = Mock(side_effect=AssertionError("no retry/backoff allowed"))
    monkeypatch.setattr(MT.time, "sleep", sleep)
    if create:
        path = "/v2/products" if market == "naver" else "/v2/providers/seller_api/apis/api/v1/marketplace/seller-products"
        result = up._api_request("POST", path, data={})
        if via == "direct":
            assert send.call_args.kwargs["allow_redirects"] is False
        if failure != "429":
            assert result["reason_code"] == "registration_unknown"
    else:
        result = up._api_request("PUT", "/fixture", max_attempts=1)
    assert "error" in result
    assert send.call_count == 1
    sleep.assert_not_called()
