from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from pathlib import Path


KST = timezone(timedelta(hours=9))


def _now():
    return datetime.now(KST)


class BIEngine:
    def __init__(self) -> None:
        self._ttl = max(1, int(os.getenv("ANALYTICS_CACHE_TTL_SECONDS", "300")))
        self._fallback = Path(os.getenv("ANALYTICS_FALLBACK_PATH", "data/analytics_cache.jsonl"))
        self._fallback.parent.mkdir(parents=True, exist_ok=True)

    def build_dashboard(self, *, force_refresh: bool = False) -> dict:
        if not force_refresh:
            cached = self._read_cache()
            if cached and cached.get("kst_day") == _now().date().isoformat():
                age = time.time() - float(cached.get("cached_at_ts", 0))
                if age <= self._ttl:
                    return cached["payload"]

        payload = self._compute()
        self._write_cache(payload)
        return payload

    def _load_orders(self) -> list[dict]:
        from src.seller_console.orders.sync_service import OrderSyncService

        service = OrderSyncService()
        # 날짜 필터가 있어야 어댑터가 잘못된 시각을 오늘 주문으로 치환하기 전에 제외한다.
        orders = service.list_orders(filters={"date_to": _now().date().isoformat()}, limit=sys.maxsize, offset=0)
        if getattr(service, "list_failed", False) is True or orders is None:
            raise RuntimeError("주문 조회 실패")
        return [o if isinstance(o, dict) else o.to_dict() for o in orders]

    def _compute(self) -> dict:
        from src.seller_console.net_profit import EXCLUDED_STATUSES, _partly_canceled, net_profit_summary
        from src.seller_console.orders.models import SYNC_HOLDS

        now = _now()
        today = now.date()
        sales = {"today_krw": 0, "week_krw": 0, "month_krw": 0}
        channels = {}
        products = {}
        single_orders, single_keys = [], []
        excluded = 0
        for order in self._load_orders():
            status = order.get("status")
            if status in EXCLUDED_STATUSES or status in SYNC_HOLDS or _partly_canceled(order):
                excluded += 1
                continue
            placed = _parse_dt(order.get("placed_at"))
            if not placed or placed.date() > today:
                excluded += 1
                continue
            amount = int(Decimal(str(order["total_krw"])))
            day = placed.date()
            if day == today:
                sales["today_krw"] += amount
            if day >= today - timedelta(days=6):
                sales["week_krw"] += amount
            if day.replace(day=1) == today.replace(day=1):
                sales["month_krw"] += amount
            channel = order.get("marketplace") or "마켓 미상"
            channels[channel] = channels.get(channel, 0) + amount
            items = order.get("items") or []
            for item in items:
                sku, title = item.get("sku"), item.get("title")
                qty = int(item["qty"])
                if qty <= 0 or not (sku or title):
                    continue
                key = (channel, sku or title)
                product = products.setdefault(key, {
                    "channel": channel, "sku": sku, "title": title or sku, "qty": 0,
                    "revenue": 0, "net_krw": 0, "estimated": False,
                })
                product["qty"] += qty
                # 여러 상품의 배송비·할인을 임의로 배분하지 않는다.
                if len(items) > 1:
                    product["revenue"] = product["net_krw"] = None
                    continue
                if product["revenue"] is not None:
                    product["revenue"] += amount
                single_orders.append(order)
                single_keys.append(key)

        try:
            profits = net_profit_summary(single_orders)["rows"]
            for key, profit in zip(single_keys, profits, strict=True):
                product = products[key]
                if not profit["complete"]:
                    product["net_krw"] = None
                elif product["net_krw"] is not None:
                    product["net_krw"] += profit["net_krw"]
                    product["estimated"] |= profit["fee_estimated"]
        except Exception:
            # 원가 조회 장애는 매출까지 숨기지 않는다.
            for product in products.values():
                product["net_krw"] = None
        return {
            "sales_summary": {**sales, "channel_share": channels},
            "top_products": sorted(products.values(), key=lambda p: -p["qty"])[:20],
            "excluded": excluded,
            "generated_at": now.isoformat(),
        }

    def _write_cache(self, payload: dict) -> None:
        row = {"cached_at_ts": time.time(), "kst_day": payload["generated_at"][:10], "payload": payload}
        tmp = self._fallback.with_suffix(f"{self._fallback.suffix}.tmp.{os.getpid()}")
        with tmp.open("w", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self._fallback)

    def _read_cache(self) -> dict | None:
        if not self._fallback.exists():
            return None
        try:
            with self._fallback.open("r", encoding="utf-8") as f:
                for line in f:
                    raw = line.strip()
                    if raw:
                        return json.loads(raw)
        except Exception:
            return None
        return None


def _parse_dt(raw) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(KST)
    except Exception:
        return None
