"""src/seller_console/orders/models.py — 통합 주문 도메인 모델 (Phase 129).

4개 마켓 주문을 통합한 도메인 모델.
- 마켓별 응답 → UnifiedOrder로 정규화
- Google Sheets `orders` 워크시트가 source of truth
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Literal, Optional

Marketplace = Literal["coupang", "smartstore", "11st", "kohganemultishop", "woocommerce", "shopify"]


# Market sync cannot erase operator-entered fulfillment and cost data.
LOCAL_ORDER_FIELDS = frozenset({
    "notes", "landed_cost_krw", "margin_krw", "margin_pct", "pcc", "country",
    "source_url", "market_url", "detail_url",
})


TRACKING_MARKETS = ("coupang", "smartstore")
SHIPPED_STATUSES = ("shipped", "delivered")


def pending_sync(row):
    """발송 전 조회한 주문이 송장 등록 뒤 늦게 도착할 수 있다."""
    return row.get("marketplace") in TRACKING_MARKETS and row.get("status") in ("new", "paid", "preparing")


def local_fields_for(market, incoming=None):
    # 자체몰 주문 조회는 송장 필드를 내려주지 않는다.
    if market in ("shopify", "woocommerce"):
        return LOCAL_ORDER_FIELDS | {"tracking_no", "courier", "shipped_at"}
    # 송장 없는 배송 상태도 온다. 실제 정정 번호가 들어오면 마켓 값을 반영한다.
    if market in TRACKING_MARKETS and incoming and not str(incoming.get("tracking_no") or "").strip():
        return LOCAL_ORDER_FIELDS | {"tracking_no", "courier", "shipped_at"}
    return LOCAL_ORDER_FIELDS


class OrderStatus(str, Enum):
    SPLIT_HOLD = "split_hold"
    ACCOUNT_HOLD = "account_hold"
    NEW = "new"
    PAID = "paid"
    PREPARING = "preparing"
    SHIPPED = "shipped"
    DELIVERED = "delivered"
    CANCELED = "canceled"
    RETURNED = "returned"
    EXCHANGED = "exchanged"
    REFUND_REQUESTED = "refund_requested"


SYNC_HOLDS = {
    OrderStatus.SPLIT_HOLD.value: "분리배송 확인 필요",
    OrderStatus.ACCOUNT_HOLD.value: "주문 계정 확인 필요",
}


@dataclass
class OrderLineItem:
    sku: str
    title: str
    qty: int
    unit_price_krw: Decimal
    options: dict = field(default_factory=dict)


@dataclass
class UnifiedOrder:
    """통합 주문 단위."""

    order_id: str
    marketplace: Marketplace  # type: ignore[valid-type]
    status: OrderStatus
    placed_at: datetime
    paid_at: Optional[datetime] = None
    buyer_name_masked: Optional[str] = None
    buyer_phone_masked: Optional[str] = None
    buyer_address_masked: Optional[str] = None
    total_krw: Decimal = field(default_factory=lambda: Decimal(0))
    shipping_fee_krw: Decimal = field(default_factory=lambda: Decimal(0))
    items: list = field(default_factory=list)  # list[OrderLineItem]
    courier: Optional[str] = None
    tracking_no: Optional[str] = None
    shipped_at: Optional[datetime] = None
    landed_cost_krw: Optional[Decimal] = None
    margin_krw: Optional[Decimal] = None
    margin_pct: Optional[Decimal] = None
    last_synced_at: Optional[datetime] = None
    raw: dict = field(default_factory=dict)
    notes: str = ""

    @classmethod
    def from_store(cls, market, data):
        """WooCommerce·Shopify의 공통 dict를 저장 모델로 변환한다."""
        from datetime import timezone

        def timestamp(value):
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt

        def amount(value):
            number = Decimal(str(value))
            if not number.is_finite() or number < 0:
                raise ValueError("주문 금액 확인 필요")
            return number

        oid = str(data.get("order_id") or "").strip()
        if not oid.isdigit() or int(oid) <= 0 or data.get("marketplace") != market:
            raise ValueError("마켓 주문번호 확인 필요")
        currency = data.get("currency") or (data.get("raw") or {}).get("currency")
        if currency != "KRW":
            raise ValueError("원화 주문만 정산할 수 있습니다")
        status = OrderStatus(data["status"])
        total = amount(data["total_krw"])
        if market == "woocommerce" and status not in (OrderStatus.CANCELED, OrderStatus.RETURNED):
            refunds = (data.get("raw") or {}).get("refunds") or []
            if refunds:
                # Woo는 환불을 음수로 표시한다. 누적 원금에서 매번 다시 계산한다.
                refunded = sum(abs(Decimal(str(r["total"]))) for r in refunds)
                if not refunded.is_finite() or refunded > total:
                    raise ValueError("환불 금액 확인 필요")
                total -= refunded
                if not total:
                    status = OrderStatus.RETURNED
        return cls(
            order_id=oid, marketplace=market, status=status,
            placed_at=timestamp(data["placed_at"]),
            paid_at=timestamp(data["paid_at"]) if data.get("paid_at") else None,
            buyer_name_masked=data.get("buyer_name_masked"), buyer_phone_masked=data.get("buyer_phone_masked"),
            buyer_address_masked=data.get("buyer_address_masked"),
            total_krw=total, shipping_fee_krw=amount(data["shipping_fee_krw"]),
            items=[OrderLineItem(it["sku"], it["title"], int(it["qty"]), amount(it["unit_price_krw"]))
                   for it in data["items"]],
        )

    def to_dict(self) -> dict:
        """직렬화 (JSON 호환)."""
        hold = SYNC_HOLDS.get(self.status)
        return {
            "sync_hold": hold,
            "order_id": self.order_id,
            "marketplace": self.marketplace,
            "status": self.status.value if isinstance(self.status, OrderStatus) else self.status,
            "placed_at": self.placed_at.isoformat() if self.placed_at else None,
            "paid_at": self.paid_at.isoformat() if self.paid_at else None,
            "buyer_name_masked": self.buyer_name_masked,
            "buyer_phone_masked": self.buyer_phone_masked,
            "buyer_address_masked": self.buyer_address_masked,
            "total_krw": None if hold else str(self.total_krw),
            "shipping_fee_krw": None if hold else str(self.shipping_fee_krw),
            "items": [
                {
                    "sku": it.sku,
                    "title": it.title,
                    "qty": it.qty,
                    "unit_price_krw": str(it.unit_price_krw),
                    "options": it.options,
                }
                for it in self.items
            ],
            "courier": None if hold else self.courier,
            "tracking_no": None if hold else self.tracking_no,
            "shipped_at": None if hold else self.shipped_at.isoformat() if self.shipped_at else None,
            "landed_cost_krw": str(self.landed_cost_krw) if self.landed_cost_krw is not None else None,
            "margin_krw": None if hold else str(self.margin_krw) if self.margin_krw is not None else None,
            "margin_pct": None if hold else str(self.margin_pct) if self.margin_pct is not None else None,
            "last_synced_at": self.last_synced_at.isoformat() if self.last_synced_at else None,
            "notes": self.notes,
        }


# ---------------------------------------------------------------------------
# 개인정보 마스킹 헬퍼
# ---------------------------------------------------------------------------

def mask_name(name: str) -> str:
    """이름 마스킹: 홍길동 → 홍*동"""
    if not name or len(name) < 2:
        return name or ""
    if len(name) == 2:
        return name[0] + "*"
    return name[0] + "*" * (len(name) - 2) + name[-1]


def mask_phone(phone: str) -> str:
    """전화번호 마스킹: 010-1234-5678 → 010-****-5678"""
    return re.sub(r"(\d{3})-(\d{3,4})-(\d{4})", r"\1-****-\3", phone)


def mask_address(address: str) -> str:
    """주소 마스킹: 상세주소 ***"""
    if not address:
        return ""
    parts = address.split(" ")
    if len(parts) <= 2:
        return address
    return " ".join(parts[:2]) + " ***"
