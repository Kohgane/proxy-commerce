"""tests/test_round3_task_walkthroughs_1231.py — 12-31 사용성 3차(일을 처음부터 끝까지 걸어 보기) 1~14.

판매자가 실제로 하는 일을 따라가다 막힌 자리를 고친 것을 잠근다:
잠깐 안 닿은 스마트스토어에 「고친 뒤…」(1) · 안 열리는 사진이 사라지는 갤러리(2) · 수집만 한 사람에게 「수집하세요」(3) ·
정산은 아는 수수료를 계산기는 모른다(4) · 영어 말풍선만 뜨는 구매 주소 칸(5) · 적어도 안 보이는 원가(6) ·
「취소」가 둘인 상태 대화상자(7) · 눌러도 아무 일 없는 폰 주문 카드(8) · 지운 상품을 「수집 실패」(9) ·
끊긴 연결을 「키 만료」(10) · 새 창에서 연결하고 돌아와도 그대로인 마켓 칸(11) · 「이미지 URL」(12) ·
말없이 비어 있는 마진 계산기 원가(13) · 어느 주문이 막는지 말하지 않는 일괄 띠(14).

동작은 Flask 시험 클라이언트로, 문구·배치는 템플릿·CSS·화면 스크립트로, 화면에서만 보이는 것은 브라우저로 본다
(파이썬 소스는 글자로 읽지 않는다). 브라우저 시험은 밖으로 나가는 요청을 전부 빈 응답으로 막는다.
"""
from __future__ import annotations

import json
import os
import re
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TPL = ROOT / "src" / "seller_console" / "templates"
LOCALE = ROOT / "src" / "seller_console" / "locale" / "en"
CSS = (ROOT / "src" / "static" / "app.css").read_text(encoding="utf-8")
ORDERS_JS = (ROOT / "src" / "seller_console" / "static" / "orders.js").read_text(encoding="utf-8")
SELLER = "r3w-seller"
BROWSER = pytest.mark.skipif(not os.path.exists("/opt/pw-browsers/chromium") and not os.environ.get("KGP_REQUIRE_BROWSER"),
                             reason="브라우저 없음")
_OVER = "() => document.documentElement.scrollWidth - innerWidth"
NAVER_KEYS = {"NAVER_CLIENT_ID": "app-id", "NAVER_CLIENT_SECRET": "$2a$04$abcdefghijklmnopqrstuu"}
NAVER_ENV = {"NAVER_COMMERCE_CLIENT_ID": "app-id", "NAVER_COMMERCE_CLIENT_SECRET": "$2a$04$abcdefghijklmnopqrstuu"}


def _t(name: str) -> str:
    return (TPL / name).read_text(encoding="utf-8")


def _rule(selector: str) -> str:
    found = re.findall(re.escape(selector) + r"\s*\{([^}]*)\}", CSS)
    assert found, f"CSS 규칙 없음: {selector}"
    return " ".join(found)


@pytest.fixture()
def creds():
    """이 판매자가 저장한 마켓 연결 정보(시험이 채운다) — 비어 있으면 아무 마켓도 연결되지 않은 판매자."""
    return {}


@pytest.fixture()
def seller(monkeypatch, creds):
    """일반 판매자(로그인 게이트 ON). 서버 공용 키는 없다."""
    from src.order_webhook import app  # noqa: F401
    from src.seller_console import market_credentials as mc, views
    monkeypatch.setenv("ADMIN_EMAILS", "owner@example.com")
    monkeypatch.setenv("ADMIN_USER_IDS", "owner-1")
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "1")
    for k in ("COUPANG_ACCESS_KEY", "COUPANG_SECRET_KEY", "COUPANG_VENDOR_ID", "ELEVENST_API_KEY",
              "NAVER_COMMERCE_CLIENT_ID", "NAVER_COMMERCE_CLIENT_SECRET"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(views, "_AUTH_ENABLED", True)
    monkeypatch.setattr(mc, "_load_all", lambda sid: {m: dict(v) for m, v in creds.items()} if sid == SELLER else {})
    from tests.test_z7_orders_scope import _client
    return _client(SELLER, "r3w@example.com")


@pytest.fixture()
def orders_mem(monkeypatch):
    from src.seller_console.orders import sheets_adapter as oa
    monkeypatch.setattr(oa, "_pg_orders", lambda: None)
    oa._MEM.rows[:] = []
    yield oa._MEM
    oa._MEM.rows[:] = []


def _order(order_id, status="paid", marketplace="coupang", **over):
    from tests.test_z7_orders_scope import _row
    row = _row(order_id, SELLER, status, marketplace)
    row["placed_at"] = row["paid_at"] = "2026-12-15T03:00:00"
    row["items_json"] = json.dumps([{"sku": "S1", "title": "캔버스 토트백 베이지", "qty": 1, "unit_price_krw": "39000", "options": {}}],
                                   ensure_ascii=False)
    row.update(over)
    return row


def _item(extra=None):
    from src.seller_console import collect_history_store as ch
    base = {"title_ko": "캔버스 토트백 베이지", "description_ko": "두꺼운 면 캔버스로 만든 토트백입니다.", "price": "58.00",
            "currency": "USD", "images": ["https://cdn.example-shop.com/a.jpg", "https://cdn.example-shop.com/b.jpg"]}
    base.update(extra or {})
    got = ch.append(source="extension", url="https://www.example-shop.com/products/canvas-tote", title="캔버스 토트백 베이지",
                    image="https://cdn.example-shop.com/a.jpg", price="58.00", currency="USD", seller_id=SELLER, extra=base)
    return got if isinstance(got, str) else got["id"]


def _browser(client, width, act, fake=None):
    """Flask 시험 클라이언트를 브라우저 뒤에 세운다. 밖으로 나가는 요청은 빈 응답(사진은 「불러오지 못함」이 된다).
    `fake(method, path)`가 값을 주면 그 JSON으로 답한다. `KGP_SHOT_DIR`가 있으면 `pg.kgp_shot(이름)`이 화면을 그 폴더에 남긴다."""
    pytest.importorskip("playwright.sync_api")
    from urllib.parse import urlparse
    from playwright.sync_api import sync_playwright
    from tests._pw import launch_opts
    sent = []
    with sync_playwright() as p:
        b = p.chromium.launch(**launch_opts())
        pg = b.new_context(viewport={"width": width, "height": 900}).new_page()
        pg.set_default_timeout(8000)
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)[:200]))

        def handle(route):
            q = route.request
            if (urlparse(q.url).hostname or "") != "kgp.test":
                return route.fulfill(status=200, body=b"")
            path = q.url.split("kgp.test", 1)[-1]
            if q.method != "GET":
                sent.append((q.method, path, q.post_data or ""))
            canned = fake(q.method, path) if fake else None
            if canned is not None:
                return route.fulfill(status=200, content_type="application/json", body=json.dumps(canned))
            heads = {k: v for k, v in q.headers.items() if k in ("content-type", "x-csrf-token", "x-requested-with", "accept")}
            r = client.open(path, method=q.method, data=q.post_data_buffer, headers=heads)
            return route.fulfill(status=r.status_code, content_type=r.content_type or "text/plain", body=r.get_data())
        pg.route("**/*", handle)

        def shot(name):
            out = os.environ.get("KGP_SHOT_DIR")
            if out:
                os.makedirs(out, exist_ok=True)
                pg.screenshot(path=os.path.join(out, f"{width}-{name}.png"), full_page=True)
        pg.kgp_shot, pg.kgp_sent, pg.kgp_errors = shot, sent, errors
        try:
            return act(pg)
        finally:
            b.close()


# ── 1: 잠깐 안 닿은 스마트스토어 — 「고친 뒤 마켓 연결에서…」가 아니라 「다시 검증」 ───────────────────

@pytest.mark.parametrize("why,state,kind", [
    ("토큰 발급 실패 — 토큰 요청 실패: HTTPSConnectionPool(host='api.commerce.naver.com'): Read timed out", "fail", "wait"),
    ("토큰 발급 실패 — HTTP 503 Service Unavailable", "fail", "wait"),
    ("토큰 발급 실패 — HTTP 429 too many", "fail", "wait"),
    ("실측 꺼짐", "off", "wait"),
    ("토큰 발급 실패 — HTTP 400 invalid_client", "fail", "key"),
    ("토큰 발급 실패 — HTTP 403 GW.IP_NOT_ALLOWED", "fail", "address"),
    ("키 없음 — 설정하세요", "no_creds", "no_key"),
    ("토큰 발급 실패 — HTTP 418", "fail", "other"),
])
def test_1_cause_kind_separates_waiting_from_fixing(why, state, kind):
    from src.seller_console.smartstore_routing import own_key_kind, own_key_why
    assert own_key_kind(why, state) == kind
    line = own_key_why(why, state)
    if kind == "wait":
        assert "다시 해 주세요" in line and "마켓 연결" not in line
    if kind in ("key", "no_key"):
        assert "마켓 연결" in line


def _precheck_smartstore(monkeypatch, raw, state="fail"):
    from flask import session
    from src.order_webhook import app
    from src.seller_console import market_credentials as mc, smartstore_routing as R
    from src.seller_console.upload_dispatcher import UploadDispatcher
    monkeypatch.setattr(R, "probe", lambda store="", **_k: {"state": state, "ok": False, "raw": raw, "store": store, "label": "스마트스토어"})
    product = {"title": "캔버스 토트백 베이지", "price": 9900, "images": ["/seller/static/icon-512.png"]}
    with app.test_request_context("/seller/collect/prevalidate"):
        session["user_id"], session["user_role"] = SELLER, "seller"
        with mc.isolated_market_env(dict(NAVER_ENV)):
            return UploadDispatcher()._prevalidate_market(dict(product), "smartstore")


def test_1_unreachable_market_asks_to_retry_and_does_not_send_to_connect(monkeypatch):
    res = _precheck_smartstore(monkeypatch, "토큰 요청 실패: HTTPSConnectionPool(host='api.commerce.naver.com', port=443): Read timed out")
    assert res.ok is False and res.hold is True and res.error_code == "smartstore_token_failed"
    assert res.message == "네이버와 연결이 잠시 안 됐어요 — 몇 분 뒤 다시 해 주세요. 키는 그대로 두면 돼요."
    assert res.hint == "몇 분 뒤 「다시 검증」을 눌러 주세요." and not res.action_url       # 「키는 그대로」와 「고치러 가세요」를 함께 말하지 않는다
    off = _precheck_smartstore(monkeypatch, "", state="off")
    assert off.hint == "몇 분 뒤 「다시 검증」을 눌러 주세요." and not off.action_url


@pytest.mark.parametrize("raw", ["HTTP 400 invalid_client", "HTTP 403 GW.IP_NOT_ALLOWED 허용되지 않은 IP"])
def test_1_key_and_address_causes_keep_the_connect_link(monkeypatch, raw):
    res = _precheck_smartstore(monkeypatch, raw)
    assert res.hold is True and res.action_url == "/seller/markets/connect/smartstore"
    assert "마켓 연결" in res.hint and "마켓 연결" in res.message
    assert "invalid_client" not in res.message and "GW." not in res.message


def test_1_result_step_has_a_recheck_button_and_names_only_drawn_buttons():
    html = _t("collect_preview.html")
    assert 'id="btnPvRecheck"' in html and 'onclick="runPrevalidate()">다시 검증</button>' in html
    assert "통과한 마켓이 아직 없어요 — 위 안내대로 한 뒤 다시 검증해 주세요." in html
    assert "위 보류는 버튼(번역하고 다시 검증 · 그래도 등록)이나" not in html           # 없는 단추를 문장에 박아 두지 않는다
    assert "_pvShown.join(' · ')" in html
    assert "border-color: var(--border)" in _rule(".kgp-pv-recheck")


def _pv_fake(results):
    def fake(method, path):
        if method == "POST" and path == "/seller/collect/prevalidate":
            return {"ok": True, "job_id": "j1", "poll": "/seller/collect/prevalidate/j1", "poll_sec": 1}
        if path == "/seller/collect/prevalidate/j1":
            return {"ok": True, "state": "done", "results": results, "pending": []}
        return None
    return fake


def _open_and_prevalidate(pg, item_id):
    pg.goto(f"http://kgp.test/seller/collect/preview/{item_id}")
    pg.evaluate("openUploadModal()")
    pg.wait_for_selector("#uploadModal.show")
    pg.evaluate("document.querySelectorAll('.market-upload-check').forEach(b => { b.checked = true; b.dispatchEvent(new Event('change')); })")
    pg.click("#btnPrevalidate")
    pg.wait_for_selector('[data-role="pv-only-holds"]')


@BROWSER
@pytest.mark.parametrize("width", [1280, 390])
def test_1_hold_card_offers_recheck_and_no_phantom_buttons(seller, creds, width):
    creds["smartstore"] = dict(NAVER_KEYS)
    item_id = _item()
    wait = [{"market": "smartstore", "market_label": "스마트스토어", "ok": False, "hold": True, "error_code": "smartstore_token_failed",
             "message": "네이버와 연결이 잠시 안 됐어요 — 몇 분 뒤 다시 해 주세요. 키는 그대로 두면 돼요.",
             "hint": "몇 분 뒤 「다시 검증」을 눌러 주세요.", "fixes": []}]

    def act(pg):
        _open_and_prevalidate(pg, item_id)
        pg.kgp_shot("1-prevalidate-wait")
        step = pg.locator("#stepPrevalidate")
        text = step.inner_text()
        box = pg.evaluate("""() => { const m = document.querySelector('#uploadModal .modal-content').getBoundingClientRect();
            return [...document.querySelectorAll('#stepPrevalidate button')].filter(b => b.offsetParent)
              .map(b => { const r = b.getBoundingClientRect(); return [b.textContent.trim(), r.left >= m.left - 1 && r.right <= m.right + 1, Math.round(r.height)]; }); }""")
        before = len([s for s in pg.kgp_sent if s[1] == "/seller/collect/prevalidate"])
        pg.click("#btnPvRecheck")
        pg.wait_for_selector('[data-role="pv-only-holds"]')
        after = len([s for s in pg.kgp_sent if s[1] == "/seller/collect/prevalidate"])
        return text, box, pg.locator('[data-role="action-link"]').count(), before, after, pg.evaluate(_OVER), pg.kgp_errors
    text, box, links, before, after, over, errors = _browser(seller, width, act, _pv_fake(wait))
    assert "통과한 마켓이 아직 없어요 — 위 안내대로 한 뒤 다시 검증해 주세요." in text
    assert "그래도 등록" not in text and "번역하고 다시 검증" not in text and "마켓 연결에서" not in text
    assert links == 0                                                    # 기다리면 되는 일에 「채우러 가기」 단추가 없다
    assert [b[0] for b in box] == ["← 다시 선택", "다시 검증", "통과 마켓에 업로드"], box
    assert all(inside for _n, inside, _h in box), box                    # 폰에서도 단추가 대화상자 안에서 끝난다
    assert after == before + 1                                           # 「다시 검증」이 실제로 사전검증을 다시 부른다
    assert over <= 0 and not errors, (over, errors)


@BROWSER
def test_1_sentence_names_the_buttons_that_are_actually_on_the_card(seller, creds):
    creds["smartstore"] = dict(NAVER_KEYS)
    item_id = _item()
    held = [{"market": "smartstore", "market_label": "스마트스토어", "ok": False, "hold": True, "error_code": "needs_translate",
             "message": "옵션 이름이 아직 외국어예요.", "hint": "", "fixes": ["translate"]}]

    def act(pg):
        _open_and_prevalidate(pg, item_id)
        return (pg.locator('[data-role="pv-only-holds"]').inner_text(), pg.locator('[data-role="pv-translate-recheck"]').count(),
                pg.locator("#btnPvRecheck").is_visible())
    line, button, recheck = _browser(seller, 1280, act, _pv_fake(held))
    assert line == "통과한 마켓이 아직 없어요 — 위 보류는 버튼(번역하고 다시 검증)이나 보강으로 풀 수 있어요."
    assert button == 1 and recheck and "그래도 등록" not in line


# ── 2 · 12: 안 열리는 사진도 칸은 남는다 · 「이미지 URL」 대신 「사진 주소」 ────────────────────

def test_2_failed_photo_keeps_its_tile_and_its_delete_button():
    html = _t("collect_preview.html")
    assert "this.parentElement.style.display" not in html                # 칸을 통째로 숨기지 않는다
    assert 'onerror="kgpGalleryImgFail(this)"' in html and 'onerror="kgpImgBroken(this)"' in html
    assert 'id="imageGalleryFail"' in html and "불러오지 못한 사진" in html
    assert "장을 불러오지 못했어요 — 지우거나 " in html and "「원본에서 다시 수집」을 눌러 주세요." in html
    assert "display: flex" in _rule(".kgp-gimg.is-broken .kgp-gimg-act")   # 삭제 단추는 올리지 않아도 보인다
    assert "84px" in _rule(".kgp-img-broken")


@BROWSER
@pytest.mark.parametrize("width", [1280, 820, 390])
def test_2_gallery_shows_placeholders_a_count_and_delete_works(seller, width):
    item_id = _item()

    def act(pg):
        pg.goto(f"http://kgp.test/seller/collect/preview/{item_id}")
        pg.evaluate("kgpEtab('thumb')")
        pg.wait_for_selector("#imageGallery .kgp-gimg.is-broken")
        pg.wait_for_function("document.querySelectorAll('#imageGallery .kgp-gimg.is-broken').length === 2")
        pg.kgp_shot("2-gallery-broken")
        look = pg.evaluate("""() => [...document.querySelectorAll('#imageGallery .kgp-gimg')].map(c => {
            const r = c.getBoundingClientRect(), ph = c.querySelector('.kgp-img-broken'), del = c.querySelector('.kgp-gimg-del').getBoundingClientRect();
            const p = ph.getBoundingClientRect(), s = ph.querySelector('span');
            return {shown: getComputedStyle(c).display !== 'none' && r.width > 40, text: ph.innerText.trim(),
                    fits: s.scrollWidth <= ph.clientWidth + 1 && s.getBoundingClientRect().bottom <= p.bottom + 1,
                    del: getComputedStyle(c.querySelector('.kgp-gimg-act')).display, delIn: del.width > 0 && del.right <= r.right + 1}; })""")
        note = pg.locator("#imageGalleryFail").inner_text()
        pg.locator("#imageGallery .kgp-gimg-del").nth(1).click()
        pg.wait_for_function("document.querySelectorAll('#imageGallery .kgp-gimg').length === 1")
        pg.wait_for_function("document.getElementById('imageGalleryFail').textContent.includes('사진 1장')")
        return look, note, pg.locator("#imageGalleryFail").inner_text(), pg.evaluate(_OVER), pg.kgp_errors
    look, note, after, over, errors = _browser(seller, width, act)
    assert len(look) == 2 and all(t["shown"] and t["text"] == "불러오지 못한 사진" and t["fits"] for t in look), look
    assert all(t["del"] == "flex" and t["delIn"] for t in look), look
    assert note == "사진 2장을 불러오지 못했어요 — 지우거나 「원본에서 다시 수집」을 눌러 주세요."
    assert after.startswith("사진 1장을 불러오지 못했어요")
    assert over <= 0 and not errors, (over, errors)


def test_12_photo_address_words_replace_url():
    html = _t("collect_preview.html")
    for gone in ("이미지 URL", "URL 확인", "‘고급’에서", "http(s):// 로 시작하는"):
        assert gone not in html, gone
    assert html.count('placeholder="사진 주소 붙여넣기"') == 2                 # 썸네일 탭 · 상세 블록
    for text in ("'사진 주소를 넣어 주세요.'", "'사진 주소는 https:// 로 시작해야 해요.'",
                 "'사진을 불러오지 못했어요 — 주소를 확인하거나 아래 ‘사진 주소 직접 고치기’에서 넣어 주세요.'"):
        assert text in html, text
    assert ">사진 주소 직접 고치기</summary>" in html                           # 알림이 가리키는 접힘이 실제로 그 이름이다


# ── 3: 가격 규칙 미리보기 — 마켓에 올린 상품만 잰다고 말한다 ──────────────────────────────

def test_3_preview_counts_collected_but_unlisted_products(seller):
    _item()
    r = seller.post("/seller/pricing/simulate")
    body = r.get_json()
    assert r.status_code == 200 and body["results"]["evaluated"] == 0
    assert body["results"]["unlisted_collected"] == 1


def test_3_empty_preview_says_only_listed_products_are_counted():
    html = _t("pricing_rules.html")
    assert "마켓에 올린 상품만 미리 계산해요. 아직 올린 상품이 없어요 — 수집한 상품에서 마켓에 등록한 뒤 다시 눌러 주세요." in html
    assert "' 수집한 상품 ' + unlisted + '개는 등록 전이라 빠졌어요.'" in html
    assert "상품을 수집하거나 마켓에 올린 뒤" not in html
    assert '<a href="/seller/collect/history">수집한 상품 보기</a>' in html


# ── 4: 수수료를 모르는 마켓 — 계산기와 장부·정산이 같은 말을 한다 ───────────────────────────

@pytest.fixture()
def fees(monkeypatch):
    """쿠팡만 수수료를 아는 서버."""
    import src.price as price
    monkeypatch.setattr(price, "commission_pct", lambda market: (Decimal("10.8"), "") if market == "coupang" else (None, "모름"))


def _compare(client, **over):
    body = {"buy_price": 100, "currency": "KRW", "qty": 1, "forwarder_fee": 0, "international_shipping": 0,
            "domestic_shipping": 3000, "customs_rate": 0, "target_margin_pct": 25, "fx_override": 1,
            "marketplaces": ["coupang", "smartstore", "11st", "kohganemultishop", "shopify"]}
    body.update(over)
    r = client.post("/seller/pricing/compare", json=body)
    assert r.status_code == 200, r.get_data(as_text=True)
    return {x["marketplace"]: x for x in r.get_json()["results"]}


def test_4_calculator_reports_the_same_default_the_ledger_estimates_with(seller, fees):
    from src.seller_console.net_profit import _fee
    got = _compare(seller)
    assert got["coupang"]["default_fee_pct"] is None                      # 아는 수수료에는 추정값을 내밀지 않는다
    for market in ("smartstore", "11st", "kohganemultishop", "shopify"):
        pct, estimated = _fee(market)
        assert estimated and Decimal(got[market]["default_fee_pct"]) == pct, market
        assert not got[market]["fee_known"] and not got[market]["recommended_price"]      # 스스로는 계산하지 않는다
    assert re.fullmatch(r"\d+\.\d+", got["smartstore"]["default_fee_pct"])
    used = _compare(seller, commissions={"smartstore": float(got["smartstore"]["default_fee_pct"])})
    assert used["smartstore"]["fee_manual"] and used["smartstore"]["recommended_price"] > 0
    assert used["smartstore"]["default_fee_pct"] == got["smartstore"]["default_fee_pct"]


def test_4_both_screens_use_the_same_words():
    pc = _t("pricing_console.html")
    assert "'이 마켓은 내 수수료율을 아직 몰라요. '" in pc and "'장부·정산은 마켓 기본값 ' + r.default_fee_pct + '%로 어림해요(추정). '" in pc
    assert "'추정 ' + r.default_fee_pct + '%로 계산해 보기'" in pc and "'추정 수수료 ' + r.default_fee_pct + '%로 계산'" in pc
    assert "수수료율이 아직 준비되지 않아" not in pc
    st = _t("settlement.html")
    # 계산기에 적은 수수료율은 저장되지 않는다 — 장부가 바뀐다고 읽히지 않게 「미리 본다」고만 말한다.
    key = '내 수수료율로 계산한 값은 <a class="kgp-tap" href="/seller/pricing">마진 계산기</a>에서 미리 볼 수 있어요(장부 숫자는 바뀌지 않아요).'
    assert "tx('" + key + "')" in st
    en = json.loads((LOCALE / "settlement.json").read_text(encoding="utf-8"))
    assert 'href="/seller/pricing"' in en[key] and "margin calculator" in en[key] and "do not change" in en[key]
    assert "적어 보세요" not in st
    assert "var(--touch-min)" in _rule(".pr-fee-est")


@BROWSER
@pytest.mark.parametrize("width", [1280, 390])
def test_4_estimate_button_fills_the_fee_and_labels_the_result(seller, fees, width):
    def act(pg):
        pg.goto("http://kgp.test/seller/pricing")
        pg.fill("#buyPrice", "58")
        pg.click("#calcBtn")
        pg.wait_for_selector('[data-role="fee-estimate"]')
        pg.kgp_shot("4-calculator-unknown-fee")
        card = pg.locator(".op-card", has=pg.locator('[data-role="fee-estimate"]')).first
        before = card.inner_text()
        size = card.locator('[data-role="fee-estimate"]').evaluate(
            "b => { const r = b.getBoundingClientRect(), c = b.closest('.op-card').getBoundingClientRect(); return [Math.round(r.height), r.right <= c.right + 1]; }")
        pct = card.locator('[data-role="fee-estimate"]').inner_text()
        card.locator('[data-role="fee-estimate"]').click()
        pg.wait_for_function("document.body.innerText.includes('추정 수수료 ')")
        pg.kgp_shot("4-calculator-estimated")
        return before, size, pct, pg.locator("#resultsContainer, body").first.inner_text(), pg.evaluate(_OVER), pg.kgp_errors
    before, size, pct, after, over, errors = _browser(seller, width, act)
    assert "이 마켓은 내 수수료율을 아직 몰라요." in before and "장부·정산은 마켓 기본값" in before and "어림해요(추정)" in before
    assert re.fullmatch(r"추정 \d+\.\d+%로 계산해 보기", pct), pct
    assert size[1] and (size[0] >= 44 or width > 768), size
    assert re.search(r"추정 수수료 \d+\.\d+%로 계산", after)
    assert over <= 0 and not errors, (over, errors)


# ── 5 · 6: 구매 주소·원가 — 우리말 안내, 저장하면 그 줄에 원가가 보인다 ─────────────────────────

def test_5_cost_form_explains_in_korean_instead_of_browser_bubbles():
    html = _t("orders.html")
    assert '<form id="order-cost-form" class="d-grid gap-2" novalidate>' in html
    assert "<label>{{ tx('구매한 상품 페이지 주소') }}<input type=\"text\" inputmode=\"url\"" in html
    assert """placeholder="{{ tx('쇼핑몰 상품 페이지를 붙여 넣으세요') }}\"""" in html and 'type="url" name="url"' not in html
    for text in ('kt("주소는 쇼핑몰 상품 페이지를 그대로 붙여 넣어 주세요")', 'kt("원가는 1원 이상으로 적어 주세요")', 'address = "https://" + address'):
        assert text in ORDERS_JS, text


def test_6_saved_cost_is_printed_under_the_amount(seller, orders_mem):
    orders_mem.rows.extend([_order("A-1001", landed_cost_krw="21000"), _order("A-1002")])
    html = seller.get("/seller/orders").get_data(as_text=True)
    with_cost = html[html.index('data-order-row="coupang::A-1001"'):html.index('data-order-row="coupang::A-1002"')]
    without = html[html.index('data-order-row="coupang::A-1002"'):]
    without = without[:without.index("</tr>")]
    assert '<small class="od-cost text-muted" data-role="order-cost">원가 21,000원</small>' in with_cost
    assert '<small class="od-cost text-muted d-none" data-role="order-cost"></small>' in without
    assert "저장했어요 — 순이익은 장부·정산에서 볼 수 있어요" in ORDERS_JS and "구매 주소와 원가를 저장했어요." not in ORDERS_JS
    assert "flex-direction:column" in _rule(".od-page .od-amount").replace(" ", "")


@BROWSER
@pytest.mark.parametrize("width", [1280, 390])
def test_5_6_typing_a_bare_address_saves_and_the_row_shows_the_cost(seller, orders_mem, width):
    orders_mem.rows.append(_order("A-1001"))

    def act(pg):
        pg.goto("http://kgp.test/seller/orders")
        pg.evaluate("""() => { const b = document.querySelector('button[data-endpoint]'); b.closest('[popover]').showPopover(); b.click(); }""")
        pg.wait_for_selector("#order-cost-dialog[open]")
        label = pg.locator("#order-cost-form label").first.inner_text()
        pg.fill('#order-cost-form [name="url"]', "그냥 메모")
        pg.fill('#order-cost-form [name="cost"]', "21000")
        pg.click('#order-cost-form [type="submit"]')
        bad_url = pg.locator('#order-cost-form [role="alert"]').inner_text()
        pg.fill('#order-cost-form [name="url"]', "example-shop.com/products/canvas-tote")
        pg.fill('#order-cost-form [name="cost"]', "0")
        pg.click('#order-cost-form [type="submit"]')
        bad_cost = pg.locator('#order-cost-form [role="alert"]').inner_text()
        pg.kgp_shot("5-cost-dialog-message")
        nothing_sent = [s for s in pg.kgp_sent if s[1].endswith("/cost")]
        pg.fill('#order-cost-form [name="cost"]', "21000")
        pg.click('#order-cost-form [type="submit"]')
        pg.wait_for_selector("#order-cost-dialog:not([open])", state="attached")
        pg.wait_for_function("""() => { const e = document.querySelector('[data-role="order-cost"]'); return e && !e.classList.contains('d-none'); }""")
        pg.kgp_shot("6-row-with-cost")
        cost = pg.evaluate("""() => { const e = document.querySelector('[data-role="order-cost"]'), r = e.getBoundingClientRect(),
            a = e.previousElementSibling.getBoundingClientRect(), row = e.closest('tr').getBoundingClientRect();
            return [e.textContent, r.top >= a.bottom - 1, r.right <= row.right + 1 && r.left >= row.left - 1]; }""")
        toast = pg.locator(".pc-toast").last.inner_text()
        return label, bad_url, bad_cost, list(nothing_sent), [s for s in pg.kgp_sent if s[1].endswith("/cost")], cost, toast, pg.evaluate(_OVER), pg.kgp_errors
    label, bad_url, bad_cost, early, posts, cost, toast, over, errors = _browser(seller, width, act)
    assert label.startswith("구매한 상품 페이지 주소")
    assert bad_url == "주소는 쇼핑몰 상품 페이지를 그대로 붙여 넣어 주세요"
    assert bad_cost == "원가는 1원 이상으로 적어 주세요" and early == []        # 잘못된 값은 보내지 않고 대화상자 안에 이유를 적는다
    assert len(posts) == 1 and json.loads(posts[0][2]) == {"url": "https://example-shop.com/products/canvas-tote", "cost": "21000"}
    assert orders_mem.rows[0]["landed_cost_krw"] == "21000" and orders_mem.rows[0]["source_url"] == "https://example-shop.com/products/canvas-tote"
    assert cost == ["원가 21,000원", True, True], cost                         # 금액 아래 한 줄, 줄(카드) 안에서 끝난다
    assert "저장했어요 — 순이익은 장부·정산에서 볼 수 있어요" in toast
    assert over <= 0 and not errors, (over, errors)


# ── 7 · 14: 상태 대화상자의 「취소」 둘 · 일괄 띠가 어느 주문이 막는지 말한다 ─────────────────────

def test_7_status_dialogs_close_with_close_and_other_dialogs_keep_cancel():
    html = _t("orders.html")
    for save in ('id="statusSaveButton"', 'id="bulkStatusSaveButton"'):
        foot = html[:html.index(save)]
        foot = foot[foot.rindex('<div class="modal-footer">'):]
        assert """data-bs-dismiss="modal">{{ tx('닫기') }}</button>""" in foot and ">{{ tx('취소') }}</button>" not in foot
    cost = html[html.index('id="order-cost-dialog"'):html.index("</dialog>")]
    assert ">{{ tx('취소') }}</button>" in cost                                          # 「취소」 상태가 없는 대화상자는 그대로
    assert 'orderStatusChoiceName = value => (value === "canceled" && orderLabels.status?.canceled) ? kt("주문 취소")' in ORDERS_JS
    assert ORDERS_JS.count("${orderStatusChoiceName(status)}</option>") == 2


@BROWSER
@pytest.mark.parametrize("width", [1280, 390])
def test_7_14_dialog_options_and_bulk_hint_in_the_browser(seller, orders_mem, width):
    orders_mem.rows.extend([_order("A-1001", "paid"), _order("A-1002", "preparing"), _order("A-1003", "shipped", courier="CJ대한통운", tracking_no="123456789012")])

    def act(pg):
        pg.goto("http://kgp.test/seller/orders")
        pick = "ids => document.querySelectorAll('.order-row-chk').forEach(c => { if (ids.includes(c.dataset.orderId) !== c.checked) c.click(); })"
        pg.evaluate(pick, ["A-1001", "A-1002"])
        two = pg.locator("#bulkActionHint").inner_text()
        pg.kgp_shot("14-bulk-hint")
        hint_box = pg.evaluate("""() => { const h = document.getElementById('bulkActionHint').getBoundingClientRect(); return h.right <= innerWidth + 1 && h.left >= -1; }""")
        pg.evaluate(pick, ["A-1002", "A-1003"])
        past = pg.locator("#bulkActionHint").inner_text()
        pg.evaluate(pick, ["A-1002"])
        fine = [pg.locator("#bulkActionHint").inner_text(), pg.locator("#bulkShipButton").is_disabled()]
        pg.evaluate(pick, [])
        none = pg.locator("#bulkActionHint").inner_text()
        pg.evaluate("openStatusPrompt('coupang', 'A-1001', 'paid')")
        pg.wait_for_selector("#statusModal.show")
        pg.kgp_shot("7-status-dialog")
        options = pg.evaluate("[...document.querySelectorAll('#sm-next-status option')].map(o => o.textContent)")
        buttons = pg.evaluate("[...document.querySelectorAll('#statusModal .modal-footer button')].map(b => b.textContent.trim())")
        badge = pg.evaluate("[...document.querySelectorAll('select[name=status] option, #statusFilter option')].map(o => o.textContent.trim())")
        return two, hint_box, past, fine, none, options, buttons, badge, pg.evaluate(_OVER), pg.kgp_errors
    two, hint_box, past, fine, none, options, buttons, badge, over, errors = _browser(seller, width, act)
    assert "결제완료 1건은 먼저 ‘상품준비중’으로 바꿔야 배송중으로 기록할 수 있어요" in two and "배송중으로 바꿀 수 있는 주문만" not in two
    assert hint_box                                                          # 긴 안내도 화면 안에서 줄바꿈된다
    assert "배송중 1건은 이미 지난 단계라 빼 주세요" in past
    assert fine[1] is False and "빼 주세요" not in fine[0] and "먼저" not in fine[0]      # 막는 주문이 없으면 덧붙이지 않는다
    assert none == "주문을 고르면 한꺼번에 처리할 수 있어요."
    assert options == ["상품준비중", "주문 취소", "환불요청"], options
    assert buttons == ["닫기", "저장"], buttons
    assert "주문 취소" not in badge                                          # 걸러 보기·뱃지의 상태 이름은 그대로 「취소」
    assert over <= 0 and not errors, (over, errors)


def test_14_hint_is_built_from_the_selection():
    assert "function shipBlockNote(selectedOrders)" in ORDERS_JS
    assert '(STATUS_TRANSITIONS[order.status] || []).includes("shipped")' in ORDERS_JS
    assert '건은 이미 지난 단계라 빼 주세요", { name, count })' in ORDERS_JS and '건은 배송중으로 바꿀 수 없어 빼 주세요", { name, count })' in ORDERS_JS


# ── 8: 폰 주문 카드를 누르면 그 주문이 열린다 ────────────────────────────────────────

def test_8_phone_order_cards_link_to_the_order_and_tiles_use_the_same_words(seller, orders_mem):
    orders_mem.rows.append(_order("A-1001"))
    html = seller.get("/seller/m?tab=orders").get_data(as_text=True)
    link = re.search(r'<a class="m-order-link[^"]*" data-role="m-order" href="([^"]+)"', html)
    assert link, "주문 카드에 누를 자리가 없다"
    href = link.group(1).replace("&amp;", "&")
    assert href.startswith("/seller/orders?") and "marketplace=coupang" in href and "search=A-1001" in href
    target = seller.get(href).get_data(as_text=True)
    assert 'data-order-row="coupang::A-1001"' in target                     # 눌러 간 화면에 그 주문이 있다
    for word in ("신규(오늘)", "발송대기", "배송중", "반품·환불·교환"):
        assert f'<div class="small text-muted">{word}</div>' in html, word
    assert ">배송대기<" not in html
    orders_page = _t("orders.html")
    for word in ("신규(오늘)", "발송대기", "반품·환불·교환"):
        assert f"<div class=\"od-stat-k\">{{{{ tx('{word}') }}}}</div>" in orders_page, word   # 두 화면이 같은 낱말을 쓴다
    assert "var(--touch-min)" in _rule(".m-order-link") and "min-width: 0" in _rule(".m-order-main")


@BROWSER
def test_8_phone_card_is_a_full_width_tap_target(seller, orders_mem):
    orders_mem.rows.append(_order("A-1001", items_json=json.dumps(
        [{"sku": "S1", "title": "SPORTLINK 3in1 스마트워치 호환 충전 거치대 무선 고속 충전 블랙 실리콘 스트랩 포함", "qty": 1, "unit_price_krw": "39000"}],
        ensure_ascii=False)))

    def act(pg):
        pg.goto("http://kgp.test/seller/m?tab=orders")
        pg.wait_for_selector('[data-role="m-order"]')
        pg.kgp_shot("8-phone-orders")
        box = pg.evaluate("""() => { const a = document.querySelector('[data-role="m-order"]'), r = a.getBoundingClientRect(), c = a.closest('.m-card').getBoundingClientRect();
            const tiles = [...document.querySelectorAll('#pane-orders .m-kpi .small')].map(t => t.scrollWidth <= t.clientWidth + 1);
            return {h: Math.round(r.height), wide: r.width >= c.width - 20, tiles}; }""")
        pg.click('[data-role="m-order"]')
        pg.wait_for_url("**/seller/orders?**")
        return box, pg.url, pg.locator('[data-order-row="coupang::A-1001"]').count(), pg.evaluate(_OVER)
    box, url, rows, over = _browser(seller, 390, act)
    assert box["h"] >= 44 and box["wide"] and all(box["tiles"]), box          # 44px 이상 · 카드 너비 · 타일 글자가 잘리지 않는다
    assert "search=A-1001" in url and rows == 1 and over <= 0


# ── 9: 없는 상품 — 「수집 실패」가 아니라 「상품을 찾지 못했어요」 ─────────────────────────────

def test_9_missing_product_page_uses_plain_words_and_hides_the_raw_id(seller):
    r = seller.get("/seller/collect/preview/doesnotexist1")
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    assert "<title>상품을 찾지 못했어요" in html and 'data-role="preview-missing">상품을 찾지 못했어요</h4>' in html
    assert "지웠거나, 수집이 끝까지 저장되지 않았을 수 있어요." in html and "다시 수집해 주세요." in html
    body = html[html.index('data-role="preview-missing"'):]
    for dev in ("수집 실패", "서버 저장 미완", "항목 ID", "doesnotexist1", "다른 계정의 항목"):
        assert dev not in body, dev
    assert "다시 수집하기" in body and "수집한 상품으로" in body


# ── 10: 연결 확인 — 끊긴 것을 「키가 만료됐어요」라고 하지 않는다 ───────────────────────────

@pytest.mark.parametrize("detail,code", [
    ("토큰 발급 실패 — HTTPSConnectionPool(host='api.commerce.naver.com', port=443): Max retries exceeded with url: /external/v1/oauth2/token "
     "(Caused by NameResolutionError: Failed to resolve)", "unreachable"),
    ("HTTPSConnectionPool(host='api-gateway.coupang.com', port=443): Read timed out. (read timeout=10)", "unreachable"),
    ("('Connection aborted.', OSError('blocked'))", "unreachable"),
    ("HTTP 503: upstream unavailable", "unreachable"),
    ("HTTP 429: too many requests", "unreachable"),
    ("토큰 발급 실패 — HTTP 403 GW.IP_NOT_ALLOWED", "address_blocked"),
    ("HTTP 401 unauthorized", "token_expired"),
    ("Invalid access token", "token_expired"),
    ("Connection rejected: access token expired", "token_expired"),
    ("토큰 발급 실패 — HTTP 400 invalid_client", "token_expired"),
    ("HTTP 401: {\"message\": \"connection refused by policy\"}", "token_expired"),   # 401이면 키 문제다
    ("HTTP 403 scope", "scope_insufficient"),
    ("토큰 발급 실패 — HTTP 400 잘못된 요청 /oauth2/token", "api_error"),          # 주소에 token이 있다고 키 만료가 아니다
    ("무슨 일인지 모를 오류", "api_error"),
])
def test_10_error_code_tells_unreachable_from_expired(detail, code):
    from src.seller_console.market_integration_diagnostics import _parse_error_code
    assert _parse_error_code(detail) == code


def test_10_connect_check_reports_unreachable_for_a_network_failure(seller, creds, monkeypatch):
    from src.seller_console.market_adapters.smartstore_adapter import SmartStoreAdapter
    creds["smartstore"] = dict(NAVER_KEYS)
    monkeypatch.setattr(SmartStoreAdapter, "health_check", lambda self: {
        "status": "fail", "detail": "토큰 발급 실패 — HTTPSConnectionPool(host='api.commerce.naver.com', port=443): Max retries exceeded "
                                    "with url: /external/v1/oauth2/token (Caused by NewConnectionError)"})
    r = seller.post("/seller/markets/connect/smartstore/test", json={"values": {}, "expected_client_id": "app-id"})
    body = r.get_json()
    assert r.status_code == 200 and body["ok"], body
    assert body["result"]["status"] == "unreachable"                          # 예전: token_expired → 「키가 만료됐어요」


def test_10_connect_screen_has_a_sentence_for_each_cause():
    html = _t("markets_connect.html")
    assert "unreachable: '{{ tx('마켓과 연결이 잠시 안 됐어요 — 키는 그대로 두고 몇 분 뒤 다시 눌러 주세요.') }}'" in html
    assert "address_blocked: '{{ tx('마켓이 고가브릿지 주소를 아직 허용하지 않아요 — 이 화면 위쪽의 주소를 마켓의 허용 목록에 넣어 주세요.') }}'" in html
    assert "{{ tx('허용 주소 준비 중이에요 — ') }}" in html and "ask.href = '/contact'" in html
    assert "{{ tx('연결 확인에 실패했어요. 입력한 연결 정보를 확인해 주세요.') }}" in html
    assert "입력한 연결 정보와 허용 주소를 확인해 주세요" not in html            # 주소가 원인일 때만 주소를 말한다
    en = json.loads((LOCALE / "markets_connect.json").read_text(encoding="utf-8"))
    for key in ("마켓과 연결이 잠시 안 됐어요 — 키는 그대로 두고 몇 분 뒤 다시 눌러 주세요.", "허용 주소 준비 중이에요 — ",
                "마켓이 고가브릿지 주소를 아직 허용하지 않아요 — 이 화면 위쪽의 주소를 마켓의 허용 목록에 넣어 주세요.",
                "연결 확인에 실패했어요. 입력한 연결 정보를 확인해 주세요."):
        assert en.get(key) and not re.search(r"[가-힣]", en[key]), key
    assert "연결 확인에 실패했어요. 입력한 연결 정보와 허용 주소를 확인해 주세요." not in en


@BROWSER
@pytest.mark.parametrize("status,want,link", [
    ("unreachable", "마켓과 연결이 잠시 안 됐어요 — 키는 그대로 두고 몇 분 뒤 다시 눌러 주세요.", 0),
    ("address_blocked", "허용 주소 준비 중이에요 — 문의하기", 1),              # 이 시험 서버에는 보여 줄 허용 주소가 없다
    ("token_expired", "키가 만료됐어요. 새 키를 발급받아 주세요.", 0),
    ("api_error", "연결 확인에 실패했어요. 입력한 연결 정보를 확인해 주세요.", 0),
])
def test_10_result_line_in_the_browser(seller, creds, monkeypatch, status, want, link):
    from src.seller_console import views
    monkeypatch.setattr(views, "_allowlist_ips", lambda *a, **k: {}, raising=False)
    creds["smartstore"] = dict(NAVER_KEYS)

    def fake(method, path):
        if method == "POST" and path == "/seller/markets/connect/smartstore/test":
            return {"ok": True, "result": {"status": status, "market": "smartstore"}}
        return None

    def act(pg):
        pg.goto("http://kgp.test/seller/markets/connect/smartstore")
        has_address = pg.locator('[data-role="allow-ip-box"] code').count()
        pg.evaluate("""() => { const f = [...document.querySelectorAll('.mc-drawer-form, form')].find(x => x.querySelector('[data-role="test-result"]'));
            renderTestResult(f, %s); }""" % json.dumps({"status": status}))
        box = pg.locator('[data-role="test-result"]:not(.d-none)').first
        if status == "unreachable":
            pg.kgp_shot("10-connect-unreachable")
        return has_address, box.inner_text().strip(), box.locator('a[href="/contact"]').count(), pg.kgp_errors
    has_address, text, links, errors = _browser(seller, 390, act, fake)
    if status == "address_blocked" and has_address:
        assert text.startswith("마켓이 고가브릿지 주소를 아직 허용하지 않아요") and links == 0
    else:
        assert text == want and links == link, (text, links)
    assert "허용 주소를 확인" not in text and not errors


# ── 11: 새 창에서 연결하고 돌아오면 마켓 칸이 따라온다 ──────────────────────────────────

def test_11_modal_marks_what_is_redrawn_and_says_it_will_follow(seller):
    html = seller.get(f"/seller/collect/preview/{_item()}").get_data(as_text=True)
    for role in ('data-role="market-count"', 'data-role="market-select-all"', 'data-role="market-actions"'):
        assert html.count(role) == 1, role
    assert 'data-role="market-return-note">연결을 마치고 이 화면으로 돌아오면 자동으로 반영돼요.</p>' in html
    assert "document.addEventListener('visibilitychange', () => { if (!document.hidden) kgpRefreshMarketTiles(); });" in html
    assert "window.addEventListener('focus', () => kgpRefreshMarketTiles());" in html


@BROWSER
@pytest.mark.parametrize("width", [1280, 390])
def test_11_tiles_count_and_button_follow_a_connection_made_in_another_tab(seller, creds, width):
    item_id = _item()

    def act(pg):
        pg.goto(f"http://kgp.test/seller/collect/preview/{item_id}")
        pg.evaluate("openUploadModal()")
        pg.wait_for_selector("#uploadModal.show")
        pg.kgp_shot("11-modal-none-connected")
        before = [pg.locator('[data-role="market-count"]').inner_text(), pg.locator('[data-role="connect-first"]').count(),
                  pg.locator("#btnPrevalidate").is_visible(), pg.locator('[data-role="market-return-note"]').inner_text()]
        creds["smartstore"] = dict(NAVER_KEYS)                               # 다른 창에서 키를 저장했다
        pg.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        pg.wait_for_selector("#chkSmartstore")
        pg.kgp_shot("11-modal-after-return")
        after = [pg.locator('[data-role="market-count"]').inner_text(), pg.locator('[data-role="connect-first"]').count(),
                 pg.locator("#btnPrevalidate").is_visible(), pg.locator("#btnSelectAllMarkets").count(),
                 pg.locator('[data-role="market-tile-off"]').count()]
        if not pg.is_checked("#chkSmartstore"):
            pg.click('label[for="chkSmartstore"]')
        picked = pg.evaluate("[getSelectedMarkets(), document.querySelector('#chkSmartstore').closest('.market-tile').classList.contains('selected')]")
        return before, after, picked, pg.evaluate(_OVER), pg.kgp_errors
    before, after, picked, over, errors = _browser(seller, width, act)
    assert before[0].startswith("연결된 마켓 0/5") and before[1] == 1 and before[2] is False
    assert before[3] == "연결을 마치고 이 화면으로 돌아오면 자동으로 반영돼요."
    assert after[0].startswith("연결된 마켓 1/5") and after[1] == 0 and after[2] is True and after[3] == 1 and after[4] == 4, after
    assert picked == [["smartstore"], True]                                  # 새로 그린 칸도 고르면 고른 표시가 붙는다
    assert over <= 0 and not errors, (over, errors)


@BROWSER
def test_11_refresh_keeps_what_the_seller_already_ticked(seller, creds):
    creds["smartstore"] = dict(NAVER_KEYS)
    item_id = _item()

    def act(pg):
        pg.goto(f"http://kgp.test/seller/collect/preview/{item_id}")
        pg.evaluate("openUploadModal()")
        pg.wait_for_selector("#uploadModal.show")
        pg.evaluate("() => { const b = document.getElementById('chkSmartstore'); if (b.checked) b.click(); }")
        creds["coupang"] = {"COUPANG_ACCESS_KEY": "a", "COUPANG_SECRET_KEY": "b", "COUPANG_VENDOR_ID": "A00012345"}
        pg.evaluate("window.dispatchEvent(new Event('focus'))")
        pg.wait_for_selector("#chkCoupang")
        return pg.is_checked("#chkSmartstore"), pg.locator('[data-role="market-count"]').inner_text()
    ticked, count = _browser(seller, 1280, act)
    assert ticked is False and count.startswith("연결된 마켓 2/5")           # 풀어 둔 체크를 서버 기본값으로 되돌리지 않는다


# ── 13: 마진 계산기 — 원가를 왜 비웠는지 말하고, 누르면 넣는다 ─────────────────────────────

def test_13_calculator_explains_the_blank_cost():
    html = _t("collect_preview.html")
    assert 'id="mcCostNote" data-role="mc-cost-note" role="status"' in html and 'id="mcCostFill">이 값 넣기</button>' in html
    assert "'오늘 환율을 못 받아 원가를 채우지 않았어요 — 기본 환율로는 약 ' + _fmtKrw(basic) + '원이에요'" in html
    assert "const rate = !_FX_MOCK && _FX && _FX[cur];" in html              # 자동으로는 여전히 채우지 않는다
    assert "var(--touch-min)" in _rule(".kgp-mc-fill")


@BROWSER
@pytest.mark.parametrize("width", [1280, 390])
def test_13_note_shows_the_same_amount_as_the_price_tab_and_fills_on_request(seller, width):
    item_id = _item()

    def act(pg):
        pg.goto(f"http://kgp.test/seller/collect/preview/{item_id}")
        mock = pg.evaluate("_FX_MOCK")
        pg.evaluate("kgpEtab('price')")
        tab = pg.locator("#krwPreview").inner_text()
        pg.evaluate("openMarginCalc()")
        pg.wait_for_selector("#marginCalcModal.show")
        pg.kgp_shot("13-margin-calculator")
        note_shown = pg.locator("#mcCostNote").is_visible()
        note = pg.locator("#mcCostNoteText").inner_text() if note_shown else ""
        empty = pg.input_value("#mcCost")
        box = pg.evaluate("""() => { const b = document.getElementById('mcCostFill').getBoundingClientRect(), m = document.querySelector('#marginCalcModal .modal-content').getBoundingClientRect();
            return [Math.round(b.height), b.right <= m.right + 1]; }""") if note_shown else None
        if note_shown:
            pg.click("#mcCostFill")
        return mock, tab, note_shown, note, empty, box, pg.input_value("#mcCost"), pg.locator("#mcCostNote").is_visible(), pg.evaluate(_OVER), pg.kgp_errors
    mock, tab, shown, note, empty, box, filled, still, over, errors = _browser(seller, width, act)
    assert over <= 0 and not errors, (over, errors)
    if not mock:                                                             # 오늘 환율이 있는 서버면 원가는 처음부터 채워진다
        assert not shown and empty
        return
    amount = re.search(r"약 ([\d,]+)원", tab).group(1)
    assert shown and empty == ""
    assert note == f"오늘 환율을 못 받아 원가를 채우지 않았어요 — 기본 환율로는 약 {amount}원이에요"     # 가격 탭과 같은 금액
    assert box[1] and (box[0] >= 44 or width > 768), box
    assert filled == amount.replace(",", "") and still is False


# ── 새 클래스·CSS 집 규칙 ────────────────────────────────────────────────────────

_NEW_CLASSES = ("kgp-img-broken", "kgp-pv-recheck", "kgp-mc-note", "kgp-mc-fill", "pr-fee-est", "od-amount", "od-cost",
                "m-order-link", "m-order-main")


def test_every_new_class_has_a_rule_and_new_css_keeps_the_house_rules():
    for cls in _NEW_CLASSES:
        assert re.search(r"\." + re.escape(cls) + r"(?![\w-])", CSS), cls
    used = _t("collect_preview.html") + _t("orders.html") + _t("mobile_home.html") + _t("pricing_console.html")
    for cls in _NEW_CLASSES:
        assert cls in used, cls
    blocks = [CSS.split(start, 1)[1].split(end, 1)[0] for start, end in (
        ("/* 못 불러온 사진 — 칸을 숨기지 않는다", "/* 사진 메뉴"),
        ("/* 마진 계산기 「원가를 왜 비웠는지」 줄", ".kgp-w-sm"),
        (".pr-fee-row > .btn {", "\n\n"),
        (".od-page .od-menu .btn {", ".od-page .od-stats"),
        ("/* 폰 홈 › 주문 카드", "\n\n"))]
    for block in blocks:
        for banned in ("border-radius: 50%", "clip-path", "polygon(", "var(--line)", "tabular-nums", "!important",
                       "position: fixed", "transition"):
            assert banned not in block, (banned, block[:60])
        assert not re.search(r"#[0-9a-fA-F]{3,8}\b", block), block[:60]
