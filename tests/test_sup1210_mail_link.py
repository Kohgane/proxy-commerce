"""감독 12-10 아침 — 메일 링크가 아이폰에서 앱으로 넘어가 로그인 화면만 보이던 것.

AASA applinks 가 `/auth/*`·`/seller/*` 를 앱에 주는데 앱은 https 링크를 열지 않는다. 메일 링크는 앱이 가져가지 않는 `/mail/…` 로 보낸다.
"""
import json
import re
from pathlib import Path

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


def test_every_mailed_link_uses_the_mail_prefix():
    src = Path("src/auth/views.py").read_text(encoding="utf-8")
    links = re.findall(r"APP_BASE_URL'[^}]*\}(/[a-z\-/]+)\?token=", src)
    assert len(links) == 3 and all(x.startswith("/mail/") for x in links), links
