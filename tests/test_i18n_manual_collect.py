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
    assert "(my supplier, new window)" in chip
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
    assert all(m["reason"].startswith("Reason unknown") for m in state["missing"])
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
    assert rows[3]["error"] == "Could not save it for good (try again)"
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
