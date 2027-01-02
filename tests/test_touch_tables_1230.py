"""tests/test_touch_tables_1230.py — 12-30 터치·표에서 남아 있던 세 가지가 다시 풀리지 않게.

증상(실측):
- 손가락으로 쓰는 화면에서 아이콘만 든 작은 단추(「×」)가 높이는 44px인데 폭이 36px였다.
- 주문 목록이 768~1199px에서 칸보다 300px쯤 넓어(820px: 835/528) 「운송장」·「처리」를 옆으로 밀어야 보였다.
- 소싱처 변화 표가 폰(390px)에서 화면의 세 배 폭(950/334)이라 「변화」·「변화 확인」이 화면 밖에 있었다.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CSS = (ROOT / "src/static/app.css").read_text(encoding="utf-8")
TPL = ROOT / "src/seller_console/templates"
MARK = "/* ── 12-30 터치·표 남은 것 세 가지"
NEW = CSS.split(MARK, 1)[1] if MARK in CSS else ""
MID = "(min-width: 768px) and (max-width: 1199.98px)"
PHONE = "(max-width: 767.98px)"


def _kst_stamp(day_time: str, year: int = 2026) -> str:
    """화면의 날짜 표기 — 올해면 「MM-DD HH:MM」, 다른 해면 앞에 연도가 붙는다(해가 바뀌어도 이 시험이 맞게)."""
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone(timedelta(hours=9)))
    return (f"{year}-" if now.year != year else "") + day_time


def _tpl(name: str) -> str:
    return (TPL / name).read_text(encoding="utf-8")


def _media(css: str, query: str) -> str:
    """그 조건의 @media 블록 몸통을 모두 이어 붙인다(중괄호 짝을 세어 끝을 찾는다)."""
    out = []
    for m in re.finditer(r"@media\s*" + re.escape(query) + r"\s*\{", css):
        depth, i = 1, m.end()
        while depth and i < len(css):
            depth += {"{": 1, "}": -1}.get(css[i], 0)
            i += 1
        out.append(css[m.end():i - 1])
    return "\n".join(out)


def _client(uid="tt1230"):
    from src.order_webhook import app
    c = app.test_client()
    with c.session_transaction() as s:
        s.update(user_id=uid, user_email=f"{uid}@example.com", user_role="seller")
    return c


# ── CSS · 템플릿 계약 ───────────────────────────────────────────────────────
def test_new_css_block_exists_once_and_keeps_house_rules():
    assert CSS.count(MARK) == 1 and NEW.strip()
    for banned in ("border-radius: 50%", "clip-path", "polygon(", "var(--line)", "tabular-nums", "!important", "position: fixed", "transition"):
        assert banned not in NEW, banned
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(", NEW)          # 색은 :root 토큰으로만


def test_icon_only_small_button_is_44_wide_on_touch_only():
    rule = "body .btn.btn-sm:has(> .bi:only-child) { min-width: var(--touch-min); }"
    assert rule in _media(NEW, "(pointer: coarse)")
    assert CSS.count(".btn-sm:has(> .bi:only-child)") == 1            # 마우스 PC용 규칙은 따로 없다
    assert "--touch-min: 44px" in CSS


def test_orders_table_turns_into_row_groups_below_1200():
    html = _tpl("orders.html")
    assert 'class="table table-hover table-sm mb-0 table-cards table-cards-lg pc-swiss-table"' in html
    assert """<span class="od-chk-all" aria-hidden="true">{{ tx('전체 선택') }}</span></label>""" in html   # 머리줄을 접어도 전체 선택은 남는다
    assert ".od-chk-all { display: none; }" in NEW                    # 표로 설 때는 글 없이 체크 칸만
    body = _media(NEW, MID)
    for part in ("th.od-check-col .od-chk-all { display: inline;",
                 "> tbody > tr { grid-template-columns: auto repeat(2, minmax(0, 1fr));",
                 '> td:is([data-label="상품"], [data-label="상태"]) { grid-column: 2; }',
                 '> td:is([data-label="금액"], [data-label="운송장"]) { grid-column: 3; }',
                 "> td.cardcell-actions { grid-column: 2 / -1;"):
        assert part in body, part
    for label in ("상품", "금액", "상태", "운송장"):                    # 이름표가 없으면 머리줄을 접었을 때 무슨 값인지 모른다
        assert f"data-label=\"{{{{ tx('{label}') }}}}\"" in html, label


def test_monitor_table_is_a_card_table_on_phones():
    html = _tpl("sourcing_monitor.html")
    assert '<table class="table table-hover align-middle mb-0 table-cards table-cards-lg mon-table">' in html   # 12-31: 768~1199px 줄 묶음 표시가 붙었다
    assert "pc-swiss-table" not in html                               # PC 표 문법(한 줄 말줄임)은 끌어오지 않는다
    for part in ('class="mon-prod cardcell-title"', 'data-label="소싱처"', 'data-label="수집가"', 'data-label="마지막 확인"',
                 'class="mon-change" data-label="변화"', 'class="cardcell-actions mon-actions"'):
        assert html.count(part) == 1, part
    body = _media(NEW, PHONE)
    for part in ("td.mon-prod.cardcell-title { display: block;", "td.mon-change[data-label] { flex-basis: 100%; }",
                 "td.mon-change > .pc-badge { white-space: normal;", "td.mon-actions { flex-wrap: wrap; }"):
        assert part in body, part
    for cls in ("mon-src", "mon-actions", "od-chk-all"):              # 새로 붙인 이름마다 규칙이 있다
        assert re.search(r"\." + cls + r"\b[^{}]*\{", CSS), cls


# ── 실브라우저 ──────────────────────────────────────────────────────────────
BROWSER = pytest.mark.skipif(not os.path.exists("/opt/pw-browsers/chromium") and not os.environ.get("KGP_REQUIRE_BROWSER"),
                             reason="브라우저 없음")


def _browser(client, width, act, fake=None, touch=False):
    """Flask 테스트 클라이언트를 브라우저 뒤에 세운다. 밖으로 나가는 요청은 빈 응답. `touch`면 손가락 기기(pointer: coarse)로 연다."""
    pytest.importorskip("playwright.sync_api")
    from urllib.parse import urlparse
    from playwright.sync_api import sync_playwright
    from tests._pw import launch_opts
    with sync_playwright() as p:
        b = p.chromium.launch(**launch_opts())
        pg = b.new_context(viewport={"width": width, "height": 900}, has_touch=touch, is_mobile=touch).new_page()
        pg.set_default_timeout(5000)

        def handle(route):
            q = route.request
            if (urlparse(q.url).hostname or "") != "kgp.test":
                return route.fulfill(status=200, body=b"")
            path = q.url.split("kgp.test", 1)[-1]
            canned = fake(q.method, path) if fake else None
            if canned is not None:
                return route.fulfill(status=200, content_type="application/json", body=json.dumps(canned))
            heads = {k: v for k, v in q.headers.items() if k in ("content-type", "x-csrf-token", "x-requested-with", "accept")}
            r = client.open(path, method=q.method, data=q.post_data_buffer, headers=heads)
            return route.fulfill(status=r.status_code, content_type=r.content_type or "text/plain", body=r.get_data())
        pg.route("**/*", handle)
        try:
            return act(pg)
        finally:
            b.close()


_ICON = """() => { const b = document.querySelector('.btn.btn-sm.kgp-hit-x'), r = b.getBoundingClientRect();
    return { coarse: matchMedia('(pointer: coarse)').matches, w: Math.round(r.width), h: Math.round(r.height),
             only: b.children.length === 1 && !b.textContent.trim(), over: document.documentElement.scrollWidth - innerWidth }; }"""


@BROWSER
@pytest.mark.parametrize("width,touch", [(390, True), (820, True), (1280, False)])
def test_icon_only_button_width_follows_the_pointer(width, touch):
    def act(pg):
        pg.goto("http://kgp.test/seller/listing/word-rules")
        return pg.evaluate(_ICON)
    got = _browser(_client(f"tt1230-ic{width}"), width, act, touch=touch)
    assert got["only"] and got["coarse"] is touch and got["over"] <= 0, got
    if touch:
        assert got["w"] >= 44 and got["h"] >= 44, got                  # 전에는 36x44
    else:
        assert got["w"] < 44 and got["h"] < 44, got                    # 마우스 PC는 촘촘한 그대로(36x36)


_TITLE = "캔버스 토트백 베이지 대형 사이즈 여행용 숄더백 방수 원단 지퍼 포켓 어깨끈 길이 조절"
_ORDERS = """() => { const w = document.querySelector('.od-list .table-responsive'), t = w.querySelector('table'), box = w.getBoundingClientRect();
    const vis = e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
    const rows = [...t.tBodies[0].rows];
    // 구매 주소 유무에 따라 소싱 링크와 대체 버튼 중 하나만 표시한다.
    const actions = rows.map(row => [...row.querySelectorAll('.od-tools > .btn')].filter(vis));
    const cells = rows.flatMap(r => [...r.cells]);          // 체크 칸은 44px 누름 자리가 칸 밖으로 나가게 그린 것이라 잘림 검사에서 뺀다
    const all = document.getElementById('ordersSelectAll'), txt = t.querySelector('.od-chk-all');
    const out = { sw: w.scrollWidth, cw: w.clientWidth, over: document.documentElement.scrollWidth - innerWidth,
        rowDisplay: getComputedStyle(rows[0]).display, heads: [...t.tHead.rows[0].cells].filter(vis).map(c => c.innerText.trim()),
        allText: vis(txt), allBox: vis(all),
        left: Math.min(...cells.map(c => Math.round(c.getBoundingClientRect().left - box.left))),
        right: Math.max(...cells.map(c => Math.round(c.getBoundingClientRect().right - box.right))),
        clipped: cells.filter(c => !c.classList.contains('cardcell-check') && c.scrollWidth > c.clientWidth + 1).map(c => c.dataset.label || c.className),
        labels: [...rows[0].querySelectorAll('td[data-label]')].map(c => [c.dataset.label, getComputedStyle(c, '::before').content, vis(c)]),
        text: rows.map(r => r.innerText.replace(/\\s+/g, ' ')),
        actions: actions.map(buttons => buttons.map(b => b.innerText.trim())),
        btnRight: Math.max(...actions.flat().map(b => Math.round(b.getBoundingClientRect().right - box.right))),
        btnH: Math.min(...actions.flat().map(b => Math.round(b.getBoundingClientRect().height))),
        rowH: Math.max(...rows.map(r => Math.round(r.getBoundingClientRect().height))) };
    all.click();
    out.checked = [...document.querySelectorAll('.order-row-chk')].filter(c => c.checked).length;
    return out; }"""


def _seed_orders(monkeypatch):
    from src.seller_console.orders import sheets_adapter
    db = sheets_adapter._InMemoryOrders()
    monkeypatch.setattr(sheets_adapter, "_order_backend", lambda: db)
    for i, (status, courier, no) in enumerate([("paid", "", ""), ("preparing", "", ""), ("shipped", "CJ대한통운", "123456789012")]):
        db.rows.append(dict(order_id=f"202612300000{i}", marketplace="smartstore" if i == 1 else "coupang", status=status,
                            placed_at="2026-12-29T16:01:00", total_krw="1239000", courier=courier, tracking_no=no,
                            source_url="https://shop.example.com/item/1" if i == 0 else "",
                            items_json=json.dumps([{"title": _TITLE, "qty": 1, "unit_price_krw": "1239000"}])))


@BROWSER
@pytest.mark.parametrize("width,touch", [(768, False), (820, True), (1024, False), (1100, False), (1199, False)])
def test_orders_list_fits_without_sideways_scroll_between_768_and_1199(monkeypatch, width, touch):
    _seed_orders(monkeypatch)
    from src.order_webhook import app

    def act(pg):
        pg.goto("http://kgp.test/seller/orders")
        return pg.evaluate(_ORDERS)
    got = _browser(app.test_client(), width, act, touch=touch)
    assert got["sw"] <= got["cw"] and got["over"] <= 0, got           # 전에는 820px에서 835/528
    assert got["left"] >= -1 and got["right"] <= 1 and got["btnRight"] <= 1 and not got["clipped"], got
    assert got["rowDisplay"] == "grid" and got["heads"] == ["전체 선택"] and got["allText"] and got["allBox"], got
    assert got["labels"] == [[k, f'"{k}"', True] for k in ("상품", "금액", "상태", "운송장")], got   # 접힌 머리줄 대신 값마다 이름표
    for i, row in enumerate(got["text"]):                             # 표에 있던 값이 하나도 빠지지 않는다
        for part in (f"202612300000{i}", _kst_stamp("12-30 01:01"), "캔버스 토트백", "1,239,000원", "더보기"):
            assert part in row, (part, row)
    assert "스마트스토어" in got["text"][1] and "상품준비중" in got["text"][1], got
    assert "CJ대한통운 123456789012" in got["text"][2] and "배송중" in got["text"][2], got
    assert got["checked"] == 3, got                                   # 「전체 선택」이 그대로 눌린다
    assert got["rowH"] <= 320, got                                    # 한 주문이 화면 반 장을 넘기지 않는다(로컬 실측 200px 안팎, CI 글꼴 여유)
    assert got["actions"][0] == ["소싱처에서 주문", "더보기"], got["actions"]
    assert got["actions"][1] in (["운송장 입력", "더보기"], ["상태 관리", "더보기"]), got["actions"]
    assert got["actions"][2] == ["상태 관리", "더보기"], got["actions"]
    if touch:
        assert got["btnH"] >= 44, got


@BROWSER
def test_orders_list_is_still_a_plain_table_from_1200(monkeypatch):
    _seed_orders(monkeypatch)
    from src.order_webhook import app

    def act(pg):
        pg.goto("http://kgp.test/seller/orders")
        return pg.evaluate(_ORDERS)
    got = _browser(app.test_client(), 1280, act)
    assert got["rowDisplay"] == "table-row" and len(got["heads"]) == 7 and not got["allText"] and got["allBox"], got
    assert all(c in ("none", "normal") for _, c, _ in got["labels"]), got   # PC 표에는 이름표가 붙지 않는다
    assert got["sw"] <= got["cw"] and got["over"] <= 0 and got["checked"] == 3, got


_STATUS = "확인 불가 (봇 차단/네트워크/비표준 페이지)"
_MONITOR = """() => { const t = document.querySelector('main table'), w = t.closest('.table-responsive'), rows = [...t.tBodies[0].rows];
    const vis = e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
    const rect = e => { const r = e.getBoundingClientRect(); return [Math.round(r.left), Math.round(r.right), Math.round(r.height)]; };
    return { sw: w.scrollWidth, cw: w.clientWidth, over: document.documentElement.scrollWidth - innerWidth,
        rowDisplay: getComputedStyle(rows[0]).display, head: vis(t.tHead),
        cells: Math.max(...rows.flatMap(r => [...r.cells]).map(c => Math.round(c.getBoundingClientRect().right))),
        labels: [...rows[0].querySelectorAll('td[data-label]')].map(c => [c.dataset.label, getComputedStyle(c, '::before').content]),
        text: rows[0].innerText.replace(/\\s+/g, ' '), badge: rect(rows[0].querySelector('.mon-change .pc-badge')),
        title: rect(rows[0].querySelector('.mon-title')), btn: rows.map(r => rect(r.querySelector('.mon-check-btn'))),
        link: rect(rows[0].querySelector('.mon-src a')) }; }"""


def _seed_monitor(uid):
    from src.seller_console import collect_history_store as ch
    for n in range(2):
        ch.append(source="extension", url=f"https://www.example-shop-with-a-long-name.com/products/tote-{n}", title=_TITLE,
                  image="", price="58.00", currency="USD", seller_id=uid,
                  extra={"monitor": {"summary": _STATUS, "change": "unknown", "checked_at": "2026-12-29T10:00:00"}})


@BROWSER
@pytest.mark.parametrize("width", [360, 390])
def test_monitor_rows_are_cards_on_phones_and_the_check_button_is_reachable(width):
    uid = f"tt1230-mon{width}"
    _seed_monitor(uid)
    asked = []

    def fake(method, path):
        if method == "POST" and path.startswith("/seller/sourcing/monitor/check"):
            asked.append(path)
            return {"results": [{"change": "none", "summary": "변화 없음", "checked_kst": "2026-12-30 10:00 KST"}]}
        return None

    def act(pg):
        pg.goto("http://kgp.test/seller/sourcing/monitor")
        before = pg.evaluate(_MONITOR)
        pg.locator("tbody tr").first.locator(".mon-check-btn").tap()
        pg.wait_for_function("document.querySelector('tbody tr .mon-checked').textContent.includes('12-30')")
        after = pg.evaluate("""() => { const r = document.querySelector('main table').tBodies[0].rows[0]; return r.innerText.replace(/\\s+/g, ' '); }""")
        return before, after
    got, after = _browser(_client(uid), width, act, fake=fake, touch=True)
    assert got["sw"] <= got["cw"] and got["over"] <= 0 and got["cells"] <= width, got       # 전에는 390px에서 950/334
    assert got["rowDisplay"] == "flex" and not got["head"], got
    assert got["labels"] == [[k, f'"{k}"'] for k in ("소싱처", "수집가", "마지막 확인", "변화")], got
    for part in ("캔버스 토트백 베이지", "www.example-shop-with-a-long-name.com", "58.00 USD", _kst_stamp("12-29 19:00"), "쇼핑몰이 자동 확인을 막았거나 연결이 끊겼어요. 잠시 뒤 다시 확인해 주세요.", "변화 확인"):
        assert part in got["text"], (part, got["text"])
    assert 0 <= got["badge"][0] and got["badge"][1] <= width and got["badge"][2] <= 80, got   # 긴 상태 글이 화면 안에서 꺾인다
    assert got["title"][1] <= width and got["title"][2] >= 44 and got["link"][1] <= width and got["link"][2] >= 44, got
    assert len(got["btn"]) == 2 and all(0 <= left and right <= width and h >= 44 for left, right, h in got["btn"]), got
    assert len(asked) == 1 and "변화 없음" in after and "2026-12-30 10:00" in after and _STATUS not in after, after   # 카드에서도 단추가 제 줄을 고친다


@BROWSER
def test_monitor_stays_a_table_on_desktop():
    uid = "tt1230-mon1280"
    _seed_monitor(uid)

    def act(pg):
        pg.goto("http://kgp.test/seller/sourcing/monitor")
        return pg.evaluate(_MONITOR)
    got = _browser(_client(uid), 1280, act)
    assert got["rowDisplay"] == "table-row" and got["head"] and got["sw"] <= got["cw"] and got["over"] <= 0, got
    assert all(c in ("none", "normal") for _, c in got["labels"]), got
