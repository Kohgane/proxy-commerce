"""src/seller_console/orders/sheets_adapter.py — Google Sheets 주문 CRUD 어댑터 (Phase 129).

워크시트 `orders` 컬럼:
order_id | marketplace | status | placed_at | paid_at |
buyer_name_masked | buyer_phone_masked | buyer_address_masked |
total_krw | shipping_fee_krw | items_json |
courier | tracking_no | shipped_at |
landed_cost_krw | margin_krw | margin_pct | last_synced_at | notes

GOOGLE_SHEET_ID 미설정 시 graceful 폴백.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Dict, List, Optional

from .models import SHIPPED_STATUSES, local_fields_for, pending_sync, SYNC_HOLDS, OrderLineItem, OrderStatus, UnifiedOrder

logger = logging.getLogger(__name__)


def _pg_orders():
    """Production/configured DB errors fail explicitly; memory is local-only."""
    from src.db import pg as _pgmod
    try:
        if _pgmod.pg_enabled():
            _pgmod.init_schema()
            from src.db import orders_pg as _op
            return _op
        if _pgmod.db_url() or _pgmod.is_deployed():
            raise RuntimeError("orders_database_unavailable")
    except Exception:
        raise RuntimeError("주문 저장소에 연결할 수 없습니다. 임시 메모리에 저장하지 않았습니다.") from None
    return None


class _InMemoryOrders:
    """PG 미설정(개발/테스트) 전용 인메모리 주문 저장소 — orders_pg와 동일 행-dict API."""

    def __init__(self):
        from threading import RLock
        self._lock = RLock()
        self.rows: list[dict] = []   # ORDERS_HEADERS 키 dict

    def _find(self, order_id, marketplace):
        for r in self.rows:
            if str(r.get("order_id", "")) == str(order_id) and str(r.get("marketplace", "")) == str(marketplace):
                return r
        return None

    def upsert_rows(self, rows: list, *, protected=None) -> int:
        with self._lock:
            n = 0
            for r in rows or []:
                ex = self._find(r.get("order_id"), r.get("marketplace"))
                if ex is not None:
                    if (ex.get("user_id") or "") != (r.get("user_id") or ""):
                        continue
                    if ex.get("status") in SYNC_HOLDS and ex["status"] != r.get("_release_hold"):
                        continue
                    if pending_sync(r) and (ex.get("status") in SHIPPED_STATUSES or ex.get("tracking_no")):
                        from .accounts import protected_shipment
                        if protected is not None and protected_shipment(r, ex):
                            protected.append(r["order_id"])
                        continue
                    owner = ex.get("user_id")
                    local = {k: ex[k] for k in local_fields_for(r.get("marketplace"), r) if ex.get(k) not in (None, "")}
                    ex.update({k: v for k, v in r.items() if k != "_release_hold"})
                    ex.update(local)
                    if owner:                       # Z7: 소유(user_id)는 처음 정해진 그대로 — PG와 같다
                        ex["user_id"] = owner
                else:
                    self.rows.append(dict(r))
                n += 1
            return n

    def mark_sync_hold(self, row, status):
        with self._lock:
            current = self._find(row["order_id"], row["marketplace"])
            if (not current or (current.get("user_id") or "") != (row.get("user_id") or "")
                    or current.get("items_json") != row.get("items_json")):
                return False
            current["status"] = status
            return True

    def all_row_dicts(self) -> list:
        with self._lock:
            return [dict(r) for r in self.rows]

    def sync_rows(self, marketplace, order_ids, account) -> list:
        ids = set(order_ids)
        return [r for r in self.all_row_dicts() if r.get("marketplace") == marketplace
                and (r.get("order_id") in ids or account in str(r.get("items_json") or ""))]

    def update_tracking(self, order_id, marketplace, courier, tracking_no, shipped_status, *, expected=None) -> bool:
        with self._lock:
            r = self._find(order_id, marketplace)
            if r is None or r.get("status") in SYNC_HOLDS:
                return False
            if expected is not None and any(r.get(k) != expected.get(k) for k in (
                    "status", "user_id", "items_json", "tracking_no")):
                return False
            r.update({"courier": courier, "tracking_no": tracking_no, "status": shipped_status})
            return True

    def set_notes(self, order_id, marketplace, notes, *, expected, owner):
        with self._lock:
            row = self._find(order_id, marketplace)
            if (not row or row.get("status") in SYNC_HOLDS or
                    (row.get("notes") or "") != expected or (row.get("user_id") or "") != owner):
                return False
            row["notes"] = notes
            return True

    def update_status(self, order_id, marketplace, status, note, last_synced_at) -> bool:
        with self._lock:
            r = self._find(order_id, marketplace)
            if r is None or r.get("status") in SYNC_HOLDS:
                return False
            r["status"] = status
            if note:
                prev = str(r.get("notes", "") or "")
                r["notes"] = (f"{prev} | {note}" if prev.strip() else note)[-2000:]
            r["last_synced_at"] = last_synced_at
            return True

    def update_cost(self, order_id, marketplace, landed_cost_krw, source_url, owner) -> bool:
        r = self._find(order_id, marketplace)
        if r is None or (r.get("user_id") or "") != owner:
            return False
        r["source_url"] = source_url
        r["landed_cost_krw"] = str(landed_cost_krw or "")
        return True


_MEM = _InMemoryOrders()


def _order_backend():
    """PG면 orders_pg, 아니면 인메모리(개발/테스트). Sheets 폴백은 제거됨(PG-only 전환)."""
    return _pg_orders() or _MEM

# 워크시트 컬럼 헤더 (순서 고정)
ORDERS_HEADERS = [
    "order_id",
    "marketplace",
    "status",
    "placed_at",
    "paid_at",
    "buyer_name_masked",
    "buyer_phone_masked",
    "buyer_address_masked",
    "total_krw",
    "shipping_fee_krw",
    "items_json",
    "courier",
    "tracking_no",
    "shipped_at",
    "landed_cost_krw",
    "margin_krw",
    "margin_pct",
    "last_synced_at",
    "notes",
]


def _parse_dt(raw: str) -> Optional[datetime]:
    """ISO 날짜/시각 문자열 → datetime (실패 시 None)."""
    if not raw or str(raw).strip() in ("", "None"):
        return None
    raw = str(raw).strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    try:                                        # 시간대·소수초가 붙은 값 — 저장 기준(UTC, 시간대 표시 없음)으로 맞춘다
        d = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return d.astimezone(timezone.utc).replace(tzinfo=None) if d.tzinfo else d


_KST = timedelta(hours=9)

#: 우리 쇼핑몰 주문은 옛 이름·새 이름 두 가지로 저장돼 있다 — 어느 이름으로 걸러도 같은 주문이 나와야 한다
_OWN_SHOP = ("woocommerce", "kohganemultishop", "woo")


def as_list(v) -> List[str]:
    """필터 값 → 목록. 「a,b」 글자도, 목록도 받는다."""
    if v is None or v == "":
        return []
    vals = v if isinstance(v, (list, tuple, set)) else [v]
    return [x.strip() for one in vals for x in str(one).split(",") if x.strip()]


def kst_day_start_utc(raw, plus_days: int = 0) -> Optional[datetime]:
    """한국 날짜 「2026-12-18」 그날 0시 → 저장 기준(UTC) 시각. 날짜 꼴이 아니면 None."""
    try:
        d = datetime.strptime(str(raw or "").strip()[:10], "%Y-%m-%d")
    except ValueError:
        return None
    return d + timedelta(days=plus_days) - _KST


def kst_today() -> str:
    return (datetime.now(timezone.utc) + _KST).strftime("%Y-%m-%d")


def _parse_dec(raw) -> Optional[Decimal]:
    """숫자 문자열 → Decimal (실패 시 None)."""
    if raw in (None, "", "None"):
        return None
    try:
        return Decimal(str(raw))
    except (InvalidOperation, ValueError):
        return None


def _fallback_placed_at(order_id: str) -> datetime:
    """placed_at 파싱 실패 시 경고 후 현재 UTC 시각 반환."""
    logger.warning("placed_at 파싱 실패 — order_id=%s, utcnow() 사용", order_id)
    return datetime.utcnow()


class OrderSheetsAdapter:
    """Google Sheets `orders` 워크시트 CRUD 어댑터."""

    def __init__(self, sheet_id: Optional[str] = None):
        self.sheet_id = sheet_id or os.getenv("GOOGLE_SHEET_ID", "")

    # ------------------------------------------------------------------
    # 공개 API
    # ------------------------------------------------------------------

    def bulk_upsert(self, orders: List[UnifiedOrder], *, protected=None) -> int:
        """(order_id, marketplace) 복합 키로 upsert. 처리된 행 수 반환."""
        _b = _order_backend()
        rows = [dict(zip(ORDERS_HEADERS, self._order_to_row(o))) for o in (orders or [])]
        for row, order in zip(rows, orders or []):
            if (order.raw or {}).get("_release_hold"):
                row["_release_hold"] = order.raw["_release_hold"]
            if (order.raw or {}).get("_owner"):
                row["user_id"] = order.raw["_owner"]
        return _b.upsert_rows(rows, protected=protected) if protected is not None else _b.upsert_rows(rows)

    @staticmethod
    def _visible_rows(viewer=None) -> list:
        """Z7: 보는 사람 범위의 행만(`viewer` None = 서버 자신, 전부). `orders.scope` 참조."""
        rows = _order_backend().all_row_dicts()
        if viewer is None:
            return rows
        return [r for r in rows if viewer.can_see(r.get("user_id"))]

    def sync_rows(self, marketplace, order_ids, account) -> list:
        """이번에 읽은 주문번호의 행 + 같은 가게 표시가 붙은 행(주인 무관) — 셀러마다 대장 전체를 읽지 않는다."""
        return _order_backend().sync_rows(marketplace, order_ids, account)

    def mark_sync_hold(self, row, status):
        return _order_backend().mark_sync_hold(row, status)

    def find_row(self, order_id: str, marketplace: str, viewer=None) -> Optional[dict]:
        """(order_id, marketplace) 행 — 범위 밖이면 없는 것과 같다(None)."""
        for r in self._visible_rows(viewer):
            if str(r.get("order_id", "")) == str(order_id) and str(r.get("marketplace", "")) == str(marketplace):
                return r
        return None

    def query(self, filters: dict = None, limit: int = 50, offset: int = 0, viewer=None, own_track=()) -> List[UnifiedOrder]:
        """필터/정렬/페이지네이션으로 주문 조회. `own_track` = 이 셀러가 자기 키로 송장을 보낼 수 있는 마켓."""
        filters = filters or {}
        rows = self._visible_rows(viewer)
        if filters.get("date_from") or filters.get("date_to"):
            # 날짜가 깨진 행을 이번 달 주문으로 보지 않는다.
            rows = [r for r in rows if _parse_dt(r.get("placed_at"))]
        from .accounts import LABELS, own_store_labels, saved_account, store_labels
        stores = {}
        orders = []
        for row in rows:
            if not row.get("order_id"):
                continue
            order = self._row_to_order(row)
            market = order.marketplace
            if market == "shopify" and not row.get("user_id") and (viewer is None or viewer.shared):
                if market not in stores:
                    from .accounts import shopify_account
                    stores[market] = shopify_account()
                order.raw["_recheck_account"] = stores[market]
            if market in LABELS and not row.get("user_id") and (viewer is None or viewer.shared):
                key = saved_account(row)
                if isinstance(key, str) and key and order.status != OrderStatus.ACCOUNT_HOLD:
                    if market not in stores:
                        stores[market] = store_labels(market)
                    order.raw["store_name"] = stores[market].get(key, "")
                    # 재조회에 필요한 모든 가게가 구분될 때만 서버 내부 대조용 키를 남긴다.
                    if order.raw["store_name"] and sorted(stores[market].values()) == sorted(LABELS[market]):
                        order.raw["_recheck_account"] = key
            if market in own_track and viewer is not None and row.get("user_id") == viewer.owner:
                if market not in stores:
                    stores[market] = own_store_labels(viewer.owner, market)
                key = saved_account(row)
                if isinstance(key, str) and key in stores[market] and order.status != OrderStatus.ACCOUNT_HOLD:
                    order.raw["_recheck_account"] = key
            if not filters.get("store") or filters["store"] == order.raw.get("store_name"):
                orders.append(order)

        # 필터 적용
        mp_list = as_list(filters.get("marketplace"))
        if mp_list:
            if any(m in _OWN_SHOP for m in mp_list):
                mp_list = mp_list + list(_OWN_SHOP)
            orders = [o for o in orders if o.marketplace in mp_list]
        st_list = as_list(filters.get("status"))
        if st_list:
            orders = [o for o in orders if (o.status.value if isinstance(o.status, OrderStatus) else o.status) in st_list]
        q = str(filters.get("search") or "").strip().casefold()
        if q:
            # 주문번호가 똑같은 주문이 있으면 그것만(상세·상태 변경이 번호로 한 건을 찾는다)
            exact = [o for o in orders if o.order_id.casefold() == q]
            orders = exact or [o for o in orders if self._matches(o, q)]
        # 기간은 한국 날짜 기준 · 끝나는 날은 그날 밤 12시까지 포함
        dt_from = kst_day_start_utc(filters.get("date_from"))
        if dt_from:
            orders = [o for o in orders if o.placed_at and o.placed_at >= dt_from]
        dt_to = kst_day_start_utc(filters.get("date_to"), plus_days=1)
        if dt_to:
            orders = [o for o in orders if o.placed_at and o.placed_at < dt_to]

        # 최신 주문 먼저 정렬
        orders.sort(key=lambda o: o.placed_at or datetime.min, reverse=True)

        return orders[offset: offset + limit]

    @staticmethod
    def _matches(o: UnifiedOrder, q: str) -> bool:
        """검색어가 주문번호·받는 분·상품 이름·상품 코드·운송장번호 어디든 들어 있으면."""
        hay = [o.order_id, o.buyer_name_masked, o.tracking_no]
        for it in o.items or []:
            hay += [it.title, it.sku]
        return any(q in str(h or "").casefold() for h in hay)

    def update_tracking(
        self,
        order_id: str,
        marketplace: str,
        courier: str,
        tracking_no: str,
        *, expected=None,
    ) -> bool:
        """운송장 번호 갱신. 성공 시 True."""
        ok = _order_backend().update_tracking(order_id, marketplace, courier, tracking_no, OrderStatus.SHIPPED.value, expected=expected)
        if not ok:
            logger.warning("update_tracking: 주문 없음 또는 전송 중 주문 변경 (%s, %s)", order_id, marketplace)
        return ok

    def update_status(
        self,
        order_id: str,
        marketplace: str,
        status: str,
        note: str = "",
    ) -> bool:
        """주문 상태/메모 갱신. 성공 시 True."""
        status = str(status or "").strip().lower()
        if not status:
            return False
        updated_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        ok = _order_backend().update_status(order_id, marketplace, status, note, updated_at)
        if not ok:
            logger.warning("update_status: 주문 찾을 수 없음 (%s, %s)", order_id, marketplace)
        return ok

    def update_cost(self, order_id, marketplace, landed_cost_krw, source_url, *, viewer) -> bool:
        row = self.find_row(order_id, marketplace, viewer=viewer)
        if not row:
            return False
        return bool(_order_backend().update_cost(order_id, marketplace, landed_cost_krw,
                                                 source_url, row.get("user_id") or ""))

    def kpi_summary(self, viewer=None) -> dict:
        """KPI 요약: today_new, pending_ship, shipped, returned_exchanged."""
        rows = self._visible_rows(viewer)

        day_from = kst_day_start_utc(kst_today())
        today_new = 0
        pending_ship = 0
        shipped = 0
        returned_exchanged = 0

        for row in rows:
            if not row.get("order_id"):
                continue
            status = str(row.get("status", "")).strip()
            if status in SYNC_HOLDS:
                continue
            placed = _parse_dt(str(row.get("placed_at", "")))
            if placed and day_from <= placed < day_from + timedelta(days=1) and status in (OrderStatus.NEW.value, OrderStatus.PAID.value):
                today_new += 1
            if status in (OrderStatus.PAID.value, OrderStatus.PREPARING.value):
                pending_ship += 1
            if status == OrderStatus.SHIPPED.value:
                shipped += 1
            if status in (OrderStatus.RETURNED.value, OrderStatus.EXCHANGED.value, OrderStatus.REFUND_REQUESTED.value):
                returned_exchanged += 1

        return {
            "today_new": today_new,
            "pending_ship": pending_ship,
            "shipped": shipped,
            "returned_exchanged": returned_exchanged,
            "source": "backend",
        }

    # ------------------------------------------------------------------
    # 내부 헬퍼
    # ------------------------------------------------------------------

    def _order_to_row(self, order: UnifiedOrder) -> list:
        """UnifiedOrder → 시트 행 (ORDERS_HEADERS 순서)."""
        status_val = order.status.value if isinstance(order.status, OrderStatus) else str(order.status)
        items_json = json.dumps(
            [
                {
                    **({"order_account": order.raw["order_account"]} if (order.raw or {}).get("order_account") else {}),
                    "sku": it.sku,
                    "title": it.title,
                    "qty": it.qty,
                    "unit_price_krw": str(it.unit_price_krw),
                    "options": it.options,
                }
                for it in order.items
            ],
            ensure_ascii=False,
        )
        return [
            order.order_id,
            order.marketplace,
            status_val,
            order.placed_at.strftime("%Y-%m-%dT%H:%M:%S") if order.placed_at else "",
            order.paid_at.strftime("%Y-%m-%dT%H:%M:%S") if order.paid_at else "",
            order.buyer_name_masked or "",
            order.buyer_phone_masked or "",
            order.buyer_address_masked or "",
            str(order.total_krw),
            str(order.shipping_fee_krw),
            items_json,
            order.courier or "",
            order.tracking_no or "",
            order.shipped_at.strftime("%Y-%m-%dT%H:%M:%S") if order.shipped_at else "",
            str(order.landed_cost_krw) if order.landed_cost_krw is not None else "",
            str(order.margin_krw) if order.margin_krw is not None else "",
            str(order.margin_pct) if order.margin_pct is not None else "",
            datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S"),
            order.notes or "",
        ]

    def _row_to_order(self, row: dict) -> UnifiedOrder:
        """시트 행 dict → UnifiedOrder."""
        raw_status = str(row.get("status", "new")).strip().lower()
        try:
            status = OrderStatus(raw_status)
        except ValueError:
            status = OrderStatus.NEW

        # items_json 파싱
        items = []
        raw_items = row.get("items_json", "")
        if raw_items:
            try:
                parsed = json.loads(str(raw_items))
                for it in parsed:
                    items.append(OrderLineItem(
                        sku=str(it.get("sku", "")),
                        title=str(it.get("title", "")),
                        qty=int(it.get("qty", 1)),
                        unit_price_krw=Decimal(str(it.get("unit_price_krw", "0"))),
                        options=it.get("options", {}),
                    ))
            except Exception:
                items.clear()  # 뒤 상품 해석이 실패하면 앞 상품만으로 원가를 계산하지 않는다.

        return UnifiedOrder(
            order_id=str(row.get("order_id", "")),
            marketplace=str(row.get("marketplace", "")),
            status=status,
            placed_at=_parse_dt(str(row.get("placed_at", ""))) or _fallback_placed_at(row.get("order_id", "")),
            paid_at=_parse_dt(str(row.get("paid_at", ""))),
            buyer_name_masked=str(row.get("buyer_name_masked", "")) or None,
            buyer_phone_masked=str(row.get("buyer_phone_masked", "")) or None,
            buyer_address_masked=str(row.get("buyer_address_masked", "")) or None,
            total_krw=_parse_dec(row.get("total_krw")) or Decimal(0),
            shipping_fee_krw=_parse_dec(row.get("shipping_fee_krw")) or Decimal(0),
            items=items,
            courier=str(row.get("courier", "")) or None,
            tracking_no=str(row.get("tracking_no", "")) or None,
            shipped_at=_parse_dt(str(row.get("shipped_at", ""))),
            landed_cost_krw=_parse_dec(row.get("landed_cost_krw")),
            margin_krw=_parse_dec(row.get("margin_krw")),
            margin_pct=_parse_dec(row.get("margin_pct")),
            last_synced_at=_parse_dt(str(row.get("last_synced_at", ""))),
            notes=str(row.get("notes") or ""),
            raw={"source_url": row.get("source_url") or ""},
        )

    # ------------------------------------------------------------------
    # 자체몰 체크아웃 전용 raw dict 인터페이스 (Phase 131)
    # ------------------------------------------------------------------

    def get_all_rows(self) -> list:
        """orders의 모든 행을 raw dict(ORDERS_HEADERS 키) 목록으로 반환. (PG면 PG, 아니면 인메모리.)"""
        return _order_backend().all_row_dicts()

    def upsert_row(self, row: dict) -> bool:
        """raw dict로 orders 행 upsert (order_id 기준). 자체몰 체크아웃 주문 생성/갱신용.

        (order_id만 주어져도 marketplace 공란으로 upsert — 기존 자체몰 계약 유지.)
        """
        norm = {h: str(row.get(h, "")) for h in ORDERS_HEADERS}
        return _order_backend().upsert_rows([norm]) > 0
