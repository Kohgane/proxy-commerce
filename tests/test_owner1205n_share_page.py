"""감독 12-05 밤 2 — 사파리 공유: 화면에서 읽은 값(공유 확장 Preprocess.js) → 서버가 재수집보다 먼저 쓴다.

원인(오라클 실측 12-05): 배송지가 미국이 아니면 아마존 상품 화면은 「This item cannot be shipped to your selected delivery location」만
보이고 값 칸이 없다 — 서버가 다시 받아선 못 읽는다. 심사관 사파리 화면엔 값이 있다."""
import glob
import gzip
import json
import os
from types import SimpleNamespace

import pytest

from src.collectors import page_hint as PH

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ROOT, "fixtures", "realpages", "amazon-share")


def test_resolve_page_price_text_and_currency():
    r = PH.resolve({"price": "$1,299.00", "title": "Thing"}, "https://www.amazon.com/dp/B000000000")
    assert (r["price"], r["currency"], r["source"]) == ("1299.00", "USD", "page")
    # 값 글자가 KRW(한국 배송지 화면)인데 amazon.com(USD) — 도메인 통화와 어긋나면 안 쓴다(지어내지 않음)
    assert PH.resolve({"price": "KRW107,003"}, "https://www.amazon.com/dp/B000000000")["price"] == ""
    assert PH.resolve({"price": "", "title": "T"}, "https://www.amazon.com/dp/B000000000")["price"] == ""
    assert PH.resolve({}, "https://x.example/") == {}


def test_resolve_jsonld_offers():
    ld = json.dumps({"@context": "https://schema.org", "@graph": [{"@type": "Product", "name": "Mug", "image": ["https://s.example/a.jpg"],
                                                                   "offers": {"@type": "Offer", "price": "18.00", "priceCurrency": "USD"}}]})
    r = PH.resolve({"jsonld": "{bad json\x1e" + ld}, "https://shop.example.com/products/mug")
    assert (r["price"], r["currency"], r["source"], r["title"], r["image"]) == ("18.00", "USD", "page_jsonld", "Mug", "https://s.example/a.jpg")


def test_from_values_caps_and_keys():
    v = {"page_price": " $19.00 ", "page_jsonld": "x" * (PH.MAX_JSONLD + 50), "page_title": "t" * 900, "other": "1"}
    h = PH.from_values(v)
    assert h["price"] == "$19.00" and len(h["jsonld"]) == PH.MAX_JSONLD and len(h["title"]) == PH.MAX_TEXT and "other" not in h
    assert PH.from_values({}) == {}


def test_collect_core_uses_page_price_before_server(monkeypatch):
    """서버 재수집은 제목·사진만 읽고 값은 빈칸(배송지 화면) — 화면 값이 들어간다 · 서버가 값을 읽었어도 화면 값이 먼저."""
    from src.api import extension_api as X
    from src.seller_console import collect_history_store as chs
    for server_price in ("", "250.00"):
        url = f"https://www.amazon.com/dp/B0PAGE{'A' if server_price else 'B'}0001"
        monkeypatch.setattr(X, "_dispatcher_collect", lambda p=server_price: (lambda u: SimpleNamespace(
            title="Apple AirPods Pro 3", images=["https://m.media-amazon.com/images/I/x.jpg"], price=p, currency="USD", raw_meta={})))
        r = X.collect_one_url(url, seller_id="u-page-1", source="share", page={"price": "$199.00"})
        assert r["ok"], r
        it = chs.get(r["item_id"], seller_ids={"u-page-1"})
        ex = json.loads(it["extra_json"]) if isinstance(it.get("extra_json"), str) else (it.get("extra_json") or it.get("extra") or {})
        assert str(it.get("price")) == "199.00" and ex.get("price_source") == "page"


def test_collect_core_page_only_when_server_fails(monkeypatch):
    from src.api import extension_api as X
    def boom(u):
        raise RuntimeError("blocked")
    monkeypatch.setattr(X, "_dispatcher_collect", lambda: boom)
    r = X.collect_one_url("https://www.amazon.com/dp/B0PAGEC0001", seller_id="u-page-2", source="share",
                          page={"price": "$19.00", "title": "Apple EarPods", "image": "https://m.media-amazon.com/images/I/y.jpg"})
    assert r["ok"] and r["title"].startswith("Apple EarPods")
    # 화면 값도 없고 서버도 실패면 예전처럼 실패(가짜 성공 0)
    r2 = X.collect_one_url("https://www.amazon.com/dp/B0PAGED0001", seller_id="u-page-2", source="share")
    assert r2["ok"] is False


def test_ios_extension_wiring():
    """공유 확장 배선 — JS 전처리 파일 등록 · property-list 로 받아 page_* 로 보냄 · 보관함엔 JSON-LD 안 둠."""
    yml = open(os.path.join(ROOT, "mobile/ios/project.yml"), encoding="utf-8").read()
    sv = open(os.path.join(ROOT, "mobile/ios/Share/ShareViewController.swift"), encoding="utf-8").read()
    sh = open(os.path.join(ROOT, "mobile/ios/Shared/Shared.swift"), encoding="utf-8").read()
    js = open(os.path.join(ROOT, "mobile/ios/Share/Preprocess.js"), encoding="utf-8").read()
    assert "NSExtensionJavaScriptPreprocessingFile: Preprocess" in yml
    assert "NSExtensionJavaScriptPreprocessingResultsKey" in sv and "UTType.propertyList" in sv and 'keep.page?["jsonld"] = nil' in sv
    assert '"page_" + k' in sh and "var page: [String: String]? = nil" in sh
    assert "var ExtensionPreprocessingJS = new KGPreprocess()" in js and "completionFunction" in js
    for k in ("price", "currency", "title", "image", "jsonld"):
        assert f"out.{k}" in js and f"page_{k}" in PH.KEYS


def _browser():
    try:
        from playwright.sync_api import sync_playwright
    except Exception:                                              # noqa: BLE001
        return None
    exe = glob.glob("/opt/pw-browsers/chromium-*/chrome-linux*/chrome")
    return (sync_playwright, exe[0] if exe else None)


def test_preprocess_js_reads_price_on_real_amazon_pages():
    """실제 amazon.com 상품 화면(아이폰 사파리 UA · 미국 우편번호 배송지 · 12-05 오라클 수집 · 스크립트·스타일만 뺌) 6개 — 보통 상품 5개 값 5/5 · 대표 판매 없는 화면 1개는 빈칸.
    기대값은 그 화면의 「지금 내는 값」 칸을 사람이 읽은 값(expected.json)."""
    exp_path = os.path.join(FIX, "expected.json")
    if not os.path.exists(exp_path):
        pytest.skip("아마존 화면 픽스처 없음")
    b = _browser()
    if not b:
        if os.getenv("KGP_REQUIRE_BROWSER") == "1":
            pytest.fail("브라우저 필요(KGP_REQUIRE_BROWSER=1)")
        pytest.skip("playwright 없음")
    sync_playwright, exe = b
    exp = json.load(open(exp_path, encoding="utf-8"))
    js = open(os.path.join(ROOT, "mobile/ios/Share/Preprocess.js"), encoding="utf-8").read()
    got = {}
    with sync_playwright() as pw:
        br = pw.chromium.launch(**({"executable_path": exe} if exe else {}))
        ctx = br.new_context(viewport={"width": 390, "height": 844}, java_script_enabled=True)
        for asin in exp:
            html = gzip.open(os.path.join(FIX, f"{asin}.m.html.gz")).read().decode("utf-8", "ignore")
            p = ctx.new_page()
            def _serve(route, _html=html):                              # 그 상품 주소만 픽스처로 답하고 나머지 요청은 끊는다(바깥 통신 0)
                if route.request.url.startswith("https://www.amazon.com/dp/"):
                    route.fulfill(status=200, content_type="text/html", body=_html)
                else:
                    route.abort()
            p.route("**/*", lambda route: _serve(route))
            p.goto(f"https://www.amazon.com/dp/{asin}", wait_until="domcontentloaded")
            p.add_script_tag(content=js)
            got[asin] = p.evaluate("ExtensionPreprocessingJS.read(document)")
            p.close()
        br.close()
    assert sum(1 for w in exp.values() if w["price"]) >= 5
    for asin, want in exp.items():
        r = PH.resolve({k: got[asin].get(k, "") for k in ("price", "currency", "title", "image", "jsonld")}, f"https://www.amazon.com/dp/{asin}")
        assert r["price"] == want["price"], (asin, got[asin].get("price"), want)          # 빈칸 기대 = 대표 판매 없는 화면(지어내지 않음)
        if want["price"]:
            assert r["currency"] == "USD" and r["source"] == "page"
        assert r["title"] and r["image"].startswith("https://")


def test_page_sent_is_kept_on_the_row_even_when_price_blank(monkeypatch):
    """감독 12-06 아침 2: 값이 빈칸이어도 폰이 보낸 원문(Preprocess 결과)은 기록에 남는다 — JSON-LD 는 길이만."""
    from src.api import extension_api as E
    out = E._page_sent({"price": "", "currency": "", "title": "Some product", "image": "https://x.example/i.jpg", "jsonld": "x" * 500})
    assert out == {"price": "", "currency": "", "title": "Some product", "image": "https://x.example/i.jpg", "jsonld_len": 500}
    assert E._page_sent({"price": "$" + "9" * 200})["price"] == ("$" + "9" * 200)[:60]
