"""장부 · 정산 화면 다시 그리기(2026-12-23) — 새 배치가 지키는 약속.

숫자와 계산은 그대로다(tests/test_settlement_ledger.py · test_fin_ordersui_monthly.py 가 본다).
여기서는 배치만 본다: 상자 대신 숫자 띠, 채운 주황 버튼 없음, 확인할 주문으로 가는 길 하나,
그리고 `st-` 클래스가 전부 app.css 에 집이 있는지(공용 계약은 이 접두사를 아직 모른다).
"""
import glob
import os
import re
from pathlib import Path

import pytest

TPL = Path("src/seller_console/templates/settlement.html").read_text(encoding="utf-8")
CSS = Path("src/static/app.css").read_text(encoding="utf-8")
BLOCK = CSS[CSS.index("장부 · 정산 화면"):]


def test_every_st_class_has_a_css_home():
    used = set()
    for attr in re.findall(r'class="([^"]*)"', TPL):
        used |= {c for c in re.sub(r"{%.*?%}|{{.*?}}", " ", attr).split() if c.startswith("st-")}
    assert used, "st- 클래스를 하나도 못 찾았다 — 템플릿이 바뀌었나"
    homeless = sorted(c for c in used if not re.search(r"\." + re.escape(c) + r"(?![\w-])", BLOCK))
    assert not homeless, f"CSS 규칙이 없는 클래스: {homeless}"


def test_no_boxes_no_inline_style_no_filled_button():
    assert "style=" not in TPL
    for gone in ("console-kpi-card", "op-card", "shadow-sm", "btn-primary", "btn-gold", "pc-badge", "pc-status", "table-hover"):
        assert gone not in TPL, f"걷어낸 것이 돌아왔다: {gone}"
    assert "<script" not in TPL


def test_missing_info_cell_points_at_the_rows_to_fix():
    assert 'href="#st-need"' in TPL and 'id="st-need"' in TPL
    # 행마다 그 주문을 고치는 자리로 가는 링크는 그대로다(마켓 + 주문번호 검색).
    assert "url_for('seller_console.orders', marketplace=r.marketplace, search=r.order_id)" in TPL
    assert "title=" not in TPL, "빠진 이유는 보이는 글자로 — 손가락으로는 title 을 못 읽는다"


def test_month_form_and_exports_keep_working():
    assert 'method="get"' in TPL and 'type="month"' in TPL and 'name="month"' in TPL
    assert '<label class="st-month-label" for="stMonth">' in TPL and 'id="stMonth"' in TPL
    for href in ("/seller/settlement/export.csv?month={{ month }}", "/seller/settlement/export.xlsx?month={{ month }}",
                 "/seller/analytics", "/seller/margin"):
        assert f'href="{href}"' in TPL


def test_block_obeys_the_css_contract():
    body = re.sub(r"/\*.*?\*/", "", BLOCK, flags=re.S)
    for banned in ("tabular-nums", "text-overflow: ellipsis", "border-radius: 50%", "clip-path", "polygon(", "var(--line)", "position: fixed", "position: sticky"):
        assert banned not in body, banned
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", BLOCK)
    assert "prefers-reduced-motion: no-preference" in body and ":focus-visible" in body
    assert "transition" not in body.split("@media (prefers-reduced-motion: no-preference)")[0]


# ── 실제로 줄을 그려 본다 ────────────────────────────────────────────────────
# 계산은 그대로 두고(net_profit_summary) 주문 서비스만 바꿔 끼운다. 원가 찾기는 SKU 표 하나로 고정한다.
def _order(oid, status="paid", total="50000", landed=None, sku="NOLINK", market="coupang"):
    d = {"order_id": oid, "marketplace": market, "status": status, "total_krw": total, "shipping_fee_krw": "0",
         "landed_cost_krw": landed, "items": [{"sku": sku, "qty": 1, "title": "예시 상품"}]}
    return type("FakeOrder", (), {"to_dict": lambda self: dict(d)})()


ORDERS = [
    _order("DONE-1", landed="30000"),                       # 원가를 직접 적은 주문 — 순이익을 낸다
    _order("DONE-2", sku="KNOWN", market="smartstore"),     # 수집 상품에서 원가를 찾은 주문 — 내역(상품값 · 해외배송비 · 관부가세)이 있다
    _order("NOCOST-1"),                                     # 원가 없음
    _order("NOSALE-1", total="0", sku="KNOWN"),             # 판매가 모름 — 원가는 안다(내역 있음)
    _order("HOLD-1", status="split_hold", landed="30000"),  # 확인 보류
    _order("GONE-1", status="canceled", landed="30000"),    # 취소 — 목록에도 안 나온다
]


def _find(_market, item):
    if (item or {}).get("sku") != "KNOWN":
        return {}
    return {"buy_price": 20, "buy_currency": "USD", "ship_krw": 9000, "duty_krw": None, "source": "수집 상품"}


def _patch(mp, orders):
    from src.seller_console import net_profit
    from src.seller_console.orders import sync_service
    mp.setenv("SELLER_CONSOLE_AUTH", "0")
    mp.setenv("FX_USE_LIVE", "0")
    mp.setattr(net_profit, "_default_find", lambda: _find)
    mp.setattr(sync_service.OrderSyncService, "list_orders", lambda self, filters=None, limit=50, offset=0: list(orders))


def _rows(html):
    return {m.group(2): m.group(0) for m in re.finditer(
        r'<tr role="row" class="(st-row[^"]*)">.*?</span><a class="st-link" href="[^"]*">([A-Z]+-\d)</a>.*?</tr>', html, flags=re.S)}


def test_page_renders_rows_in_two_groups(monkeypatch):
    _patch(monkeypatch, ORDERS)
    from src.order_webhook import app
    html = app.test_client().get("/seller/settlement").get_data(as_text=True)
    assert 'class="st-strip"' in html and "예상 순이익 합계" in html and "정보 미입력" in html
    rows = _rows(html)
    assert set(rows) == {"DONE-1", "DONE-2", "NOCOST-1", "NOSALE-1", "HOLD-1"}, "취소된 주문은 목록에 없다"
    assert "GONE-1" not in html and "취소·반품·환불 요청 1건" in html
    need, done = html.split('id="st-need"', 1)[1].split('<tbody role="rowgroup">', 1)
    assert "확인이 필요한 주문 3건" in need and "순이익을 계산한 주문 2건" in done
    assert all(k in need for k in ("NOCOST-1", "NOSALE-1", "HOLD-1")) and "DONE-1" in done and "DONE-2" in done
    assert html.count('colspan="8"') == 2 and 'colspan="6"' in rows["HOLD-1"] and 'colspan="2"' in rows["NOCOST-1"]
    # 계산한 줄은 순이익과 마진율을, 못 낸 줄은 이유와 그 주문으로 가는 링크를 가진다.
    assert 'class="text-end st-net"' in rows["DONE-1"] and "st-pct" in rows["DONE-1"] and "st-fix" not in rows["DONE-1"]
    for oid, link in (("NOCOST-1", "원가 적으러 가기"), ("NOSALE-1", "주문에서 확인하기"), ("HOLD-1", "주문에서 확인하기")):
        assert "st-net" not in rows[oid] and link in rows[oid]
        assert re.search(r'href="/seller/orders\?[^"]*marketplace=coupang[^"]*search=' + oid + '"', rows[oid]), oid
    assert "분리배송 확인 필요" in rows["HOLD-1"] and "st-hold" in rows["HOLD-1"]
    # 원가 내역은 수집 상품에서 찾은 주문에만 — 직접 적은 원가에는 펼칠 것이 없다.
    assert '<details class="st-cost">' in rows["DONE-2"] and rows["DONE-2"].count('class="st-cost-i"') == 3
    assert "<details" not in rows["DONE-1"]
    assert "정보 미입력" in html and re.search(r'href="#st-need".*?>3<span class="st-unit">건', html, flags=re.S)


def test_cost_instruction_only_when_a_row_lacks_cost(monkeypatch):
    from src.order_webhook import app
    _patch(monkeypatch, ORDERS)
    html = app.test_client().get("/seller/settlement").get_data(as_text=True)
    assert "줄마다 적힌 이유를 확인해 주세요" in html and "구매 주소·원가 적기" in html
    _patch(monkeypatch, [o for o in ORDERS if o.to_dict()["order_id"] in ("DONE-1", "HOLD-1")])
    html = app.test_client().get("/seller/settlement").get_data(as_text=True)
    assert "줄마다 적힌 이유를 확인해 주세요" in html and "구매 주소·원가 적기" not in html, "보류뿐이면 원가를 적으라고 하지 않는다"
    # 안내에 적은 메뉴 이름은 주문 관리의 더보기 메뉴에 실제로 있는 이름이어야 한다.
    assert ">{{ tx('구매 주소·원가 적기') }}</button>" in Path("src/seller_console/templates/orders.html").read_text(encoding="utf-8")


# ── 브라우저에서 재 본다(헤드리스) ───────────────────────────────────────────
def _pw_ok():
    try:
        import playwright.sync_api  # noqa: F401
    except Exception:
        return False
    if glob.glob("/opt/pw-browsers/chromium-*/chrome-linux*/chrome"):
        return True
    cache = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or (Path.home() / ".cache" / "ms-playwright"))
    return cache.is_dir() and any(cache.glob("chromium-*"))


@pytest.fixture(scope="module")
def live():
    if not _pw_ok():
        pytest.skip("playwright/chromium 없음")
    import threading
    from playwright.sync_api import sync_playwright
    from werkzeug.serving import make_server
    mp = pytest.MonkeyPatch()
    _patch(mp, ORDERS * 3)          # 화면 높이를 넘겨야 「아래로 내려가는지」를 잴 수 있다
    from src.order_webhook import app
    srv = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch()
        except Exception as exc:    # 브라우저 파일은 있는데 못 띄우는 환경
            srv.shutdown(); mp.undo()
            pytest.skip(f"chromium 실행 불가: {exc}")
        yield browser, f"http://127.0.0.1:{srv.server_port}/seller/settlement"
        browser.close()
    srv.shutdown()
    mp.undo()


def _open(live, width, height=900, **kw):
    browser, url = live
    cx = browser.new_context(viewport={"width": width, "height": height}, locale="ko-KR", **kw)
    cx.route("**/*", lambda r: r.continue_() if r.request.url.startswith("http://127.0.0.1") else r.abort())
    pg = cx.new_page()
    pg.goto(url, wait_until="load")
    pg.wait_for_timeout(300)
    return cx, pg


@pytest.mark.parametrize("width", [320, 390, 768, 800, 1024, 1180, 1440])
def test_page_never_scrolls_sideways(live, width):
    cx, pg = _open(live, width)
    try:
        js = "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"
        assert pg.evaluate(js) <= 0, "닫힌 상태에서 화면이 옆으로 밀린다"
        pg.evaluate("() => document.querySelectorAll('details.st-cost').forEach(d => d.open = true)")
        assert pg.evaluate(js) <= 0, "원가 내역을 펼치면 화면이 옆으로 밀린다"
        # 띠의 숫자는 한 줄이다 — 금액이 자릿수 중간에서 갈라지면 잘못 읽는다.
        tall = pg.evaluate("""() => [...document.querySelectorAll('.st-strip .st-v > .st-unit')].map(u => u.parentElement)
            .filter(v => v.getBoundingClientRect().height > parseFloat(getComputedStyle(v).fontSize) * 1.6).map(v => v.innerText)""")
        assert not tall, tall
        if width < 1200:            # 표를 줄로 바꾼 너비에서는 표 안쪽 가로 스크롤도 없다
            assert pg.evaluate("() => { const t = document.querySelector('.st-page .table-responsive'); return t.scrollWidth - t.clientWidth }") <= 1
    finally:
        cx.close()


@pytest.mark.parametrize("width,height,mobile", [(1440, 900, False), (390, 844, True)])
def test_missing_info_link_really_scrolls_to_the_group(live, width, height, mobile):
    cx, pg = _open(live, width, height, is_mobile=mobile, has_touch=mobile)
    try:
        pg.evaluate("() => { document.querySelector('details.st-cost').open = true }")
        before = pg.evaluate("() => document.getElementById('st-need').getBoundingClientRect().top")
        assert before > 300, "시험 자료가 짧아 내려갈 곳이 없다"
        link = pg.locator("a.st-todo")
        link.tap() if mobile else link.click()
        pg.wait_for_timeout(1500)   # 부드러운 스크롤이 끝날 때까지
        top = pg.evaluate("() => document.getElementById('st-need').getBoundingClientRect().top")
        assert 0 <= top <= 140, f"「확인이 필요한 주문」이 위로 올라오지 않았다(top={top})"
        assert pg.evaluate("() => location.hash") == "#st-need"
        assert pg.evaluate("() => document.querySelector('details.st-cost').open"), "본문을 다시 받아 끼우면 펼친 내역이 닫힌다"
    finally:
        cx.close()


def test_phone_rows_keep_cost_label_and_value_on_one_line(live):
    cx, pg = _open(live, 390, 844, is_mobile=True, has_touch=True)
    try:
        got = pg.evaluate("""() => {
          const H = (sel) => [...new Set([...document.querySelectorAll(sel)].map(r => Math.round(r.getBoundingClientRect().height)))];
          const cell = document.querySelector('.st-row .st-m-cost:has(details)'), sum = cell.querySelector('summary');
          const hits = [];
          document.querySelectorAll('.st-row').forEach(tr => { const e = [...tr.querySelectorAll('a, summary')];
            for (let i = 0; i < e.length; i++) for (let j = i + 1; j < e.length; j++) { const a = e[i].getBoundingClientRect(), b = e[j].getBoundingClientRect();
              if (Math.min(a.right, b.right) - Math.max(a.left, b.left) > 0 && Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 0) hits.push(e[j].innerText) } });
          const small = [...document.querySelectorAll('.st-page a, .st-page summary, .st-page button, .st-page input')]
            .filter(e => { const r = e.getBoundingClientRect(); return r.width && (r.width < 43.5 || r.height < 43.5) }).map(e => e.innerText || e.id);
          return {done: H('.st-row:has(.st-net)'), wait: H('.st-row.st-wait'), cellH: cell.getBoundingClientRect().height,
                  lineH: parseFloat(getComputedStyle(cell).lineHeight), hits, small};
        }""")
        assert len(got["done"]) == 1 and len(got["wait"]) == 1, f"원가 내역이 있는 줄만 키가 다르다: {got}"
        assert got["done"][0] <= 104 and got["wait"][0] <= 104, f"폰에서 주문 하나는 네 줄이다(세 줄 + 주문번호 아래 상품명 한 줄 · 12-30): {got}"
        assert got["cellH"] <= got["lineH"] * 1.5, "「원가」 이름표와 값이 두 줄로 갈라졌다"
        assert not got["hits"], f"누르는 자리가 겹친다: {got['hits']}"
        assert not got["small"], f"44px보다 작은 누르는 자리: {got['small']}"
    finally:
        cx.close()
