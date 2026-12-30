"""새 셀러의 첫 판매 길 — 연결 → 수집 → 등록에서 막히던 자리(2026-12-27)."""
from __future__ import annotations

from decimal import Decimal

import pytest

from src.collectors.product_key import general_sku, is_general_sku, is_valid_vendor_sku, vendor_sku
from src.seller_console.onboarding import start_steps


# ── 일반 쇼핑몰 상품코드 ────────────────────────────────────────────────────
@pytest.mark.parametrize("url", [
    "https://www.example-shop.com/products/canvas-tote",
    "https://item.rakuten.co.jp/shopx/abc-123/",
    "https://www.ebay.com/itm/155912345678",
    "https://store.shopping.yahoo.co.jp/shop/a1b2.html",
    "https://shop.example.jp/item.php?goodsNo=991",
    "https://cafe.example.kr/product/detail.html?product_no=12&cate_no=3",
])
def test_general_shop_gets_a_sendable_code(url):
    sku = vendor_sku(url)
    assert is_general_sku(sku) and is_valid_vendor_sku(sku)
    assert sku == vendor_sku(url + ("&" if "?" in url else "?") + "utm_source=x")        # 추적 꼬리로 갈리지 않는다


def test_same_product_same_code_different_product_different_code():
    base = vendor_sku("https://shop.example.com/products/tank")
    assert base == vendor_sku("https://shop.example.com/en-kr/collections/tops/products/tank?variant=77&sku=9")
    assert base != vendor_sku("https://shop.example.com/products/tank-2")
    assert vendor_sku("https://a.example/item.php?no=1") != vendor_sku("https://a.example/item.php?no=2")


@pytest.mark.parametrize("url", [
    "", "그냥 글자", "https://www.example.com/", "https://www.example.com/about", "https://www.example.com/search?q=bag",
    "https://www.example.com/collections/tops", "https://shop.example.jp/item.php?x=1",
    "https://a.co/d/00RG5ThB", "https://e.tb.cn/h.8Ic?tk=abc", "https://s.click.aliexpress.com/e/_abc",
    "https://www.amazon.com/s?k=bag&id=3", "https://www.temu.com/kr/search.html?id=1",
])
def test_not_a_product_page_gets_nothing(url):
    assert vendor_sku(url) == "" and general_sku(url) == ""


def test_market_number_wins_over_general_code():
    """일반 쇼핑몰 주소와 마켓 주소가 같이 있으면 마켓 상품번호 — 전에 올린 것과 같은 코드여야 두 번 올라가지 않는다."""
    import json
    from src.seller_console.upload_dispatcher import build_dispatch_payload
    general, market = "https://shop.example.com/products/tank", "https://item.taobao.com/item.htm?id=222222222"
    assert build_dispatch_payload({"title": "t", "url": general}, {"id": "a", "url": market})["sku"] == "222222222"
    it = {"id": "b", "url": general, "extra_json": json.dumps({"source_url_manual": market})}
    assert build_dispatch_payload({"title": "t"}, it)["sku"] == "222222222"
    assert build_dispatch_payload({"title": "t", "url": general, "sku": "MY-1"}, it)["sku"] == "MY-1"     # 셀러가 적은 값이 먼저


# ── 스마트스토어 사유 ────────────────────────────────────────────────────────
@pytest.mark.parametrize("raw,word", [
    ("토큰 발급 실패 — HTTP 403: GW.IP_NOT_ALLOWED", "고가브릿지 주소를 아직 허용하지 않아요"),
    ("토큰 발급 실패 — HTTP 400: {\"code\":\"invalid_client\"}", "키가 맞지 않아요"),
    ("토큰 발급 실패 — 토큰 요청 실패: HTTPSConnectionPool(host='api.commerce.naver.com')", "잠시 안 됐어요"),
    ("키 없음 — NAVER_CLIENT_ID 를 설정하세요", "내 키를 넣어 주세요"),
    ("토큰 발급 실패 — HTTP 418: teapot", "연결 정보와 허용 주소를 확인해 주세요"),   # 12-31 5차: 응답 번호는 기록에만
])
def test_own_key_seller_sees_what_to_fix(raw, word):
    from src.seller_console.market_credentials import isolated_market_env
    from src.seller_console.smartstore_routing import seller_why
    with isolated_market_env({}):
        out = seller_why(raw)
    assert word in out and "HTTPS" not in out and "NAVER_" not in out and "HTTP " not in out and "418" not in out


# ── 시작 세 걸음 ─────────────────────────────────────────────────────────────
def test_start_steps_follow_real_counts():
    new = start_steps(0, {"collected": 0, "registered": 0})
    assert [s["key"] for s in new] == ["market", "collect", "register"] and [s["is_next"] for s in new] == [True, False, False]
    half = start_steps(1, {"collected": 3, "registered": 0})
    assert [s["done"] for s in half] == [True, True, False] and half[2]["is_next"]
    assert start_steps(1, {"collected": 3, "registered": 1}) == []
    assert start_steps(0, {"error": "못 읽음"}) == [] and start_steps(0, None) == []        # 못 센 것을 「안 했다」고 하지 않는다


# ── 스마트스토어 주소록 ──────────────────────────────────────────────────────
def _book(monkeypatch, res):
    from src.uploaders.naver_uploader import NaverSmartStoreUploader as U
    calls = []
    monkeypatch.setattr(U, "_api_request", lambda self, method, path, data=None, **k: calls.append((method, path)) or res)
    return calls


OWN_KEY = {"NAVER_COMMERCE_CLIENT_ID": "x", "NAVER_COMMERCE_CLIENT_SECRET": "y"}
ROWS = {"addressBooks": [
    {"addressBookNo": 101, "name": "창고", "addressType": "RELEASE", "baseAddress": "서울 중구", "detailAddress": "1층"},
    {"addressBookNo": 102, "name": "반품", "addressType": "REFUND_OR_EXCHANGE", "baseAddress": "서울 강남구"},
    {"addressBookNo": 103, "name": "본사", "addressType": "GENERAL", "baseAddress": "서울 종로구"}]}


def test_address_book_reads_only_with_own_key(monkeypatch):
    from src.seller_console.market_credentials import isolated_market_env
    from src.seller_console.smartstore_address_lookup import fetch
    calls = _book(monkeypatch, ROWS)
    with isolated_market_env({}):
        assert not fetch()["ok"] and calls == []                       # 키가 없으면 부르지 않는다
    with isolated_market_env(OWN_KEY):
        out = fetch()
    assert out["ok"] and out["ship"] == "101" and out["ret"] == "102" and len(out["rows"]) == 3
    assert out["rows"][0]["address"] == "서울 중구 1층" and {m for m, _ in calls} == {"GET"}


def test_address_book_does_not_pick_when_there_are_two(monkeypatch):
    from src.seller_console.market_credentials import isolated_market_env
    from src.seller_console.smartstore_address_lookup import fetch
    _book(monkeypatch, {"addressBooks": ROWS["addressBooks"] + [{"addressBookNo": 104, "name": "창고2", "addressType": "RELEASE"}]})
    with isolated_market_env(OWN_KEY):
        assert fetch()["ship"] == ""


def _pages(monkeypatch, pages):
    from src.seller_console.market_credentials import isolated_market_env
    from src.seller_console.smartstore_address_lookup import fetch
    from src.uploaders.naver_uploader import NaverSmartStoreUploader

    calls = []
    def read(self, method, path):
        calls.append(path)
        assert method == "GET" and f"page={len(calls)}&" in path
        return pages[len(calls) - 1]

    monkeypatch.setattr(NaverSmartStoreUploader, "_api_request", read)
    with isolated_market_env(OWN_KEY):
        return fetch(), len(calls)


def _addresses(page, count=100):
    return [dict(addressBookNo=(page - 1) * 100 + i, addressType="RELEASE" if i == 1 else "GENERAL")
            for i in range(1, count + 1)]


def test_address_book_checks_last_page_before_selecting(monkeypatch):
    pages = [dict(page=i, totalPage=2, addressBooks=_addresses(i)) for i in (1, 2)]
    result, calls = _pages(monkeypatch, pages)
    assert calls == 2 and len(result["rows"]) == 200 and result["ship"] == ""


@pytest.mark.parametrize("last", [
    {}, {"page": 1}, {"totalPage": 3}, {"totalPage": None},
    {"addressBooks": []}, {"addressBooks": _addresses(1, 1)},
    {"addressBooks": [None]}, {"addressBooks": [{"addressBookNo": 0, "addressType": "RELEASE"}]},
    {"addressBooks": [{"id": 101, "addressType": "RELEASE"}]},
])
def test_address_book_discards_incomplete_results(monkeypatch, last):
    second = dict(page=2, totalPage=2, addressBooks=_addresses(2, 1))
    second.update(last)
    if not last:
        second.pop("totalPage")
    result, calls = _pages(monkeypatch, [dict(page=1, totalPage=2, addressBooks=_addresses(1)), second])
    assert calls == 2 and not result["ok"] and set(result) == {"ok", "reason"}


def test_address_book_limit_and_short_page(monkeypatch):
    for page in (dict(ROWS, page=1, totalPage=2), dict(ROWS, page=1, totalPage=6)):
        result, calls = _pages(monkeypatch, [page])
        assert calls == 1 and not result["ok"]
    pages = [dict(addressBooks=_addresses(i)) for i in range(1, 6)]
    result, calls = _pages(monkeypatch, pages)
    assert calls == 5 and not result["ok"]
    result, calls = _pages(monkeypatch, [dict(p, totalPage=5) for p in pages])
    assert calls == 5 and result["ok"] and len(result["rows"]) == 500


def test_address_book_failure_is_plain(monkeypatch):
    from src.seller_console.market_credentials import isolated_market_env
    from src.seller_console.smartstore_address_lookup import fetch
    for res, word in (({"error": "네이버 토큰 발급 실패 — HTTP 403: GW.IP_NOT_ALLOWED"}, "고가브릿지 주소를 아직 허용하지 않아요"), ({"addressBooks": []}, "비어 있어요")):
        _book(monkeypatch, res)
        with isolated_market_env(OWN_KEY):
            out = fetch()
        assert not out["ok"] and word in out["reason"]


# ── 사진 접근 확인 ───────────────────────────────────────────────────────────
@pytest.mark.parametrize("head,get,blocked", [(405, 200, False), (403, 200, False), (404, 200, True), (403, 403, True)])
def test_image_check_survives_servers_that_refuse_head(monkeypatch, head, get, blocked):
    monkeypatch.setenv("SHOPIFY_SHOP", "x.myshopify.com")
    monkeypatch.setenv("SHOPIFY_ACCESS_TOKEN", "t")
    import contextlib
    import urllib.error
    import urllib.request
    from src.seller_console.upload_dispatcher import UploadDispatcher
    from src.utils import safe_fetch

    def _open(req, timeout=0):
        code = head if req.get_method() == "HEAD" else get
        if code >= 400:
            raise urllib.error.HTTPError(req.full_url, code, "x", {}, None)
        return contextlib.nullcontext()
    monkeypatch.setattr(urllib.request, "urlopen", _open)
    monkeypatch.setattr(safe_fetch, "guarded", lambda fn, *a, **k: fn(*a, **k))
    monkeypatch.setattr("src.seller_console.upload_dispatcher.smartstore_approved", lambda *a, **k: True, raising=False)
    r = UploadDispatcher()._prevalidate_market(
        {"title": "t", "price": "89000", "currency": "KRW", "images": ["https://img.example/a.jpg"], "category_code": "BAG",
         "url": "https://shop.example.com/products/tank"}, "shopify")
    assert (r.error_code == "image_inaccessible") is blocked


# ── 사전검증 = 등록과 같은 판매가 관문 ───────────────────────────────────────
@pytest.mark.price_precheck
def test_precheck_stops_what_upload_would_stop(monkeypatch):
    from src.seller_console.upload_dispatcher import PrevalidationResult, UploadDispatcher
    d = UploadDispatcher()
    monkeypatch.setattr(d, "_prevalidate_market", lambda pd, m: PrevalidationResult(market=m, ok=True, message="사전검증 통과"))
    monkeypatch.setenv("MARKET_COMMISSION_PCT_COUPANG", "11")
    monkeypatch.setattr("src.price.sell_fx_rates", lambda *a, **k: (
        {"USDKRW": Decimal("1400"), "JPYKRW": Decimal("9")}, {"USD": {"source": "live"}, "JPY": {"source": "live"}}))
    good = {"title": "t", "price": "58.00", "currency": "USD", "images": []}
    assert d.prevalidate(good, ["coupang"])[0].ok
    for bad, code in ((dict(good, currency="KRW", price="129000"), "cost_unknown"), (dict(good, sell_price_krw=50000), "loss_price")):
        r = d.prevalidate(bad, ["coupang"])[0]
        assert not r.ok and r.hold and r.error_code == code
        assert d._price_gate(d._payload_for_market(d._ensure_sell_price_krw(bad, "coupang"), "coupang")[0], "coupang").error_code == code



@pytest.mark.price_precheck
@pytest.mark.parametrize("stage", ["_ensure_sell_price_krw", "_payload_for_market", "_price_gate"])
def test_price_check_error_holds_only_affected_market(monkeypatch, stage, caplog):
    from src.seller_console.upload_dispatcher import PrevalidationResult, UploadDispatcher
    d = UploadDispatcher()
    monkeypatch.setattr(d, "_prevalidate_market", lambda pd, m: PrevalidationResult(market=m, ok=True))
    monkeypatch.setattr(d, "_ensure_sell_price_krw", lambda pd, m: pd)
    monkeypatch.setattr(d, "_payload_for_market", lambda pd, m: (pd, None))
    monkeypatch.setattr(d, "_price_gate", lambda pd, m: None)
    normal = getattr(d, stage)

    def fail_one(pd, market):
        if market == "coupang":
            raise RuntimeError("private-price-details")
        return normal(pd, market)

    monkeypatch.setattr(d, stage, fail_one)
    blocked, passed = d.prevalidate({"title": "t"}, ["coupang", "shopify"])
    assert blocked.market == "coupang" and not blocked.ok and blocked.hold
    assert blocked.error_code == "price_check_unavailable" and "다시" in blocked.message
    assert "private-price-details" not in repr(blocked) + caplog.text
    assert passed.market == "shopify" and passed.ok
