"""공개 「계정 삭제」 안내(/account-deletion) — 로그인 없이 열리고, 지우는 범위가 콘솔 삭제 화면과 같다."""
from __future__ import annotations

import pytest


@pytest.fixture()
def client(monkeypatch):
    import src.seller_console.views as V
    monkeypatch.setattr(V, "_AUTH_ENABLED", True, raising=False)
    from src.order_webhook import app
    app.config["TESTING"] = True
    return app.test_client()


def test_open_without_login_and_same_scope_as_the_console(client):
    from src.services import account_delete as AD
    r = client.get("/account-deletion")
    h = r.get_data(as_text=True)
    assert r.status_code == 200
    assert "고가브릿지 계정 삭제" in h and 'href="/seller/me/delete"' in h
    for s in AD.SCOPE_DELETE + AD.SCOPE_KEEP:
        assert s in h
    assert AD.CONFIRM_WORD in h and "noindex" not in h


def test_english_page_covers_every_scope_line(client):
    from src.services import account_delete as AD
    h = client.get("/account-deletion?lang=en").get_data(as_text=True)
    assert "Delete your gogabridj account" in h and "within 7 days" in h
    body = h.split("What is deleted", 1)[1]
    gone, kept = body.split("What is kept", 1)
    assert gone.count("<li>") == len(AD.SCOPE_DELETE)
    assert kept.split("<h2>", 1)[0].count("<li>") == len(AD.SCOPE_KEEP)


def test_same_page_inside_the_app(client):
    a = client.get("/account-deletion", headers={"User-Agent": "Mozilla/5.0 (iPhone) GogabridjApp/1.2"})
    assert a.status_code == 200 and "지워지는 것" in a.get_data(as_text=True)


@pytest.mark.parametrize("path,link", [("/privacy", "/account-deletion"), ("/privacy?lang=en", "/account-deletion?lang=en")])
def test_privacy_policy_links_to_it(client, path, link):
    assert f'href="{link}"' in client.get(path).get_data(as_text=True)
