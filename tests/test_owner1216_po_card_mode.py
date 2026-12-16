"""오너 브리프 2026-12-16 21:14 · 4 — 확장 「주문 카드 모드」: 칸은 autocomplete·라벨로만 알아보고(사이트별 분기 없음),
결제 버튼은 누르지 않고, 카드 칸은 건드리지 않고, 결제 직전 화면이 카드와 다르면 알린다. 실브라우저에서 본다."""
import json
import os
from pathlib import Path

import pytest

from tests import _pw

ROOT = Path(__file__).resolve().parents[1] / "extensions"
EXT = ROOT / "chrome-collector"
MOD = ROOT / "pending" / "kgp-pocard.js"                       # 감독 확인 전 — 내려받는 확장 밖에 둔다
pytestmark = pytest.mark.skipif(not _pw.chromium_hits() and os.getenv("KGP_REQUIRE_BROWSER") != "1",
                                reason="chromium 없음(로컬) — CI 브라우저 잡에서 돈다")

CARD = {
    "dom": "shop.example", "engine": "shopify", "ref": "KG-1216-7", "route": "fwd", "email": "buyer@example.test",
    "ship": {"first_name": "Gil", "last_name": "Hong", "address1": "1 Warehouse Rd", "address2": "KG-1216-7", "city": "Portland",
             "province": "Oregon", "zip": "97230", "country": "US", "phone": "5035550100"},
    "consignee": {"name": "홍길동", "phone": "010-0000-0000", "zip": "04524", "address1": "서울 중구 세종대로 110", "address2": "101호"},
    "pccc": "P123456789012", "pccc_name": "홍길동",
    "check": {"name": "Walnut Desk Shelf Large", "option": "Natural / Large", "qty": 2, "total": "258.00", "currency": "USD", "card_last4": "0603"},
}

# 쇼피파이꼴: 표준 autocomplete 속성 · 카드 칸 · 결제 버튼
SHOP = """<!doctype html><html><head><meta charset="utf-8"></head><body>
<form id="f" onsubmit="window.__sub=(window.__sub||0)+1;return false">
<input autocomplete="shipping email" id="e"><input autocomplete="shipping given-name" id="fn"><input autocomplete="shipping family-name" id="ln">
<input autocomplete="shipping address-line1" id="a1"><input autocomplete="shipping address-line2" id="a2"><input autocomplete="shipping address-level2" id="c">
<select autocomplete="shipping address-level1" id="st"><option value="">-</option><option value="OR">Oregon</option><option value="WA">Washington</option></select>
<input autocomplete="shipping postal-code" id="z">
<select autocomplete="shipping country" id="co"><option value="KR">South Korea</option><option value="US">United States</option></select>
<input autocomplete="shipping tel" id="t">
<input autocomplete="cc-number" id="ccn" value=""><input autocomplete="cc-csc" id="ccv"><label>Name on card <input id="ccname"></label>
<label>Discount code <input id="disc"></label>
<button type="submit" id="pay" onclick="window.__pay=(window.__pay||0)+1">Pay now</button></form>
<section><p>Walnut Desk Shelf — Large</p><p>Natural / Large</p><p>Quantity: 2</p>
<div>Subtotal $240.00</div><div>Shipping $18.00</div><div class="tot">Total USD $258.00</div><p>Visa •••• 0603</p></section></body></html>"""

# 우커머스꼴: autocomplete 없음 — name 속성과 라벨뿐
WOO = """<!doctype html><html><head><meta charset="utf-8"></head><body><form>
<label for="billing_first_name">First name *</label><input name="billing_first_name" id="billing_first_name">
<label for="billing_last_name">Last name *</label><input name="billing_last_name" id="billing_last_name">
<input name="billing_address_1" id="billing_address_1" placeholder="House number and street name">
<input name="billing_address_2" id="billing_address_2" placeholder="Apartment, suite, unit, etc.">
<input name="billing_city" id="billing_city"><input name="billing_postcode" id="billing_postcode"><input name="billing_phone" id="billing_phone" type="tel">
<input name="billing_email" id="billing_email" type="email"><button id="place" onclick="window.__pay=(window.__pay||0)+1;return false">Place order</button></form>
<p>Walnut Desk Shelf Large × 3</p><table><tr><th>Total</th><td>$412.00</td></tr></table><p>ending in 4242</p></body></html>"""

# 배대지 신청서꼴: 한글 라벨뿐(속성·이름은 뜻 없는 값)
FORM = """<!doctype html><html><head><meta charset="utf-8"></head><body><form>
<table><tr><th><label for="x1">받는 분</label></th><td><input id="x1" name="f01"></td></tr>
<tr><th><label for="x2">연락처</label></th><td><input id="x2" name="f02"></td></tr>
<tr><th><label for="x3">우편번호</label></th><td><input id="x3" name="f03"></td></tr>
<tr><th><label for="x4">주소</label></th><td><input id="x4" name="f04"></td></tr>
<tr><th><label for="x5">상세주소</label></th><td><input id="x5" name="f05"></td></tr>
<tr><th><label for="x6">개인통관고유부호</label></th><td><input id="x6" name="f06"></td></tr>
<tr><th><label for="x7">카드 비밀번호</label></th><td><input id="x7" name="f07"></td></tr></table>
<button id="apply" onclick="window.__pay=(window.__pay||0)+1;return false">신청하기</button></form></body></html>"""

APP = """<!doctype html><html><body><script type="application/json" id="kgp-po-card">%s</script>
<script>window.addEventListener("kgp-po-card-ack", function(){ window.__ack = true; });</script></body></html>"""

STUB = """(() => { const KEY='__kgp_store'; const read=()=>JSON.parse(window.name||'{}'); const write=o=>{window.name=JSON.stringify(o)};
  if (!window.name || window.name[0] !== '{') window.name = %s;
  const area = { get(keys, cb){ const s=read(), o={}; (Array.isArray(keys)?keys:[keys]).forEach(k=>{ if(k in s) o[k]=s[k]; }); cb(o); },
                 set(obj, cb){ write(Object.assign(read(), obj)); cb && cb(); },
                 remove(keys, cb){ const s=read(); (Array.isArray(keys)?keys:[keys]).forEach(k=>delete s[k]); write(s); cb && cb(); } };
  window.chrome = { runtime:{id:'t'}, storage:{ local: area, sync:{ get(k, cb){ cb({}); } } } }; })();"""


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        opts = {k: v for k, v in _pw.launch_opts().items() if k != "proxy"}
        b = pw.chromium.launch(**opts)
        yield b
        b.close()


def _open(browser, url, html, seed):
    """`url` 로 `html` 을 띄운다 — 확장 저장소 흉내(`seed`)를 먼저 심고, 모듈을 문서 끝에서 돌린다(document_idle)."""
    ctx = browser.new_context(viewport={"width": 390, "height": 844})
    page = ctx.new_page()
    page.route("**/*", lambda r: r.fulfill(status=200, content_type="text/html; charset=utf-8", body=html))
    page.add_init_script(STUB % json.dumps(json.dumps(seed)))
    page.goto(url)
    page.add_script_tag(content=MOD.read_text(encoding="utf-8"))
    return ctx, page


def _fresh(card=CARD):
    import time
    return {"kgp_po_card": {"card": card, "at": int(time.time() * 1000)}}


def test_shop_form_is_filled_by_autocomplete_and_nothing_is_pressed(browser):
    ctx, page = _open(browser, "https://shop.example/checkouts/c/abc", SHOP, _fresh())
    try:
        page.wait_for_selector("#kgp-po-host")                                        # 가게 화면이면 패널이 펼쳐져 뜬다
        r = page.evaluate("KGP_PO.fill(document, KGP_PO.valuesFor(%s, 'shop'))" % json.dumps(CARD))
        got = page.evaluate("Object.fromEntries(['e','fn','ln','a1','a2','c','st','z','co','t','ccn','ccv','ccname','disc'].map(i => [i, document.getElementById(i).value]))")
        assert got["fn"] == "Gil" and got["ln"] == "Hong" and got["a1"] == "1 Warehouse Rd" and got["a2"] == "KG-1216-7"
        assert got["c"] == "Portland" and got["st"] == "OR" and got["z"] == "97230" and got["co"] == "US" and got["t"] == "5035550100"
        assert got["e"] == "buyer@example.test"
        assert got["ccn"] == "" and got["ccv"] == "" and got["ccname"] == "" and got["disc"] == ""   # 카드·쿠폰 칸은 그대로
        assert page.evaluate("[window.__pay || 0, window.__sub || 0]") == [0, 0]            # 결제 버튼·제출 0번
        assert "pccc" in r["missing"] and "first_name" in r["filled"]                       # 통관부호 칸이 없으면 없다고 말한다
        rows = {x["key"]: x["state"] for x in page.evaluate("KGP_PO.check(document, %s)" % json.dumps(CARD))}
        assert rows == {"상품": "ok", "옵션": "ok", "수량": "ok", "합계": "ok", "카드": "ok"}, rows
        # 패널 버튼으로 채워도 같다 — 그리고 누른 것은 여전히 0
        page.evaluate("document.getElementById('fn').value = ''")
        page.evaluate("document.getElementById('kgp-po-host').shadowRoot.querySelector(\"button[data-do='shop']\").click()")
        assert page.evaluate("document.getElementById('fn').value") == "Gil"
        text = page.evaluate("document.getElementById('kgp-po-host').shadowRoot.textContent")
        assert "결제 버튼은 직접 누르세요" in text and "KG-1216-7" in text
        assert page.evaluate("[window.__pay || 0, window.__sub || 0]") == [0, 0]
    finally:
        ctx.close()


def test_label_only_form_and_mismatch_warnings(browser):
    ctx, page = _open(browser, "https://shop.example/checkout", WOO, _fresh())
    try:
        page.wait_for_selector("#kgp-po-host")
        page.evaluate("KGP_PO.fill(document, KGP_PO.valuesFor(%s, 'shop'))" % json.dumps(CARD))
        got = page.evaluate("Object.fromEntries(Array.from(document.querySelectorAll('input')).map(i => [i.id, i.value]))")
        assert got == {"billing_first_name": "Gil", "billing_last_name": "Hong", "billing_address_1": "1 Warehouse Rd",
                       "billing_address_2": "KG-1216-7", "billing_city": "Portland", "billing_postcode": "97230",
                       "billing_phone": "5035550100", "billing_email": "buyer@example.test"}, got
        rows = {x["key"]: x for x in page.evaluate("KGP_PO.check(document, %s)" % json.dumps(CARD))}
        assert rows["합계"]["state"] == "warn" and "커요" in rows["합계"]["msg"]              # 412 ≠ 258
        assert rows["카드"]["state"] == "warn" and "4242" in rows["카드"]["page"]             # 0603 이 아닌 카드
        assert rows["옵션"]["state"] == "warn" and rows["수량"]["state"] == "unknown"        # 옵션 안 보임 · 수량 표기 없음
        assert page.evaluate("window.__pay || 0") == 0
    finally:
        ctx.close()


def test_forwarder_form_uses_recipient_and_customs_code_under_orderer_name(browser):
    ctx, page = _open(browser, "https://forwarder.example/apply", FORM, _fresh())
    try:
        page.wait_for_selector("#kgp-po-host")
        sh = "document.getElementById('kgp-po-host').shadowRoot"
        assert page.evaluate(sh + ".querySelector('.p').hidden") is True                    # 카드의 가게가 아니면 배지로만
        page.evaluate(sh + ".querySelector('.b').click()")
        assert "가게와 달라요" in page.evaluate(sh + ".textContent")
        page.evaluate(sh + ".querySelector(\"button[data-do='form']\").click()")
        got = page.evaluate("Object.fromEntries(Array.from(document.querySelectorAll('input')).map(i => [i.id, i.value]))")
        assert got == {"x1": "홍길동", "x2": "010-0000-0000", "x3": "04524", "x4": "서울 중구 세종대로 110", "x5": "101호",
                       "x6": "P123456789012", "x7": ""}, got                                 # 「카드 비밀번호」 칸은 안 건드린다
        assert page.evaluate("KGP_PO.pcccNote(document, %s)" % json.dumps(CARD))["state"] == "ok"
        other = dict(CARD, pccc_name="김철수")
        assert page.evaluate("KGP_PO.pcccNote(document, %s)" % json.dumps(other))["state"] == "warn"
        assert page.evaluate("window.__pay || 0") == 0
        page.evaluate(sh + ".querySelector(\"button[data-do='close']\").click()")           # 카드 지우기 → 저장소에서도 사라진다
        assert page.evaluate("JSON.parse(window.name).kgp_po_card === undefined && !document.getElementById('kgp-po-host')")
    finally:
        ctx.close()


def test_card_comes_only_from_our_card_page_and_expires(browser):
    # 우리 결제 카드 화면: 받아서 저장하고 답한다(패널은 안 띄운다)
    ctx, page = _open(browser, "https://kohganepercentiii.com/seller/po/tok", APP % json.dumps(CARD), {})
    try:
        page.evaluate("window.dispatchEvent(new CustomEvent('kgp-po-card'))")
        page.wait_for_function("window.__ack === true")
        saved = page.evaluate("JSON.parse(window.name).kgp_po_card")
        assert saved["card"]["dom"] == "shop.example" and not page.evaluate("!!document.getElementById('kgp-po-host')")
    finally:
        ctx.close()
    # 다른 곳이 같은 신호를 흉내 내도 받지 않는다
    ctx, page = _open(browser, "https://evil.example/seller/po/tok", APP % json.dumps(CARD), {})
    try:
        page.evaluate("window.dispatchEvent(new CustomEvent('kgp-po-card'))")
        page.wait_for_timeout(300)
        assert page.evaluate("window.__ack === true") is False and page.evaluate("window.name") in ("{}", "")
    finally:
        ctx.close()
    # 30분이 지난 카드는 안 띄우고 지운다
    import time
    old = {"kgp_po_card": {"card": CARD, "at": int(time.time() * 1000) - 31 * 60 * 1000}}
    ctx, page = _open(browser, "https://shop.example/checkout", SHOP, old)
    try:
        page.wait_for_timeout(300)
        assert not page.evaluate("!!document.getElementById('kgp-po-host')")
        assert page.evaluate("JSON.parse(window.name).kgp_po_card === undefined")
    finally:
        ctx.close()


def test_host_match_is_about_the_shop_not_a_shared_suffix(browser):
    ctx, page = _open(browser, "https://shop.example/x", "<html><body></body></html>", {})
    try:
        m = lambda h, d: page.evaluate("KGP_PO.hostMatches(%s, %s)" % (json.dumps(h), json.dumps(d)))
        assert m("checkout.brand.com", "brand.com") and m("brand.com", "www.brand.com") and m("shop.brand.co.uk", "brand.co.uk")
        assert not m("forwarder.example", "shop.example") and not m("other.com", "brand.com") and not m("", "brand.com")
        amt = lambda t: page.evaluate("KGP_PO.amount(%s)" % json.dumps(t))
        assert [amt("$1,258.00"), amt("1.258,00 €"), amt("₩123,400"), amt("258"), amt("없음")] == [1258.0, 1258.0, 123400.0, 258.0, None]
    finally:
        ctx.close()


def test_not_shipped_in_the_extension_until_supervisor_confirms():
    """배포는 감독 확인 뒤 — 내려받는 확장 폴더에도, manifest 에도 없다(확장 꾸러미는 그대로)."""
    man = json.loads((EXT / "manifest.json").read_text(encoding="utf-8"))
    loaded = [j for cs in man["content_scripts"] for j in cs["js"]]
    assert "kgp-pocard.js" not in loaded and not (EXT / "kgp-pocard.js").exists() and MOD.exists()
