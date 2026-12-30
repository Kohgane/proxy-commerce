"""tests/test_audit_p1_1229.py — 12-29 화면 점검(P1 13건)에서 고친 것이 다시 풀리지 않게.

증상(1200·390 실측):
- 폰에서 「더보기」·「상세페이지 꾸미기」·경쟁사 표·연결 키 표가 화면 밖으로 나가 단추를 누를 수 없었다.
- PC 1200px에서 소싱처 변화 표·소싱처 안내 표·주문 목록 표가 카드보다 넓어 끝 칸이 잘렸다.
- 못 누르는 「배송중으로 기록」이 누를 수 있는 단추보다 진했고, 잠긴 이유가 화면에 없었다.
- 폰에서 가격 「미리보기」를 눌러도 결과가 화면 아래에 생겨 아무 일도 없는 것처럼 보였다.
- 마켓 계정을 빈 칸으로 저장해도 「coupang 연동 정보를 저장했어요.」가 떴다.
- 기본으로 들어 있는 허용 이름에도 「빼기」가 있었는데 눌러도 안 빠졌다.
- 앱 바로가기 「CS 인박스」가 일반 셀러에게는 열 수 없는 화면이었다.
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
STATIC = ROOT / "src/seller_console/static"


def _tpl(name: str) -> str:
    return (TPL / name).read_text(encoding="utf-8")


def _client(uid="ap1229"):
    from src.order_webhook import app
    c = app.test_client()
    with c.session_transaction() as s:
        s.update(user_id=uid, user_email=f"{uid}@example.com", user_role="seller")
    return c


def _media_blocks(query: str) -> str:
    """그 조건의 @media 블록 몸통을 모두 이어 붙인다(중괄호 짝을 세어 끝을 찾는다)."""
    out = []
    for m in re.finditer(r"@media\s*" + re.escape(query) + r"\s*\{", CSS):
        depth, i = 1, m.end()
        while depth and i < len(CSS):
            depth += {"{": 1, "}": -1}.get(CSS[i], 0)
            i += 1
        out.append(CSS[m.end():i - 1])
    return "\n".join(out)


# ── CSS 계약 ────────────────────────────────────────────────────────────────
def test_history_more_tools_wrap_only_on_the_details_element():
    # 행의 「…」 단추도 ch-more라 details로 좁혀야 한다
    m = re.search(r"^details\.ch-more\[open\]\s*\{([^}]*)\}", CSS, re.M)
    assert m, "열린 「더보기」가 한 줄을 통째로 쓰는 규칙이 없다"
    for part in ("flex: 1 1 100%", "min-width: 0", "white-space: normal"):
        assert part in m.group(1), part
    assert not re.search(r"^\.ch-more\[open\]", CSS, re.M)
    # 넓은 PC에서는 도구가 첫 줄에 들어간다 — 거기서도 한 줄을 통째로 쓰면 「더보기」가 아래로 내려가 같은 자리를 다시 눌러도 안 닫힌다
    assert CSS.count("details.ch-more[open]") == 1 and m.group(0) in _media_blocks("(max-width: 74.99rem)")


def test_source_guide_note_column_no_longer_forces_the_table_wide():
    m = re.search(r"\.gs-table > tbody > tr > td:last-child \{ min-width: ([\d.]+)rem; \}", CSS)
    assert m and float(m.group(1)) <= 10, m and m.group(0)


def test_monitor_status_badge_wraps_on_desktop_only():
    rule = ".mon-change .pc-badge { white-space: normal;"
    assert rule in _media_blocks("(min-width: 48rem)")
    assert CSS.count(".mon-change .pc-badge") == 1                # 폰에서는 꺾지 않는다(칸이 세로로 선다)
    # 꺾이는 폭에서는 칸에 바닥 폭이 있어야 한다 — 없으면 768~1100px에서 상태 글이 한 글자씩 선다
    assert re.search(r"\.mon-change \{ min-width: \d+rem; \}", _media_blocks("(min-width: 48rem)"))


def test_card_title_with_a_second_line_is_not_clamped_on_phones():
    rule = ".table-cards.pc-swiss-table > tbody > tr > td.cardcell-title:has(> small) { display: block; overflow: visible; }"
    body = _media_blocks("(max-width: 767.98px)")
    assert rule in body and body.index(rule) > body.index("-webkit-line-clamp: 2")   # 두 줄 자르기보다 뒤에 와야 이긴다


def test_pricing_preview_card_stops_below_the_top_bar():
    assert "#simulateResult { scroll-margin-top: calc(var(--topbar-h) + var(--space-4)); }" in CSS


def test_orders_table_fits_mid_width_desktop():
    body = _media_blocks("(min-width: 48rem) and (max-width: 87.5rem)")
    assert re.search(r'\.od-page \.pc-action-table td\.od-product\[data-label="상품"\] \{ width: auto; min-width: 6rem; \}', body)
    assert re.search(r"\.od-page \.od-list \.table > :not\(caption\) > \* > \* \{ padding-inline: \.35rem; \}", body)


def test_locked_ghost_button_looks_locked():
    m = re.search(r"\.btn-ghost:disabled:not\(\.pc-btn-loading\),\s*\.btn-ghost\.disabled \{([^}]*)\}", CSS)
    assert m, "잠긴 보조 버튼 규칙이 없다"
    assert "color: var(--text-muted)" in m.group(1) and "opacity: .5" in m.group(1)


# ── 템플릿·스크립트 계약 ────────────────────────────────────────────────────
def test_collect_preview_log_and_market_presets():
    html = _tpl("collect_preview.html")
    assert '<td class="text-muted text-end text-nowrap" data-role="field-source">{{ f.source }}</td>' in html   # 관리자에게만 그린다
    assert '<div class="d-flex flex-wrap gap-1" role="group" id="dpMarketPresets">' in html
    assert 'btn-group btn-group-sm" role="group" id="dpMarketPresets"' not in html
    assert "#dpMarketPresets [data-market]" in html               # 고르는 스크립트는 그대로


def test_pricing_preview_brings_the_result_into_view():
    html = _tpl("pricing_rules.html")
    start = html.index("getElementById('btnSimulate').addEventListener")
    block = html[start:html.index("getElementById('scopeType')", start)]
    assert "el.scrollIntoView(" in block and "prefers-reduced-motion" in block
    assert block.count("reveal();") == 2                          # 계산 시작할 때 + 결과를 그린 뒤
    assert block.rindex("reveal();") > block.rindex("body.innerHTML = html;")


def test_tokens_table_can_scroll_sideways():
    html = _tpl("personal_tokens.html")
    head = html[:html.index('id="tokSelectAll"')]
    wrap = head.rindex('<div class="op-card-body')
    assert head[wrap:].startswith('<div class="op-card-body p-0 table-responsive">')
    assert '<table class="table table-hover mb-0 text-nowrap">' in head[wrap:]


def test_orders_hint_says_why_ship_button_is_locked():
    js = (STATIC / "orders.js").read_text(encoding="utf-8")
    assert '(shipBlockNote(selectedOrders) || kt("「배송중으로 기록」은 배송중으로 바꿀 수 있는 주문만 골랐을 때 눌러져요"))' in js
    assert 'const shipLockNote =' in js
    assert '나머지 송장을 등록할 수 있습니다.", { count: blocked }) + shipLockNote;' in js
    assert 'allowedStatuses.map(orderStatusName).join(", ") }) + shipLockNote;' in js


def test_markets_connect_save_messages_in_both_languages():
    html = _tpl("markets_connect.html")
    assert "연동 정보를 저장했어요" not in html                   # 영어 id(coupang)가 그대로 나오던 옛 문장
    assert "const hasSeller = st.has_seller_credentials !== undefined" in html
    assert "if (!Object.keys(payload.values).length) { pcToast(dc.hidden ? '{{ tx('필수 칸(* 표시)을 먼저 채워 주세요.') }}' : '{{ tx('바꾼 내용이 없어요.') }}', 'warning'); return; }" in html
    assert "dc.hidden = !hasSeller;" in html and "dc.hidden = false;" not in html
    for text in ("{{ tx('필수 칸(* 표시)을 먼저 채워 주세요.') }}",
                 "kt('{market} 정보를 저장했어요.', {market: name})",
                 "kt('{market} 정보를 저장했어요. 아직 필수 칸이 비어 있어요.', {market: name})",
                 "`${name} 정보를 저장했어요.`", "`${name} 정보를 저장했어요. 아직 필수 칸이 비어 있어요.`"):
        assert text in html, text
    cat = json.loads((ROOT / "src/seller_console/locale/en/markets_connect.json").read_text(encoding="utf-8"))
    assert "{market} 연동 정보를 저장했어요." not in cat
    for key in ("{market} 정보를 저장했어요.", "{market} 정보를 저장했어요. 아직 필수 칸이 비어 있어요.", "필수 칸(* 표시)을 먼저 채워 주세요.",
                "바꾼 내용이 없어요."):
        assert cat.get(key) and not re.search(r"[가-힣\"'\\<>]", cat[key]), key


# ── 서버 응답 ───────────────────────────────────────────────────────────────
def test_competitor_table_is_a_card_table_on_phones(monkeypatch, tmp_path):
    monkeypatch.setenv("COMPETITOR_SCRAPE_FALLBACK_PATH", str(tmp_path / "competitor_prices.jsonl"))
    c = _client("ap1229-comp")
    r = c.post("/seller/pricing/competitors", json={"product_id": "coupang:12345", "name": "스테인리스 보온 텀블러",
                                                    "url": "https://www.coupang.com/vp/products/1"})
    assert r.status_code == 201, r.get_data(as_text=True)
    html = c.get("/seller/pricing/competitors").get_data(as_text=True)
    assert '<table class="table table-sm table-hover mb-0 table-cards pc-swiss-table">' in html
    row = html[html.index("<tbody>"):html.index("</tbody>")]
    assert 'class="align-middle text-break cardcell-title"' in row
    assert 'class="align-middle" data-label="경쟁사"' in row
    assert 'class="align-middle cardcell-actions"' in row


def test_remove_button_only_on_names_the_seller_added():
    from src.services import risk_gate as R
    built_in = sorted(R.tokens().get("allow") or [])
    mine = "점검용허용이름1229"
    c = _client("ap1229-risk")
    try:
        assert c.post("/seller/settings/risk-allow", json={"label": mine, "on": True}).get_json()["ok"]
        if built_in:
            R.confirm_allow(built_in[0], True)
            assert built_in[0] not in R.own_allowlist()           # 저장 목록에 기본 이름이 중복돼도 빼기 버튼을 내지 않는다
        assert R.own_allowlist() >= {mine} and not (R.own_allowlist() & set(built_in) - {mine})
        html = c.get("/seller/settings").get_data(as_text=True)
        chips = {re.sub(r"\s+", " ", re.sub(r"<button.*", "", body, flags=re.S)).strip(): "<button" in body
                 for body in re.findall(r'data-role="risk-allowed">(.*?)</span>', html, re.S)}
        assert chips.get(mine) is True, chips
        for name in built_in:
            assert chips.get(name) is False, (name, chips)        # 기본 이름은 이름표만 — 눌러도 안 빠지는 「빼기」를 내지 않는다
    finally:
        if built_in:
            R.confirm_allow(built_in[0], False)
        c.post("/seller/settings/risk-allow", json={"label": mine, "on": False})
    after = c.get("/seller/settings").get_data(as_text=True)
    assert mine not in after and mine not in R.own_allowlist()


def test_own_allowlist_survives_a_broken_store(monkeypatch):
    from src.services import risk_gate as R

    def boom():
        raise RuntimeError("store down")
    monkeypatch.setattr(R, "_state", boom)
    assert R.own_allowlist() == set()


def test_app_shortcuts_open_for_an_ordinary_seller():
    a = (STATIC / "manifest.webmanifest").read_bytes()
    assert a == (STATIC / "manifest.json").read_bytes()           # 두 파일은 같은 내용
    shortcuts = json.loads(a.decode("utf-8"))["shortcuts"]
    urls = [s["url"] for s in shortcuts]
    assert "/seller/cs/inbox" not in urls and "/seller/returns/inbox" in urls
    assert {"name": "반품·환불·교환", "url": "/seller/returns/inbox", "description": "반품·환불·교환 요청 보기"} in shortcuts
    c = _client("ap1229-pwa")
    for s in shortcuts:
        assert c.get(s["url"]).status_code == 200, s


# ── 실브라우저 ──────────────────────────────────────────────────────────────
BROWSER = pytest.mark.skipif(not os.path.exists("/opt/pw-browsers/chromium") and not os.environ.get("KGP_REQUIRE_BROWSER"),
                             reason="브라우저 없음")
_OVER = "() => document.documentElement.scrollWidth - innerWidth"


def _browser(client, width, act, fake=None):
    """Flask 테스트 클라이언트를 브라우저 뒤에 세운다. 밖으로 나가는 요청은 빈 응답. `fake(method, path)`가 값을 주면 그 JSON으로 답한다."""
    pytest.importorskip("playwright.sync_api")
    from urllib.parse import urlparse
    from playwright.sync_api import sync_playwright
    from tests._pw import launch_opts
    with sync_playwright() as p:
        b = p.chromium.launch(**launch_opts())
        pg = b.new_context(viewport={"width": width, "height": 900}).new_page()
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


@BROWSER
def test_empty_market_save_warns_and_names_the_market_in_korean(monkeypatch, tmp_path):
    from src.seller_console import market_credentials as mc
    monkeypatch.setattr(mc, "_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(mc, "_pg_links", lambda: None)
    monkeypatch.setenv("ELEVENST_API_KEY", "srv-only-key-for-test")
    answers = []                                                  # 비어 있으면 진짜 서버가 답한다

    def fake(method, path):
        return answers.pop(0) if method == "POST" and path.startswith("/seller/markets/connect/") and answers else None

    # 12-31: 결과는 구석 알림이 아니라 드로어 안 단추 줄 위에 적힌다(알림이 닫기 단추를 가렸다) — 같은 문장·같은 색 구분을 그 자리에서 읽는다.
    def act(pg):
        pg.goto("http://kgp.test/seller/markets/connect")
        pg.evaluate("() => { mcSelect('coupang'); mcOpenDrawer('coupang'); }")
        form = "(() => [...document.querySelectorAll('#mcDrawer form')].find(f => f.offsetParent))()"
        out = []
        for fill, canned in (
            ("", None),
            ("test-key", {"ok": True, "status": {"connected": True, "has_seller_credentials": True, "fields": [{"has_value": True}]}}),
            ("test-key", {"ok": True, "status": {"connected": False, "has_seller_credentials": True, "fields": [{"has_value": True}, {"has_value": False}]}}),
        ):
            if canned:
                answers.append(canned)
            pg.evaluate("() => document.querySelectorAll('#mcDrawer [data-role=save-result]').forEach(t => { t.className = 'mc-say d-none'; t.replaceChildren(); })")
            pg.evaluate(f"() => {{ const f = {form}; const inp = f.querySelector('input[name]'); if (inp) inp.value = {json.dumps(fill)}; f.querySelector('[data-action=save]').click(); }}")
            pg.locator("#mcDrawer [data-role=save-result]:not(.d-none)").first.wait_for(state="visible")
            out.append(pg.evaluate("() => { const t = document.querySelector('#mcDrawer [data-role=save-result]:not(.d-none)'); const f = %s; const s = f.querySelector('[data-action=save]');"
                                   " return [t.innerText.trim().split('\\n')[0], t.className.includes('warning'), t.className.includes('success'),"
                                   " f.querySelector('[data-action=disconnect]').hidden, s.disabled]; }" % form))
        # 서버 기본값만 있는 마켓(elevenst)에서도 빈 저장은 경고하고 연결 해제 버튼이 생기지 않는다
        pg.evaluate("() => { mcSelect('elevenst'); mcOpenDrawer('elevenst'); document.querySelectorAll('#mcDrawer [data-role=save-result]').forEach(t => { t.className = 'mc-say d-none'; t.replaceChildren(); }); }")
        pg.evaluate(f"() => {{ const f = {form}; f.querySelectorAll('input[name]').forEach(el => {{ el.value = ''; }}); f.querySelector('[data-action=save]').click(); }}")
        pg.locator("#mcDrawer [data-role=save-result]:not(.d-none)").first.wait_for(state="visible")
        srv_empty = pg.evaluate("() => { const t = document.querySelector('#mcDrawer [data-role=save-result]:not(.d-none)'); const f = %s; const s = f.querySelector('[data-action=save]');"
                                " return [t.innerText.trim().split('\\n')[0], t.className.includes('warning'), t.className.includes('success'),"
                                " f.querySelector('[data-action=disconnect]').hidden, s.disabled]; }" % form)
        out.append(srv_empty)
        # 이미 키를 저장한 마켓: 비밀 칸은 늘 빈 채로 그려진다 — 그대로 다시 저장해도 「필수 칸을 채우라」고 하지 않는다
        read = ("() => { const t = document.querySelector('#mcDrawer [data-role=save-result]:not(.d-none)'); const f = %s; const s = f.querySelector('[data-action=save]');"
                " return [t.innerText.trim().split('\\n')[0], t.className.includes('warning'), t.className.includes('success'),"
                " f.querySelector('[data-action=disconnect]').hidden, s.disabled]; }" % form)
        for fill, canned in (("test-key", {"ok": True, "status": {"connected": True, "has_seller_credentials": True, "fields": [{"has_value": True}]}}),
                             ("", None)):
            if canned:
                answers.append(canned)
            pg.evaluate("() => document.querySelectorAll('#mcDrawer [data-role=save-result]').forEach(t => { t.className = 'mc-say d-none'; t.replaceChildren(); })")
            pg.evaluate(f"() => {{ const f = {form}; f.querySelectorAll('input[name]').forEach(el => {{ el.value = {json.dumps(fill)}; }}); f.querySelector('[data-action=save]').click(); }}")
            pg.locator("#mcDrawer [data-role=save-result]:not(.d-none)").first.wait_for(state="visible")
            out.append(pg.evaluate(read))
        assert not answers                                        # 빈 저장은 서버에 보내지 않는다(준비한 답은 키를 넣은 저장이 썼다)
        return out
    empty, saved, partial, srv_empty, key_saved, unchanged = _browser(_client("ap1229-mc"), 390, act, fake)
    assert key_saved == ["11번가 정보를 저장했어요.", False, True, False, False], key_saved
    assert unchanged == ["바꾼 내용이 없어요.", True, False, False, False], unchanged             # 「연결 해제」는 그대로 남는다
    assert empty == ["필수 칸(* 표시)을 먼저 채워 주세요.", True, False, True, False], empty     # 「연결 해제」가 생기지 않고 저장 버튼은 다시 눌린다
    assert saved == ["쿠팡 정보를 저장했어요.", False, True, False, False], saved               # coupang이 아니라 마켓 이름
    assert partial == ["쿠팡 정보를 저장했어요. 아직 필수 칸이 비어 있어요.", True, False, False, False], partial
    assert srv_empty == ["필수 칸(* 표시)을 먼저 채워 주세요.", True, False, True, False], srv_empty


@BROWSER
def test_orders_table_fits_at_1200_and_locked_bulk_button_explains_itself(monkeypatch):
    from src.seller_console.orders import sheets_adapter
    db = sheets_adapter._InMemoryOrders()
    monkeypatch.setattr(sheets_adapter, "_order_backend", lambda: db)
    title = "캔버스 토트백 베이지 대형 사이즈 여행용 숄더백"
    for i, (status, courier, no) in enumerate([("paid", "", ""), ("preparing", "", ""), ("shipped", "CJ대한통운", "123456789012")]):
        db.rows.append(dict(order_id=f"202612290000{i}", marketplace="coupang", status=status, placed_at="2026-12-28T16:01:00",
                            total_krw="39000", courier=courier, tracking_no=no,
                            items_json=json.dumps([{"title": title, "qty": 1, "unit_price_krw": "39000"}])))

    def act(pg):
        pg.goto("http://kgp.test/seller/orders")
        box = pg.evaluate("""() => { const w = document.querySelector('.od-list .table-responsive'), card = w.closest('.op-card').getBoundingClientRect();
            return { sw: w.scrollWidth, cw: w.clientWidth, card: Math.round(card.right),
                     right: Math.max(...[...w.querySelectorAll('tbody .od-tools > button')].map(b => Math.round(b.getBoundingClientRect().right))) }; }""")
        pg.evaluate("""() => document.querySelectorAll('.order-row-chk').forEach(c => { if (['2026122900000', '2026122900001'].includes(c.dataset.orderId)) c.click(); })""")
        look = pg.evaluate("""() => Object.fromEntries(['bulkShipButton', 'bulkStatusButton'].map(id => { const e = document.getElementById(id), s = getComputedStyle(e);
            return [id, [e.disabled, s.opacity]]; }))""")
        return box, look, pg.locator("#bulkActionHint").inner_text(), pg.evaluate(_OVER)
    from src.order_webhook import app
    box, look, hint, over = _browser(app.test_client(), 1200, act)
    assert box["sw"] <= box["cw"] and box["right"] <= box["card"], box          # 「더보기」가 카드 안에서 끝난다
    assert look == {"bulkShipButton": [True, "0.5"], "bulkStatusButton": [False, "1"]}, look
    assert "결제완료 1건은 먼저 ‘상품준비중’으로 바꿔야 배송중으로 기록할 수 있어요" in hint      # 12-31: 어느 주문이 막는지 짚는다
    assert over <= 0


@BROWSER
def test_phone_tables_keep_their_buttons_reachable_at_390(monkeypatch, tmp_path):
    monkeypatch.setenv("COMPETITOR_SCRAPE_FALLBACK_PATH", str(tmp_path / "competitor_prices.jsonl"))
    c = _client("ap1229-ph")
    assert c.post("/seller/pricing/competitors", json={"product_id": "coupang:777", "name": "스테인리스 보온 텀블러 500ml 대용량",
                                                       "url": "https://www.coupang.com/vp/products/2"}).status_code == 201
    long_name = "스테인리스 진공 단열 보온 보냉 텀블러 손잡이 빨대 뚜껑 포함 사무실 캠핑 차량용 대용량 900ml 무광 블랙 선물 세트"
    assert c.post("/seller/pricing/competitors", json={"product_id": "coupang:12345", "name": long_name,
                                                       "url": "https://www.coupang.com/vp/products/3"}).status_code == 201
    assert c.post("/seller/me/tokens/generate", json={"scopes": ["collect.write"], "expires_days": 365}).get_json()["ok"]

    def act(pg):
        pg.goto("http://kgp.test/seller/pricing/competitors")
        comp = pg.evaluate("""() => { const t = document.querySelector('table.table-cards'), w = t.closest('.table-responsive');
            return { sw: w.scrollWidth, cw: w.clientWidth, over: document.documentElement.scrollWidth - innerWidth,
                     btn: [...t.querySelectorAll('tbody button')].map(b => { const r = b.getBoundingClientRect(); return [Math.round(r.left), Math.round(r.right), Math.round(r.height)]; }),
                     num: [...t.querySelectorAll('td.cardcell-title')].map(td => { const s = td.querySelector('small'), a = td.getBoundingClientRect(), r = s.getBoundingClientRect();
                         const hit = document.elementFromPoint(r.left + 4, r.top + r.height / 2);
                         return [s.innerText.trim(), Math.round(r.bottom) <= Math.round(a.bottom), s.contains(hit), Math.round(td.querySelector('strong').getBoundingClientRect().height)]; }) }; }""")
        pg.goto("http://kgp.test/seller/me/tokens")
        tok = pg.evaluate("""() => { const t = document.querySelector('#tokSelectAll').closest('table'), w = t.parentElement;
            const before = [...t.querySelectorAll('thead th')].map(h => Math.round(h.getBoundingClientRect().height));
            w.scrollLeft = 9999; const b = [...t.querySelectorAll('tbody button')].pop(); b.scrollIntoView({block: 'center', behavior: 'instant'});
            const r = b.getBoundingClientRect(), hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
            return { ox: getComputedStyle(w).overflowX, scrolled: w.scrollLeft > 0, head: Math.max(...before), right: Math.round(r.right),
                     hit: hit === b || b.contains(hit), over: document.documentElement.scrollWidth - innerWidth }; }""")
        return comp, tok
    comp, tok = _browser(c, 390, act)
    assert comp["sw"] <= comp["cw"] and comp["over"] <= 0, comp
    assert len(comp["btn"]) >= 2 and all(0 <= left and right <= 390 and h >= 44 for left, right, h in comp["btn"]), comp
    assert sorted(n[0] for n in comp["num"]) == ["coupang:12345", "coupang:777"] and all(inside and seen for _, inside, seen, _ in comp["num"]), comp   # 이름이 길어도 상품 번호가 잘리지 않는다
    assert max(n[3] for n in comp["num"]) > 40, comp                                            # 긴 이름이 실제로 여러 줄이었다
    assert tok["ox"] == "auto" and tok["scrolled"] and tok["hit"] and tok["right"] <= 390, tok   # 옆으로 밀면 「삭제」가 눌린다
    assert tok["head"] < 60, tok                                                                # 머리글이 한 글자씩 세로로 서지 않는다
    assert tok["over"] <= 0


@BROWSER
@pytest.mark.parametrize("width", [768, 1024, 1200])
def test_monitor_status_badge_keeps_a_readable_width_on_narrow_desktop(width):
    from src.seller_console import collect_history_store as ch
    uid = f"ap1229-mon{width}"
    status = "확인 불가 (봇 차단/네트워크/비표준 페이지)"
    for n in range(2):
        ch.append(source="extension", url=f"https://www.example-shop.com/products/tote-{n}", title="캔버스 토트백 베이지 대형 사이즈 여행용 숄더백",
                  image="", price="58.00", currency="USD", seller_id=uid,
                  extra={"monitor": {"summary": status, "change": "unknown", "checked_at": "2026-12-29T10:00:00"}})

    def act(pg):
        pg.goto("http://kgp.test/seller/sourcing/monitor")
        return pg.evaluate("""() => { const t = document.querySelector('main table'), w = t.closest('.table-responsive') || t.parentElement, row = t.tBodies[0].rows[0];
            const b = row.querySelector('.mon-change .pc-badge').getBoundingClientRect(), btn = row.querySelector('.mon-check-btn').getBoundingClientRect();
            return { text: row.querySelector('.mon-change .pc-badge').innerText.trim(), sw: w.scrollWidth, cw: w.clientWidth, row: Math.round(row.getBoundingClientRect().height),
                     badge: [Math.round(b.width), Math.round(b.height)], btn: Math.round(btn.right), box: Math.round(w.getBoundingClientRect().right),
                     over: document.documentElement.scrollWidth - innerWidth }; }""")
    got = _browser(_client(uid), width, act)
    # 6차 손질: 저장된 사유 원문 대신 판매자가 할 일을 적는다
    assert got["text"] == "쇼핑몰이 자동 확인을 막았거나 연결이 끊겼어요. 잠시 뒤 다시 확인해 주세요.", got
    assert got["badge"][0] >= 80 and got["badge"][1] <= 80, got                      # 한 글자씩 세로로 서지 않는다(전에는 33x274, 줄 291px)
    # 12-31: 1200px 아래에서는 표가 아니라 줄 묶음으로 선다(값이 여러 줄로 쌓인다) — 대신 칸 밖으로 나가지 않는다.
    assert (got["row"] <= 110) if width >= 1200 else (got["sw"] <= got["cw"] and got["row"] <= 460), got
    assert got["over"] <= 0, got
    if width >= 1200:
        assert got["sw"] <= got["cw"] and got["btn"] <= got["box"], got                 # 넓은 PC에서는 표가 카드 안에서 끝난다


@BROWSER
@pytest.mark.parametrize("width", [1200, 390])
def test_history_more_tools_open_without_moving_the_label_on_wide_desktop(width):
    from src.seller_console import collect_history_store as ch
    uid = f"ap1229-more{width}"
    ch.append(source="extension", url="https://www.example-shop.com/products/canvas-tote", title="캔버스 토트백 베이지",
              image="", price="58.00", currency="USD", seller_id=uid, extra={"title_ko": "캔버스 토트백 베이지"})

    def act(pg):
        pg.goto("http://kgp.test/seller/collect/history")
        top = "() => Math.round(document.querySelector('details.ch-more > summary').getBoundingClientRect().top)"
        before = pg.evaluate(top)
        pg.locator("details.ch-more > summary").first.click()
        opened = pg.evaluate("""() => { const d = document.querySelector('details.ch-more'), card = d.parentElement.getBoundingClientRect();
            const tools = [...d.querySelectorAll('a, button, label')].filter(e => e.offsetParent);
            return { open: d.open, n: tools.length, right: Math.max(...tools.map(e => Math.round(e.getBoundingClientRect().right))), card: Math.round(card.right),
                     hit: tools.every(e => { const r = e.getBoundingClientRect(), h = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2); return h === e || e.contains(h); }),
                     over: document.documentElement.scrollWidth - innerWidth }; }""")
        after = pg.evaluate(top)
        if width >= 1200:
            box = pg.locator("details.ch-more > summary").first.bounding_box()
            pg.mouse.click(box["x"] + box["width"] / 2, before + box["height"] / 2)     # 처음 누른 그 자리를 다시 누른다
        return before, after, opened, pg.evaluate("() => document.querySelector('details.ch-more').open")
    before, after, opened, still_open = _browser(_client(uid), width, act)
    assert opened["open"] and opened["n"] >= 3 and opened["hit"], opened
    assert opened["right"] <= opened["card"] + 1 and opened["over"] <= 0, opened        # 도구가 줄 밖으로 나가지 않는다
    if width >= 1200:
        assert after == before and not still_open, (before, after, still_open)          # 「더보기」가 제자리 — 같은 자리를 다시 누르면 닫힌다
    else:
        assert after > before, (before, after)                                          # 폰에서는 한 줄을 통째로 쓰며 꺾인다


@BROWSER
@pytest.mark.parametrize("width", [1200, 390])
def test_pricing_preview_title_is_not_hidden_under_the_top_bar(width):
    reply = {"ok": True, "results": {"evaluated": 40, "proposed": 30, "skipped": 10, "errors": [], "missing_prices": [],
                                     "details": [{"sku": f"coupang:{i}", "old": 39000, "new": 41000, "delta_pct": 5.1, "rules": ["주말 마진 지키기"],
                                                  "net_pct": 21, "guard_reason": ""} for i in range(40)]}}

    def fake(method, path):
        return reply if method == "POST" and path.startswith("/seller/pricing/simulate") else None

    def act(pg):
        pg.emulate_media(reduced_motion="reduce")                 # 부드럽게 움직이는 동안 재지 않게
        pg.goto("http://kgp.test/seller/pricing/rules")
        pg.locator("#btnSimulate").click()
        pg.wait_for_function("() => document.querySelectorAll('#simulateResultBody tr').length >= 40")
        pg.wait_for_timeout(200)
        return pg.evaluate("""() => { const el = document.getElementById('simulateResult'), r = el.getBoundingClientRect();
            const bar = document.elementFromPoint(innerWidth / 2, 4), fixed = bar && !el.contains(bar) ? Math.round(bar.getBoundingClientRect().bottom) : 0;
            const head = el.querySelector('.op-card-head'), h = head.getBoundingClientRect();
            const hit = document.elementFromPoint(h.left + 8, h.top + h.height / 2);
            return { y: Math.round(scrollY), text: head.innerText.trim(), top: Math.round(r.top), bar: fixed, head: Math.round(h.top), seen: !!hit && (hit === head || head.contains(hit)) }; }""")
    got = _browser(_client(f"ap1229-sim{width}"), width, act, fake)
    assert got["y"] > 0, got                                      # 줄이 많아 실제로 화면이 움직인 경우다
    assert got["text"] == "가격 미리보기 결과" and got["seen"] and got["head"] >= got["bar"] > 0 and got["top"] >= got["bar"], got
