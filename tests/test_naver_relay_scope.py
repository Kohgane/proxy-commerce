"""보조 서비스에서 네이버 커머스에만 사용하는 릴레이. 외부 호출 없음."""
import base64

import pytest

from src import market_relay as relay

ENDPOINT = "https://192.0.2.9/mkt"
NAVER = "https://api.commerce.naver.com/external"


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    for name in ("MARKET_API_RELAY_URL", "MARKET_API_RELAY_KEY", "MARKET_RELAY_URL",
                 "MARKET_RELAY_TOKEN", "MARKET_RELAY_IP"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NAVER_API_RELAY_URL", ENDPOINT)
    monkeypatch.setenv("NAVER_API_RELAY_KEY", "test-only")
    monkeypatch.setattr(relay, "_RELAY_IP_CACHE", {"ip": None})
    monkeypatch.setattr(relay.requests, "request", lambda *a, **kw: pytest.fail("direct"))
    monkeypatch.setattr(relay.requests, "post", lambda *a, **kw: pytest.fail("unexpected relay"))


@pytest.mark.parametrize("market", ["naver", "smartstore", "naver_commerce", ""])
def test_token_and_read_share_naver_endpoint(monkeypatch, market):
    calls = []

    class Result:
        status_code = 200

        def json(self):
            return {"status": 200, "body_b64": base64.b64encode(b"{}").decode()}

    def post(url, **kw):
        assert url == ENDPOINT and kw["headers"]["X-KGP-Relay-Key"] == "test-only"
        assert not kw["allow_redirects"]
        assert "X-KGP-Relay-Key" not in kw["json"]["headers"]
        calls.append(kw["json"])
        return Result()

    monkeypatch.setattr(relay.requests, "post", post)
    for method, path in (("POST", "/v1/oauth2/token"), ("GET", "/v1/seller/channels")):
        result = relay.relay_request(method, NAVER + path, market=market, retries=0,
                                     data={"client_id": "demo"} if method == "POST" else None)
        assert result.status_code == 200
    assert [c["method"] for c in calls] == ["POST", "GET"]
    assert base64.b64decode(calls[0]["body_b64"]) == b"client_id=demo"
    assert relay.route_for(market, NAVER)["ip"] == "192.0.2.9"


def test_dedicated_ip_ignores_common_override_and_retries_dns(monkeypatch):
    monkeypatch.setenv("MARKET_RELAY_IP", "192.0.2.8")
    monkeypatch.setenv("NAVER_API_RELAY_URL", "https://relay.example/mkt")
    monkeypatch.setattr("socket.gethostbyname", lambda _: 1 / 0)
    assert relay.relay_outbound_ip("smartstore") == ""
    monkeypatch.setattr("socket.gethostbyname", lambda _: "192.0.2.9")
    assert relay.relay_outbound_ip("smartstore") == "192.0.2.9"
    assert relay.relay_outbound_ip("coupang") == "192.0.2.8"


def test_other_routes_and_shared_config(monkeypatch):
    assert not relay.api_relay_enabled()
    assert relay.route_for("coupang", "https://api-gateway.coupang.com/x")["via"] == "direct"
    assert relay.route_for("taobao", "https://h5api.m.taobao.com/x")["via"] == "direct"
    assert relay.relay_outbound_ip("smartstore") == "192.0.2.9"
    assert relay.relay_outbound_ip("coupang") == ""
    monkeypatch.setenv("MARKET_API_RELAY_URL", "https://192.0.2.8/mkt")
    assert relay.route_for("smartstore")["host"] == "192.0.2.8"
    assert relay.route_for("coupang")["host"] == "192.0.2.8"


@pytest.mark.parametrize("key,url", [("", ENDPOINT), ("key", ""), ("key", "http://192.0.2.9"),
                                     ("key", "https://user:demo@192.0.2.9")])
def test_partial_config_never_falls_back(monkeypatch, key, url):
    monkeypatch.setenv("NAVER_API_RELAY_KEY", key)
    monkeypatch.setenv("NAVER_API_RELAY_URL", url)
    monkeypatch.setenv("MARKET_RELAY_TOKEN", "legacy")
    with pytest.raises(relay.RelayRequired):
        relay.relay_request("GET", NAVER, market="smartstore")
    assert "확인" in relay.route_text("smartstore")


@pytest.mark.parametrize("target", ["https://api-gateway.coupang.com/x", "http://api.commerce.naver.com",
                                    "https://api.commerce.naver.com:444/x"])
def test_wrong_target_is_not_relayed(target):
    with pytest.raises(relay.RelayRequired):
        relay.relay_request("GET", target, market="smartstore")
