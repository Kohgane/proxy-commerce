from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


class _DummyStore:
    def __init__(self):
        self.by_email = {}
        self.by_id = {}

    def find_by_email(self, email: str):
        return self.by_email.get((email or "").lower())

    def find_by_id(self, user_id: str):
        return self.by_id.get(user_id)

    def create(self, user):
        self.by_email[(user.email or "").lower()] = user
        self.by_id[user.user_id] = user
        return user

    def update(self, user):
        self.by_email[(user.email or "").lower()] = user
        self.by_id[user.user_id] = user

    def link_social(self, user_id: str, provider_data: dict):
        user = self.by_id.get(user_id)
        if user is not None:
            user.social_accounts.append(provider_data)


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("MAGIC_LINK_TOKENS_PATH", str(tmp_path / "magic-link.jsonl"))
    monkeypatch.setenv("BASE_URL", "https://kohganepercentiii.com")
    monkeypatch.setattr("src.auth.user_store.get_store", lambda: _DummyStore())
    from src.order_webhook import app

    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


@pytest.mark.parametrize("email", ["admin@example.com", "seller@example.com", " ADMIN@EXAMPLE.COM "])
@pytest.mark.parametrize("raises", [False, True])
def test_delivery_failure_never_discloses_login_token(client, monkeypatch, caplog, email, raises):
    monkeypatch.setenv("ADMIN_EMAILS", "admin@example.com")
    sent = {}

    def fail_delivery(**kwargs):
        sent.update(kwargs)
        if raises:
            # Provider errors can include the submitted message and bearer URL.
            raise RuntimeError(kwargs["text"])
        return False

    monkeypatch.setattr("src.messaging.resend_adapter.send_email", fail_delivery)

    resp = client.post("/auth/magic-link", data={"email": email})

    assert resp.status_code == 302
    assert "/auth/magic-link" in resp.headers["Location"]
    from urllib.parse import parse_qs, urlsplit

    token = parse_qs(urlsplit(sent["text"].split()[-1]).query)["token"][0]
    assert token not in resp.get_data(as_text=True)
    assert token not in str(resp.headers)
    assert token not in caplog.text
    with client.session_transaction() as sess:
        assert not sess.get("user_id")
        assert not sess.get("user_role")
        assert token not in str(dict(sess))


def test_resend_failure_normal_email_no_fallback(client, monkeypatch):
    monkeypatch.setenv("ADMIN_EMAILS", "admin@example.com")
    monkeypatch.setattr("src.messaging.resend_adapter.send_email", lambda **kwargs: False)

    resp = client.post("/auth/magic-link", data={"email": "seller@example.com"})

    assert resp.status_code in (301, 302)
    assert "/auth/magic-link" in resp.headers["Location"]


def test_fallback_screen_is_gone(client, monkeypatch):
    """감독 12-10 낮 1 — 화면 폴백(관리자 이메일이면 로그인 링크를 화면에 그리던 것)은 템플릿째 없앴다.

    발송이 실패하면 누구에게나 같은 응답(요청 화면으로 · 같은 안내)이 나간다 — 관리자 이메일인지 아닌지가 응답으로 드러나지 않는다."""
    from jinja2 import TemplateNotFound
    from src.order_webhook import app
    with pytest.raises(TemplateNotFound):
        app.jinja_env.get_template("auth/magic_link_fallback.html")
    monkeypatch.setenv("ADMIN_EMAILS", "admin@example.com")
    monkeypatch.setattr("src.messaging.resend_adapter.send_email", lambda **kwargs: False)
    a = client.post("/auth/magic-link", data={"email": "admin@example.com"})
    b = client.post("/auth/magic-link", data={"email": "seller@example.com"})
    assert (a.status_code, a.headers["Location"]) == (b.status_code, b.headers["Location"])
    assert a.get_data(as_text=True) == b.get_data(as_text=True)
