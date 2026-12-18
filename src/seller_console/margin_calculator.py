"""src/seller_console/margin_calculator.py

셀러용 실시간 마진 계산기 (Phase 125).
- 매입가 → 환산 → 운송/관세/마켓수수료/PG수수료 → 판매가 → 실 마진
- 시나리오 비교 (쿠팡 vs 스마트스토어 vs 11번가 vs 코가네멀티샵 vs Shopify)
- 환율 실시간 또는 수동
- 목표 마진 역산 → 권장 판매가

★ 식은 `src/price.py` 한 곳이다(오너 12-18). 여기는 입력을 그 함수에 넘기고 화면이 쓰는 모양으로 돌려줄 뿐이다.
  예전엔 이 파일이 `÷ ((1−수수료)×(1−마진))` 로 따로 계산해, 같은 상품을 계산기와 등록 창이 다른 값으로 말했다.
"""
from __future__ import annotations

import logging
import math
import os
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Dict, List, Literal, Optional

logger = logging.getLogger(__name__)

Currency = Literal["KRW", "USD", "JPY", "EUR", "CNY"]
Marketplace = Literal["coupang", "smartstore", "11st", "kohganemultishop", "shopify"]

# 자체몰/Shopify 기본 수수료 (MARKET_PRICE_POLICY 미포함 마켓)
_DEFAULT_COMMISSION: Dict[str, Decimal] = {
    "kohganemultishop": Decimal("3"),   # 자체몰 결제 수수료 수준
    "shopify": Decimal("2"),            # Shopify Payments 기본
}

# 자체몰/Shopify 기본 PG 수수료율 (외부 결제 게이트웨이 사용 시 적용)
_DEFAULT_PG_FEE: Decimal = Decimal("3.3")


def _load_fx_rates() -> Dict[str, Decimal]:
    """판매가 식과 같은 환율(`price.sell_fx_rates`) — `{USD: …, JPY: …, KRW: 1, "_info": 통화별 출처}`."""
    from src.price import sell_fx_rates
    pairs, info = sell_fx_rates()
    out: Dict = {k[:-3]: Decimal(str(v)) for k, v in pairs.items() if k.endswith("KRW")}
    out["KRW"] = Decimal("1")
    out["_info"] = info
    return out


def default_target_margin() -> Decimal:
    """등록 창과 같은 기본 목표 마진(%)."""
    from src.price import target_margin_pct
    return Decimal(str(target_margin_pct()))


def default_commission_rate(marketplace: Marketplace) -> Decimal:
    """마켓별 기본 수수료율 반환.

    ① **실측·오너 입력값**(`src.price.commission_pct` — `MARKET_COMMISSION_PCT_<마켓>` env
       또는 실측 상수)이 있으면 **그게 이긴다.** 등록 판매가와 이 계산기가 같은 숫자를 봐야
       한다 — 두 벌이면 계산기는 흑자라는데 등록가는 적자다.
    ② 없으면 아래 기존 가정값(시뮬레이터용). **등록 파이프는 ②를 쓰지 않는다** —
       거기선 수수료를 모르면 등록을 보류한다(오너 결정 2026-09-20).
    """
    try:
        from src.price import commission_pct as _measured
        rate, _why = _measured(marketplace)
        if rate is not None:
            return Decimal(str(rate))
    except Exception:
        pass

    try:
        from src.channels.percenty import MARKET_PRICE_POLICY  # type: ignore
        if marketplace in MARKET_PRICE_POLICY:
            return Decimal(str(MARKET_PRICE_POLICY[marketplace]["commission_rate"]))
    except ImportError:
        pass

    return _DEFAULT_COMMISSION.get(marketplace, Decimal("10"))


# ──────────────────────────────────────────────────────────
# 데이터 클래스
# ──────────────────────────────────────────────────────────

@dataclass
class CostInput:
    """매입가 + 부대비용 입력."""

    buy_price: Decimal
    buy_currency: Currency
    qty: int = 1
    forwarder_fee: Optional[Decimal] = Decimal("0")           # 배대지 수수료 (KRW)
    international_shipping: Optional[Decimal] = Decimal("0")  # 국제 배송비 (KRW)
    domestic_shipping: Optional[Decimal] = Decimal("0")       # 국내 배송비 (KRW)
    customs_rate: Decimal = Decimal("0.20")         # 관세율 (소수: 0.20 = 20%)
    customs_threshold_krw: Decimal = Decimal("150000")  # 면세 임계 (KRW)
    fx_override: Optional[Decimal] = None           # None = 실시간 환율


@dataclass
class MarketInput:
    """마켓별 수수료 입력."""

    marketplace: Marketplace
    commission_rate: Decimal                        # 마켓 수수료율 (%)
    pg_fee_rate: Decimal = Decimal("0")             # PG 수수료율 (%, 자체몰/Shopify 등)
    extra_fees: Decimal = Decimal("0")              # 기타 추가 수수료 (KRW)
    target_margin_pct: Decimal = field(default_factory=default_target_margin)  # 목표 마진율 (%, 판매가 기준 실수령)
    fee_known: bool = True                          # False = 수수료를 몰라 판매가를 낼 수 없음


@dataclass
class MarginResult:
    """마진 계산 결과."""

    marketplace: Marketplace
    cost_in_krw: Decimal            # 매입가 KRW 환산
    customs_in_krw: Decimal         # 관부가세 (KRW)
    total_landed_cost: Decimal      # 총 랜딩 코스트 (매입 + 관세 + 배송)
    recommended_price: Decimal      # 목표 마진 만족하는 권장 판매가
    given_price: Optional[Decimal]  # 사용자 직접 입력 가격 (있을 때)
    actual_margin_krw: Decimal      # 실 마진 (KRW)
    actual_margin_pct: Decimal      # 실 마진율 (%)
    breakeven_price: Decimal        # 손익분기점 판매가
    fx_used: Dict[str, str]         # {"source": "realtime", "USD": "1370"}
    warnings: List[str] = field(default_factory=list)
    commission_pct: Optional[Decimal] = None        # 계산에 쓴 수수료 합계(%) — 모르면 None
    fee_known: bool = True                          # False = 판매가·마진 칸을 쓰면 안 된다(0은 값이 아니라 빈칸)
    target_margin_pct: Optional[Decimal] = None


# ──────────────────────────────────────────────────────────
# 계산기 코어
# ──────────────────────────────────────────────────────────

class MarginCalculator:
    """셀러용 마진 계산기."""

    # 마켓별 레이블
    MARKETPLACE_LABELS: Dict[str, str] = {
        "coupang": "쿠팡",
        "smartstore": "스마트스토어",
        "11st": "11번가",
        "kohganemultishop": "코가네멀티샵",
        "shopify": "Shopify",
    }

    def __init__(self, fx_provider=None):
        """fx_provider: FXProvider 인스턴스(의존성 주입). None이면 lazy init."""
        self._fx_provider = fx_provider

    # ── 공개 API ──────────────────────────────────────────

    def calculate(
        self,
        cost: CostInput,
        market: MarketInput,
        sell_price: Optional[Decimal] = None,
    ) -> MarginResult:
        """단일 마켓 마진 계산.

        sell_price=None: 목표 마진이 남는 권장 판매가(10원 올림)와 그때 남는 돈.
        sell_price 지정: 그 가격으로 팔 때 남는 돈(권장 판매가도 함께).
        """
        from src.price import PricingError, net_margin_pct, policy_sell_price

        parts = self._landed(cost)
        from src.price import domestic_shipping_krw
        own_ship = (domestic_shipping_krw(market.marketplace) if cost.domestic_shipping is None
                    else cost.domestic_shipping) + market.extra_fees
        total = self._won(parts["landed"] + own_ship)
        fee = market.commission_rate + market.pg_fee_rate
        warnings: List[str] = list(parts["warnings"])
        given = self._won(sell_price) if sell_price is not None else None
        zero = Decimal("0")
        recommended = margin_krw = margin_pct = breakeven = zero

        if market.fee_known:
            def price_for(margin):
                raw = policy_sell_price(parts["landed"], market.marketplace, margin,
                                        domestic_shipping=own_ship, commission=fee)
                return Decimal(math.ceil(raw / 10) * 10)

            try:
                recommended = price_for(market.target_margin_pct)
            except PricingError:
                warnings.append(f"수수료({fee:g}%)와 목표 마진({market.target_margin_pct:g}%)을 더하면 100%가 넘어 판매가가 나오지 않아요")
            try:
                breakeven = price_for(zero)
            except PricingError:
                pass
            shown = given if given is not None else recommended
            pct = net_margin_pct(shown, parts["landed"], market.marketplace,
                                 domestic_shipping=own_ship, commission=fee) if shown > 0 else None
            if pct is not None:
                margin_krw = self._won(shown * pct / Decimal("100"))
                margin_pct = pct.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                if margin_krw < 0:
                    warnings.append(f"이 값으로 팔면 {-margin_krw:,}원 손해예요")
                elif margin_pct < Decimal("5"):
                    warnings.append(f"남는 돈이 판매가의 {margin_pct:.1f}%뿐이에요")
        else:
            warnings.append("이 마켓 수수료를 아직 몰라 판매가를 낼 수 없어요")

        return MarginResult(
            marketplace=market.marketplace,
            cost_in_krw=self._won(parts["cost_krw"]),
            customs_in_krw=self._won(parts["customs_krw"]),
            total_landed_cost=total,
            recommended_price=recommended,
            given_price=given,
            actual_margin_krw=margin_krw,
            actual_margin_pct=margin_pct,
            breakeven_price=breakeven,
            fx_used=parts["fx_info"],
            warnings=warnings,
            commission_pct=fee if market.fee_known else None,
            fee_known=market.fee_known,
            target_margin_pct=market.target_margin_pct,
        )

    def compare_marketplaces(
        self,
        cost: CostInput,
        marketplaces: List[Marketplace],
        sell_price: Optional[Decimal] = None,
        target_margin_pct: Optional[Decimal] = None,
        commissions: Optional[Dict[str, Decimal]] = None,
    ) -> List[MarginResult]:
        """여러 마켓 동시 비교.

        수수료는 판매가 식과 같은 `price.commission_pct`. 모르는 마켓은 지어내지 않고 `fee_known=False` 로 돌려준다.
        `commissions[마켓]` 은 화면에서 직접 적어 본 수수료(계산해 보기용 — 저장·전송하지 않는다).
        """
        from src.price import commission_pct
        target = default_target_margin() if target_margin_pct is None else Decimal(str(target_margin_pct))
        results = []
        for mp in marketplaces:
            rate = (commissions or {}).get(mp)
            if rate is None:
                rate, _why = commission_pct(mp)
            market = MarketInput(
                marketplace=mp,
                commission_rate=Decimal("0") if rate is None else Decimal(str(rate)),
                target_margin_pct=target,
                fee_known=rate is not None,
            )
            results.append(self.calculate(cost, market, sell_price=sell_price))
        return results

    def reverse_target_price(
        self,
        cost: CostInput,
        market: MarketInput,
    ) -> Decimal:
        """목표 마진을 만족하는 최저 판매가."""
        return self.calculate(cost, market).recommended_price

    # ── 내부 헬퍼 ─────────────────────────────────────────

    @staticmethod
    def _calc_margin(sell_price: Decimal, total_landed_cost: Decimal, total_fee_rate: Decimal):
        """(남는 돈 KRW, 판매가 대비 %) — 주문 순이익·등록 파이프가 부른다. 식은 `price.net_margin_pct`."""
        from src.price import net_margin_pct
        pct = net_margin_pct(sell_price, total_landed_cost, None, domestic_shipping=0,
                             commission=total_fee_rate * Decimal("100"))
        if pct is None:
            return Decimal("0"), Decimal("0")
        return (MarginCalculator._won(sell_price * pct / Decimal("100")),
                pct.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

    @staticmethod
    def _won(v) -> Decimal:
        return Decimal(str(v)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)

    def _landed(self, cost: CostInput) -> Dict:
        """도착원가 — `price.landed_cost_krw` 그대로. 배대지·국제배송은 이 화면에서 원화로 받는다."""
        from src.price import landed_cost_krw
        fx = self._fetch_fx(cost.buy_currency, cost.fx_override)
        if not fx["rate"].is_finite() or fx["rate"] <= 0:
            raise ValueError("환율을 확인해 주세요")
        cost_krw = cost.buy_price * Decimal(str(cost.qty)) * fx["rate"]
        forwarder = cost.forwarder_fee
        if forwarder is None:
            yen = fx["rate"] if cost.buy_currency == "JPY" else self._fetch_fx("JPY", None)["rate"]
            forwarder = Decimal(os.getenv("FORWARDER_FEE_JPY", "300")) * yen
        shipping = cost.international_shipping
        ship = forwarder + (Decimal(os.getenv("SHIPPING_FEE_DEFAULT", "12000")) if shipping is None else shipping)
        over = cost_krw > cost.customs_threshold_krw
        landed = landed_cost_krw(cost_krw, "KRW", fx_rates={"JPYKRW": Decimal("1")}, forwarder_fee=0,
                                 shipping_fee=ship, customs_rate=cost.customs_rate if over else 0)
        warnings: List[str] = []
        if not over and cost.customs_rate > 0:
            warnings.append(f"매입가 {self._won(cost_krw):,}원은 면세 한도 {self._won(cost.customs_threshold_krw):,}원 이하라 관부가세를 넣지 않았어요")
        return {"cost_krw": cost_krw, "landed": landed, "customs_krw": landed - cost_krw - ship,
                "fx_info": fx["info"], "warnings": warnings}

    def _fetch_fx(
        self,
        currency: Currency,
        fx_override: Optional[Decimal],
    ) -> Dict:
        """환율 조회. fx_override 지정 시 수동 환율 사용."""
        if currency == "KRW":
            return {
                "rate": Decimal("1"),
                "info": {"source": "n/a", "KRW": "1"},
            }

        if fx_override is not None:
            return {
                "rate": fx_override,
                "info": {"source": "manual", "label": "직접 입력", currency: str(fx_override)},
            }

        if self._fx_provider is not None:
            try:
                rates = self._fx_provider.get_rates()
                pair = f"{currency}KRW"
                if pair in rates:
                    rate = Decimal(str(rates[pair]))
                    return {
                        "rate": rate,
                        "info": {
                            "source": rates.get("provider", "injected"),
                            currency: str(rate),
                        },
                    }
            except Exception as exc:
                logger.warning("주입된 FXProvider 오류: %s", exc)

        fx_rates = _load_fx_rates()
        rate = fx_rates.get(currency)
        if rate is None:
            # 예전엔 1:1 로 쳤다 — 100파운드가 100원이 되는 임의 환산이라 멈춘다
            raise ValueError(f"지원하지 않는 통화: {currency}")
        info = (fx_rates.get("_info") or {}).get(currency) or {}
        return {
            "rate": rate,
            "info": {
                "source": info.get("source", "live"),
                "label": info.get("label", ""),
                "updated_kst": info.get("updated_kst", ""),
                currency: str(rate),
            },
        }
