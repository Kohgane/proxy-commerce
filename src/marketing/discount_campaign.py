"""src/marketing/discount_campaign.py — Phase 142 할인 캠페인 자동화.

재고 과잉 SKU를 자동 추출하고 할인율을 추천한다.
마진 가드(Phase 140)를 통과하는 캠페인만 생성한다.

환경변수:
  DISCOUNT_CAMPAIGN_ENABLED=1          활성화 (기본: 0)
  DISCOUNT_CAMPAIGN_MAX_PCT=20         최대 할인율 (기본: 20%)
  DISCOUNT_CAMPAIGN_MARGIN_FLOOR_PCT=10 마진 하한선 (기본: 10%)
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger(__name__)

_ENABLED = os.getenv("DISCOUNT_CAMPAIGN_ENABLED", "0") == "1"
_MAX_DISCOUNT_PCT = int(os.getenv("DISCOUNT_CAMPAIGN_MAX_PCT", "20"))
_MARGIN_FLOOR_PCT = int(os.getenv("DISCOUNT_CAMPAIGN_MARGIN_FLOOR_PCT", "10"))

# 재고 과잉 기준: 판매 속도 대비 N일 이상의 재고
_OVERSTOCK_DAYS_THRESHOLD = int(os.getenv("DISCOUNT_CAMPAIGN_OVERSTOCK_DAYS", "60"))

# 할인율 계산 상수
# 30일 기준(TARGET_STOCK_DAYS)으로 할인율 결정:
# 재고일수가 TARGET_STOCK_DAYS보다 DISCOUNT_SCALING_FACTOR일 초과할 때마다 1% 추가 할인
_TARGET_STOCK_DAYS = 30          # 재고 회전 목표 일수
_DISCOUNT_SCALING_FACTOR = 10    # 재고일수 N일 초과당 1% 추가 할인
_MIN_SALES_VELOCITY = 0.01       # 판매 속도 최솟값 (0 나누기 방지)


@dataclass
class DiscountCampaign:
    """할인 캠페인."""

    sku: str
    title: str
    market: str           # "coupang" / "smartstore" / "global"
    original_price_krw: int
    discount_pct: float
    discounted_price_krw: int
    margin_pct_after: float
    current_stock: int
    campaign_type: str = "immediate"  # immediate / coupon
    status: str = "recommended"       # recommended / active / expired / rejected
    reason: str = ""
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> dict:
        return {
            "sku": self.sku,
            "title": self.title,
            "market": self.market,
            "original_price_krw": self.original_price_krw,
            "discount_pct": self.discount_pct,
            "discounted_price_krw": self.discounted_price_krw,
            "margin_pct_after": self.margin_pct_after,
            "current_stock": self.current_stock,
            "campaign_type": self.campaign_type,
            "status": self.status,
            "reason": self.reason,
            "created_at": self.created_at,
        }

    @property
    def margin_guard_passed(self) -> bool:
        return self.margin_pct_after >= _MARGIN_FLOOR_PCT


class DiscountCampaignEngine:
    """Phase 142 할인 캠페인 자동화 엔진."""

    def __init__(self, *, rows: list[dict] | None = None) -> None:
        self._rows = rows

    def summary(self) -> dict:
        """진단 대시보드용 요약 정보."""
        enabled = os.getenv("DISCOUNT_CAMPAIGN_ENABLED", "0") == "1"
        recommended = self._get_recommendations()
        active = [c for c in recommended if c.status == "active"]
        overstocked = self._get_overstocked_skus()
        return {
            "enabled": enabled,
            "recommended_count": len(recommended),
            "active_count": len(active),
            "overstocked_skus": len(overstocked),
        }

    def get_recommendations(self) -> list[dict]:
        """추천 캠페인 목록 반환."""
        return [c.to_dict() for c in self._get_recommendations()]

    def get_active_campaigns(self) -> list[dict]:
        """활성 캠페인 목록 반환."""
        return [c.to_dict() for c in self._get_recommendations() if c.status == "active"]

    def approve_campaign(self, sku: str, market: str) -> dict:
        """캠페인 승인 및 마켓 적용 (마진 가드 통과 필요)."""
        campaigns = [c for c in self._get_recommendations() if c.sku == sku and c.market == market]
        if not campaigns:
            return {"ok": False, "error": "캠페인을 찾을 수 없습니다"}

        campaign = campaigns[0]
        if not campaign.margin_guard_passed:
            return {
                "ok": False,
                "error": f"마진 가드 실패: 할인 후 마진 {campaign.margin_pct_after:.1f}% < 최저 {_MARGIN_FLOOR_PCT}%",
            }

        # 추천에는 마켓별 판매 계정·상품 번호가 없다. SKU만으로 값을 덮어쓰지 않는다.
        return {"ok": False, "error": "할인 계산만 가능해요. 마켓별 값 맞추기 화면에서 확인해 주세요."}

    def _get_overstocked_skus(self) -> list[dict]:
        """재고 과잉 SKU 목록."""
        if self._rows is not None:
            return list(self._rows)
        result = []
        try:
            from src.inventory.inventory_sync import InventorySync
            sheet_id = os.getenv("GOOGLE_SHEET_ID", "")
            sync = InventorySync(sheet_id=sheet_id)
            rows = sync._get_active_rows() if hasattr(sync, "_get_active_rows") else []
            for row in rows:
                stock = int(row.get("stock") or row.get("quantity") or 0)
                velocity = float(row.get("sales_velocity") or _MIN_SALES_VELOCITY)
                days_left = stock / velocity if velocity > 0 else 9999
                if days_left > _OVERSTOCK_DAYS_THRESHOLD:
                    result.append({
                        "sku": str(row.get("sku") or ""),
                        "title": str(row.get("title") or row.get("name") or ""),
                        "stock": stock,
                        "days_of_stock": round(days_left, 1),
                        "sell_price_krw": int(row.get("sell_price_krw") or 0),
                        "margin_pct": float(row.get("margin_pct") or 0),
                        "landed_krw": row.get("landed_krw"),
                    })
        except Exception as exc:
            logger.debug("재고 과잉 SKU 조회 실패: %s", exc)
        return result

    def _seller_recommendations(self, rows: list[dict]) -> list[DiscountCampaign]:
        """셀러 자기 등록 상품만으로 할인가 미리보기를 계산한다(오너 시트 접근 0)."""
        from src.price import sell_fx_rates, send_guard

        fx_rates: dict = {}
        try:
            rates, info = sell_fx_rates()
            fx_rates = {
                cur + "KRW": rates[cur + "KRW"]
                for cur, meta in info.items()
                if meta.get("source") in ("live", "env")
            }
        except Exception as exc:                                   # noqa: BLE001
            logger.debug("할인가 미리보기 환율 조회 실패: %s", exc)

        max_pct = int(os.getenv("DISCOUNT_CAMPAIGN_MAX_PCT", str(_MAX_DISCOUNT_PCT)))
        margin_floor = int(os.getenv("DISCOUNT_CAMPAIGN_MARGIN_FLOOR_PCT", str(_MARGIN_FLOOR_PCT)))
        now_dt = datetime.now(timezone.utc)
        campaigns: list[DiscountCampaign] = []
        for item in rows:
            market = str(item.get("market") or "").strip().lower()
            if market not in ("coupang", "smartstore"):
                continue
            try:
                sell_price = int(float(item.get("sell_price_krw") or 0))
            except (TypeError, ValueError):
                continue
            if sell_price <= 0:
                continue

            landed = item.get("landed_krw") or None
            buy_price = item.get("buy_price")
            buy_currency = str(item.get("buy_currency") or "").strip().upper()
            has_landed = False
            if landed not in (None, ""):
                try:
                    has_landed = float(landed) > 0
                except (TypeError, ValueError):
                    has_landed = False
            has_fx_cost = bool(
                buy_price not in (None, "")
                and buy_currency
                and buy_currency != "KRW"
                and fx_rates.get(buy_currency + "KRW")
            )
            if not (has_landed or has_fx_cost):
                continue

            raw_stock = item.get("stock")
            stock_int = 0
            has_stock = False
            if raw_stock not in (None, ""):
                try:
                    stock_int = max(0, int(float(raw_stock)))
                    has_stock = True
                except (TypeError, ValueError):
                    has_stock = False

            listed_days: int | None = None
            listed_at = str(item.get("listed_at") or "").strip()
            if listed_at:
                try:
                    dt = datetime.fromisoformat(listed_at[:10]).replace(tzinfo=timezone.utc)
                    listed_days = max(0, (now_dt - dt).days)
                except ValueError:
                    listed_days = None

            if has_stock and stock_int > 0:
                suggested_pct = min(max_pct, max(5, round(max(0, stock_int - 10) / _DISCOUNT_SCALING_FACTOR)))
                reason = f"재고 {stock_int}개 기준 (미리보기)"
            elif listed_days is not None and listed_days >= _TARGET_STOCK_DAYS:
                suggested_pct = min(
                    max_pct,
                    max(5, round((listed_days - _TARGET_STOCK_DAYS) / _DISCOUNT_SCALING_FACTOR)),
                )
                reason = f"등록 {listed_days}일 경과 기준 (미리보기)"
            else:
                suggested_pct = min(max_pct, 5)
                reason = "기본 할인율 기준 (재고 수량 미등록 · 미리보기)"

            price = int(sell_price * (1 - suggested_pct / 100))
            guard = send_guard(
                price,
                market,
                buy_price=buy_price,
                buy_currency=buy_currency,
                landed_krw=landed if has_landed else None,
                fx_rates=fx_rates,
                min_margin_pct=margin_floor,
            )
            if not guard["ok"] and guard.get("floor_krw"):
                price = guard["floor_krw"]
                guard = send_guard(
                    price,
                    market,
                    buy_price=buy_price,
                    buy_currency=buy_currency,
                    landed_krw=landed if has_landed else None,
                    fx_rates=fx_rates,
                    min_margin_pct=margin_floor,
                )
            if not guard["ok"] or price > sell_price * 0.97:
                continue
            campaigns.append(DiscountCampaign(
                sku=str(item.get("sku") or ""),
                title=str(item.get("title") or item.get("sku") or ""),
                market=market,
                original_price_krw=sell_price,
                discount_pct=round((sell_price - price) / sell_price * 100, 1),
                discounted_price_krw=price,
                margin_pct_after=guard["net_pct"],
                current_stock=stock_int,
                campaign_type="coupon" if market == "coupang" else "immediate",
                reason=reason,
            ))
        return campaigns

    def _get_recommendations(self) -> list[DiscountCampaign]:
        """추천 캠페인 목록 생성."""
        if self._rows is not None:
            return self._seller_recommendations(list(self._rows))
        overstocked = self._get_overstocked_skus()
        campaigns = []
        for item in overstocked:
            sell_price = item.get("sell_price_krw", 0)
            landed = item.get("landed_krw")
            if not landed:
                continue

            if sell_price <= 0:
                continue

            # 최적 할인율: 재고 회전 목표(30일) 기준 산정
            days_of_stock = item.get("days_of_stock", 60)
            # 재고일수가 TARGET_STOCK_DAYS 초과할수록 더 많이 할인
            # (재고일수 - TARGET_STOCK_DAYS) / DISCOUNT_SCALING_FACTOR % 추가 할인
            # (최소 5%, 최대 MAX_PCT)
            suggested_pct = min(
                _MAX_DISCOUNT_PCT,
                max(5, round((days_of_stock - _TARGET_STOCK_DAYS) / _DISCOUNT_SCALING_FACTOR)),
            )

            discounted_price = int(sell_price * (1 - suggested_pct / 100))
            from src.price import send_guard
            for market in ("coupang", "smartstore"):
                price = discounted_price
                guard = send_guard(price, market, landed_krw=landed, min_margin_pct=_MARGIN_FLOOR_PCT)
                if not guard["ok"] and guard["floor_krw"]:
                    price = guard["floor_krw"]
                    guard = send_guard(price, market, landed_krw=landed, min_margin_pct=_MARGIN_FLOOR_PCT)
                if not guard["ok"] or price > sell_price * 0.97:
                    continue
                campaigns.append(DiscountCampaign(
                    sku=item["sku"],
                    title=item.get("title", item["sku"]),
                    market=market,
                    original_price_krw=sell_price,
                    discount_pct=round((sell_price - price) / sell_price * 100, 1),
                    discounted_price_krw=price,
                    margin_pct_after=guard["net_pct"],
                    current_stock=item.get("stock", 0),
                    campaign_type="coupon" if market == "coupang" else "immediate",
                    reason=f"재고 {days_of_stock:.0f}일 분량 ({_OVERSTOCK_DAYS_THRESHOLD}일 초과)",
                ))

        return campaigns
