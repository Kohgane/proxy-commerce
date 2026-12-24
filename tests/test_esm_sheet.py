"""지마켓 · 옥션(ESM PLUS) — 승인 전에 정직하게 쓸 수 있는 길: 심사 중 카드 · 등록 시트 · 「직접 올렸어요」.

- 점검 규칙마다 통과 · 고쳐야 함 · 확인 필요(모름) 세 갈래를 표로 잰다. 모르는 값은 통과가 아니다.
- 시트는 늘 「아직 올라가지 않았습니다」라고 말하고, 수수료율을 모르면 판매가 줄에 그 말을 붙이며 자동 판단을 보류한다.
- 카드에는 「연결됨」 배지도 키 칸도 없다. 받는 칸은 비밀이 아닌 ID뿐이다.
- 「직접 올렸어요」가 지마켓에서 돈다(준비 → 시트 → 상품번호 적기). 판매중 · 연결 수에 들어가지 않는다.

화면을 실제로 그려서 본다. 밖으로 나가는 호출은 전부 막고 돈다. 등록 시트를 여는 길은 나가려는 시도조차 0이어야 한다.
소스 파일을 글자로 읽지 않는다.
"""
from __future__ import annotations

import re
import socket

import pytest

from src.markets import esm_sheet as ES
from src.markets import registry
from src.seller_console import i18n_screens
from tests.test_i18n_screen_guard import _client, check_english_screen

SELLER = "esm-seller-1"
TITLE = "지마켓 시트 시험 상품 가나다"
DETAIL = "튼튼한 캔버스 원단으로 만든 가방이에요."
ONE = "seller_console.markets_connect_one"
FEE_ENVS = ("MARKET_COMMISSION_PCT_GMARKET", "MARKET_COMMISSION_PCT_AUCTION")


@pytest.fixture(autouse=True)
def no_net(monkeypatch):
    tried = []

    def _blocked(*a, **_k):
        tried.append(a)
        raise OSError("network blocked in test")
    monkeypatch.setattr(socket.socket, "connect", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)

    def _no_dns(host, *_a, **_k):
        tried.append(host)
        raise socket.gaierror(f"dns blocked in test: {host}")
    monkeypatch.setattr(socket, "getaddrinfo", _no_dns)
    monkeypatch.setenv("FX_DISABLE_NETWORK", "1")
    monkeypatch.setenv("FX_USDKRW", "1350")
    monkeypatch.setenv("FX_JPYKRW", "9")
    monkeypatch.setenv("ADAPTER_DRY_RUN", "1")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_DB_URL", raising=False)
    for name in FEE_ENVS:
        monkeypatch.delenv(name, raising=False)
    return tried                                                              # 막힌 시도 기록 — 시트 길은 0이어야 한다


@pytest.fixture
def fee(monkeypatch):
    for name in FEE_ENVS:
        monkeypatch.setenv(name, "10")


@pytest.fixture
def store(monkeypatch):
    from src.seller_console import collect_history_store as s
    monkeypatch.setattr(s, "_in_memory", [])
    return s


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    from src.order_webhook import app as flask_app
    flask_app.config["TESTING"] = True
    return flask_app


def _seller(app, lang="ko", who=SELLER):
    return _client(app, lang, session={"user_id": who, "user_email": f"{who}@example.test", "user_role": "seller"})


def _item(store, title=TITLE, seller=SELLER, description=DETAIL):
    return store.append(source="test", url="https://shop.example/p/1", title=title, image="https://img.example/a.jpg",
                        price="19.9", currency="USD", seller_id=seller,
                        extra={"images": ["https://img.example/a.jpg"], "price": "19.9", "currency": "USD",
                               "description_ko": description})


def _main(html):
    return html[html.index("<main"):html.index("</main>")] if "<main" in html else html


def _row(main, key):
    part = main[main.index(f'data-sheet-row="{key}"'):]
    return part[:part.index("</li>")]


def _resolves(app, path, method):
    try:
        app.url_map.bind("localhost").match(path, method=method)
        return True
    except Exception:
        return False


# ── 점검 규칙 표: 통과 · 고쳐야 함 · 확인 필요 ───────────────────────────────────────────────────────
@pytest.mark.parametrize("value, status", [
    (10, ES.PASS), (41240, ES.PASS), ("41,240", ES.PASS), (999_999_990, ES.PASS),
    (0, ES.FAIL), (5, ES.FAIL), (-10, ES.FAIL),                    # 10원 미만
    (12345, ES.FAIL), (15, ES.FAIL),                               # 10원 단위 아님
    (1_000_000_000, ES.FAIL), (2_000_000_000, ES.FAIL),            # 10억 원 **미만**이어야 한다
    (100.5, ES.FAIL), ("만원", ES.FAIL),
    (None, ES.UNKNOWN), ("", ES.UNKNOWN), ("  ", ES.UNKNOWN),
])
def test_price_rule(value, status):
    got = ES.check_price(value)
    assert got["rule"] == "price" and got["status"] == status, (value, got)
    assert got["word"] == ES.STATUS_WORDS[status] and got["text"].strip()
    if status == ES.UNKNOWN:
        assert got["text"].startswith("확인 필요")


@pytest.mark.parametrize("value, status", [
    (1, ES.PASS), (50, ES.PASS), (99_999, ES.PASS), ("1,000", ES.PASS),
    (0, ES.FAIL), ("0", ES.FAIL), (-1, ES.FAIL), (100_000, ES.FAIL), (1.5, ES.FAIL), ("많음", ES.FAIL),
    (None, ES.UNKNOWN), ("", ES.UNKNOWN),
])
def test_stock_rule(value, status):
    got = ES.check_stock(value)
    assert got["rule"] == "stock" and got["status"] == status, (value, got)
    if value in (0, "0"):
        assert "0은 넣을 수 없어요" in got["text"]
    if status == ES.UNKNOWN:
        assert got["text"].startswith("확인 필요") and "통과" not in got["text"]


URL = "https://img.example/a.jpg"


@pytest.mark.parametrize("url, meta, status", [
    (URL, {"width": 600, "height": 600, "bytes": 2_000_000}, ES.PASS),
    (URL, {"width": 1200, "height": 900, "bytes": 150_000}, ES.PASS),
    (URL, {"width": 599, "height": 800, "bytes": 1000}, ES.FAIL),          # 한 변이 600 미만
    (URL, {"width": 800, "height": 500}, ES.FAIL),                         # 용량을 몰라도 작은 건 작다
    (URL, {"width": 800, "height": 800, "bytes": 2_000_001}, ES.FAIL),     # 2MB 초과
    (URL, {"bytes": 5_000_000}, ES.FAIL),                                  # 크기를 몰라도 큰 건 크다
    ("", {"width": 800, "height": 800, "bytes": 1000}, ES.FAIL),           # 이미지가 없다
    (URL, None, ES.UNKNOWN), (URL, {}, ES.UNKNOWN),                        # 아무것도 모른다
    (URL, {"width": 800, "height": 800}, ES.UNKNOWN),                      # 용량을 모른다 — 통과라고 하지 않는다
    (URL, {"bytes": 1000}, ES.UNKNOWN),                                    # 크기를 모른다
    (URL, {"width": 800, "bytes": 1000}, ES.UNKNOWN),                      # 한 변만 안다
    (URL, {"width": "x", "height": 0, "bytes": -1}, ES.UNKNOWN),           # 못 읽는 값은 모르는 값이다
])
def test_main_image_rule(url, meta, status):
    got = ES.check_main_image(url, meta)
    assert got["rule"] == "main_image" and got["status"] == status, (meta, got)
    if status == ES.UNKNOWN:
        assert got["text"].startswith("확인 필요")


@pytest.mark.parametrize("html, status, found", [
    ("<p>튼튼한 가방</p><img src='https://img.example/a.jpg'>", ES.PASS, []),
    ("그냥 글자만 있는 설명", ES.PASS, []),
    ("<p>a</p><iframe src='https://v.example/1'></iframe>", ES.FAIL, ["iframe"]),
    ("<P>a</P>< IFRAME src=x>", ES.FAIL, ["iframe"]),
    ("<script>alert(1)</script>", ES.FAIL, ["script"]),
    ("<img style='MAX-WIDTH:100%' src='a.jpg'>", ES.FAIL, ["max-width"]),
    ("<iframe></iframe><script></script><div style='max-width:1px'>", ES.FAIL, ["iframe", "script", "max-width"]),
    ("", ES.UNKNOWN, []), ("   ", ES.UNKNOWN, []), (None, ES.UNKNOWN, []),
])
def test_detail_html_rule(html, status, found):
    got = ES.check_detail_html(html)
    assert got["rule"] == "detail_html" and got["status"] == status, (html, got)
    assert ES.banned_in_html(html) == found
    if found:
        assert got["params"]["found"] == " · ".join(found)


def test_rounding_never_lowers_the_price():
    for raw in (10, 11, 19, 41237, 41240, 999_999_981):
        up = ES.ceil_to_unit(raw)
        assert up >= raw and up % ES.PRICE_UNIT == 0 and up - raw < ES.PRICE_UNIT


# ── 시트 ──────────────────────────────────────────────────────────────────────────────────────────
def _product(**more):
    base = {"title": TITLE, "thumbnail": URL, "images": [URL], "description": DETAIL}
    base.update(more)
    return base


def test_sheet_is_always_marked_not_uploaded():
    for market in ES.MARKETS:
        for fee_known in (True, False):
            sheet = ES.build(_product(stock=5, main_image_meta={"width": 800, "height": 800, "bytes": 1000}), market,
                             price_krw=41240, fee_known=fee_known)
            assert sheet["not_uploaded"] is True and sheet["banner"] == ES.NOT_UPLOADED
            assert sheet["manual_url"] == "https://www.esmplus.com" and sheet["market"] == market
    assert ES.NOT_UPLOADED == "아직 올라가지 않았습니다 — ESM PLUS에서 직접 등록"
    with pytest.raises(KeyError):
        ES.build(_product(), "coupang", price_krw=41240, fee_known=True)


def test_unknown_fee_holds_the_sheet_and_warns_on_the_price():
    full = _product(stock=5, main_image_meta={"width": 800, "height": 800, "bytes": 1000})
    known = ES.build(full, "gmarket", price_krw=41240, fee_known=True)
    assert known["ready"] is True and known["hold"] == "" and known["fee_warning"] == ""
    assert known["counts"] == {ES.PASS: 4, ES.FAIL: 0, ES.UNKNOWN: 0}
    assert "warning" not in next(r for r in known["rows"] if r["key"] == "price")

    held = ES.build(full, "gmarket", price_krw=41240, fee_known=False)          # 값이 다 맞아도 수수료율을 모르면 보류
    assert held["ready"] is False and held["hold"] == "fee_unknown"
    assert held["fee_warning"] == ES.FEE_WARNING == "수수료율 미정 — 판매가를 확정하기 전에 수수료를 확인하세요"
    assert next(r for r in held["rows"] if r["key"] == "price")["warning"] == ES.FEE_WARNING

    nothing = ES.build(full, "auction", price_krw=None, fee_known=False)        # 판매가를 지어내지 않는다
    price = next(r for r in nothing["rows"] if r["key"] == "price")
    assert price["value"] == "" and price["amount"] is None and price["check"]["status"] == ES.UNKNOWN
    assert price["warning"] == ES.FEE_WARNING and nothing["ready"] is False


def test_sheet_checks_only_what_the_product_carries():
    sheet = ES.build(_product(), "gmarket", price_krw=41237, fee_known=True)    # 재고 · 이미지 크기가 자료에 없다
    by = {r["key"]: r for r in sheet["rows"]}
    assert by["price"]["value"] == "41240" and by["price"]["check"]["status"] == ES.PASS
    assert by["price"]["notes"] and by["price"]["notes"][0]["params"] == {"raw": "41,237"}
    assert by["stock"]["value"] == "" and by["stock"]["check"]["status"] == ES.UNKNOWN
    assert by["main_image"]["value"] == URL and by["main_image"]["check"]["status"] == ES.UNKNOWN
    assert by["detail_html"]["check"]["status"] == ES.PASS and by["title"]["check"] is None
    assert sheet["counts"] == {ES.PASS: 2, ES.FAIL: 0, ES.UNKNOWN: 2}
    assert sheet["ready"] is False                                             # 모르는 값이 있으면 「그대로 넣어도 됨」이 아니다

    bad = ES.build(_product(title="", stock=0, description="<iframe src=x></iframe>", thumbnail="", images=[]),
                   "gmarket", price_krw=41240, fee_known=True)
    assert {r["key"]: (r["check"] or {}).get("status") for r in bad["rows"]} == {
        "title": ES.FAIL, "price": ES.PASS, "stock": ES.FAIL, "main_image": ES.FAIL, "detail_html": ES.FAIL}
    assert bad["ready"] is False

    assert ES.build(_product(image_meta={URL: {"width": 700, "height": 700, "bytes": 9}}), "gmarket",
                    price_krw=100, fee_known=True)["rows"][3]["check"]["status"] == ES.PASS


# ── 등록부 · 수수료 ───────────────────────────────────────────────────────────────────────────────
def test_registry_entries_are_review_and_ask_for_no_secret(monkeypatch):
    from src import price
    from src.seller_console import market_credentials as mc
    from src.seller_console import upload_dispatcher as UD
    for mid, label in (("gmarket", "지마켓"), ("auction", "옥션")):
        m = registry.get(mid)
        assert m.label == label and m.state == registry.STATE_REVIEW and m.hand_only and not m.capabilities
        assert m.manual_url == "https://www.esmplus.com" and "ESM" in m.why and "심사" not in m.why and "기다리" not in m.state_line + m.why
        assert UD.hand_market(mid) is m and mid not in UD.SUPPORTED_MARKETS
        assert mid not in mc.MARKET_CRED_FIELDS and mid not in mc.SUPPORTED_MARKETS
        assert mid in ES.MARKETS
        pct, why = price.commission_pct(mid)                                    # 수수료율을 적어 두지 않았다 — 보류
        assert pct is None and why
    assert [n for n, _l in registry.get("gmarket").public_fields] == ["ESM_MASTER_ID", "GMARKET_SELLER_ID"]
    assert [n for n, _l in registry.get("auction").public_fields] == ["AUCTION_SELLER_ID"]
    for prefix in ("GMARKET_", "AUCTION_", "ESM_"):                             # 서버 값이 남의 셀러에게 보이지 않게 가린다
        assert prefix in registry.env_prefixes()
    for other in ("COUPANG", "SMARTSTORE", "ELEVENST", "SHOPIFY", "WOOCOMMERCE"):   # 다른 마켓 요율이 있어도 빌리지 않는다
        monkeypatch.setenv(f"MARKET_COMMISSION_PCT_{other}", "3")
    r = UD.UploadDispatcher().dispatch({"title": TITLE, "price": 19.9, "currency": "USD", "images": [URL],
                                        "url": "https://shop.example/p/1"}, ["gmarket"]).results[0]
    assert r.error_code == "commission_unknown" and r.success is False and r.prepared is False


# ── 화면 ──────────────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("path", ["/seller/markets", "/seller/markets/connect"])
def test_review_card_has_no_connected_badge(app, store, path):
    from src.seller_console import market_credentials as mc
    html = _seller(app).get(path).get_data(as_text=True)
    card = html[html.index('data-role="hand-markets"'):]
    card = card[:card.index("</section>")]
    for mid, label in (("gmarket", "지마켓"), ("auction", "옥션")):
        row = card[card.index(f'data-hand-market="{mid}"'):]
        row = row[:row.index("</li>")]
        assert label in row and "자동 등록 불가" in row and "ESM Trading API 이용 승인이 아직 없어요" in row
        assert f'href="/seller/markets/connect/{mid}"' in row
    assert "연결됨" not in card and "pc-badge-on" not in card and "<input" not in card
    rest = html.replace(card, "")
    for mid in ("gmarket", "auction"):
        assert f'data-market-card="{mid}"' not in rest and f'data-market="{mid}"' not in rest
        assert mid not in {s["market"] for s in mc.all_status(SELLER)}


def test_market_page_asks_only_for_ids_and_links_only_to_esm_plus(app, store):
    c = _seller(app)
    for mid, names in (("gmarket", ["ESM_MASTER_ID", "GMARKET_SELLER_ID"]), ("auction", ["AUCTION_SELLER_ID"])):
        r = c.get(f"/seller/markets/connect/{mid}")
        assert r.status_code == 200
        main = _main(r.get_data(as_text=True))
        form = main[main.index('data-role="hand-fields"'):]
        form = form[:form.index("</form>")]
        assert re.findall(r'<input\b[^>]*\bname="([^"]+)"', form) == names
        assert 'type="password"' not in main and 'type="file"' not in main
        assert "연결됨" not in main and "연결 확인" not in main and "pc-badge-on" not in main
        assert "기다리는 중" not in main and "ESM Trading API 이용 승인이 아직 없어요" in main
        assert 'data-role="hand-fee-unknown"' in main                          # 수수료율을 모른다고 말한다
        assert re.findall(r'href="(https?://[^"]+)"', main) == ["https://www.esmplus.com"]
        assert "btn-cta" not in main


def test_new_seller_reaches_the_sheet_without_a_fee_rate(app, store, no_net):
    """수수료율이 없는 지금, 갓 가입한 셀러가 카드 → 마켓 화면 → 등록 시트까지 실제로 간다. 준비는 보류 그대로다."""
    from src.seller_console import my_listings as ML
    item_id = _item(store)
    c = _seller(app)
    page = _main(c.get("/seller/markets/connect/gmarket").get_data(as_text=True))
    form = page[page.index('data-role="hand-prepare"'):]
    form = form[:form.index("</form>")]
    assert f'<option value="{item_id}"' in form
    # 손해 관문은 그대로 보류 — 누를 수 없는 「준비하기」를 그리지 않고, 수수료율은 운영자가 정한다고 말한다
    assert "준비하기</button>" not in form and " disabled" not in page
    assert "운영자가 이 마켓의 판매수수료율을 아직 정하지 않았어요" in page and 'data-role="hand-steps"' not in page
    assert 'data-role="hand-listed-form"' not in page
    opener = form[form.rindex("<button", 0, form.index('data-role="hand-sheet-open"')):form.index("등록 시트 보기</button>")]
    assert 'formaction="/seller/markets/hand/gmarket/sheet"' in opener
    assert 'formmethod="get"' in opener and "disabled" not in opener
    assert _resolves(app, "/seller/markets/hand/gmarket/sheet", "GET")

    before = list(no_net)
    r = c.get(f"/seller/markets/hand/gmarket/sheet?item_id={item_id}")
    assert r.status_code == 200
    assert no_net == before, f"시트가 밖으로 나가려 했다: {no_net[len(before):]}"
    main = _main(r.get_data(as_text=True))
    assert 'data-role="hand-sheet"' in main and 'data-ready="0"' in main and 'data-hold="fee_unknown"' in main
    assert ES.NOT_UPLOADED in main[main.index('data-role="sheet-not-uploaded"'):][:400]
    assert ES.FEE_WARNING in main[main.index('data-role="sheet-fee-unknown"'):][:400]
    price = _row(main, "price")
    assert ES.FEE_WARNING in price and 'data-check="unknown"' in price and 'data-role="sheet-empty"' in price
    assert "data-copy-from" not in price and "원</p>" not in price             # 판매가를 지어내지 않는다
    assert TITLE in _row(main, "title") and 'data-copy-from="hsValue-title"' in _row(main, "title")
    assert 'data-check="unknown"' in _row(main, "stock") and 'data-check="unknown"' in _row(main, "main_image")
    assert "https://img.example/a.jpg" in _row(main, "main_image")
    assert DETAIL in _row(main, "detail_html") and 'data-check="pass"' in _row(main, "detail_html")
    assert "수수료율을 몰라 자동 판단은 보류예요." in main
    assert "연결됨" not in main and "등록 완료" not in main and "판매중" not in main and "btn-cta" not in main
    assert "<form" not in main                                                 # 읽기 전용 — 보내는 것이 없다
    # 버튼은 전부 복사 버튼이고 복사할 값이 있다 · 링크는 실제 주소로 간다 · 밖으로 나가는 링크는 ESM PLUS뿐
    buttons = re.findall(r"<button\b[^>]*>", main)
    assert buttons and all("data-copy-from=" in b and 'type="button"' in b for b in buttons)
    for target in re.findall(r'data-copy-from="([^"]+)"', main):
        assert f'id="{target}"' in main and f'data-copy-note="{target}"' in main
    assert re.findall(r'href="(https?://[^"]+)"', main) == ["https://www.esmplus.com"]
    for h in re.findall(r'<a\b[^>]*\bhref="(/[^"]*)"', main):
        assert _resolves(app, h.split("?")[0], "GET"), h
    assert ML.hand_rows({SELLER}, "gmarket") == {"prepared": [], "listed": []}  # 시트를 열어도 아무것도 적히지 않는다
    assert c.post("/seller/markets/hand/gmarket/prepare", data={"item_id": item_id}).status_code == 409


def test_sheet_never_shows_script_from_the_product_as_markup(app, store):
    item_id = _item(store, description='<p>좋은 가방</p><script>alert("x")</script><iframe src="https://v.example/1"></iframe>')
    main = _main(_seller(app).get(f"/seller/markets/hand/gmarket/sheet?item_id={item_id}").get_data(as_text=True))
    detail = _row(main, "detail_html")
    assert 'data-check="fail"' in detail and "iframe · script" in detail
    assert "<script" not in detail and "<iframe" not in detail and "&lt;script&gt;" in detail


def test_sheet_is_only_for_the_owner_of_the_item_and_only_for_sheet_markets(app, store):
    other = _item(store, title="남의 상품", seller="someone-else")
    c = _seller(app)
    r = c.get(f"/seller/markets/hand/gmarket/sheet?item_id={other}")
    assert r.status_code == 404 and "남의 상품" not in r.get_data(as_text=True)
    assert c.get("/seller/markets/hand/gmarket/sheet").status_code == 404
    assert c.get("/seller/markets/hand/coupang/sheet?item_id=x").status_code == 302
    assert c.get("/seller/markets/hand/no-such/sheet?item_id=x").status_code == 302


def test_prepare_sheet_then_listed_by_hand_on_gmarket(app, fee, store, no_net):
    from src.seller_console import market_credentials as mc
    from src.seller_console import my_listings as ML
    item_id = _item(store)
    c = _seller(app)
    ids = {SELLER, f"{SELLER}@example.test"}
    done = c.post("/seller/markets/hand/gmarket/prepare", data={"item_id": item_id})
    assert done.status_code == 200
    page = _main(done.get_data(as_text=True))
    assert "준비됨 · 아직 등록 안 됨" in page and "아직 마켓에 등록된 것은 아니에요" in page
    assert f'href="/seller/markets/hand/gmarket/sheet?item_id={item_id}"' in page
    prepared = ML.hand_rows(ids, "gmarket")["prepared"]
    assert len(prepared) == 1 and prepared[0]["price"] > 0
    assert ML.load(ids, shared=False, sheet=False) == []                      # 준비는 등록이 아니다

    before = list(no_net)
    main = _main(c.get(f"/seller/markets/hand/gmarket/sheet?item_id={item_id}").get_data(as_text=True))
    assert no_net == before, f"시트가 밖으로 나가려 했다: {no_net[len(before):]}"
    assert ES.NOT_UPLOADED in main and 'data-role="sheet-fee-unknown"' not in main and ES.FEE_WARNING not in main
    assert 'data-hold=""' in main and 'data-ready="0"' in main                # 재고 · 이미지 크기는 여전히 확인 필요
    price = _row(main, "price")
    shown = int(re.search(r'id="hsValue-price"[^>]*>(\d+)</pre>', price).group(1))
    assert shown == ES.ceil_to_unit(prepared[0]["price"]) and shown >= prepared[0]["price"]
    assert 'data-check="pass"' in price and 'data-copy-from="hsValue-price"' in price
    assert prepared[0]["at_kst"] and prepared[0]["at_kst"] in price           # 언제 준비한 값인지 판매가 줄에 적는다
    assert 'data-role="sheet-by-hand"' in main                                # 재고 · 이미지는 여기서 점검하지 못했다고 말한다
    assert ">아직 등록 안 됨<" in main and "직접 올렸어요" in main

    ok = c.post("/seller/markets/hand/gmarket/listed", data={"item_id": item_id, "product_no": "4012345678"})
    assert ok.status_code == 200
    after = _main(ok.get_data(as_text=True))
    assert 'data-role="hand-listed"' in after and "4012345678" in after and "마켓에서 확인한 값은 아니에요" in after
    assert ML.load(ids, shared=False, sheet=False) == []                      # 「직접 등록」은 등록 목록의 줄이 아니다
    assert [r["product_no"] for r in ML.hand_rows(ids, "gmarket")["listed"]] == ["4012345678"]
    assert "gmarket" not in {s["market"] for s in mc.all_status(SELLER)}
    listed = _main(c.get(f"/seller/markets/hand/gmarket/sheet?item_id={item_id}").get_data(as_text=True))
    assert 'data-role="sheet-listed"' in listed and "4012345678" in listed and "판매중" not in listed
    # 옥션은 따로다 — 지마켓에 적은 것이 옥션 기록이 되지 않는다
    assert ML.hand_rows(ids, "auction") == {"prepared": [], "listed": []}


def test_id_fields_save_and_do_not_connect(app, store, monkeypatch):
    from src.seller_console import market_credentials as mc
    monkeypatch.setattr(mc, "_pg_links", lambda: None)
    monkeypatch.setattr(mc, "backend_state", lambda: {"degraded": False})
    saved = {}
    monkeypatch.setattr(mc, "_load_all", lambda seller_id: {k: dict(v) for k, v in saved.get(seller_id, {}).items()})
    monkeypatch.setattr(mc, "_save_all", lambda seller_id, data: saved.__setitem__(seller_id, data))
    c = _seller(app)
    r = c.post("/seller/markets/hand/gmarket/fields",
               data={"ESM_MASTER_ID": "fake-master-01", "GMARKET_SELLER_ID": "fake-gm-01", "ESM_SECRET_KEY": "nope"})
    assert r.status_code == 200
    assert saved[SELLER][mc.hand_fields_key("gmarket")] == {"ESM_MASTER_ID": "fake-master-01", "GMARKET_SELLER_ID": "fake-gm-01"}
    main = _main(r.get_data(as_text=True))
    assert 'value="fake-master-01"' in main and "연결됨" not in main and "자동 등록이 열린 것은 아니에요" in main
    assert "gmarket" not in {s["market"] for s in mc.all_status(SELLER)} and not mc.is_connected(SELLER, "gmarket")


# ── 공개 페이지 ───────────────────────────────────────────────────────────────────────────────────
def test_public_page_says_sheet_only_while_it_is_reachable(app, monkeypatch):
    from src.public_site import views as pub
    assert pub.markets_hand_sheet() == ("지마켓·옥션(ESM)",)
    html = app.test_client().get("/").get_data(as_text=True)
    assert 'data-role="market-soon">지마켓·옥션(ESM) <span>마켓 API 승인 필요</span>' in html
    assert 'data-role="market-live">지마켓' not in html
    note = html[html.index('data-role="l1-hand-sheet"'):][:400]
    assert "등록 시트" in note and "ESM PLUS에서 직접 등록" in note and "자동 등록이 아니며" in note and "수수료" in note
    monkeypatch.setattr(ES, "MARKETS", ())                                     # 시트 길이 없어지면 문장도 없다
    assert pub.markets_hand_sheet() == ()
    assert 'data-role="l1-hand-sheet"' not in app.test_client().get("/").get_data(as_text=True)


# ── 영어 화면 ─────────────────────────────────────────────────────────────────────────────────────
def test_english_screens_stay_english(app, fee, store):
    assert i18n_screens.SAME_SCREEN["seller_console.markets_hand_sheet"] == ONE
    item_id = _item(store)
    c = _seller(app, "en")
    entry = i18n_screens.entry(ONE)
    first = c.get("/seller/markets/connect/gmarket").get_data(as_text=True)
    assert check_english_screen(first, entry, [TITLE]) == []
    assert "Gmarket" in first and "ESM+ master ID" in first and "View listing sheet" in first
    unknown_fee = c.get(f"/seller/markets/hand/gmarket/sheet?item_id={item_id}").get_data(as_text=True)
    assert check_english_screen(unknown_fee, entry, [TITLE, DETAIL]) == []
    assert "Not uploaded yet — list it yourself in ESM PLUS" in unknown_fee and "Gmarket listing sheet" in unknown_fee
    assert c.post("/seller/markets/hand/gmarket/prepare", data={"item_id": item_id}).status_code == 200
    sheet = c.get(f"/seller/markets/hand/gmarket/sheet?item_id={item_id}").get_data(as_text=True)
    assert check_english_screen(sheet, entry, [TITLE, DETAIL]) == []
    assert "Needs review" in sheet and "Passed" in sheet and "₩" in sheet
    for path, ep in (("/seller/markets/connect", "seller_console.markets_connect"), ("/seller/markets", "seller_console.markets_overview")):
        page = c.get(path).get_data(as_text=True)
        assert check_english_screen(page, i18n_screens.entry(ep), [TITLE] if TITLE in page else []) == [], path
        assert "Gmarket" in page and "Auction" in page and "ESM has not approved Trading API access yet." in page


def test_english_sheet_without_a_fee_rate(app, store):
    item_id = _item(store)
    page = _seller(app, "en").get(f"/seller/markets/hand/auction/sheet?item_id={item_id}").get_data(as_text=True)
    assert check_english_screen(page, i18n_screens.entry(ONE), [TITLE, DETAIL]) == []
    assert "Fee rate not set — check the fee before you fix the selling price" in page and "Auction listing sheet" in page
