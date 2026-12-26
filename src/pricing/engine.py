"""src/pricing/engine.py — 자동 가격 조정 엔진 (Phase 136).

PricingEngine: 활성 룰을 우선순위 순으로 평가하여 가격 조정.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import List, Optional

logger = logging.getLogger(__name__)


def preview_result(results: dict) -> dict:
    """일부 계산이 실패해도 정상 계산된 상품과 오류 목록을 함께 돌려준다."""
    errors = results.get("errors") or []
    if errors:
        return {"ok": False, "error": f"가격 미리보기 오류 {len(errors)}건 · {errors[0]}", "results": results}
    return {"ok": True, "results": results}


class PricingEngine:
    """가격 정책 룰 평가 엔진.

    1) 활성 룰을 우선순위 순으로 정렬
    2) SKU별로 매칭 룰 적용 (누적)
    3) floor/ceiling 가드 적용
    4) 판매 계정·상품 연결이 확인되지 않는 장부에서는 미리보기만 제공
    """

    def __init__(
        self,
        *,
        store=None,
        rows=None,
        allow_competitors: bool = True,
        allow_owner_sheets: bool = True,
        competitor_monitor=None,
    ):
        self._store = store
        self._rows = rows
        self._allow_competitors = bool(allow_competitors)
        self._allow_owner_sheets = bool(allow_owner_sheets)
        self._competitor_monitor = competitor_monitor

    # ── 공개 API ────────────────────────────────────────────────────────────

    def evaluate(self, dry_run: Optional[bool] = None, product_filter: Optional[set] = None) -> dict:
        """수동·환율·예약 실행 공통 미리보기. 장부의 SKU만으로 마켓 계정을 특정할 수 없다."""
        from src.pricing.rule import PricingRuleStore

        result = {
            "evaluated": 0, "changed": 0, "applied": 0, "proposed": 0, "skipped": 0,
            "errors": [], "details": [], "missing_prices": [], "dry_run": True,
            "run_at": datetime.now(tz=timezone.utc).isoformat(),
        }
        try:
            store = self._store if self._store is not None else PricingRuleStore()
            rules = store.active_sorted()
            if store.broken():
                result["errors"].append("읽을 수 없는 규칙을 제외했어요. 조건을 확인해 주세요.")
            if not rules or (product_filter is not None and not product_filter):
                return result
            rows = (
                (self._rows() if callable(self._rows) else list(self._rows))
                if self._rows is not None
                else self._get_catalog_rows()
            )
            fx_rates = self._get_fx_rates()
        except Exception:
            logger.exception("가격 규칙 또는 상품 조회 실패")
            result["errors"].append("규칙이나 상품을 불러오지 못했어요.")
            return result

        for row in rows:
            sku = str(row.get("sku") or "").strip()
            if not sku or (product_filter is not None and sku not in product_filter):
                continue
            try:
                current = self._parse_price(row.get("sell_price_krw"))
                if current is None or not current.is_finite() or current <= 0:
                    result["missing_prices"].append(sku)
                    result["skipped"] += 1
                    continue
                result["evaluated"] += 1
                candidate = current
                names = []
                minimum = Decimal(0)
                for rule in rules:
                    if not self._scope_matches(rule, row) or not self._triggers_pass(rule, row, fx_rates):
                        continue
                    if rule.action_kind == "notify_only":
                        continue
                    if rule.action_kind in ("set_margin", "landed_cost_margin"):
                        minimum = max(minimum, rule.action_value)
                    candidate = self._apply_action(rule, row, candidate, fx_rates)
                    candidate = self._clamp(candidate, rule.action_floor_krw, rule.action_ceiling_krw)
                    names.append(rule.name)
                if candidate == current:
                    continue
                guard = self._guard(row, candidate, minimum, fx_rates)
                result["details"].append({
                    "sku": sku, "old": int(current), "new": int(candidate), "rules": names,
                    "delta_pct": round(float((candidate - current) / current * 100), 2),
                    "guard_allowed": guard["ok"], "guard_reason": guard["reason"],
                    "net_pct": guard["net_pct"], "auto_applied": False,
                })
                if guard["ok"]:
                    result["proposed"] += 1
                else:
                    result["skipped"] += 1
            except Exception:
                logger.exception("가격 평가 실패: %s", sku)
                result["errors"].append(f"{sku} 계산에 필요한 값을 확인해 주세요.")
        return result

    @staticmethod
    def _guard(row, price, minimum, rates):
        from src.price import send_guard

        currency = str(row.get("buy_currency") or "").strip().upper()
        landed = row.get("landed_krw") or None
        if not landed and (currency == "KRW" or not rates.get(currency + "KRW")):
            return {"ok": False, "reason": "도착원가나 환율 확인 필요", "net_pct": None, "floor_krw": None}
        guard = send_guard(int(price), row.get("market"), buy_price=row.get("buy_price"),
                           buy_currency=currency, landed_krw=landed, fx_rates=rates,
                           min_margin_pct=minimum)
        if guard["code"] == "fee_unknown":
            guard["reason"] = "마켓과 수수료 확인 필요"
        return guard

    def _env_dry_run(self) -> bool:
        return os.getenv("PRICING_DRY_RUN", "1") != "0"

    def _get_catalog_rows(self) -> List[dict]:
        """Sheets catalog 워크시트에서 active 상품 조회."""
        try:
            from src.utils.sheets import get_worksheet
            ws = get_worksheet("catalog")
            rows = ws.get_all_records()
            return [r for r in rows if str(r.get("status", "")).strip().lower() == "active"]
        except Exception as exc:
            raise RuntimeError("상품을 읽지 못했어요") from exc

    def _get_fx_rates(self) -> dict:
        from src.price import sell_fx_rates
        rates, info = sell_fx_rates()
        return {cur + "KRW": rates[cur + "KRW"] for cur, meta in info.items()
                if meta["source"] in ("live", "env")}

    def _parse_price(self, val) -> Optional[Decimal]:
        if val is None or val == "":
            return None
        try:
            return Decimal(str(val))
        except Exception:
            return None

    def _scope_matches(self, rule, sku_row: dict) -> bool:
        """룰 적용 범위가 이 SKU에 해당하는지 확인."""
        scope = rule.scope_type
        if scope == "all":
            return True
        elif scope == "domain":
            src_url = str(sku_row.get("src_url", ""))
            return rule.scope_value.lower() in src_url.lower()
        elif scope == "category":
            category = str(sku_row.get("category", ""))
            return rule.scope_value.lower() == category.lower()
        elif scope == "sku_list":
            sku_list = [s.strip() for s in rule.scope_value.split(",")]
            return sku_row.get("sku", "") in sku_list
        return False

    def _triggers_pass(self, rule, sku_row: dict, fx_rates: dict) -> bool:
        """룰의 모든 트리거 조건이 충족되는지 확인 (AND 결합)."""
        for trigger in rule.triggers:
            if not self._eval_trigger(trigger, sku_row, fx_rates):
                return False
        return True

    def _eval_trigger(self, trigger: dict, sku_row: dict, fx_rates: dict) -> bool:
        """단일 트리거 평가."""
        kind = trigger.get("kind", "")

        if kind == "min_margin_pct":
            margin_pct = self._parse_price(sku_row.get("margin_pct"))
            if margin_pct is None and self._rows is not None:
                self_price = self._parse_price(sku_row.get("sell_price_krw"))
                if self_price is not None and self_price > 0:
                    net = self._guard(sku_row, self_price, Decimal(0), fx_rates).get("net_pct")
                    if net is not None:
                        margin_pct = self._parse_price(net)
            if margin_pct is None:
                return False
            return self._compare(margin_pct, trigger)

        elif kind == "fx_change_pct":
            currency = trigger.get("currency", "USD")
            rate_key = f"{currency}KRW"
            current_rate = fx_rates.get(rate_key) or fx_rates.get(currency)
            if not current_rate:
                return False
            # 7일 전 환율 비교 (없으면 트리거 스킵)
            base_rate = self._get_base_fx_rate(currency)
            if not base_rate or base_rate == 0:
                return False
            change_pct = abs((Decimal(str(current_rate)) - base_rate) / base_rate * 100)
            return self._compare(change_pct, trigger)

        elif kind == "stock_qty":
            stock = self._parse_price(sku_row.get("stock") or sku_row.get("stock_qty"))
            if stock is None:
                return False
            return self._compare(stock, trigger)

        elif kind == "weekday":
            from datetime import datetime
            weekday_names = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
            today = weekday_names[datetime.now().weekday()]
            in_list = [w.lower() for w in trigger.get("in", [])]
            return today in in_list

        elif kind == "season":
            from datetime import datetime
            month = datetime.now().month
            season_map = {
                "spring": [3, 4, 5],
                "summer": [6, 7, 8],
                "fall": [9, 10, 11],
                "winter": [12, 1, 2],
            }
            target_season = trigger.get("value", "").lower()
            return month in season_map.get(target_season, [])

        elif kind == "date_range":
            from datetime import date
            today = date.today().isoformat()
            start = trigger.get("start", "")
            end = trigger.get("end", "")
            return (not start or today >= start) and (not end or today <= end)

        elif kind == "competitor_min_lt_self":
            if not self._allow_competitors:
                return False
            # 경쟁사 최저가 < 자사가 데이터 (competitor_prices 시트)
            competitor_price = self._get_competitor_min_price(sku_row.get("sku", ""))
            if competitor_price is None:
                return False
            self_price = self._parse_price(sku_row.get("sell_price_krw"))
            if self_price is None:
                return False
            margin_pct = Decimal(str(trigger.get("margin_pct", "0")))
            threshold = self_price * (1 - margin_pct / 100)
            return competitor_price < threshold

        elif kind == "days_since_listing":
            listed_at = sku_row.get("listed_at") or sku_row.get("created_at")
            if not listed_at:
                return False
            from datetime import datetime
            try:
                listed_dt = datetime.fromisoformat(str(listed_at)[:10])
                days = (datetime.now() - listed_dt).days
                return self._compare(Decimal(str(days)), trigger)
            except Exception:
                return False

        logger.debug("알 수 없는 트리거 종류: %s", kind)
        return False

    def _compare(self, val: Decimal, trigger: dict) -> bool:
        """op 연산자로 비교."""
        op = trigger.get("op", "<")
        threshold = Decimal(str(trigger.get("value", "0")))
        if op == "<":
            return val < threshold
        elif op == "<=":
            return val <= threshold
        elif op == ">":
            return val > threshold
        elif op == ">=":
            return val >= threshold
        elif op == "==":
            return val == threshold
        elif op == "!=":
            return val != threshold
        return False

    def _apply_action(self, rule, sku_row: dict, current_price: Decimal, fx_rates: dict) -> Decimal:
        """액션 적용하여 새 가격 반환."""
        action = rule.action_kind
        val = rule.action_value

        if action == "match_lowest":
            if not self._allow_competitors:
                return current_price
            if self._competitor_monitor is not None:
                lowest = self._competitor_monitor.get_lowest_price(str(sku_row.get("sku") or ""))
            else:
                from src.pricing.competitor_monitor import CompetitorMonitor
                lowest = CompetitorMonitor().get_lowest_price(str(sku_row.get("sku") or ""))
            if lowest and lowest > 0:
                return (lowest * (1 + val / 100)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
            return current_price

        if action in ("set_margin", "landed_cost_margin"):
            guard = self._guard(sku_row, current_price, val, fx_rates)
            if guard["floor_krw"] is None:
                raise ValueError(guard["reason"] or "목표 마진 확인 필요")
            return Decimal(guard["floor_krw"])

        elif action == "multiply":
            return (current_price * val).quantize(Decimal("1"), rounding=ROUND_HALF_UP)

        elif action == "add":
            return (current_price + val).quantize(Decimal("1"), rounding=ROUND_HALF_UP)

        elif action == "match_competitor":
            competitor_price = self._get_competitor_min_price(sku_row.get("sku", ""))
            if competitor_price:
                new_price = competitor_price + val
                return max(new_price, Decimal("1")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)

        elif action == "competitor_minus_pct":
            competitor_price = self._get_competitor_min_price(sku_row.get("sku", ""))
            if competitor_price:
                pct = val / 100
                new_price = competitor_price * (1 - pct)
                return max(new_price, Decimal("1")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)

        elif action == "notify_only":
            return current_price  # 가격 변경 없음

        return current_price

    def _clamp(self, price: Decimal, floor_krw: Optional[int], ceiling_krw: Optional[int]) -> Decimal:
        """floor/ceiling 가드 클램핑."""
        if floor_krw and price < Decimal(str(floor_krw)):
            price = Decimal(str(floor_krw))
        if ceiling_krw and price > Decimal(str(ceiling_krw)):
            price = Decimal(str(ceiling_krw))
        return price

    def _get_base_fx_rate(self, currency: str) -> Optional[Decimal]:
        """7일 전 기준 환율 (FX 히스토리에서 조회)."""
        if not self._allow_owner_sheets:
            return None
        try:
            from src.fx.history import FXHistory
            history = FXHistory()
            rate = history.get_rate_n_days_ago(currency, days=7)
            if rate:
                return Decimal(str(rate))
        except Exception:
            pass
        return None

    def _get_competitor_min_price(self, sku: str) -> Optional[Decimal]:
        """경쟁사 최저가 조회 (competitor_prices 시트 또는 셀러 전용 모니터)."""
        if not self._allow_competitors:
            return None
        if self._competitor_monitor is not None:
            return self._competitor_monitor.get_lowest_price(str(sku or ""))
        try:
            from src.utils.sheets import get_worksheet
            ws = get_worksheet("competitor_prices")
            rows = ws.get_all_records()
            prices = []
            for row in rows:
                if str(row.get("sku", "")) == sku:
                    p = row.get("competitor_price_krw")
                    if p:
                        prices.append(Decimal(str(p)))
            if prices:
                return min(prices)
        except Exception:
            pass
        return None
