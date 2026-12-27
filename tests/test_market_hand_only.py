"""자동 등록이 안 되는 마켓(등록부 상태 `review` · `manual`) — 정직하게 보이고, 정직하게 끝난다.

등록부의 실제 줄(지마켓 · 옥션)은 `tests/test_esm_sheet.py`가 잰다. 여기서는 가짜 심사 중 마켓 한 곳을 등록부에 끼워(monkeypatch) 등록부 상태만으로
다음이 서는지 잰다 — 화면을 실제로 그려서(Flask 테스트 클라이언트) 본다.

- 카드 · 단독 화면: 「자동 등록 불가」와 그 이유 · 직접 올리는 길. 「연결됨」 배지 없음, 키 칸 없음(등록부가 비밀 아닌 칸을 적었을 때만 그 칸).
- 연결 수 · 판매중 건수 · 스토어 줄 어디에도 세지 않는다.
- 등록 요청은 「준비됨 · 아직 등록 안 됨」으로 끝난다(성공 아님). 수수료율을 모르면 준비도 보류한다(다른 마켓 요율로 대신 계산하지 않는다).
- 「직접 올렸어요」에 상품번호를 적으면 「직접 등록」 — API로 등록한 줄과 구분되고 「판매중」이 아니다.
- 화면의 모든 링크 · 폼이 실제 주소로 간다(죽은 버튼 없음).

밖으로 나가는 호출은 전부 막고 돈다. 소스 파일을 글자로 읽지 않는다.
"""
from __future__ import annotations

import re
import socket

import pytest

from src.markets import registry
from src.seller_console import i18n_screens
from tests.test_i18n_screen_guard import _client, check_english_screen

MID = "testmart"
LABEL = "Testmart"
WHY = "판매자 API 이용 승인을 기다리는 중이에요."
MANUAL = "https://seller.testmart.example/products/new"
SELLER = "hand-seller-1"
TITLE = "핸드마켓 시험 상품 가나다"
ONE = "seller_console.markets_connect_one"


@pytest.fixture(autouse=True)
def no_net(monkeypatch):
    def _blocked(*_a, **_k):
        raise OSError("network blocked in test")
    monkeypatch.setattr(socket.socket, "connect", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)

    def _no_dns(host, *_a, **_k):
        raise socket.gaierror(f"dns blocked in test: {host}")
    monkeypatch.setattr(socket, "getaddrinfo", _no_dns)
    monkeypatch.setenv("FX_DISABLE_NETWORK", "1")
    monkeypatch.setenv("FX_USDKRW", "1350")
    monkeypatch.setenv("FX_JPYKRW", "9")
    monkeypatch.setenv("ADAPTER_DRY_RUN", "1")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_DB_URL", raising=False)
    monkeypatch.delenv("MARKET_COMMISSION_PCT_TESTMART", raising=False)


def _register(monkeypatch, **more):
    market = registry.Market(id=MID, label=LABEL, state=more.pop("state", registry.STATE_REVIEW), env_prefixes=("TESTMART_",),
                             why=WHY, manual_url=more.pop("manual_url", MANUAL), **more)
    monkeypatch.setattr(registry, "_MARKETS", registry._MARKETS + (market,))
    monkeypatch.setattr(registry, "_BY_CODE", {**registry._BY_CODE, MID: market})
    return market


@pytest.fixture
def hand(monkeypatch):
    return _register(monkeypatch)


@pytest.fixture
def fee(monkeypatch):
    monkeypatch.setenv("MARKET_COMMISSION_PCT_TESTMART", "10")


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
    return _client(app, lang, session={"user_id": SELLER, "user_email": "hand@example.test", "user_role": "seller"})


def _item(store, title=TITLE, price="19.9", currency="USD"):
    return store.append(source="test", url="https://shop.example/p/1", title=title, image="https://img.example/a.jpg",
                        price=price, currency=currency, seller_id=SELLER,
                        extra={"images": ["https://img.example/a.jpg"], "price": price, "currency": currency})


def _product():
    return {"title": TITLE, "title_en": "Hand market probe", "price": 19.9, "currency": "USD", "sku": "HM-1",
            "images": ["https://img.example/a.jpg"], "url": "https://shop.example/p/1"}


def _links_and_forms(html):
    """<main> 안의 같은 사이트 링크(GET)와 폼(POST 주소 · 안의 버튼 수) — 화면이 실제로 내보낸 것만."""
    main = html[html.index("<main"):html.index("</main>")] if "<main" in html else html
    hrefs = [h.split("#")[0].split("?")[0] for h in re.findall(r'<a\b[^>]*\bhref="(/[^"]*)"', main)]
    forms = re.findall(r'<form\b[^>]*\bmethod="post"[^>]*\baction="(/[^"]*)"[^>]*>(.*?)</form>', main, re.S)
    return main, [h for h in hrefs if h], forms


def _resolves(app, path, method):
    try:
        app.url_map.bind("localhost").match(path, method=method)
        return True
    except Exception:
        return False


# ── 등록부 · 디스패처 ─────────────────────────────────────────────────────────────────────────────
def test_fake_market_is_hand_only_and_nothing_else(hand):
    from src.seller_console import market_credentials as mc
    from src.seller_console import upload_dispatcher as UD
    assert registry.hand_market(MID) is hand and hand in registry.hand_only()
    assert UD.hand_market(MID) is hand and UD.hand_market("coupang") is None and UD.hand_market("coupang:gogane") is None
    assert MID not in UD.SUPPORTED_MARKETS and MID not in mc.SUPPORTED_MARKETS and MID not in mc.MARKET_CRED_FIELDS
    assert MID not in registry.with_capability(registry.CAP_UPLOAD)
    assert MID not in {s["market"] for s in mc.all_status(SELLER)}


def test_dispatch_ends_prepared_not_success(hand, fee):
    from src.seller_console import upload_dispatcher as UD
    result = UD.UploadDispatcher().dispatch(_product(), [MID])
    assert len(result.results) == 1
    r = result.results[0]
    assert r.prepared is True and r.success is False and r.error_code == UD.PREPARED_CODE
    assert UD.PREPARED_WORD in r.message and r.action_url == f"/seller/markets/connect/{MID}"
    assert not getattr(r, "external_product_id", "") and not getattr(r, "external_url", "")
    assert (result.succeeded, result.failed, result.prepared) == (0, 0, 1)
    d = result.to_dict()
    assert d["succeeded"] == 0 and d["prepared"] == 1
    assert d["results"][0]["prepared"] is True and d["results"][0]["success"] is False


def test_unknown_fee_holds_even_when_other_markets_have_a_rate(hand, monkeypatch):
    """수수료율을 모르면 준비도 보류 — 다른 마켓 요율로 대신 계산하지 않는다."""
    from src.seller_console import upload_dispatcher as UD
    for other in ("SHOPIFY", "COUPANG", "SMARTSTORE", "ELEVENST", "WOOCOMMERCE"):
        monkeypatch.setenv(f"MARKET_COMMISSION_PCT_{other}", "3")
    result = UD.UploadDispatcher().dispatch(_product(), [MID])
    r = result.results[0]
    assert r.error_code == "commission_unknown" and r.success is False and r.prepared is False
    assert (result.succeeded, result.prepared) == (0, 0)


def test_result_shape_for_other_markets_is_untouched():
    from src.seller_console import upload_dispatcher as UD
    res = UD.DispatchResult(product_url="https://shop.example/p/1")
    res.results.append(UD.UploadResult(market="shopify", success=True, message="ok"))
    res.succeeded = 1
    d = res.to_dict()
    assert "prepared" not in d and "prepared" not in d["results"][0]


def test_prevalidate_says_manual_only(hand, fee):
    from src.seller_console import upload_dispatcher as UD
    pre = UD.UploadDispatcher().prevalidate(_product(), [MID])
    assert len(pre) == 1 and pre[0].ok is False and pre[0].error_code == "manual_only"
    assert pre[0].action_url == f"/seller/markets/connect/{MID}"


def test_prepared_rows_live_apart_from_registrations(hand, store):
    from src.seller_console import listing_status as LS
    from src.seller_console import my_listings as ML
    item_id = _item(store)
    ids = {SELLER}
    results = [{"market": MID, "success": False, "prepared": True, "error_code": "prepared_not_registered",
                "price_snapshot": {"sell_krw": 41000}}]
    ML.note_failures(item_id, results, ids)
    ML.note_prepared(item_id, results, ids)
    ML.note_prepared(item_id, results, ids)                          # 두 번 눌러도 한 줄
    extra = store.registered_rows(seller_ids=ids)[0]["extra"]
    assert [p["market"] for p in extra["prepared"]] == [MID] and not extra.get("uploaded")
    assert LS.records(extra) == []
    assert ML.load(ids, shared=False, sheet=False) == []
    assert [r["item_id"] for r in ML.hand_rows(ids, MID)["prepared"]] == [item_id]
    assert "upload_fails" not in __import__("json").loads(store.get(item_id, seller_ids=ids)["extra_json"])

    assert ML.mark_listed_by_hand(item_id, MID, "bad number!", ids) == "bad_no"
    assert ML.mark_listed_by_hand(item_id, "coupang", "A-1", ids) == "not_prepared"
    assert ML.mark_listed_by_hand(item_id, MID, "TM-2026-0001", ids) == ""
    assert ML.mark_listed_by_hand(item_id, MID, "TM-2026-0002", ids) == "not_prepared"     # 준비된 줄이 없으면 받지 않는다
    # 「직접 등록」은 등록 기록(`uploaded`)과 다른 칸이다 — 등록 목록 · 탭 · 스토어 건수 어디에도 줄이 생기지 않는다
    extra = __import__("json").loads(store.get(item_id, seller_ids=ids)["extra_json"])
    assert not extra.get("uploaded") and [u["market"] for u in extra[ML.HAND_LISTED_KEY]] == [MID]
    assert LS.records(extra) == []
    rows = ML.load(ids, shared=False, sheet=False)
    assert rows == []
    assert {t["code"]: t["n"] for t in ML.tabs(rows)} == {t["code"]: 0 for t in ML.tabs([])}
    assert not [s for s in ML.stores(rows, shared=False, seller_id=SELLER) if s["total"]]
    hand_rows = ML.hand_rows(ids, MID)
    assert hand_rows["prepared"] == [] and [r["product_no"] for r in hand_rows["listed"]] == ["TM-2026-0001"]
    assert ML.BY_HAND_WORD == "직접 등록"

    # 잘못 적은 번호는 고칠 수 있고, 기록은 뺄 수 있다
    assert ML.change_hand_no(item_id, MID, "nope!", ids) == "bad_no"
    assert ML.change_hand_no(item_id, "coupang", "A-1", ids) == "not_listed"
    assert ML.change_hand_no(item_id, MID, "TM-2026-0009", ids) == ""
    assert [r["product_no"] for r in ML.hand_rows(ids, MID)["listed"]] == ["TM-2026-0009"]
    assert ML.remove_hand_row(item_id, MID, "prepared", ids) == "not_found"
    assert ML.remove_hand_row(item_id, MID, "nonsense", ids) == "not_found"
    assert ML.remove_hand_row(item_id, MID, "listed", ids) == ""
    assert ML.hand_rows(ids, MID) == {"prepared": [], "listed": []}
    ML.note_prepared(item_id, results, ids)
    assert ML.remove_hand_row(item_id, MID, "prepared", ids) == ""
    assert ML.hand_rows(ids, MID) == {"prepared": [], "listed": []}


def test_a_held_preparation_is_not_filed_as_a_market_rejection(hand, store):
    from src.seller_console import my_listings as ML
    item_id = _item(store)
    ML.note_failures(item_id, [{"market": MID, "success": False, "error_code": "commission_unknown", "message": "보류"},
                               {"market": "shopify", "success": False, "message": "거절"}], {SELLER})
    fails = __import__("json").loads(store.get(item_id, seller_ids={SELLER})["extra_json"])["upload_fails"]
    assert [f["market"] for f in fails] == ["shopify"]


# ── 화면 ────────────────────────────────────────────────────────────────────────────────────────
def test_market_off_the_registry_is_not_drawn(app, store):
    c = _seller(app)
    for path in ("/seller/markets", "/seller/markets/connect"):
        r = c.get(path)
        assert r.status_code == 200 and f'data-hand-market="{MID}"' not in r.get_data(as_text=True), path
    assert c.get(f"/seller/markets/connect/{MID}").status_code == 302
    for tail in ("prepare", "listed", "fields"):
        assert c.post(f"/seller/markets/hand/{MID}/{tail}", data={}).status_code == 302
        assert c.post(f"/seller/markets/hand/coupang/{tail}", data={}).status_code == 302


@pytest.mark.parametrize("path", ["/seller/markets", "/seller/markets/connect"])
def test_card_says_cannot_automate_and_is_not_connected(app, hand, store, path):
    html = _seller(app).get(path).get_data(as_text=True)
    assert 'data-role="hand-markets"' in html
    card = html[html.index('data-role="hand-markets"'):]
    card = card[:card.index("</section>")]
    assert LABEL in card and WHY in card and "자동 등록 불가" in card and "API 이용 승인을 기다리는 중" in card
    assert "연결됨" not in card and "pc-badge-on" not in card and "<input" not in card
    assert f'href="/seller/markets/connect/{MID}"' in card and "직접 올리는 방법 보기" in card
    # 기존 마켓 목록 · 연결 수에 끼지 않는다
    rest = html.replace(card, "")
    assert f'data-market-card="{MID}"' not in rest and f'data-market="{MID}"' not in rest and f'data-store="{MID}"' not in rest


def test_single_page_is_honest_and_has_no_key_fields(app, hand, fee, store):
    r = _seller(app).get(f"/seller/markets/connect/{MID}")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    main, hrefs, forms = _links_and_forms(html)
    assert 'data-role="hand-market"' in main and "자동 등록 불가" in main and WHY in main
    assert "연결됨" not in main and "연결 확인" not in main and "API 키" not in main.replace("비밀번호나 API 키는 받지 않아요", "")
    assert 'type="password"' not in main and "TESTMART_" not in main
    assert f'href="{MANUAL}"' in main and 'rel="noopener noreferrer"' in main
    assert 'data-role="hand-fields"' not in main                       # 등록부가 칸을 적지 않았다
    assert 'data-role="hand-no-items"' in main and 'data-role="hand-prepared-empty"' in main
    assert "btn-cta" not in main                                        # 주황 행동 버튼을 더하지 않는다
    for h in hrefs:
        assert _resolves(app, h, "GET"), h
    for action, inner in forms:
        assert _resolves(app, action, "POST"), action


def test_prepare_then_listed_by_hand(app, hand, fee, store):
    from src.seller_console import market_credentials as mc
    from src.seller_console import market_pick
    from src.seller_console import my_listings as ML
    item_id = _item(store)
    c = _seller(app)
    page = c.get(f"/seller/markets/connect/{MID}").get_data(as_text=True)
    assert f'<option value="{item_id}"' in page and "disabled" not in page[page.index('data-role="hand-prepare"'):page.index("준비하기</button>")]

    r = c.post(f"/seller/markets/hand/{MID}/prepare", data={"item_id": item_id})
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    main, hrefs, forms = _links_and_forms(html)
    assert "아직 마켓에 등록된 것은 아니에요" in main and 'data-role="hand-prepared"' in main
    assert "준비됨 · 아직 등록 안 됨" in main and TITLE in main and "준비한 판매가" in main
    assert "등록 완료" not in main and "등록됨" not in main and "연결됨" not in main
    assert f'<option value="{item_id}"' not in main                    # 이미 준비한 상품은 다시 고르지 않는다
    # 모든 버튼이 폼 안에 있고, 폼 · 링크는 실제 주소로 간다
    assert main.count("<button") == sum(inner.count("<button") for _a, inner in forms)
    assert {a for a, _i in forms} == {f"/seller/markets/hand/{MID}/{name}" for name in ("listed", "prepare", "remove")}
    for h in hrefs:
        assert _resolves(app, h, "GET"), h
    for action, _inner in forms:
        assert _resolves(app, action, "POST"), action

    # 준비된 줄은 어디에서도 등록 · 판매중 · 연결로 세지 않는다
    ids = {SELLER, "hand@example.test"}
    assert ML.load(ids, shared=False, sheet=False) == []
    assert ML.stores([], shared=False, seller_id=SELLER) == ML.stores(ML.load(ids, shared=False, sheet=False), shared=False, seller_id=SELLER)
    assert MID not in {s["market"] for s in mc.all_status(SELLER)}
    assert MID not in market_pick.get_last(market_pick.scope(SELLER, False))
    overview = c.get("/seller/markets").get_data(as_text=True)
    lead = overview[overview.index('class="op-card mk-lead"'):overview.index('data-role="hand-markets"')]     # 안 되는 마켓은 스토어 숫자 다음
    assert LABEL not in lead and TITLE not in overview.replace(overview[overview.index('data-role="hand-markets"'):], "")
    history = c.get("/seller/collect/history")
    assert history.status_code == 200 and "등록됨 ·" not in history.get_data(as_text=True)

    bad = c.post(f"/seller/markets/hand/{MID}/listed", data={"item_id": item_id, "product_no": "<script>"})
    assert bad.status_code == 400 and "마켓 상품번호는" in bad.get_data(as_text=True)
    assert ML.load(ids, shared=False, sheet=False) == []

    ok = c.post(f"/seller/markets/hand/{MID}/listed", data={"item_id": item_id, "product_no": "TM-2026-0001"})
    assert ok.status_code == 200
    done = _links_and_forms(ok.get_data(as_text=True))[0]
    assert 'data-role="hand-listed"' in done and "TM-2026-0001" in done and "직접 등록" in done
    assert 'data-role="hand-prepared-empty"' in done and "마켓에서 확인한 값은 아니에요" in done
    # 「직접 등록」은 그 마켓 화면에만 보인다 — 등록 목록 · 스토어 건수 · 수집 목록 어디에도 등록으로 나오지 않는다
    rows = ML.load(ids, shared=False, sheet=False)
    assert rows == [] and not [m for m in ML.stores(rows, shared=False, seller_id=SELLER) if m["total"]]
    listing = c.get("/seller/markets").get_data(as_text=True)
    assert "TM-2026-0001" not in listing
    assert 'data-market-state="connected"' not in listing[listing.index('class="op-card mk-lead"'):listing.index('class="op-card mk-list"')]
    assert c.get("/seller/markets/status").get_json()["summaries"] == []
    assert "TM-2026-0001" not in c.get("/seller/collect/history").get_data(as_text=True)
    assert MID not in {s["market"] for s in mc.all_status(SELLER)}

    again = c.post(f"/seller/markets/hand/{MID}/listed", data={"item_id": item_id, "product_no": "TM-2026-0002"})
    assert again.status_code == 400 and "준비된 상품에서만" in again.get_data(as_text=True)
    # 이미 적은 상품은 다시 준비하지 않는다 — 번호를 고치거나 기록을 빼는 길을 말해 준다
    dup = c.post(f"/seller/markets/hand/{MID}/prepare", data={"item_id": item_id})
    assert dup.status_code == 409 and "고치거나 기록을 빼 주세요" in dup.get_data(as_text=True)

    # 잘못 적은 번호를 이 화면에서 고친다
    bad_no = c.post(f"/seller/markets/hand/{MID}/number", data={"item_id": item_id, "product_no": "<b>"})
    assert bad_no.status_code == 400 and [r["product_no"] for r in ML.hand_rows(ids, MID)["listed"]] == ["TM-2026-0001"]
    fixed = c.post(f"/seller/markets/hand/{MID}/number", data={"item_id": item_id, "product_no": "TM-2026-0007"})
    fixed_main, fixed_hrefs, fixed_forms = _links_and_forms(fixed.get_data(as_text=True))
    assert fixed.status_code == 200 and "TM-2026-0007" in fixed_main and "상품번호를 고쳤어요" in fixed_main
    assert [r["product_no"] for r in ML.hand_rows(ids, MID)["listed"]] == ["TM-2026-0007"]
    assert fixed_main.count("<button") == sum(inner.count("<button") for _a, inner in fixed_forms)
    for action, _inner in fixed_forms:
        assert _resolves(app, action, "POST"), action

    # 기록을 빼면 다시 고를 수 있다(마켓에는 아무것도 보내지 않는다 — 소켓은 막혀 있다)
    gone = c.post(f"/seller/markets/hand/{MID}/remove", data={"item_id": item_id, "kind": "listed"})
    gone_main = _links_and_forms(gone.get_data(as_text=True))[0]
    assert gone.status_code == 200 and "마켓에 올린 상품은 그대로예요" in gone_main and 'data-role="hand-listed-empty"' in gone_main
    assert f'<option value="{item_id}"' in gone_main and ML.hand_rows(ids, MID) == {"prepared": [], "listed": []}
    assert c.post(f"/seller/markets/hand/{MID}/remove", data={"item_id": item_id, "kind": "listed"}).status_code == 400

    # 준비해 둔 줄도 뺄 수 있다
    assert c.post(f"/seller/markets/hand/{MID}/prepare", data={"item_id": item_id}).status_code == 200
    assert [r["item_id"] for r in ML.hand_rows(ids, MID)["prepared"]] == [item_id]
    cut = c.post(f"/seller/markets/hand/{MID}/remove", data={"item_id": item_id, "kind": "prepared"})
    assert cut.status_code == 200 and "준비해 둔 것을 뺐어요" in cut.get_data(as_text=True)
    assert ML.hand_rows(ids, MID) == {"prepared": [], "listed": []}


def test_unknown_fee_blocks_preparation_on_the_page(app, hand, store):
    from src.seller_console import my_listings as ML
    item_id = _item(store)
    c = _seller(app)
    page = c.get(f"/seller/markets/connect/{MID}").get_data(as_text=True)
    # 수수료율은 운영자(서버)가 정한다고 말하고, 쓸 수 없는 단계(준비 · 「직접 올렸어요」)와 누를 수 없는 버튼을 그리지 않는다
    assert 'data-role="hand-fee-unknown"' in page and "운영자가 이 마켓의 판매수수료율을 아직 정하지 않았어요" in page
    assert 'data-role="hand-steps"' not in page and 'data-role="hand-prepare-btn"' not in page
    assert 'data-role="hand-listed-form"' not in page and " disabled" not in _links_and_forms(page)[0]
    r = c.post(f"/seller/markets/hand/{MID}/prepare", data={"item_id": item_id})
    assert r.status_code == 409
    html = r.get_data(as_text=True)
    assert "판매수수료율을 몰라 준비하지 않았어요" in html and 'data-role="hand-prepared-empty"' in html
    assert ML.hand_rows({SELLER}, MID) == {"prepared": [], "listed": []}


def test_other_sellers_items_cannot_be_prepared_or_marked(app, hand, fee, store):
    from src.seller_console import my_listings as ML
    other = store.append(source="test", url="https://shop.example/p/9", title="남의 상품", price="19.9", currency="USD",
                         seller_id="someone-else", extra={"images": ["https://img.example/a.jpg"]})
    c = _seller(app)
    assert c.post(f"/seller/markets/hand/{MID}/prepare", data={"item_id": other}).status_code == 400
    assert c.post(f"/seller/markets/hand/{MID}/listed", data={"item_id": other, "product_no": "X1"}).status_code == 400
    assert ML.hand_rows({"someone-else"}, MID) == {"prepared": [], "listed": []}


def test_declared_public_fields_are_the_only_inputs(app, monkeypatch, store, tmp_path):
    from src.seller_console import market_credentials as mc
    _register(monkeypatch, public_fields=(("TESTMART_SELLER_ID", "판매자 ID"),))
    monkeypatch.setattr(mc, "_pg_links", lambda: None)
    monkeypatch.setattr(mc, "backend_state", lambda: {"degraded": False})
    saved = {}
    monkeypatch.setattr(mc, "_load_all", lambda seller_id: {k: dict(v) for k, v in saved.get(seller_id, {}).items()})
    monkeypatch.setattr(mc, "_save_all", lambda seller_id, data: saved.__setitem__(seller_id, data))
    c = _seller(app)
    page = _links_and_forms(c.get(f"/seller/markets/connect/{MID}").get_data(as_text=True))[0]
    form = page[page.index('data-role="hand-fields"'):]
    form = form[:form.index("</form>")]
    assert re.findall(r'<input\b[^>]*\bname="([^"]+)"', form) == ["TESTMART_SELLER_ID"] and 'type="password"' not in page
    r = c.post(f"/seller/markets/hand/{MID}/fields", data={"TESTMART_SELLER_ID": "shop-77", "TESTMART_API_KEY": "nope"})
    assert r.status_code == 200 and 'value="shop-77"' in r.get_data(as_text=True)
    assert saved[SELLER][mc.hand_fields_key(MID)] == {"TESTMART_SELLER_ID": "shop-77"}
    assert "연결됨" not in _links_and_forms(r.get_data(as_text=True))[0]
    assert MID not in {s["market"] for s in mc.all_status(SELLER)}
    bad = c.post(f"/seller/markets/hand/{MID}/fields", data={"TESTMART_SELLER_ID": "<b>x</b>"})
    assert bad.status_code == 400 and saved[SELLER][mc.hand_fields_key(MID)] == {"TESTMART_SELLER_ID": "shop-77"}


def test_no_public_fields_means_no_fields_route(app, hand, store):
    assert _seller(app).post(f"/seller/markets/hand/{MID}/fields", data={"TESTMART_SELLER_ID": "x"}).status_code == 400


# ── 영어 화면 ───────────────────────────────────────────────────────────────────────────────────
def test_english_screens_stay_english(app, hand, fee, store):
    item_id = _item(store)
    c = _seller(app, "en")
    for ep in ("seller_console.markets_hand_prepare", "seller_console.markets_hand_listed", "seller_console.markets_hand_fields"):
        assert i18n_screens.SAME_SCREEN[ep] == ONE
    first = c.get(f"/seller/markets/connect/{MID}").get_data(as_text=True)
    assert check_english_screen(first, i18n_screens.entry(ONE), [TITLE]) == []
    assert "Automatic listing not available" in first and "Prepare" in first
    done = c.post(f"/seller/markets/hand/{MID}/prepare", data={"item_id": item_id})
    assert done.status_code == 200
    html = done.get_data(as_text=True)
    assert check_english_screen(html, i18n_screens.entry(ONE), [TITLE]) == []
    assert "Prepared · not listed yet" in html and "I listed it myself" in html
    listed = c.post(f"/seller/markets/hand/{MID}/listed", data={"item_id": item_id, "product_no": "TM-1"}).get_data(as_text=True)
    assert check_english_screen(listed, i18n_screens.entry(ONE), [TITLE]) == [] and "Listed by hand" in listed
    for path, ep in (("/seller/markets/connect", "seller_console.markets_connect"), ("/seller/markets", "seller_console.markets_overview")):
        page = c.get(path).get_data(as_text=True)
        seen = [TITLE] if TITLE in page else []
        assert check_english_screen(page, i18n_screens.entry(ep), seen) == [], path
        assert "Automatic listing not available" in page, path
