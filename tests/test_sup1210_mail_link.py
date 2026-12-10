"""감독 12-10 아침 — 메일 링크가 아이폰에서 앱으로 넘어가 로그인 화면만 보이던 것.

AASA applinks 가 `/auth/*`·`/seller/*` 를 앱에 주는데 앱은 https 링크를 열지 않는다. 메일 링크는 앱이 가져가지 않는 `/mail/…` 로 보낸다.
"""
import json

import pytest


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    from src.order_webhook import app
    return app.test_client()


def test_mail_reset_path_serves_the_reset_form(client):
    r = client.get("/mail/reset?token=abc")
    h = r.get_data(as_text=True)
    assert r.status_code == 200
    assert 'action="/auth/reset"' in h and 'name="token"' in h and 'value="abc"' in h and 'name="password"' in h


def test_mail_verify_path_is_routed_to_the_verify_handler(client):
    from src.order_webhook import app
    rules = {r.rule: r.endpoint for r in app.url_map.iter_rules()}
    assert rules.get("/mail/verify-email") == "auth_mail_verify_email" and rules.get("/mail/reset") == "auth_mail_reset"
    assert client.get("/mail/verify-email?token=nope").status_code == client.get("/auth/verify-email?token=nope").status_code


def test_mail_paths_are_not_claimed_by_the_ios_app(client, monkeypatch):
    monkeypatch.setenv("IOS_APP_ID", "J6TH5PRA9L.org.kohgane.gogabridj")
    j = json.loads(client.get("/.well-known/apple-app-site-association").get_data(as_text=True))
    paths = [p for d in (j.get("applinks") or {}).get("details") or [] for p in d.get("paths") or []]
    assert paths and not any(p.startswith("/mail") or p in ("*", "/*") for p in paths)


def test_magic_login_mail_link_uses_the_mail_path_and_the_same_handler(client, monkeypatch, tmp_path):
    """감독 12-10 아침 2 — 알림 전수에서 남은 하나: 메일 링크 로그인 메일이 `https://…/auth/magic-link/verify?…`였다."""
    from urllib.parse import parse_qs, urlparse
    from src.auth import magic_link as ML
    from src.order_webhook import app
    monkeypatch.setenv("MAGIC_LINK_TOKENS_PATH", str(tmp_path / "tokens.json"))
    link = ML.issue_magic_link("someone@shop.example", next_url="/seller/m")
    u = urlparse(link)
    assert u.path == "/mail/login" and set(parse_qs(u.query)) == {"token", "email", "next"}
    rules = {r.rule: r.endpoint for r in app.url_map.iter_rules()}
    assert rules.get("/mail/login") == "magic_link_mail_login" and "/auth/magic-link/verify" in rules      # 옛 주소도 살아 있다
    # 틀린 토큰은 두 주소가 똑같이 돌려보낸다(같은 함수)
    a = client.get("/mail/login?token=bad&email=someone@shop.example")
    b = client.get("/auth/magic-link/verify?token=bad&email=someone@shop.example")
    assert a.status_code == b.status_code == 302 and a.headers["Location"] == b.headers["Location"]


def test_magic_login_mail_link_logs_in_once(client, monkeypatch, tmp_path):
    from urllib.parse import urlparse
    from src.auth import magic_link as ML
    monkeypatch.setenv("MAGIC_LINK_TOKENS_PATH", str(tmp_path / "tokens.json"))
    link = ML.issue_magic_link("someone@shop.example", next_url="/seller/m")
    path = urlparse(link).path + "?" + urlparse(link).query
    first = client.get(path)
    assert first.status_code == 302 and first.headers["Location"].endswith("/seller/m")
    with client.session_transaction() as s:
        assert s.get("user_id")
    again = client.get(path)                                       # 1회용 — 두 번째는 요청 화면으로
    assert again.status_code == 302 and "/auth/magic-link" in again.headers["Location"]
