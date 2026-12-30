"""src/pricing/rule.py — 가격 정책 룰 모델 + 저장소 (Phase 136).

PricingRule: 단일 가격 정책 룰 dataclass
PricingRuleStore: Sheets 기반 룰 CRUD
"""
from __future__ import annotations

import logging
import os
import json
import threading
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import List, Optional

from src.utils.persistent_store import PersistentStore

logger = logging.getLogger(__name__)

_WORKSHEET_NAME = "pricing_rules"
_HEADERS = [
    "rule_id", "name", "enabled", "priority",
    "scope_type", "scope_value",
    "triggers_json",
    "action_kind", "action_value", "action_floor_krw", "action_ceiling_krw",
    "dry_run", "notify_threshold_pct",
    "last_run_at", "last_changed_count",
]


SCOPES = ("all", "domain", "category", "sku_list")
ACTIONS = ("set_margin", "landed_cost_margin", "multiply", "add", "match_competitor", "competitor_minus_pct", "notify_only")
_OPS = ("<", "<=", ">", ">=", "==", "!=")
_WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_NUMERIC = ("min_margin_pct", "fx_change_pct", "stock_qty", "days_since_listing")


def check_triggers(raw) -> List[dict]:
    """조건 목록을 확인해 돌려준다. 읽을 수 없거나 모르는 조건이면 `ValueError`(사람이 읽는 문장)."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw.strip() else []
        except ValueError:
            raise ValueError("조건을 읽을 수 없어요. 다시 골라 주세요.") from None
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        raise ValueError("조건을 읽을 수 없어요. 다시 골라 주세요.")
    for t in raw:
        kind = t.get("kind") if isinstance(t, dict) else None
        if kind in _NUMERIC:
            try:
                ok = t.get("op", "<") in _OPS and Decimal(str(t.get("value"))).is_finite()
            except Exception:                                      # noqa: BLE001
                ok = False
            if not ok:
                raise ValueError("조건의 숫자가 비어 있거나 잘못됐어요.")
            if kind == "fx_change_pct" and str(t.get("currency", "USD")) not in ("USD", "JPY", "EUR", "CNY"):
                raise ValueError("조건의 통화를 골라 주세요.")
        elif kind == "weekday":
            days = t.get("in")
            if not isinstance(days, list) or not days or any(str(d).lower() not in _WEEKDAYS for d in days):
                raise ValueError("조건의 요일을 골라 주세요.")
        elif kind == "competitor_min_lt_self":
            try:
                Decimal(str(t.get("margin_pct", "0")))
            except Exception:                                      # noqa: BLE001
                raise ValueError("조건의 숫자가 비어 있거나 잘못됐어요.") from None
        elif kind == "season":
            if str(t.get("value", "")).lower() not in ("spring", "summer", "fall", "winter"):
                raise ValueError("조건의 계절을 골라 주세요.")
        elif kind != "date_range":
            raise ValueError("모르는 조건이 들어 있어요. 다시 골라 주세요.")
    return raw


RULE_NAME_MAX = 40


def check_rule(rule: "PricingRule") -> str:
    """저장하기 전 확인 → 문제 있으면 사람이 읽는 문장, 없으면 빈 문자열."""
    v = rule.action_value
    if not v.is_finite():
        return "올바른 숫자를 적어 주세요."
    if not str(rule.name or "").strip():
        return "규칙 이름을 적어 주세요."
    # 12-30 감독(사용성 39): 500자 이름·음수 최저가·음수 순서가 그대로 저장돼 카드에 「최저 -5원」이 찍혔다.
    if len(str(rule.name).strip()) > RULE_NAME_MAX:
        return f"규칙 이름은 {RULE_NAME_MAX}자 안으로 적어 주세요."
    if int(rule.priority or 0) < 0:
        return "적용 순서는 0 이상으로 적어 주세요."
    if rule.scope_type not in SCOPES:
        return "어떤 상품에 쓸지 골라 주세요."
    if rule.scope_type != "all" and not str(rule.scope_value or "").strip():
        return "어떤 상품에 쓸지 적어 주세요."
    if rule.action_kind not in ACTIONS:
        return "무엇을 할지 골라 주세요."
    if rule.action_kind in ("set_margin", "landed_cost_margin") and not 0 < v < 100:
        return "마진은 0보다 크고 100보다 작게 적어 주세요."
    if rule.action_kind == "multiply" and not Decimal("0.1") <= v <= 10:
        return "값을 올리거나 내리는 비율이 너무 커요."
    if rule.action_kind == "competitor_minus_pct" and not 0 <= v < 100:
        return "경쟁 상품보다 낮출 비율은 0~99로 적어 주세요."
    lo, hi = rule.action_floor_krw, rule.action_ceiling_krw
    if (lo is not None and lo < 0) or (hi is not None and hi < 0):
        return "최저·최고 판매가는 0원 이상으로 적어 주세요."
    if lo and hi and lo > hi:
        return "가장 낮은 값이 가장 높은 값보다 커요."
    n = rule.notify_threshold_pct
    if not n.is_finite() or not 0 <= n <= 100:
        return "큰 변동 알림 기준은 0~100 사이로 적어 주세요."
    return ""


@dataclass
class PricingRule:
    """단일 가격 정책 룰.

    Attributes:
        rule_id: 고유 식별자 (UUID)
        name: 룰 이름 (한국어 가능)
        enabled: 활성 여부
        priority: 평가 순서 (낮을수록 먼저)
        scope_type: 적용 범위 타입 (all / domain / category / sku_list)
        scope_value: 범위 값 (domain 또는 category 문자열, sku_list는 콤마 구분)
        triggers: 트리거 조건 list (AND 결합)
        action_kind: 액션 종류 (set_margin / multiply / add / match_competitor / notify_only)
        action_value: 액션 파라미터
        action_floor_krw: 최저가 가드 (원)
        action_ceiling_krw: 최고가 가드 (원)
        dry_run: True이면 시뮬레이션만 (실제 가격 변경 없음)
        notify_threshold_pct: 이 % 이상 변동 시 텔레그램 알림
        last_run_at: 마지막 실행 시각 (ISO 8601)
        last_changed_count: 마지막 실행 시 변경된 SKU 수
    """

    rule_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    name: str = ""
    enabled: bool = True
    priority: int = 100

    scope_type: str = "all"
    scope_value: str = ""

    triggers: List[dict] = field(default_factory=list)
    # 트리거 예시:
    #   {"kind": "min_margin_pct", "op": "<", "value": 15}
    #   {"kind": "fx_change_pct", "currency": "USD", "op": ">=", "value": 3}
    #   {"kind": "stock_qty", "op": "<=", "value": 5}
    #   {"kind": "weekday", "in": ["sat", "sun"]}
    #   {"kind": "competitor_min_lt_self", "margin_pct": 5}
    #   {"kind": "days_since_listing", "op": ">=", "value": 30}

    action_kind: str = "notify_only"
    action_value: Decimal = field(default_factory=lambda: Decimal("0"))
    action_floor_krw: Optional[int] = None
    action_ceiling_krw: Optional[int] = None

    dry_run: bool = True
    notify_threshold_pct: Decimal = field(default_factory=lambda: Decimal("10"))
    last_run_at: Optional[str] = None
    last_changed_count: int = 0

    def to_dict(self) -> dict:
        """직렬화 (JSON/Sheets 저장용)."""
        return {
            "rule_id": self.rule_id,
            "name": self.name,
            "enabled": self.enabled,
            "priority": self.priority,
            "scope_type": self.scope_type,
            "scope_value": self.scope_value,
            "triggers": self.triggers,
            "action_kind": self.action_kind,
            "action_value": str(self.action_value),
            "action_floor_krw": self.action_floor_krw,
            "action_ceiling_krw": self.action_ceiling_krw,
            "dry_run": self.dry_run,
            "notify_threshold_pct": str(self.notify_threshold_pct),
            "last_run_at": self.last_run_at,
            "last_changed_count": self.last_changed_count,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "PricingRule":
        """역직렬화. 조건(`triggers`)을 읽을 수 없으면 `ValueError`."""
        def _bool(v) -> bool:
            if isinstance(v, bool):
                return v
            return str(v).strip().lower() in ("1", "true", "yes")

        def _int_or_none(v) -> Optional[int]:
            if v is None or v == "":
                return None
            try:
                return int(v)
            except (ValueError, TypeError):
                return None

        # 시트 열 이름은 `triggers_json` — 예전엔 `triggers`만 읽어 시트에서 되읽은 규칙이 조건을 잃고 「항상 적용」이 됐다.
        triggers_raw = d["triggers"] if "triggers" in d else d.get("triggers_json", [])
        # 조건을 못 읽으면 빈 조건(= 항상 적용)으로 바꾸지 않고 오류를 낸다 — 그 규칙은 목록에서 「고쳐야 해요」로 보인다.
        triggers_raw = check_triggers(triggers_raw)

        return cls(
            rule_id=d.get("rule_id") or str(uuid.uuid4()),
            name=d.get("name", ""),
            enabled=_bool(d.get("enabled", True)),
            priority=int(d.get("priority", 100)),
            scope_type=d.get("scope_type", "all"),
            scope_value=d.get("scope_value", ""),
            triggers=triggers_raw,
            action_kind=d.get("action_kind", "notify_only"),
            action_value=Decimal(str(d.get("action_value", "0"))),
            action_floor_krw=_int_or_none(d.get("action_floor_krw")),
            action_ceiling_krw=_int_or_none(d.get("action_ceiling_krw")),
            dry_run=_bool(d.get("dry_run", True)),
            notify_threshold_pct=Decimal(str(d.get("notify_threshold_pct", "10"))),
            last_run_at=d.get("last_run_at") or None,
            last_changed_count=int(d.get("last_changed_count", 0)),
        )


class PricingRuleStore(PersistentStore[PricingRule]):
    """가격 룰 Sheets 저장소.

    Sheets 워크시트 ``pricing_rules`` 에 룰을 저장/조회/수정/삭제.
    키 미설정 또는 Sheets 오류 시 JSONL 영구 저장 폴백.
    """

    _LOCK = threading.RLock()

    def __init__(self):
        fallback_path = os.getenv("PRICING_RULES_FALLBACK_PATH", "data/pricing_rules.jsonl")
        super().__init__(
            sheet_name=_WORKSHEET_NAME,
            fallback_path=Path(fallback_path),
            lock=self._LOCK,
        )

    # ── 내부 헬퍼 ─────────────────────────────────────────────────────────

    def _open_ws(self):
        """Sheets 워크시트 열기 (없으면 생성)."""
        try:
            from src.utils.sheets import get_worksheet
            ws = get_worksheet(_WORKSHEET_NAME, headers=_HEADERS)
            return ws
        except Exception as exc:
            logger.debug("pricing_rules Sheets 열기 실패: %s", exc)
            return None

    def _row_to_rule(self, row: dict) -> PricingRule:
        """Sheets 행 dict → PricingRule."""
        return PricingRule.from_dict(row)

    def _rule_to_row(self, rule: PricingRule) -> list:
        """PricingRule → Sheets 행 list (헤더 순서대로)."""
        d = rule.to_dict()
        return [
            d["rule_id"],
            d["name"],
            str(d["enabled"]),
            str(d["priority"]),
            d["scope_type"],
            d["scope_value"],
            json.dumps(d["triggers"], ensure_ascii=False),
            d["action_kind"],
            d["action_value"],
            str(d["action_floor_krw"] or ""),
            str(d["action_ceiling_krw"] or ""),
            str(d["dry_run"]),
            d["notify_threshold_pct"],
            d["last_run_at"] or "",
            str(d["last_changed_count"]),
        ]

    def _item_to_row(self, item: dict) -> list:
        try:
            return self._rule_to_row(PricingRule.from_dict(item))
        except Exception:                                          # noqa: BLE001 — 읽을 수 없는 줄은 원문 그대로 남긴다
            return [str(item.get(h, "")) for h in _HEADERS]

    def _sheets_available(self) -> bool:
        return self._open_ws() is not None

    def _sheets_read(self) -> list[dict]:
        ws = self._open_ws()
        return ws.get_all_records() if ws is not None else []

    def _sheets_write(self, items: list[dict]) -> bool:
        ws = self._open_ws()
        if ws is None:
            return False
        ws.clear()
        ws.append_row(_HEADERS)
        rows = [self._item_to_row(item) for item in items]
        if rows:
            if hasattr(ws, "append_rows"):
                ws.append_rows(rows)
            else:
                for row in rows:
                    ws.append_row(row)
        return True

    # ── 공개 API ──────────────────────────────────────────────────────────
    #   고쳐 쓰기는 **원문 줄** 단위로 한다 — 읽을 수 없는 줄이 하나 있어도 저장이 막히거나 그 줄이 사라지지 않게.

    def list_all(self) -> List[PricingRule]:
        """모든 룰 조회 (우선순위 오름차순). 읽을 수 없는 줄은 빠진다(`broken`으로 따로 본다)."""
        rules = []
        for row in self.read_all():
            try:
                rules.append(self._row_to_rule(row))
            except Exception as exc:                               # noqa: BLE001
                logger.warning("룰 파싱 실패: %s — %s", row, exc)
        return sorted(rules, key=lambda r: r.priority)

    def broken(self) -> List[dict]:
        """읽을 수 없는 규칙 `{rule_id, name, why}` — 실행되지 않는다."""
        out = []
        for row in self.read_all():
            try:
                self._row_to_rule(row)
            except Exception as exc:                               # noqa: BLE001
                why = str(exc) if type(exc) is ValueError else "저장된 값이 깨져 있어요."
                out.append({"rule_id": str(row.get("rule_id") or ""), "name": str(row.get("name") or ""), "why": why})
        return out

    def active_sorted(self) -> List[PricingRule]:
        """활성 룰만, 우선순위 오름차순."""
        return [r for r in self.list_all() if r.enabled]

    def get(self, rule_id: str) -> Optional[PricingRule]:
        """ID로 룰 조회."""
        for rule in self.list_all():
            if rule.rule_id == rule_id:
                return rule
        return None

    def create(self, rule: PricingRule) -> PricingRule:
        """룰 생성."""
        with self._LOCK:
            self.write_all(self.read_all() + [rule.to_dict()])
        return rule

    def update(self, rule: PricingRule) -> bool:
        """룰 업데이트 (rule_id로 행 찾아 덮어쓰기)."""
        with self._LOCK:
            rows = self.read_all()
            for i, existing in enumerate(rows):
                if str(existing.get("rule_id")) == rule.rule_id:
                    rows[i] = rule.to_dict()
                    self.write_all(rows)
                    return True
        return False

    def delete(self, rule_id: str) -> bool:
        """룰 삭제."""
        with self._LOCK:
            rows = self.read_all()
            filtered = [r for r in rows if str(r.get("rule_id")) != rule_id]
            if len(filtered) == len(rows):
                return False
            self.write_all(filtered)
        return True

    def reorder(self, ordered_ids: List[str]) -> bool:
        """priority를 ordered_ids 순서대로 재설정."""
        with self._LOCK:
            rows = self.read_all()
            rank = {rule_id: (i + 1) * 10 for i, rule_id in enumerate(ordered_ids)}
            for row in rows:
                if str(row.get("rule_id")) in rank:
                    row["priority"] = rank[str(row.get("rule_id"))]
            self.write_all(rows)
        return True

    def toggle(self, rule_id: str) -> Optional[bool]:
        """룰 활성/비활성 토글. 새 상태 반환."""
        rule = self.get(rule_id)
        if not rule:
            return None
        rule.enabled = not rule.enabled
        self.update(rule)
        return rule.enabled

    def update_stats(self, rule_id: str, run_at: str, changed_count: int):
        """실행 통계 업데이트."""
        rule = self.get(rule_id)
        if rule:
            rule.last_run_at = run_at
            rule.last_changed_count = changed_count
            self.update(rule)

    def health_check(self) -> dict:
        try:
            rows = self.read_all()
            return {
                "ok": True,
                "sheets": self._sheets_available(),
                "jsonl_path": str(self.fallback_path),
                "count": len(rows),
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc), "sheets": self._sheets_available(), "jsonl_path": str(self.fallback_path)}
