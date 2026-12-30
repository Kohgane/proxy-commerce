"""tests/test_round5_connect_1231.py — 마켓 연결·등록 실패 문장에 개발 말이 다시 섞이지 않게(12-31 5차).

판매자가 읽는 자리 — 등록 결과 줄, 쿠팡 「출고지·반품지 불러오기」, 인보이스 파일 올리기, 키 발급 안내, 연결 드로어 —
에 응답 번호·설정 이름·권한 이름·원문 본문·「토큰」이 나가지 않고, 무엇이 안 됐고 무엇을 할지가 적혀 있는지 본다.
함수는 진짜를 부르고, 화면은 Flask 테스트 클라이언트로 그린다.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
#: 판매자 문장에 나오면 안 되는 말 — 응답 번호, 설정 이름, 권한 이름, 내부 상태 이름, 예외 이름.
DEV = re.compile(r"HTTP|\b[1-5]\d\d\b|SHOPIFY_|COUPANG_|MARKET_CRED|SECRET_KEY\b|스코프|토큰|token|API 요청|http_status|"
                 r"stage=|body=|릴레이|Error\b|internal_error|api_error|[a-z]+_[a-z]+_?[a-z]*\(|Postgres|워커|복호화|큐에|클라이언트")


def _clean(text):
    assert text and not DEV.search(text), text
    return text


def _app():
    from src.order_webhook import app
    app.config["TESTING"] = True
    return app


def _client(uid, role="seller"):
    c = _app().test_client()
    with c.session_transaction() as s:
        s.update(user_id=uid, user_email=f"{uid}@example.com", user_role=role)
    return c


class _As:
    """요청 안에서 그 사람으로 — 관리자 판정(`_viewer_is_admin`)이 세션을 진짜로 읽는다."""

    def __init__(self, role):
        self.role = role

    def __enter__(self):
        from flask import session
        self.ctx = _app().test_request_context("/seller/collect")
        self.ctx.push()
        session.update(user_id="r5-" + self.role, user_email=f"r5-{self.role}@example.com", user_role=self.role)
        return self

    def __exit__(self, *exc):
        self.ctx.pop()


def _en(name):
    return json.loads((ROOT / "src/seller_console/locale/en" / name).read_text(encoding="utf-8"))


# ── 쇼피파이: 등록 실패 문장 ─────────────────────────────────────────────────────────────
@pytest.mark.parametrize("code, must", [
    (401, "연결 정보를 다시 넣고 ‘연결 확인’을 눌러 주세요"),
    (403, "상품 권한(읽기·쓰기)을 켜 주세요"),
    (404, "상점 주소를 확인해 주세요"),
    (429, "몇 분 뒤 다시 등록해 주세요"),
    (503, "몇 분 뒤 다시 등록해 주세요"),
    (422, "상품 정보를 확인한 뒤 다시 등록해 주세요"),
])
def test_shopify_reason_is_a_seller_sentence(code, must):
    from src.markets.adapters.shopify import ShopifyAdapter
    said = ShopifyAdapter._friendly_http_reason(code, '{"errors":"[API] Invalid API key or access token"}', action="쇼피파이 상품 등록")
    assert must in _clean(said) and "쇼피파이" in said
    assert "access token" not in said and "errors" not in said          # 쇼피파이가 준 본문은 문장에 싣지 않는다
    check = ShopifyAdapter._friendly_http_reason(code, "", action="쇼피파이 연결 확인")
    assert "등록해" not in _clean(check) or code in (401, 403, 404)       # 연결 확인 자리에서 「다시 등록」이라고 하지 않는다


def _shopify_adapter(monkeypatch, response=None, boom=None):
    from src.markets.adapters import shopify as S
    a = S.ShopifyAdapter()
    monkeypatch.setattr(a, "is_configured", lambda: True)
    monkeypatch.setattr(a, "_resolve_shop_currency_locale", lambda *x, **k: ("USD", "en"), raising=False)

    def call(*args, **kwargs):
        if boom:
            raise boom
        return response
    monkeypatch.setattr(a, "_request_with_retry", call)
    return a


def _payload(**over):
    from src.markets.adapters.base import ListingPayload
    base = dict(title="Blue mug", description="d", price=12.5, currency="USD", qty=3, sku="R5-1", images=[])
    base.update(over)
    return ListingPayload(**{k: v for k, v in base.items() if k in ListingPayload.__dataclass_fields__})


def test_shopify_upload_failure_message_has_no_status_number(monkeypatch):
    monkeypatch.setenv("SHOPIFY_SHOP_CURRENCY", "USD")
    resp = SimpleNamespace(status_code=401, text='{"errors":"[API] Invalid API key or access token"}',
                           json=lambda: {"errors": "[API] Invalid API key or access token"}, headers={})
    out = _shopify_adapter(monkeypatch, response=resp).upload_product(_payload())
    assert out.ok is False
    assert "쇼피파이가 연결 정보를 받아 주지 않았어요" in _clean(out.message)
    assert out.raw.get("http_status") == 401                          # 번호는 기록용 값에 남는다


def test_shopify_network_failure_does_not_blame_the_sellers_network(monkeypatch):
    import requests
    monkeypatch.setenv("SHOPIFY_SHOP_CURRENCY", "USD")
    out = _shopify_adapter(monkeypatch, boom=requests.ConnectionError("HTTPSConnectionPool(host='x')")).upload_product(_payload())
    assert _clean(out.message) == "쇼피파이와 연결이 잠시 안 됐어요. 몇 분 뒤 다시 등록해 주세요."


def test_shopify_validation_says_what_is_missing(monkeypatch):
    from src.markets.adapters import shopify as S
    monkeypatch.setenv("SHOPIFY_SHOP_CURRENCY", "USD")
    a = S.ShopifyAdapter()
    monkeypatch.setattr(a, "is_configured", lambda: True)
    out = a.validate_listing(_payload(title=""))
    assert out.ok is False
    assert _clean(out.message) == "쇼피파이에 올리기 전에 확인이 필요해요 — 상품명은 필수입니다."
    assert "(title)" not in json.dumps(out.raw, ensure_ascii=False)
    monkeypatch.setattr(a, "is_configured", lambda: False)
    none = a.validate_listing(_payload())
    assert _clean(none.message) == "쇼피파이 연결 정보가 아직 없어요. 마켓 연결 화면에서 입력해 주세요."


# ── 등록 결과 줄(상품 수집 화면이 그대로 찍는 값) ────────────────────────────────────────
class _FakeShopify:
    result = None
    boom = None

    def validate_listing(self, payload):
        from src.markets.adapters.base import ListingResult
        return ListingResult(ok=True, market="shopify", message="ok", raw={})

    def upload_product(self, payload):
        if type(self).boom:
            raise type(self).boom
        return type(self).result


def _real_reason():
    from src.markets.adapters.shopify import ShopifyAdapter
    return ShopifyAdapter._friendly_http_reason


_REAL_REASON = _real_reason()                                         # 가짜 어댑터로 바꿔 끼우기 전의 진짜 문장


def _shopify_dispatch(monkeypatch, result=None, boom=None):
    from src.markets.adapters import shopify as S
    from src.markets.adapters.base import ListingResult
    from src.seller_console import upload_dispatcher as U
    _FakeShopify.boom = boom
    _FakeShopify.result = result or ListingResult(
        ok=False, market="shopify", message=_REAL_REASON(401, "x", action="쇼피파이 상품 등록"),
        raw={"status": "api_error", "http_status": 401, "reason": '{"errors":"[API] Invalid API key or access token"}'})
    monkeypatch.setattr(S, "ShopifyAdapter", _FakeShopify)
    monkeypatch.setattr(U.UploadDispatcher, "sell_price_in", staticmethod(lambda *a, **k: (12.5, "")))
    monkeypatch.setattr(U, "shopify_title", lambda p: "Blue mug")
    return U.UploadDispatcher()._upload_shopify({"title": "Blue mug", "images": ["https://example.com/a.jpg"]})


def test_shopify_raw_detail_lines_are_for_admins_only(monkeypatch):
    with _As("seller"):
        out = _shopify_dispatch(monkeypatch)
    assert out.success is False and out.details == []
    assert "쇼피파이가 연결 정보를 받아 주지 않았어요" in _clean(out.message)
    _clean(out.hint)
    with _As("admin"):
        seen = _shopify_dispatch(monkeypatch)
    assert any("401" in line for line in seen.details)                # 관리자는 원문을 그대로 본다


def test_shopify_crash_shows_no_exception_name(monkeypatch):
    with _As("seller"):
        out = _shopify_dispatch(monkeypatch, boom=KeyError("variants"))
    assert out.details == []
    assert _clean(out.message) == "쇼피파이에 올리지 못했어요. 잠시 뒤 다시 등록해 주세요."
    assert "KeyError" not in out.message + (out.hint or "")
    assert "‘연결 확인’" in out.hint


def test_shopify_wait_reasons_do_not_send_the_seller_to_retype_the_key(monkeypatch):
    from src.markets.adapters.base import ListingResult
    res = ListingResult(ok=False, market="shopify", message="쇼피파이 쪽에 잠시 문제가 있어요. 몇 분 뒤 다시 등록해 주세요.",
                        raw={"status": "api_error", "http_status": 503, "reason": "upstream"})
    with _As("seller"):
        out = _shopify_dispatch(monkeypatch, result=res)
    assert "키를 입력하고" not in out.hint and "잠시 뒤 다시" in out.hint


@pytest.mark.parametrize("market, module, name", [
    ("coupang", "src.channel_sync.coupang_uploader", "쿠팡"),
    ("smartstore", "src.channel_sync.smartstore_uploader", "스마트스토어"),
    ("elevenst", "src.channel_sync.elevenst_uploader", "11번가"),
])
def test_unexpected_upload_error_is_not_printed_raw(monkeypatch, market, module, name):
    import importlib
    from src.seller_console import upload_dispatcher as U
    mod = importlib.import_module(module)

    def boom(*a, **k):
        raise ValueError("HTTPSConnectionPool(host='api'): Max retries exceeded KeyError 'sellerProductId'")
    monkeypatch.setattr(mod, "upload", boom)
    with _As("seller"):
        out = getattr(U.UploadDispatcher(), "_upload_" + market)({"title": "머그컵", "price": 1000})
    assert out.success is False
    assert _clean(out.message) == f"{name}에 올리지 못했어요. 잠시 뒤 다시 등록해 주세요."
    assert "HTTPSConnectionPool" not in out.message and "오류:" not in out.message


def test_woocommerce_lines_speak_plainly(monkeypatch):
    from src.channel_sync import _channel_bridge as B
    from src.seller_console import upload_dispatcher as U
    monkeypatch.setattr(B, "to_collected", lambda p: {"sell_price_krw": 0})
    zero = U.UploadDispatcher()._upload_woocommerce({"title": "머그컵"})
    assert _clean(zero.message) == "판매가가 0원이라 올리지 않았어요."

    def boom(p):
        raise RuntimeError("woocommerce_rest_cannot_create 500 Internal Server Error")
    monkeypatch.setattr(B, "to_collected", boom)
    bad = U.UploadDispatcher()._upload_woocommerce({"title": "머그컵"})
    assert _clean(bad.message) == "WooCommerce에 올리지 못했어요. 잠시 뒤 다시 등록해 주세요."


def test_shared_store_hold_reason_hides_the_raw_answer_from_staff():
    from src.seller_console import upload_dispatcher as U
    raw = "토큰 요청 실패 HTTP 403 GW.IP_NOT_ALLOWED NAVER_COMMERCE_CLIENT_ID=abc"
    with _As("seller"):
        assert _clean(U._ss_shared_why(raw, "fail")) == "스마트스토어 연결이 아직 확인되지 않았어요."
        assert U._ss_shared_why("키 없음 — NAVER_COMMERCE_CLIENT_ID", "no_creds") == "스마트스토어 키 미설정 — 오너에게 요청"
    with _As("admin"):
        assert "GW.IP_NOT_ALLOWED" in U._ss_shared_why(raw, "fail")


# ── 쿠팡: 출고지·반품지 불러오기 ─────────────────────────────────────────────────────────
_COUPANG_RAW = {
    "쿠팡 인증 실패 — stage=GET /v2/providers/x attempt=1 http_status=401 body={\"code\":\"ERROR\"} "
    "(서명 키 = 무접두 COUPANG_ACCESS_KEY · COUPANG_SECRET_KEY)": "Access Key와 Secret Key, 업체코드를 다시 확인해 주세요",
    "Missing Coupang API credentials": "Access Key와 Secret Key, 업체코드를 다시 확인해 주세요",
    "쿠팡 거부 — stage=GET /v2/x http_status=400 body={\"message\":\"pageNum is required\"}": "연결 정보와 허용 목록의 주소를 확인해 주세요",
    "쿠팡 릴레이 실패 — stage=GET /v2/x error_type=RelayError error=timeout": "키는 그대로 두고 몇 분 뒤 다시 눌러 주세요",
    "쿠팡 서버 오류 — stage=GET /v2/x http_status=502 body=": "키는 그대로 두고 몇 분 뒤 다시 눌러 주세요",
    "쿠팡 요청 실패(최대 3회) — stage=GET /v2/x": "키는 그대로 두고 몇 분 뒤 다시 눌러 주세요",
}


@pytest.mark.parametrize("raw", list(_COUPANG_RAW))
def test_coupang_lookup_failure_is_a_seller_sentence(raw):
    from src.seller_console import coupang_shipping_lookup as L
    up = SimpleNamespace(_api_request=lambda method, path: {"error": raw})
    with _As("seller"):
        out = L._fetch_one(up, "/v2/x", {})
    assert out["ok"] is False and out["entries"] == []
    assert _COUPANG_RAW[raw] in _clean(out["error"]) and out["error"].startswith("쿠팡")
    with _As("admin"):
        assert L._fetch_one(up, "/v2/x", {})["error"] == raw           # 관리자는 원문으로 원인을 본다


# ── 쿠팡: 인보이스 파일 올리기 ───────────────────────────────────────────────────────────
_PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


def test_invoice_save_failure_hides_storage_words(monkeypatch):
    from src.media import image_pipeline as P
    from src.seller_console import coupang_invoice as I, market_credentials as mc
    monkeypatch.setattr(P, "upload_bytes", lambda *a, **k: {"ok": True, "secure_url": "https://example.com/i.png"})

    def boom(*a, **k):
        raise RuntimeError("저장한 값이 다시 읽히지 않습니다(1칸: COUPANG_INVOICE_DOCUMENT_URL) — 암호화된 값인데 복호화 키가 "
                           "없습니다(MARKET_CRED_ENC_KEY 또는 SECRET_KEY 확인)")
    monkeypatch.setattr(mc, "save", boom)
    out = I.save_invoice("r5-seller", _PNG, "a.png")
    assert out["ok"] is False
    assert _clean(out["error"]) == "파일은 올렸지만 저장하지 못했어요 — 저희 쪽 문제예요. 잠시 후 다시 올려 주세요. 계속되면 문의해 주세요."


def test_invoice_upload_failure_hides_the_image_host_answer(monkeypatch):
    from src.media import image_pipeline as P
    from src.seller_console import coupang_invoice as I
    monkeypatch.setattr(P, "upload_bytes", lambda *a, **k: {"ok": False, "error": "Cloudinary 자격 미설정: CLOUDINARY_API_SECRET"})
    out = I.upload_invoice(_PNG, "a.png")
    assert out["ok"] is False and "Cloudinary" not in out["error"]
    assert _clean(out["error"]) == "파일을 올리지 못했어요. 잠시 후 다시 올려 주세요. 계속되면 문의해 주세요."


# ── 스마트스토어: 자기 키를 쓰는 판매자에게 보이는 사유 ──────────────────────────────────
def test_own_key_reason_names_the_fields_on_the_screen_and_no_number():
    from src.seller_console import market_credentials as mc, smartstore_routing as R
    labels = [f["label"] for f in mc.MARKET_CRED_FIELDS["smartstore"]]
    key = R.own_key_why("토큰 발급 거부 HTTP 401 invalid_client", "fail")
    assert "Client ID와 Client Secret을 다시 넣어 주세요" in key and "애플리케이션" not in key and "시크릿" not in key
    assert "Client ID" in labels and "Client Secret" in labels          # 문장이 부르는 이름이 칸 이름과 같다
    other = R.own_key_why("HTTP 403 forbidden", "fail")
    assert _clean(other) == "네이버가 연결을 받아 주지 않았어요 — 마켓 연결에서 연결 정보와 허용 주소를 확인해 주세요."


# ── 연결 정보 칸 이름 · 키 발급 안내 ─────────────────────────────────────────────────────
def test_shopify_optional_field_is_called_connection_key():
    from src.seller_console import market_credentials as mc, market_guide
    labels = {f["env"]: f["label"] for f in mc.MARKET_CRED_FIELDS["shopify"]}
    assert labels["SHOPIFY_AUTO_TOKEN"] == "연결 키 (선택)"
    assert not [x for x in labels.values() if "토큰" in x]
    guide = next(g for g in market_guide.get_guide() if g.get("key") == "shopify")
    assert {f["env"]: f["label"] for f in guide["fields"]}["SHOPIFY_AUTO_TOKEN"] == "연결 키 (선택)"
    text = json.dumps(guide, ensure_ascii=False)
    for bad in ("토큰", "401", "client_credentials", "atkn_", "shpat_"):
        assert bad not in text, bad
    cat = _en("markets_connect.json")
    assert cat.get("연결 키 (선택)")


def test_key_guide_says_check_connection_and_no_token(monkeypatch):
    from src.seller_console import market_guide
    for g in market_guide.get_guide():
        if g.get("key") in ("coupang", "smartstore", "elevenst", "shopify", "woocommerce"):
            text = json.dumps({k: g.get(k) for k in ("steps", "tips", "fields")}, ensure_ascii=False)
            assert "연결 테스트" not in text and "401" not in text and "토큰" not in text, g.get("key")
    html = _client("r5-guide").get("/seller/markets/guide").get_data(as_text=True)
    assert "‘연결 확인’을 눌러 ‘연결됨’이 뜨면 저장하세요." in html
    assert "연결에 실패하면 연결 정보와 상점 주소를 확인하세요." in html
    for bad in ("연결 테스트", "접근 토큰", "토큰과 상점 주소", "토큰 발급 실패", "넣으면 401", "client_credentials"):
        assert bad not in html, bad


def test_connect_drawer_for_a_seller(monkeypatch):
    html = _client("r5-drawer").get("/seller/markets/connect").get_data(as_text=True)
    assert "연결 키 (선택)" in html and "접근 토큰" not in html
    raw_toggle = '<summary class="text-muted">원문 보기</summary>'
    assert raw_toggle not in html                                      # 쿠팡이 준 칸 이름·값 나열은 관리자에게만
    assert "어느 칸에 넣을지 정하지 못한 것" in html and "<strong>우리가 못 고른 칸</strong>" not in html
    assert "출고지 — 국내·해외를 구분하지 못했어요(직접 골라 주세요)" in html and "자동 배정" not in html
    assert "${kgpEscapeForHtml(k)} = " not in html                     # 고르는 줄에 쿠팡의 칸 이름을 그대로 찍지 않는다
    assert 'style="color:var(--danger)' not in html and "word-break:break-all" not in html
    admin = _client("r5-admin", role="admin").get("/seller/markets/connect").get_data(as_text=True)
    assert raw_toggle in admin


def test_onboarding_calls_the_button_by_its_name():
    cat = _en("start.json")
    key = next(k for k in cat if k.startswith("쿠팡·스마트스토어·11번가 등 판매할 마켓을 연결하세요."))
    assert "연결 확인까지 한 번에" in key and "연결 테스트" not in key
    tpl = (ROOT / "src/seller_console/templates/onboarding_wizard.html").read_text(encoding="utf-8")
    assert key in tpl


# ── 영어 화면: 새 문장이 사전에 있다 ─────────────────────────────────────────────────────
def test_new_sentences_have_english():
    connect = _en("markets_connect.json")
    for ko in ("쿠팡이 연결 정보를 받아 주지 않았어요. Access Key와 Secret Key, 업체코드를 다시 확인해 주세요.",
               "쿠팡이 요청을 받아 주지 않았어요. 연결 정보와 허용 목록의 주소를 확인해 주세요.",
               "쿠팡과 연결이 잠시 안 됐어요. 키는 그대로 두고 몇 분 뒤 다시 눌러 주세요.",
               "파일을 올리지 못했어요. 잠시 후 다시 올려 주세요. 계속되면 문의해 주세요.",
               "파일은 올렸지만 저장하지 못했어요 — 저희 쪽 문제예요. 잠시 후 다시 올려 주세요. 계속되면 문의해 주세요.",
               "스마트스토어 키가 맞지 않아요 — 마켓 연결에서 Client ID와 Client Secret을 다시 넣어 주세요.",
               "출고지 — 국내·해외를 구분하지 못했어요(직접 골라 주세요)"):
        assert connect.get(ko), ko
    collect = _en("manual_collect.json")
    from src.markets.adapters.shopify import ShopifyAdapter
    for code in (401, 403, 404, 429, 500, 422):
        ko = ShopifyAdapter._friendly_http_reason(code, "", action="쇼피파이 상품 등록")
        assert collect.get(ko), ko
    for ko in ("쇼피파이에 올리지 못했어요. 잠시 뒤 다시 등록해 주세요.", "쿠팡에 올리지 못했어요. 잠시 뒤 다시 등록해 주세요.",
               "판매가가 0원이라 올리지 않았어요.", "지금은 WooCommerce에 올릴 수 없어요. 문의해 주세요.",
               "쇼피파이와 연결이 잠시 안 됐어요. 몇 분 뒤 다시 등록해 주세요."):
        assert collect.get(ko), ko
    assert not [k for k in collect if "큐에 적재됨" in k or "sell_price_krw" in k]
