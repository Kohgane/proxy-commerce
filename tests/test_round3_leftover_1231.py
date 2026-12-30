"""tests/test_round3_leftover_1231.py — 12-31 사용성 3차 남은 것 41~43.

41: 마켓 연결 해제 알림이 안쪽 이름(coupang)이 아니라 마켓 이름(쿠팡 · 영어 화면은 Coupang)을 말한다.
42: 쇼피파이 연결 확인이 실패해도 판매자에게 가는 응답에 개발 낱말(client_credentials · atkn_ · GraphQL · SHOPIFY_SHOP …)이 없다.
    상태는 그대로, 문장은 「무슨 일 + 다음에 할 일」 한 줄. 자세한 원문은 관리자 응답에만 남는다.
43: 장부·정산 「확인이 필요한 주문」의 이유와 링크가 1200~1440px 표에서 오른쪽으로 잘리지 않는다(820 · 390도 그대로).

동작은 Flask 시험 클라이언트로, 문구·배치는 템플릿·CSS로, 화면 폭은 브라우저로 잰다(파이썬 소스는 글자로 읽지 않는다).
브라우저 시험은 밖으로 나가는 요청을 전부 막는다.
"""
from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TPL = ROOT / "src" / "seller_console" / "templates"
LOCALE = ROOT / "src" / "seller_console" / "locale" / "en"
CSS = (ROOT / "src" / "static" / "app.css").read_text(encoding="utf-8")
SELLER = "r3l-seller"
BROWSER = pytest.mark.skipif(not os.path.exists("/opt/pw-browsers/chromium") and not os.environ.get("KGP_REQUIRE_BROWSER"),
                             reason="브라우저 없음")
#: 판매자 화면·응답에 나오면 안 되는 안쪽 말 — 쇼피파이 연결 확인이 실제로 흘리던 것들.
DEV_WORDS = ("client_credentials", "atkn_", "shpat_", "shpss_", "GraphQL", "graphql", "SHOPIFY_", "Admin API", "access_token",
             "oauth", "HTTP 4", "HTTP 5", "env", "dry-run", "dry_run", "safe write", "docs/", "/admin/diagnostics", "read_products",
             "토큰", "환경변수", "스코프", "API")


@pytest.fixture()
def creds():
    return {}


def _login(monkeypatch, creds, user_id, email):
    from src.order_webhook import app  # noqa: F401
    from src.seller_console import market_credentials as mc, views
    monkeypatch.setenv("ADMIN_EMAILS", "owner@example.com")
    monkeypatch.setenv("ADMIN_USER_IDS", "owner-1")
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "1")
    for k in list(os.environ):
        if k.startswith(("SHOPIFY_", "COUPANG_", "NAVER_", "ELEVENST_", "WC_")):
            monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(views, "_AUTH_ENABLED", True)
    monkeypatch.setattr(mc, "_load_all", lambda sid: {m: dict(v) for m, v in creds.items()} if sid == user_id else {})
    from tests.test_z7_orders_scope import _client
    return _client(user_id, email)


@pytest.fixture()
def seller(monkeypatch, creds):
    """일반 판매자(로그인 게이트 ON). 서버 공용 키는 없다."""
    return _login(monkeypatch, creds, SELLER, "r3l@example.com")


@pytest.fixture()
def no_network(monkeypatch):
    """밖으로 나가는 연결은 전부 막는다 — 마켓에 실제로 묻지 않는다."""
    import socket
    real = socket.socket.connect

    def guarded(sock, address):
        if isinstance(address, tuple) and address[0] not in ("127.0.0.1", "localhost", "::1"):
            raise OSError("blocked by test")
        return real(sock, address)
    monkeypatch.setattr(socket.socket, "connect", guarded)


# ── 41: 연결 해제 알림은 마켓 이름으로 ─────────────────────────────────────────────────

def test_41_disconnect_toast_reads_the_market_name_not_the_inner_id(seller, creds):
    tpl = (TPL / "markets_connect.html").read_text(encoding="utf-8")
    label = """document.querySelector('.mc-market-nav[data-market="' + market + '"]')?.dataset.label || market"""
    assert "pcToast(`${" + label + "} 연결을 해제했어요.`, 'success');" in tpl            # 한국어: 마켓 이름
    assert "pcToast(kt('{market} 연결을 해제했어요.', {market: (" + label + ")}), 'success');" in tpl   # 영어: 같은 이름표
    assert "`${market} 연결을 해제했어요.`" not in tpl
    en = json.loads((LOCALE / "markets_connect.json").read_text(encoding="utf-8"))
    assert en["{market} 연결을 해제했어요."] == "{market} disconnected."
    # 그 이름표는 화면에 실제로 실려 있다 — 한국어는 쿠팡, 영어는 Coupang. 안쪽 이름은 주소에만 쓴다.
    creds["coupang"] = {"COUPANG_ACCESS_KEY": "a", "COUPANG_SECRET_KEY": "b", "COUPANG_VENDOR_ID": "A00012345"}
    ko = seller.get("/seller/markets/connect?lang=ko").get_data(as_text=True)
    assert re.search(r'data-market="coupang" data-label="쿠팡"', ko)
    en_html = seller.get("/seller/markets/connect?lang=en").get_data(as_text=True)
    assert re.search(r'data-market="coupang" data-label="Coupang"', en_html)
    seller.get("/seller/markets/connect?lang=ko")
    for market in ("smartstore", "elevenst", "shopify", "woocommerce"):
        found = re.search(r'data-market="%s" data-label="([^"]+)"' % market, ko)
        assert found and found.group(1) != market, market


# ── 42: 쇼피파이 연결 확인 — 판매자에게는 쉬운 한 줄, 원문은 관리자에게만 ──────────────────

#: 쇼피파이 확인 코드가 실제로 돌려주던 실패 모양들(안쪽 말이 가득하다).
SHOPIFY_FAILURES = [
    ("not_configured", {"ok": False, "status": "not_configured", "missing_env": ["SHOPIFY_SHOP", "SHOPIFY_CLIENT_ID"],
                        "message": "쇼피파이 설정이 없습니다. SHOPIFY_SHOP/SHOPIFY_AUTO_TOKEN을 확인하세요.",
                        "required_env": ["SHOPIFY_CLIENT_ID", "SHOPIFY_SHOP"]},
     "token_missing", "판매자센터에서 발급받은 키를 입력해 주세요."),
    ("token_grant", {"ok": False, "status": "auth_failed", "http_status": 401,
                     "message": "client_credentials 토큰 발급 실패 — POST /admin/oauth/access_token이 거부됨. (atkn_ 앱 자동화 토큰 대신 client_id/secret로 발급)."},
     "token_expired", "인증 기간이 끝났어요. 새 키를 입력해 주세요."),
    ("scope", {"ok": False, "status": "scope_insufficient", "http_status": 403,
               "message": "쇼피파이 GraphQL 인증/권한 오류. Access denied for shop field. Required access: `read_products` access scope.",
               "reason": "GraphQL shop 조회 실패"},
     "scope_insufficient", "판매자센터에서 상품 조회와 등록 권한을 확인해 주세요."),
    ("other", {"ok": False, "status": "error", "http_status": 502,
               "message": "쇼피파이 조회 대상 스토어를 찾지 못했습니다. SHOPIFY_SHOP 도메인을 확인하세요.", "reason": "GraphQL shop 조회 실패"},
     "api_error", "마켓에 연결하지 못했어요. 잠시 후 다시 확인해 주세요."),
]


def _fake_shopify(monkeypatch, raw):
    from src.markets.adapters import shopify as live
    from src.seller_console.market_adapters import shopify_adapter as console
    monkeypatch.setattr(live.ShopifyAdapter, "check_connection", lambda self: dict(raw))
    monkeypatch.setattr(console.ShopifyAdapter, "upload_product",
                        lambda self, product: {"status": "stub", "detail": "SHOPIFY_AUTO_TOKEN/SHOPIFY_SHOP 미설정"})


def _clean(text):
    return [w for w in DEV_WORDS if w in text]


@pytest.mark.parametrize("name,raw,status,sentence", SHOPIFY_FAILURES, ids=[f[0] for f in SHOPIFY_FAILURES])
def test_42_seller_gets_a_plain_sentence_for_a_failed_shopify_check(seller, no_network, monkeypatch, name, raw, status, sentence):
    _fake_shopify(monkeypatch, raw)
    r = seller.post("/seller/markets/connect/shopify/test", json={"values": {"SHOPIFY_SHOP": "my-shop.myshopify.com"}})
    body = r.get_json()
    assert r.status_code == 200 and body["ok"], body
    result = body["result"]
    assert result["status"] == status and result["ok"] is False                 # 화면은 이 상태로 제 문장을 고른다
    assert result["summary"] == sentence and result["hint"] == ""
    assert set(result) <= {"ok", "market", "label", "status", "summary", "hint", "steps", "checked_at", "last_checked_at"}, sorted(result)
    for step in result["steps"]:
        assert set(step) == {"step", "ok", "error_code"}, step                  # 단계별 원문(hint · detail · raw)은 싣지 않는다
    assert not _clean(json.dumps(result, ensure_ascii=False)), (_clean(json.dumps(result, ensure_ascii=False)), result)
    assert result["label"] == "쇼피파이" and result["checked_at"]


def test_42_markets_screen_check_is_just_as_plain(seller, no_network, monkeypatch):
    _fake_shopify(monkeypatch, SHOPIFY_FAILURES[1][1])
    r = seller.post("/seller/markets/integration-diagnostics", json={"market": "shopify"})
    body = r.get_json()
    assert r.status_code == 200 and body["ok"], body
    assert body["result"]["status"] == "token_expired" and body["result"]["summary"] == "인증 기간이 끝났어요. 새 키를 입력해 주세요."
    assert not _clean(r.get_data(as_text=True)), _clean(r.get_data(as_text=True))
    assert "required_env" not in body["result"] and "docs_path" not in body["result"] and "ui" not in body["result"]


def test_42_connected_shopify_check_is_plain_too(seller, no_network, monkeypatch):
    from src.markets.adapters import shopify as live
    from src.seller_console.market_adapters import shopify_adapter as console
    monkeypatch.setattr(live.ShopifyAdapter, "check_connection", lambda self: {
        "ok": True, "status": "connected", "message": "쇼피파이 연결 확인 완료 (GraphQL)", "shop_name": "My shop",
        "shop_domain": "my-shop.myshopify.com", "api_version": "2025-01"})
    monkeypatch.setattr(console.ShopifyAdapter, "upload_product", lambda self, product: {"status": "dry_run", "detail": "dry-run OK"})
    result = seller.post("/seller/markets/connect/shopify/test", json={"values": {}}).get_json()["result"]
    assert result["status"] == "connected" and result["ok"] is True and result["summary"] == "연결과 등록 준비 상태를 확인했어요."
    assert not _clean(json.dumps(result, ensure_ascii=False)), result


def test_42_admin_still_gets_the_technical_detail(monkeypatch, creds, no_network):
    admin = _login(monkeypatch, creds, "owner-1", "owner@example.com")
    _fake_shopify(monkeypatch, SHOPIFY_FAILURES[1][1])
    result = admin.post("/seller/markets/connect/shopify/test", json={"values": {}}).get_json()["result"]
    assert result["status"] == "token_expired"
    assert "client_credentials" in result["summary"] and result["required_env"] and result["steps"][0]["raw"]   # 원인을 찾는 사람에게는 그대로


def test_42_english_screen_gets_the_sentence_in_english(seller, no_network, monkeypatch):
    _fake_shopify(monkeypatch, SHOPIFY_FAILURES[2][1])
    seller.get("/seller/markets/connect?lang=en")
    r = seller.post("/seller/markets/connect/shopify/test", json={"values": {}}, headers={"Referer": "/seller/markets/connect"})
    result = r.get_json()["result"]
    seller.get("/seller/markets/connect?lang=ko")
    assert result["status"] == "scope_insufficient"
    assert result["summary"] == "Check the product read and listing permissions in the seller center.", result
    en = json.loads((LOCALE / "markets_connect_server.json").read_text(encoding="utf-8"))
    from src.seller_console import market_integration_diagnostics as diag
    for sentence in list(diag.SELLER_SENTENCES.values()) + [diag.SELLER_FALLBACK_SENTENCE]:
        assert en.get(sentence) and not re.search(r"[가-힣]", en[sentence]) and not _clean(en[sentence] + sentence), sentence
        assert not re.search(r"""["'\\<>]""", en[sentence]), en[sentence]


def test_42_plain_result_keeps_status_and_drops_everything_technical():
    from src.seller_console.market_integration_diagnostics import SELLER_FALLBACK_SENTENCE, seller_safe_result
    raw = {"ok": False, "market": "shopify", "label": "쇼피파이", "status": "unreachable", "summary": "HTTP 502 GraphQL", "hint": "SHOPIFY_SHOP",
           "docs_path": "docs/operations/SHOPIFY_MARKET.md", "required_env": ["SHOPIFY_SHOP"], "required_scopes": ["read_products"],
           "check_locations": ["/admin/diagnostics"], "checked_at": "2026-12-31T00:00:00+00:00", "last_checked_at": "2026-12-31T00:00:00+00:00",
           "ui": {"technical_detail": "atkn_"}, "steps": [{"step": "read_connection", "ok": False, "error_code": "unreachable",
                                                          "hint": "GraphQL", "detail": "HTTP 502", "raw": {"message": "client_credentials"}}]}
    out = seller_safe_result(raw)
    assert out == {"ok": False, "market": "shopify", "label": "쇼피파이", "status": "unreachable", "summary": SELLER_FALLBACK_SENTENCE,
                   "hint": "", "checked_at": raw["checked_at"], "last_checked_at": raw["last_checked_at"],
                   "steps": [{"step": "read", "ok": False, "error_code": "unreachable"}]}
    assert raw["steps"][0]["raw"] and raw["summary"] == "HTTP 502 GraphQL"       # 원본은 건드리지 않는다
    assert seller_safe_result({}, say=str.upper)["status"] == "api_error"


@BROWSER
@pytest.mark.parametrize("width", [1280, 820, 390])
def test_42_shopify_screen_shows_no_developer_words_after_a_failed_check(seller, no_network, monkeypatch, width):
    from tests.test_round3_task_walkthroughs_1231 import _browser
    from src.seller_console import views
    monkeypatch.setattr(views, "_allowlist_ips", lambda *a, **k: {}, raising=False)
    _fake_shopify(monkeypatch, SHOPIFY_FAILURES[1][1])

    def act(pg):
        pg.goto("http://kgp.test/seller/markets/connect/shopify")
        pg.evaluate("mcOpenDrawer('shopify')")
        pg.wait_for_function("() => Math.abs(document.getElementById('mcDrawer').getBoundingClientRect().right - innerWidth) < 1")
        form = pg.locator(".mc-drawer-form[data-market='shopify']")
        for name, value in (("SHOPIFY_SHOP", "my-shop.myshopify.com"), ("SHOPIFY_CLIENT_ID", "abc"), ("SHOPIFY_CLIENT_SECRET", "def")):
            form.locator(f"[name='{name}']").fill(value)
        with pg.expect_response(lambda r: r.url.endswith("/seller/markets/connect/shopify/test")) as answer:
            form.locator("[data-action='test']").click()
        box = form.locator("[data-role='test-result']:not(.d-none)")
        box.wait_for(state="visible")
        pg.kgp_shot("42-shopify-failed-check")
        rect = box.bounding_box()
        return (answer.value.text(), box.inner_text().strip(), rect, pg.evaluate("() => document.documentElement.scrollWidth - innerWidth"),
                pg.locator("main, body").first.inner_text(), pg.kgp_errors)
    sent, text, rect, over, page_text, errors = _browser(seller, width, act)
    assert not errors and over <= 0
    assert text == "키가 만료됐어요. 새 키를 발급받아 주세요."                      # 무슨 일 + 다음에 할 일
    assert not _clean(sent), _clean(sent)                                          # 브라우저가 받은 응답에도 없다
    assert rect["x"] >= 0 and rect["x"] + rect["width"] <= width + 1
    for word in ("client_credentials", "atkn_", "GraphQL", "SHOPIFY_", "Admin API"):
        assert word not in page_text, word


# ── 43: 장부·정산 「확인이 필요한 주문」 — 이유가 오른쪽에서 잘리지 않는다 ──────────────────

def _media(query: str) -> str:
    blocks = re.findall(re.escape("@media " + query) + r"\s*\{((?:[^{}]|\{[^{}]*\})*)\}", CSS)
    assert blocks, f"미디어 블록 없음: {query}"
    return " ".join(blocks)


def test_43_table_gives_the_reason_room_between_1200_and_1660():
    narrow = _media("(min-width: 1200px) and (max-width: 1659.98px)")          # 영어 화면의 긴 줄은 1440px 바로 위에서도 넘쳤다
    assert ".st-table .st-id .st-title { width: 9rem; max-width: 9rem; }" in narrow       # 상품명 칸을 좁히고
    assert ".st-table .st-id .st-title-t { -webkit-line-clamp: 2; }" in narrow            # 대신 두 줄까지
    assert ".st-page .st-table > thead > tr > th.st-th-fee { padding-inline: var(--space-3); }" in narrow
    assert ".st-table .st-rate { display: block;" in narrow
    tight = _media("(min-width: 1200px) and (max-width: 1399.98px)")           # 맨 아래 폭은 한 단계 더
    assert ".st-table .st-id .st-title { width: 6.5rem; max-width: 6.5rem; }" in tight
    assert ".st-page .st-table > thead > tr > th.st-th-fee { padding-inline: var(--space-2); }" in tight
    assert ".st-table .st-net strong { white-space: nowrap; }" in tight and ".st-table .st-pct.is-loss { white-space: normal; }" in tight
    assert CSS.index("max-width: 1659.98px) {\n  .st-page") < CSS.index("max-width: 1399.98px) {\n  .st-table .st-id .st-title"), "좁은 단계가 뒤에 와야 이긴다"
    wide = _media("(min-width: 1200px)")
    assert ".st-table .st-id, .st-table .st-id .st-link { white-space: normal; overflow-wrap: anywhere; }" in wide
    assert "padding-block: calc((var(--touch-min) - 1lh) / 2)" in wide and "min-height: 0" in wide   # 접혀도 누르는 자리는 44px
    assert re.search(r"\.st-table \.st-fix\s*\{[^}]*white-space: normal", CSS) and re.search(r"\.st-why\s*\{[^}]*word-break: keep-all", CSS)
    added = CSS[CSS.index("12-31 사용성 3차(43)"):]
    added = added[:added.index("/* 12-30 감독(사용성 2차 9·11)")]
    for banned in ("border-radius: 50%", "clip-path", "polygon(", "var(--line)", "tabular-nums", "!important", "position: fixed", "transition"):
        assert banned not in added, banned


@pytest.fixture(scope="module")
def ledger():
    """주문을 심은 장부 화면을 실제 서버로 띄운다 — 긴 주문번호 · 여러 낱말 마켓 이름 · 보류 · 원가 없음 · 판매가 모름."""
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import sync_playwright
    from werkzeug.serving import make_server
    from tests import test_settlement_redesign as seed
    from tests._pw import launch_opts
    mp = pytest.MonkeyPatch()
    rows = seed.ORDERS + [
        seed._order("2026123100045678901", "split_hold", landed="30000", market="smartstore"),
        seed._order("LONG-NOCOST-20261231-000123456"),
        seed._order("NOSALE-LONG-2026123100099", total="0", market="smartstore"),
        seed._order("LOSS-BIG-1", total="1239000", landed="12345678"),               # 손해가 큰 줄 — 마진 칸이 가장 넓어진다
        seed._order("LOSS-2", total="50000", landed="61000", market="smartstore"),
    ]
    seed._patch(mp, rows)
    from src.order_webhook import app
    srv = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(**launch_opts())
            yield browser, f"http://127.0.0.1:{srv.server_port}/seller/settlement"
            browser.close()
    finally:
        srv.shutdown()
        mp.undo()


_LEDGER_JS = """() => {
  const box = document.querySelector('.st-page .table-responsive'), b = box.getBoundingClientRect();
  const rows = [...document.querySelectorAll('#st-need tr.st-row')].map(tr => {
    const fix = tr.querySelector('.st-fix'), why = tr.querySelector('.st-why'), link = fix.querySelector('.st-link');
    const f = fix.getBoundingClientRect(), w = why.getBoundingClientRect(), l = link.getBoundingClientRect();
    return {why: why.innerText.trim(), right: Math.max(f.right, w.right, l.right), left: Math.min(w.left, l.left),
            linkH: l.height, whyW: w.width};
  });
  const net = [...document.querySelectorAll('.st-table .st-pct')].map(e => e.getBoundingClientRect().right);
  return {rows, net, boxLeft: b.left, boxRight: b.right, inner: box.scrollWidth - box.clientWidth,
          page: document.documentElement.scrollWidth - document.documentElement.clientWidth};
}"""


@BROWSER
@pytest.mark.parametrize("lang", ["ko", "en"])
@pytest.mark.parametrize("width", [1200, 1240, 1279, 1280, 1366, 1399, 1400, 1440, 1480, 1519, 1520, 1659, 1660, 1920, 820, 390])
def test_43_reason_and_link_stay_inside_the_list(ledger, width, lang):
    browser, url = ledger
    cx = browser.new_context(viewport={"width": width, "height": 900}, locale="ko-KR")
    cx.route("**/*", lambda r: r.continue_() if r.request.url.startswith("http://127.0.0.1") else r.abort())
    pg = cx.new_page()
    try:
        pg.goto(f"{url}?lang={lang}", wait_until="load")
        pg.wait_for_timeout(300)
        out = os.environ.get("KGP_SHOT_DIR")
        if out:
            os.makedirs(out, exist_ok=True)
            pg.screenshot(path=os.path.join(out, f"{width}-43-settlement-{lang}.png"), full_page=True)
        got = pg.evaluate(_LEDGER_JS)
        if 1200 <= width < 1660:
            assert pg.locator(".st-rate").first.evaluate("el => getComputedStyle(el).display") == "block"
        # Windows에서만 CI 글꼴의 추가 폭(최대 88px)을 모사한다. Linux에서는 실제 폭으로 검증한다.
        if os.name == "nt" and width >= 1200:
            pg.evaluate("""() => {
                const box = document.querySelector('.st-page .table-responsive');
                box.style.maxWidth = (box.clientWidth - 90) + 'px';
            }""")
            narrow = pg.evaluate(_LEDGER_JS)
            assert narrow["inner"] <= 1, (width, lang, narrow["inner"])
    finally:
        cx.close()
    assert got["page"] <= 0, "화면이 옆으로 밀린다"
    assert got["inner"] <= 1, f"표가 칸보다 넓어 오른쪽이 잘린다({got['inner']}px)"
    assert len(got["rows"]) == 6
    for row in got["rows"]:
        assert row["why"], row
        assert row["right"] <= got["boxRight"] + 1 and row["left"] >= got["boxLeft"] - 1, row      # 이유와 링크가 목록 안에 있다
        assert row["linkH"] >= 43.5, row                                                              # 고치러 가는 링크는 44px
        assert row["whyW"] >= 40, row
    for right in got["net"]:
        assert right <= got["boxRight"] + 1                                                            # 계산한 줄의 마진율도 잘리지 않는다


@BROWSER
def test_43_a_wrapped_order_number_does_not_cover_the_product_name(ledger):
    browser, url = ledger
    cx = browser.new_context(viewport={"width": 1200, "height": 900}, locale="ko-KR")
    cx.route("**/*", lambda r: r.continue_() if r.request.url.startswith("http://127.0.0.1") else r.abort())
    pg = cx.new_page()
    try:
        pg.goto(url + "?lang=en", wait_until="load")
        pg.wait_for_timeout(300)
        # 자리를 일부러 모자라게 만들어 주문번호를 접는다(글꼴이 넓은 환경과 같은 상황).
        pg.add_style_tag(content=".st-page .table-responsive { max-width: 760px; }")
        got = pg.evaluate("""() => [...document.querySelectorAll('.st-table tr.st-row')].map(tr => {
            const link = tr.querySelector('.st-id .st-link'), title = tr.querySelector('.st-title');
            const range = document.createRange(); range.selectNodeContents(link);
            const text = range.getBoundingClientRect(), lh = parseFloat(getComputedStyle(link).lineHeight);
            return {id: link.innerText, lines: Math.round(text.height / lh), textBottom: text.bottom, titleTop: title.getBoundingClientRect().top,
                    target: link.getBoundingClientRect().height};
        })""")
    finally:
        cx.close()
    assert any(row["lines"] >= 2 for row in got), "시험 자료가 주문번호를 접지 못했다"
    for row in got:
        assert row["textBottom"] <= row["titleTop"] + 1, row          # 접힌 주문번호가 아래 상품명을 덮지 않는다
        assert row["target"] >= 43.5, row                              # 누르는 자리는 줄 수와 상관없이 44px 이상
