"""src/seller_console/own_pricing_rules.py — 셀러마다 따로 두는 「가격 규칙」.

오너의 시트(`pricing_rules` · `catalog` · `competitor_prices` 한 벌)와는 완전히 분리된 저장소다.
셀러 번호마다 `app_state` 한 줄(`own_pricing_rules:<셀러>`)에 담아 남의 규칙·상품이 섞이지 않게 한다.
저장·조회 실패는 예외 그대로 올린다 — 못 읽은 것을 「0개」로 보이지 않게 호출부가 처리한다.
"""
from __future__ import annotations

import json
import logging
from typing import List, Optional

from src.db import image_translate_queue_pg as state
from src.pricing.rule import PricingRule, check_rule

logger = logging.getLogger(__name__)

MAX_RULES = 50
UNSUPPORTED_ACTIONS = ("match_competitor", "competitor_minus_pct", "match_lowest")
UNSUPPORTED_TRIGGERS = ("competitor_min_lt_self",)


class LimitReached(ValueError):
    """한 사람이 만들 수 있는 규칙 수를 다 썼다."""


def _key(owner: str) -> str:
    owner = str(owner or "").strip()
    if owner in ("", "default"):
        raise ValueError("셀러 번호 없이 가격 규칙을 읽거나 쓸 수 없다")
    return "own_pricing_rules:" + owner


def check_own_rule(rule: PricingRule) -> str:
    """셀러 자기 규칙 저장 전 검증 — 미지원 환율 변동 조건만 막는다."""
    why = check_rule(rule)
    if why:
        return why
    if any(
        isinstance(t, dict) and t.get("kind") == "fx_change_pct"
        for t in (rule.triggers or ())
    ):
        return "환율 변동 조건은 아직 준비 중이에요. 다른 조건을 골라 주세요."
    return ""


class OwnPricingRuleStore:
    """셀러별 `app_state` 가격 규칙 저장소 (시뮬레이션 전용 — dry_run 항상 True)."""

    def __init__(self, owner: str) -> None:
        self.owner = str(owner or "").strip()
        self._storage_key = _key(self.owner)

    def _raw_rows(self) -> List[dict]:
        data = state.state_get(self._storage_key)
        return [dict(r) for r in ((data or {}).get("rows") or []) if isinstance(r, dict)]

    def list_all(self) -> List[PricingRule]:
        """활성·비활성 모든 규칙 (우선순위 오름차순). 깨진 줄은 건너뛰고 `broken()`으로 따로 본다."""
        rules: List[PricingRule] = []
        for row in self._raw_rows():
            try:
                rules.append(PricingRule.from_dict(row))
            except Exception as exc:                               # noqa: BLE001
                logger.warning("셀러 가격 규칙 파싱 실패: %s", type(exc).__name__)
        return sorted(rules, key=lambda r: (r.priority, r.rule_id))

    def broken(self) -> List[dict]:
        """읽을 수 없는 규칙 `{rule_id, name, why}` — 실행되지 않는다."""
        out: List[dict] = []
        for idx, row in enumerate(self._raw_rows()):
            try:
                PricingRule.from_dict(row)
            except Exception as exc:                               # noqa: BLE001
                why = str(exc) if type(exc) is ValueError else "저장된 값이 깨져 있어요."
                out.append({
                    "rule_id": str(row.get("rule_id") or f"__broken_{idx}__"),
                    "name": str(row.get("name") or ""),
                    "why": why,
                })
        return out

    def active_sorted(self) -> List[PricingRule]:
        return [r for r in self.list_all() if r.enabled]

    def get(self, rule_id: str) -> Optional[PricingRule]:
        target = str(rule_id or "")
        for rule in self.list_all():
            if rule.rule_id == target:
                return rule
        return None

    def create(self, rule: PricingRule) -> PricingRule:
        rule.dry_run = True

        def put(current: dict) -> dict:
            cur = current or {}
            rows = [dict(x) for x in (cur.get("rows") or []) if isinstance(x, dict)]
            if any(str(x.get("rule_id")) == rule.rule_id for x in rows):
                raise ValueError("같은 ID의 규칙이 이미 있어요.")
            if len(rows) >= MAX_RULES:
                raise LimitReached(f"가격 규칙은 {MAX_RULES}개까지 만들 수 있어요. 안 쓰는 규칙을 먼저 삭제해 주세요.")
            rows.append(rule.to_dict())
            return {**cur, "rows": rows}

        state.state_update(self._storage_key, put)
        return rule

    def update(self, rule: PricingRule) -> bool:
        rule.dry_run = True
        hit = False

        def put(current: dict) -> dict:
            nonlocal hit
            cur = current or {}
            rows = [dict(x) for x in (cur.get("rows") or []) if isinstance(x, dict)]
            for i, existing in enumerate(rows):
                if str(existing.get("rule_id")) == rule.rule_id:
                    rows[i] = rule.to_dict()
                    hit = True
                    break
            return {**cur, "rows": rows}

        state.state_update(self._storage_key, put)
        return hit

    def delete(self, rule_id: str) -> bool:
        target = str(rule_id or "")
        removed = False

        def drop(current: dict) -> dict:
            nonlocal removed
            cur = current or {}
            rows = [dict(x) for x in (cur.get("rows") or []) if isinstance(x, dict)]
            if target.startswith("__broken_") and target.endswith("__"):
                try:
                    idx = int(target[9:-2])
                except ValueError:
                    return {**cur, "rows": rows}
                if 0 <= idx < len(rows) and not str(rows[idx].get("rule_id") or ""):
                    try:
                        PricingRule.from_dict(rows[idx])
                    except Exception:                              # noqa: BLE001
                        rows.pop(idx)
                        removed = True
                return {**cur, "rows": rows}
            filtered = [x for x in rows if str(x.get("rule_id")) != target]
            if len(filtered) != len(rows):
                removed = True
            return {**cur, "rows": filtered}

        state.state_update(self._storage_key, drop)
        return removed

    def toggle(self, rule_id: str) -> Optional[bool]:
        target = str(rule_id or "")
        new_state: Optional[bool] = None

        def flip(current: dict) -> dict:
            nonlocal new_state
            cur = current or {}
            rows = [dict(x) for x in (cur.get("rows") or []) if isinstance(x, dict)]
            for x in rows:
                if str(x.get("rule_id")) == target:
                    cur_en = PricingRule.from_dict(x).enabled
                    new_state = not cur_en
                    x["enabled"] = new_state
                    break
            return {**cur, "rows": rows}

        state.state_update(self._storage_key, flip)
        return new_state

    def reorder(self, ordered_ids: List[str]) -> bool:
        rank = {str(rid): (i + 1) * 10 for i, rid in enumerate(ordered_ids)}

        def put(current: dict) -> dict:
            cur = current or {}
            rows = [dict(x) for x in (cur.get("rows") or []) if isinstance(x, dict)]
            for x in rows:
                rid = str(x.get("rule_id") or "")
                if rid in rank:
                    x["priority"] = rank[rid]
            return {**cur, "rows": rows}

        state.state_update(self._storage_key, put)
        return True


def forget(owner: str) -> int:
    """계정 삭제 — 이 셀러의 가격 규칙 목록을 통째로 지운다. 지운 규칙 수."""
    key = _key(owner)
    n = len(((state.state_get(key) or {}).get("rows")) or [])
    state.state_delete(key)
    return n


def unlisted_count_for_seller(seller_ids) -> int:
    """수집은 했지만 아직 어느 마켓에도 올리지 않은 상품 수 — 미리보기가 「0개」일 때 왜 빠졌는지 말해 주려고 센다."""
    from . import collect_history_store as chs
    from . import listing_status as LS

    ids = {str(x).strip() for x in (seller_ids or ()) if str(x or "").strip()}
    if not ids:
        return 0
    n = 0
    for it in chs.list_items(seller_ids=ids, days=36500, discarded=False, extra_keys=["uploaded"]):
        raw_ex = it.get("extra_json")
        if raw_ex:
            try:
                ex = json.loads(raw_ex) or {}
            except Exception:                                      # noqa: BLE001
                ex = {}
        else:
            ex = it.get("extra") if isinstance(it.get("extra"), dict) else {}
        if not LS.records(ex):
            n += 1
    return n


def catalog_rows_for_seller(seller_ids) -> List[dict]:
    """미리보기 평가용 행 — 이 셀러가 실제로 올린 수집 상품에서만 만든다(오너 시트 조회 0)."""
    from . import collect_history_store as chs
    from . import listing_status as LS
    from .my_listings import _int, bucket_of

    ids = {str(x).strip() for x in (seller_ids or ()) if str(x or "").strip()}
    if not ids:
        return []
    items = chs.list_items(
        seller_ids=ids,
        days=36500,
        discarded=False,
        extra_keys=["uploaded", "category", "stock", "stock_qty", "landed_krw", "price"],
    )
    out: List[dict] = []
    for it in items:
        raw_ex = it.get("extra_json")
        if raw_ex:
            try:
                ex = json.loads(raw_ex) or {}
            except Exception:                                      # noqa: BLE001
                ex = {}
        else:
            ex = it.get("extra") if isinstance(it.get("extra"), dict) else {}
        for rec in LS.records(ex):
            m = str(rec.get("market") or "")
            base = m.split(":", 1)[0]
            rv = rec.get("review") or {}
            if bucket_of(m, rv) in ("stopped", "rejected"):
                continue
            pid = str(rec.get("shown_no") or rec.get("product_id") or "").strip() or str(it.get("id") or "")
            sell_krw = (
                _int(rv.get("price"))
                or _int((rec.get("sent") or {}).get("sale_price"))
                or _int((rec.get("price") or {}).get("sell_krw"))
            )
            buy_price = it.get("price") if it.get("price") not in (None, "") else ex.get("price")
            buy_currency = str(it.get("currency") or "").strip().upper()
            landed_krw = (rec.get("price") or {}).get("landed_krw") or ex.get("landed_krw") or None
            out.append({
                "sku": f"{base}:{pid}" if base else pid,
                "title": str(it.get("title") or "").strip(),
                "status": "active",
                "market": base,
                "sell_price_krw": sell_krw if sell_krw > 0 else "",
                "buy_price": buy_price,
                "buy_currency": buy_currency,
                "landed_krw": landed_krw,
                "src_url": str(it.get("url") or ""),
                "category": str(ex.get("category") or ""),
                "stock": ex.get("stock") if ex.get("stock") is not None else ex.get("stock_qty"),
                "listed_at": str(rec.get("at") or it.get("collected_at") or ""),
            })
    return out
