"""자동 등록이 안 되는 마켓(지마켓 · 옥션) — 검수에서 나온 결함의 재발 방지.

- 옵션마다 원가가 다른 상품에 판매가 한 값만 「통과」로 보이지 않는다(옵션마다 제 판매가 · 제 손해 검사).
- 셀러가 적은 상품번호(「직접 등록」)는 등록 기록이 아니다 — 수집 목록 · 홈 · 마켓 현황 · 등록 이력 · 내 상품 · 상태 조회 어디에도
  「등록」으로 나오지 않는다.
- 준비해 둔 판매가는 시트를 열 때와 「직접 올렸어요」를 적을 때 지금 요율 · 환율 · 원가로 다시 잰다.
- 비밀 아닌 ID 칸을 저장한 줄(`hand@…`)은 「연동한 마켓 수」에 들어가지 않는다.
- 출처 없이 저장돼 있던 지마켓 12%는 읽을 때 빠진다. 오프라인 가격 계획도 지마켓 · 옥션 요율을 코드에 두지 않는다.
- 보류 사유는 영어 화면에서 영어다. 대문자 마켓 코드 · 여러 개 등록의 엉뚱한 문장도 고친다.

밖으로 나가는 호출은 전부 막고 돈다. 소스 파일을 글자로 읽지 않는다.
"""
from __future__ import annotations

import json
import re
import socket
from pathlib import Path

import pytest

from src.markets import esm_sheet as ES
from src.seller_console import i18n_screens
from tests.test_i18n_screen_guard import _client, check_english_screen

SELLER = "fix-seller-1"
TITLE = "검수 수리 시험 상품 가나다"
DETAIL = "튼튼한 캔버스 원단으로 만든 가방이에요."
ONE = "seller_console.markets_connect_one"
FEE_ENVS = ("MARKET_COMMISSION_PCT_GMARKET", "MARKET_COMMISSION_PCT_AUCTION")
IDS = {SELLER, f"{SELLER}@example.test"}
SKUS = [{"option": "S", "name": "S", "price": "19.9", "currency": "USD", "sku": "a"},
        {"option": "XL", "name": "XL", "price": "99.0", "currency": "USD", "sku": "b"}]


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
    for name in FEE_ENVS + ("PRICING_FEE_GMARKET", "PRICING_FEE_AUCTION"):
        monkeypatch.delenv(name, raising=False)
    return tried


@pytest.fixture
def fee(monkeypatch):
    for name in FEE_ENVS:
        monkeypatch.setenv(name, "13")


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


def _seller(app, lang="ko"):
    return _client(app, lang, session={"user_id": SELLER, "user_email": f"{SELLER}@example.test", "user_role": "seller"})


def _item(store, title=TITLE, price="19.9", currency="USD", **extra):
    return store.append(source="test", url="https://shop.example/p/1", title=title, image="https://img.example/a.jpg",
                        price=price, currency=currency, seller_id=SELLER,
                        extra={"images": ["https://img.example/a.jpg"], "price": price, "currency": currency,
                               "description_ko": DETAIL, **extra})


def _main(resp):
    html = resp.get_data(as_text=True)
    return html[html.index("<main"):html.index("</main>")] if "<main" in html else html


def _text(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", re.sub(r"<(script|style).*?</\1>", "", html, flags=re.S)))


def _row(main, key):
    part = main[main.index(f'data-sheet-row="{key}"'):]
    return part[:part.index("</li>")]


def _extra(store, item_id):
    return json.loads(store.get(item_id, seller_ids=IDS)["extra_json"])


# ── 옵션마다 원가가 다른 상품 ─────────────────────────────────────────────────────────────────────
def test_options_with_different_costs_get_their_own_checked_price(app, fee, store):
    from src.seller_console import my_listings as ML
    from src.seller_console.upload_dispatcher import UploadDispatcher
    item_id = _item(store, skus=SKUS, options=[{"name": "사이즈", "values": ["S", "XL"]}])
    c = _seller(app)
    done = c.post("/seller/markets/hand/gmarket/prepare", data={"item_id": item_id})
    assert done.status_code == 200
    row = ML.hand_rows(IDS, "gmarket")["prepared"][0]
    by_label = {o["label"]: o["sell_krw"] for o in row["options"]}
    assert set(by_label) == {"S", "XL"} and by_label["XL"] > by_label["S"] > 0
    assert row["price"] == by_label["S"] and (row["price_min"], row["price_max"]) == (by_label["S"], by_label["XL"])
    assert "옵션별 판매가" in _text(_main(done))
    # 옵션마다 그 옵션 원가로 손해 검사를 지난 값이다. 싼 옵션 값을 비싼 옵션에 넣으면 손해 — 그 값은 관문에 걸린다.
    base = {"title": TITLE, "currency": "USD"}
    for sku in SKUS:
        assert UploadDispatcher._option_gate(base, sku, by_label[sku["option"]], "gmarket") is None
    held = UploadDispatcher._option_gate(base, SKUS[1], by_label["S"], "gmarket")
    assert held is not None and held.error_code == "loss_price"

    main = _main(c.get(f"/seller/markets/hand/gmarket/sheet?item_id={item_id}"))
    price = _row(main, "price")
    assert 'data-check="unknown"' in price and 'data-check="pass"' not in price      # 판매가 한 값을 「통과」라고 하지 않는다
    assert "옵션마다 판매가가 달라요" in price and "손해" in price
    options = _row(main, "option_prices")
    assert f"S\t{by_label['S']}" in options and f"XL\t{by_label['XL']}" in options and 'data-check="pass"' in options
    assert 'data-ready="0"' in main


def test_sheet_never_passes_one_price_for_options_that_differ():
    product = {"title_ko": TITLE, "images": ["https://img.example/a.jpg"], "description_ko": DETAIL}
    options = [{"label": "S", "sell_krw": 82990}, {"label": "XL", "sell_krw": 281850}]
    sheet = ES.build(product, "gmarket", price_krw=82990, fee_known=True, options=options)
    rows = {r["key"]: r for r in sheet["rows"]}
    assert sheet["options_differ"] is True and sheet["ready"] is False
    assert rows["price"]["check"]["status"] == ES.UNKNOWN and rows["price"]["check"]["text"] == ES.OPTION_PRICES_DIFFER
    assert rows["option_prices"]["options"] == [{"label": "S", "price": 82990}, {"label": "XL", "price": 281850}]
    assert rows["option_prices"]["check"]["status"] == ES.PASS
    same = ES.build(product, "gmarket", price_krw=82990, fee_known=True,
                    options=[{"label": "S", "sell_krw": 82990}, {"label": "M", "sell_krw": 82990}])
    assert same["options_differ"] is False and "option_prices" not in {r["key"] for r in same["rows"]}
    assert {r["key"]: r for r in same["rows"]}["price"]["check"]["status"] == ES.PASS
    bad = ES.build(product, "gmarket", price_krw=10, fee_known=True,
                   options=[{"label": "S", "sell_krw": 10}, {"label": "XL", "sell_krw": 2_000_000_000}])
    assert {r["key"]: r for r in bad["rows"]}["option_prices"]["check"]["status"] == ES.FAIL


def test_option_without_a_cost_holds_the_preparation(app, fee, store):
    from src.seller_console import my_listings as ML
    item_id = _item(store, skus=[SKUS[0], {"option": "XL", "name": "XL", "sku": "b"}])
    r = _seller(app).post("/seller/markets/hand/gmarket/prepare", data={"item_id": item_id})
    assert r.status_code == 409 and "옵션 가운데 원가가 없는 것이 있어 준비하지 않았어요" in _main(r)
    assert ML.hand_rows(IDS, "gmarket") == {"prepared": [], "listed": []}


def test_options_without_own_costs_keep_one_checked_price(app, fee, store):
    from src.seller_console import my_listings as ML
    item_id = _item(store, skus=[{"option": "빨강", "sku": "a"}, {"option": "파랑", "sku": "b"}])
    c = _seller(app)
    assert c.post("/seller/markets/hand/gmarket/prepare", data={"item_id": item_id}).status_code == 200
    row = ML.hand_rows(IDS, "gmarket")["prepared"][0]
    assert row["options"] == [] and row["price"] > 0
    assert 'data-check="pass"' in _row(_main(c.get(f"/seller/markets/hand/gmarket/sheet?item_id={item_id}")), "price")


# ── 「직접 등록」은 등록 기록이 아니다 ───────────────────────────────────────────────────────────────
def test_a_typed_product_number_is_never_shown_as_a_registration(app, fee, store):
    from src.seller_console import home_bundles
    from src.seller_console import listing_status as LS
    from src.seller_console import my_listings as ML
    item_id = _item(store)
    c = _seller(app)
    number = "4012345678"
    assert c.post("/seller/markets/hand/gmarket/prepare", data={"item_id": item_id}).status_code == 200
    assert c.post("/seller/markets/hand/gmarket/listed", data={"item_id": item_id, "product_no": number}).status_code == 200

    # 상태 조회를 먼저 부른다(예전에는 이 호출 뒤로 줄의 낱말이 「등록됨」으로 굳었다)
    status = c.get(f"/seller/collect/{item_id}/market-status")
    assert status.status_code == 200 and (status.get_json().get("rows") or []) == []
    extra = _extra(store, item_id)
    assert not extra.get("uploaded") and LS.records(extra) == [] and LS.chips(extra) == []
    assert [u["product_no"] for u in extra[ML.HAND_LISTED_KEY]] == [number] and "review" not in extra[ML.HAND_LISTED_KEY][0]
    assert ML.load(IDS, shared=False, sheet=False) == []
    assert c.get("/seller/markets/status").get_json()["summaries"] == []
    home = home_bundles.build(IDS, shared=False, seller_id=SELLER)
    assert not [line for line in home.get("recent") or [] if "등록" in json.dumps(line, ensure_ascii=False)]

    for path in ("/seller/", "/seller/dashboard", "/seller/markets", "/seller/listing/history", "/seller/catalog",
                 "/seller/collect/history", f"/seller/m/item/{item_id}"):
        r = c.get(path, follow_redirects=True)
        assert r.status_code == 200, path
        html = r.get_data(as_text=True)
        assert number not in html, f"{path} 가 셀러가 적은 번호를 등록처럼 보인다"
        assert "지마켓 등록" not in _text(html).replace("지마켓 등록 시트", ""), path
    # 그 마켓 화면만 「직접 등록」이라고 보인다
    own = _main(c.get("/seller/markets/connect/gmarket"))
    listed = own[own.index('data-role="hand-listed"'):]
    assert number in listed and ">직접 등록<" in listed and "판매중" not in listed[:listed.index("</ul>")]


# ── 준비해 둔 판매가를 다시 잰다 ────────────────────────────────────────────────────────────────────
def test_stale_prepared_price_is_dropped_and_cannot_be_recorded(app, store, monkeypatch):
    from src.seller_console import my_listings as ML
    monkeypatch.setenv("MARKET_COMMISSION_PCT_GMARKET", "5")
    item_id = _item(store)
    c = _seller(app)
    assert c.post("/seller/markets/hand/gmarket/prepare", data={"item_id": item_id}).status_code == 200
    old = ML.hand_rows(IDS, "gmarket")["prepared"][0]
    fresh = _main(c.get(f"/seller/markets/hand/gmarket/sheet?item_id={item_id}"))
    assert 'data-check="pass"' in _row(fresh, "price") and str(ES.ceil_to_unit(old["price"])) in _row(fresh, "price")
    assert re.search(r"\d\d-\d\d \d\d:\d\d", _row(fresh, "price"))                     # 준비한 때가 판매가 줄에 있다

    monkeypatch.setenv("MARKET_COMMISSION_PCT_GMARKET", "30")                          # 수수료율과 환율이 오른다
    monkeypatch.setenv("FX_USDKRW", "1700")
    main = _main(c.get(f"/seller/markets/hand/gmarket/sheet?item_id={item_id}"))
    price = _row(main, "price")
    assert 'data-role="sheet-stale"' in main and 'data-hold="stale_price"' in main and 'data-ready="0"' in main
    assert 'data-check="unknown"' in price and "다시 준비해 주세요" in price and 'data-role="sheet-empty"' in price
    assert str(ES.ceil_to_unit(old["price"])) not in main and f"{ES.ceil_to_unit(old['price']):,}" not in main
    refused = c.post("/seller/markets/hand/gmarket/listed", data={"item_id": item_id, "product_no": "777"})
    assert refused.status_code == 409 and "손해 검사를 지나지 못해 적지 않았어요" in _main(refused)
    assert ML.hand_rows(IDS, "gmarket")["listed"] == [] and len(ML.hand_rows(IDS, "gmarket")["prepared"]) == 1

    again = c.post("/seller/markets/hand/gmarket/prepare", data={"item_id": item_id})   # 「다시 준비하기」
    new = ML.hand_rows(IDS, "gmarket")["prepared"]
    assert again.status_code == 200 and len(new) == 1 and new[0]["price"] > old["price"]
    assert 'data-check="pass"' in _row(_main(c.get(f"/seller/markets/hand/gmarket/sheet?item_id={item_id}")), "price")

    monkeypatch.delenv("MARKET_COMMISSION_PCT_GMARKET")                                 # 수수료율이 다시 「모름」
    unknown = _main(c.get(f"/seller/markets/hand/gmarket/sheet?item_id={item_id}"))
    assert 'data-hold="fee_unknown"' in unknown and 'data-role="sheet-empty"' in _row(unknown, "price")
    assert str(new[0]["price"]) not in unknown
    page = _main(c.get("/seller/markets/connect/gmarket"))
    assert 'data-role="hand-listed-form"' not in page and 'data-role="hand-remove-prepared"' in page
    held = c.post("/seller/markets/hand/gmarket/listed", data={"item_id": item_id, "product_no": "777"})
    assert held.status_code == 409 and ML.hand_rows(IDS, "gmarket")["listed"] == []


def test_recheck_notices_changed_options(fee):
    from src.seller_console.upload_dispatcher import OPTIONS_CHANGED, UploadDispatcher
    product = {"title": TITLE, "price": "19.9", "currency": "USD", "skus": SKUS}
    stored = [{"label": "S", "sell_krw": 82990}]
    hold = UploadDispatcher.recheck_prepared(product, "gmarket", 82990, stored)
    assert hold is not None and hold.error_code == OPTIONS_CHANGED
    plain = {"title": TITLE, "price": "19.9", "currency": "USD"}
    assert UploadDispatcher.recheck_prepared(plain, "gmarket", 82990, []) is None
    assert UploadDispatcher.recheck_prepared(plain, "gmarket", 20000, []).error_code == "loss_price"
    assert UploadDispatcher.recheck_prepared(plain, "gmarket", 0, []).error_code == "bad_price"


# ── 연동한 마켓 수(공개 숫자) ───────────────────────────────────────────────────────────────────────
def test_hand_field_rows_are_not_connected_markets(monkeypatch, tmp_path):
    from src.public_site import stats
    from src.seller_console import market_credentials as mc
    assert stats.connected_market_codes(["coupang"]) == {"coupang"}
    keys = ["coupang", mc.hand_fields_key("gmarket"), mc.hand_fields_key("auction"), "coupang@second", "smartstore_b", "", None]
    assert mc.hand_fields_key("gmarket") == "hand@gmarket"
    assert stats.connected_market_codes(keys) == {"coupang", "smartstore"}
    # 실제 저장 길: 비밀 아닌 칸을 저장한 뒤의 저장소 줄 이름으로 세어도 0이다
    monkeypatch.setattr(mc, "_DATA_DIR", str(tmp_path), raising=False)
    monkeypatch.setattr(mc, "_pg_links", lambda: None)
    mc.save_hand_fields("stats-seller", "gmarket", {"ESM_MASTER_ID": "master1", "GMARKET_SELLER_ID": "gm1"})
    mc.save_hand_fields("stats-seller", "auction", {"AUCTION_SELLER_ID": "au1"})
    stored = list(mc._load_all("stats-seller"))
    assert sorted(stored) == ["hand@auction", "hand@gmarket"] and stats.connected_market_codes(stored) == set()


# ── 출처 없는 옛 기본 수수료율 ─────────────────────────────────────────────────────────────────────
def test_legacy_stored_gmarket_default_is_dropped_on_read():
    from src.pricing import policy
    legacy = {"fees": {"card_pct": 3.3, "market_pct": {"coupang": 10.8, "smartstore": 5.85, "11st": 12.0, "gmarket": 12.0}}}
    merged = policy.merge_policy(legacy)
    assert "gmarket" not in merged["fees"]["market_pct"]
    assert merged["fees"]["market_pct"]["11st"] == 12.0 and merged["fees"]["market_pct"]["coupang"] == 10.8   # 도는 마켓은 그대로
    with pytest.raises(policy.FeeRateUnknown):
        policy.market_fee_pct(merged, "gmarket")
    out = policy.compute_sell_price(legacy, source_price=20, fx_rate=1350, market="gmarket")
    assert out["ok"] is False and out["fee_unknown"] is True and out["sell_price"] is None
    assert legacy["fees"]["market_pct"]["gmarket"] == 12.0                              # 저장값 자체는 건드리지 않는다
    # 셀러가 직접 넣은 값은 12여도 남는다 · 12가 아닌 값도 남는다
    typed = {"fees": {"market_pct": {"gmarket": 12.0}, policy.CONFIRMED_KEY: ["gmarket"]}}
    assert policy.market_fee_pct(policy.merge_policy(typed), "gmarket") == 12.0
    assert policy.market_fee_pct(policy.merge_policy({"fees": {"market_pct": {"gmarket": 13.0}}}), "gmarket") == 13.0


def test_env_configured_gmarket_policy_row_survives(monkeypatch):
    from src.pricing import policy
    monkeypatch.setenv("PRICING_FEE_GMARKET", "0.12")
    assert policy.market_fee_pct(policy.merge_policy({"fees": {"market_pct": {"gmarket": 12.0}}}), "gmarket") == 12.0


def test_policy_form_marks_a_typed_gmarket_rate_as_confirmed():
    from src.dashboard.web_ui import _policy_from_form
    from src.pricing import policy
    typed = _policy_from_form({"fee_gmarket": "12", "fee_coupang": "10.8"})
    assert typed["fees"][policy.CONFIRMED_KEY] == ["gmarket"]
    assert policy.market_fee_pct(policy.merge_policy(typed), "gmarket") == 12.0
    blank = _policy_from_form({"fee_coupang": "10.8"})
    assert policy.CONFIRMED_KEY not in blank["fees"] and "gmarket" not in policy.merge_policy(blank)["fees"]["market_pct"]


# ── 오프라인 가격 계획(ESM) ─────────────────────────────────────────────────────────────────────────
def test_offline_planner_reads_esm_fee_from_the_one_lookup(monkeypatch):
    from decimal import Decimal

    from src.services import percenty_takeover as T
    assert T.fee_rate("coupang") == Decimal("0.108") and T.fee_rate("naver") == Decimal("0.06")   # 도는 마켓은 그대로
    assert set(T.MARKETS) == {"coupang", "naver", "gmarket", "auction"}
    for market in ("gmarket", "auction"):
        assert market not in T.FEES
        with pytest.raises(T.Hold, match="fee_rate_unknown"):
            T.fee_rate(market)
    monkeypatch.setenv("MARKET_COMMISSION_PCT_COUPANG", "1")                           # 남의 요율을 빌리지 않는다
    with pytest.raises(T.Hold):
        T.fee_rate("gmarket")
    monkeypatch.setenv("MARKET_COMMISSION_PCT_GMARKET", "13")
    assert T.fee_rate("gmarket") == Decimal("0.13")
    with pytest.raises(T.Hold):
        T.fee_rate("auction")
    with pytest.raises(T.Hold):
        T.fee_rate("no-such")


def test_offline_plan_holds_a_gmarket_listing_without_a_rate(monkeypatch):
    from src.services import percenty_takeover as T
    now = 200000
    monkeypatch.setattr(T, "landed_cost", lambda *_a, **_k: {"landed_krw": "86000"})
    monkeypatch.setattr(T, "fresh", lambda *_a, **_k: None)
    row = dict(market="gmarket", account="acct", listing_id="123", seller_code="a" * 24, list_price=100000,
               buyer_price=100000, status="SALE", observed_at=now, variant_coverage="exact")
    source = {"a" * 24: {"u": "https://shop.example/products/widget", "f": "direct"}}
    mapping = T.link_sources([row], source)["map"][T.listing_key(row)]
    quote = dict(url=mapping["url"], variant_id="", observed_at=now, http_status=200, identity_verified=True,
                 price="10", currency="USD", available=True, evidence="fixture")
    held = T.plan_one(row, mapping, quote, {}, now=now)
    assert held["action"] == "hold" and held["reason"] == "fee_rate_unknown" and "target_buyer_price" not in held
    monkeypatch.setenv("MARKET_COMMISSION_PCT_GMARKET", "13")
    kept = T.plan_one(row, mapping, quote, {}, now=now)
    assert kept["action"] == "keep" and kept["fee"] == "0.13"


# ── 영어 화면의 보류 사유 ───────────────────────────────────────────────────────────────────────────
def test_refused_preparation_is_explained_in_english(app, fee, store):
    c = _seller(app, "en")
    entry = i18n_screens.entry(ONE)
    krw = _item(store, title="원화 상품 가나다", price="19900", currency="KRW")
    r = c.post("/seller/markets/hand/gmarket/prepare", data={"item_id": krw})
    html = r.get_data(as_text=True)
    assert r.status_code == 409 and check_english_screen(html, entry, ["원화 상품 가나다"]) == []
    assert "Not prepared: the purchase cost is unknown." in html

    child = _item(store, title="장난감 상품 가나다", child_product="toy")
    r = c.post("/seller/markets/hand/gmarket/prepare", data={"item_id": child})
    html = r.get_data(as_text=True)
    assert r.status_code == 409 and check_english_screen(html, entry, ["원화 상품 가나다", "장난감 상품 가나다"]) == []
    assert "marked as a children’s product" in html and "오너" not in _text(_main(r))

    opt = _item(store, title="옵션 상품 가나다", skus=[SKUS[0], {"option": "XL", "sku": "b"}])
    r = c.post("/seller/markets/hand/gmarket/prepare", data={"item_id": opt})
    assert r.status_code == 409 and "Not prepared: some options have no cost." in r.get_data(as_text=True)

    ok = _item(store)
    assert c.post("/seller/markets/hand/gmarket/prepare", data={"item_id": ok}).status_code == 200
    assert c.post("/seller/markets/hand/gmarket/listed", data={"item_id": ok, "product_no": "123"}).status_code == 200
    dup = c.post("/seller/markets/hand/gmarket/prepare", data={"item_id": ok})
    html = dup.get_data(as_text=True)
    assert dup.status_code == 409 and "already has a listed-by-hand record" in html
    assert check_english_screen(html, entry, [TITLE, "원화 상품 가나다", "장난감 상품 가나다", "옵션 상품 가나다"]) == []
    for label in ("Change number", "Remove record"):
        assert label in html


def test_child_product_message_does_not_name_the_owner(fee):
    from src.seller_console.upload_dispatcher import UploadDispatcher
    product = {"title": TITLE, "price": "19.9", "currency": "USD", "child_product": "toy"}
    res = UploadDispatcher().dispatch(product, ["gmarket"]).to_dict()["results"][0]
    assert res["error_code"] == "child_product" and res["details"] == ["toy"] and res["market_label"] == "지마켓"
    assert "오너" not in res["message"] and "오너" not in (res["hint"] or "")


# ── 직접 호출의 엉뚱한 답 ───────────────────────────────────────────────────────────────────────────
def test_upper_case_code_is_stored_under_the_registry_code(app, fee, store):
    from src.seller_console import my_listings as ML
    item_id = _item(store)
    r = _seller(app).post("/seller/collect/upload", json={"item_id": item_id, "product": {"item_id": item_id, "price": "19.9"},
                                                         "markets": ["GMARKET"]})
    res = r.get_json()["result"]["results"][0]
    assert res["market"] == "gmarket" and res["prepared"] is True and res["action_url"] == "/seller/markets/connect/gmarket"
    assert [p["market"] for p in _extra(store, item_id)["prepared"]] == ["gmarket"]
    assert [x["item_id"] for x in ML.hand_rows(IDS, "gmarket")["prepared"]] == [item_id]


def test_bulk_upload_does_not_claim_a_hand_market_is_already_registered(app, fee, store):
    item_id = _item(store)
    r = _seller(app).post("/seller/collect/bulk-upload", json={"item_ids": [item_id], "markets": ["gmarket"]})
    row = r.get_json()["results"][0]
    assert row["state"] == "skipped" and "이미 등록" not in row["error"] and "자동 등록이 아직 안 되는 마켓" in row["error"]
    assert row["lines"][0]["market_label"] == "지마켓"


# ── 스타일 ─────────────────────────────────────────────────────────────────────────────────────────
def _css_rules(selector):
    css = (Path(__file__).resolve().parents[1] / "src" / "static" / "app.css").read_text(encoding="utf-8")
    return [line for line in css.splitlines() if line.startswith(selector + " {")]


@pytest.mark.parametrize("selector", [".rp-stat-unit", ".mk-filter-count", ".mc-hint", ".cpx-tile figcaption", ".hb-why", ".hb-mtime"])
def test_existing_small_text_rules_keep_their_size(selector):
    rules = _css_rules(selector)
    assert rules and any("font-size: .78rem" in r for r in rules), selector


def test_hand_market_rules_use_the_touch_token():
    css = (Path(__file__).resolve().parents[1] / "src" / "static" / "app.css").read_text(encoding="utf-8")
    rules = [line for line in css.splitlines() if line.startswith((".hm-", ".hs-"))]
    assert rules and not [r for r in rules if "44px" in r]
    assert any("var(--touch-min)" in r for r in rules)


# ── 등록부와 수수료 조회의 별칭 ─────────────────────────────────────────────────────────────────────
def test_fee_lookup_aliases_stay_inside_the_registry():
    """수수료 조회의 별칭 표가 등록부와 **조용히** 더 어긋나지 않게 지금의 차이를 못 박는다.
    (`wc` · `eleven`은 수수료 조회가 모르는 등록부 별칭, `kohganemultishop`은 등록부에 없는 옛 코드 — 고치려면 여기부터 고친다.)"""
    from src.markets import fees, registry
    reg = registry.aliases()
    legacy = {"kohganemultishop": "woocommerce"}
    for alias, target in fees.COMMISSION_ALIASES.items():
        assert reg.get(alias, legacy.get(alias)) == target, alias
    assert set(reg) - set(fees.COMMISSION_ALIASES) == {"wc", "eleven"}
    uploadable = {m.id for m in registry.all_markets() if m.has(registry.CAP_UPLOAD)}
    codes = uploadable | {a for a, t in reg.items() if t in uploadable} | set(legacy) | {"11st"}
    assert fees.LIVE_POLICY_CODES == codes
    for m in registry.hand_only():
        assert m.id not in fees.LIVE_POLICY_CODES and fees.commission(m.id)[0] is None


def test_option_price_sheet_is_english_in_english_mode(app, fee, store):
    item_id = _item(store, skus=SKUS)
    c = _seller(app, "en")
    done = c.post("/seller/markets/hand/gmarket/prepare", data={"item_id": item_id})
    sheet = c.get(f"/seller/markets/hand/gmarket/sheet?item_id={item_id}")
    assert done.status_code == 200 and sheet.status_code == 200
    for resp, user_text in ((done, [TITLE]), (sheet, [TITLE, DETAIL])):
        assert check_english_screen(resp.get_data(as_text=True), i18n_screens.entry(ONE), user_text) == []
    assert "Price per option" in sheet.get_data(as_text=True)
