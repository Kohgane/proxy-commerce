from __future__ import annotations

import os
from dataclasses import asdict, dataclass
from statistics import mean, median
from typing import Iterable


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except Exception:
        return float(default)


def _to_krw_rate(currency: str) -> float:
    cur = (currency or "USD").upper()
    if cur == "KRW":
        return 1.0
    fallback = {
        "USD": _env_float("FALLBACK_USD_KRW", 1350.0),
        "JPY": _env_float("FALLBACK_JPY_KRW", 9.2),
        "EUR": _env_float("FALLBACK_EUR_KRW", 1450.0),
        "CNY": _env_float("FALLBACK_CNY_KRW", 187.0),
    }
    try:
        from src.utils.exchange_rate import get_exchange_rates

        rates = get_exchange_rates() or {}
        if f"{cur}KRW" in rates:
            return float(rates[f"{cur}KRW"])
        if cur in rates:
            return float(rates[cur])
    except Exception:
        pass
    return float(fallback.get(cur, fallback["USD"]))


def _customs_pct(category: str) -> float:
    c = (category or "").strip().lower()
    fashion = {"의류", "패션", "fashion", "hoodie", "후드티"}
    electronics = {"전자", "electronics"}
    food = {"식품", "food"}
    beauty = {"뷰티", "beauty", "cosmetics"}
    if c in fashion:
        return _env_float("PRICING_CUSTOMS_FASHION", 0.13)
    if c in electronics:
        return _env_float("PRICING_CUSTOMS_ELECTRONICS", 0.08)
    if c in food:
        return _env_float("PRICING_CUSTOMS_FOOD", 0.30)
    if c in beauty:
        return _env_float("PRICING_CUSTOMS_BEAUTY", 0.08)
    return _env_float("PRICING_CUSTOMS_DEFAULT", 0.08)


def _market_fee(market: str) -> float:
    m = (market or "").strip().lower()
    defaults = {
        "coupang": _env_float("PRICING_FEE_COUPANG", 0.108),
        "smartstore": _env_float("PRICING_FEE_SMARTSTORE", 0.0585),
        "11st": _env_float("PRICING_FEE_11ST", 0.12),
        "gmarket": _env_float("PRICING_FEE_GMARKET", 0.12),
    }
    return float(defaults.get(m, defaults["coupang"]))


@dataclass
class PriceBreakdown:
    cost_krw: float
    shipping_krw: float
    customs_krw: float
    vat_krw: float
    total_landed: float
    market_fee_pct: float
    payment_fee_pct: float
    ad_budget_pct: float
    target_margin_pct: float
    calculated_price: float
    competitor_min: float | None
    competitor_avg: float | None
    actual_market_min: float | None
    actual_market_median: float | None
    actual_market_max: float | None
    decision_source: str
    decision_detail: str
    minimum_margin_price: int
    loss_warning: bool
    suggested_price: int
    margin_actual_pct: float
    # Z6 후속: 배송비는 시스템 한 숫자(shipping_ratio.ship_cost — 카드·사전검증·마진 계산기와 같은 값)
    shipping_source: str = ""        # engine · engine_lcl · us_per_kg · none
    shipping_estimated: bool = False
    shipping_why: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def calculate_listing_price(
    *,
    source_price: float,
    source_currency: str,
    verified_rate_krw: float | None = None,
    weight_kg: float,
    market: str,
    dims_cm: list | None = None,
    pkg_m3: float | None = None,
    ship_mode: str = "",
    seller_id: str = "",
    origin: str | None = None,
    category: str,
    target_margin_pct: float | None = None,
    ad_budget_pct: float | None = None,
    competitor_prices_krw: Iterable[float] | None = None,
    actual_market_prices_krw: Iterable[float] | None = None,
    policy: dict | None = None,
) -> PriceBreakdown:
    # v87-S3: 마진·수수료·배송 기준은 이제 **셀러 정책**에서 온다(코드 상수 단일화).
    #   policy.default_policy()가 현행과 **같은 env 조회**로 만들어지므로, 정책을 저장한 적 없는
    #   셀러(policy=None)의 결과는 이관 전과 완전히 같다 — 그게 이 이관의 계약이다.
    from src.pricing.policy import market_fee_pct as _policy_market_fee, merge_policy

    pol = merge_policy(policy)
    _mg, _fe, _sh = pol["margin"], pol["fees"], pol["shipping"]

    target_margin_pct = float(
        target_margin_pct if target_margin_pct is not None else _mg["percent_margin"]
    )
    ad_budget_pct = float(
        ad_budget_pct if ad_budget_pct is not None else _mg["ad_budget_pct"]
    )
    weight_kg = float(weight_kg if weight_kg is not None else _sh["default_weight_kg"])
    payment_fee_pct = float(_fe["card_pct"]) / 100.0
    vat_pct = float(pol["customs"]["vat_pct"]) / 100.0
    competitor_discount = _env_float("PRICING_COMPETITOR_DISCOUNT", 0.97)
    actual_discount = _env_float("PRICING_ACTUAL_DISCOUNT", 0.97)

    rate = verified_rate_krw if verified_rate_krw is not None else _to_krw_rate(source_currency)
    cost_krw = float(source_price) * rate
    # Z6 후속(오너 2026-10-08): 옛 kg당 요율(policy.shipping.intl_ship_per_kg_krw) 폐기 — 판매가 제안과 마진 판정이
    #   서로 다른 배송비를 쓰면 안 된다. 출발국: 명시 > 통화(USD=미국발 · 그 밖=중국발 배대지).
    from src.seller_console.shipping_ratio import ship_cost as _ship_cost
    _origin = origin or ("us" if str(source_currency or "").upper() == "USD" else "cn")
    _sc = _ship_cost({"weight_kg": max(weight_kg, 0.0), "dims_cm": dims_cm, "pkg_m3": pkg_m3 or 0},
                     origin=_origin, seller_id=seller_id, mode=ship_mode)
    shipping_krw = float(_sc["krw"] or 0)
    customs_krw = (cost_krw + shipping_krw) * _customs_pct(category)
    landed_cost = cost_krw + shipping_krw + customs_krw
    vat_krw = landed_cost * vat_pct
    total_landed = landed_cost + vat_krw

    market_fee_pct = _policy_market_fee(pol, market) / 100.0
    deduction = market_fee_pct + payment_fee_pct + (ad_budget_pct / 100.0)
    denominator = max(1.0 - deduction, 0.01)
    calculated_price = total_landed * (1.0 + target_margin_pct / 100.0) / denominator

    prices = [float(p) for p in (competitor_prices_krw or []) if p]
    competitor_min = min(prices) if prices else None
    competitor_avg = mean(prices) if prices else None
    actual_prices = [float(p) for p in (actual_market_prices_krw or []) if p]
    actual_market_min = min(actual_prices) if actual_prices else None
    actual_market_median = median(actual_prices) if actual_prices else None
    actual_market_max = max(actual_prices) if actual_prices else None

    # 등록과 동일한 공제율·국내 배송비·최소 실수령 마진을 적용한다.
    from src.price import commission_pct, send_guard
    from src.pricing.policy import registration_terms

    measured, _ = commission_pct(market)
    if measured is None and actual_market_median:
        raise ValueError("실측 시장가를 적용하려면 판매 수수료를 먼저 확인해 주세요.")
    # 미연결 마켓의 비용 비교는 정책 수수료로만 계산한다. 전송은 listing_guard가 별도로 차단한다.
    fee, least = registration_terms(
        {**pol, "margin": {**_mg, "ad_budget_pct": ad_budget_pct}},
        market, max(float(measured or 0), _policy_market_fee(pol, market)),
    )
    terms = dict(landed_krw=total_landed, min_margin_pct=least, commission=fee)
    guard = send_guard(calculated_price, market, **terms)
    minimum_margin_price = guard["floor_krw"]
    if not minimum_margin_price:
        raise ValueError(guard["reason"])
    suggested = calculated_price
    decision_source = "calculated"
    decision_detail = "원가+비용+목표마진 계산값"

    if actual_market_median:
        candidate = actual_market_median * actual_discount
        suggested = candidate
        decision_source = "actual_market_median"
        decision_detail = f"실측 시장가 중앙값의 {int(actual_discount * 100)}%"
    elif competitor_min:
        candidate = competitor_min * competitor_discount
        if candidate >= minimum_margin_price:
            suggested = candidate
            decision_source = "competitor_distribution"
            decision_detail = "경쟁사 최저가 기반 할인 적용"

    suggested = int(round(suggested / 100.0) * 100)
    if suggested < minimum_margin_price:
        suggested = minimum_margin_price
        decision_source = "minimum_margin"
        decision_detail = "최소 마진을 지키는 판매가"
    final = send_guard(suggested, market, **terms)
    if not final["ok"]:
        raise ValueError(final["reason"])

    return PriceBreakdown(
        cost_krw=cost_krw,
        shipping_krw=shipping_krw,
        customs_krw=customs_krw,
        vat_krw=vat_krw,
        total_landed=total_landed,
        market_fee_pct=market_fee_pct,
        payment_fee_pct=payment_fee_pct,
        ad_budget_pct=ad_budget_pct,
        target_margin_pct=target_margin_pct,
        calculated_price=calculated_price,
        competitor_min=competitor_min,
        competitor_avg=competitor_avg,
        actual_market_min=actual_market_min,
        actual_market_median=actual_market_median,
        actual_market_max=actual_market_max,
        decision_source=decision_source,
        decision_detail=decision_detail,
        minimum_margin_price=minimum_margin_price,
        loss_warning=final["net_krw"] < 0,
        suggested_price=suggested,
        margin_actual_pct=final["net_pct"],
        shipping_source=_sc["source"],
        shipping_estimated=bool(_sc["estimated"]),
        shipping_why=str(_sc.get("why") or ""),
    )
