"""영어 1단계 b — 장부 · 정산(/seller/settlement).

가드(`test_i18n_screen_guard.py`)는 씨앗 한 가지 상태(줄이 든 달)만 잰다. 여기서는 그 밖의 상태(빈 달 · 원가 안내가 없는 달 ·
공유 계정의 자사몰 이름 · 달을 잘못 적었을 때 · 주문을 못 읽었을 때)와 이 화면이 새로 들인 규칙 셋을 본다 —
금액은 `won()`(₩12,000) · 빠진 이유는 화면에 낼 때 옮긴다(만든 값은 한국어 그대로) · 내려받는 파일은 한국어 시트 그대로.
그린 응답과 템플릿 · 사전 파일만 읽는다.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from src.seller_console import i18n, i18n_screens
from tests import _i18n_guard as G
from tests import _i18n_seeds as seeds
from tests._i18n_seeds import SENTINEL
from tests.test_i18n_screen_guard import _client, check_english_screen

SRC = Path(__file__).resolve().parents[1] / "src"
EP, PATH = "seller_console.settlement_report", "/seller/settlement?month=2026-12"


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    from src.order_webhook import app as flask_app
    flask_app.config["TESTING"] = True
    return flask_app


def _get(app, lang, path=PATH, **kw):
    r = _client(app, lang, **kw).get(path)
    return r, r.get_data(as_text=True)


def _only(orders, *ids):
    return [o for o in orders if o.to_dict()["order_id"] in ids]


def test_screen_is_registered_english_with_a_seed():
    entry = i18n_screens.entry(EP)
    assert EP in i18n_screens.english_screens() and EP in seeds.SEEDS and not entry["no_data"]
    assert entry["catalogs"] == ("settlement", "market_names") and not entry["scripts"] and not entry["apis"] and entry["islands"] == 0
    assert "<script" not in (SRC / "seller_console/templates/settlement.html").read_text(encoding="utf-8")


def test_seeded_month_reads_in_english(app, monkeypatch):
    plan = seeds.SEEDS[EP](app, monkeypatch)
    r, html = _get(app, "en")
    assert r.status_code == 200 and check_english_screen(html, i18n_screens.entry(EP), plan["sentinels"]) == []
    assert "<title>Ledger &amp; settlement | " in html and '<h1 class="h4 mb-0 fw-bold">Ledger & settlement</h1>' in html
    # 숫자 띠 — 금액은 ₩가 앞에, 건수는 낱말과 함께
    assert re.search(r'<dt class="st-k">Estimated net profit</dt>\s*<dd class="st-v pc-num">₩[\d,]+</dd>', html)
    assert '<span class="st-todo-n pc-num">10<span class="st-unit"> orders</span></span><span class="st-go">Review below</span>' in html
    assert "1 canceled, returned or refund-requested order (₩50,000) is left out of the totals." in html
    assert ">10 orders to review<" in html and ">6 orders with net profit<" in html
    # 마켓 이름은 정한 영어 이름으로, 주문번호(사용자 데이터)는 그대로
    for name in (">Coupang<", ">Naver Smart Store<", ">11st<", ">WooCommerce<", ">Shopify<", '<td role="cell" class="st-mk">Missing</td>'):
        assert name in html, name
    assert f'">{SENTINEL} 1</a><span class="st-title">' in html and f"(order {SENTINEL} 1)" not in html      # 계산한 줄에는 고치러 가는 링크가 없다
    # 손실 줄 — 음수 금액은 부호가 ₩ 앞에
    assert "<strong>-₩15,400</strong>" in html and '<span class="st-loss">Loss</span>' in html and "st-won" not in html
    # 원가 내역
    assert ('<span class="st-cost-i">Goods ₩27,540</span> <span class="st-cost-i">Overseas shipping ₩9,000</span> '
            '<span class="st-cost-i">Duties and VAT ₩0</span>') in html
    assert 'data-label="Selling price"' in html and 'data-label="Cost"' in html and 'data-label="Shipping"' in html
    assert '<small class="st-rate">est. 5.0%</small>' in html
    assert "원" not in G._strip(re.search(r"<main\b.*?</main>", html, re.S).group(0), plan["sentinels"])


REASONS = {
    "NOCOST-1": "No cost on record",
    "KRW-1": "Bought from a store in Korea, so enter what you actually paid",
    "NOFX-1": "No XQZ exchange rate",
    "QTY-1": "Check the order quantity",
    "EMPTY-1": "The order has no product details",
    "SOME-1": "2 of 3 products — No cost on record",
    "NOSALE-1": "Selling price unknown",
    "PART-1": "Partly canceled, so the amount received is unknown",
    "HOLD-1": "Split shipment needs review · Left out of the totals until it is confirmed.",
    "HOLD-2": "Order account needs review · Left out of the totals until it is confirmed.",
}


def test_every_reason_branch_is_english_and_korean_is_untouched(app, monkeypatch):
    """빠진 이유의 갈래 전부 — 영어 화면에서는 영어, 한국어 화면에서는 만든 글자 그대로."""
    from src.seller_console import net_profit
    seeds.patch_settlement(monkeypatch, seeds.settlement_orders())
    html = _get(app, "en")[1]
    rows = {m.group(1): m.group(0) for m in re.finditer(r'<tr role="row" class="st-row[^"]*">.*?</span><a class="st-link" href="[^"]*">([^<]+)</a>.*?</tr>', html, re.S)}
    for oid, english in REASONS.items():
        assert f'<span class="st-why">{english}</span>' in rows[oid], oid
    link = {"NOSALE-1": "Review in Orders", "PART-1": "Review in Orders", "HOLD-1": "Review in Orders", "HOLD-2": "Review in Orders"}
    for oid in REASONS:
        assert f'>{link.get(oid, "Enter cost")}<span class="visually-hidden"> (order {oid})</span></a>' in rows[oid], oid
    ko = _get(app, "ko")[1]
    summary = net_profit.net_profit_summary([o.to_dict() for o in seeds.settlement_orders()], find=seeds.settlement_find)
    made = {r["order_id"]: r["reason"] for r in summary["rows"] if r["reason"]}
    assert set(REASONS) < set(made) and made["SOME-1"] == "상품 3개 중 2개 — 원가 없음" and made["NOFX-1"] == "XQZ 환율 없음"
    for oid in REASONS:
        tail = " · 확인될 때까지 합계에서 빼 두었습니다." if oid.startswith("HOLD") else ""
        assert f'<span class="st-why">{made[oid]}{tail}</span>' in ko, oid
    assert "Left out of the totals" not in ko and "₩" not in ko


def test_reason_is_translated_only_when_shown_on_the_english_screen(app):
    """`display_reason` — 등록된 화면의 영어 모드에서만 옮긴다. 요청 밖 · 한국어 모드 · 다른 화면에서는 받은 글자 그대로."""
    from src.seller_console.net_profit import display_reason
    cases = ("원가 없음", "USD 환율 없음", "상품 4개 중 1개 — JPY 환율 없음", "사전에 없는 이유", "")
    assert [display_reason(c) for c in cases] == list(cases) and display_reason(None) == ""
    with app.test_request_context(PATH, headers={"Cookie": "kgp_lang=ko"}):
        assert [display_reason(c) for c in cases] == list(cases)
    with app.test_request_context("/seller/guide/business", headers={"Cookie": "kgp_lang=en"}):
        assert [display_reason(c) for c in cases] == list(cases)
    with app.test_request_context(PATH, headers={"Cookie": "kgp_lang=en"}):
        assert [display_reason(c) for c in cases] == [
            "No cost on record", "No USD exchange rate", "1 of 4 products — No JPY exchange rate", "사전에 없는 이유", ""]


def test_empty_month_is_english(app, monkeypatch):
    seeds.patch_settlement(monkeypatch, [])
    r, html = _get(app, "en")
    assert r.status_code == 200 and check_english_screen(html, i18n_screens.entry(EP), []) == []
    assert ('<p class="st-empty"><span class="st-empty-t">No orders to total for 2026-12.</span> Pick another month, or check '
            '<a class="st-link" href="/seller/orders">Orders</a> to see whether orders came in.</p>') in html
    assert '<dd class="st-v pc-num">₩0</dd>' in html and '<span class="st-none st-blank">Missing</span>' in html
    assert '<span class="st-todo-n st-none pc-num">0<span class="st-unit"> orders</span></span>' in html
    assert "<table" not in html and "CSV" in html and ">Analytics</a>" in html
    ko = _get(app, "ko")[1]
    assert '<span class="st-empty-t">2026년 12월에는 합계에 넣을 주문이 없습니다.</span> 다른 달을 골라 보시거나,' in ko
    assert '<dd class="st-v pc-num">0<span class="st-unit">원</span></dd>' in ko and "0<span class=\"st-unit\">건</span>" in ko


def test_counts_of_one_use_the_singular(app, monkeypatch):
    orders = seeds.settlement_orders()
    seeds.patch_settlement(monkeypatch, _only(orders, "DONE-2", "HOLD-1", "GONE-1"))
    html = _get(app, "en")[1]
    assert check_english_screen(html, i18n_screens.entry(EP), [SENTINEL]) == []      # 주문번호 아래 상품명(사용자 데이터)
    assert ">1 order to review<" in html and ">1 order with net profit<" in html
    assert '1<span class="st-unit"> order</span>' in html
    assert "The fee for 1 order with an unknown fee rate is estimated from the market’s default rate." in html
    # 보류뿐이면 원가를 적으라는 안내를 붙이지 않는다(한국어 화면과 같은 규칙)
    assert "Check the reason on each row. <a" in html and "enter the cost in Orders" not in html


def test_shared_account_sees_the_own_store_name_in_english(app, monkeypatch):
    """공유 계정에게는 WooCommerce 줄이 자사몰 이름으로 나온다 — 그 이름도 정한 영어 이름으로."""
    from src.seller_console import listing_status
    seeds.patch_settlement(monkeypatch, _only(seeds.settlement_orders(), "DONE-4"))
    monkeypatch.setattr(listing_status, "show_account_names", lambda *a, **k: True)
    html = _get(app, "en")[1]
    assert '<td role="cell" class="st-mk">Kohgane Multishop</td>' in html
    assert check_english_screen(html, i18n_screens.entry(EP), [SENTINEL]) == []
    assert '<td role="cell" class="st-mk">코가네멀티샵</td>' in _get(app, "ko")[1]


def test_error_lines_follow_the_screen_language(app, monkeypatch):
    """달을 잘못 적었을 때 · 주문을 못 읽었을 때의 한 줄 — 이 화면에서는 영어, 한국어 모드는 예전 글자 그대로."""
    from src.seller_console.orders import sync_service
    r, body = _get(app, "en", "/seller/settlement?month=2026-13")
    assert r.status_code == 400 and body == "Enter the settlement month as a year and month."
    r, body = _get(app, "ko", "/seller/settlement?month=2026-13")
    assert r.status_code == 400 and body == "정산 월을 연도와 월로 입력하세요."

    def boom(self, filters=None, limit=50, offset=0):
        raise RuntimeError("store down")
    monkeypatch.setattr(sync_service.OrderSyncService, "list_orders", boom)
    r, body = _get(app, "en")
    assert r.status_code == 503 and body == "Could not load the ledger. Try again in a moment."
    r, body = _get(app, "ko")
    assert r.status_code == 503 and body == "장부를 불러오지 못했습니다. 잠시 후 다시 시도하세요."


def test_downloads_stay_korean_sheets(app, monkeypatch):
    """내려받는 CSV는 화면이 아니라 시트다 — 영어 모드에서도 바이트가 같다(칸 이름 · 이유 글자가 한국어 그대로)."""
    seeds.patch_settlement(monkeypatch, seeds.settlement_orders())
    path = "/seller/settlement/export.csv?month=2026-12"
    en = _client(app, "en").get(path, headers={"Referer": PATH})
    ko = _client(app, "ko").get(path)
    assert en.status_code == 200 and en.get_data() == ko.get_data() and "원가 없음" in en.get_data(as_text=True)
    assert i18n_screens.status("seller_console.settlement_export_csv") == "ko"
    bad = _client(app, "en").get("/seller/settlement/export.csv?month=2026-13", headers={"Referer": PATH})
    assert bad.status_code == 400 and bad.get_data(as_text=True) == "정산 월을 연도와 월로 입력하세요."


def test_catalog_covers_what_the_producers_say():
    """빠진 이유를 만드는 곳이 내는 문장은 전부 사전에 있다 — 보류 사유는 표(SYNC_HOLDS)에서 그대로 읽어 견준다."""
    from src.seller_console.orders.models import SYNC_HOLDS
    cat = json.loads((SRC / "seller_console/locale/en/settlement.json").read_text(encoding="utf-8"))
    for reason in SYNC_HOLDS.values():
        assert reason in cat, reason
    glossary = json.loads((SRC / "seller_console/locale/en/glossary.json").read_text(encoding="utf-8"))
    for ko in ("순이익", "도착원가", "마진율", "미입력", "수수료", "국내배송비", "해외배송비", "관부가세", "판매가"):
        assert cat[ko] == glossary[ko] if ko in cat else glossary[ko], ko
    assert cat["장부·정산"] == glossary["장부·정산"] == "Ledger & settlement"
    assert set(i18n.catalog("settlement")) == set(cat)
