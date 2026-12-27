"""tests/test_social_login_v14.py — v14 소셜 로그인 4종(구글·네이버·카카오·애플) 가드."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


def test_apple_provider_honest_config(monkeypatch):
    for k in ("APPLE_CLIENT_ID", "APPLE_TEAM_ID", "APPLE_KEY_ID", "APPLE_PRIVATE_KEY", "APPLE_CLIENT_SECRET"):
        monkeypatch.delenv(k, raising=False)
    from src.auth.providers.apple import AppleProvider
    assert AppleProvider().is_configured is False        # 키 없으면 비활성(가짜 활성 금지)
    monkeypatch.setenv("APPLE_CLIENT_ID", "com.kohgane.web")
    monkeypatch.setenv("APPLE_TEAM_ID", "TEAM123")
    monkeypatch.setenv("APPLE_KEY_ID", "KEY123")
    monkeypatch.setenv("APPLE_PRIVATE_KEY", "-----BEGIN PRIVATE KEY-----\\nX\\n-----END PRIVATE KEY-----")
    assert AppleProvider().is_configured is True


def test_apple_authorize_url_form_post(monkeypatch):
    monkeypatch.setenv("APPLE_CLIENT_ID", "com.kohgane.web")
    from src.auth.providers.apple import AppleProvider
    url = AppleProvider().get_authorize_url("st", "https://x/auth/apple/callback")
    assert "appleid.apple.com/auth/authorize" in url
    assert "response_mode=form_post" in url


def test_apple_in_provider_registry():
    from src.auth.views import _get_provider, _OAUTH_PROVIDERS
    assert "apple" in _OAUTH_PROVIDERS
    assert _get_provider("apple") is not None


def test_login_page_has_four_social():
    html = Path("src/auth/templates/auth/login.html").read_text(encoding="utf-8")
    # 감독 11-23: 소셜 버튼은 login·signup 공용 매크로(auth/_auth_macros.html)로 옮겼다 — login이 그 매크로를 부른다
    assert "am.social_buttons(" in html
    html += Path("src/auth/templates/auth/_auth_macros.html").read_text(encoding="utf-8")
    assert "/auth/google/start" in html
    assert "/auth/naver/start" in html
    assert "/auth/kakao/start" in html
    assert "/auth/apple/start" in html
    assert "apple_status" in html


def test_onboarding_has_four_social():
    wiz = Path("src/seller_console/templates/onboarding_wizard.html").read_text(encoding="utf-8")
    for p in ("/auth/google/start", "/auth/naver/start", "/auth/kakao/start", "/auth/apple/start"):
        assert p in wiz


def test_callback_accepts_post_for_apple():
    # Apple form_post(POST) 대응 — 콜백 라우트가 POST 허용
    from src.order_webhook import app
    rules = [r for r in app.url_map.iter_rules() if "/auth/<provider>/callback" in str(r)]
    assert rules and "POST" in rules[0].methods


@pytest.fixture()
def apple_token(monkeypatch):
    import json
    import time
    from urllib.parse import parse_qs, urlsplit
    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa
    from src.auth.providers import apple as ap

    monkeypatch.setenv("APPLE_CLIENT_ID", "org.example.web")
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    client = jwt.PyJWKClient("https://appleid.apple.com/auth/keys")
    monkeypatch.setattr(client, "fetch_data", lambda: {"keys": [dict(jwk, kid="test", use="sig")]})
    monkeypatch.setattr(ap, "_apple_keys", lambda: client)
    url = ap.AppleProvider().get_authorize_url("st", "https://x/auth/apple/callback")
    nonce = parse_qs(urlsplit(url).query)["nonce"][0]
    now = int(time.time())

    def sign(*, kid="test", signing_key=key, omit=None, **changes):
        claims = dict(iss="https://appleid.apple.com", aud="org.example.web", exp=now+300, iat=now,
                      nonce=nonce, sub="001234.abc", email="u@privaterelay.appleid.com", email_verified="true")
        claims.update(changes)
        claims.pop(omit, None)
        return jwt.encode(claims, signing_key, algorithm="RS256", headers={"kid": kid})
    return sign


def test_apple_exchange_maps_id_token_even_with_opaque_access_token(monkeypatch, apple_token):
    """2.1(a) 회귀 — Apple은 불투명 access_token + id_token을 함께 준다. 사용자 정보는 id_token에서 읽어야 한다."""
    from src.auth.providers import apple as ap

    monkeypatch.setenv("APPLE_CLIENT_ID", "org.example.web")
    prov = ap.AppleProvider()
    monkeypatch.setattr(prov, "_build_client_secret", lambda: "secret")
    id_token = apple_token()

    class _R:
        def raise_for_status(self): pass
        def json(self):
            return {"access_token": "a1b2c3.0.rrrr.opaque", "id_token": id_token, "refresh_token": "r1"}

    monkeypatch.setattr(ap.requests, "post", lambda *a, **k: _R())
    tok = prov.exchange_code("code", "https://x/auth/apple/callback")
    assert tok["access_token"] == id_token
    assert tok["refresh_token"] == "r1"
    info = prov.get_user_info(tok["access_token"], state="st")
    assert info["provider_user_id"] == "001234.abc"
    assert info["email"] == "u@privaterelay.appleid.com"

    assert info["email_verified"] is True


@pytest.mark.parametrize("change", [
    {"iss": "https://other.example"}, {"aud": "another"}, {"exp": 1}, {"nonce": "other"},
    {"sub": " "}, {"kid": "missing"}, {"omit": "iat"}, {"omit": "exp"}, {"omit": "nonce"},
])
def test_apple_invalid_identity_stops_login(apple_token, change):
    from src.auth.providers.apple import AppleProvider
    assert "error" in AppleProvider().get_user_info(apple_token(**change), state="st")


def test_apple_signature_and_request_binding(apple_token, monkeypatch):
    from cryptography.hazmat.primitives.asymmetric import rsa
    from src.auth.providers import apple as ap
    provider = ap.AppleProvider()
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    assert "error" in provider.get_user_info(apple_token(signing_key=other), state="st")
    assert "error" in provider.get_user_info(apple_token(), state="another")
    assert provider.get_user_info(apple_token(omit="email_verified"), state="st")["email_verified"] is False

    def offline():
        raise RuntimeError("private-key-fetch-detail")
    monkeypatch.setattr(ap, "_apple_keys", offline)
    result = provider.get_user_info(apple_token(), state="st")
    assert "error" in result and "private-key-fetch-detail" not in str(result)


@pytest.mark.parametrize("valid", [True, False])
def test_apple_form_post_only_issues_app_code_for_matching_request(apple_token, monkeypatch, valid):
    from unittest.mock import MagicMock
    from src.auth.providers.apple import AppleProvider
    from src.order_webhook import app

    provider = AppleProvider()
    token = apple_token() if valid else apple_token(nonce="different-request")
    monkeypatch.setattr(provider, "exchange_code", lambda **kw: {"access_token": token})
    monkeypatch.setattr("src.auth.views._get_provider", lambda name: provider)
    monkeypatch.setattr("src.auth.views._resolve_user_role", lambda *a, **kw: "seller")
    store, issue = MagicMock(), MagicMock(return_value="one-time-code")
    monkeypatch.setattr("src.auth.user_store.get_store", lambda: store)
    monkeypatch.setattr("src.auth.app_login.issue", issue)
    with app.test_client() as client:
        with client.session_transaction() as session:
            session["oauth_state_apple"] = "st"
            session["oauth_app_apple"] = True
        result = client.post("/auth/apple/callback", data={"code": "test", "state": "st"})
        assert result.status_code == 302
        if valid:
            store.find_by_provider.assert_called_once_with("apple", "001234.abc")
            issue.assert_called_once()
            assert result.location.startswith("gogabridj://auth?code=one-time-code")
        else:
            store.find_by_provider.assert_not_called()
            issue.assert_not_called()
            assert "login" in result.location
