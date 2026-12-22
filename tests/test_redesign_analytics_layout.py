"""tests/test_redesign_analytics_layout.py — 매출 분석 화면 개편(2026-12-23)의 배치 계약.

숫자가 있으면 가는 줄 숫자 띠 → 마켓별 한 줄씩 → 상품 표. 숫자가 없으면 0원을 쓰지 않고
「여기에 무엇이 나오는지 · 먼저 할 일 하나」를 적는다. 계산은 그대로라 여기서는 **배치와 문법**만 못 박는다.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

TPL = Path("src/seller_console/templates/analytics.html")
CSS = Path("src/static/app.css")
MARK = "매출 분석 화면 —"
NEXT = "내 작업공간 화면 —"

DATA = {"sales_summary": {"today_krw": 1284500, "week_krw": 18750300, "month_krw": 123456700,
                          "channel_share": {"coupang": 98765400, "smartstore": 20450300}},
        "excluded": 7,
        "top_products": [{"channel": "coupang", "title": "전기주전자", "sku": "KG-1", "qty": 40, "revenue": 1890000,
                          "net_krw": 412000, "estimated": True},
                         {"channel": "smartstore", "title": "산책줄", "sku": "KG-2", "qty": 3, "revenue": None,
                          "net_krw": None, "estimated": False}]}


def _body() -> str:
    return re.sub(r"\{#.*?#\}|<!--.*?-->", "", TPL.read_text(encoding="utf-8"), flags=re.S)


def _block() -> str:
    """이 화면의 CSS 구획만, 주석은 뺀다(설명문이 계약을 통과시키면 안 된다)."""
    css = CSS.read_text(encoding="utf-8")
    assert css.count(MARK) == 1, "매출 분석 CSS 구획 표식이 하나가 아니다"
    return re.sub(r"/\*.*?\*/", "", "/*" + css.split(MARK, 1)[1].split(NEXT, 1)[0] + "*/", flags=re.S)


def _client(monkeypatch, uid, admin):
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    if admin:
        monkeypatch.setenv("ADMIN_USER_IDS", uid)
    else:
        monkeypatch.delenv("ADMIN_USER_IDS", raising=False)
    from src.order_webhook import app
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = uid
        s["user_role"] = "admin" if admin else "seller"
    return c


def test_every_new_class_has_a_rule():
    used = {t for attr in re.findall(r'class="([^"]*)"', TPL.read_text(encoding="utf-8"))
            for t in attr.split() if t.startswith("an-")}
    defined = set(re.findall(r"\.(an-[\w-]+)", _block()))
    assert len(used) > 25
    assert not used - defined, f"규칙 없는 이름: {sorted(used - defined)}"


def test_new_block_keeps_the_css_contract():
    block = _block()
    for banned in ("border-radius: 50%", "clip-path", "polygon(", "tabular-nums", "!important", "position: fixed"):
        assert banned not in block, f"금지 선언: {banned}"
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", block), "색을 토큰이 아니라 값으로 적었다"
    assert "var(--line)" not in block, "--line은 줄 높이다. 가는 줄은 var(--border)"
    outside = block.split("@media (prefers-reduced-motion: no-preference)")[0]
    assert "transition" not in outside, "움직임 줄이기 설정 밖에 전환이 있다"
    assert ".an-page a:focus-visible" in block and ".an-page .an-cta:focus-visible" in block


def test_page_title_is_a_serif_h1_and_no_inline_style():
    b = _body()
    assert b.count("<h1") == 1 and '<h1 class="h4 mb-0 fw-bold">매출 분석</h1>' in b
    assert ".an-page .ch-head .h4 { font-size: clamp(2rem, 3vw, 3rem); }" in _block()
    assert "style=" not in b
    assert "op-card" not in b and "console-kpi-card" not in b, "떠 있는 카드가 남았다"


def test_money_never_breaks_inside_a_number():
    block = _block()
    for sel in (".an-v", ".an-row-v", "td.an-m"):
        rule = re.search(re.escape(sel) + r" \{[^}]*\}", block).group(0)
        assert "white-space: nowrap" in rule, f"{sel}: 금액이 줄 가운데서 끊긴다"


def test_figures_are_rendered_as_given(monkeypatch):
    """숫자 띠 · 마켓별 줄 · 상품 표 — 엔진이 준 값 그대로(모르는 값은 「—」)."""
    from src.analytics import bi_engine
    monkeypatch.setattr(bi_engine.BIEngine, "build_dashboard", lambda self, force_refresh=False: DATA)
    html = _client(monkeypatch, "an-owner", True).get("/seller/analytics").get_data(as_text=True)
    page = html[html.index('class="an-page"'):]
    strip = page[page.index('class="an-strip"'):page.index("</dl>")]
    assert [re.sub(r"\s+", "", v) for v in re.findall(r'<dd class="an-v">(.*?)</dd>', strip, re.S)] == \
        ["1,284,500원", "18,750,300원", "123,456,700원"]
    assert re.findall(r'<dt class="an-k">(.*?)</dt>', strip) == ["오늘 매출", "최근 7일 매출", "이번 달 매출"]
    assert re.findall(r'<strong class="an-row-v">(.*?)</strong>', page) == ["98,765,400원", "20,450,300원"]
    assert "제외 7건" in page
    cells = re.findall(r'<td data-label="([^"]+)" class="text-end an-m">(.*?)</td>', page, re.S)
    assert [(k, re.sub(r"<[^>]+>|\s+", "", v)) for k, v in cells] == [
        ("판매 수량", "40"), ("매출", "1,890,000원"), ("예상 순이익", "412,000원(수수료추정)"),
        ("판매 수량", "3"), ("매출", "—"), ("예상 순이익", "—")]
    assert 'href="/seller/analytics?force_refresh=1"' in page and 'class="btn btn-cta' not in page


def test_zero_orders_says_so_and_links_to_orders(monkeypatch):
    from src.analytics import bi_engine
    zero = {"sales_summary": {"today_krw": 0, "week_krw": 0, "month_krw": 0, "channel_share": {}}, "top_products": []}
    monkeypatch.setattr(bi_engine.BIEngine, "build_dashboard", lambda self, force_refresh=False: zero)
    html = _client(monkeypatch, "an-owner", True).get("/seller/analytics").get_data(as_text=True)
    assert "집계할 주문이 없어요" in html and '<a class="an-link" href="/seller/orders">주문 화면</a>' in html
    assert "집계할 상품이 없어요" in html


@pytest.mark.parametrize("connected, href, label, line", [
    (0, "/seller/markets/connect", "마켓 연결하기", "아직 연결한 마켓이 없습니다"),
    (2, "/seller/orders", "주문 확인하기", "마켓 2곳이 연결되어 있습니다"),
])
def test_empty_state_names_one_next_step_from_real_state(monkeypatch, connected, href, label, line):
    """이 계정의 숫자가 없을 때 — 무엇이 나오는지 + 먼저 할 일 **하나**. 연결한 마켓 수(실제 값)로 고른다."""
    from src.seller_console import market_credentials as mc
    markets = list(mc.SUPPORTED_MARKETS)
    monkeypatch.setattr(mc, "is_connected", lambda sid, m: markets.index(m) < connected)
    html = _client(monkeypatch, "an-stranger", False).get("/seller/analytics").get_data(as_text=True)
    page = html[html.index('class="an-page"'):html.index("</section>", html.index('class="an-empty"'))]
    assert "아직 이 계정의 판매 데이터가 없습니다" in page and line in page
    assert re.findall(r'<a href="([^"]+)" class="btn btn-cta an-cta">(.*?)</a>', page) == [(href, label)]
    assert page.count("<li class=\"an-will-i\">") == 3
    assert "0원이라고 쓰지 않고" in page
    assert not re.search(r"\d원", page.replace("0원이라고 쓰지 않고", "")), "모르는 매출을 숫자로 그렸다"
    assert "force_refresh" not in page, "계산하지 않는 화면에 새로고침을 뒀다"


def test_empty_state_survives_unknown_connection_count(monkeypatch):
    from src.seller_console import market_credentials as mc

    def _boom(sid, m):
        raise RuntimeError("자격 저장소 장애")
    monkeypatch.setattr(mc, "is_connected", _boom)
    r = _client(monkeypatch, "an-stranger", False).get("/seller/analytics")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and 'href="/seller/orders" class="btn btn-cta an-cta"' in html
    assert "연결되어 있습니다" not in html and "연결한 마켓이 없습니다" not in html, "모르는 연결 수를 지어냈다"
