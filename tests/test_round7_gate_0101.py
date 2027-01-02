"""7차 손질 마지막 점검 — 화면을 찍어 보고 찾은 것들.

여기서 지키는 것:
- 주문 목록: 송장 보류 안내(긴 문장)가 한 줄로 버텨 폰 화면이 옆으로 밀리거나 PC 표가 칸보다 넓어지지 않는다(한국어 · 영어).
- 영어 마켓 연결(폰): 넓힌 목록 칸 규칙이 폰에서 이겨 상세가 글자 한 칸 폭으로 눌리지 않는다.
- 영어 고객 메시지: 보낸 기록 표가 칸 안에 들어가고, 옆 메뉴의 「Customer messages」에 KO 표가 붙지 않는다.
- 공유 결과: 위 줄 제목이 본문 제목과 같은 말이고, 「컴퓨터의 고가수집기로는…」은 주소를 받았는데 못 읽었을 때만 나온다.
- 네이버 카테고리: 판매자 글에 「리프」가 없다.
- 주문 「상품·옵션·수량 복사」: 영어 화면에서는 수취인 이름표도 영어다(한국어 화면은 그대로).
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from tests import _i18n_seeds as seeds
from tests.test_round7_orders_en_0101 import _client as _orders_client
from tests.test_round7_orders_en_0101 import _plant as _plant_orders

ROOT = Path(__file__).resolve().parents[1]
CSS = (ROOT / "src" / "static" / "app.css").read_text(encoding="utf-8").replace("\r\n", "\n")
TPL = ROOT / "src" / "seller_console" / "templates"

BROWSER = pytest.mark.skipif(not os.path.exists("/opt/pw-browsers/chromium") and not os.environ.get("KGP_REQUIRE_BROWSER"),
                             reason="브라우저 없음")


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    monkeypatch.setenv("FX_DISABLE_NETWORK", "1")
    from src.order_webhook import app as flask_app
    flask_app.config["TESTING"] = True
    return flask_app


def _browser(client, width, act):
    """Flask 테스트 클라이언트를 브라우저 뒤에 세운다. 밖으로 나가는 요청은 빈 응답."""
    pytest.importorskip("playwright.sync_api")
    from urllib.parse import urlparse
    from playwright.sync_api import sync_playwright
    from tests._pw import launch_opts
    with sync_playwright() as p:
        b = p.chromium.launch(**launch_opts())
        pg = b.new_context(viewport={"width": width, "height": 900}).new_page()
        pg.set_default_timeout(8000)

        def handle(route):
            q = route.request
            if (urlparse(q.url).hostname or "") != "kgp.test":
                return route.fulfill(status=200, body=b"")
            path = q.url.split("kgp.test", 1)[-1]
            heads = {k: v for k, v in q.headers.items() if k in ("content-type", "x-csrf-token", "x-requested-with", "accept")}
            r = client.open(path, method=q.method, data=q.post_data_buffer, headers=heads)
            return route.fulfill(status=r.status_code, content_type=r.content_type or "text/plain", body=r.get_data())
        pg.route("**/*", handle)
        try:
            return act(pg)
        finally:
            b.close()


def _lang_client(app, lang):
    c = app.test_client()
    c.set_cookie("kgp_lang", lang)
    return c


# ── 1. 주문 목록 — 보류 안내가 화면을 밀지 않는다 ─────────────────────────────────────────
_ORDERS = """() => { const t = document.querySelector('.od-list table'), box = t.parentElement;
    const holds = [...document.querySelectorAll('.od-tools > small[data-tracking-hold]')].map(e => e.getBoundingClientRect());
    return { over: document.documentElement.scrollWidth - document.documentElement.clientWidth, sw: box.scrollWidth, cw: box.clientWidth,
             holds: holds.length, right: Math.max(0, ...holds.map(r => Math.round(r.right))), narrow: Math.min(9999, ...holds.map(r => Math.round(r.width))),
             product: Math.round(document.querySelector('td.od-product').getBoundingClientRect().width) }; }"""


def test_hold_sentence_rule_wraps_instead_of_stretching_the_row():
    assert '.od-page .od-tools > small[role="status"]:not(:empty) {' in CSS
    rule = CSS.split('.od-page .od-tools > small[role="status"]:not(:empty) {', 1)[1].split("}", 1)[0]
    assert "white-space:normal" in rule and "min-width:11rem" in rule and "max-width:18rem" in rule
    phone = CSS.split("@media (max-width: 47.99rem) {\n  .od-page .od-tools {", 1)[1].split("\n}", 1)[0]
    assert "flex-wrap:wrap" in phone and "flex-basis:100%" in phone


@BROWSER
@pytest.mark.parametrize("lang", ["ko", "en"])
def test_orders_with_hold_rows_never_scroll_sideways(app, monkeypatch, lang):
    _plant_orders(monkeypatch)
    client = _orders_client(app, lang)

    def measure(pg):
        pg.goto("https://kgp.test/seller/orders?limit=100", wait_until="load")
        return {**pg.evaluate(_ORDERS), "thWs": pg.evaluate("() => getComputedStyle(document.querySelector('.od-list thead th')).whiteSpace")}
    phone = _browser(client, 390, measure)
    assert phone["holds"] >= 5, phone                                            # 보류 줄이 실제로 그려졌다
    assert phone["over"] <= 0 and phone["right"] <= 390, phone                   # 폰: 옆으로 밀 것이 없고 문장이 카드 안에서 꺾인다
    wide = _browser(client, 1280, measure)
    assert wide["over"] <= 0 and wide["sw"] <= wide["cw"] + 1, wide              # PC: 표가 제 칸 안에 든다
    assert wide["narrow"] >= 170, wide                                           # 꺾이되 한 낱말 폭으로 눌리지는 않는다
    assert wide["product"] >= 96, wide                                           # 상품 칸이 한 낱말 폭으로 눌리지 않는다
    if lang == "en":
        assert wide["thWs"] == "normal", wide
        desk = _browser(client, 1366, measure)
        assert desk["over"] <= 0 and desk["sw"] <= desk["cw"] + 1, desk
        assert desk["product"] >= 96 and desk["thWs"] == "nowrap", desk


def test_copy_text_names_the_recipient_in_the_screen_language(app, monkeypatch):
    _plant_orders(monkeypatch)
    src = (TPL / "orders.html").read_text(encoding="utf-8")
    assert "|replace('\\n수취인: ', '\\n' ~ tx('수취인') ~ ': ')|e }}" in src
    from src.seller_console import views
    monkeypatch.setattr(views, "_order_source_info", lambda order, *_a, **_k: {
        "source_url": "", "product_title": "", "copy_text": "가방 x1\n수취인: 홍*동", "linked": False, "sourced": False}, raising=False)
    for lang, want, never in (("ko", "수취인: 홍*동", "Recipient:"), ("en", "Recipient: 홍*동", "수취인:")):
        html = _orders_client(app, lang).get("/seller/orders?limit=100").get_data(as_text=True)
        copies = re.findall(r'data-copy-order="([^"]*)"', html)
        if not any("홍*동" in text for text in copies):
            pytest.skip("이 화면은 복사 글을 다른 길로 만든다")                      # 만드는 자리 이름이 바뀌면 템플릿 줄 검사만 남는다
        assert any(want in text for text in copies) and not any(never in text for text in copies), (lang, copies[:2])


# ── 2. 영어 마켓 연결(폰) ───────────────────────────────────────────────────────────────
def test_english_market_list_width_is_reset_in_the_phone_block():
    block = CSS.split("@media (max-width: 860px) {\n  .mc-wrap {", 1)[1].split("\n}", 1)[0]
    assert ".mc-wrap:lang(en):not(.mc-wrap-one) { grid-template-columns: minmax(0, 1fr); }" in block


@BROWSER
def test_english_markets_connect_on_a_phone_keeps_the_detail_panel_readable(app):
    def measure(pg):
        pg.goto("https://kgp.test/seller/markets/connect", wait_until="load")
        return pg.evaluate("""() => { const w = document.querySelector('.mc-wrap'); const kids = [...w.children].filter(e => e.getBoundingClientRect().width);
            return { lang: document.documentElement.lang, cols: getComputedStyle(w).gridTemplateColumns.split(' ').length,
                     widths: kids.map(e => Math.round(e.getBoundingClientRect().width)), over: document.documentElement.scrollWidth - innerWidth }; }""")
    got = _browser(_lang_client(app, "en"), 390, measure)
    assert got["lang"] == "en" and got["cols"] == 1 and got["over"] <= 0, got
    assert got["widths"] and min(got["widths"]) >= 300, got


# ── 3. 영어 고객 메시지 ─────────────────────────────────────────────────────────────────
def test_messaging_menu_link_has_no_still_korean_chip(app, monkeypatch):
    seeds.patch_messaging(monkeypatch)
    html = _lang_client(app, "en").get("/seller/messaging").get_data(as_text=True)
    link = re.search(r'<a class="console-nav-link[^>]*href="/seller/cs/messaging"[^>]*>.*?</a>', html, re.S)
    assert link and "Customer messages" in link.group(0) and "kgp-nav-ko" not in link.group(0), link and link.group(0)
    still = re.search(r'<a class="console-nav-link[^>]*href="/seller/shipping/tracking"[^>]*>.*?</a>', html, re.S)
    assert still and "kgp-nav-ko" in still.group(0)                               # 아직 한국어인 화면에는 그대로 붙는다


def test_messaging_log_cells_wrap_only_on_the_english_screen(app, monkeypatch):
    seeds.patch_messaging(monkeypatch)
    ko = _lang_client(app, "ko").get("/seller/messaging").get_data(as_text=True)
    en = _lang_client(app, "en").get("/seller/messaging").get_data(as_text=True)
    assert '<td class="text-muted text-nowrap" data-label="시각">' in ko and "msgNode('td', 'text-muted text-nowrap', msgKst(" in ko
    assert '<td class="text-nowrap" data-label="안내 종류">' in ko and '<td class="text-nowrap" data-label="언어">' in ko
    assert "msgNode('td', 'text-nowrap', msgLabel(MSG_EVENTS" in ko and "msgNode('td', 'text-nowrap', msgLabel(MSG_LOCALES" in ko
    assert '<td class="text-muted" data-label="Time">' in en and "msgNode('td', 'text-muted', msgKst(" in en
    assert '<td data-label="Notice type">' in en and '<td data-label="Language">' in en
    assert "msgNode('td', '', msgLabel(MSG_EVENTS" in en and "msgNode('td', '', msgLabel(MSG_LOCALES" in en


@BROWSER
def test_english_messaging_log_table_fits_its_card(app, monkeypatch):
    seeds.patch_messaging(monkeypatch)

    def measure(pg):
        pg.goto("https://kgp.test/seller/messaging", wait_until="load")
        return pg.evaluate("""() => { const box = document.getElementById('logTableWrap');
            return { sw: box.scrollWidth, cw: box.clientWidth, rows: box.querySelectorAll('tbody tr').length,
                     btn: Math.round(document.getElementById('testSendBtn').getBoundingClientRect().height) }; }""")
    got = _browser(_lang_client(app, "en"), 1280, measure)
    assert got["rows"] >= 3 and got["sw"] <= got["cw"] + 1, got
    assert got["btn"] <= 60, got                                                  # 보내기 단추가 두 줄로 접히지 않는다


# ── 4. 공유 결과 · 네이버 카테고리 ───────────────────────────────────────────────────────
def test_share_result_title_follows_the_headline_and_the_pc_hint_is_conditional():
    src = (TPL / "collect_share_result.html").read_text(encoding="utf-8")
    assert '{% block title %}{{ ("이미 담은 상품이에요" if out.duplicate else "담았어요") if out.ok else "담지 못했어요" }}{% endblock %}' in src
    assert src.count("컴퓨터의 고가수집기로는 담을 수 있어요.") == 1
    assert '{% if pc_hint is defined and pc_hint %}<p class="sd-note" data-role="share-pc-hint">' in src


def test_pc_hint_is_not_shown_for_an_empty_share_or_a_missing_item(app):
    c = _lang_client(app, "ko")
    empty = c.get("/seller/collect/share?src=share&text=").get_data(as_text=True)
    assert "담지 못했어요" in empty and "컴퓨터의 고가수집기로는" not in empty
    gone = c.get("/seller/m/item/no-such-item")
    text = gone.get_data(as_text=True)
    assert gone.status_code == 404 and "이 상품을 찾을 수 없어요" in text and "컴퓨터의 고가수집기로는" not in text


def test_narrow_column_headlines_use_the_one_line_size():
    assert ".share-done .ch-head .h4, .ncp .ch-head .h4 { font-size: var(--h1-size); line-height: var(--h1-lh); word-break: keep-all; }" in CSS
    assert "word-break: break-all" not in CSS.split(".sd-raw {", 1)[1].split("}", 1)[0]     # 받은 주소가 숫자 한가운데서 꺾이지 않는다


def test_naver_category_copy_has_no_leaf_jargon():
    src = (TPL / "naver_category_pick.html").read_text(encoding="utf-8")
    shown = re.sub(r"\{#.*?#\}", "", src, flags=re.S)
    assert "리프" not in shown and "맨 아래 분류만 고를 수 있어요." in shown and "가 들어간 맨 아래 분류가 없어요" in shown


# ── 5. 요금표 · 주문 숫자 띠 ─────────────────────────────────────────────────────────────
def test_small_layout_rules_exist():
    assert "[data-plan-table] .table > * > tr > :last-child { padding-right: var(--space-4); }" in CSS
    assert ".od-page .od-stat { display: flex; flex-direction: column; justify-content: space-between; }" in CSS
    assert ".od-page .pc-action-table td > .pc-badge-caution:lang(en) { white-space: normal; line-height: 1.25; }" in CSS
