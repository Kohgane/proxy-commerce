"""영어 3단계 — 상품 수집(/seller/collect).

가드(`test_i18n_screen_guard.py`)는 씨앗 한 가지 상태로 화면과 이 화면이 부르는 JSON에 한글이 없는지만 잰다. 여기서는 그 밖의
상태(빈 계정 · 한국어 화면 · 다른 화면에서 부른 JSON)와 이 화면이 들인 규칙을 본다 —
사유 문장은 **화면에 낼 때** 옮긴다(만든 값 · 저장되는 값은 한국어 그대로) · 셀러가 지은 소싱처 이름과 가져온 상품 제목은
데이터라 옮기지 않고 `lang="ko" data-i18n-data`만 붙인다 · 모르는 문장은 지어내지 않고 `KO · `를 붙여 센다.
바깥으로 나가는 호출은 씨앗이 전부 막는다. 그린 응답과 템플릿 · 사전 파일만 읽는다.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from src.seller_console import i18n, i18n_screens
from tests import _i18n_guard as G
from tests import _i18n_seeds as seeds
from tests import _pw
from tests._i18n_seeds import SENTINEL
from tests.test_i18n_screen_guard import _client, check_english_screen

SRC = Path(__file__).resolve().parents[1] / "src"
EP, PATH = "seller_console.collect", "/seller/collect"
SHOP = "https://shop.example"
HANGUL = re.compile(r"[\u3131-\u318E\uAC00-\uD7A3]")
APIS = ("/seller/collect/preview", "/seller/collect/bulk", "/seller/collect/localize", "/seller/collect/save",
        "/seller/collect/upload", "/seller/collect/upload/job/<job_id>", "/seller/collect/<item_id>/state")


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    from src.order_webhook import app as flask_app
    flask_app.config["TESTING"] = True
    return flask_app


@pytest.fixture
def plan(app, monkeypatch):
    """씨앗 — 페이지 읽기 · 아마존 확인 · 저장소를 심은 값으로 바꾼다(바깥 호출 0)."""
    return seeds.SEEDS[EP](app, monkeypatch)


def _post(app, lang, path, body, referer=PATH, session=None):
    r = _client(app, lang, session=session).post(path, json=body, headers={"Referer": referer})
    return r, (r.get_json(silent=True) or {})



def test_screen_is_registered_english_with_a_seed():
    entry = i18n_screens.entry(EP)
    assert EP in i18n_screens.english_screens() and EP in seeds.SEEDS and not entry["no_data"]
    assert entry["catalogs"] == ("manual_collect", "mobile_home", "market_names") and not entry["scripts"]
    assert entry["apis"] == APIS
    # 이 화면은 kt()를 쓰지 않는다 — 문장은 서버가 그릴 때 옮기므로 브라우저 사전에 싣지 않는다
    assert "manual_collect" in i18n.SERVER_ONLY_CATALOGS
    tpl = (SRC / "seller_console/templates/manual_collect.html").read_text(encoding="utf-8")
    assert "kt(" not in tpl and "ktn(" not in tpl


def test_old_address_only_redirects(app):
    r = _client(app, "en").get("/seller/manual-collect")
    assert r.status_code in (301, 302, 308) and r.headers["Location"].endswith(PATH)


def test_empty_account_is_english(app):
    r = _client(app, "en").get(PATH)
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and check_english_screen(html, i18n_screens.entry(EP), []) == []
    assert '<h1 class="kgp-mtop-title" data-role="m-title">Collect products</h1>' in html
    assert '<h1 class="h4 mb-0 fw-bold">Collect overseas products in one step</h1>' in html
    # 소싱처 이름은 제 표기 그대로(고유명) — 나라 이름과 통화 글자는 옮긴 말 + 원래 글자
    # 메뉴의 「Collect products」는 옛 주소(/seller/manual-collect → 이 화면)로 간다 — 넘겨진 화면이 영어이므로 KO 표가 없다
    link = re.search(r'<a class="console-nav-link[^"]*" href="/seller/manual-collect".*?</a>', html, re.S).group(0)
    assert "Collect products" in link and "kgp-nav-ko" not in link
    for name in ("Taobao", "Tmall", "1688", "Temu", "AliExpress", "iHerb", "DHgate", "Qoo10", "Mercari", "Rakuten", "Amazon"):
        assert name in html, name
    assert "United States (.com)" in html and "Japan (.co.jp)" in html


def test_korean_screen_is_untouched(app, plan):
    html = _client(app, "ko", session=plan["session"]).get(PATH).get_data(as_text=True)
    assert "해외 상품, 한 번에 담기" in html and "타오바오" in html and "미국 (.com)" in html
    # 영어 화면에만 나가는 것 — 데이터 표식 · 표식을 붙이는 스크립트 — 은 한 바이트도 안 나간다
    assert "data-i18n-data" not in html and "String.fromCharCode" not in html
    assert re.search(r'class="mc-chip oneclick-market my-source-chip">', html), "내 소싱처 칩에 영어 화면용 속성이 붙었다"


def test_my_source_name_is_data_not_translated(app, plan):
    html = _client(app, "en", session=plan["session"]).get(PATH).get_data(as_text=True)
    assert check_english_screen(html, i18n_screens.entry(EP), plan["sentinels"]) == []
    chip = re.search(r'<a[^>]*my-source-chip"[^>]*>.*?</a>', html, re.S).group(0)
    assert 'lang="ko"' in chip and "data-i18n-data" in chip and SENTINEL in chip      # 셀러가 지은 이름 = 데이터
    assert "(my source, new window)" in chip
    # 가져온 상품 제목 · 소싱처가 준 글자는 브라우저에서 같은 표식을 단다(영어 화면에서만 도는 스크립트)
    assert "setAttribute('data-i18n-data', '')" in html and "'extractedCards', 'bulkResult'" in html


STATES = (
    # (상태, 주소, 보낸 값, 상태 코드, 영어 문장의 한 조각, 한국어 문장의 한 조각)
    ("empty", "preview", {}, 400, "A URL is required.", "URL이 필요합니다."),
    ("blocked", "preview", {"url": f"{SHOP}/blocked/1"}, 200, "Could not read product details from shop.example", "상품 정보를 읽지 못했어요"),
    ("unsupported", "preview", {"url": "https://www.temu.com/g-1.html"}, 200, "Our server cannot read the product page on Temu (www.temu.com)",
     "테무(www.temu.com)"),
    ("error", "preview", {"url": f"{SHOP}/boom/1"}, 500, "An error occurred while reading shop.example", "읽다가 오류가 났어요"),
    ("limit", "preview", {"url": f"{SHOP}/limit/1", "save": True}, 402, "this month", "이번 달"),
    ("bulk-empty", "bulk", {"urls": ""}, 400, "Enter the URLs to collect, one per line.", "한 줄에 하나씩"),
    ("localize-empty", "localize", {}, 400, "A product to localize is required.", "현지화할 상품이 필요합니다."),
    ("localize-no-locale", "localize", {"product": {"title": "x"}}, 400, "Choose a target language (locale).", "타깃 언어"),
    ("save-empty", "save", {}, 400, "There is nothing to save.", "저장할 데이터가 없습니다."),
    ("save-price", "save", {"title": "x", "price": "abc", "currency": "USD"}, 400, "The price must be a number.", "숫자 형식"),
    ("save-currency", "save", {"title": "x", "price": "12", "currency": ""}, 400, "The currency of the price is unknown", "통화를 모릅니다"),
    ("upload-empty", "upload", {}, 400, "Product data is required.", "상품"),
    ("upload-no-market", "upload", {"product": {"title": "x"}, "markets": []}, 400, "Choose the markets to upload to.", "마켓"),
)


@pytest.mark.parametrize("state,api,body,code,en_part,ko_part", STATES, ids=[s[0] for s in STATES])
def test_failure_states_read_in_english_and_korean_is_untouched(app, plan, state, api, body, code, en_part, ko_part):
    path = f"/seller/collect/{api}"
    r, en = _post(app, "en", path, body, session=plan["session"])
    assert r.status_code == code and en_part in en["error"] and not HANGUL.search(en["error"]), en
    r, ko = _post(app, "ko", path, body, session=plan["session"])
    assert r.status_code == code and ko_part in ko["error"], ko
    # 문장 말고는 한 글자도 다르지 않다 — 옮기는 자리는 화면에 낼 때 한 곳뿐이다
    assert {k: v for k, v in en.items() if k != "error"} == {k: v for k, v in ko.items() if k != "error"}


def test_json_follows_the_calling_screen_not_the_cookie_alone(app, plan):
    # 영어 쿠키라도 한국어로 남은 화면(수집 목록)에서 부르면 한국어 — 반쯤 옮긴 화면을 만들지 않는다
    _r, body = _post(app, "en", "/seller/collect/preview", {}, referer="/seller/collect/history", session=plan["session"])
    assert body["error"] == "URL이 필요합니다."
    _r, body = _post(app, "en", "/seller/collect/preview", {}, referer="https://elsewhere.example/seller/collect", session=plan["session"])
    assert body["error"] == "URL이 필요합니다."
    _r, body = _post(app, "en", "/seller/collect/preview", {}, session=plan["session"])
    assert body["error"] == "A URL is required."


def test_fetched_preview_keeps_scraped_values(app, plan):
    r, en = _post(app, "en", "/seller/collect/preview", {"url": f"{SHOP}/full/1"}, session=plan["session"])
    _r, ko = _post(app, "ko", "/seller/collect/preview", {"url": f"{SHOP}/full/1"}, session=plan["session"])
    assert r.status_code == 200 and en["ok"] and en == ko            # 제목 · 가격 · 통화 · 사진 주소 = 가져온 그대로
    assert en["draft"]["title"] == f"{SENTINEL} 1" and en["draft"]["price"] == "12.50" and en["draft"]["currency"] == "USD"


def test_share_draft_message_and_what_is_still_missing(app, plan):
    url = "https://item.taobao.com/item.htm?id=1"
    _r, en = _post(app, "en", "/seller/collect/preview", {"url": url}, session=plan["session"])
    _r, ko = _post(app, "ko", "/seller/collect/preview", {"url": url}, session=plan["session"])
    assert en["ok"] and en["kind"] == "share_draft" and en["uncollected"] == ko["uncollected"]
    assert en["message"].startswith("The title and product number were saved") and not HANGUL.search(en["message"])
    assert HANGUL.search(ko["message"])
    c = _client(app, "en", session=plan["session"])
    state = c.get("/seller/collect/c-1/state", headers={"Referer": PATH}).get_json()
    assert [m["label"] for m in state["missing"]][:2] == ["Price", "Gallery"]
    assert all(m["reason"] == "We could not confirm why it is missing" for m in state["missing"])
    ko_state = _client(app, "ko", session=plan["session"]).get("/seller/collect/c-1/state", headers={"Referer": PATH}).get_json()
    assert [m["label"] for m in ko_state["missing"]][:2] == ["가격", "갤러리"]


def test_bulk_rows_say_why_each_link_failed(app, plan):
    urls = [f"{SHOP}/full/1", f"{SHOP}/notitle/1", f"{SHOP}/blocked/1", f"{SHOP}/persist/1", "not a link",
            "https://www.amazon.com/dp/B000000000"]
    _r, en = _post(app, "en", "/seller/collect/bulk", {"urls": urls}, session=plan["session"])
    _r, ko = _post(app, "ko", "/seller/collect/bulk", {"urls": urls}, session=plan["session"])
    assert en["total"] == ko["total"] == 6 and en["success"] == ko["success"] == 2 and en["amazon"] == ko["amazon"]
    rows, ko_rows = en["results"], ko["results"]
    assert rows[0]["title"] == f"{SENTINEL} 1"                          # 가져온 제목 = 데이터
    assert rows[1]["title"] == "(No title)" and ko_rows[1]["title"] == "(제목 없음)"
    assert rows[2]["error"].startswith("Could not read product details from shop.example")
    assert rows[3]["error"] == "Could not save permanently (try again)"
    assert rows[5]["error"].startswith("This product does not exist (Amazon 404)") and rows[5]["not_found"]
    for row, ko_row in zip(rows, ko_rows):
        assert not HANGUL.search(row.get("error") or "") and row["ok"] == ko_row["ok"] and row["url"] == ko_row["url"]
    assert all(HANGUL.search(row["error"]) for row in ko_rows if not row["ok"])


def test_stored_values_stay_korean(app, plan, monkeypatch):
    """옮기는 것은 나가는 JSON뿐 — 저장소로 가는 제목은 영어 화면에서 불러도 한국어 원문이다."""
    from src.seller_console import collect_history_store as store
    from src.seller_console import views
    kept = {}
    monkeypatch.setattr(views, "_collect_real_draft", lambda url, **k: {"title": "", "images": ["https://img.example/a.jpg"],
                                                                        "price": "1", "currency": "USD"})
    monkeypatch.setattr(store, "append", lambda *a, **k: kept.update(k) or "c-9")
    _r, en = _post(app, "en", "/seller/collect/preview", {"url": f"{SHOP}/p/9", "save": True}, session=plan["session"])
    assert en["ok"] and en["id"] == "c-9" and kept["title"] == "(제목 없음)"


def test_unknown_text_is_marked_and_counted_not_invented(app, plan, monkeypatch):
    from src.api import extension_api
    odd = "소싱처가 돌려준 처음 보는 문장"
    monkeypatch.setattr(extension_api, "collect_one_url", lambda url, **k: {"url": url, "ok": False, "error": odd})
    before = sum(i18n.message_misses().values())
    _r, en = _post(app, "en", "/seller/collect/bulk", {"urls": [f"{SHOP}/odd/1"]}, session=plan["session"])
    assert en["results"][0]["error"] == i18n.KO_MARK + odd
    assert sum(i18n.message_misses().values()) == before + 1
    _r, ko = _post(app, "ko", "/seller/collect/bulk", {"urls": [f"{SHOP}/odd/1"]}, session=plan["session"])
    assert ko["results"][0]["error"] == odd


def test_names_inside_a_sentence_are_read_piece_by_piece(app):
    with app.test_request_context(PATH, headers={"Cookie": "kgp_lang=en"}):
        assert i18n.trl("아마존") == "Amazon" and i18n.trl("미국 (.com)") == "United States (.com)"
        said = i18n.trmsg("오류: 테무(www.temu.com)")
        assert said == "Error: Temu (www.temu.com)"
        # 낀 값의 조각 하나라도 모르면 그 값은 받은 그대로 둔다(「Temu(모르는말)」처럼 반쯤 옮기지 않는다) + 표식
        assert i18n.trmsg("오류: 테무(모르는말)") == i18n.KO_MARK + "Error: 테무(모르는말)"
    with app.test_request_context(PATH, headers={"Cookie": "kgp_lang=ko"}):
        assert i18n.trmsg("오류: 테무(www.temu.com)") == "오류: 테무(www.temu.com)"


def test_upload_job_lookup_reads_in_english(app, plan):
    c = _client(app, "en", session=plan["session"])
    r = c.get("/seller/collect/upload/job/no-such-job", headers={"Referer": PATH})
    assert r.status_code == 404 and r.get_json()["error"] == "Could not find the listing job — check the market status first."
    r = c.get("/seller/collect/no-such-row/state", headers={"Referer": PATH})
    assert r.status_code == 404 and r.get_json()["error"] == "Item not found."


# ── 검수에서 나온 결함(3단계) ────────────────────────────────────────────────
PRODUCT = {"title": "가방 Bag", "price": "12.5", "currency": "USD", "images": ["https://img.example/a.jpg"]}


@pytest.mark.parametrize("product,markets", [
    (PRODUCT, ["coupang"]),                                             # 환율이 오래됐다
    (dict(PRODUCT, price="0"), ["coupang", "smartstore", "elevenst", "shopify", "woocommerce"]),   # 판매가 0 · 수수료율 모름
    (dict(PRODUCT, price="12000", currency="KRW"), ["coupang", "smartstore"]),                     # 원가와 판매가를 못 가른다
], ids=["stale-rate", "price-zero", "cost-currency"])
def test_listing_prechecks_read_in_english_and_korean_is_untouched(app, plan, product, markets):
    """「저장하고 등록」이 등록 전 관문(가격 0 · 환율 · 수수료율 · 원가 통화)에 걸린 줄 — 사유도 힌트도 영어다(KO 표 없음)."""
    body = {"product": product, "markets": markets, "item_id": "c-1"}
    r, en = _post(app, "en", "/seller/collect/upload", body, session=plan["session"])
    _r, ko = _post(app, "ko", "/seller/collect/upload", body, session=plan["session"])
    rows, ko_rows = en["result"]["results"], ko["result"]["results"]
    assert r.status_code == 200 and rows and len(rows) == len(ko_rows)
    for row, ko_row in zip(rows, ko_rows):
        for key in ("message", "hint"):
            said = row.get(key) or ""
            assert not HANGUL.search(said) and i18n.KO_MARK not in said, f"{row['market']} {key}: {said}"
            assert bool(said) == bool(ko_row.get(key))
        assert row["success"] == ko_row["success"] and row.get("error_code") == ko_row.get("error_code")
    assert any(HANGUL.search(row.get("message") or "") for row in ko_rows)


def test_price_gate_sentences_have_english(app):
    """손해 관문이 만드는 사유 — 숫자 · 통화가 끼는 문장은 틀로 옮긴다(금액은 ₩12,000 꼴)."""
    said = {
        "판매가가 0보다 커야 해요": "The selling price must be greater than 0",
        "USD 환율이 오래됐거나 확인되지 않았어요. 최신 환율을 확인해 주세요.":
            "The USD exchange rate is out of date or could not be confirmed. Check the latest rate.",
        "JPY 최신 환율을 확인할 수 없어요.": "Could not confirm the latest JPY exchange rate.",
        "이 값으로 팔면 1,234원 손해라 보내지 않았어요. 15,000원부터 가능해요":
            "Not sent — at this price you would lose ₩1,234. It can be sent from ₩15,000.",
        "이 값으로 팔면 1원 미만의 손해라 보내지 않았어요.": "Not sent — at this price you would lose less than ₩1.",
        "남는 비율이 3.2%로 최소 10%보다 낮아요. 15,000원부터 가능해요":
            "The margin is 3.2%, below the minimum of 10%. It can be sent from ₩15,000.",
        "원가를 몰라 손해인지 확인할 수 없어요 — 매입가나 통화가 비어 있어요":
            "The cost is unknown, so we cannot tell whether this would sell at a loss — The purchase cost or its currency is empty",
        "판매가를 정하지 못해 등록하지 않았습니다 — USD 환율을 구하지 못했습니다: TimeoutError":
            "Not listed because the selling price could not be set — Could not get the USD exchange rate: TimeoutError",
        "국내 배송비 값이 올바르지 않아 원가를 확인할 수 없어요.": "The domestic shipping value is not valid, so the cost cannot be confirmed.",
    }
    with app.test_request_context(PATH, headers={"Cookie": "kgp_lang=en"}):
        for ko, en in said.items():
            assert i18n.trmsg(ko) == en
    with app.test_request_context(PATH, headers={"Cookie": "kgp_lang=ko"}):
        assert all(i18n.trmsg(ko) == ko for ko in said)


def test_risk_gate_line_names_each_item_in_english(app):
    """위험 검사가 등록을 막은 한 줄 — 정해진 항목 이름은 줄마다 옮긴다. 걸린 낱말 · 오너 규칙표의 분류는 데이터라 남고, 그 줄엔 KO 표가 붙는다."""
    lead = "Resolve the flagged risk items before listing — "
    with app.test_request_context(PATH, headers={"Cookie": "kgp_lang=en"}):
        assert i18n.trmsg("위험 항목을 먼저 정해 주세요 — 전압/플러그 불일치 · 치수 확인 필요") == lead + "Voltage/plug mismatch · Dimensions need checking"
        assert (i18n.trmsg("위험 항목을 먼저 정해 주세요 — 위험(차단) — 레플리카 의심: Nike, Adidas · 이미지 검사 대기 3장 · 약 2분")
                == lead + "Risk (blocked) — Suspected replica: Nike, Adidas · Image check pending — 3 left · about 2 min")
        assert i18n.trmsg("위험 항목을 먼저 정해 주세요 — 등록 보류: 직접 보류") == lead + "Listing on hold: held by you"
        mixed = i18n.trmsg("위험 항목을 먼저 정해 주세요 — 위험(보류) — 상표/의류: 나이키 · 등록 보류: 직접 보류")
        assert mixed == i18n.KO_MARK + lead + "Risk (on hold) — 상표/의류: 나이키 · Listing on hold: held by you"
        # 「 · 」로 이은 이름 목록(마켓 · 상품번호)은 예전 그대로 조각마다 읽는다
        assert i18n.trmsg("이미 등록된 마켓이 있어요 — 다시 올리면 같은 상품이 하나 더 생겨요: 쿠팡 123 · 11번가 9").endswith(": Coupang 123 · 11st 9")


def test_screen_names_follow_the_menu(app):
    """사유 문장이 가리키는 화면 · 버튼 이름은 영어 메뉴(glossary)와 같은 말이다 — 「Link diagnostics」 · 「Add source」."""
    glossary = i18n.catalog("glossary")
    cat = i18n.catalog("manual_collect")
    diag = [i18n._en_of(v) for k, v in cat.items() if "「링크 진단」" in k]
    assert len(diag) == 4 and all(f"‘{glossary['링크 진단']}’" in en for en in diag)
    assert i18n._en_of(cat["소싱처 추가"]) == glossary["소싱처 등록"] == "Add source"
    values = " ".join(str(i18n._en_of(v)) for name in ("manual_collect", "collect_receiver", "collect_quick_result", "extension_install")
                      for v in i18n.catalog(name).values())
    assert "upplier" not in values and "Link check" not in values


def test_amazon_country_memory_is_one_value_in_both_languages(app, plan):
    """아마존 나라 기억의 저장 값(`data-country-name`)은 두 언어가 같다 — 영어 화면이 지우지도, 영어 이름으로 바꿔 적지도 않는다."""
    en = _client(app, "en", session=plan["session"]).get(PATH).get_data(as_text=True)
    ko = _client(app, "ko", session=plan["session"]).get(PATH).get_data(as_text=True)
    pat = re.compile(r'data-amazon-country data-country-name="([^"]*)">\s*<span>([^<]*)</span>')
    en_rows, ko_rows = pat.findall(en), pat.findall(ko)
    assert len(en_rows) >= 3 and [k for k, _ in en_rows] == [k for k, _ in ko_rows]
    assert all(k == shown for k, shown in ko_rows)                                  # 한국어 화면: 저장 값 = 보이는 이름
    assert all((HANGUL.search(k) or k == shown) and not HANGUL.search(shown) for k, shown in en_rows)
    assert "removeItem('kgp_amazon_country')" not in en and "amazonLabel" in en and "amazonLabel" not in ko
    assert check_english_screen(en, i18n_screens.entry(EP), plan["sentinels"]) == []


def _serve(app, session, lang):
    from urllib.parse import urlsplit

    def handler(route):
        url = urlsplit(route.request.url)
        if url.netloc != "localhost" or "/fav/" in url.path:                 # 칩 아이콘은 재지 않는다(그 주소의 횟수 제한을 다른 테스트 몫으로 남긴다)
            return route.abort()
        kw = {}
        if route.request.method == "POST":
            kw = {"data": route.request.post_data or "", "content_type": route.request.headers.get("content-type", "")}
        r = _client(app, lang["v"], session=session).open(
            url.path + ("?" + url.query if url.query else ""), method=route.request.method,
            headers={"Referer": route.request.headers.get("referer", "")}, **kw)
        route.fulfill(status=r.status_code, headers={"Content-Type": r.headers.get("Content-Type", "text/html")}, body=r.get_data())
    return handler


@pytest.mark.skipif(not _pw.chromium_hits(), reason="크로미움 없음 — 정직하게 skip")
@pytest.mark.parametrize("width", [320, 390, 768, 1024, 1440])
def test_bulk_rows_keep_the_whole_reason_in_the_browser(app, plan, width):
    """「한꺼번에 가져오기」 실패 줄 — 영어 사유가 140자를 넘어도 「무엇을 하라」까지 그대로 보인다(한국어 화면과 같은 뜻).

    같은 브라우저에서 언어를 오가도 아마존 나라 기억은 한 값이다. 긴 영어 메뉴 이름은 잘리지 않고 접힌다."""
    from playwright.sync_api import sync_playwright
    label = "() => [localStorage.getItem('kgp_amazon_country'), document.querySelector('[data-amazon-label]').textContent.trim()]"
    pick = ("(i) => { const a = document.querySelectorAll('[data-amazon-country]')[i];"
            " a.addEventListener('click', e => e.preventDefault()); a.click(); }")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(**_pw.launch_opts())
        try:
            page = browser.new_page(viewport={"width": width, "height": 800})
            page.set_default_timeout(15000)
            errors, lang = [], {"v": "ko"}
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.route("**/*", _serve(app, plan["session"], lang))
            rows = {}

            def open_in(code):
                lang["v"] = code                                                # 서버가 보는 쿠키와 브라우저가 보는 쿠키를 같이 바꾼다
                page.context.add_cookies([{"name": "kgp_lang", "value": code, "url": "http://localhost"}])
                page.goto(f"http://localhost{PATH}", wait_until="domcontentloaded")

            for code in ("ko", "en"):
                open_in(code)
                page.evaluate("() => { document.querySelector('#bulkUrls').closest('details').open = true; }")
                page.fill("#bulkUrls", f"{SHOP}/blocked/1\nhttps://www.temu.com/g-1.html")
                page.click("#bulkCollectBtn")
                page.wait_for_selector("#bulkResult li")
                rows[code] = page.evaluate("() => [...document.querySelectorAll('#bulkResult li')].map(e => e.innerText.trim())")
            assert rows["ko"][0].endswith("제목·가격·이미지를 직접 넣거나 PC 고가수집기로 담아 주세요.")
            assert rows["en"][0].endswith("Enter the title, price and images yourself, or collect it with Goga Collector on your PC.")
            assert rows["en"][1].endswith("open that page in Chrome on your PC and collect it with Goga Collector.")
            assert not any("Something went wrong" in row or HANGUL.search(row) for row in rows["en"])
            fit = page.evaluate("""() => { const box = document.getElementById('bulkResult').getBoundingClientRect();
                return [document.documentElement.scrollWidth - window.innerWidth, box.right - window.innerWidth,
                        [...document.querySelectorAll('#sidebarDrawer .console-nav-link > span:not(.pc-badge)')]
                          .filter(s => s.getClientRects().length && s.scrollWidth > s.clientWidth + 1).map(s => s.textContent.trim())]; }""")
            assert fit[0] <= 0 and fit[1] <= 0 and fit[2] == [], f"{width}: {fit}"

            # 아마존 나라 기억 — 한국어 화면에서 고른 값을 영어 화면이 영어 이름으로 보이고, 저장 값은 그대로다
            open_in("ko")
            page.evaluate(pick, 1)
            saved = page.evaluate(label)[0]
            assert HANGUL.search(saved)
            open_in("en")
            en_saved, en_label = page.evaluate(label)
            assert en_saved == saved and en_label.startswith("Amazon · ") and not HANGUL.search(en_label)
            page.evaluate(pick, 2)
            picked = page.evaluate(label)[0]
            assert HANGUL.search(picked) and picked != saved                        # 영어 화면에서 골라도 같은 값(한국어 이름)으로 적는다
            open_in("ko")
            assert page.evaluate(label) == [picked, "아마존 · " + picked]
            assert errors == []
        finally:
            browser.close()
