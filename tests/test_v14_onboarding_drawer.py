"""tests/test_v14_onboarding_drawer.py — v14 P0 가드: 모바일 드로어 닫기 + 온보딩 정직 자동체크."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

WIZ = Path("src/seller_console/templates/onboarding_wizard.html").read_text(encoding="utf-8")


def test_mobile_menu_navigates_without_a_blocking_drawer(client):
    # 휴대폰은 드로어를 열지 않고 더보기 페이지로 이동한다.
    css = Path("src/static/m_shell.css").read_text(encoding="utf-8")
    assert "body[data-mshell] #sidebarDrawer { display: none" in css
    html = client.get("/seller/dashboard").get_data(as_text=True)
    assert 'href="/seller/m?tab=more" data-tab="more"' in html
    assert "sidebar-overlay" not in html and "kgp-drawer-open" not in html
    more = client.get("/seller/m?tab=more").get_data(as_text=True)
    assert 'data-role="m-nav-tree"' in more and 'href="/seller/dashboard" data-tab="home"' in more


def test_onboarding_no_new_tab_inplace():
    # v14: 새 탭/새 창 금지 — window.open(_blank) 제거
    assert "window.open" not in WIZ
    assert "_blank" not in WIZ


def test_onboarding_no_fake_completion():
    # 링크 클릭만으로 완료 처리(markDone) 금지 — 실제 상태로만 자동 체크
    assert "markDone" not in WIZ
    assert "s.key === 'google' && LOGGED_IN" in WIZ   # 12-30: 로그인했으면 로그인 단계 자체가 없다(실제 상태로만)
    assert "autoDone: MARKETS > 0" in WIZ         # 마켓 연결 실제 완료 반영


def test_onboarding_intro_explains_market_connect():
    assert "‘마켓 연결’이란" in WIZ and "마켓 연동’이란" not in WIZ


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    from src.order_webhook import app
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def test_wizard_renders(client):
    html = client.get("/seller/start").get_data(as_text=True)
    assert "마켓 연결" in html and "/auth/google/start" in html
