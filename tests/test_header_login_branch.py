from __future__ import annotations

import os
import sys

import pytest
from bs4 import BeautifulSoup

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


@pytest.fixture()
def client():
    from src.order_webhook import app

    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


@pytest.mark.parametrize("path", ["/", "/seller/dashboard", "/seller/about", "/seller/orders/auto", "/not-found-phase146"])
def test_header_branch_logged_out_shows_guest_actions(client, path):
    resp = client.get(path, follow_redirects=True)
    html = resp.get_data(as_text=True)
    if path == "/not-found-phase146":
        assert resp.status_code == 404
    if path == "/":
        # v35: 랜딩은 공통 topnav 대신 자체 헤더(통합 로그인 + 무료 시작 CTA)
        assert 'href="/auth/login"' in html and "로그인" in html
        assert "/seller/start" in html
    elif path.startswith("/seller/"):
        header = html.split('<header class="console-topbar">', 1)[1].split("</header>", 1)[0]
        assert 'href="/auth/login"' in header and "로그인" in header
        assert "/auth/logout" not in html
    else:
        assert 'href="/auth/login">로그인</a>' in html
        assert "OAuth 로그인" not in html and "비상 진입" not in html
        home = BeautifulSoup(html, "html.parser").select_one(
            '[data-role="page-missing"] a.btn.btn-cta[href="/"]'
        )
        assert home is not None and home.get_text(strip=True) == "홈으로"


@pytest.mark.parametrize("path", ["/", "/seller/dashboard", "/seller/about", "/seller/orders/auto", "/not-found-phase146"])
def test_header_branch_logged_in_shows_user_menu(client, path):
    with client.session_transaction() as sess:
        sess["user_id"] = "u-phase146"
        sess["user_email"] = "seller@example.com"
        sess["user_role"] = "seller"

    resp = client.get(path, follow_redirects=True)
    html = resp.get_data(as_text=True)
    if path == "/not-found-phase146":
        assert resp.status_code == 404
    assert "OAuth 로그인" not in html
    assert "이메일 로그인" not in html
    assert "로그아웃" in html
