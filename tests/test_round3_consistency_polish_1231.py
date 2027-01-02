"""tests/test_round3_consistency_polish_1231.py — 12-31 사용성 3차(일관성) 29~40.

같은 것이 화면마다 다르게 보이던 자리를 잠근다: 초점 표시(29) · 화면 제목 크기(30) · 채운 단추 색(31·32) ·
지금 화면 표시와 영어 탭 제목(33) · 메뉴 이름과 화면 제목(34) · 낱말(35) · 금액(36) · 시각(37) ·
마켓 띠(38) · 찾기 줄(39) · 체크·슬라이더 색(40).

동작은 Flask 시험 클라이언트로, 문구·배치는 템플릿·CSS로, 화면에서만 보이는 것은 브라우저로 본다
(파이썬 소스는 글자로 읽지 않는다). 브라우저 시험은 밖으로 나가는 요청을 전부 빈 응답으로 막는다.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tests.test_round3_states_errors_1231 import BROWSER, _browser

ROOT = Path(__file__).resolve().parents[1]
TPL = ROOT / "src" / "seller_console" / "templates"
LOCALE = ROOT / "src" / "seller_console" / "locale" / "en"
CSS = (ROOT / "src" / "static" / "app.css").read_text(encoding="utf-8")
SELLER = "r3c-seller"
_OVER = "() => document.documentElement.scrollWidth - innerWidth"
#: 큰 제목으로 옮긴 화면(30) — 주소 · 템플릿
HEADS = (
    ("/seller/markets/connect", "markets_connect.html"), ("/seller/settings", "market_settings.html"),
    ("/seller/settings/shipping", "shipping_settings.html"), ("/seller/billing", "billing.html"),
    ("/seller/pricing", "pricing_console.html"), ("/seller/pricing/rules", "pricing_rules.html"),
    ("/seller/returns/inbox", "order_status_list.html"), ("/seller/shipping/tracking", "order_status_list.html"),
    ("/seller/notifications", "notifications.html"), ("/seller/keywords", "keywords.html"),
    ("/seller/sourcing/monitor", "sourcing_monitor.html"), ("/seller/me/tokens", "personal_tokens.html"),
)


def _t(name: str) -> str:
    return (TPL / name).read_text(encoding="utf-8")


def _en(name: str) -> dict:
    return json.loads((LOCALE / name).read_text(encoding="utf-8"))


def _rule(selector: str) -> str:
    """app.css 에서 그 선택자로 시작하는 규칙의 몸통(마지막 것)."""
    found = re.findall(r"(?m)^" + re.escape(selector) + r"\s*\{([^}]*)\}", CSS)
    assert found, f"CSS 규칙 없음: {selector}"
    return found[-1]


@pytest.fixture()
def env(monkeypatch):
    from src.order_webhook import app  # noqa: F401
    from src.seller_console import market_credentials as mc, views
    monkeypatch.setenv("ADMIN_EMAILS", "owner@example.com")
    monkeypatch.setenv("ADMIN_USER_IDS", "owner-1")
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "1")
    for k in ("COUPANG_ACCESS_KEY", "COUPANG_SECRET_KEY", "COUPANG_VENDOR_ID", "ELEVENST_API_KEY", "OPENAI_API_KEY", "DEEPL_API_KEY",
              "NAVER_COMMERCE_CLIENT_ID", "NAVER_COMMERCE_CLIENT_SECRET"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(views, "_AUTH_ENABLED", True)
    monkeypatch.setattr(mc, "_load_all", lambda sid: {})


@pytest.fixture()
def seller(env):
    """일반 판매자(로그인 게이트 ON · 고급 기능 꺼짐). 시험마다 새 클라이언트 — 언어 쿠키가 남지 않는다."""
    from tests.test_z7_orders_scope import _client
    return _client(SELLER, "r3c@example.com")


def _html(client, path, status=200):
    r = client.get(path)
    assert r.status_code == status, (path, r.status_code)
    return r.get_data(as_text=True)


def _title(html: str) -> str:
    return re.search(r"<title>(.*?)</title>", html, re.S).group(1).strip()


def _main(html: str) -> str:
    """본문만(왼쪽 메뉴 · 위 띠 제외) — 메뉴 글자가 본문 검사에 섞이지 않게."""
    at = html.find('class="console-content')
    return html[at:] if at >= 0 else html


# ── 29 위 띠의 초점 표시 ─────────────────────────────────────────────────────
def test_29_topbar_focus_rule_draws_an_outline():
    body = _rule(".console-topbar :is(.btn, .form-control):focus-visible")
    assert "outline: 2px solid var(--teal)" in body and "outline-offset: 2px" in body


@BROWSER
def test_29_topbar_controls_show_focus_when_tabbed(seller):
    def act(pg):
        pg.goto("https://kgp.test/seller/orders")
        pg.wait_for_selector(".console-topbar")
        seen = {}
        for _ in range(60):
            pg.keyboard.press("Tab")
            got = pg.evaluate("""() => { const a = document.activeElement; if (!a || !a.closest('.console-topbar')) return null;
                const s = getComputedStyle(a);
                return [a.tagName + '.' + a.className, s.outlineStyle, parseFloat(s.outlineWidth) || 0, s.boxShadow]; }""")
            if got:
                seen[got[0]] = got[1:]
        return seen
    seen = _browser(seller, 1280, act)
    controls = {k: v for k, v in seen.items() if "btn" in k or "form-control" in k}
    assert len(controls) >= 3, f"위 띠에서 초점을 받은 단추·칸이 모자라다: {list(seen)}"
    for name, (style, width, shadow) in controls.items():
        assert (style == "solid" and width >= 2) or shadow != "none", f"초점 표시 없음: {name}"
        if "form-control" in name or "btn-ghost" in name or "btn-light" in name or "btn-outline-secondary" in name:
            assert style == "solid" and width >= 2, f"띠가 그림자를 지우는 자리인데 바깥선이 없다: {name}"


# ── 30 화면 제목은 한 가지 크기 ───────────────────────────────────────────────
@pytest.mark.parametrize("name", sorted({n for _p, n in HEADS}))
def test_30_small_title_screens_use_the_shared_header_block(name):
    t = _t(name)
    head = t[t.index('class="ch-head'):][:900]
    assert 'class="console-kpi-label' in head, f"{name}: 제목 위 작은 줄이 없다"
    assert re.search(r'<h1 class="h4[ "]', head), f"{name}: 제목이 h1.h4 가 아니다"
    assert "pc-h2" not in t.split("{% block content %}")[1][:1500] and '<h1 class="h3' not in t
    assert re.search(r"(?m)^\.ch-head \.h4 \{[^}]*font-size: var\(--display-size\)", CSS)


def test_30_screens_render_the_shared_header(seller):
    for path, _name in HEADS:
        html = _main(_html(seller, path))
        assert 'class="ch-head' in html, path
        assert len(re.findall(r"<h1[ >]", html)) == 1, f"{path}: h1 이 하나가 아니다"


@BROWSER
@pytest.mark.parametrize("width", [1280, 820, 390])
def test_30_title_size_is_the_same_on_every_screen(seller, width):
    def act(pg):
        out = {}
        for path in ["/seller/orders", "/seller/me"] + [p for p, _n in HEADS]:
            pg.goto("https://kgp.test" + path)
            pg.wait_for_selector(".ch-head h1")
            out[path] = pg.evaluate("""() => { const h = document.querySelector('.ch-head h1'); const r = h.getBoundingClientRect();
                return [getComputedStyle(h).fontSize, Math.round(r.right), innerWidth, document.documentElement.scrollWidth - innerWidth]; }""")
        return out
    got = _browser(seller, width, act)
    want = got["/seller/orders"][0]
    for path, (size, right, inner, over) in got.items():
        assert size == want, f"{width}px {path}: 제목 {size} (주문 관리는 {want})"
        assert right <= inner + 1, f"{width}px {path}: 제목이 화면 밖으로 나갔다({right} > {inner})"
        assert over <= 1, f"{width}px {path}: 화면이 옆으로 밀린다({over}px)"


# ── 31 채운 단추 — 기본은 먹색, 주황은 주 행동 하나 ─────────────────────────────
def test_31_primary_button_is_flat_ink():
    body = _rule(".btn-primary")
    assert "background: var(--ink);" in body and "color: var(--paper);" in body and "box-shadow: none;" in body
    assert "gradient" not in body and "rgba(15, 157, 140" not in body
    hover = re.search(r"(?m)^\.btn-primary:hover,\s*\n\.btn-primary:focus \{([^}]*)\}", CSS).group(1)
    assert "gradient" not in hover and "rgba(15, 157, 140" not in hover and "var(--ink-soft)" in hover
    assert """href="/seller/markets/connect" class="btn btn-sm btn-cta">{{ tx('마켓 연결하기') }}</a>""" in _t("orders.html")
    assert 'btn btn-cta hb-hero-cta' in _t("dashboard.html")


@BROWSER
def test_31_primary_button_paints_ink_not_teal(seller):
    def act(pg):
        pg.goto("https://kgp.test/seller/settings")
        pg.wait_for_selector(".sr-save")
        return pg.evaluate("""() => { const p = document.createElement('i'); p.style.color = 'var(--ink)'; document.body.append(p);
            const ink = getComputedStyle(p).color; p.style.color = 'var(--teal)'; const teal = getComputedStyle(p).color; p.remove();
            const s = getComputedStyle(document.querySelector('.btn-primary.sr-save'));
            return [ink, teal, s.backgroundColor, s.backgroundImage, s.boxShadow]; }""")
    ink, teal, bg, image, shadow = _browser(seller, 1280, act)
    assert bg == ink != teal and image == "none" and shadow == "none", (bg, image, shadow)


# ── 32 안내 화면의 단추는 테두리만 ────────────────────────────────────────────
def test_32_guide_buttons_are_ghost_and_say_connection_details(seller):
    g = _t("markets_guide.html")
    assert "키 입력하러 가기" not in g and "키 입력 화면으로" not in g
    assert 'class="btn btn-ghost btn-sm"><i class="bi bi-arrow-right" aria-hidden="true"></i> {{ g.label }} 연결 정보 입력하기</a>' in g
    assert "btn-primary" not in g and "btn-primary" not in _t("guide_business.html")
    html = _main(_html(seller, "/seller/markets/guide"))
    assert "쿠팡 연결 정보 입력하기" in html and "키 입력하러 가기" not in html
    assert "btn-primary" not in html and "btn-cta" not in html
    biz = _main(_html(seller, "/seller/guide/business"))
    assert "홈택스 열기(사업자등록)" in biz and "btn-primary" not in biz


# ── 33 숨긴 메뉴의 화면에서는 다른 메뉴를 켜지 않는다 · 영어 탭 제목 ────────────────
def _active(path, **kw):
    from src.seller_console import nav
    return [it["label"] for g in nav.tree(path, **kw) for it in g["items"] if it["active"]]


def test_33_hidden_row_never_lights_another_menu():
    from src.seller_console import nav
    for path in ("/seller/sourcing/monitor", "/seller/sourcing/reject-watch", "/seller/me/tokens", "/seller/pricing/rules"):
        assert _active(path, advanced=False) == [], f"{path}: 다른 메뉴가 지금 화면으로 켜졌다"
        groups = nav.tree(path, advanced=False)
        assert not any(g["open"] for g in groups), path
    assert _active("/seller/sourcing/monitor", advanced=True) == ["소싱처 가격·품절 변동"]
    assert _active("/seller/sourcing/reject-watch", advanced=True) == ["승인 반려"]
    assert _active("/seller/me/tokens", advanced=True) == ["연결 키"]
    # 보이는 줄의 화면은 예전 그대로 켜진다
    assert _active("/seller/sourcing", advanced=False) == ["AI 소싱·등록"]
    assert _active("/seller/me", advanced=False) == ["내 작업공간"]
    assert _active("/seller/collect/preview/abc", advanced=False) == ["수집한 상품"]
    assert _active("/seller", advanced=False) == ["홈"]


def test_33_page_label_knows_hidden_rows():
    from src.seller_console import nav
    assert nav.page_label("/seller/pricing/rules", "", "en") == "Price rules"
    assert nav.page_label("/seller/pricing/competitors", "", "en") == "Competitor prices"
    assert nav.page_label("/seller/pricing/fx-impact", "", "en") == "FX impact"
    assert nav.page_label("/seller/pricing/rules", "", "ko") == "가격 규칙"
    assert nav.page_label("/seller/collect/preview/abc", "", "en") == ""      # 하위 화면은 메뉴 이름을 빌리지 않는다
    assert nav.page_label("/seller/nowhere", "", "en") == ""


def test_33_sidebar_and_english_tab_title(seller):
    for path in ("/seller/sourcing/monitor", "/seller/sourcing/reject-watch", "/seller/me/tokens"):
        html = _html(seller, path + "?lang=ko")
        side = html[html.index('class="console-sidebar'):html.index('class="console-content')]
        assert not re.search(r'console-nav-link[^"]*\bactive\b', side), f"{path}: 메뉴에 지금 화면 표시가 켜졌다"
    for path, want in (("/seller/pricing/rules", "Price rules"), ("/seller/pricing/competitors", "Competitor prices"),
                       ("/seller/pricing/fx-impact", "FX impact")):
        assert _title(_html(seller, path + "?lang=en")).startswith(want + " |"), path
    assert "nav_tree()" not in _t("_base.html").split("<title>")[0].split("_title_en")[1]


# ── 34 메뉴 이름 = 탭 제목 = 화면 제목 ─────────────────────────────────────────
def test_34_menu_title_and_heading_agree(seller):
    from src.seller_console import nav
    labels = {it["href"]: it["label"] for g in nav.tree("/seller/dashboard", advanced=True) for it in g["items"]}
    home = _html(seller, "/seller/dashboard?lang=ko")
    assert labels["/seller/dashboard"] == "홈" and _title(home).startswith("홈 |") and "홈(대시보드)" not in home
    hist = _html(seller, "/seller/collect/history")
    assert _title(hist).startswith(labels["/seller/collect/history"] + " |")
    assert re.search(r'<header class="ch-head">\s*<h4 class="mb-0 fw-bold">수집한 상품</h4>', hist)
    st = _html(seller, "/seller/settlement?month=2026-12")
    assert labels["/seller/settlement"] == "장부·정산" and _title(st).startswith("장부·정산 |")
    assert '<h1 class="h4 mb-0 fw-bold">장부·정산</h1>' in st and "장부 · 정산" not in _main(st)
    assert _en("settlement.json")["장부·정산"] == "Ledger & settlement" and "장부 · 정산" not in _en("settlement.json")
    bm = _html(seller, "/seller/bookmarklet")
    assert labels["/seller/bookmarklet"] == "북마클릿" and _title(bm).startswith("북마클릿 |")
    assert re.search(r"<h1[^>]*>(?:<i[^>]*></i>)?\s*북마클릿</h1>", bm) and "북마클릿 (고급)" not in bm and "북마클릿 설치" not in bm


def test_34_english_home_title(seller):
    assert _title(_html(seller, "/seller/dashboard?lang=en")).startswith("Home |")
    assert _en("dashboard.json")["홈"]["en"] == "Home"


# ── 35 같은 것은 같은 낱말로 ──────────────────────────────────────────────────
def test_35_one_word_for_one_thing(seller):
    me = _main(_html(seller, "/seller/me?lang=ko"))
    assert ">연결한 마켓<" in me and "연동 마켓" not in me
    assert '<span class="ac-go">목록 보기</span>' in me and "수집 내역" not in me     # 줄 이름(수집 상품)과 같은 말을 두 번 쓰지 않는다
    assert re.search(r'data-role="billing-link">요금제</a>', me) and ">플랜<" not in me
    bill = _main(_html(seller, "/seller/billing"))
    assert "플랜" not in bill and "현재 요금제" in bill and "유료 요금제는 결제 준비 중이에요. 무료 요금제는 바로 쓸 수 있어요." in bill
    assert "플랜" not in _t("billing.html")
    en = _en("billing.json")
    assert not [k for k in en if "플랜" in k]
    assert en["현재 요금제"] == "Current plan" and en["무료 요금제로 전환할까요?"] == "Switch to the Free plan?"
    my = _en("my_page.json")
    assert my["연결한 마켓"] == "Connected markets" and my["목록 보기"] == "View products" and my["수집 상품"] == "Collected products"
    assert "연동 마켓" not in my and "수집 내역" not in my


def test_35_free_plan_switch_message_says_yogeumje(seller):
    got = seller.post("/seller/billing/select", json={"plan": "nope"})
    assert got.status_code == 400 and got.get_json()["error"] == "알 수 없는 요금제입니다."


def test_35_market_without_details_reads_the_same_and_links(seller):
    html = _main(_html(seller, "/seller/settings?lang=ko"))
    assert "키 없음" not in html
    links = re.findall(r'<a class="sr-need" href="(/seller/markets/connect/[a-z0-9_]+)" data-role="market-need-keys">연결 정보 필요</a>', html)
    assert "/seller/markets/connect/coupang" in links and "/seller/markets/connect/smartstore" in links
    for href in links:
        assert seller.get(href).status_code == 200, f"죽은 링크: {href}"
    assert "키 없음" not in _t("_m5_flow.html")
    assert "{{ m.code.split(':')[0] }}\">연결 정보 필요</a>" in _t("_m5_flow.html")
    assert _en("market_settings.json")["연결 정보 필요"] == "Details needed"
    assert "min-height: var(--touch-min)" in _rule(".sr-need")


# ── 36 금액은 숫자 뒤에 원 ───────────────────────────────────────────────────
def test_36_korean_screens_write_won_after_the_number(seller):
    ko = _main(_html(seller, "/seller/billing?lang=ko"))
    assert "19,000원" in ko and "49,000원" in ko and "₩" not in ko
    en = _main(_html(seller, "/seller/billing?lang=en"))
    assert "₩19,000" in en and "19,000원" not in en
    for name in ("pricing_console.html", "sourcing.html", "ai_listing_create.html", "billing.html"):
        assert "₩" not in _t(name), name
    assert "1 ${currency} = ${parseFloat(rate).toLocaleString('ko-KR')}원" in _t("pricing_console.html")


# ── 37 시각 · 달 ─────────────────────────────────────────────────────────────
def test_37_shared_time_filter_matches_the_list(env):
    from src.order_webhook import app
    kst = app.jinja_env.filters["kst"]
    now = datetime.now(timezone(timedelta(hours=9)))
    this_year = f"{now.year}-03-04T06:48:00Z"
    assert kst(this_year) == "03-04 15:48"
    assert kst(f"{now.year - 1}-12-30T06:48:00Z") == f"{now.year - 1}-12-30 15:48"
    assert kst(f"{now.year}-03-04T15:48:00+09:00") == "03-04 15:48"
    assert kst("") == "" and "KST" not in kst(this_year)
    assert "r.monitor.checked_at|kst" in _t("sourcing_monitor.html") and "item.collected_at|kst" in _t("collect_preview.html")
    assert "(c.discovered_at|kst)[:-6]" in _t("discovery.html")          # 날짜만 쓰는 자리 — 새 모양에서도 날짜만


def test_37_settlement_says_the_month_in_words(seller):
    ko = _main(_html(seller, "/seller/settlement?month=2026-12&lang=ko"))
    assert "2026년 12월에는 합계에 넣을 주문이 없습니다." in ko and "2026-12에는" not in ko
    assert "(2026년 12월 장부 파일)" in ko and "2026년 12월 요약" in ko
    assert 'value="2026-12"' in ko and "export.csv?month=2026-12" in ko          # 입력 칸 · 주소는 그대로
    one = _main(_html(seller, "/seller/settlement?month=2026-03&lang=ko"))
    assert "2026년 3월에는" in one
    en = _main(_html(seller, "/seller/settlement?month=2026-12&lang=en"))
    assert "No orders to total for 2026-12." in en and "년" not in en.split("st-empty-t")[1][:80]


# ── 38 마켓 띠 ───────────────────────────────────────────────────────────────
def test_38_market_strip_wraps_instead_of_scrolling():
    block = CSS[CSS.index("@media (max-width: 860px) {\r\n  .mc-wrap") if "\r\n" in CSS else CSS.index("@media (max-width: 860px) {\n  .mc-wrap"):][:1200]
    assert ".mc-nav { display: flex; flex-wrap: wrap; overflow: visible; }" in block and "overflow-x: auto" not in block
    # 12-31 최종 점검: 폰에서도 연결 상태 글자를 보여 준다(이름 아랫줄) — 감추던 규칙은 없다.
    assert "white-space: nowrap" not in block and ".mc-nav-item .mc-st { display: none; }" not in block
    assert ".mc-nav-item .mc-st { flex: 1 1 100%;" in block
    assert "min-height: var(--touch-min)" in block
    assert '<div class="mc-empty-hint">' in _t("markets_connect.html") and "word-break: keep-all" in _rule(".mc-empty-hint")


@BROWSER
@pytest.mark.parametrize("width", [390, 820])
def test_38_every_market_tab_is_on_screen(seller, width):
    def act(pg):
        pg.goto("https://kgp.test/seller/markets/connect?lang=ko")
        pg.wait_for_selector(".mc-nav-item")
        return pg.evaluate("""() => { const n = document.querySelector('.mc-nav');
            return [n.scrollWidth - n.clientWidth, document.documentElement.scrollWidth - innerWidth, innerWidth,
              [...document.querySelectorAll('.mc-nav-item')].map(e => { const r = e.getBoundingClientRect(); const m = e.querySelector('.mc-nm');
                return [m.textContent.trim(), Math.round(r.left), Math.round(r.right), Math.round(r.height), m.scrollWidth - m.clientWidth]; })]; }""")
    inner_over, over, inner, items = _browser(seller, width, act)
    assert inner_over <= 1 and over <= 1, (inner_over, over)
    assert len(items) >= 5 and {"쿠팡", "쇼피파이", "WooCommerce"} <= {i[0] for i in items}, items
    for name, left, right, height, cut in items:
        assert left >= 0 and right <= inner + 1, f"{width}px {name}: 화면 밖({left}~{right})"
        assert height >= 44, f"{width}px {name}: 높이 {height}px"
        assert cut <= 1, f"{width}px {name}: 이름이 잘렸다"


# ── 39 등록 기록의 찾기 줄 ────────────────────────────────────────────────────
def test_39_listing_history_filter_is_labelled(seller):
    t = _t("listing_history.html")
    assert t.count('<div class="op-f">') == 2 and t.count('<div class="op-f op-f-wide">') == 1
    for target, label in (("lhDays", "기간"), ("lhStore", "마켓"), ("lhSearch", "검색어")):
        assert f'<label class="form-label small mb-1" for="{target}">{label}</label>' in t and f'id="{target}"' in t
    assert '<button class="btn btn-ghost btn-sm">검색</button>' in t and "btn-primary" not in t
    assert "flex: 1 1 auto" in _rule(".op-card-head > .op-filter")


@BROWSER
def test_39_listing_history_filter_sits_on_one_row(seller):
    def act(pg):
        pg.goto("https://kgp.test/seller/listing/history")
        pg.wait_for_selector("form.op-filter")
        return pg.evaluate("""() => { const f = document.querySelector('form.op-filter'); const b = s => f.querySelector(s).getBoundingClientRect();
            const card = f.closest('.op-card').getBoundingClientRect();
            return [['#lhDays', '#lhStore', '#lhSearch', 'button'].map(s => [Math.round(b(s).top), Math.round(b(s).bottom), Math.round(b(s).right)]),
                    Math.round(card.right), document.documentElement.scrollWidth - innerWidth]; }""")
    boxes, card_right, over = _browser(seller, 1280, act)
    days, store, search, button = boxes
    assert abs(days[0] - store[0]) <= 2 and abs(days[0] - search[0]) <= 2, f"칸이 한 줄이 아니다: {boxes}"
    assert button[0] < days[1] and button[1] > days[0], f"「검색」이 다른 줄로 떨어졌다: {boxes}"
    assert button[2] > card_right - 80, f"줄이 카드 폭을 다 쓰지 않는다: {button[2]} / {card_right}"
    assert over <= 1


# ── 40 체크 · 라디오 · 슬라이더 · 안내 상자의 색 ─────────────────────────────────
def test_40_no_bootstrap_blue_box_and_global_accent():
    assert "bg-primary-subtle" not in _t("personal_tokens.html") and "border-primary-subtle" not in _t("personal_tokens.html")
    assert "accent-color: var(--teal)" in _rule("input[type=checkbox], input[type=radio], input[type=range]")
    body = _rule(".form-check-input:checked")
    assert "background-color: var(--teal)" in body and "border-color: var(--teal)" in body
    assert "background: var(--teal)" in _rule(".form-range::-webkit-slider-thumb")
    assert "background: var(--teal)" in _rule(".form-range::-moz-range-thumb")


@BROWSER
def test_40_checked_controls_are_teal(seller):
    def act(pg):
        probe = """() => { const p = document.createElement('i'); p.style.color = 'var(--teal)'; document.body.append(p);
            const teal = getComputedStyle(p).color; p.remove(); return teal; }"""
        pg.goto("https://kgp.test/seller/pricing")
        pg.wait_for_selector("#targetMargin")
        teal = pg.evaluate(probe)
        calc = pg.evaluate("""() => [[...document.querySelectorAll('.form-check-input:checked')].map(e => getComputedStyle(e).backgroundColor),
            getComputedStyle(document.querySelector('#targetMargin')).accentColor]""")
        pg.goto("https://kgp.test/seller/settings")
        pg.wait_for_selector(".sr-opt input")
        plain = pg.evaluate("() => [...document.querySelectorAll('.sr-opt input')].map(e => getComputedStyle(e).accentColor)")
        pg.goto("https://kgp.test/seller/me/tokens")
        pg.wait_for_selector(".op-card")
        boxes = pg.evaluate("() => [...document.querySelectorAll('.op-card')].map(e => getComputedStyle(e).backgroundColor)")
        return teal, calc, plain, boxes
    teal, (checked, slider), plain, boxes = _browser(seller, 1280, act)
    assert checked and set(checked) == {teal}, checked
    assert slider == teal and plain and set(plain) == {teal}, (slider, plain)
    assert "rgb(207, 226, 255)" not in boxes, boxes
