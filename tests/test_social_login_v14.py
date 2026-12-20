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


def test_apple_exchange_maps_id_token_even_with_opaque_access_token(monkeypatch):
    """2.1(a) 회귀 — Apple은 불투명 access_token + id_token을 함께 준다. 사용자 정보는 id_token에서 읽어야 한다."""
    import jwt
    from src.auth.providers import apple as ap

    monkeypatch.setenv("APPLE_CLIENT_ID", "org.example.web")
    prov = ap.AppleProvider()
    monkeypatch.setattr(prov, "_build_client_secret", lambda: "secret")
    id_token = jwt.encode({"sub": "001234.abc", "email": "u@privaterelay.appleid.com"}, "k", algorithm="HS256")

    class _R:
        def raise_for_status(self): pass
        def json(self):
            return {"access_token": "a1b2c3.0.rrrr.opaque", "id_token": id_token, "refresh_token": "r1"}

    monkeypatch.setattr(ap.requests, "post", lambda *a, **k: _R())
    tok = prov.exchange_code("code", "https://x/auth/apple/callback")
    assert tok["access_token"] == id_token
    assert tok["refresh_token"] == "r1"
    info = prov.get_user_info(tok["access_token"])
    assert info["provider_user_id"] == "001234.abc"
    assert info["email"] == "u@privaterelay.appleid.com"
