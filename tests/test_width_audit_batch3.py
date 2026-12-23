"""tests/test_width_audit_batch3.py — 다섯 폭 점검 3차(12-24)에서 고친 것이 다시 풀리지 않게.

증상(전 화면 94개 × 320·390·768·1024·1440 실측):
- 제목·입력 이름·접이 줄·안내 상자가 낱말 안에서 꺾였다(「마켓 API 키 발급 가/이드」「0=제/한없음」「관/리자」) — 화면마다
  `keep-all`을 하나씩 붙여 왔고 뿌리 규칙이 없었다.
- 꾸밈 없는 `<summary>` 접이 줄이 19~24px(94곳), 폰 상단 첫 화면 표식이 26×26px.
- 손가락으로 쓰는 태블릿 폭(768·1024)에서 상단 검색 30px · 버튼 36px · 입력 31~38px.
- `/pricing?lang=en`·`/terms?lang=en` 윗줄 메뉴가 한글 그대로.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CSS = (ROOT / "src/static/app.css").read_text(encoding="utf-8")
MCSS = (ROOT / "src/static/m_shell.css").read_text(encoding="utf-8")


def _client(uid="wa3"):
    from src.order_webhook import app
    c = app.test_client()
    with c.session_transaction() as s:
        s.update(user_id=uid, user_email=f"{uid}@example.com", user_role="seller")
    return c


# ── 뿌리 규칙 ───────────────────────────────────────────────────────────────
def test_root_rule_keeps_words_whole_with_a_safety_valve():
    m = re.search(r"^h1, h2, h3, h4, h5, h6,[^{]*\{([^}]*)\}", CSS, re.M)
    assert m, "제목·입력 이름·접이 줄의 뿌리 규칙이 없다"
    sel, body = m.group(0).split("{")[0], m.group(1)
    for part in ("label", "legend", "summary", ".pc-status", ".h4"):
        assert part in sel, part
    assert "word-break: keep-all" in body
    assert "overflow-wrap: anywhere" in body          # 띄어쓰기 없는 긴 낱말이 칸 밖으로 나가지 않게


def test_bare_summary_row_rule_does_not_touch_designed_folds():
    m = re.search(r":where\(summary:not\(\[class\]\)[^)]*\)\s*\{([^}]*)\}", CSS)
    assert m and "min-height: var(--touch-min)" in m.group(1)
    assert "kgp-nav-sum" not in m.group(0) and "op-card-head" not in m.group(0)


def test_mobile_mark_grows_only_its_hit_area():
    assert re.search(r"\.kgp-mtop-mark \{ width: 26px; height: 26px;", MCSS)      # 보이는 그림은 그대로
    assert re.search(r"\.kgp-mtop-mark::after \{[^}]*width: var\(--touch-min, 44px\); height: var\(--touch-min, 44px\)", MCSS)


# ── 공개 페이지 윗줄 메뉴 언어 ──────────────────────────────────────────────
def _pub_nav(html: str) -> str:
    m = re.search(r'<nav class="pub-nav">(.*?)</nav>', html, re.S)
    assert m, "공개 페이지 윗줄 메뉴가 안 그려짐"
    return re.sub(r"<[^>]+>", " ", m.group(1))


@pytest.mark.parametrize("path", ["/pricing", "/terms"])
def test_public_nav_follows_query_lang(path):
    c = _client()
    en = _pub_nav(c.get(path + "?lang=en").get_data(as_text=True))
    for word in ("Plans", "Terms", "Privacy", "Contact", "Log in"):
        assert word in en, word
    assert not re.search(r"[가-힣]", en), en
    ko = _pub_nav(c.get(path).get_data(as_text=True))
    for word in ("플랜", "약관", "개인정보", "문의", "로그인"):
        assert word in ko, word


def test_public_nav_follows_language_cookie_and_keeps_english_links():
    c = _client()
    c.set_cookie("kgp_lang", "en")
    html = c.get("/pricing").get_data(as_text=True)
    assert "Plans" in _pub_nav(html)
    assert 'href="/privacy?lang=en"' in html and 'href="/contact?lang=en"' in html


def test_public_page_query_lang_still_sets_no_cookie():
    r = _client().get("/pricing?lang=en")
    assert not any(h.startswith("kgp_lang=") for h in r.headers.getlist("Set-Cookie"))


@pytest.mark.parametrize("path", ["/pricing", "/terms"])
def test_english_mode_survives_a_click_between_public_pages(path):
    # 언어는 주소(?lang=)로만 따라온다(쿠키를 심지 않는다) — 링크가 lang을 안 실으면 한 번 누르면 한글 메뉴로 돌아간다
    c = _client()
    html = c.get(path + "?lang=en").get_data(as_text=True)
    chrome = re.findall(r'<nav class="(?:pub-nav|site-foot-links)".*?</nav>', html, re.S)      # 윗줄 메뉴 + 푸터(본문 링크는 빼고)
    assert len(chrome) == 2
    for nav in chrome:
        for href in ("/pricing", "/terms", "/privacy", "/contact"):
            assert 'href="%s?lang=en"' % href in nav, href
            assert 'href="%s"' % href not in nav, href
    ko = c.get(path).get_data(as_text=True)
    assert 'href="/pricing"' in ko and 'href="/terms"' in ko and "?lang=en\"" not in ko.split("</nav>")[0].split('class="pub-nav"')[1]


def test_landing_top_nav_short_links_grow_only_their_hit_area():
    # 「요금」「문의」는 26px 폭 — 보이는 상자는 그대로 두고 누름 자리만 44px
    assert re.search(r"\.lpnav \.nav-links a::after,[^{]*\{[^}]*width: max\(100%, var\(--touch-min\)\)", CSS)
    assert re.search(r"\.lpnav \.nav-links a,[^{]*\{ position: relative; \}", CSS)


# ── 실브라우저 ──────────────────────────────────────────────────────────────
BROWSER = pytest.mark.skipif(not os.path.exists("/opt/pw-browsers/chromium") and not os.environ.get("KGP_REQUIRE_BROWSER"),
                             reason="브라우저 없음")

# 낱말 안에서 줄이 바뀐 자리 — 같은 텍스트 노드 안에서 앞 글자와 뒤 글자가 둘 다 글자인데 줄이 다르면 한 건.
_MIDWORD = """(sel) => { const out = []; const L = /[가-힣A-Za-z0-9]/;
  for (const e of document.querySelectorAll(sel)) { if (!e.checkVisibility()) continue;
    const tw = document.createTreeWalker(e, NodeFilter.SHOW_TEXT); let n; const rg = document.createRange();
    while ((n = tw.nextNode())) { const s = n.textContent; let prev = null, pc = '';
      for (let i = 0; i < s.length; i++) { const ch = s[i]; if (/\\s/.test(ch)) { prev = null; pc = ''; continue; }
        rg.setStart(n, i); rg.setEnd(n, i + 1); const r = rg.getClientRects()[0]; if (!r) continue;
        if (prev && r.top > prev.top + prev.height * 0.5 && L.test(pc) && L.test(ch)) out.push(s.slice(Math.max(0, i - 6), i) + '/' + s.slice(i, i + 4));
        prev = r; pc = ch; } } }
  return out; }"""


def _browser(path, client, act, width, touch=False):
    pytest.importorskip("playwright.sync_api")
    from urllib.parse import urlparse
    from playwright.sync_api import sync_playwright
    from tests._pw import launch_opts
    with sync_playwright() as p:
        b = p.chromium.launch(**launch_opts())
        kw = {"viewport": {"width": width, "height": 800}}
        if touch:
            kw.update(is_mobile=True, has_touch=True)
        pg = b.new_context(**kw).new_page()

        def handle(route):
            u = route.request.url
            if (urlparse(u).hostname or "") != "kgp.test":
                return route.fulfill(status=200, body=b"")
            r = client.open(u.split("kgp.test", 1)[-1], method=route.request.method)
            return route.fulfill(status=r.status_code, content_type=r.content_type or "text/plain", body=r.get_data())
        pg.route("**/*", handle)
        pg.goto("http://kgp.test" + path)
        try:
            return act(pg)
        finally:
            b.close()


@BROWSER
@pytest.mark.parametrize("path", ["/seller/markets/guide", "/seller/pricing/competitors", "/seller/keywords",
                                  "/seller/settings/shipping", "/seller/guide/business"])
def test_headings_labels_and_fold_rows_do_not_break_inside_a_word_at_320(path):
    hits, over = _browser(path, _client(), lambda pg: (
        pg.evaluate(_MIDWORD, ".console-content :is(h1, h2, h3, h4, h5, label, legend, summary, .pc-status)"),
        pg.evaluate("() => document.documentElement.scrollWidth - innerWidth")), 320, touch=True)
    assert hits == [], hits
    assert over <= 0                                    # 안전판: 낱말을 지키느라 가로로 넘치지 않는다


@BROWSER
def test_bare_fold_row_and_mobile_mark_are_44px_targets_at_390():
    c = _client()
    rows = _browser("/seller/settings/shipping", c, lambda pg: pg.eval_on_selector_all(
        ".console-content details > summary:not([class])",
        "els => els.filter(e => e.checkVisibility()).map(e => Math.round(e.getBoundingClientRect().height))"), 390, touch=True)
    assert rows and min(rows) >= 44, rows
    # 첫 화면 표식은 탭 뿌리 화면(뒤로 버튼이 없는 화면)에만 있다
    mark = _browser("/seller/dashboard", c, lambda pg: pg.evaluate("""() => { const e = document.querySelector('a.kgp-mtop-mark'), r = e.getBoundingClientRect();
        const cx = r.left + r.width / 2, cy = r.top + r.height / 2, at = (x, y) => document.elementFromPoint(x, y) === e;
        return { box: [Math.round(r.width), Math.round(r.height)], hit: at(cx - 21, cy) && at(cx + 21, cy) && at(cx, cy - 21) && at(cx, cy + 21) }; }"""), 390, touch=True)
    assert mark == {"box": [26, 26], "hit": True}, mark


@BROWSER
def test_touch_tablet_gets_44px_controls_and_mouse_desktop_keeps_its_density():
    js = """() => Object.fromEntries([['search', '#consoleGlobalSearch'], ['nav', '.console-sidebar .console-nav-link'], ['btn', '.console-content .btn']]
        .map(([k, s]) => [k, Math.min(...[...document.querySelectorAll(s)].filter(e => e.checkVisibility()).map(e => Math.round(e.getBoundingClientRect().height)))]))"""
    c = _client()
    touch = _browser("/seller/pricing", c, lambda pg: pg.evaluate(js), 1024, touch=True)
    mouse = _browser("/seller/pricing", c, lambda pg: pg.evaluate(js), 1024)
    assert min(touch.values()) >= 44, touch
    assert mouse["search"] < 44, mouse                  # 마우스로 쓰는 PC는 촘촘한 줄 그대로(일부러 둔 것)


@BROWSER
@pytest.mark.parametrize("path,width", [("/privacy", 320), ("/privacy", 390), ("/privacy", 480), ("/privacy?lang=en", 320), ("/privacy?lang=en", 480)])
def test_privacy_tables_keep_words_whole_on_phones(path, width):
    hits, over, first = _browser(path, _client(), lambda pg: (
        pg.evaluate(_MIDWORD, ".pub-main table :is(th, td)"),
        pg.evaluate("() => document.documentElement.scrollWidth - innerWidth"),
        pg.evaluate("() => { const t = document.querySelector('.pub-main table'), c = t.querySelector('td'); return Math.round(c.getBoundingClientRect().width) - Math.round(t.getBoundingClientRect().width); }")), width, touch=True)
    assert hits == [], hits
    assert over <= 0
    assert first == 0                                   # 첫 칸이 줄 전체를 쓴다


@BROWSER
@pytest.mark.parametrize("width", [1024, 1440])
def test_landing_top_nav_links_are_44px_hits(width):
    from src.order_webhook import app
    rows = _browser("/", app.test_client(), lambda pg: pg.evaluate("""() => [...document.querySelectorAll('.lpnav .nav-links a')].map(e => { const r = e.getBoundingClientRect();
        const cx = r.left + r.width / 2, cy = r.top + r.height / 2, at = (x, y) => document.elementFromPoint(x, y) === e;
        return [e.textContent.trim(), Math.round(r.width), at(cx - 21, cy) && at(cx + 21, cy) && at(cx, cy - 21) && at(cx, cy + 21)]; })"""), width)
    assert len(rows) == 5 and all(r[2] for r in rows), rows
    assert min(r[1] for r in rows) < 44, rows           # 보이는 상자는 안 키웠다
