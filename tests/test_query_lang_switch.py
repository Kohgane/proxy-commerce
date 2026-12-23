"""tests/test_query_lang_switch.py — `?lang=en|ko`가 랜딩·콘솔에서 듣고, `/i18n/set`과 같은 쿠키로 남는다.

증상: `/?lang=en`이 영어로 안 바뀌었고, 영어 모드에서도 <html lang>·<title>·푸터가 한국어였다.
전부 테스트 클라이언트로 실제 응답을 본다(소스 문자열 안 읽음).
"""
from __future__ import annotations

import re

import pytest


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("ROOT_REDIRECT", "landing")
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    from src.order_webhook import app
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def _html(resp) -> str:
    assert resp.status_code == 200
    return resp.get_data(as_text=True)


def _lang_attr(html: str) -> str:
    return re.search(r'<html lang="([a-z]+)"', html).group(1)


def _title(html: str) -> str:
    return re.search(r"<title>(.*?)</title>", html, re.S).group(1).strip()


def _footer(html: str) -> str:
    """공통 푸터 조각(사업자 정보·약관 줄)만 — style 블록은 뺀다."""
    m = re.search(r'<div class="site-foot[^"]*" data-role="site-footer">(.*?)</div>', html, re.S)
    assert m, "공통 푸터가 안 그려짐"
    return m.group(1)


_HANGUL = re.compile(r"[가-힣]")


# ── 랜딩 ────────────────────────────────────────────────────────────────────
def test_landing_query_en_switches_and_sets_cookie(client):
    r = client.get("/?lang=en")
    html = _html(r)
    assert "Start free" in html and "무료로 시작" not in html
    assert any(c.startswith("kgp_lang=en") for c in r.headers.getlist("Set-Cookie"))


def test_landing_persists_on_next_request_then_ko_switches_back(client):
    client.get("/?lang=en")
    html = _html(client.get("/"))                      # 물음표 없이 다시 — 쿠키가 기억
    assert "Start free" in html and _lang_attr(html) == "en"
    back = client.get("/?lang=ko")
    html = _html(back)
    assert "무료로 시작" in html and _lang_attr(html) == "ko"
    assert any(c.startswith("kgp_lang=ko") for c in back.headers.getlist("Set-Cookie"))
    assert "무료로 시작" in _html(client.get("/"))


def test_landing_query_beats_cookie(client):
    client.get("/i18n/set?lang=en")
    assert _lang_attr(_html(client.get("/?lang=ko"))) == "ko"


def test_landing_english_html_lang_title_footer(client):
    html = _html(client.get("/?lang=en"))
    assert _lang_attr(html) == "en"
    title = _title(html)
    assert "From overseas sourcing to multi-market listing" in title
    assert not _HANGUL.search(title), title
    foot = _footer(html)
    assert "Privacy Policy" in foot and "Business registration no." in foot
    for ko in ("이용약관", "개인정보처리방침", "사업자등록번호", "상호", "문의"):
        assert ko not in foot, ko


def test_landing_default_stays_korean(client):
    r = client.get("/")
    html = _html(r)
    assert _lang_attr(html) == "ko"
    assert "해외 상품 수집부터 멀티마켓 등록까지" in _title(html)
    assert "사업자등록번호" in _footer(html)
    assert not any(c.startswith("kgp_lang=") for c in r.headers.getlist("Set-Cookie"))


def test_query_lang_hides_region_banner(client):
    html = _html(client.get("/?lang=en", headers={"Accept-Language": "en-US,en;q=0.9"}))
    assert "Choose your language" not in html


def test_unknown_lang_value_is_ignored(client):
    r = client.get("/?lang=fr")
    assert _lang_attr(_html(r)) == "ko"
    assert not any(c.startswith("kgp_lang=") for c in r.headers.getlist("Set-Cookie"))


# ── 콘솔 ────────────────────────────────────────────────────────────────────
def test_console_query_en_switches_persists_and_switches_back(client):
    r = client.get("/seller/dashboard?lang=en")
    html = _html(r)
    assert _lang_attr(html) == "en"
    assert any(c.startswith("kgp_lang=en") for c in r.headers.getlist("Set-Cookie"))
    assert _lang_attr(_html(client.get("/seller/dashboard"))) == "en"     # 다음 화면도 영어
    assert _lang_attr(_html(client.get("/"))) == "en"                     # 랜딩도 같은 쿠키
    assert _lang_attr(_html(client.get("/seller/dashboard?lang=ko"))) == "ko"
    assert _lang_attr(_html(client.get("/seller/dashboard"))) == "ko"


def test_console_english_title_and_footer(client):
    html = _html(client.get("/seller/dashboard?lang=en"))
    title = _title(html)
    assert title.startswith("Home (Dashboard)"), title
    assert not _HANGUL.search(title), title
    assert 'href="/privacy?lang=en"' in html and ">Privacy Policy</a>" in html and ">Terms</a>" in html
    foot = _footer(html)
    assert "Business registration no." in foot
    for ko in ("사업자등록번호", "상호", "대표"):
        assert ko not in foot, ko


def test_console_korean_title_and_footer_unchanged(client):
    html = _html(client.get("/seller/dashboard"))
    assert _title(html).startswith("대시보드")
    assert ">개인정보처리방침</a>" in html and ">이용약관</a>" in html
    assert "사업자등록번호" in _footer(html)


def test_public_page_query_lang_does_not_set_cookie(client):
    r = client.get("/privacy?lang=en")                  # 공개 문서는 그 화면만 영어(기존 동작) — 쿠키는 안 건드린다
    assert not any(c.startswith("kgp_lang=") for c in r.headers.getlist("Set-Cookie"))
