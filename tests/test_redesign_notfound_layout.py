"""tests/test_redesign_notfound_layout.py — 없는 주소(404) 화면 개편과 상품 수집 제목 크기(2026-12-23)의 계약.

404: 한지 위 가는 다리 한 줄(인라인 SVG · currentColor) → 큰 세리프 제목 → 주황 「홈으로」 하나 → 조용한 「도움말 보기」.
로그인한 사람이 바깥 주소에서 길을 잃으면 「콘솔로 돌아가기」가 함께 나온다. /seller/ 아래는 콘솔 틀 안에 같은 덩어리를 그린다.
없는 주소의 상태 코드는 언제나 404다. 주소는 있는데 여는 방법이 다른 경우(405)도 같은 화면을 쓰되 번호와 문장을 맞춘다.

상품 수집: 화면 제목이 주문 · 마켓 · 정산과 같은 크기 문법(`.ch-head .h4`)을 그대로 받는다 — 이 화면에서만 줄이지 않는다.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

TPL = Path("src/templates/errors/404.html")
CSS = Path("src/static/app.css")
MARK = "없는 주소(404) —"


def _body() -> str:
    return re.sub(r"\{#.*?#\}|<!--.*?-->", "", TPL.read_text(encoding="utf-8"), flags=re.S)


def _css() -> str:
    return CSS.read_text(encoding="utf-8")


def _block() -> str:
    css = _css()
    assert css.count(MARK) == 1, "404 CSS 구획 표식이 하나가 아니다"
    return re.sub(r"/\*.*?\*/", "", "/*" + css.split(MARK, 1)[1], flags=re.S)


def _client(monkeypatch, **sess):
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    from src.order_webhook import app
    c = app.test_client()
    with c.session_transaction() as s:
        s.update(sess)
    return c


def _panel(html: str) -> str:
    return html.split('data-role="page-missing">', 1)[1].split("</section>", 1)[0]


def test_every_new_class_has_a_rule():
    used = {t for attr in re.findall(r'class="([^"]*)"', TPL.read_text(encoding="utf-8"))
            for t in re.sub(r"\{%.*?%\}|\{\{.*?\}\}", " ", attr).split() if t.startswith("nf-")}
    assert "nf-shell" in TPL.read_text(encoding="utf-8")
    used.add("nf-shell")
    defined = set(re.findall(r"\.(nf-[\w-]+)", _block()))
    assert len(used) >= 15
    assert not used - defined, f"규칙 없는 이름: {sorted(used - defined)}"


def test_new_block_keeps_the_css_contract():
    block = _block()
    for banned in ("border-radius: 50%", "clip-path", "polygon(", "tabular-nums", "position: fixed", "gradient(", "box-shadow: 0"):
        assert banned not in block, f"금지 선언: {banned}"
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", block), "색을 토큰이 아니라 값으로 적었다"
    assert "var(--line)" not in block and "!important" not in block
    outside = block.split("@media (prefers-reduced-motion: no-preference)")[0]
    assert "transition" not in outside, "움직임 줄이기 설정 밖에 전환이 있다"
    assert ".nf-bar-act:focus-visible, .nf-link:focus-visible { outline: 2px solid var(--teal);" in block
    assert ".nf-page .nf-home:focus-visible { outline: 2px solid var(--teal);" in block


def test_title_is_the_brand_serif_at_page_title_size():
    b = _body()
    assert b.count("<h1") == 1
    assert re.search(r'<div class="ch-head">\s*<p class="nf-code">\{\{ \'405\' if wrong_way else \'404\' \}\}</p>\s*<h1 class="h4 mb-0 fw-bold nf-title" id="nfTitle">', b)
    assert "tx('이 주소는 바로 열 수 없어요') if wrong_way else tx('찾으시는 페이지가 없어요')" in b
    # 크기 · 서체는 주문 · 마켓 · 정산과 같은 한 줄에서 받는다(폰 크기, 콘솔 틀 안의 되찾기 규칙 포함) — 여기서 다시 정하지 않는다.
    css = _css()
    assert ".ch-head .h4 { font-family: var(--font-display); font-weight: 700; font-size: var(--display-size);" in css
    assert ".console-content .ch-head h1.h4 { font-size: var(--h1-size) !important; }" in css
    block = _block()
    assert not re.search(r"\.nf-title \{[^}]*font-size", block)
    assert ".nf-page .nf-title { margin: 0; line-height: var(--display-lh); word-break: keep-all; overflow-wrap: anywhere; }" in block
    assert "style=" not in b and "op-empty" not in b and "navbar" not in b


def test_bridge_is_a_hairline_svg_drawn_in_the_current_colour():
    b = _body()
    svg = b[b.index("<svg"):b.index("</svg>")]
    assert 'class="nf-bridge-svg"' in svg and 'aria-hidden="true"' in svg and 'focusable="false"' in svg
    assert "stroke=" not in svg and "fill=\"#" not in svg and "style=" not in svg, "색 · 굵기는 CSS 토큰에서 받는다"
    assert 'class="nf-bridge-deck"' in svg and 'class="nf-bridge-gap"' in svg
    block = _block()
    assert ".nf-bridge { color: var(--gold);" in block
    assert "stroke: currentColor; stroke-width: 1; vector-effect: non-scaling-stroke;" in block
    assert ".nf-bridge-svg .nf-bridge-gap { stroke-dasharray:" in block
    # 그림은 길 찾기 덩어리 밖에 있다 — 화면 낭독기와 「링크 둘」 계약에 끼어들지 않는다.
    assert b.index("</section>") < b.index('<div class="nf-bridge" aria-hidden="true">')


def test_one_orange_action_and_quiet_links():
    b = _body()
    assert b.count("btn-cta") == 1 and b.count("btn ") == 1, "채운 버튼은 「홈으로」 하나"
    assert """class="btn btn-cta nf-home"><i class="bi bi-house" aria-hidden="true"></i> {{ tx('홈으로') }}</a>""" in b
    assert '''<a href="{{ '/seller/guide/business' if console_open else '/seller/start' }}" class="nf-link"><i class="bi bi-question-circle" aria-hidden="true"></i> {{ tx('도움말 보기') }}</a>''' in b
    block = _block()
    assert "min-height: 52px" in block and "background: var(--orange); border-color: var(--orange); color: var(--on-accent); box-shadow: none;" in block
    assert ".nf-link { display: inline-flex; align-items: center; gap: var(--space-2); min-height: var(--touch-min); color: var(--teal-strong);" in block
    assert ".nf-bar-act { display: inline-flex; align-items: center; min-height: var(--touch-min);" in block


@pytest.mark.parametrize("path", ["/no-such-page-nf", "/seller/no-such-page-nf"])
def test_status_stays_404_and_signed_out_sees_two_ways_out(monkeypatch, path):
    r = _client(monkeypatch).get(path)
    assert r.status_code == 404
    html = r.get_data(as_text=True)
    panel = _panel(html)
    seller = path.startswith("/seller/")
    assert panel.count("<a ") == 2 and "콘솔로 돌아가기" not in panel
    assert f'<a href="{"/seller/dashboard" if seller else "/"}" class="btn btn-cta nf-home">' in panel
    assert 'href="/seller/guide/business"' in panel
    assert ('data-role="nav-tree"' in html) == seller, "콘솔 주소는 콘솔 틀 안에 그린다"
    assert 'class="nf-bridge-svg"' in html
    assert '<p class="nf-code">404</p>' in panel and "찾으시는 페이지가 없어요</h1>" in panel
    if not seller:
        assert '<a class="nf-bar-act" href="/auth/login">로그인</a>' in html
        assert "navbar-dark" not in html and "셀러 콘솔" not in html


def test_signed_in_outside_the_console_gets_a_way_back(monkeypatch):
    r = _client(monkeypatch, user_id="u-nf", user_email="seller@example.com", user_role="seller").get("/no-such-page-nf")
    assert r.status_code == 404
    html = r.get_data(as_text=True)
    panel = _panel(html)
    assert panel.count("<a ") == 3
    assert '<a href="/seller/dashboard" class="nf-link">콘솔로 돌아가기</a>' in panel
    assert '<a href="/" class="btn btn-cta nf-home">' in panel
    assert '<form method="post" action="/auth/logout" class="nf-bar-form"><button type="submit" class="nf-bar-act">로그아웃</button></form>' in html
    assert 'href="/auth/login"' not in html
    # 옛 어두운 상단 줄(영문 이름 · 메뉴 버튼)은 이 화면에 다시 나오지 않는다.
    assert "navbar-dark" not in html and "gogabridj</small>" not in html


def test_signed_in_inside_the_console_home_is_the_console(monkeypatch):
    r = _client(monkeypatch, user_id="u-nf", user_email="seller@example.com", user_role="seller").get("/seller/no-such-page-nf")
    assert r.status_code == 404
    html = r.get_data(as_text=True)
    panel = _panel(html)
    assert 'data-role="nav-tree"' in html
    assert panel.count("<a ") == 2 and '<a href="/seller/dashboard" class="btn btn-cta nf-home">' in panel
    assert "콘솔로 돌아가기" not in panel


def test_api_paths_still_answer_json(monkeypatch):
    r = _client(monkeypatch).get("/api/no-such-nf", headers={"Accept": "application/json"})
    assert r.status_code == 404 and r.get_json()["error"] == "not_found"


def test_manual_collect_title_uses_the_shared_page_title_size():
    css = _css()
    tpl = Path("src/seller_console/templates/manual_collect.html").read_text(encoding="utf-8")
    assert '<div class="ch-head mc-head">' in tpl
    assert """<h1 class="h4 mb-0 fw-bold">{{ tx('해외 상품, 한 번에 담기') }}</h1>""" in tpl
    # 주문 · 마켓 · 정산과 같은 한 줄(`.ch-head .h4` = --display-size)을 받고, 이 화면만의 축소 규칙은 없다.
    assert ".ch-head .h4 { font-family: var(--font-display); font-weight: 700; font-size: var(--display-size);" in css
    assert not re.search(r"\.mc-page \.ch-head \.h4 \{[^}]*font-size", css)
    assert ".mc-page .ch-head .h4 { word-break: keep-all; overflow-wrap: anywhere; }" in css
    for other in ("orders.html", "markets.html", "settlement.html"):
        t = Path("src/seller_console/templates", other).read_text(encoding="utf-8")
        assert '<div class="ch-head">' in t and '<h1 class="h4 mb-0 fw-bold">' in t
    # 폰에서는 다른 화면과 같이 --h1-size로 내려온다.
    assert ".console-content .ch-head h1.h4 { font-size: var(--h1-size) !important; }" in css


# ── 검수 반영(2026-12-23) ─────────────────────────────────────────────

_NAV = {"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "empty", "Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}


def test_navigation_replayed_by_the_console_worker_still_gets_the_page(monkeypatch):
    """콘솔 서비스 워커는 내비게이션을 fetch(event.request)로 다시 보낸다 — mode는 navigate 그대로, dest만 empty.
    이걸 부분 요청으로 읽어 콘솔을 한 번 연 사람에게 JSON 원문을 보여 줬다(실측)."""
    c = _client(monkeypatch, user_id="u-nf", user_email="seller@example.com", user_role="seller")
    r = c.get("/seller/no-such-page-nf", headers=_NAV)
    assert r.status_code == 404 and r.mimetype == "text/html"
    html = r.get_data(as_text=True)
    assert 'data-role="page-missing"' in html and 'data-role="nav-tree"' in html
    sw = Path("src/seller_console/static/sw.js").read_text(encoding="utf-8")
    assert "event.request.mode === 'navigate'" in sw and "fetch(event.request)" in sw


@pytest.mark.parametrize("mode", ["cors", "same-origin"])
def test_partial_requests_still_get_json(monkeypatch, mode):
    c = _client(monkeypatch)
    r = c.get("/seller/no-such-page-nf", headers={"Sec-Fetch-Mode": mode, "Sec-Fetch-Dest": "empty"})
    assert r.status_code == 404 and r.get_json() == {"ok": False, "error": "not_found", "path": "/seller/no-such-page-nf"}
    r = c.get("/api/no-such-nf", headers=_NAV)
    assert r.status_code == 404 and r.get_json()["error"] == "not_found", "API 주소는 어떤 머리말이 와도 JSON"


def _auth_client(monkeypatch, **sess):
    """로그인을 요구하는 운영 기본값. 콘솔 모듈은 이 값을 불러올 때 한 번 읽으므로 속성으로도 맞춘다."""
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "1")
    import src.seller_console.views as views
    monkeypatch.setattr(views, "_AUTH_ENABLED", True)
    from src.order_webhook import app
    c = app.test_client()
    with c.session_transaction() as s:
        s.update(sess)
    return c


@pytest.mark.parametrize("path", ["/no-such-page-nf", "/seller/no-such-page-nf"])
def test_signed_out_visitor_is_never_sent_to_a_login_wall(monkeypatch, path):
    """「도움말 보기」와 /seller/ 아래의 「홈으로」가 로그인 화면으로 튕겼다(실측) — 도움말도 홈도 보여 주지 못했다."""
    c = _auth_client(monkeypatch)
    r = c.get(path)
    assert r.status_code == 404
    panel = _panel(r.get_data(as_text=True))
    hrefs = re.findall(r'<a href="([^"]+)"', panel)
    assert hrefs == ["/", "/seller/start"] and "콘솔로 돌아가기" not in panel
    for href in hrefs:
        got = c.get(href)
        assert got.status_code == 200, f"{href} → {got.status_code} {got.headers.get('Location', '')}"


def test_signed_in_seller_keeps_the_console_targets_with_auth_on(monkeypatch):
    c = _auth_client(monkeypatch, user_id="u-nf", user_email="seller@example.com", user_role="seller")
    panel = _panel(c.get("/seller/no-such-page-nf").get_data(as_text=True))
    assert re.findall(r'<a href="([^"]+)"', panel) == ["/seller/dashboard", "/seller/guide/business"]
    panel = _panel(c.get("/no-such-page-nf").get_data(as_text=True))
    assert re.findall(r'<a href="([^"]+)"', panel) == ["/", "/seller/guide/business", "/seller/dashboard"]
    for href in ("/seller/dashboard", "/seller/guide/business"):
        assert "/auth/login" not in (c.get(href).headers.get("Location") or ""), href


def test_wrong_method_page_says_405_not_missing(monkeypatch):
    """주소는 있는데 여는 방법이 다른 경우 — 「404 · 페이지가 없어요」라고 말하면 거짓이다."""
    c = _client(monkeypatch, user_id="u-nf", user_email="seller@example.com", user_role="seller")
    r = c.get("/seller/collect/preview")
    assert r.status_code == 405
    panel = _panel(r.get_data(as_text=True))
    assert '<p class="nf-code">405</p>' in panel and "이 주소는 바로 열 수 없어요</h1>" in panel
    assert "404" not in panel and "찾으시는 페이지가 없어요" not in panel and "잘못 입력" not in panel
    assert panel.count("btn-cta") == 1
