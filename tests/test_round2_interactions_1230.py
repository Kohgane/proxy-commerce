"""tests/test_round2_interactions_1230.py — 12-30 사용성 2차(누르고 넣는 동작) 29~43.

판매자가 실제로 누르는 자리의 결함을 고친 것을 잠근다:
잘못된 값이 「저장했습니다」로 끝나는 것(29·39) · 휴대폰에서 잘리는 일괄 바(30) · 다시 눌러도 같은 안내(31) ·
연결 안 된 마켓을 고르게 하던 창(32) · 판매자에게 보이던 내부 표기(33·34·40·41·42) · 어느 칸이 비었는지 모르는 폼(35) ·
조건 0건에 「마켓 연결하기」(36) · 휴대폰에 없던 전체 선택(37) · 안내가 가리킨 단추를 못 찾던 줄(38) · 얼룩진 선택 배경(43).

동작은 Flask 시험 클라이언트로, 문구·배치는 템플릿·CSS로 본다(파이썬 소스는 글자로 읽지 않는다).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TPL = ROOT / "src" / "seller_console" / "templates"
LOCALE = ROOT / "src" / "seller_console" / "locale" / "en"
CSS = (ROOT / "src" / "static" / "app.css").read_text(encoding="utf-8")


def _t(name: str) -> str:
    return (TPL / name).read_text(encoding="utf-8")


def _media(css: str, head: str) -> str:
    """`@media <head> { … }` 가운데 **마지막** 블록의 안쪽(중괄호 짝 맞춤)."""
    at = css.rindex("@media " + head)
    i = css.index("{", at)
    depth, j = 1, i + 1
    while depth:
        depth += {"{": 1, "}": -1}.get(css[j], 0)
        j += 1
    return css[i + 1:j - 1]


@pytest.fixture()
def seller(monkeypatch):
    """마켓을 하나도 연결하지 않은 일반 판매자(로그인 게이트 ON)."""
    # 앱·화면 모듈은 환경을 바꾸기 **전에** 불러 둔다 — 불러올 때 읽는 로그인 게이트 값이 뒤 파일로 새지 않게.
    from src.order_webhook import app  # noqa: F401
    from src.seller_console import market_credentials as mc, views
    monkeypatch.setenv("ADMIN_EMAILS", "owner@example.com")
    monkeypatch.setenv("ADMIN_USER_IDS", "owner-1")
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "1")
    for k in ("COUPANG_ACCESS_KEY", "COUPANG_SECRET_KEY", "COUPANG_VENDOR_ID", "ELEVENST_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(views, "_AUTH_ENABLED", True)
    monkeypatch.setattr(mc, "_load_all", lambda sid: {})
    from tests.test_z7_orders_scope import _client
    return _client("r2i-seller", "r2i@example.com")


def _item(extra=None, **kw):
    from src.seller_console import collect_history_store as ch
    base = {"title_ko": "캔버스 토트백 베이지", "price": "58.00", "currency": "USD",
            "images": ["https://cdn.example-shop.com/a.jpg"]}
    base.update(extra or {})
    args = dict(source="extension", url="https://www.example-shop.com/products/canvas-tote", title="캔버스 토트백 베이지",
                image="https://cdn.example-shop.com/a.jpg", price="58.00", currency="USD", seller_id="r2i-seller", extra=base)
    args.update(kw)
    got = ch.append(**args)
    return got if isinstance(got, str) else got["id"]


def _stored(item_id):
    from src.seller_console import collect_history_store as ch
    row = ch.get(item_id)
    return json.loads(row.get("extra_json") or "{}")


# ── 29: 잘못된 가격·통화·제목은 저장되지 않는다 ───────────────────────────────

@pytest.mark.parametrize("body,field,word", [
    ({"price": "-5"}, "price", "0보다 큰 숫자"),
    ({"price": "0"}, "price", "0보다 큰 숫자"),
    ({"price": "abc"}, "price", "0보다 큰 숫자"),
    ({"currency": "ZZZ"}, "currency", "통화는"),
    ({"title": "가" * 600}, "title", "255자"),
])
def test_29_bad_edit_values_are_refused_and_nothing_is_saved(seller, body, field, word):
    iid = _item()
    payload = {"title": "캔버스 토트백", "price": "58.00", "currency": "USD", **body}
    r = seller.post(f"/seller/collect/preview/{iid}/save", json=payload)
    d = r.get_json()
    assert r.status_code == 400 and d["ok"] is False and d["field"] == field and word in d["error"], d
    kept = _stored(iid)
    assert kept.get("price") == "58.00" and kept.get("currency") == "USD" and kept.get("title_ko") == "캔버스 토트백 베이지"


def test_29_good_values_and_an_empty_price_still_save(seller):
    iid = _item()
    r = seller.post(f"/seller/collect/preview/{iid}/save", json={"title": "캔버스 토트백", "price": "", "currency": "USD"})
    assert r.status_code == 200 and r.get_json()["ok"] is True            # 빈 가격 = 「가격 확인 필요」 그대로
    r = seller.post(f"/seller/collect/preview/{iid}/save", json={"title": "캔버스 토트백", "price": "1,250.5", "currency": "GBP"})
    assert r.status_code == 200 and _stored(iid)["price"] == "1,250.5" and _stored(iid)["currency"] == "GBP"


def test_29_values_that_came_from_collection_are_not_blocked(seller):
    """수집 때 들어온 낯선 통화·긴 제목은 손대지 않았으면 다른 칸 저장을 막지 않는다."""
    long_title = "긴 제목 " * 80
    iid = _item({"title_ko": long_title, "currency": "AUD"}, title=long_title, currency="AUD")
    r = seller.post(f"/seller/collect/preview/{iid}/save",
                    json={"title": long_title.strip(), "price": "58.00", "currency": "AUD", "description": "설명을 고쳤어요"})
    assert r.status_code == 200, r.get_json()
    assert _stored(iid)["description"] == "설명을 고쳤어요"


def test_29_editor_checks_the_price_before_sending():
    p = _t("collect_preview.html")
    assert 'id="priceInvalid" class="form-text small text-danger d-none" role="alert">가격은 0보다 큰 숫자로 적어 주세요.</div>' in p
    assert 'id="editTitle" placeholder="상품 제목" maxlength="255"' in p
    save = p.split("async function saveEdits() {", 1)[1].split("\n}\n", 1)[0]
    assert save.index("priceBad") < save.index("fetch(`/seller/collect/preview/")       # 요청보다 검사가 먼저
    assert "if (priceBad) { priceEl.focus(); return false; }" in save


# ── 30: 휴대폰 일괄 바 = 선택 N개 · 마켓 등록 · 더보기 ─────────────────────────

def test_30_phone_bulk_bar_keeps_three_things_and_moves_the_rest_to_a_sheet(seller):
    _item()
    html = seller.get("/seller/collect/history").get_data(as_text=True)
    bar = html.split('id="chToolbar"', 1)[1].split("</section>", 1)[0]
    assert '<span class="ch-tb-long">선택 상품 일괄 마켓 등록</span><span class="ch-tb-short">마켓 등록</span>' in bar
    assert 'id="bulkMoreBtn" data-role="ch-bulk-more" aria-haspopup="dialog">더보기</button>' in bar
    extra = re.findall(r'<button type="button" class="btn [^"]*\bch-tb-extra\b[^"]*" id="(\w+)"', bar)
    assert extra == ["bulkCategoryBtn", "bulkGroupBtn", "bulkTranslateBtn", "bulkCleanBtn", "bulkPriceBtn", "bulkStatusBtn",
                     "bulkDuplicateBtn", "bulkDeleteBtn"], extra
    assert 'data-role="ch-bulk-sheet" role="dialog" aria-modal="true"' in html and 'data-role="ch-bulk-list"' in html


def test_30_sheet_presses_the_real_buttons_and_css_hides_extras_on_phones():
    t = _t("collect_history.html")
    js = t.split("data-role=ch-bulk-sheet]')", 1)[1].split("</script>", 1)[0]
    assert "b.addEventListener('click', function () { close(); src.click(); });" in js     # 동작은 한 벌(원래 단추를 누른다)
    assert "(a.id === 'bulkDeleteBtn') - (b.id === 'bulkDeleteBtn')" in js                # 선택 삭제는 맨 아래
    assert "ch-bulk-danger" in js and ".ch-sheet-box .ch-bulk-danger { color: var(--danger-ink); }" in CSS
    assert ".ch-tb-more, .ch-tb-short { display: none; }" in CSS
    phone = _media(CSS, "(max-width: 767.98px) {\n  .ch-page .ch-toolbar > .ch-tb-extra")
    assert ".ch-page .ch-toolbar > .ch-tb-extra, .ch-tb-long { display: none; }" in "{\n  .ch-page .ch-toolbar > .ch-tb-extra" + phone \
        or ".ch-tb-long { display: none; }" in phone
    assert ".ch-page .ch-toolbar > .ch-tb-more, .ch-tb-short { display: inline-block; }" in phone
    assert ".ch-page:has(.ch-toolbar:not([hidden])) { padding-bottom:" in CSS             # 바가 떠 있는 동안 목록 아래 여백


# ── 31: 쿠팡 미연결이면 「잠시 후 다시」가 아니라 연결 안내 ─────────────────────

def test_31_unconnected_seller_is_told_to_connect_and_coupang_is_not_asked(seller, monkeypatch):
    import src.channel_sync.coupang_uploader as CU
    monkeypatch.setattr(CU, "option_form", lambda product: (_ for _ in ()).throw(AssertionError("쿠팡에 물었다")))
    r = seller.post("/seller/collect/coupang/options", json={"product": {"title": "캔버스 토트백"}})
    d = r.get_json()
    assert r.status_code == 200 and d["ok"] is False and d["reason"] == "not_connected"
    assert d["error"] == "쿠팡을 연결하면 필수 옵션을 확인할 수 있어요." and "credential" not in json.dumps(d).lower()


def test_31_connected_seller_still_gets_the_option_form(seller, monkeypatch):
    import src.channel_sync.coupang_uploader as CU
    monkeypatch.setattr("src.seller_console.market_credentials.is_connected", lambda sid, market: True)
    monkeypatch.setattr(CU, "option_form", lambda product: {"ok": True, "category": "63955", "fields": [], "choices": [], "holds": []})
    d = seller.post("/seller/collect/coupang/options", json={"product": {"title": "캔버스 토트백"}}).get_json()
    assert d["ok"] is True and d["category"] == "63955" and "reason" not in d


def test_31_owner_with_account_named_keys_only_is_connected(monkeypatch):
    """오너의 쿠팡 키가 계정 이름이 붙은 자리에만 있어도(화면 저장값 없음) 연결된 것이다 — 등록·사전검증과 같은 판정."""
    from src.order_webhook import app  # noqa: F401
    from src.seller_console import market_credentials as mc, views
    import src.channel_sync.coupang_uploader as CU
    monkeypatch.setenv("ADMIN_EMAILS", "owner@example.com")
    monkeypatch.setenv("ADMIN_USER_IDS", "owner-1")
    monkeypatch.setattr(views, "_AUTH_ENABLED", True)
    monkeypatch.setattr(mc, "_load_all", lambda sid: {})
    for k in ("COUPANG_ACCESS_KEY", "COUPANG_SECRET_KEY", "COUPANG_VENDOR_ID"):
        monkeypatch.delenv(k, raising=False)
    for k, v in (("COUPANG_GOGANE_ACCESS_KEY", "a"), ("COUPANG_GOGANE_SECRET_KEY", "b"), ("COUPANG_GOGANE_VENDOR_ID", "A00012345")):
        monkeypatch.setenv(k, v)
    calls = []
    monkeypatch.setattr(CU, "option_form", lambda product: calls.append(1) or {"ok": True, "category": "63955", "fields": [], "choices": [], "holds": []})
    from tests.test_z7_orders_scope import _client
    owner = _client("owner-1", "owner@example.com", role="admin")
    d = owner.post("/seller/collect/coupang/options", json={"product": {"title": "캔버스 토트백"}}).get_json()
    assert d["ok"] is True and "reason" not in d and calls == [1]
    # 남의 계정 이름 자리의 키는 일반 판매자의 연결이 아니다 — 그 판매자에겐 여전히 연결 안내, 쿠팡에는 묻지 않는다
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "1")
    plain = _client("r2i-seller", "r2i@example.com")
    d = plain.post("/seller/collect/coupang/options", json={"product": {"title": "캔버스 토트백"}}).get_json()
    assert d["ok"] is False and d["reason"] == "not_connected" and calls == [1]


def test_31_editor_shows_a_connect_link_only_for_that_reason():
    p = _t("collect_preview.html")
    fail = p.split("function kgpCpFail(body, msg, reason) {", 1)[1].split("\n}\n", 1)[0]
    assert "if (reason === 'not_connected') {" in fail
    assert '<a href="/seller/markets/connect/coupang" target="_blank">쿠팡 연결하기</a>' in fail
    assert fail.index("not_connected") < fail.index("잠시 후 다시 불러와 주세요.")
    assert "kgpCpFail(body, d.error, d.reason)" in p


# ── 32: 마켓 등록 창 — 연결된 마켓만 고른다 ────────────────────────────────────

def test_32_no_market_connected_means_no_checkbox_and_one_connect_button(seller):
    html = seller.get(f"/seller/collect/preview/{_item()}").get_data(as_text=True)
    modal = html.split('id="uploadModal"', 1)[1].split('id="stepPrevalidate"', 1)[0]
    assert "연결된 마켓 0/5" in modal and 'class="form-check-input market-upload-check' not in modal
    assert modal.count('data-role="market-tile-off"') == 5 and modal.count('class="market-tile-connect">연결하기</a>') == 5
    for code in ("shopify", "coupang", "smartstore", "elevenst", "woocommerce"):
        assert f'<a href="/seller/markets/connect/{code}" target="_blank" class="market-tile-connect">' in modal
    assert 'data-role="no-market-connected">마켓을 먼저 연결해 주세요.' in modal
    assert 'href="/seller/markets/connect" target="_blank" data-role="connect-first">마켓 연결하기</a>' in modal
    assert 'class="btn btn-primary d-none" id="btnPrevalidate"' in modal and 'id="btnSelectAllMarkets"' not in modal


def test_32_only_connected_markets_are_checkable(seller, monkeypatch):
    monkeypatch.setattr("src.seller_console.market_credentials.connected_markets",
                        lambda sid, markets: {m: m == "coupang" for m in markets})
    html = seller.get(f"/seller/collect/preview/{_item()}").get_data(as_text=True)
    modal = html.split('id="uploadModal"', 1)[1].split('id="stepPrevalidate"', 1)[0]
    boxes = re.findall(r'<input class="form-check-input market-upload-check m-0" type="checkbox" value="([^"]+)"', modal)
    assert boxes == ["coupang"] and modal.count('data-role="market-tile-off"') == 4
    assert 'data-role="connect-first"' not in modal and 'class="btn btn-primary" id="btnPrevalidate"' in modal
    assert 'id="btnSelectAllMarkets"' in modal


def test_32_precheck_wording_for_sellers_and_for_the_owner(monkeypatch):
    for k in ("ELEVENST_API_KEY",):
        monkeypatch.delenv(k, raising=False)
    from flask import session
    from src.order_webhook import app
    from src.seller_console.upload_dispatcher import UploadDispatcher
    product = {"title": "캔버스 토트백 베이지", "price": 9900, "images": ["/seller/static/icon-512.png"]}
    with app.test_request_context("/seller/collect/prevalidate"):
        session["user_id"], session["user_role"] = "r2i-seller", "seller"
        res = UploadDispatcher()._prevalidate_market(dict(product), "elevenst")
    assert res.ok is False and res.error_code == "token_missing"
    assert res.message == "11번가 연결 정보가 아직 없어요. 마켓 연결 화면에서 입력해 주세요." and res.hint == ""
    assert res.action_url and res.missing_envs == ["ELEVENST_API_KEY"]           # 「마켓 연결에서 채우기」 길은 그대로
    owner = UploadDispatcher()._prevalidate_market(dict(product), "elevenst")     # 요청 밖 = 오너 서버 자신
    assert owner.error_code == "token_missing" and "비어 있는 값: " in owner.hint


def _precheck_as_seller(market):
    from flask import session
    from src.order_webhook import app
    from src.seller_console.upload_dispatcher import UploadDispatcher
    product = {"title": "캔버스 토트백 베이지", "price": 9900, "images": ["/seller/static/icon-512.png"]}
    with app.test_request_context("/seller/collect/prevalidate"):
        session["user_id"], session["user_role"] = "r2i-seller", "seller"
        return UploadDispatcher()._prevalidate_market(dict(product), market)


_CRED_ENVS = ("COUPANG_ACCESS_KEY", "COUPANG_SECRET_KEY", "COUPANG_VENDOR_ID", "WC_URL", "WOO_BASE_URL", "WC_KEY", "WOO_CK", "WC_SECRET", "WOO_CS",
              "NAVER_COMMERCE_CLIENT_ID", "NAVER_COMMERCE_CLIENT_SECRET", "SHOPIFY_SHOP", "SHOPIFY_CLIENT_ID", "SHOPIFY_API_KEY",
              "SHOPIFY_CLIENT_SECRET", "SHOPIFY_API_SECRET_KEY", "SHOPIFY_AUTO_TOKEN", "SHOPIFY_ACCESS_TOKEN")


def test_32_precheck_names_the_empty_boxes_when_some_are_already_saved(monkeypatch):
    """「아직 없어요」는 한 칸도 저장되지 않았을 때만 — 일부만 저장됐으면 빈 칸을 연결 화면의 이름으로 말한다(서버 말 없이)."""
    from src.seller_console import market_cred_view as V
    monkeypatch.setattr(V, "resolve_upload_account", lambda: "")
    monkeypatch.setattr(V, "_read_state", lambda: {"ok": True})
    for k in _CRED_ENVS:
        monkeypatch.delenv(k, raising=False)
    for market, label in (("woocommerce", "WooCommerce"), ("coupang", "쿠팡"), ("shopify", "Shopify")):   # 스마트스토어는 앞의 토큰 실측 관문이 먼저 말한다(아래에서 따로 본다)
        res = _precheck_as_seller(market)
        assert res.error_code == "token_missing" and res.hint == "", market
        assert res.message.endswith("연결 정보가 아직 없어요. 마켓 연결 화면에서 입력해 주세요."), (market, res.message)
        assert res.action_url == f"/seller/markets/connect/{market}"
    monkeypatch.setenv("WC_URL", "https://shop.example.com")
    woo = _precheck_as_seller("woocommerce")
    assert "아직 없어요" not in woo.message and "연결 정보가 비어 있어요" in woo.message
    assert woo.hint == "비어 있는 값: Consumer Key, Consumer Secret"
    monkeypatch.setenv("SHOPIFY_CLIENT_ID", "cid")
    shop = _precheck_as_seller("shopify")
    assert "아직 없어요" not in shop.message and shop.hint == "비어 있는 값: 상점 도메인 (xxx.myshopify.com), Client Secret"
    monkeypatch.setenv("COUPANG_ACCESS_KEY", "ak")
    cp = _precheck_as_seller("coupang")
    assert "아직 없어요" not in cp.message and cp.hint.startswith("비어 있는 값: Secret Key, 업체코드 (Vendor ID)")
    # 스마트스토어: 앞의 토큰 실측 관문이 「키 없음」으로 답할 때도 같은 규칙 — 하나만 저장됐으면 빈 칸 이름, 둘 다 비었을 때만 「아직 없어요」.
    from src.seller_console import market_credentials as mc, smartstore_routing as R
    monkeypatch.setattr(R, "probe", lambda store="", **_k: {"state": "no_creds", "ok": False, "raw": "키 없음 — NAVER_COMMERCE_CLIENT_ID 를 설정하세요",
                                                            "store": store, "label": "스마트스토어"})
    with mc.isolated_market_env({}):
        ss_none = _precheck_as_seller("smartstore")
    assert ss_none.error_code == "token_missing" and ss_none.action_url == "/seller/markets/connect/smartstore"
    assert ss_none.message == "스마트스토어 연결 정보가 아직 없어요. 마켓 연결 화면에서 입력해 주세요."
    with mc.isolated_market_env({"NAVER_COMMERCE_CLIENT_ID": "app-id"}):
        ss_id = _precheck_as_seller("smartstore")
    with mc.isolated_market_env({"NAVER_COMMERCE_CLIENT_SECRET": "app-secret"}):
        ss_secret = _precheck_as_seller("smartstore")
    for res, empty in ((ss_id, "Client Secret"), (ss_secret, "Client ID")):
        assert res.error_code == "token_missing" and res.action_url == "/seller/markets/connect/smartstore"
        assert "아직 없어요" not in res.message and "연결 정보가 비어 있어요" in res.message, res.message
        assert res.hint == "비어 있는 값: " + empty
    for res in (woo, shop, cp, ss_none, ss_id, ss_secret):
        for dev in ("서버", "확인한 곳", "설정 값", "WC_", "NAVER_", "COUPANG_", "SHOPIFY_"):
            assert dev not in res.message + res.hint, (dev, res.hint)


def test_32_precheck_does_not_call_an_unreadable_store_empty(monkeypatch):
    """저장한 값을 읽지 못한 것을 「아직 없어요」라고 하지 않는다 — 다시 넣으라고도 하지 않는다."""
    from src.seller_console import market_cred_view as V
    monkeypatch.setattr(V, "resolve_upload_account", lambda: "")
    monkeypatch.setattr(V, "_read_state", lambda: {"ok": False, "reason": "복호화 실패"})
    for k in _CRED_ENVS:
        monkeypatch.delenv(k, raising=False)
    res = _precheck_as_seller("coupang")
    assert res.ok is False and res.error_code == "token_missing"
    assert res.message == "저장한 값을 지금 읽지 못했어요. 잠시 뒤 다시 확인해 주세요." and res.action_url == ""
    assert res.hint == "넣어 둔 값은 그대로 두셔도 돼요. 계속 같으면 문의해 주세요."      # 할 일 한 줄 — 다시 넣으라는 말도, 연결 화면으로 가는 단추도 없다
    assert "복호화" not in res.message and res.missing_envs


def test_32_tile_css_has_a_home():
    for rule in (".market-tile.market-tile-off { cursor: default; opacity: 1; }",
                 ".market-tile .market-tile-connect {"):
        assert rule in CSS, rule
    assert "min-height: var(--touch-min)" in CSS.split(".market-tile .market-tile-connect {", 1)[1].split("}", 1)[0]


# ── 33: 번역기 이름·폴백 표기는 관리자에게만 ───────────────────────────────────

_TR = {"translated": True, "translation_provider": "mymemory",
       "translation_attempts": [{"provider": "deepl", "ok": False, "error": "HTTP 429"}, {"provider": "mymemory", "ok": True, "ms": 310}]}


def test_33_seller_sees_plain_translation_lines(seller):
    html = seller.get(f"/seller/collect/preview/{_item(_TR)}").get_data(as_text=True)
    body = html.split("<script", 1)[0] if "editTitle" in html.split("<script", 1)[0] else html
    assert 'data-role="translate-done"' in html and "한국어로 번역했어요" in html
    for gone in ("번역 프로바이더", "mymemory", "폴백으로 성공", "체인 "):
        assert gone not in body.split('id="editTitle"', 1)[0].rsplit("btnTranslateKo", 1)[-1], gone
    failed = dict(_TR, translated=False, translate_error="mymemory: HTTP 429 quota")
    html = seller.get(f"/seller/collect/preview/{_item(failed)}").get_data(as_text=True)
    line = html.split('data-role="translate-failed">', 1)[1].split("</div>", 1)[0]
    assert "번역하지 못했어요" in line and "다시 번역</button>" in line and "HTTP" not in line and "mymemory" not in line


def test_33_admin_still_sees_the_provider(monkeypatch):
    from src.order_webhook import app  # noqa: F401
    from src.seller_console import views
    monkeypatch.setenv("ADMIN_USER_IDS", "owner-1")
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "1")
    monkeypatch.setattr(views, "_AUTH_ENABLED", True)
    from tests.test_z7_orders_scope import _client
    c = _client("owner-1", "owner@example.com", role="admin")
    iid = _item(_TR, seller_id="owner-1")
    html = c.get(f"/seller/collect/preview/{iid}").get_data(as_text=True)
    assert "번역 프로바이더: <strong>mymemory</strong>" in html and "2차 폴백으로 성공" in html
    assert 'data-role="translate-done"' not in html


# ── 34: 마켓 연결 화면 낱말 ────────────────────────────────────────────────────

def test_34_connect_screen_speaks_of_connection_details_not_api_keys(seller):
    html = seller.get("/seller/markets/connect").get_data(as_text=True)
    main = html.split("<main", 1)[-1].split('class="mc-wrap"', 1)[0].rsplit("</script>", 1)[-1]   # 화면 위쪽 안내(업데이트 띠 뒤)
    for gone in ("API 키", "본인 API", "관리자에게", "OpenAPI", "고정 IP"):
        assert gone not in main, gone
    assert "에서 연결 정보를 입력하세요." in main and "‘내 마켓 연결 정보’" in main
    assert "<strong>11번가</strong>는 11번가 판매자센터에서 연동 신청을 먼저 해 주세요." in main
    if "<code id=\"serverIp\"" in main:                                    # 주소가 있을 때만 물음표가 「이 주소」를 말한다
        assert "쿠팡 Wing &#39;API 호출 허용 IP&#39;" in main or "쿠팡 Wing 'API 호출 허용 IP'" in main   # 마켓 화면의 메뉴 이름은 그대로 한 번
    assert "쿠팡 Wing 'API 호출 허용 IP'" in _t("markets_connect.html")
    assert html.count("연결 정보 필요") >= 10 and ">키 필요<" not in html and "키 저장됨" not in html


def test_34_missing_allowlist_address_says_one_thing_and_offers_contact(seller, monkeypatch):
    from src.seller_console import views
    one = "허용 목록에 넣을 주소를 아직 준비하지 못했어요 — 준비되면 이 자리에 표시돼요."
    monkeypatch.setattr(views, "_allowlist_ips", lambda: {"coupang": {"ips": [], "complete": False},
                                                          "elevenst": {"ips": [], "complete": False}})
    html = seller.get("/seller/markets/connect").get_data(as_text=True)
    if 'data-role="allow-ip-gated"' in html:                                # 주소가 없을 때: 머리말·물음표·다시 불러오기 없이 한 문장
        box = html.split('data-role="allow-ip-gated"', 1)[1].split("</div>", 1)[0]
        assert one in box and 'href="/contact" data-role="allow-ip-ask">문의하기</a>' in box
        assert "아래 <strong>주소 하나</strong>" not in box and 'class="pc-help"' not in box and "<code" not in box
    assert "허용 주소를 지금 불러오지 못했어요" not in html and "allow-ip-reload" not in html and "다시 불러오기" not in html
    t = _t("markets_connect.html")
    assert "allow-ip-reload" not in t and "location.reload()\">" not in t.split('data-role="allow-ip-box"', 1)[1].split("server_ip / server_ips", 1)[0]
    assert "관리자에게 확인" not in t and "관리자에게 확인" not in _t("markets_guide.html")
    g = _t("markets_guide.html")
    assert g.count(one + ' <a class="kgp-tap" href="/contact" data-role="allow-ip-ask">문의</a>해 주시면 알려 드려요.') == 1   # 문장은 한 곳에만 적고 세 자리가 같이 쓴다
    assert "허용 주소를 지금 불러오지 못했어요" not in g and "allow-ip-reload" not in g and "지금은 보여 드리지 못해요" not in g
    ghtml = seller.get("/seller/markets/guide").get_data(as_text=True)
    assert "<h4 class=\"fw-bold mb-0\">마켓 연결 가이드</h4>" in ghtml and "API 키 발급 가이드" not in ghtml and ">API 키 발급<" not in ghtml
    gbox = ghtml.split("한국 마켓은 ‘API 호출 허용 IP’ 등록이 필요할 수 있어요", 1)[1].split("</section>", 1)[0]
    assert "마켓의 허용 목록에 고가브릿지 주소를 등록해야 해요." in gbox and "OpenAPI" not in ghtml
    assert "아래 주소" not in gbox and "<code" not in gbox and gbox.count(one) == 1          # 없는 주소를 가리키지 않고, 준비 안 됐다는 말은 한 번만
    assert gbox.count("<li>") == 1 and "<strong>11번가</strong>는 <strong>11번가 판매자센터에서 연동 신청이 먼저</strong>입니다" in gbox
    assert "마켓의 허용 목록에 아래 주소를 등록하세요." in g                                 # 주소가 있을 때의 머리말은 그대로
    assert "11번가 판매자센터에서 연동 신청이 먼저" in g and "OpenAPI" not in g and "서버에서 바로" not in g
    assert "‘API 호출 허용 IP’" in g                                         # 마켓 화면에 적힌 메뉴 이름
    assert views is not None


def test_34_catalog_follows_the_new_words():
    cat = json.loads((LOCALE / "markets_connect.json").read_text(encoding="utf-8"))
    server = json.loads((LOCALE / "markets_connect_server.json").read_text(encoding="utf-8"))
    for key, en in (("연결 정보 저장됨", "Details saved"), ("연결 정보 필요", "Details needed"), ("연결 정보 있음", "Details set"),
                    ("문의하기", "Contact us"), ("이 칸을 채워 주세요", "Fill in this field"),
                    ("고가브릿지에 저장된 연결 정보 사용 중", "Using details saved in gogabridj"),
                    ("연결됨 · 계속 쓰려면 저장하세요.", "Connected · save to keep using it."),
                    ("Access Key(접근 키)", "Access Key"), ("Secret Key(비밀 키)", "Secret Key"),
                    ("상품 등록 전에 채우면 되는 칸", "Fields to fill in before you list products")):
        assert cat.get(key) == en, key
    assert "허용 주소를 지금 불러오지 못했어요." not in server and "다시 불러오기" not in cat
    assert not [k for k in server if "우리 서버 주소" in k or "고정 IP" in k or "허용 IP를 확인" in k]
    assert not [v for k, v in cat.items() if "발급 페이지는 새 탭" in k and "The key page opens in a new tab." not in v]
    for gone in ("키 저장됨", "키 필요", "키 있음", "키 필요 · 필수 입력칸을 채워 주세요.",
                 "<strong>11번가</strong>는 OpenAPI 이용 승인을 먼저 받아 주세요."):
        assert gone not in cat, gone
    assert not [k for k in list(cat) + list(server) if "관리자에게 확인" in k]
    markets = json.loads((LOCALE / "markets.json").read_text(encoding="utf-8"))
    assert markets.get("연결 정보 필요") == "Details needed" and "키 필요" not in markets
    assert '{{ tx("연결 정보 필요") }}' in _t("markets.html")
    for value in (cat["연결 정보 필요"], cat["문의하기"], cat["이 칸을 채워 주세요"]):
        assert not re.search(r"[가-힣\"'\\<>]", value)


# ── 35: 빈 필수 칸은 칸에 표시 · 안내 한 문장 · 결과는 단추 위 ──────────────────

def test_35_connect_form_marks_required_inputs_and_folds_later_fields(seller):
    html = seller.get("/seller/markets/connect").get_data(as_text=True)
    form = html.split('class="market-connect-form mc-drawer-form" data-market="coupang"', 1)[1].split("</form>", 1)[0]
    assert form.count('data-required="1"') == 3                              # Access Key · Secret Key · 업체코드
    assert "Access Key(접근 키)" in form and "Secret Key(비밀 키)" in form
    head, later = form.split('<details class="mc-later" data-role="later-fields"', 1)
    assert head.count('data-required="1"') == 3 and "상품 등록 전에 채우면 되는 칸</summary>" in later
    assert 'name="COUPANG_RETURN_CENTER_CODE"' in later and 'name="COUPANG_ACCESS_KEY"' in head       # 칸 이름(저장 키)은 그대로
    assert later.index("</details>") < later.index('data-role="test-result"') < later.index('data-action="test"')   # 결과가 단추 줄 위
    other = html.split('class="market-connect-form mc-drawer-form" data-market="smartstore"', 1)[1].split("</form>", 1)[0]
    assert "mc-later" not in other and 'data-required="1"' in other


def test_35_save_and_check_use_one_sentence_and_point_at_the_empty_field():
    t = _t("markets_connect.html")
    mark = t.split("function mcMarkMissing(form) {", 1)[1].split("\n}\n", 1)[0]
    assert "el.dataset.saved !== '1'" in mark                               # 저장해 둔 비밀값은 빈 칸이 아니다
    assert "note.textContent = '{{ tx('이 칸을 채워 주세요') }}';" in mark and "first.focus({preventScroll: true});" in mark
    assert "first.scrollIntoView({block: 'center'});" in mark
    assert "token_missing: '{{ tx('필수 칸(* 표시)을 먼저 채워 주세요.') }}'," in t and "필수 입력칸을 채워 주세요" not in t
    assert "if (!mcMarkMissing(form)) { renderTestResult(form, {status: 'token_missing'}); return; }" in t
    assert "if (!Object.keys(payload.values).length && dc.hidden) mcMarkMissing(form);" in t
    assert "if (later) later.open = true;" in t                             # 불러온 값이 들어갈 칸을 편다
    for rule in (".mc-drawer .form-control.mc-field-missing { border-color: var(--danger); }", ".mc-field-note {",
                 ".mc-later {", ".mc-later-sum {"):
        assert rule in CSS, rule


# ── 36: 조건 때문에 0건이면 「필터 풀기」 하나 ─────────────────────────────────

@pytest.fixture()
def orders_mem(monkeypatch):
    from src.seller_console.orders import sheets_adapter as oa
    from tests.test_z7_orders_scope import _row
    monkeypatch.setattr(oa, "_pg_orders", lambda: None)
    oa._MEM.rows[:] = []
    oa._MEM.upsert_rows([_row(f"R2I-{i}", "r2i-seller") for i in range(3)])
    yield oa._MEM
    oa._MEM.rows[:] = []


@pytest.mark.parametrize("query", ["search=zzzz", "status=cancelled", "date_from=2027-01-01&date_to=2020-01-01"])
def test_36_filtered_empty_list_offers_only_clear_filters(seller, orders_mem, query):
    html = seller.get("/seller/orders?" + query).get_data(as_text=True)
    empty = html.split('class="console-empty-state"', 1)[1].split('class="op-card-foot', 1)[0]
    assert 'data-role="orders-no-match">조건에 맞는 주문이 없어요.</div>' in empty
    assert '<a href="/seller/orders" class="btn btn-sm btn-primary">필터 풀기</a>' in empty and empty.count("btn-primary") == 1
    for gone in ("마켓 연결하기", "상품 등록하기", "지금 동기화", "쿠팡이나 스마트스토어를 연결한 뒤"):
        assert gone not in empty, gone
    assert ('data-role="date-order-warning">시작일이 종료일보다 늦어요.</div>' in html) == query.startswith("date_from")


def test_36_truly_empty_list_keeps_the_connect_guidance(seller, monkeypatch):
    from src.seller_console.orders import sheets_adapter as oa
    monkeypatch.setattr(oa, "_pg_orders", lambda: None)
    oa._MEM.rows[:] = []
    html = seller.get("/seller/orders").get_data(as_text=True)
    empty = html.split('class="console-empty-state"', 1)[1].split('class="op-card-foot', 1)[0]
    assert "아직 주문이 없습니다." in empty and "마켓 연결하기" in empty and 'data-role="orders-no-match"' not in empty
    assert 'data-role="date-order-warning"' not in html
    html = seller.get("/seller/orders?date_from=2026-12-01&date_to=2026-12-30").get_data(as_text=True)
    assert 'data-role="date-order-warning"' not in html                     # 바른 기간엔 경고가 없다


# ── 37: 휴대폰에도 「전체 선택」 ───────────────────────────────────────────────

def test_37_phone_keeps_the_select_all_row(seller, orders_mem):
    html = seller.get("/seller/orders").get_data(as_text=True)
    assert html.count('id="ordersSelectAll"') == 1                           # 체크 칸은 하나 — 상태가 갈릴 일이 없다
    assert '<span class="od-chk-all" aria-hidden="true">전체 선택</span></label>' in html
    phone = _media(CSS, "(max-width: 767.98px) {\n  .od-page .od-list table.table-cards > thead,")
    for part in (".od-page .od-list table.table-cards > thead > tr { display: block; }",
                 ".od-page .od-list table.table-cards > thead > tr > th { display: none; }",
                 "> thead > tr > th.od-check-col { display: flex; justify-content: flex-start;",
                 ".od-page .od-list th.od-check-col .od-chk-all { display: inline;"):
        assert part in phone, part
    assert ".od-page .od-chk { display: inline-flex; align-items: center; justify-content: center; width: var(--touch-min); height: var(--touch-min);" in CSS


# ── 38: 「원본에서 다시 수집」이 어디 있는지 적는다 ─────────────────────────────

def test_38_failed_row_says_where_the_button_is():
    from src.seller_console import attention as A
    bare = A.collect_fail({"title": "x"}, "x")
    assert bare["phase"] == "exhausted"
    assert bare["why"] == "자동 재수집이 없어요 — PC에서 상품을 열어 「원본에서 다시 수집」을 눌러 주세요"
    from src.seller_console import home_i18n
    frames = [key for _pat, key, _n, _ctx in home_i18n.FRAMES]
    new, old = ("자동 재수집 {n}회를 다 썼어요 — PC에서 상품을 열어 「원본에서 다시 수집」을 눌러 주세요",
                "자동 재수집 {n}회를 다 썼어요 — 「원본에서 다시 수집」")
    assert frames.index(new) < frames.index(old)                             # 긴 모양이 먼저, 예전에 적힌 줄도 계속 옮긴다
    cat = json.loads((LOCALE / "dashboard.json").read_text(encoding="utf-8"))
    assert set(cat[new]) == {"one", "other"} and cat[bare["why"]].startswith("no automatic retry")


def test_38_row_sheet_button_matches_the_guidance():
    t = _t("collect_history.html")
    assert "이 쇼핑몰은 목록에서 바로 다시 가져올 수 없어요. 상품을 열어 「원본에서 다시 수집」을 눌러 주세요.</div>" in t
    # 폰의 「상품 열기」는 폰 상품 화면으로 간다(그 단추가 없다) — 폰에서는 PC에서 할 일이라고 적고 단추 이름은 「상품 열기」 그대로
    assert "이 쇼핑몰은 폰에서 다시 가져올 수 없어요. PC 크롬에서 상품을 열어 「원본에서 다시 수집」을 눌러 주세요.</div>" in t
    assert "sheet.querySelector('[data-role=ch-sheet-nosrv]').hidden = !!cur.kind || phone;" in t
    assert "sheet.querySelector('[data-role=ch-sheet-nosrv-phone]').hidden = !!cur.kind || !phone;" in t
    assert "link.textContent = (cur.kind || phone) ? '상품 열기' : '상품 열어 다시 수집하기';" in t
    assert "원본에서 다시 수집" not in _t("_m5_flow.html")
    assert "PC의 고가수집기로 다시 가져와 주세요" not in t
    assert 'id="btnRecollect"' in _t("collect_preview.html") and "원본에서 다시 수집</button>" in _t("collect_preview.html")


# ── 39: 가격 규칙 — 잘못된 값은 저장되지 않는다 ────────────────────────────────

@pytest.mark.parametrize("body,word", [
    ({"name": "가" * 41}, "규칙 이름은 40자 안으로"),
    ({"name": "규칙", "action_floor_krw": -5}, "최저·최고 판매가는 0원 이상"),
    ({"name": "규칙", "action_ceiling_krw": -1}, "최저·최고 판매가는 0원 이상"),
    ({"name": "규칙", "priority": -999}, "적용 순서는 0 이상"),
    ({"name": "규칙", "notify_threshold_pct": -10}, "큰 변동 알림 기준은 0~100"),
    ({"name": "규칙", "notify_threshold_pct": 250}, "큰 변동 알림 기준은 0~100"),
])
def test_39_bad_rule_values_are_refused(seller, body, word):
    r = seller.post("/seller/pricing/rules", json=body)
    assert r.status_code == 400 and word in r.get_json()["error"], r.get_json()


def test_39_rule_check_accepts_ordinary_rules():
    from decimal import Decimal
    from src.pricing.rule import PricingRule, RULE_NAME_MAX, check_rule
    ok = PricingRule(name="가" * RULE_NAME_MAX, priority=0, action_kind="set_margin", action_value=Decimal("20"),
                     action_floor_krw=0, action_ceiling_krw=50000)
    assert RULE_NAME_MAX == 40 and check_rule(ok) == ""
    assert check_rule(PricingRule(name="규칙", action_kind="notify_only")) == ""            # 기본값(알림 10 · 순서 100)
    assert check_rule(PricingRule(name="규칙", action_floor_krw=9000, action_ceiling_krw=1000)) == "가장 낮은 값이 가장 높은 값보다 커요."


def test_39_rule_form_limits_and_no_unused_alert_field():
    t = _t("pricing_rules.html")
    for field in ('id="createName" required maxlength="40"', 'id="editName" required maxlength="40"',
                  'id="createPriority" value="100" min="0"', 'id="editPriority" min="0"',
                  'id="createFloor" placeholder="선택" min="0"', 'id="createCeiling" placeholder="선택" min="0"',
                  'id="editFloor" placeholder="선택" min="0"', 'id="editCeiling" placeholder="선택" min="0"'):
        assert field in t, field
    # 「큰 변동 알림 기준」은 만들 때만 받고 어디에도 쓰이지 않던 숫자다 — 수정 창에 더하지 않고 만들기 창에서 뺐다.
    assert 'name="notify_threshold_pct"' not in t and "createNotifyPct" not in t
    assert '<span class="fw-bold text-break pc-rule-name" title="{{ rule.name }}">{{ rule.name }}</span>' in t
    rule = CSS.split(".pc-rule-name {", 1)[1].split("}", 1)[0]
    assert "-webkit-line-clamp: 2" in rule and "overflow: hidden" in rule


# ── 40: 켜기·끄기 실패를 알리고, 서버 문구는 「규칙」 한 낱말 ───────────────────

def test_40_rule_errors_use_the_screen_words(seller):
    for path, body, code, text in (
            ("/seller/pricing/rules/no-such-rule/toggle", None, 404, "규칙을 찾지 못했어요."),
            ("/seller/pricing/rules/no-such-rule/delete", None, 404, "규칙을 찾지 못했어요."),
            ("/seller/pricing/rules/no-such-rule/edit", {"name": "규칙"}, 404, "규칙을 찾지 못했어요."),
            ("/seller/pricing/rules/reorder", {}, 400, "순서를 저장하지 못했어요.")):
        r = seller.post(path, json=body) if body is not None else seller.post(path)
        d = r.get_json()
        assert r.status_code == code and d["error"] == text, (path, r.status_code, d)
        assert "룰" not in d["error"] and "ordered_ids" not in d["error"] and "엔진" not in d["error"]


def test_40_toggle_reports_failure_instead_of_doing_nothing():
    t = _t("pricing_rules.html")
    fn = t.split("async function toggleRule(ruleId, btn) {", 1)[1].split("\n}\n", 1)[0]
    assert "if (!r.ok || !d.ok) { pcToast('바꾸지 못했어요. 다시 눌러 주세요.', 'error'); return; }" in fn
    assert "} catch (err) {" in fn and fn.count("pcToast('바꾸지 못했어요. 다시 눌러 주세요.', 'error')") == 2
    assert "btn.disabled = false;" in fn.split("} finally {", 1)[1]
    assert "삭제 실패: " not in t and "pcToast('삭제하지 못했어요. 다시 눌러 주세요.', 'error');" in t


# ── 41: 배송비 줄에 내부 꼬리표를 붙이지 않는다 ────────────────────────────────

def test_41_unknown_size_line_is_plain_and_state_carries_the_verdict():
    from src.seller_console import shipping_ratio
    est = shipping_ratio.estimate({"title": "캔버스 토트백 베이지", "price": "58.00", "currency": "USD"})
    assert est["state"] == "unknown" and est["need_input"] is True
    assert est["line"] == shipping_ratio.SIZE_UNKNOWN_LINE == "무게와 크기를 아직 몰라 배송비를 계산하지 못했어요"
    assert "통과" not in est["line"] and "부피 미확인" not in est["line"]


def test_41_screens_show_the_line_with_a_next_step(seller):
    iid = _item()
    pc = seller.get(f"/seller/collect/preview/{iid}").get_data(as_text=True)
    note = pc.split('data-role="mc-ship-note">', 1)[1].split("</div>", 1)[0]
    assert note == "무게와 크기를 아직 몰라 배송비를 계산하지 못했어요. 배송비 칸에 직접 넣어 주세요."
    phone = seller.get(f"/seller/m/item/{iid}").get_data(as_text=True)
    line = phone.split('data-role="m5-ship-line">', 1)[1].split("</div>", 1)[0]
    assert "배송비: 무게와 크기를 아직 몰라 배송비를 계산하지 못했어요" in line and "판정" not in line and "통과" not in line
    cn = _item({"price": "58.00", "currency": "CNY"}, url="https://item.taobao.com/item.htm?id=778899", currency="CNY")
    phone = seller.get(f"/seller/m/item/{cn}").get_data(as_text=True)
    line = phone.split('data-role="m5-ship-line">', 1)[1].split("<details", 1)[0]
    assert "배송비: " in line and "판정" not in line and "통과" not in line
    assert 'data-role="m5-ship-input" open><summary>무게·크기 직접 넣기</summary>' in phone     # 중국 상품은 바로 아래에서 넣는다
    assert "배송비 판정: {{" not in _t("_m5_flow.html")


# ── 42: 손가락 화면의 안내 · 내부 상태 줄 · 줄 전체 터치 ───────────────────────

_WAITING = {"draft": True, "enrich_state": "pending", "enrich_attempts": 1,
            "enrich_fail": {"at": "2026-12-28T01:00:00+00:00", "reason": "가격을 못 읽었어요"}}


def _waiting_item():
    from src.seller_console import attention as A
    for extra in (_WAITING, dict(_WAITING, is_draft=True), {"partial_draft": True, "enrich_attempts": 1, "enrich_fail": {"at": "2026-12-28T01:00:00+00:00"}}):
        cf = A.collect_fail(extra, "캔버스 토트백")
        if cf and cf["phase"] == "waiting":
            return extra
    return None


def test_42_waiting_status_line_is_one_plain_sentence_for_sellers():
    from flask import session
    from src.order_webhook import app
    from src.seller_console import attention as A, views
    waiting = _waiting_item()
    if waiting is None:                                                      # 대기 모양을 못 만들면 문장만 확인한다
        pytest.skip("재수집 대기 상태를 만드는 초안 모양을 찾지 못했다")
    item = {"id": "r2i-w", "title": "캔버스 토트백", "url": "https://item.taobao.com/item.htm?id=1", "extra_json": json.dumps(waiting)}
    owner = views._row_flags(dict(item), dict(waiting))                      # 요청 밖 = 예전 그대로(시도 횟수까지)
    assert any(f.startswith("재수집 대기 · ") and "시도 " in f for f in owner), owner
    with app.test_request_context("/seller/collect/preview/r2i-w"):
        session["user_id"], session["user_role"] = "r2i-seller", "seller"
        flags = views._row_flags(dict(item), dict(waiting))
    line = " · ".join(flags)
    assert "아직 다 가져오지 못했어요. PC 고가수집기를 켜 두면 이어서 가져와요" in flags, flags
    for gone in ("재수집 대기", "보강 대기", "시도 ", "일째", "차례로 엽니다"):
        assert gone not in line, (gone, line)
    assert A.collect_fail(waiting, "캔버스 토트백")["phase"] == "waiting"


def test_42_plain_seller_view_is_only_for_logged_in_non_admins(monkeypatch):
    from flask import session
    from src.order_webhook import app
    from src.seller_console import views
    monkeypatch.setenv("ADMIN_USER_IDS", "owner-1")
    assert views._plain_seller_view() is False                               # 요청 밖
    with app.test_request_context("/seller/collect/history"):
        assert views._plain_seller_view() is False                           # 로그인 신원 없음
        session["user_id"], session["user_role"] = "r2i-seller", "seller"
        assert views._plain_seller_view() is True
    with app.test_request_context("/seller/collect/history"):
        session["user_id"], session["user_role"], session["user_email"] = "owner-1", "admin", "owner@example.com"
        assert views._plain_seller_view() is False


def test_42_touch_screens_get_touch_wording_and_whole_row_taps():
    p = _t("collect_preview.html")
    assert '<span class="text-muted kgp-hover-only">(맨 앞이 대표 · 마우스 올리면 삭제·대표지정 · 드래그로 순서변경 · 클릭하면 크게)</span>' in p
    assert '<span class="text-muted kgp-touch-only">· 맨 앞이 대표 · 사진을 누르면 크게 보기·대표로·삭제를 고를 수 있어요</span>' in p
    assert "const noHover = !!(window.matchMedia && window.matchMedia('(hover: none)').matches);" in p
    # 12-31: 손가락 화면은 사진 위 20px 단추를 띄우지 않는다 — 사진을 누르면 메뉴가 뜬다(tests/test_leftovers_1231.py)
    assert "if (noHover) act.style.display = 'flex';" not in p and "if (!noHover && !card.classList.contains('is-broken')) act.style.display = 'none';" in p
    assert ".kgp-touch-only { display: none; }" in CSS
    touch = _media(CSS, "(hover: none) {\n  .kgp-touch-only")
    assert ".kgp-touch-only { display: inline; }" in touch and ".kgp-hover-only { display: none; }" in touch
    # 이미지 번역 줄: 체크 칸 + 순번이 한 label(44px) — 사진은 label 밖(누르면 크게)
    row = p.split("'<label class=\"kgp-imgko-pick\">", 1)[1].split("shot +", 1)[0]
    assert "imgko-pick m-0\" type=\"checkbox\"" in row and "번째</strong></label>' +" in row
    assert row.index("</label>") < row.index("kgp-imgko-thumb")
    pick = CSS.split(".kgp-imgko-pick {", 1)[1].split("}", 1)[0]
    assert "min-width: var(--touch-min)" in pick and "min-height: var(--touch-min)" in pick
    e = _t("_image_edit.html")
    assert "'지금은 ‘' + esc(curV.label) + '’ 사진이 나가요'" in e and "이(가)" not in e


# ── 43: 고른 줄의 배경은 줄 전체에 한 번 ───────────────────────────────────────

def test_43_selected_row_is_painted_once_on_phones():
    phone = _media(CSS, "(max-width: 767.98px) {\n  .od-page .od-list table.table-cards > thead,")
    assert ".console-content .ch-page .ch-table tr.ch-row > td { background: transparent; box-shadow: none; }" in phone
    assert ".console-content .ch-page .ch-table tr.ch-row:has(.row-chk:checked) { background: color-mix(in srgb, var(--teal) 8%, transparent); }" in phone


# ── 새 CSS 규율 ────────────────────────────────────────────────────────────────

_NEW_CLASSES = ("market-tile-off", "market-tile-connect", "mc-field-missing", "mc-field-note", "mc-later", "mc-later-sum",
                "ch-tb-more", "ch-tb-short", "ch-tb-long", "ch-tb-extra", "ch-bulk-list", "ch-bulk-danger", "pc-rule-name",
                "kgp-imgko-pick", "kgp-touch-only", "kgp-hover-only")


def test_every_new_class_has_a_rule_and_new_css_keeps_the_house_rules():
    for cls in _NEW_CLASSES:
        assert re.search(r"\." + re.escape(cls) + r"(?![\w-])", CSS), cls
    blocks = [CSS.split(start, 1)[1].split(end, 1)[0] for start, end in (
        ("/* 연결 안 된 마켓 — 고르는 칸이 아니라", "/* 이미지 라이트박스"),
        ("/* 빈 필수 칸 — 칸에 직접 표시", "@media (max-width: 860px)"),
        ("/* 수집 목록 일괄 바 — 휴대폰에서는", "/* ── Stage 6-f"),
        ("/* 이미지 번역 줄 — 체크 칸 + 순번", "\n\n"),
        ("/* 규칙 이름이 길어도", "\n\n"),
        ("/* 12-30 감독(사용성 37·43)", "\n}\n"))]
    for block in blocks:
        for banned in ("border-radius: 50%", "clip-path", "polygon(", "var(--line)", "tabular-nums", "!important",
                       "position: fixed", "transition"):
            assert banned not in block, (banned, block[:60])
        assert not re.search(r"#[0-9a-fA-F]{3,8}\b", block), block[:60]
