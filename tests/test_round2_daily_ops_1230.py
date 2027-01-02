"""tests/test_round2_daily_ops_1230.py — 12-30 사용성 2차(매일 쓰는 화면) 16 · 18~28.

주문·가격·정산·등록 기록처럼 매일 여는 화면에서 확인된 결함을 고친 것을 잠근다:
눌러도 경고만 뜨는 「상태 관리」(16) · 세로로 꺾인 가격 규칙 제목(18) · 수수료를 알아 와도 적을 칸이 없던 계산기(19) ·
맨 아래에만 있던 일괄 처리 단추(20) · 폰 카드에서 잘리는 상품명(21) · 상품명이 없는 순이익 표(22) ·
누를 것이 없는 반려 줄(23) · 줄마다 「—」였던 상품번호(24) · 판매자 화면의 개발 용어(25) ·
한 일이 없는데 「조회 완료」(26) · 복사 단추 없는 운송장(27) · 화면마다 다른 마켓 이름(28).

동작은 Flask 시험 클라이언트로, 문구·배치는 템플릿·CSS·화면 스크립트로 본다(파이썬 소스는 글자로 읽지 않는다).
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TPL = ROOT / "src" / "seller_console" / "templates"
LOCALE = ROOT / "src" / "seller_console" / "locale" / "en"
CSS = (ROOT / "src" / "static" / "app.css").read_text(encoding="utf-8")
ORDERS_JS = (ROOT / "src" / "seller_console" / "static" / "orders.js").read_text(encoding="utf-8")
SELLER = "r2d-seller"
LONG_TITLE = "SPORTLINK 3in1 스마트워치 호환 충전 거치대 무선 고속 충전 블랙 실리콘 스트랩 포함 44mm"


def _t(name: str) -> str:
    return (TPL / name).read_text(encoding="utf-8")


def _rule(selector: str) -> str:
    """`selector { … }` 의 안쪽(같은 선택자가 여러 번이면 이어 붙인다)."""
    found = re.findall(re.escape(selector) + r"\s*\{([^}]*)\}", CSS)
    assert found, f"CSS 규칙 없음: {selector}"
    return " ".join(found)


@pytest.fixture()
def seller(monkeypatch):
    """마켓을 하나도 연결하지 않은 일반 판매자(로그인 게이트 ON)."""
    from src.order_webhook import app  # noqa: F401
    from src.seller_console import market_credentials as mc, views
    monkeypatch.setenv("ADMIN_EMAILS", "owner@example.com")
    monkeypatch.setenv("ADMIN_USER_IDS", "owner-1")
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "1")
    for k in ("COUPANG_ACCESS_KEY", "COUPANG_SECRET_KEY", "COUPANG_VENDOR_ID", "ELEVENST_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(views, "_AUTH_ENABLED", True)
    monkeypatch.setattr(mc, "_load_all", lambda sid: {})
    from tests.test_z7_orders_scope import _client
    return _client(SELLER, "r2d@example.com")


@pytest.fixture()
def orders_mem(monkeypatch):
    from src.seller_console.orders import sheets_adapter as oa
    monkeypatch.setattr(oa, "_pg_orders", lambda: None)
    oa._MEM.rows[:] = []
    yield oa._MEM
    oa._MEM.rows[:] = []


def _order(order_id, status="paid", marketplace="coupang", *, titles=(LONG_TITLE,), **over):
    from tests.test_z7_orders_scope import _row
    row = _row(order_id, SELLER, status, marketplace)
    row["placed_at"] = row["paid_at"] = "2026-12-15T03:00:00"
    row["items_json"] = json.dumps([{"sku": f"S{i}", "title": t, "qty": 1, "unit_price_krw": "39000", "options": {}}
                                    for i, t in enumerate(titles)], ensure_ascii=False)
    row.update(over)
    return row


def _order_row(html: str, order_id: str) -> str:
    """주문 목록에서 그 주문의 줄(<tr>…</tr>)."""
    at = html.index(f'data-order-row="coupang::{order_id}"')
    return html[at:html.index("</tr>", at)]


def _listing(title="캔버스 토트백 베이지"):
    """수집 상품 하나에 등록 기록 3건(반려 · 판매중 · 등록 실패)을 붙인다 — 화면이 읽는 진짜 길 그대로."""
    from src.seller_console import collect_history_store as ch
    got = ch.append(source="extension", url="https://www.example-shop.com/products/canvas-tote", title=title,
                    image="https://cdn.example-shop.com/a.jpg", price="58.00", currency="USD", seller_id=SELLER,
                    extra={"title_ko": title, "images": ["https://cdn.example-shop.com/a.jpg"]})
    item_id = got if isinstance(got, str) else got["id"]
    now = datetime.now(timezone.utc).isoformat()

    def _apply(extra):
        extra["uploaded"] = [
            {"market": "coupang", "product_id": "16445", "at": now, "review": {"state": "rejected", "comment": "", "checked_at": now}},
            {"market": "smartstore", "product_id": "13838", "at": now, "review": {"state": "approved", "checked_at": now}}]
        extra["upload_fails"] = [{"market": "elevenst", "reason": "대표 사진이 너무 작아요", "at": now}]
    assert ch.merge_extra(str(item_id), _apply, seller_ids={SELLER})
    return str(item_id)


# ── 16: 다음 상태가 없는 주문에는 「상태 관리」를 그리지 않는다 ───────────────────

def test_finished_orders_have_no_dead_status_button(seller, orders_mem):
    orders_mem.upsert_rows([_order("R2D-PAID", "paid"), _order("R2D-CANCEL", "canceled"),
                            _order("R2D-RETURN", "returned"), _order("R2D-EXCH", "exchanged"),
                            _order("R2D-SHIP", "shipped", courier="CJ대한통운", tracking_no="508600000005")])
    html = seller.get("/seller/orders").get_data(as_text=True)
    for order_id in ("R2D-CANCEL", "R2D-RETURN", "R2D-EXCH"):
        row = _order_row(html, order_id)
        assert "openStatusPrompt(" not in row and "상태 관리" not in row, order_id
        assert 'data-role="order-done">처리 끝난 주문</small>' in row and "더보기</button>" in row, order_id
    for order_id in ("R2D-PAID", "R2D-SHIP"):
        row = _order_row(html, order_id)
        assert row.count("openStatusPrompt(") == 2 and "처리 끝난 주문" not in row, order_id   # 줄 단추 + 더보기 안


def test_status_button_list_matches_the_script_and_fallback_is_one_sentence():
    keys = re.search(r"const STATUS_TRANSITIONS = \{(.*?)\};", ORDERS_JS, re.S).group(1)
    in_script = set(re.findall(r"^\s*(\w+):", keys, re.M))
    in_page = set(re.findall(r"'(\w+)'", re.search(r"set _next_ok = \((.*?)\)", _t("orders.html")).group(1)))
    assert in_script == in_page == {"new", "paid", "preparing", "shipped", "delivered", "refund_requested"}
    assert "가능한 다음 상태가 없습니다" not in ORDERS_JS and "다른 주문을 선택하세요" not in ORDERS_JS
    assert "상태인 주문은 상태를 더 바꿀 수 없어요." in ORDERS_JS


# ── 20: 고른 건수 · 단추 · 못 누르는 이유가 한 띠에 있고, 고르면 화면 아래에 붙는다 ──────

def test_bulk_bar_holds_count_buttons_and_reason_together(seller, orders_mem):
    orders_mem.upsert_rows([_order("R2D-PAID", "paid")])
    html = seller.get("/seller/orders").get_data(as_text=True)
    bar = html[html.index('id="ordersBulkBar"'):]
    bar = bar[:bar.index("</section>")]
    for hook in ('id="bulkSelectionCount"', 'id="bulkShipButton"', 'id="bulkStatusButton"', 'id="bulkActionHint"'):
        assert hook in bar and html.count(hook) == 1, hook
    assert "주문을 고르면 한꺼번에 처리할 수 있어요." in bar
    assert 'getElementById("ordersBulkBar")?.classList.toggle("od-bulk-on", selectedOrders.length > 0)' in ORDERS_JS
    stuck = _rule(".od-page .od-list > .op-card-foot.od-bulk-on")
    assert "position: sticky" in stuck and "bottom: calc(var(--kgp-tabbar-h, 0rem) + env(safe-area-inset-bottom))" in stuck
    assert "background: var(--bg)" in stuck
    assert _rule(".od-bulk-hint") and _rule(".od-done") and _rule(".od-bulk") and _rule(".od-bulk-rest")
    # 붙은 띠의 안내는 폭과 상관없이 단추 아래 제 줄을 쓴다(태블릿 폭에서 단추 사이에 끼어 네 줄로 접히지 않게)
    own_row = _rule(".od-page .od-list > .op-card-foot.od-bulk-on > .od-bulk-hint")
    assert "order: 9" in own_row and "flex-basis: 100%" in own_row
    before_phone = CSS[CSS.index(".od-bulk-hint {"):]
    assert before_phone.index(".op-card-foot.od-bulk-on > .od-bulk-hint") < before_phone.index("@media (max-width: 767.98px)")


# ── 21: 폰 카드에서 상품명은 한 줄을 통째로 쓰고 세 줄까지 보인다 ──────────────────

def test_phone_order_card_gives_the_product_name_a_full_row():
    assert """data-label="{{ tx('상품') }}" class="od-product\"""" in _t("orders.html")
    phone = CSS[CSS.index("/* 주문(21)"):]
    phone = phone[:phone.index("\n}")]
    assert ".od-page table.table-cards > tbody > tr > td.od-product[data-label] { flex: 1 1 100%; }" in phone
    assert ".od-page table.table-cards > tbody > tr > td.od-product[data-label]::before { content: none; }" in phone
    assert ".od-page .table-cards .od-item { -webkit-line-clamp: 3; }" in phone
    head = CSS[:CSS.index("/* 주문(21)")]
    assert head.rstrip().rsplit("@media", 1)[1].lstrip().startswith("(max-width: 767.98px)")   # PC 표 규칙은 그대로


# ── 18: 가격 규칙 머리말 — 제목은 한 줄 전체, 밖에는 주행동과 미리보기만 ──────────────

def test_pricing_rules_header_keeps_title_wide_and_folds_links(seller):
    html = seller.get("/seller/pricing/rules").get_data(as_text=True)
    head = html[html.index('<h1 class="h4 mb-0 fw-bold">가격 규칙</h1>') - 200:html.index('<hr class="pc-hairline mb-4">')]
    assert '<div class="w-100">' in head and "col-12 col-lg" not in head
    outside, menu = head.split('<div popover id="prMore" class="pr-menu">')
    assert outside.count("btn-primary") == 1 and "+ 새 규칙</button>" in outside and 'id="btnSimulate"' in outside
    assert 'popovertarget="prMore" data-role="pricing-more">더보기</button>' in outside and "<a " not in outside[outside.index("op-actions"):]
    assert 'href="/seller/pricing/competitors"' in menu and 'href="/seller/pricing/fx-impact"' in menu
    assert "값 맞추기" not in head                                   # 일반 판매자에게는 관리자 길이 없다
    tpl = _t("pricing_rules.html")
    more = tpl[tpl.index('<div popover id="prMore"'):tpl.index("</div>\n  </div>", tpl.index('<div popover id="prMore"'))]
    for kept in ('href="/seller/pricing/history"', 'href="/seller/admin/smartstore-relist"', 'href="/seller/admin/coupang-sale"',
                 "{% if owner_store_ok %}", "{% if is_admin %}", 'popovertargetaction="hide">닫기</button>'):
        assert kept in more, kept                                     # 메뉴에 없는 길은 「더보기」 안에 남긴다
    assert "display: grid" in _rule(".pr-menu:popover-open") and "min-height: var(--touch-min)" in _rule(".pr-menu .btn")


# ── 19: 수수료를 모르는 마켓은 직접 적은 수수료율로 계산해 볼 수 있다 ───────────────

@pytest.fixture()
def fees(monkeypatch):
    """쿠팡만 수수료를 아는 서버."""
    import src.price as price
    monkeypatch.setattr(price, "commission_pct", lambda market: (Decimal("10.8"), "") if market == "coupang" else (None, "모름"))


def _compare(client, **over):
    body = {"buy_price": 100, "currency": "KRW", "qty": 1, "forwarder_fee": 0, "international_shipping": 0,
            "domestic_shipping": 3000, "customs_rate": 0, "target_margin_pct": 25, "fx_override": 1,
            "marketplaces": ["coupang", "smartstore", "11st", "kohganemultishop", "shopify"]}
    body.update(over)
    r = client.post("/seller/pricing/compare", json=body)
    assert r.status_code == 200, r.get_data(as_text=True)
    return {x["marketplace"]: x for x in r.get_json()["results"]}


def test_typed_fee_is_used_only_where_the_fee_is_unknown(seller, fees):
    plain = _compare(seller)
    assert plain["coupang"]["fee_known"] and not plain["coupang"]["fee_manual"]
    assert not plain["smartstore"]["fee_known"] and plain["smartstore"]["commission_pct"] is None and not plain["smartstore"]["fee_manual"]
    got = _compare(seller, commissions={"smartstore": 5.5, "coupang": 1})
    assert got["smartstore"]["fee_known"] and got["smartstore"]["fee_manual"] and got["smartstore"]["commission_pct"] == 5.5
    assert got["smartstore"]["recommended_price"] > 0
    assert got["coupang"]["commission_pct"] == 10.8 and not got["coupang"]["fee_manual"]      # 확인된 수수료는 덮어쓰지 않는다
    assert not got["11st"]["fee_known"] and not got["11st"]["fee_manual"]                     # 적지 않은 마켓은 그대로 「모름」
    assert _compare(seller) == plain                                                           # 적은 값은 저장되지 않는다


@pytest.mark.parametrize("bad", [0, 100, 250, -3, "abc", "", None, True, "NaN", "Infinity", [5], {"v": 5}])
def test_out_of_range_typed_fee_is_ignored(seller, fees, bad):
    got = _compare(seller, commissions={"smartstore": bad, "nomarket": 5})
    assert not got["smartstore"]["fee_known"] and not got["smartstore"]["fee_manual"] and "nomarket" not in got
    assert _compare(seller, commissions="5")["smartstore"]["fee_known"] is False


def test_calculator_card_has_a_fee_box_and_labels_typed_fee():
    page = _t("pricing_console.html")
    for text in ("'내 수수료율(%)'", "'이 값으로 계산'", "'직접 적은 수수료 '", "'0보다 크고 100보다 작은 숫자를 적어 주세요.'",
                 "저장되지 않아요.", "commissions: Object.fromEntries(", "내 수수료율을 아직 몰라요"):
        assert text in page, text
    assert "button.className = 'btn btn-ghost';" in page               # 주황 주행동은 「비교 계산」 하나
    for selector in (".pr-fee-row > .form-control", ".pr-fee-row > .btn"):
        assert "min-height: var(--touch-min)" in _rule(selector), selector


# ── 22: 순이익 표 — 주문번호가 주문으로 가고, 그 아래 상품명이 보인다 ───────────────

def test_settlement_rows_show_product_name_and_link_to_the_order(seller, orders_mem):
    orders_mem.upsert_rows([_order("R2D-NOCOST", "paid", titles=(LONG_TITLE, "둘째 상품")),
                            _order("R2D-DONE", "paid", titles=("캔버스 토트백 베이지",), landed_cost_krw="21000")])
    html = seller.get("/seller/settlement?month=2026-12").get_data(as_text=True)
    for order_id, title in (("R2D-NOCOST", LONG_TITLE), ("R2D-DONE", "캔버스 토트백 베이지")):
        at = html.index(f'search={order_id}">{order_id}</a>')
        cell = html[html.rindex("<th", 0, at):html.index("</th>", at)]
        assert 'class="st-id"' in cell and f'<a class="st-link" href="/seller/orders?marketplace=coupang&amp;search={order_id}">' in cell
        assert f'<span class="st-title"><span class="st-title-t">{title}</span>' in cell, order_id
    assert '<span class="st-title-n">외 1건</span>' in html and html.count('class="st-title-n"') == 1
    assert "순이익을 계산한 주문 1건" in html and "원가 적으러 가기" in html
    en = json.loads((LOCALE / "settlement.json").read_text(encoding="utf-8"))
    assert en["외 {n}건"] == {"one": "+{n} more item", "other": "+{n} more items"}
    assert "-webkit-line-clamp: 1" in _rule(".st-title-t") and "text-transform: none" in _rule(".st-title")
    assert "title=" not in _t("settlement.html")                      # 손가락으로는 title 을 못 읽는다(이 화면의 계약)


# ── 23: 등록 기록 — 상품명과 반려 · 실패 줄에서 고치러 갈 수 있다 ─────────────────

def test_listing_history_rows_lead_to_the_product(seller):
    item_id = _listing("R2D 등록 기록 상품")
    html = seller.get("/seller/listing/history?days=0").get_data(as_text=True)
    edit = f'href="/seller/collect/preview/{item_id}"'
    assert html.count(f'<a class="lh-link" {edit}>R2D 등록 기록 상품</a>') == 3             # 반려 · 판매중 · 실패 줄의 상품명
    assert html.count(f'<a class="lh-link" data-role="lh-fix" {edit}>고쳐서 다시 올리기</a>') == 2   # 반려 + 등록 실패만
    live = seller.get("/seller/listing/history?days=0&state=sale").get_data(as_text=True)
    assert "R2D 등록 기록 상품" in live and 'data-role="lh-fix"' not in live


def test_listing_history_row_without_item_goes_to_reject_list(seller, monkeypatch):
    from src.seller_console import my_listings, views
    row = {"at": datetime.now(timezone.utc).isoformat(), "at_kst": "방금", "store": "coupang", "store_name": "쿠팡", "market": "coupang",
           "bucket": "rejected", "title": "R2D 장부 상품", "product_no": "9001", "product_id": "9001", "tone": "danger",
           "word": "승인반려", "reason": "쿠팡이 사유를 보내지 않았어요", "sku": "", "item_id": ""}
    monkeypatch.setattr(views, "_my_listings", lambda **k: [dict(row)])
    monkeypatch.setattr(my_listings, "failures", lambda *a, **k: [])
    html = seller.get("/seller/listing/history?days=0").get_data(as_text=True)
    assert '<td class="cardcell-title">R2D 장부 상품</td>' in html                          # 번호가 없으면 글자 그대로
    assert '<a class="lh-link" data-role="lh-fix" href="/seller/sourcing/reject-watch">승인 반려 보기</a>' in html
    phone = CSS[CSS.index(".lh-fix { min-width: 0; }"):]
    assert ".lh-link { display: inline-flex; align-items: center; min-height: var(--touch-min); }" in phone[:phone.index("/* 장부")]
    assert "table.table-cards > tbody > tr > td.lh-state > .lh-fix { flex: 0 0 100%; }" in phone


# ── 24: 마켓 현황의 「상품번호」는 마켓 상품번호다 ────────────────────────────────

def test_markets_table_shows_market_product_number(seller):
    _listing("R2D 마켓 현황 상품")
    html = seller.get("/seller/markets").get_data(as_text=True)
    table = html[html.index('id="productTableBody"'):]
    table = table[:table.index("</tbody>")]
    assert '<td data-label="상품번호"><code class="small">16445</code></td>' in table
    assert '<td data-label="상품번호"><code class="small">13838</code></td>' in table
    assert 'data-label="SKU"' not in html
    found = seller.get("/seller/markets?search=16445").get_data(as_text=True)                 # 검색 칸 안내대로 이 번호로 찾아진다
    found = found[found.index('id="productTableBody"'):]
    assert "R2D 마켓 현황 상품" in found[:found.index("</tbody>")]
    assert "R2D 마켓 현황 상품" not in seller.get("/seller/markets?search=99999999").get_data(as_text=True)
    tpl = _t("markets.html")
    assert "item.sku" not in tpl and "{{ item.product_no or item.product_id }}" in tpl and "{{ tx('확인 전') }}" in tpl


# ── 25: 자동 등록이 안 되는 마켓 안내에 개발 용어가 없다 ───────────────────────────

def test_hand_market_lines_use_plain_words(seller):
    from src.markets import registry
    from src.order_webhook import app
    from src.seller_console import views
    esm, kakao = "지마켓 · 옥션이 아직 자동 등록을 허락하지 않았어요.", "카카오가 아직 자동 등록을 허락하지 않았어요."
    assert registry.get("gmarket").state_line == registry.get("auction").state_line == esm
    assert registry.get("talkstore").state_line == kakao

    class _Entry:
        state_line = ""

        def __init__(self, state):
            self.state = state
    with app.test_request_context("/seller/markets"):
        waiting = views._hand_state_line(_Entry(registry.STATE_REVIEW))
        no_way = views._hand_state_line(_Entry("other"))
    assert (waiting, no_way) == ("마켓의 자동 등록 허락을 기다리는 중이에요.", "이 마켓은 자동 등록 길이 없어요.")
    for name in ("markets.json", "markets_connect.json"):
        cat = json.loads((LOCALE / name).read_text(encoding="utf-8"))
        for line in (esm, kakao, waiting, no_way):
            assert cat[line] and "API" not in cat[line], (name, line)
        assert not [k for k in cat if "API 이용 승인" in k or "자동 등록용 API" in k], name
    for path in ("/seller/markets", "/seller/markets/connect"):
        html = seller.get(path).get_data(as_text=True)
        card = html[html.index('data-role="hand-markets"'):]
        card = card[:card.index("</section>")]
        assert esm in card and kakao in card and "API" not in card and "(ESM)" not in card, path


# ── 26: 경쟁사가 없으면 「전체 가격 조회」가 없고, 한 일이 없으면 완료라고 하지 않는다 ──────

def test_competitors_empty_screen_has_no_scan_button(seller):
    html = seller.get("/seller/pricing/competitors").get_data(as_text=True)
    assert 'onclick="monitorNow()"' not in html and "전체 가격 조회" not in html
    assert html.count('data-bs-target="#createModal">+ 경쟁사 추가</button>') == 1
    tpl = _t("pricing_competitors.html")
    assert '{% if targets %}<button type="button" class="btn btn-ghost btn-sm" data-scan onclick="monitorNow()">' in tpl
    zero = tpl.index("if (cap === 0 && skip === 0) {")
    assert "pcToast('조회할 경쟁사 상품이 없어요. 먼저 추가해 주세요.', 'warning');" in tpl[zero:zero + 200]
    assert zero < tpl.index("조회 완료: ${cap}건 확인")


# ── 27: 운송장 번호는 눌러서 복사하고, 주문번호는 보통 링크다 ───────────────────────

def test_tracking_list_copies_the_number_and_links_the_order(seller, orders_mem):
    orders_mem.upsert_rows([_order("R2D-SHIP", "shipped", courier="CJ대한통운", tracking_no="508600000005"),
                            _order("R2D-NONO", "shipped")])
    html = seller.get("/seller/shipping/tracking").get_data(as_text=True)
    assert html.count("data-copy-tracking=") == 1                      # 번호가 있는 줄에만(아래 스크립트의 선택자는 대괄호로 쓴다)
    assert '<button type="button" class="btn btn-ghost btn-sm" data-copy-tracking="508600000005"' in html and ">번호 복사</button>" in html
    assert "CJ대한통운 · 508600000005" in html and "택배사 미확인 · 번호 미등록" in html
    for order_id in ("R2D-SHIP", "R2D-NONO"):
        assert f'<a class="os-link" href="/seller/orders?marketplace=coupang&amp;search={order_id}">{order_id}</a>' in html
    assert "navigator.clipboard.writeText(button.dataset.copyTracking)" in html and "say('복사했어요')" in html
    assert "배송 조회</a>" not in html                                  # 확인 안 된 택배사 주소를 지어 달지 않는다
    assert re.search(r'<span class="os-track-actions">\s*<button [^>]*data-copy-tracking=', html)
    assert "min-height: var(--touch-min)" in _rule(".os-link") and "min-height: var(--touch-min)" in _rule(".os-track-actions > .btn")
    returns = seller.get("/seller/returns/inbox").get_data(as_text=True)
    assert "data-copy-tracking" not in returns.split("<script>")[0]


# ── 28: 마켓 이름은 화면마다 같다 ─────────────────────────────────────────────

def test_shopify_is_named_the_same_everywhere(seller):
    html = seller.get("/seller/pricing").get_data(as_text=True)
    assert '<label class="form-check-label" for="mp_shopify">쇼피파이</label>' in html and "shopify: '쇼피파이'," in html
    assert ">Shopify<" not in html
    from src.seller_console import views
    line = views.pv_ready_view({"pv_ready": {"ok": True, "markets": ["shopify", "coupang:a", "coupang:b"]}})["line"]
    assert line == "쇼피파이 · 쿠팡 2"
    assert "'shopify': '쇼피파이'" in _t("pricing_competitors.html")


# ── 새 CSS 는 규칙을 지킨다 ───────────────────────────────────────────────────

def test_new_css_follows_the_house_rules():
    new = CSS[CSS.index("/* ── 12-30 2차 감독 · 매일 쓰는 화면"):]
    for banned in ("border-radius: 50%", "clip-path", "polygon(", "var(--line)", "tabular-nums", "!important", "position: fixed", "transition"):
        assert banned not in new, banned
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", new)                 # 색은 토큰으로만
    used = {"od-bulk", "od-bulk-hint", "od-bulk-rest", "od-done", "pr-menu", "pr-fee", "pr-fee-row", "os-link", "os-track",
            "lh-link", "lh-fix", "lh-state", "st-title", "st-title-t", "st-title-n"}
    for cls in sorted(used):
        assert re.search(r"\." + re.escape(cls) + r"\s*[{,]", CSS), cls       # 템플릿 클래스마다 제 규칙이 있다
