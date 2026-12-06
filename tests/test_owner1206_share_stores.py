"""감독 12-06 아침 3 — 공유 확장 화면 값 읽기를 아마존 말고 다른 가게로: 쇼피파이 3 · 라쿠텐 3(실제 화면 원문) + 알리(합성 재현).

심사관이 아마존 말고 다른 데를 열 수도 있다. 원문 = fixtures/realpages/share-stores (README 에 받은 길).
- 폰 쪽 읽기 코드(`mobile/ios/Share/Preprocess.js`)를 실브라우저로 그 화면에 돌려 값·통화가 기대값과 같은지.
- 빌드 107(폰이 값을 못 읽고 JSON-LD 만 넘기는 꼴)이어도 서버가 같은 값을 내는지 — 107 로 심사가 들어갈 수 있다.
"""
import glob
import gzip
import json
import os

import pytest

from src.collectors import page_hint as PH

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FX = os.path.join(ROOT, "fixtures", "realpages", "share-stores")
EXP = json.load(open(os.path.join(FX, "expected.json"), encoding="utf-8"))


def test_jsonld_product_group_picks_selected_variant_then_first():
    g = {"@type": "ProductGroup", "name": "G", "hasVariant": [
        {"@type": "Product", "name": "A", "offers": {"@type": "Offer", "price": "19.90", "priceCurrency": "USD", "@id": "/products/x?variant=11111111#offer"}},
        {"@type": "Product", "name": "B", "offers": {"@type": "Offer", "price": "29.90", "priceCurrency": "USD", "@id": "/products/x?variant=22222222#offer"}}]}
    raw = json.dumps(g)
    assert PH.jsonld_price(raw)["price"] == "19.90"                                   # 문서에 처음 적힌 옵션(뒤에서부터 읽지 않는다)
    assert PH.jsonld_price(raw, "https://s.example/products/x?variant=22222222")["price"] == "29.90"


def test_jsonld_multiline_document_is_read_whole():
    """라쿠텐 실측: JSON-LD 가 여러 줄로 적혀 온다 — 줄바꿈마다 쪼개면 못 읽는다(12-06 수리)."""
    raw = json.dumps({"@context": "https://schema.org", "@type": "Product", "name": "N",
                      "offers": {"@type": "AggregateOffer", "price": "14960", "lowPrice": "14960", "priceCurrency": "JPY"}}, indent=2)
    assert "\n  {" in raw or "\n" in raw
    assert PH.jsonld_price(raw) == {"price": "14960", "currency": "JPY", "title": "N", "image": ""}
    assert PH.jsonld_price(raw + "\x1e" + raw)["price"] == "14960"
    assert PH.jsonld_price('{"@type": "WebSite"}\n{"@type": "Product", "offers": {"price": "5"}}')["price"] == "5"   # 한 줄씩 이어 붙은 꼴도 그대로


@pytest.mark.parametrize("raw,url,price,cur", [
    ("₩ 9,200", "https://ko.aliexpress.com/item/1.html", "9200", "KRW"),
    ("US $12.34", "https://www.aliexpress.com/item/1.html", "12.34", "USD"),
    ("3,490円", "https://item.rakuten.co.jp/a/b/", "3490", "JPY"),
    ("24,90 €", "https://www.amazon.de/dp/B000000001", "24.90", "EUR"),               # 소수점이 쉼표 — 2490 으로 읽으면 100배
    ("1.299,00 €", "https://www.amazon.de/dp/B000000001", "1299.00", "EUR"),
    ("$1,299", "https://www.amazon.com/dp/B0FQFB8FMG", "1299", "USD"),                 # 천 단위 쉼표는 그대로
    ("$19.99", "https://www.amazon.ca/dp/B000000001", "19.99", "CAD"),                 # `$` 만 있으면 그 도메인의 달러
])
def test_screen_price_text_currency(raw, url, price, cur):
    r = PH.resolve({"price": raw}, url)
    assert (r["price"], r["currency"], r["source"]) == (price, cur, "page")


def test_unknown_currency_stays_blank():
    assert PH.resolve({"price": "1,299"}, "https://shop.example.com/p/1")["price"] == ""        # 통화를 모르면 지어내지 않는다
    assert PH.resolve({"price": "KRW107,003"}, "https://www.amazon.com/dp/B0FQFB8FMG")["price"] == ""   # 도메인 통화와 어긋남


def _browser():
    try:
        from playwright.sync_api import sync_playwright
    except Exception:                                              # noqa: BLE001
        return None
    exe = glob.glob("/opt/pw-browsers/chromium-*/chrome-linux*/chrome")
    return (sync_playwright, exe[0] if exe else None)


def _server(html, url):
    """그 주소만 픽스처로 답한다. (라우트 손잡이는 (route, request) 두 값을 받는다 — 기본값 인자로 넘기면 request 가 덮어쓴다)"""
    def _serve(route):
        if route.request.url == url:
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
        else:
            route.abort()
    return _serve


def _read_all(js, cases):
    """{name: Preprocess 결과} — 그 주소만 픽스처로 답하고 나머지 요청은 끊는다(바깥 통신 0)."""
    b = _browser()
    if not b:
        if os.environ.get("KGP_REQUIRE_BROWSER") == "1":
            pytest.fail("playwright 없음(KGP_REQUIRE_BROWSER=1)")
        pytest.skip("playwright 없음")
    sync_playwright, exe = b
    got = {}
    with sync_playwright() as pw:
        br = pw.chromium.launch(**({"executable_path": exe} if exe else {}))
        for name, html, url in cases:
            p = br.new_page(java_script_enabled=False)

            p.route("**/*", _server(html, url))
            p.goto(url, wait_until="domcontentloaded")
            got[name] = p.evaluate(js + "\n;ExtensionPreprocessingJS.read(document)")
            p.close()
        br.close()
    return got


def test_preprocess_js_reads_real_shopify_and_rakuten_pages():
    js = open(os.path.join(ROOT, "mobile/ios/Share/Preprocess.js"), encoding="utf-8").read()
    cases = [(n, gzip.open(os.path.join(FX, n + ".html.gz"), "rt", encoding="utf-8").read(), e["url"]) for n, e in EXP.items()]
    assert len([n for n in EXP if n.startswith("shopify-")]) == 3 and len([n for n in EXP if n.startswith("rakuten-")]) == 3
    got = _read_all(js, cases)
    for n, e in EXP.items():
        r = got[n]
        assert r["price"], (n, "폰 쪽 읽기 코드가 값을 못 읽음", r.get("err"))
        res = PH.resolve({k: r.get(k) or "" for k in ("price", "currency", "title", "image", "jsonld")}, e["url"])
        assert (res["price"], res["currency"], res["source"]) == (e["price"], e["currency"], "page"), (n, r["price"], res)
        # 빌드 107 꼴(폰이 값은 못 읽고 JSON-LD 만 넘김) — 서버가 같은 값을 낸다
        old = PH.resolve({"title": r.get("title") or "", "image": r.get("image") or "", "jsonld": r.get("jsonld") or ""}, e["url"])
        assert (old["price"], old["currency"], old["source"]) == (e["price"], e["currency"], "page_jsonld"), (n, old)


def test_preprocess_js_reads_aliexpress_price_box_synthetic():
    """알리는 실제 원문을 못 받았다(서버에서 받으면 캡차 화면) — 합성 재현 2개로 값 칸 읽기만 확인(정직: 실기기 확인 필요)."""
    js = open(os.path.join(ROOT, "mobile/ios/Share/Preprocess.js"), encoding="utf-8").read()
    rp = os.path.join(ROOT, "fixtures", "realpages")
    cases = [("ali-ko-sku", open(os.path.join(rp, "ali-ko-sku.html"), encoding="utf-8").read(), "https://ko.aliexpress.com/item/1005000000000002.html"),
             ("ali-detail", open(os.path.join(rp, "ali-detail.html"), encoding="utf-8").read(), "https://ko.aliexpress.com/item/1005000000000001.html")]
    got = _read_all(js, cases)
    want = {"ali-ko-sku": ("9200", "KRW"), "ali-detail": ("6620", "KRW")}
    for n, _h, url in cases:
        res = PH.resolve({k: got[n].get(k) or "" for k in ("price", "currency", "title", "image", "jsonld")}, url)
        assert (res["price"], res["currency"]) == want[n], (n, got[n]["price"], res)
