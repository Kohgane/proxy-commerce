"""src/seller_console/own_fx_impact.py — 셀러용 「환율 영향」 분석 (오너 시트 접근 0).

일별 공개 환율(`sell_fx_rates`의 live/env 값만)을 `app_state` 한 줄(`fx_daily_snapshots`)에 남겨
전일 대비 변동률을 계산한다. 오너의 `FXHistory`·`catalog` 시트나 텔레그램 알림은 건드리지 않는다.
저장소 예외는 그대로 올려 호출부가 오류 배너·503으로 정직하게 알리게 한다.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Dict, Optional, Tuple

from src.db import image_translate_queue_pg as state
from src.pricing.fx_impact import FXImpactAnalyzer

logger = logging.getLogger(__name__)

SNAPSHOT_KEY = "fx_daily_snapshots"
CURRENCIES = ("USD", "JPY", "CNY")
_MAX_DAYS = 14


def _zero_changes() -> Dict[str, Decimal]:
    return {c: Decimal("0") for c in CURRENCIES}


def _unpack_rate(entry) -> Tuple[Optional[Decimal], str]:
    """스냅샷 항목 → (양수 환율, source). 옛 문자열 형식은 'live'로 본다."""
    if isinstance(entry, dict):
        raw_val = entry.get("rate")
        src = str(entry.get("source") or "live")
    else:
        raw_val = entry
        src = "live"
    if raw_val in (None, ""):
        return None, src
    try:
        dec = Decimal(str(raw_val))
    except Exception:                                              # noqa: BLE001
        return None, src
    if not dec.is_finite() or dec <= 0:
        return None, src
    return dec, src


def record_and_daily_changes() -> Tuple[Dict[str, Decimal], bool]:
    """오늘의 live/env 환율을 스냅샷에 기록하고 같은 소스끼리 전일 대비 변동률(%)을 돌려준다."""
    today_dt = datetime.now(tz=timezone.utc).date()
    today = today_dt.isoformat()
    today_rates: Dict[str, Dict[str, str]] = {}
    try:
        from src.price import sell_fx_rates
        rates, info = sell_fx_rates()
        for c in CURRENCIES:
            meta = info.get(c) or {}
            src = str(meta.get("source") or "")
            if src not in ("live", "env"):
                continue
            val = rates.get(f"{c}KRW")
            if val is None:
                continue
            dec = Decimal(str(val))
            if dec.is_finite() and dec > 0:
                today_rates[c] = {"rate": str(dec), "source": src}
    except Exception as exc:                                       # noqa: BLE001
        logger.warning("실시간 환율 조회 실패(환율 영향): %s", type(exc).__name__)

    if today_rates:
        def put(current: dict) -> dict:
            cur_days = dict((current or {}).get("days") or {})
            merged = dict(cur_days.get(today) or {})
            merged.update(today_rates)
            cur_days[today] = merged
            keep = sorted(cur_days.keys())[-_MAX_DAYS:]
            return {"days": {k: cur_days[k] for k in keep if isinstance(cur_days.get(k), dict)}}

        updated = state.state_update(SNAPSHOT_KEY, put) or {}
        raw_days = updated.get("days") or {}
    else:
        raw_days = (state.state_get(SNAPSHOT_KEY) or {}).get("days") or {}

    days: Dict[str, Dict[str, object]] = {}
    if isinstance(raw_days, dict):
        days = {str(k): dict(v) for k, v in raw_days.items() if isinstance(v, dict)}

    dates = sorted(days.keys())
    if len(dates) < 2:
        return _zero_changes(), False

    try:
        d_prev = date.fromisoformat(dates[-2])
        d_last = date.fromisoformat(dates[-1])
    except ValueError:
        return _zero_changes(), False
    if (today_dt - d_last).days > 1 or (d_last - d_prev).days > 3:
        return _zero_changes(), False

    prev_map = days[dates[-2]]
    latest_map = days[dates[-1]]
    changes = _zero_changes()
    compared = False
    for c in CURRENCIES:
        prev, prev_src = _unpack_rate(prev_map.get(c))
        latest, latest_src = _unpack_rate(latest_map.get(c))
        if prev is not None and latest is not None and prev_src == latest_src:
            changes[c] = (latest - prev) / prev * Decimal("100")
            compared = True
    return changes, compared


def analyze_for_rows(catalog_rows: list[dict]) -> dict:
    """셀러 자기 상품 행만 대상으로 환율 변동 영향 결과를 돌려준다(알림 발송 0)."""
    changes, baseline_ready = record_and_daily_changes()
    analyzer = FXImpactAnalyzer()
    analyzer.daily_changes = lambda: changes
    alerts = analyzer.detect_alerts()
    impacted = analyzer.impacted_products(catalog_rows=list(catalog_rows or []))
    return {
        "alerts": alerts,
        "impacted": impacted,
        "threshold_pct": float(analyzer.alert_threshold_pct),
        "baseline_ready": baseline_ready,
    }
