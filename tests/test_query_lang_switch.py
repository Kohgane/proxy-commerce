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


# ── 검수에서 나온 것 ────────────────────────────────────────────────────────
def _cookie_set(resp, value: str) -> bool:
    return any(c.startswith("kgp_lang=" + value) for c in resp.headers.getlist("Set-Cookie"))


def _pill_href(html: str, lang: str) -> str:
    import html as _h
    m = re.search(r'<a href="(/i18n/set\?lang=%s&[^"]*)" class="kgp-sheet-lang-pill' % lang, html)
    assert m, "언어 토글이 안 그려짐"
    return _h.unescape(m.group(1))


@pytest.mark.parametrize("start,click", [("en", "ko"), ("ko", "en")])
def test_console_toggle_works_on_a_query_lang_url(client, start, click):
    """`?lang=`으로 연 화면에서 누른 토글 — 돌아간 화면도, 그다음 화면도 고른 언어."""
    html = _html(client.get("/seller/dashboard?lang=" + start))
    r = client.get(_pill_href(html, click))
    assert r.status_code == 302 and "lang=" not in r.headers["Location"], r.headers["Location"]
    back = client.get(r.headers["Location"])
    assert _lang_attr(_html(back)) == click
    assert not _cookie_set(back, start)
    assert _lang_attr(_html(client.get("/seller/dashboard"))) == click


def test_i18n_set_keeps_other_query_params_of_next(client):
    r = client.get("/i18n/set?lang=ko&next=/seller/orders%3Fstatus%3Dnew%26lang%3Den%26page%3D2")
    assert r.headers["Location"] == "/seller/orders?status=new&page=2"
    assert client.get("/i18n/set?lang=en&next=/seller/orders").headers["Location"] == "/seller/orders"


def test_root_with_session_carries_query_lang_to_console(monkeypatch):
    """기본 루트 설정(ROOT_REDIRECT 없음) + 로그인 — `/?lang=en`이 302에서 언어를 잃지 않는다."""
    monkeypatch.delenv("ROOT_REDIRECT", raising=False)
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    from src.order_webhook import app
    app.config["TESTING"] = True
    with app.test_client() as c:
        with c.session_transaction() as s:
            s["user_id"] = "u1"
        plain = c.get("/")
        assert plain.status_code == 302 and plain.headers["Location"] == "/seller/"
        r = c.get("/?lang=en", follow_redirects=True)
        html = _html(r)
        assert _lang_attr(html) == "en" and _title(html).startswith("Home (Dashboard)")
        assert _lang_attr(_html(c.get("/seller/dashboard"))) == "en"          # 쿠키로 남았다
        assert _lang_attr(_html(c.get("/?lang=ko", follow_redirects=True))) == "ko"
        assert _lang_attr(_html(c.get("/seller/dashboard"))) == "ko"


@pytest.mark.parametrize("path,ko,en", [
    ("/seller/pricing/history", "가격 변동 이력", "Price change history"),
    ("/seller/pricing/rules", "가격 규칙", "Price rules"),
    ("/seller/settings/ship-route", "발주 경로 기본값", "Default order route"),
    ("/seller/settings", "기본 등록 마켓", "Default markets"),
    ("/seller/markets/guide", "마켓 연결 가이드", "Market connection guide"),
    ("/seller/markets/connect", "마켓 연결", "Connect markets"),
    ("/seller/discovery/keywords", "찾을 키워드", "Keywords to search"),
    ("/seller/messaging", "고객 메시징 허브", "Customer messaging hub"),
])
def test_console_english_title_is_this_pages_own(client, path, ko, en):
    """하위 화면이 켜진 메뉴 이름을 빌려 다른 화면 제목이 되지 않는다."""
    assert _title(_html(client.get(path))).startswith(ko)
    assert _title(_html(client.get(path + "?lang=en"))).startswith(en + " |")


def test_console_english_titles_are_distinct_per_page(client):
    paths = ["/seller/pricing/history", "/seller/pricing/rules", "/seller/settings", "/seller/settings/naver-notice",
             "/seller/settings/ship-route", "/seller/markets/connect", "/seller/markets/guide",
             "/seller/keywords", "/seller/discovery/keywords", "/seller/sourcing", "/seller/guide/sources"]
    titles = [_title(_html(client.get(p + "?lang=en"))) for p in paths]
    assert len(set(titles)) == len(titles), titles


def test_korean_only_console_page_does_not_flip_the_cookie(client):
    """한국어로만 있는 화면은 `?lang=en`을 받아도 화면이 그대로 — 쿠키만 바꾸지 않는다.

    보기 = 아직 영어로 등록하지 않은 제 한국어 문서 둘(계정 삭제 · 북마클릿 시험 화면)과, 영어로 등록된 폰 홈의 **주문 칸**
    (그 칸만 아직 한국어다). 폰 홈 · 처음 안내는 영어로 등록돼 아래 시험으로 옮겨 갔다."""
    for path in ("/seller/me/delete?lang=en", "/seller/bookmarklet/testpage?lang=en", "/seller/m?tab=orders&lang=en"):
        r = client.get(path)
        assert r.status_code == 200, path
        assert _lang_attr(_html(r)) == "ko", path
        assert not _cookie_set(r, "en"), path
    assert _lang_attr(_html(client.get("/seller/dashboard"))) == "ko"


def test_registered_standalone_page_speaks_english_and_remembers_it(client):
    """제 문서를 통째로 그리는 화면도 영어로 등록되면 `?lang=en`에 `<html lang="en">`로 답하고 쿠키로 기억한다 — 한국어는 그대로."""
    for path in ("/seller/m", "/seller/m?tab=more", "/seller/start"):
        sep = "&" if "?" in path else "?"
        r = client.get(path + sep + "lang=en")
        assert _lang_attr(_html(r)) == "en", path
        assert _cookie_set(r, "en"), path
    assert _lang_attr(_html(client.get("/seller/m"))) == "en"            # 다음 화면도 쿠키대로
    r = client.get("/seller/m?lang=ko")
    assert _lang_attr(_html(r)) == "ko" and _cookie_set(r, "ko")
    for path in ("/seller/m", "/seller/start"):
        assert _lang_attr(_html(client.get(path))) == "ko", path


def test_footer_registration_number_is_one_unbreakable_piece(client):
    html = _html(client.get("/seller/dashboard?lang=en"))
    m = re.search(r'data-role="biz-reg-no">Business registration no\. <span class="site-foot-num">([^<]+)</span>', html)
    assert m and m.group(1).strip()
    assert re.search(r"\.site-foot-num\s*\{[^}]*white-space:\s*nowrap", html)


def test_query_lang_cookie_survives_gzip(client):
    """브라우저는 gzip을 받는다 — 압축된 응답에서도 `?lang=`이 쿠키로 남고, 한국어 전용 화면은 그대로."""
    r = client.get("/seller/dashboard?lang=en", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200 and r.headers.get("Content-Encoding") == "gzip"
    assert _cookie_set(r, "en")
    r = client.get("/seller/me/delete?lang=en", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200 and not _cookie_set(r, "en")
    r = client.get("/seller/m?lang=en", headers={"Accept-Encoding": "gzip"})          # 영어로 등록된 제 문서는 기억한다
    assert r.status_code == 200 and r.headers.get("Content-Encoding") == "gzip" and _cookie_set(r, "en")


# ── 돌아갈 주소는 우리 사이트 안으로만 ─────────────────────────────────────────

@pytest.mark.parametrize("route", ["/i18n/set?lang=en&next=", "/i18n/dismiss?next="])
@pytest.mark.parametrize("bad", ["//evil.example/x", "/%5Cevil.example", "https://evil.example"])
def test_next_never_leaves_the_site(client, route, bad):
    r = client.get(route + bad)
    assert r.status_code == 302
    assert r.headers["Location"] in ("/", "http://localhost/")
