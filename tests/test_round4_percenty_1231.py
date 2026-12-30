"""tests/test_round4_percenty_1231.py — 12-31 4차(퍼센티·쿠팡급 마감).

1. 장부·정산: 1200px 포함 전 해상도(1920/1366/1200/1024/768/390/320) KO·EN에서 「사유·링크」가 잘리지 않는다.
2. 마켓 진단: 쇼피파이·어댑터·쓰기 검증·UI 안내 문구에 개발 낱말이 없고 429/5xx 는 unreachable 로 분류된다.
   `/seller/markets` 의 `reasons` 표가 `unreachable` · `address_blocked` · `openapi_not_registered` 를 영·한으로 갖는다.
3. 확장 팝업·옵션: 개발자 진단 도구는 `<details id="advDiagFold">` 안에 기본 접힘으로 들어가고 ID·바인딩은 그대로다.
4. 화면 이동·필터: `/seller/markets` 는 `item_id` 링크와 `초기화` 버튼을 제공하고, `/seller/catalog` 는 필터 활성 시 자동 펼침된다.
5. 주문 처리: `.od-menu` 에 1클릭 `주문번호 복사` 버튼이 있고, 구매 주소 저장 시 새로고침 없이 소싱처 링크가 즉시 갱신된다.
"""
from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
TPL = ROOT / "src" / "seller_console" / "templates"
LOCALE = ROOT / "src" / "seller_console" / "locale" / "en"
EXT = ROOT / "extensions" / "chrome-collector"
BROWSER = pytest.mark.skipif(
    not os.path.exists("/opt/pw-browsers/chromium") and not os.environ.get("KGP_REQUIRE_BROWSER"),
    reason="브라우저 없음",
)


# ── 1. 장부·정산 전 해상도 잘림 방지 ─────────────────────────────────────────────

@pytest.fixture(scope="module")
def settle_srv():
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import sync_playwright
    from werkzeug.serving import make_server
    from src.seller_console.orders import sync_service
    from src.seller_console import net_profit
    from tests import _i18n_seeds as seeds
    from tests import test_settlement_redesign as seed
    from tests._pw import launch_opts

    orig_list_orders = sync_service.OrderSyncService.list_orders
    mp = pytest.MonkeyPatch()
    rows = list(seeds.settlement_orders()) + [
        seed._order("LONG-NOCOST-20261231-000123456"),
        seed._order("HOLD-LONG-20261231-000999", "split_hold", landed="30000", market="smartstore"),
    ]
    mp.setenv("SELLER_CONSOLE_AUTH", "0")
    mp.setenv("FX_USE_LIVE", "0")
    mp.setattr(net_profit, "_default_find", lambda: seeds.settlement_find)
    mp.setattr(sync_service.OrderSyncService, "list_orders", lambda self, filters=None, limit=50, offset=0: list(rows))
    from src.order_webhook import app

    srv = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(**launch_opts())
            yield browser, f"http://127.0.0.1:{srv.server_port}/seller/settlement", orig_list_orders
            browser.close()
    finally:
        srv.shutdown()
        mp.undo()


_SETTLE_CHECK_JS = """() => {
  const box = document.querySelector('.st-page .table-responsive');
  const b = box.getBoundingClientRect();
  const rows = [...document.querySelectorAll('#st-need tr.st-row')].map(tr => {
    const fix = tr.querySelector('.st-fix');
    const why = tr.querySelector('.st-why');
    const link = fix.querySelector('.st-link');
    const f = fix.getBoundingClientRect();
    const w = why.getBoundingClientRect();
    const l = link.getBoundingClientRect();
    return {
      why: why.innerText.trim(),
      left: Math.min(w.left, l.left),
      right: Math.max(f.right, w.right, l.right),
      linkH: l.height,
      whyW: w.width,
    };
  });
  return {
    pageOver: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    boxOver: box.scrollWidth - box.clientWidth,
    boxLeft: b.left,
    boxRight: b.right,
    ids: [...document.querySelectorAll('.st-table tr.st-row')].map(tr => {
      const r = tr.querySelector('.st-id .st-link').getBoundingClientRect();
      return [r.left, r.right];
    }),
    rows,
  };
}"""


@BROWSER
@pytest.mark.parametrize("lang", ["ko", "en"])
@pytest.mark.parametrize("width", [1920, 1366, 1200, 1024, 768, 390, 320])
def test_settlement_fix_never_clips_across_viewports(settle_srv, lang, width):
    browser, url, _ = settle_srv
    cx = browser.new_context(viewport={"width": width, "height": 900}, locale="ko-KR")
    cx.route("**/*", lambda r: r.continue_() if r.request.url.startswith("http://127.0.0.1") else r.abort())
    pg = cx.new_page()
    try:
        pg.goto(f"{url}?lang={lang}", wait_until="load")
        pg.wait_for_timeout(200)
        got = pg.evaluate(_SETTLE_CHECK_JS)
    finally:
        cx.close()
    assert got["pageOver"] <= 0, f"{lang} {width}px horizontal overflow: {got['pageOver']}"
    assert got["boxOver"] <= 1, f"{lang} {width}px table overflow: {got['boxOver']}"
    assert len(got["rows"]) >= 10
    assert len(got["ids"]) > len(got["rows"])
    for left, right in got["ids"]:
        assert got["boxLeft"] - 1 <= left < right <= got["boxRight"] + 1, (lang, width, left, right)
    for row in got["rows"]:
        assert row["why"]
        assert row["left"] >= got["boxLeft"] - 1 and row["right"] <= got["boxRight"] + 1, (lang, width, row)
        assert row["linkH"] >= 43.5, (lang, width, row)
        assert row["whyW"] >= 40, (lang, width, row)


# ── 2. 마켓 진단 개발 낱말 제거 + /seller/markets 사유 매핑 ──────────────────────

def test_shopify_read_step_is_seller_friendly_and_classifies_unreachable(monkeypatch):
    from src.markets.adapters import shopify as live
    from src.seller_console import market_integration_diagnostics as diag

    monkeypatch.setattr(live.ShopifyAdapter, "check_connection", lambda self: {
        "ok": True, "status": "connected", "shop_name": "Demo", "plan_name": "basic", "api_version": "2025-01",
    })
    ok_step = diag._shopify_read_step()
    assert ok_step["ok"] is True
    assert ok_step["hint"] == "상점 연결을 확인했어요."
    assert "GraphQL" not in ok_step["hint"]

    monkeypatch.setattr(live.ShopifyAdapter, "check_connection", lambda self: {
        "ok": False, "status": "not_configured", "missing_env": ["SHOPIFY_SHOP", "SHOPIFY_CLIENT_ID"],
        "message": "설정이 비어 있습니다.",
    })
    miss = diag._shopify_read_step()
    assert miss["error_code"] == "token_missing"
    assert "SHOPIFY_SHOP" in miss["detail"]
    assert "SHOPIFY_SHOP" not in repr(diag.seller_safe_result({"status": "token_missing", "steps": [miss]}))
    ui = diag.build_market_ui_state({"status": "token_missing", "hint": "WC_KEY", "steps": []})
    assert "WC_KEY" not in ui["hint"] + ui["action_text"]

    for code, expected in ((401, "token_expired"), (403, "scope_insufficient"), (429, "unreachable"), (502, "api_error"), (503, "unreachable"), (504, "unreachable")):
        monkeypatch.setattr(live.ShopifyAdapter, "check_connection", lambda self, c=code: {
            "ok": False, "status": "error", "http_status": c, "message": "실패",
        })
        step = diag._shopify_read_step()
        assert step["error_code"] == expected, (code, step)
        assert f"HTTP {code}" in step["detail"]


def test_write_step_and_ui_state_drop_jargon(monkeypatch):
    from src.seller_console import market_integration_diagnostics as diag
    from src.seller_console.market_adapters import coupang_adapter

    monkeypatch.setattr(coupang_adapter.CoupangAdapter, "upload_product", lambda self, p: {"status": "dry_run", "detail": "ok"})
    ok_w = diag._write_dry_run_step("coupang")
    assert ok_w["ok"] and "dry-run" not in ok_w["hint"] and "safe write" not in ok_w["hint"]
    assert "등록 준비" in ok_w["hint"] and "등록 권한" not in ok_w["hint"]

    monkeypatch.setattr(coupang_adapter.CoupangAdapter, "upload_product", lambda self, p: {"status": "stub", "detail": "missing"})
    stub_w = diag._write_dry_run_step("coupang")
    assert stub_w["error_code"] == "token_missing" and "safe write" not in stub_w["hint"]

    monkeypatch.setattr(coupang_adapter.CoupangAdapter, "upload_product", lambda self, p: {"status": "error", "detail": "HTTP 400 internal-reason"})
    failed = diag._write_dry_run_step("coupang")
    assert failed["hint"] == "HTTP 400 internal-reason"
    assert "internal-reason" not in repr(diag.seller_safe_result({"steps": [failed], "hint": failed["hint"]}))

    for key, badge in diag._STATUS_BADGES.items():
        assert "토큰" not in badge["title"] and "API" not in badge["title"], (key, badge)

    monkeypatch.setattr(coupang_adapter.CoupangAdapter, "health_check", lambda self: {"status": "error", "detail": "HTTP 503: unavailable"})
    monkeypatch.setattr(coupang_adapter.CoupangAdapter, "upload_product", lambda self, p: {"status": "dry_run", "detail": "ok"})
    res_503 = diag.run_market_diagnostic("coupang")
    assert res_503["status"] == "unreachable"
    assert "HTTP 503" not in res_503["ui"]["action_text"]
    assert res_503["ui"]["technical_detail"] == "HTTP 503: unavailable"

    for status in ("token_missing", "token_expired", "scope_insufficient", "unreachable", "address_blocked", "api_error"):
        ui = diag.build_market_ui_state({"status": status, "summary": "", "hint": "", "steps": []})
        joined = ui["disabled_reason"] + " " + ui["action_text"]
        for banned in ("환경변수", "시크릿", "토큰", "scope", "dry-run", "diagnostics"):
            assert banned not in joined, (status, banned, joined)
    assert diag.build_market_ui_state({"status": "scope_insufficient"})["disabled_reason"] == "앱 권한을 보강한 뒤 다시 시도하세요."


def test_markets_reason_table_covers_new_statuses_in_ko_and_en():
    tpl = (TPL / "markets.html").read_text(encoding="utf-8")
    en = json.loads((LOCALE / "markets.json").read_text(encoding="utf-8"))
    for key in ("unreachable", "address_blocked", "openapi_not_registered"):
        m = re.search(rf"{key}:\s*'\{{\{{\s*tx\(\"([^\"]+)\"\)\s*\}}\}}'", tpl)
        assert m, f"missing reason key: {key}"
        ko = m.group(1)
        assert en.get(ko), f"missing EN translation for {ko}"
        assert not re.search(r"[가-힣]", en[ko]), en[ko]


# ── 3. 확장 팝업·옵션 정리 ───────────────────────────────────────────────────────

def test_extension_popup_folds_dev_diagnostics_and_keeps_ids():
    popup = (EXT / "popup.html").read_text(encoding="utf-8")
    opts = (EXT / "options.html").read_text(encoding="utf-8")
    m = re.search(r'<details id="advDiagFold"[^>]*>(.*?)</details>', popup, flags=re.S)
    assert m, "advDiagFold details wrapper missing"
    open_tag = popup[m.start():popup.index(">", m.start()) + 1]
    assert " open" not in open_tag
    inside = m.group(1)
    for dom_id in ('id="diagToggleWrap"', 'id="diagToggle"', 'id="btnSnapshot"', 'id="btnDiagBundle"', 'id="snapshotNote"', 'id="detectPanel"'):
        assert dom_id in inside, dom_id
    assert "F12 콘솔" not in popup
    assert "개발자 도구에 후보 기록" in popup
    assert "수집한 상품" in opts and "수집 이력" not in opts


@BROWSER
def test_extension_popup_fold_toggles_cleanly_at_320px(settle_srv):
    b, _, _ = settle_srv
    pg = b.new_context(viewport={"width": 320, "height": 800}).new_page()
    try:
        pg.goto((EXT / "popup.html").as_uri())
        pg.wait_for_timeout(100)
        assert not pg.locator("#btnDiagBundle").is_visible()
        assert pg.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth")
        pg.locator("#advDiagFold > summary").click()
        pg.wait_for_timeout(100)
        assert pg.locator("#btnDiagBundle").is_visible()
        assert pg.locator("#diagToggle").is_visible()
        assert pg.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth")
    finally:
        pg.context.close()


# ── 4. 화면 이동·필터 편의 ───────────────────────────────────────────────────────

def test_markets_links_item_id_and_shows_reset_only_when_filtered(monkeypatch):
    from src.order_webhook import app
    from src.seller_console import views

    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    rows = [
        {"key": "a", "origin": "record", "item_id": "item-42", "title": "링크 있는 상품", "thumb": "",
         "store": "coupang", "store_name": "쿠팡", "base": "coupang", "market": "coupang",
         "marketplace": "coupang", "marketplace_label": "쿠팡", "country": "KR",
         "product_id": "111", "product_no": "111", "state": "sale", "bucket": "sale",
         "word": "판매중", "tone": "on", "reason": "", "price_display": "10,000원",
         "price_note": "", "is_ready": True, "can_check": True, "checked_at": "",
         "last_synced_at": "12-30 10:00", "at": "", "at_kst": "", "sheet_state": ""},
        {"key": "b", "origin": "sheet", "item_id": "", "title": "링크 없는 상품", "thumb": "",
         "store": "coupang", "store_name": "쿠팡", "base": "coupang", "market": "coupang",
         "marketplace": "coupang", "marketplace_label": "쿠팡", "country": "KR",
         "product_id": "222", "product_no": "222", "state": "sale", "bucket": "sale",
         "word": "판매중", "tone": "on", "reason": "", "price_display": "20,000원",
         "price_note": "", "is_ready": True, "can_check": False, "checked_at": "",
         "last_synced_at": "", "at": "", "at_kst": "", "sheet_state": ""},
    ]
    monkeypatch.setattr(views, "_my_listings", lambda *a, **k: list(rows))
    c = app.test_client()

    plain = c.get("/seller/markets").get_data(as_text=True)
    assert 'href="/seller/collect/preview/item-42"' in plain
    assert "링크 있는 상품" in plain
    assert 'href="/seller/collect/preview/"' not in plain
    assert '<a class="btn btn-ghost" href="/seller/markets">초기화</a>' not in plain

    filtered_ko = c.get("/seller/markets?search=링크").get_data(as_text=True)
    assert '<a class="btn btn-ghost" href="/seller/markets">초기화</a>' in filtered_ko
    filtered_en = c.get("/seller/markets?search=링크&lang=en").get_data(as_text=True)
    assert '<a class="btn btn-ghost" href="/seller/markets">Reset</a>' in filtered_en
    c.get("/seller/markets?lang=ko")


def test_catalog_filters_auto_expand_when_active(monkeypatch):
    from src.order_webhook import app

    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    c = app.test_client()

    default_html = c.get("/seller/catalog").get_data(as_text=True)
    assert 'id="catalogFilters" class="op-filter collapse"' in default_html
    assert 'aria-controls="catalogFilters"' in default_html and 'aria-expanded="false"' in default_html

    for qs in ("?search=bag", "?store=coupang", "?sort=price_desc"):
        h = c.get(f"/seller/catalog{qs}").get_data(as_text=True)
        assert 'id="catalogFilters" class="op-filter collapse show"' in h, qs
        assert 'aria-expanded="true"' in h, qs


# ── 5. 주문번호 1클릭 복사 + 구매 주소 즉시 반영 ────────────────────────────────

@BROWSER
@pytest.mark.parametrize("linked", [True, False])
def test_orders_copy_id_and_live_source_link_update(settle_srv, monkeypatch, linked):
    from werkzeug.serving import make_server
    from src.order_webhook import app
    from src.seller_console import net_profit
    from src.seller_console.orders import accounts, sheets_adapter, sync_service

    b, _, orig_list_orders = settle_srv
    db = sheets_adapter._InMemoryOrders()
    db.rows.append(dict(
        order_id="OD-R4-001", marketplace="coupang", status="preparing",
        placed_at="2026-12-30T10:00:00", total_krw="45000",
        source_url="https://manual.example.com/old" if linked else "",
        items_json=json.dumps([{"title": "캔버스 토트백", "qty": 1, "order_account": "private-고가네"}]),
    ))
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    monkeypatch.setattr(sync_service.OrderSyncService, "list_orders", orig_list_orders)
    monkeypatch.setattr(sheets_adapter, "_order_backend", lambda: db)
    monkeypatch.setattr(net_profit, "_default_find", lambda: lambda market, item: {"url": "https://catalog.example.com/bag/1", "title": "캔버스 토트백"} if linked else {"url": "", "title": ""})
    monkeypatch.setattr(accounts, "linked", lambda m: [("고가네", "private-고가네", None)] if m == "coupang" else [])

    srv = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    cx = None
    try:
        cx = b.new_context(viewport={"width": 1280, "height": 900}, locale="ko-KR")
        cx.route("**/*", lambda r: r.continue_() if r.request.url.startswith("http://127.0.0.1") else r.abort())
        pg = cx.new_page()
        pg.add_init_script("""
            window.__copied = [];
            Object.defineProperty(navigator, 'clipboard', {
                value: { writeText: (t) => { window.__copied.push(t); return Promise.resolve(); } },
                configurable: true
            });
        """)
        pg.goto(f"http://127.0.0.1:{srv.server_port}/seller/orders", wait_until="load")
        inline_link = pg.locator("tr[data-order-row='coupang::OD-R4-001'] [data-role='order-inline-source']")
        src_link = pg.locator("#od-actions-1 [data-role='order-source-link']")
        alt = pg.locator("[data-role='order-source-alternative']")
        assert inline_link.is_visible() == linked and alt.is_visible() != linked
        assert inline_link.get_attribute("href") == ("https://manual.example.com/old" if linked else "#")
        assert src_link.get_attribute("href") == ("https://manual.example.com/old" if linked else "#")

        pg.locator("button[popovertarget='od-actions-1']:not([popovertargetaction])").click()
        pg.locator("#od-actions-1 [data-role='copy-order-id']").click()
        pg.wait_for_timeout(150)
        assert pg.evaluate("() => window.__copied") == ["OD-R4-001"]

        assert pg.evaluate("""() => {
            const notices = [];
            window.pcToast = (m,t) => notices.push(t);
            Object.defineProperty(navigator, 'clipboard', {value: undefined, configurable: true});
            document.execCommand = () => false;
            kgpCopyOrderId(document.querySelector('[data-role="copy-order-id"]'));
            window.__sameDocument = true;
            return notices;
        }""") == ["warning"]

        # 잘못된 주소 거부(링크 변경 없음)
        pg.locator("#od-actions-1 button[onclick='editOrderCost(this)']").click()
        pg.locator("#order-cost-dialog input[name='url']").fill("ftp://bad")
        pg.locator("#order-cost-dialog [type='submit']").click()
        assert "쇼핑몰 상품 페이지" in pg.locator("#order-cost-dialog").inner_text()
        alt = pg.locator("[data-role='order-source-alternative']")
        assert inline_link.is_visible() == linked and alt.is_visible() != linked
        assert inline_link.get_attribute("href") == ("https://manual.example.com/old" if linked else "#")
        assert src_link.get_attribute("href") == ("https://manual.example.com/old" if linked else "#")

        # 새 구매 주소 저장 → 새로고침 없이 메뉴 링크와 바깥 링크가 함께 즉시 갱신된다
        pg.locator("#order-cost-dialog input[name='url']").fill("https://shop.example.com/item/77")
        pg.locator("#order-cost-dialog input[name='cost']").fill("21000")
        with pg.expect_response(lambda r: r.url.endswith("/orders/coupang/OD-R4-001/cost")) as res:
            pg.locator("#order-cost-dialog [type='submit']").click()
        assert res.value.ok
        pg.locator("#order-cost-dialog").wait_for(state="hidden")
        pg.wait_for_timeout(2700)
        assert pg.evaluate("window.__sameDocument === true")
        assert inline_link.is_visible() and alt.is_hidden()
        assert inline_link.get_attribute("href") == "https://shop.example.com/item/77"
        assert src_link.get_attribute("href") == "https://shop.example.com/item/77"
        assert not src_link.evaluate("el => el.classList.contains('d-none')")
        assert pg.locator("#od-actions-1 [data-role='order-source-empty']").evaluate("el => el.classList.contains('d-none')")

        # 수동 주소 삭제 → 원래 자동 연동 주소로 즉시 복원된다
        if not pg.locator("#od-actions-1").evaluate("el => el.matches(':popover-open')"):
            pg.locator("button[popovertarget='od-actions-1']:not([popovertargetaction])").click()
        pg.locator("#od-actions-1 button[onclick='editOrderCost(this)']").click()
        pg.locator("#order-cost-dialog input[name='url']").fill("")
        with pg.expect_response(lambda r: r.url.endswith("/orders/coupang/OD-R4-001/cost")) as res2:
            pg.locator("#order-cost-dialog [type='submit']").click()
        assert res2.value.ok
        pg.locator("#order-cost-dialog").wait_for(state="hidden")
        if not linked:
            assert inline_link.is_hidden() and alt.is_visible()
            assert src_link.evaluate("el => el.classList.contains('d-none')")
            return
        assert inline_link.get_attribute("href") == "https://catalog.example.com/bag/1"
        assert src_link.get_attribute("href") == "https://catalog.example.com/bag/1"
        assert not src_link.evaluate("el => el.classList.contains('d-none')")
    finally:
        if cx is not None:
            cx.close()
        srv.shutdown()
