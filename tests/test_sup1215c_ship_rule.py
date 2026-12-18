"""감독 12-15 14:25 편지 1·2 — 「식을 하나로」: 해외배송을 줄별로 잰 줄은 오너 정책 식 · 손해일 때만 27% 값 · 못 잰 줄은 운임 미확인.

차이표(운영 12-15 · 두 가게 판매중): 예전 식의 「기본 운임 12,000원」으로 25% 에 맞춰 둔 줄 가운데, 잰 운임을 넣으면 손해인 줄은
고코스모스 2(알레시 · 이탈리아발 6.4만원) · 셰고가 8(Cloud7 · 가게 운임 6만원)뿐이다. 운임을 어림한 줄(20 USD 추정 · 아마존 가게 최댓값)은 판정하지 않는다.
"""
from decimal import Decimal

import pytest

from src import price as P
from src.services import relist_ledger as RL

FX = {"USDKRW": Decimal("1350"), "EURKRW": Decimal("1470"), "JPYKRW": Decimal("9.0"), "CNYKRW": Decimal("185")}


# ── 정책 식 도착원가 ─────────────────────────────────────────────────────────

def test_landed_cost_is_cost_times_card_fee_plus_the_measured_shipping_when_under_the_duty_line():
    # 13.98 USD × 1,350 × 1.02 = 19,250.46 · 미국 직배송 8.45 USD = 11,407.5원 · 200 USD 아래라 관부가세 0
    got = P.policy_landed_cost_krw(13.98, "USD", 11407.5, fx_rates=FX)
    assert got == Decimal("13.98") * 1350 * Decimal("1.02") + Decimal("11407.5")


@pytest.mark.parametrize("cost,cur,taxed", [(190, "USD", False), (197, "USD", True), (140, "EUR", True), (120, "EUR", False), (15000, "JPY", False), (25000, "JPY", True)])
def test_duty_is_18_percent_only_over_200_usd_for_dollar_goods_and_150_usd_for_the_rest(cost, cur, taxed):
    base = Decimal(str(cost)) * FX[cur + "KRW"] * Decimal("1.02")
    got = P.policy_landed_cost_krw(cost, cur, 0, fx_rates=FX)
    assert got == (base * Decimal("1.18") if taxed else base)


def test_an_import_deposit_shown_on_the_page_replaces_the_computed_duty():
    base = Decimal("300") * 1350 * Decimal("1.02")
    assert P.policy_landed_cost_krw(300, "USD", 10000, duty_krw=99617, fx_rates=FX) == base + 99617 + 10000
    assert P.policy_landed_cost_krw(300, "USD", 10000, duty_krw=0, fx_rates=FX) == base + 10000          # 화면이 0 이라고 했으면 0


def test_negative_shipping_and_unknown_currency_are_refused():
    with pytest.raises(ValueError):
        P.policy_landed_cost_krw(10, "USD", -1, fx_rates=FX)
    with pytest.raises(ValueError):
        P.policy_landed_cost_krw(10, "XXX", 0, fx_rates=FX)


def test_the_sell_price_leaves_exactly_the_target_margin(monkeypatch):
    monkeypatch.setenv("MARKET_COMMISSION_PCT_SMARTSTORE", "15")
    landed = Decimal("100000")
    price = P.policy_sell_price(landed, "smartstore", 27)
    assert round(P.net_margin_pct(price, landed, "smartstore"), 2) == Decimal("27.00")
    assert P.loss_raise_margin_pct() == 27.0


def test_the_loss_target_can_only_be_changed_by_its_own_setting(monkeypatch):
    monkeypatch.setenv("LOSS_RAISE_MARGIN_PCT", "23")
    assert P.loss_raise_margin_pct() == 23.0
    monkeypatch.setenv("LOSS_RAISE_MARGIN_PCT", "스물셋")
    assert P.loss_raise_margin_pct() == 27.0


def test_without_given_rates_the_policy_formula_uses_the_same_rates_as_the_sell_price(monkeypatch):
    """고정 기본값이 아니라 판매가 식의 환율(실시간 우선)을 쓴다 — 유로 원가가 낮게 잡히지 않게."""
    live = {"USDKRW": Decimal("1365.24"), "EURKRW": Decimal("1586.12"), "JPYKRW": Decimal("8.85"), "CNYKRW": Decimal("190")}
    monkeypatch.setattr(P, "sell_fx_rates", lambda: (live, {}))
    assert P.policy_landed_cost_krw(75, "EUR", 64000) == Decimal("75") * Decimal("1586.12") * Decimal("1.02") + 64000


# ── 장부: 운임 실측 조각 ──────────────────────────────────────────────────────

def test_a_ledger_row_carries_measured_shipping_with_how_it_was_measured():
    r = RL.clean_row({"origin_no": "13460931998", "ship_krw": 11407.4, "ship_src": "아마존 직배송", "duty_krw": 0, "updated": "2026-12-15"})
    assert (r["ship_krw"], r["ship_src"], r["duty_krw"], r["updated"]) == (11407, "아마존 직배송", 0, "2026-12-15")


@pytest.mark.parametrize("raw", [{"ship_krw": 9000}, {"ship_krw": -1, "ship_src": "x"}, {"ship_krw": 9_000_000, "ship_src": "x"}, {"ship_krw": "많이", "ship_src": "x"}])
def test_shipping_without_a_source_or_out_of_range_is_not_stored(raw):
    assert RL.clean_row({"origin_no": "13460931998", **raw}) is None


def _idx(*rows):
    return {"or:1346": {r["src"]: r for r in rows}}


def test_the_newest_measured_shipping_is_used_whichever_ledger_piece_brought_it():
    best = RL.find(_idx({"src": "소싱처 실측", "cost": 13.98, "currency": "USD", "updated": "2026-12-15", "url": "https://www.amazon.com/dp/B0B2WTPV67"},
                        {"src": "운임 실측", "ship_krw": 11407, "ship_src": "아마존 직배송", "duty_krw": 0, "updated": "2026-12-15"}),
                   {"channel_no": "1", "origin_no": "1346"})
    assert (best["cost"], best["ship_krw"], best["ship_src"], best["duty_krw"], best["ship_at"]) == (13.98, 11407, "아마존 직배송", 0, "2026-12-15")


def test_a_row_without_measured_shipping_has_no_shipping_fields():
    best = RL.find(_idx({"src": "소싱처 실측", "cost": 13.98, "currency": "USD", "updated": "2026-12-15"}), {"channel_no": "1", "origin_no": "1346"})
    assert "ship_krw" not in best and "duty_krw" not in best


# ── 판매중 값 맞추기 규칙 ─────────────────────────────────────────────────────

def _row(margin, **more):
    return {"cost": 75.0, "currency": "EUR", "margin": margin, "sale_price": 213300, "below": True, "neg": margin < 0, "fit_price": 230000, "fit_up": 16700,
            "fit_pct": 7.8, "cost_note": "", **more}


def test_a_loss_row_with_measured_shipping_is_raised_to_the_27_percent_price():
    from src.services import ss_sale_margin as SM
    x = SM.apply_ship_rule(_row(-3.3), {"ship_krw": 64000, "ship_src": "아마존 직배송", "ship_at": "2026-12-15", "loss_price": 324123})
    assert x["below"] is True and x["fit_price"] == 324200 and x["fit_up"] == 110900 and x["fit_pct"] == 52.0
    assert x["ship_note"] == "해외배송 64,000원(아마존 직배송 · 2026-12-15)" and not x.get("ship_unknown")


@pytest.mark.parametrize("margin", [0.0, 3.1, 14.9, 24.9, 40.0])
def test_a_row_that_is_not_a_loss_is_left_alone_even_under_25_percent(margin):
    from src.services import ss_sale_margin as SM
    x = SM.apply_ship_rule(_row(margin), {"ship_krw": 11000, "ship_src": "가게 실측", "loss_price": 150000})
    assert x["below"] is False and x["fit_price"] is None and x["fit_up"] is None and x["fit_pct"] is None


@pytest.mark.parametrize("margin", [-30.0, 5.2, 25.0])
def test_a_row_whose_shipping_was_not_measured_is_neither_raised_nor_lowered(margin):
    from src.services import ss_sale_margin as SM
    x = SM.apply_ship_rule(_row(margin), {"ship_krw": None, "loss_price": None})
    assert x["ship_unknown"] is True and x["below"] is False and x["neg"] is False and x["fit_price"] is None
    assert "운임 미확인" in x["cost_note"]


def test_a_row_without_a_cost_stays_cost_unknown_not_shipping_unknown():
    from src.services import ss_sale_margin as SM
    x = SM.apply_ship_rule({"cost": None, "margin": None, "below": False, "neg": False, "sale_price": 1000}, {"ship_krw": None})
    assert "ship_unknown" not in x


def test_the_summary_counts_measured_and_unmeasured_shipping_separately():
    from src.services import ss_sale_margin as SM
    s = SM.summary([{"cost": 1, "cost_live": True, "ship_krw": 0, "below": True, "neg": True}, {"cost": 1, "cost_live": True, "ship_unknown": True},
                    {"cost": 1, "cost_live": True, "ship_krw": 9000}, {"cost": None}])
    assert (s["ship_known"], s["ship_unknown"], s["below"]) == (2, 1, 1)


# ── 마진 계산: 잰 운임이 있으면 정책 식, 없으면 표시만 ──────────────────────────

def test_margin_uses_the_policy_formula_when_the_ledger_has_measured_shipping(monkeypatch):
    from src.services import smartstore_relist as SR
    monkeypatch.setenv("MARKET_COMMISSION_PCT_SMARTSTORE", "15")
    monkeypatch.setattr(P, "_build_fx_rates", lambda *a, **k: FX)
    monkeypatch.setattr(P, "sell_fx_rates", lambda: (FX, {}))
    led = {"cost": 75.0, "currency": "EUR", "src": "소싱처 실측", "updated": "2026-12-15", "ship_krw": 64000, "ship_src": "아마존 직배송", "ship_at": "2026-12-15"}
    mg = SR._margin({"channel_no": "1", "sale_price": 213300}, None, False, led)
    landed = Decimal("75") * 1470 * Decimal("1.02") + 64000                                     # 112,455 + 64,000 · 150 USD 아래라 관부가세 0
    want = (Decimal("213300") * Decimal("0.85") - landed - 3000) / Decimal("213300") * 100
    assert mg["margin"] == float(round(want, 1)) and mg["ship_krw"] == 64000 and not mg.get("ship_unknown")
    assert mg["loss_price"] == int((landed + 3000) / Decimal("0.58"))                           # 1 − 15% − 27%


def test_margin_without_measured_shipping_is_marked_and_keeps_the_old_number(monkeypatch):
    from src.services import smartstore_relist as SR
    monkeypatch.setenv("MARKET_COMMISSION_PCT_SMARTSTORE", "15")
    monkeypatch.setattr(P, "_build_fx_rates", lambda *a, **k: FX)
    mg = SR._margin({"channel_no": "1", "sale_price": 213300}, None, False, {"cost": 75.0, "currency": "EUR", "src": "소싱처 실측", "updated": "2026-12-15"})
    assert mg["ship_unknown"] is True and mg.get("ship_krw") is None and mg.get("loss_price") is None and mg["margin"] is not None
