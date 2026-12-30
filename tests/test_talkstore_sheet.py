"""카카오 톡스토어 — 연동대행사 승인 전에 정직하게 쓸 수 있는 길: 승인 전 카드 · 등록 시트 · 「직접 올렸어요」.

- 점검 규칙마다 통과 · 고쳐야 함 · 확인 필요(모름) 세 갈래를 표로 잰다. 모르는 값은 통과가 아니다.
- 확인된 한도만 잰다: 상품명 70자 · 판매가 1억 원 미만 10원 단위 · 이미지 jpg/png 10MB 1:1 또는 3:4 375px.
- 카테고리 표가 없다(2026-12-30 개편). 수수료는 구조만 말하고 숫자가 없다. 수수료율을 모르면 지마켓과 똑같이 보류다.
- 카드에는 「연결됨」 배지도 키 칸도 없다. 밖으로 나가는 링크는 새 판매자센터 주소 하나뿐이다.
- 준비 → 시트 → 상품번호 적기 · 고치기 · 빼기가 톡스토어에서 돈다. 판매중 · 연결 수 어디에도 들어가지 않는다.

화면을 실제로 그려서 본다. 밖으로 나가는 호출은 전부 막고 돈다. 소스 파일을 글자로 읽지 않는다.
"""
from __future__ import annotations

import re
import socket

import pytest

from src.markets import esm_sheet as ES
from src.markets import registry
from src.markets import talkstore_sheet as TS
from src.seller_console import i18n_screens
from tests.test_i18n_screen_guard import _client, check_english_screen

SELLER = "talk-seller-1"
IDS = {SELLER, f"{SELLER}@example.test"}
TITLE = "톡스토어 시트 시험 상품 가나다"
DETAIL = "튼튼한 캔버스 원단으로 만든 가방이에요."
ONE = "seller_console.markets_connect_one"
MID = "talkstore"
LABEL = "카카오 톡스토어"
CENTER = "https://shopping-seller.kakao.com"
FEE_ENV = "MARKET_COMMISSION_PCT_TALKSTORE"
URL = "https://img.example/a.jpg"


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
    monkeypatch.delenv(FEE_ENV, raising=False)
    monkeypatch.delenv("PRICING_FEE_TALKSTORE", raising=False)
    return tried


@pytest.fixture
def fee(monkeypatch):
    monkeypatch.setenv(FEE_ENV, "10")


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
    return store.append(source="test", url="https://shop.example/p/1", title=title, image=URL,
                        price="19.9", currency="USD", seller_id=seller,
                        extra={"images": [URL], "price": "19.9", "currency": "USD", "description_ko": description})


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
    ("가", TS.PASS), ("가" * 70, TS.PASS), ("a" * 70, TS.PASS), ("  " + "가" * 70 + "  ", TS.PASS),
    ("가" * 71, TS.FAIL), ("a" * 71, TS.FAIL), ("가" * 200, TS.FAIL),
    ("", TS.FAIL), ("   ", TS.FAIL), (None, TS.FAIL),
])
def test_name_rule(value, status):
    got = TS.check_name(value)
    assert got["rule"] == "title" and got["status"] == status, (value, got)
    assert got["word"] == TS.STATUS_WORDS[status] and got["text"].strip()
    if str(value or "").strip():
        assert got["params"]["count"] == len(str(value).strip())


@pytest.mark.parametrize("value, status", [
    (10, TS.PASS), (41240, TS.PASS), ("41,240", TS.PASS), (99_999_990, TS.PASS),
    (100_000_000, TS.FAIL), (100_000_010, TS.FAIL), (999_999_990, TS.FAIL),   # 1억 원 **미만**이어야 한다
    (99_999_999, TS.FAIL), (99_999_995, TS.FAIL), (12345, TS.FAIL), (15, TS.FAIL), (5, TS.FAIL),   # 10원 단위 아님
    (0, TS.FAIL), (-10, TS.FAIL),
    (100.5, TS.FAIL), ("만원", TS.FAIL),
    (None, TS.UNKNOWN), ("", TS.UNKNOWN), ("  ", TS.UNKNOWN),
])
def test_price_rule(value, status):
    got = TS.check_price(value)
    assert got["rule"] == "price" and got["status"] == status, (value, got)
    assert got["word"] == TS.STATUS_WORDS[status] and got["text"].strip()
    if status == TS.UNKNOWN:
        assert got["text"].startswith("확인 필요")


def test_price_limit_differs_from_esm_and_is_not_shared():
    """톡스토어 1억 미만 · ESM 10억 미만 — 한쪽 한도를 다른 쪽이 빌려 쓰지 않는다."""
    assert TS.check_price(100_000_000)["status"] == TS.FAIL and ES.check_price(100_000_000)["status"] == ES.PASS
    assert TS.PRICE_BELOW == 100_000_000 and ES.PRICE_BELOW == 1_000_000_000 and TS.NAME_MAX == 70


FULL = {"format": "jpg", "bytes": 500_000, "width": 750, "height": 1000}


@pytest.mark.parametrize("url, meta, status", [
    (URL, FULL, TS.PASS),                                                        # 3:4
    (URL, {"format": "png", "bytes": 10_000_000, "width": 375, "height": 375}, TS.PASS),   # 1:1 · 딱 한도
    (URL, {"mime": "image/jpeg", "bytes": 1000, "width": 600, "height": 800}, TS.PASS),
    ("", FULL, TS.FAIL),                                                         # 이미지가 없다
    (URL, dict(FULL, format="webp"), TS.FAIL), (URL, {"format": "gif"}, TS.FAIL),          # jpg/png만
    (URL, dict(FULL, bytes=10 * 1024 * 1024 + 1), TS.FAIL), (URL, {"bytes": 20_000_000}, TS.FAIL),   # 어떻게 재도 10MB 초과
    (URL, dict(FULL, bytes=10_000_001), TS.UNKNOWN), (URL, dict(FULL, bytes=10_400_000), TS.UNKNOWN),   # 십진으로만 초과 — 단정하지 않는다
    (URL, dict(FULL, bytes=10 * 1024 * 1024), TS.UNKNOWN),
    (URL, dict(FULL, width=374, height=374), TS.FAIL),                           # 두 변 다 375 미만
    (URL, dict(FULL, width=800, height=650), TS.FAIL), (URL, dict(FULL, width=1000, height=1300), TS.FAIL),   # 1:1도 3:4도 아니다
    (URL, dict(FULL, width=1000, height=1333), TS.UNKNOWN),                      # 반올림된 3:4 — 「고쳐야 해요」가 아니다
    (URL, dict(FULL, width=1000, height=1334), TS.UNKNOWN), (URL, dict(FULL, width=1000, height=1001), TS.UNKNOWN),
    (URL, dict(FULL, width=800, height=600 + 1), TS.UNKNOWN),                    # 거의 4:3 — 가로로 긴 쪽도 단정하지 않는다
    (URL, dict(FULL, width=1000, height=500), TS.FAIL),
    (URL, None, TS.UNKNOWN), (URL, {}, TS.UNKNOWN),                              # 아무것도 모른다
    (URL, {"width": 750, "height": 1000}, TS.UNKNOWN),                           # 형식 · 용량을 모른다
    (URL, {"format": "jpg", "bytes": 1000}, TS.UNKNOWN),                         # 크기를 모른다
    (URL, dict(FULL, width=1000, height=750), TS.UNKNOWN),                       # 가로로 긴 4:3 — 단정하지 않는다
    (URL, dict(FULL, width=300, height=400), TS.UNKNOWN),                        # 한 변만 375 미만 — 단정하지 않는다
    (URL, {"format": "jpg", "bytes": -1, "width": "x", "height": 0}, TS.UNKNOWN),   # 못 읽는 값은 모르는 값이다
])
def test_image_rule(url, meta, status):
    got = TS.check_image(url, meta)
    assert got["rule"] == "main_image" and got["status"] == status, (meta, got)
    if status == TS.UNKNOWN:
        assert got["text"].startswith("확인 필요") and "통과" not in got["text"]


def test_image_format_is_never_guessed_from_the_url():
    """주소가 .webp로 끝나도, .jpg로 끝나도 — 상품 자료에 형식이 실리지 않았으면 「확인 필요」다."""
    size = {"bytes": 1000, "width": 800, "height": 800}
    for url in ("https://img.example/a.webp", "https://img.example/a.jpg", "https://img.example/a"):
        assert TS.check_image(url, size)["status"] == TS.UNKNOWN


# ── 시트 ──────────────────────────────────────────────────────────────────────────────────────────
def _product(**more):
    base = {"title": TITLE, "thumbnail": URL, "images": [URL], "description": DETAIL}
    base.update(more)
    return base


ROW_KEYS = ["title", "price", "fee", "category", "main_image", "origin", "notice", "delivery", "option", "detail_html"]


def test_sheet_is_always_marked_not_uploaded_and_links_only_to_the_new_seller_center():
    for fee_known in (True, False):
        sheet = TS.build(_product(), MID, price_krw=41240, fee_known=fee_known)
        assert sheet["not_uploaded"] is True and sheet["banner"] == TS.NOT_UPLOADED and sheet["market"] == MID
        assert sheet["manual_url"] == CENTER == TS.SELLER_CENTER_URL == registry.get(MID).manual_url
        assert [r["key"] for r in sheet["rows"]] == ROW_KEYS
    for market in ("coupang", "gmarket", "auction", ""):
        with pytest.raises(KeyError):
            TS.build(_product(), market, price_krw=41240, fee_known=True)
    with pytest.raises(KeyError):
        ES.build(_product(), MID, price_krw=41240, fee_known=True)              # ESM 시트는 톡스토어를 맡지 않는다


def test_required_blocks_are_a_checklist_that_never_passes_by_itself():
    full = _product(origin="미국", main_image_meta=FULL)
    sheet = TS.build(full, MID, price_krw=41240, fee_known=True)
    by = {r["key"]: r for r in sheet["rows"]}
    assert by["title"]["check"]["status"] == TS.PASS and by["price"]["check"]["status"] == TS.PASS
    assert by["price"]["value"] == "41240" and by["main_image"]["check"]["status"] == TS.PASS
    for key in ("origin", "notice", "delivery", "option", "category", "fee"):    # 상품 자료로는 점검하지 못한다
        assert by[key]["check"]["status"] == TS.UNKNOWN, key
    for key in ("origin", "notice", "delivery"):                                # 어디서 온 규칙인지 적는다
        assert "카카오 쇼핑 API 문서 기준으로 필수 항목" in by[key]["check"]["text"], key
    assert "필수" not in by["option"]["check"]["text"] and "옵션이 없어요" in by["option"]["check"]["text"]
    assert by["origin"]["value"] == "미국" and by["notice"]["value"] == "" and by["category"]["value"] == ""
    assert by["detail_html"]["check"] is None and by["detail_html"]["value"] == DETAIL
    assert sheet["counts"] == {TS.PASS: 3, TS.FAIL: 0, TS.UNKNOWN: 6}
    assert sheet["ready"] is False and sheet["hold"] == ""                      # 모르는 값이 있으면 「그대로 넣어도 됨」이 아니다
    assert sheet["check_by_hand"] == ["fee", "category", "origin", "notice", "delivery", "option"]

    bare = TS.build(_product(), MID, price_krw=41237, fee_known=True)           # 원산지 · 이미지 크기가 자료에 없다
    by = {r["key"]: r for r in bare["rows"]}
    assert by["price"]["value"] == "41240" and by["price"]["notes"][0]["params"] == {"raw": "41,237"}
    assert by["origin"]["value"] == "" and "원산지가 없어요" in by["origin"]["check"]["text"]
    assert by["main_image"]["check"]["status"] == TS.UNKNOWN and "main_image" in bare["check_by_hand"]

    bad = TS.build(_product(title="가" * 71, thumbnail="", images=[]), MID, price_krw=100_000_000, fee_known=True)
    by = {r["key"]: r for r in bad["rows"]}
    assert by["title"]["check"]["status"] == TS.FAIL and by["title"]["check"]["params"] == {"count": 71}
    assert by["price"]["check"]["status"] == TS.FAIL and by["main_image"]["check"]["status"] == TS.FAIL


def test_category_row_has_no_map_and_the_fee_row_has_no_number():
    sheet = TS.build(_product(), MID, price_krw=41240, fee_known=True)
    by = {r["key"]: r for r in sheet["rows"]}
    assert by["category"]["check"]["text"] == "2026-12-30 카테고리 개편 뒤 판매자센터에서 직접 고르세요"
    fee_text = by["fee"]["check"]["text"]
    assert "기본수수료 + 노출수수료" in fee_text and "톡딜" in fee_text and fee_text.startswith("확인 필요")
    assert not re.search(r"\d", fee_text) and by["fee"]["value"] == ""           # 구조만 — 숫자가 없다
    for note in registry.get(MID).notes:
        assert "%" not in note
    assert not hasattr(TS, "CATEGORY_MAP") and not hasattr(TS, "CATEGORIES")


def test_unknown_fee_holds_exactly_like_gmarket(monkeypatch):
    from src import price
    from src.seller_console import upload_dispatcher as UD
    full = _product(main_image_meta=FULL)
    held, esm = TS.build(full, MID, price_krw=41240, fee_known=False), ES.build(full, "gmarket", price_krw=41240, fee_known=False)
    assert held["hold"] == esm["hold"] == "fee_unknown" and held["ready"] is False
    assert held["fee_warning"] == esm["fee_warning"] == TS.FEE_WARNING == ES.FEE_WARNING
    price_row = next(r for r in held["rows"] if r["key"] == "price")
    assert price_row["warning"] == TS.FEE_WARNING
    esm_row = next(r for r in esm["rows"] if r["key"] == "price")              # 판매가 줄은 같은 식으로 만든다(규칙 문장만 다르다)
    assert {k: v for k, v in price_row.items() if k != "check"} == {k: v for k, v in esm_row.items() if k != "check"}
    nothing = next(r for r in TS.build(full, MID, price_krw=None, fee_known=False)["rows"] if r["key"] == "price")
    assert nothing["value"] == "" and nothing["amount"] is None and nothing["check"]["status"] == TS.UNKNOWN

    pct, why = price.commission_pct(MID)                                        # 수수료율을 적어 두지 않았다 — 보류
    assert pct is None and why
    for other in ("COUPANG", "SMARTSTORE", "ELEVENST", "SHOPIFY", "WOOCOMMERCE", "GMARKET", "AUCTION"):
        monkeypatch.setenv(f"MARKET_COMMISSION_PCT_{other}", "3")               # 다른 마켓 요율이 있어도 빌리지 않는다
    r = UD.UploadDispatcher().dispatch({"title": TITLE, "price": 19.9, "currency": "USD", "images": [URL],
                                        "url": "https://shop.example/p/1"}, [MID]).results[0]
    assert r.error_code == "commission_unknown" and r.success is False and r.prepared is False


def test_per_option_prices_and_stale_price_work_like_gmarket():
    options = [{"label": "S", "sell_krw": 41237}, {"label": "L", "sell_krw": 82990}]
    sheet = TS.build(_product(), MID, price_krw=41240, fee_known=True, options=options)
    by = {r["key"]: r for r in sheet["rows"]}
    assert sheet["options_differ"] is True and by["price"]["value"] == "41240"
    assert by["price"]["check"]["status"] == TS.UNKNOWN and by["price"]["check"]["text"] == ES.OPTION_PRICES_DIFFER
    assert by["option_prices"]["check"]["status"] == TS.PASS and by["option_prices"]["value"] == "S\t41240\nL\t82990"
    over = TS.build(_product(), MID, price_krw=41240, fee_known=True,
                    options=[{"label": "S", "sell_krw": 41240}, {"label": "금", "sell_krw": 100_000_000}])
    bad = next(r for r in over["rows"] if r["key"] == "option_prices")["check"]
    assert bad["status"] == TS.FAIL and bad["params"] == {"label": "금"} and "1억 원 미만" in bad["text"]
    stale = TS.build(_product(), MID, price_krw=41240, fee_known=True, options=options, stale=True)
    by = {r["key"]: r for r in stale["rows"]}
    assert stale["hold"] == "stale_price" and by["price"]["value"] == "" and "option_prices" not in by
    assert by["price"]["check"]["status"] == TS.UNKNOWN and stale["ready"] is False


# ── 등록부 ────────────────────────────────────────────────────────────────────────────────────────
def test_registry_entry_is_review_with_no_field_and_only_the_new_link():
    from src.seller_console import market_credentials as mc
    from src.seller_console import upload_dispatcher as UD
    m = registry.get(MID)
    assert m.label == LABEL and m.state == registry.STATE_REVIEW and m.hand_only and not m.capabilities
    assert m.manual_url == CENTER and m.public_fields == () and m.env_prefixes == ("TALKSTORE_",)
    assert "연동대행사" in m.why and "승인" in m.why and "직접 등록" in m.why
    assert any("국내" in n and "사업자등록" in n for n in m.notes)              # 입점 조건
    assert any("해외배송" in n and "권한" in n for n in m.notes)                # 해외배송 권한
    for text in (m.why, m.manual_url, *m.notes, TS.NOT_UPLOADED, TS.SHEET_WHY, TS.BY_HAND_NOTE, *TS.RULES):
        assert "http" not in text.replace(CENTER, "")                          # 다른 주소가 섞이지 않는다
    assert UD.hand_market(MID) is m and MID not in UD.SUPPORTED_MARKETS
    assert MID not in mc.MARKET_CRED_FIELDS and MID not in mc.SUPPORTED_MARKETS
    assert MID in TS.MARKETS and MID not in ES.MARKETS
    assert "KAKAO_" not in registry.env_prefixes() and "TALKSTORE_" in registry.env_prefixes()
    assert LABEL not in registry.PUBLIC_ANNOUNCED_ONLY


# ── 화면 ──────────────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("path", ["/seller/markets", "/seller/markets/connect"])
def test_card_has_no_connected_badge_and_is_not_counted(app, store, path):
    from src.seller_console import market_credentials as mc
    html = _seller(app).get(path).get_data(as_text=True)
    card = html[html.index('data-role="hand-markets"'):]
    card = card[:card.index("</section>")]
    row = card[card.index(f'data-hand-market="{MID}"'):]
    row = row[:row.index("</li>")]
    assert LABEL in row and "자동 등록 불가" in row and "연동대행사로 승인" in row and "아직 승인 전" in row
    assert "카카오가 아직 자동 등록을 허락하지 않았어요." in row and "기다리는 중" not in row and "심사" not in row
    assert f'href="/seller/markets/connect/{MID}"' in row
    assert "연결됨" not in card and "pc-badge-on" not in card and "<input" not in card and "kakao.com" not in card
    rest = html.replace(card, "")
    assert f'data-market-card="{MID}"' not in rest and f'data-market="{MID}"' not in rest
    assert MID not in {s["market"] for s in mc.all_status(SELLER)} and not mc.is_connected(SELLER, MID)


def test_market_page_states_the_prerequisites_and_has_no_field(app, store):
    _item(store)
    r = _seller(app).get(f"/seller/markets/connect/{MID}")
    assert r.status_code == 200
    main = _main(r.get_data(as_text=True))
    assert 'data-role="hand-fields"' not in main and "/fields" not in main      # 키 칸도 ID 칸도 없다
    assert 'type="password"' not in main and 'type="file"' not in main
    assert "연결됨" not in main and "연결 확인" not in main and "pc-badge-on" not in main and "btn-cta" not in main
    assert "카카오가 아직 자동 등록을 허락하지 않았어요." in main and "연동대행사로 승인" in main
    assert "기다리는 중" not in main and "심사" not in main                    # 신청을 냈는지는 확인된 바 없다
    assert 'data-role="hand-fee-note"' not in main                              # 수수료율을 모를 때는 그 말이 없다
    notes = main[main.index('data-role="hand-notes"'):]
    notes = notes[:notes.index("</ul>")]
    assert notes.count("<li") == 3
    assert "국내에 사업자등록을 한 판매자만" in notes and "해외배송 상품" in notes and "카카오의 권한을 따로" in notes
    assert "기본수수료 + 노출수수료" in notes and "톡딜" in notes and "%" not in notes
    assert 'data-role="hand-fee-unknown"' in main                               # 수수료율을 모른다고 말한다
    assert re.findall(r'href="(https?://[^"]+)"', main) == [CENTER]             # 옛 판매자센터 주소로 가지 않는다
    assert "store-sell" not in main and "store.kakao" not in main
    why = main[main.index('data-role="hand-sheet-why"'):][:500]
    assert "톡스토어 판매자센터에 복사해 넣을 값" in why and "재고 수량" not in why


def test_gmarket_page_is_untouched_by_the_talkstore_notes(app, store):
    _item(store)
    main = _main(_seller(app).get("/seller/markets/connect/gmarket").get_data(as_text=True))
    assert 'data-role="hand-notes"' not in main and "톡스토어" not in main.replace(TITLE, "") and "카카오" not in main
    assert "재고 수량과 이미지 크기 · 용량은 직접 확인해야 해요" in main[main.index('data-role="hand-sheet-why"'):][:600]


def test_new_seller_reaches_the_sheet_without_a_fee_rate(app, store, no_net):
    from src.seller_console import my_listings as ML
    item_id = _item(store)
    c = _seller(app)
    page = _main(c.get(f"/seller/markets/connect/{MID}").get_data(as_text=True))
    form = page[page.index('data-role="hand-prepare"'):]
    form = form[:form.index("</form>")]
    assert f'<option value="{item_id}"' in form
    assert "준비하기</button>" not in form and " disabled" not in page          # 누를 수 없는 버튼을 그리지 않는다
    assert 'data-role="hand-steps"' not in page and 'data-role="hand-listed-form"' not in page
    assert f'formaction="/seller/markets/hand/{MID}/sheet"' in form

    before = list(no_net)
    r = c.get(f"/seller/markets/hand/{MID}/sheet?item_id={item_id}")
    assert r.status_code == 200
    assert no_net == before, f"시트가 밖으로 나가려 했다: {no_net[len(before):]}"
    main = _main(r.get_data(as_text=True))
    assert 'data-role="hand-sheet"' in main and 'data-ready="0"' in main and 'data-hold="fee_unknown"' in main
    assert TS.NOT_UPLOADED in main[main.index('data-role="sheet-not-uploaded"'):][:400] and "ESM PLUS" not in main
    assert TS.FEE_WARNING in main[main.index('data-role="sheet-fee-unknown"'):][:400]
    price = _row(main, "price")
    assert TS.FEE_WARNING in price and 'data-check="unknown"' in price and 'data-role="sheet-empty"' in price
    assert "data-copy-from" not in price and "원</p>" not in price             # 판매가를 지어내지 않는다
    title = _row(main, "title")
    assert TITLE in title and 'data-check="pass"' in title and 'data-copy-from="hsValue-title"' in title
    assert TS.CATEGORY_LINE in _row(main, "category") and 'data-role="sheet-empty"' in _row(main, "category")
    for key in ("fee", "category", "main_image", "origin", "notice", "delivery", "option"):
        assert 'data-check="unknown"' in _row(main, key), key
    assert URL in _row(main, "main_image") and DETAIL in _row(main, "detail_html")
    assert "data-check=" not in _row(main, "detail_html")
    for rule in TS.RULES:
        assert rule in main
    assert TS.BY_HAND_NOTE in main[main.index('data-role="sheet-by-hand"'):][:600]
    assert "600×600" not in main and "99,999" not in main and "iframe" not in main   # ESM 규칙이 섞이지 않는다
    assert "수수료율을 몰라 자동 판단은 보류예요." in main
    assert "연결됨" not in main and "등록 완료" not in main and "판매중" not in main and "btn-cta" not in main
    assert "<form" not in main                                                 # 읽기 전용 — 보내는 것이 없다
    buttons = re.findall(r"<button\b[^>]*>", main)
    assert buttons and all("data-copy-from=" in b and 'type="button"' in b for b in buttons)
    for target in re.findall(r'data-copy-from="([^"]+)"', main):
        assert f'id="{target}"' in main and f'data-copy-note="{target}"' in main
    assert re.findall(r'href="(https?://[^"]+)"', main) == [CENTER]
    for h in re.findall(r'<a\b[^>]*\bhref="(/[^"]*)"', main):
        assert _resolves(app, h.split("?")[0], "GET"), h
    assert ML.hand_rows({SELLER}, MID) == {"prepared": [], "listed": []}        # 시트를 열어도 아무것도 적히지 않는다
    assert c.post(f"/seller/markets/hand/{MID}/prepare", data={"item_id": item_id}).status_code == 409
    assert c.post(f"/seller/markets/hand/{MID}/listed", data={"item_id": item_id, "product_no": "1"}).status_code != 200
    assert ML.hand_rows(IDS, MID) == {"prepared": [], "listed": []}


def test_long_name_fails_on_the_sheet(app, store):
    item_id = _item(store, title="가" * 71)
    main = _main(_seller(app).get(f"/seller/markets/hand/{MID}/sheet?item_id={item_id}").get_data(as_text=True))
    title = _row(main, "title")
    assert 'data-check="fail"' in title and "71자" in title and "70자 이하" in title


def test_sheet_never_shows_script_from_the_product_as_markup(app, store):
    item_id = _item(store, description='<p>좋은 가방</p><script>alert("x")</script>')
    main = _main(_seller(app).get(f"/seller/markets/hand/{MID}/sheet?item_id={item_id}").get_data(as_text=True))
    detail = _row(main, "detail_html")
    assert "<script" not in detail and "&lt;script&gt;" in detail


def test_sheet_is_only_for_the_owner_of_the_item(app, store):
    other = _item(store, title="남의 상품", seller="someone-else")
    c = _seller(app)
    r = c.get(f"/seller/markets/hand/{MID}/sheet?item_id={other}")
    assert r.status_code == 404 and "남의 상품" not in r.get_data(as_text=True)
    assert c.get(f"/seller/markets/hand/{MID}/sheet").status_code == 404


def test_prepare_sheet_listed_then_edit_and_remove_the_number(app, fee, store, no_net):
    from src.seller_console import market_credentials as mc
    from src.seller_console import my_listings as ML
    item_id = _item(store)
    c = _seller(app)
    ready = _main(c.get(f"/seller/markets/connect/{MID}").get_data(as_text=True))
    assert 'data-role="hand-steps"' in ready and 'data-role="hand-fee-unknown"' not in ready
    assert ready.count("btn-primary") == 1                                      # 주황 버튼은 「준비하기」 하나
    done = c.post(f"/seller/markets/hand/{MID}/prepare", data={"item_id": item_id})
    assert done.status_code == 200
    page = _main(done.get_data(as_text=True))
    assert "준비됨 · 아직 등록 안 됨" in page and "아직 마켓에 등록된 것은 아니에요" in page
    assert f'href="/seller/markets/hand/{MID}/sheet?item_id={item_id}"' in page
    prepared = ML.hand_rows(IDS, MID)["prepared"]
    assert len(prepared) == 1 and prepared[0]["price"] > 0
    assert ML.load(IDS, shared=False, sheet=False) == []                       # 준비는 등록이 아니다

    before = list(no_net)
    main = _main(c.get(f"/seller/markets/hand/{MID}/sheet?item_id={item_id}").get_data(as_text=True))
    assert no_net == before, f"시트가 밖으로 나가려 했다: {no_net[len(before):]}"
    assert TS.NOT_UPLOADED in main and 'data-role="sheet-fee-unknown"' not in main and TS.FEE_WARNING not in main
    assert 'data-hold=""' in main and 'data-ready="0"' in main                  # 필수 항목은 여전히 확인 필요
    price = _row(main, "price")
    shown = int(re.search(r'id="hsValue-price"[^>]*>(\d+)</pre>', price).group(1))
    assert shown == TS.ceil_to_unit(prepared[0]["price"]) and shown >= prepared[0]["price"] and shown % 10 == 0
    assert 'data-check="pass"' in price and prepared[0]["at_kst"] in price
    # 「통과」가 무엇을 확인한 것인지 — 운영자가 넣은 한 값(10%)이고, 노출수수료까지 합친 값이어야 하며, 톡딜은 맡지 않는다.
    assert "수수료율 10% 한 값" in price and "기본수수료와 노출수수료를 합친 값" in price and "톡딜 수수료는 들어 있지 않아요" in price
    note = ready[ready.index('data-role="hand-fee-note"'):][:600]
    assert "기본수수료와 노출수수료를 합친 값" in note and "톡딜" in note and "%" not in note
    assert ">아직 등록 안 됨<" in main and "직접 올렸어요" in main

    ok = c.post(f"/seller/markets/hand/{MID}/listed", data={"item_id": item_id, "product_no": "5012345678"})
    assert ok.status_code == 200
    after = _main(ok.get_data(as_text=True))
    assert 'data-role="hand-listed"' in after and "5012345678" in after and "마켓에서 확인한 값은 아니에요" in after
    assert ML.load(IDS, shared=False, sheet=False) == []                       # 「직접 등록」은 등록 목록의 줄이 아니다
    assert [r["product_no"] for r in ML.hand_rows(IDS, MID)["listed"]] == ["5012345678"]
    assert MID not in {s["market"] for s in mc.all_status(SELLER)} and not mc.is_connected(SELLER, MID)
    listed = _main(c.get(f"/seller/markets/hand/{MID}/sheet?item_id={item_id}").get_data(as_text=True))
    assert 'data-role="sheet-listed"' in listed and "5012345678" in listed and "판매중" not in listed
    for other in ("gmarket", "auction"):                                        # 다른 마켓 기록이 되지 않는다
        assert ML.hand_rows(IDS, other) == {"prepared": [], "listed": []}

    fixed = c.post(f"/seller/markets/hand/{MID}/number", data={"item_id": item_id, "product_no": "5099999999"})
    assert fixed.status_code == 200
    assert [r["product_no"] for r in ML.hand_rows(IDS, MID)["listed"]] == ["5099999999"]
    gone = c.post(f"/seller/markets/hand/{MID}/remove", data={"item_id": item_id, "kind": "listed"})
    assert gone.status_code == 200 and ML.hand_rows(IDS, MID)["listed"] == []


def test_prepared_price_is_rechecked_when_the_fee_changes(app, fee, store, monkeypatch):
    from src.seller_console import my_listings as ML
    item_id = _item(store)
    c = _seller(app)
    assert c.post(f"/seller/markets/hand/{MID}/prepare", data={"item_id": item_id}).status_code == 200
    monkeypatch.setenv(FEE_ENV, "60")                                           # 준비한 뒤 수수료율이 크게 올랐다
    main = _main(c.get(f"/seller/markets/hand/{MID}/sheet?item_id={item_id}").get_data(as_text=True))
    assert 'data-role="sheet-stale"' in main and 'data-hold="stale_price"' in main
    assert 'id="hsValue-price"' not in main                                     # 예전 판매가를 보이지 않는다
    held = c.post(f"/seller/markets/hand/{MID}/listed", data={"item_id": item_id, "product_no": "777"})
    assert held.status_code == 409 and ML.hand_rows(IDS, MID)["listed"] == []
    monkeypatch.delenv(FEE_ENV)                                                 # 수수료율이 다시 모르는 값이 됐다
    unknown = _main(c.get(f"/seller/markets/hand/{MID}/sheet?item_id={item_id}").get_data(as_text=True))
    assert 'data-hold="fee_unknown"' in unknown and 'id="hsValue-price"' not in unknown


def test_not_counted_on_home_or_market_screens(app, fee, store):
    """직접 등록한 톡스토어 상품은 홈 · 마켓 현황의 등록 건수 · 판매중 · 연결 수 어디에도 들어가지 않는다."""
    from src.seller_console import my_listings as ML
    c = _seller(app)
    before = {p: c.get(p).get_data(as_text=True) for p in ("/seller/markets", "/seller/markets/connect")}
    item_id = _item(store)
    assert c.post(f"/seller/markets/hand/{MID}/prepare", data={"item_id": item_id}).status_code == 200
    assert c.post(f"/seller/markets/hand/{MID}/listed", data={"item_id": item_id, "product_no": "5012345678"}).status_code == 200
    assert ML.load(IDS, shared=False, sheet=False) == []
    for path, old in before.items():
        new = c.get(path).get_data(as_text=True)
        assert "5012345678" not in new, path
        assert new.count("pc-badge-on") == old.count("pc-badge-on"), path       # 「연결됨」 배지가 늘지 않는다
        assert new.count("연결됨") == old.count("연결됨"), path


# ── 공개 페이지 ───────────────────────────────────────────────────────────────────────────────────
def test_public_page_still_says_api_approval_needed(app):
    from src.public_site import views as pub
    assert LABEL in pub.MARKETS_SOON and LABEL in pub.MARKETS_NEED_API and LABEL not in pub.MARKETS_LIVE
    html = app.test_client().get("/").get_data(as_text=True)
    assert f'data-role="market-soon">{LABEL} <span>마켓 승인 필요</span>' in html
    assert f'data-role="market-live">{LABEL}' not in html and "shopping-seller.kakao.com" not in html


# ── 영어 화면 ─────────────────────────────────────────────────────────────────────────────────────
def test_english_screens_stay_english(app, fee, store):
    item_id = _item(store)
    c = _seller(app, "en")
    entry = i18n_screens.entry(ONE)
    first = c.get(f"/seller/markets/connect/{MID}").get_data(as_text=True)
    assert check_english_screen(first, entry, [TITLE]) == []
    assert "Kakao TalkStore" in first and "integration agency" in first and "View listing sheet" in first
    assert "Kakao has not allowed automatic listing yet." in first and "base fee and the exposure fee combined" in first
    assert "only sellers with a business registered in Korea" in first and "separate permission from Kakao" in first
    assert c.post(f"/seller/markets/hand/{MID}/prepare", data={"item_id": item_id}).status_code == 200
    sheet = c.get(f"/seller/markets/hand/{MID}/sheet?item_id={item_id}").get_data(as_text=True)
    assert check_english_screen(sheet, entry, [TITLE, DETAIL]) == []
    assert "Kakao TalkStore listing sheet" in sheet and "Not uploaded yet — list it yourself in the TalkStore seller center" in sheet
    assert "Needs review" in sheet and "Passed" in sheet and "₩" in sheet and "at most 70 characters" in sheet
    assert "Choose the category yourself in the seller center after the 2026-12-30 category change" in sheet
    assert "single fee rate the operator set, 10%" in sheet and "does not include the TalkDeal fee" in sheet
    assert "confirmed from the Kakao Shopping API documentation" in sheet and "has no options" in sheet
    for path, ep in (("/seller/markets/connect", "seller_console.markets_connect"), ("/seller/markets", "seller_console.markets_overview")):
        page = c.get(path).get_data(as_text=True)
        assert check_english_screen(page, i18n_screens.entry(ep), [TITLE] if TITLE in page else []) == [], path
        assert "Kakao TalkStore" in page and "integration agency" in page


def test_english_sheet_without_a_fee_rate(app, store):
    item_id = _item(store)
    page = _seller(app, "en").get(f"/seller/markets/hand/{MID}/sheet?item_id={item_id}").get_data(as_text=True)
    assert check_english_screen(page, i18n_screens.entry(ONE), [TITLE, DETAIL]) == []
    assert "Fee rate not set — check the fee before you fix the selling price" in page
    assert "base fee plus an exposure fee" in page and "Open the TalkStore seller center (new tab)" in page


# ── 검수에서 나온 결함 ────────────────────────────────────────────────────────────────────────────
def test_state_line_says_only_what_is_known_in_both_languages(app, store):
    """톡스토어는 「승인이 없다」까지만 — 한국어와 영어가 같은 말을 한다. 지마켓 · 옥션도 같은 식으로 말한다."""
    m = registry.get(MID)
    assert m.state_line == "카카오가 아직 자동 등록을 허락하지 않았어요." and "기다리" not in m.state_line + m.why
    assert registry.get("gmarket").state_line == registry.get("auction").state_line == "지마켓 · 옥션이 아직 자동 등록을 허락하지 않았어요."
    for path in ("/seller/markets", "/seller/markets/connect", f"/seller/markets/connect/{MID}"):
        ko = _seller(app).get(path).get_data(as_text=True)
        en = _seller(app, "en").get(path).get_data(as_text=True)
        assert "카카오가 아직 자동 등록을 허락하지 않았어요." in ko and "Kakao has not allowed automatic listing yet." in en, path
    gmarket = _main(_seller(app).get("/seller/markets/connect/gmarket").get_data(as_text=True))
    assert "지마켓 · 옥션이 아직 자동 등록을 허락하지 않았어요." in gmarket and "기다리는 중" not in gmarket and 'data-role="hand-fee-note"' not in gmarket


def test_known_fee_says_what_the_single_rate_must_cover(monkeypatch):
    opts = [{"label": "빨강", "sell_krw": 41240}, {"label": "파랑", "sell_krw": 52000}]
    for env, want in (("13", "13"), ("10.50", "10.5"), ("20", "20")):
        monkeypatch.setenv(FEE_ENV, env)
        note = TS.build(_product(), MID, price_krw=41240, fee_known=True)["rows"][1]["notes"][-1]
        assert "기본수수료와 노출수수료를 합친 값" in note["text"] and "톡딜 수수료는 들어 있지 않아요" in note["text"]
        assert note["params"] == {"pct": want}, env
        both = TS.build(_product(), MID, price_krw=41240, fee_known=True, options=opts)["rows"]
        assert both[2]["key"] == "option_prices" and both[1]["notes"][-1]["params"] == {"pct": want}   # 옵션별 값일 때도
    monkeypatch.delenv(FEE_ENV)                                                 # 값을 못 읽으면 숫자를 지어내지 않는다
    note = TS.build(_product(), MID, price_krw=41240, fee_known=True)["rows"][1]["notes"][-1]
    assert note["params"] == {} and "%" not in note["text"] and "합친 값" in note["text"]
    for sheet in (TS.build(_product(), MID, price_krw=41240, fee_known=False),           # 모를 때 · 값이 안 보일 때는 없다
                  TS.build(_product(), MID, price_krw=41240, fee_known=True, stale=True),
                  TS.build(_product(), MID, fee_known=True)):
        assert not any("합친 값" in n["text"] for n in sheet["rows"][1]["notes"])


def test_rules_say_where_they_come_from_and_options_are_not_forced():
    assert "카카오 쇼핑 API 문서" in TS.RULES[0] and "확인 필요" in TS.RULES[0]
    assert not any(line.endswith("필수 항목이에요.") for line in TS.RULES)
    assert "카카오 쇼핑 API 문서" in next(line for line in TS.RULES if "필수" in line)
    none = {r["key"]: r for r in TS.build(_product(), MID, fee_known=True)["rows"]}["option"]["check"]
    assert none["status"] == TS.UNKNOWN and none["text"].startswith("확인 필요") and "필수" not in none["text"]
    for empty in ([], None, "x", [None, "빨강"]):
        got = {r["key"]: r for r in TS.build(_product(options=empty), MID, fee_known=True)["rows"]}["option"]["check"]
        assert "필수" not in got["text"], empty
    has = {r["key"]: r for r in TS.build(_product(options=[{"label": "빨강"}]), MID, fee_known=True)["rows"]}["option"]["check"]
    assert has["status"] == TS.UNKNOWN and "카카오 쇼핑 API 문서 기준으로 필수 항목" in has["text"]


def test_sheet_page_for_a_product_without_options(app, fee, store):
    item_id = _item(store)
    main = _main(_seller(app).get(f"/seller/markets/hand/{MID}/sheet?item_id={item_id}").get_data(as_text=True))
    option = _row(main, "option")
    assert "확인 필요" in option and "필수" not in option and "옵션이 없어요" in option
    assert "카카오 쇼핑 API 문서에서 확인한 것이에요" in main and "옵션은 필수 항목이에요" not in main
