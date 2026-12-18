"""src/ai_listing/price_suggester.py — AI 상품등록 가격 제안 (Phase 149).

Phase 140 가격 룰 + 마진 계산 연동.
"""
from __future__ import annotations

import logging
import os
import math
from decimal import Decimal
from typing import Any, Dict, Optional

from src.pricing.policy import seller_pricing_policy as _seller_pricing_policy

logger = logging.getLogger(__name__)

_PRICE_MODE = os.getenv("AI_LISTING_PRICE_MODE", "auto")  # auto | manual


def listing_guard(analysis, market, *, competitors=(), actual=(), sell=None):
    """제안·전송 공통 검사. 판매자 정책의 부대비용과 등록 원가 중 더 보수적인 기준을 쓴다."""
    from src.price import commission_pct, landed_cost_krw, registration_fx_rates, send_guard
    from src.pricing.calculator import calculate_listing_price
    from src.pricing.policy import market_fee_pct, merge_policy, registration_terms

    source = analysis.get("source_price") or {}
    currency = str(source.get("currency") or "").strip().upper()
    amount = Decimal(str(source.get("amount") or 0))
    if not amount.is_finite() or amount <= 0 or not currency or currency == "KRW":
        raise ValueError("해외 매입가와 통화를 확인해 주세요.")
    rate, _ = commission_pct(market)
    if rate is None or not rate.is_finite() or not 0 <= rate < 100:
        raise ValueError("판매 수수료를 먼저 확인해 주세요.")
    rates = registration_fx_rates(currency)
    policy = merge_policy(_seller_pricing_policy())
    # 계산기가 마켓 별칭에 기본 수수료를 쓰더라도 종전보다 낮은 기준으로 검사하지 않는다.
    fee, least = registration_terms(policy, market, max(rate, Decimal(str(market_fee_pct(policy, market)))))
    breakdown = calculate_listing_price(
        source_price=float(amount), source_currency=currency, market=market,
        verified_rate_krw=float(rates[currency + "KRW"]),
        weight_kg=float(analysis.get("weight_kg") or policy["shipping"]["default_weight_kg"]),
        category=str(analysis.get("category") or analysis.get("product_type") or "의류"),
        competitor_prices_krw=competitors, actual_market_prices_krw=actual, policy=policy,
    )
    landed = max(Decimal(str(breakdown.total_landed)),
                 landed_cost_krw(amount, currency, fx_rates=rates))
    guard = send_guard(breakdown.suggested_price if sell is None else sell, market,
                       landed_krw=landed, min_margin_pct=least, commission=fee)
    if sell is not None and not guard["ok"]:
        raise ValueError(guard["reason"])
    floor = guard["floor_krw"]
    if not floor:
        raise ValueError("수수료와 최소 마진을 확인해 주세요.")
    breakdown.minimum_margin_price = floor
    if not guard["ok"]:
        breakdown.decision_source = "minimum_margin"
        breakdown.decision_detail = "최소 마진을 지키는 판매가"
        breakdown.suggested_price = floor
        guard = send_guard(floor, market, landed_krw=landed, min_margin_pct=least, commission=fee)
        if not guard["ok"]:
            raise ValueError(guard["reason"])
    breakdown.margin_actual_pct = guard["net_pct"]
    breakdown.loss_warning = False
    return breakdown


def suggest_price(analysis: Dict[str, Any], market: str, cost_krw: Optional[int] = None,
                  mode: str = _PRICE_MODE) -> Dict[str, Any]:
    """검증된 가격만 제안한다. 원화 환산액이나 추정 범위만으로는 매입 원가를 알 수 없다."""
    result = {key: analysis.get(key) for key in (
        "source_price_krw", "source_price", "source_price_raw", "source_market_price_krw",
        "source_market_price_regular_krw", "source_market_price_source", "fx_rate",
    )}
    result.update(market=market, mode=mode, suggested_price_krw=None, margin_guard_price_krw=None,
                  min_price_krw=None, max_price_krw=None, margin_pct=None, fee_rate=None)
    source = analysis.get("source_price") or {}
    if not source.get("amount") or not source.get("currency"):
        return dict(result, price_warning="매입가와 통화를 확인해 주세요.")
    competitors, actual_market_items = [], []
    try:
        from src.pricing.competitor_scanner import scan_competitor_prices
        from src.pricing.market_price_finder import find_actual_market_price
        normalized = analysis.get("json_ld_normalized") or {}
        variants = normalized.get("variants") or analysis.get("variants") or []
        first_variant = variants[0] if variants and isinstance(variants[0], dict) else {}
        gtin = str(first_variant.get("gtin") or normalized.get("gtin") or "")
        sku = str(first_variant.get("sku") or normalized.get("sku") or "")
        product_name = str(normalized.get("name") or analysis.get("_scraped_title") or "상품")
        brand_name = str((analysis.get("brand") or {}).get("name") if isinstance(analysis.get("brand"), dict) else analysis.get("brand") or "")

        competitors = scan_competitor_prices(
            product_name=product_name,
            brand=brand_name,
            market=market,
            limit=8,
        )
        competitor_prices = [int(x.get("price_krw", 0)) for x in competitors if x.get("price_krw")]
        actual_market_items = find_actual_market_price(
            gtin=gtin,
            sku=sku,
            product_name=product_name,
            brand=brand_name,
        )
        actual_market_items = [x for x in actual_market_items if (x.source or "").lower() == "live"]
        actual_market_prices = [int(x.price_krw) for x in actual_market_items]
    except Exception as exc:
        logger.debug("시장가 확인 실패: %s", exc)
        competitor_prices = actual_market_prices = []
    try:
        breakdown = listing_guard(analysis, market, competitors=competitor_prices, actual=actual_market_prices)
    except Exception as exc:
        logger.warning("판매가 제안 보류: %s", type(exc).__name__)
        return dict(result, price_warning="매입가·통화·판매 수수료를 확인해야 등록할 수 있어요.")
    price = breakdown.suggested_price
    return dict(result, suggested_price_krw=price if mode == "auto" else None,
                margin_guard_price_krw=price, min_price_krw=breakdown.minimum_margin_price,
                max_price_krw=math.ceil(max(breakdown.calculated_price, price)),
                margin_pct=breakdown.margin_actual_pct, fee_rate=breakdown.market_fee_pct,
                pricing_breakdown=breakdown.to_dict(), competitor_items=competitors,
                competitor_count=len(competitors), actual_market_items=[x.to_dict() for x in actual_market_items],
                actual_market_count=len(actual_market_items), price_decision_source=breakdown.decision_source,
                loss_warning=breakdown.loss_warning, minimum_margin_price_krw=breakdown.minimum_margin_price)


def suggest_prices_for_markets(
    analysis: Dict[str, Any],
    markets: list,
    cost_krw: Optional[int] = None,
    mode: str = _PRICE_MODE,
) -> Dict[str, Dict[str, Any]]:
    """여러 마켓 가격 일괄 제안."""
    return {
        market: suggest_price(analysis, market, cost_krw=cost_krw, mode=mode)
        for market in markets
    }
