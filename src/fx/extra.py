"""오너 12-04 오후 감독 3 — 「통화 앱 밖」 통화(GBP · SGD · HKD · TWD · SEK …)를 앱 환율 표에 — **실시간 환율 길 그대로**.

- 값은 실시간 출처에서만(frankfurter = ECB 기준 · 없는 통화는 open.er-api). 고정 기본값을 지어 넣지 않는다(임의 환산 금지).
- 한 번 받은 표는 앱 상태(`fx:extra`)에 날짜와 함께 두고 12시간 동안 다시 안 묻는다 · 못 받으면 30분 쉬었다가.
- 3일 넘은 표는 쓰지 않는다 → 그 통화는 예전처럼 「앱이 환산 못 함」(원가 미확인 쪽)으로 남는다.
- 돌려주는 값 = 그 통화 1단위가 몇 원인가(Decimal) — `src/price.py`의 `<CUR>KRW` 키로 합쳐진다.
"""
from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timezone
from decimal import Decimal
from typing import Callable, Dict, Optional

logger = logging.getLogger(__name__)

KEY = "fx:extra"
EXTRA = ("GBP", "SGD", "HKD", "TWD", "SEK", "AUD", "CAD", "CHF", "DKK", "NOK", "NZD", "THB", "MYR")
TTL_SEC = 12 * 3600
RETRY_SEC = 30 * 60
MAX_AGE_SEC = 3 * 24 * 3600
_MEM: Dict = {"at": 0.0, "rates": {}, "fail_at": 0.0}


def _st():
    from src.db import image_translate_queue_pg as st
    return st


def _disabled() -> bool:
    """판매가 환율과 같은 스위치 — `FX_USE_LIVE`가 **명시적 0**(시험)이거나 `FX_DISABLE_NETWORK=1`이면 실시간을 안 본다."""
    return os.getenv("FX_DISABLE_NETWORK", "0") == "1" or os.getenv("FX_USE_LIVE") == "0"


def _http_get(url: str):
    import requests
    return requests.get(url, timeout=10).json()


def fetch_live(get: Optional[Callable] = None) -> Dict[str, str]:
    """실시간 표 — {통화: '1단위 원화'}. frankfurter(KRW 기준 한 번) → 없는 통화만 open.er-api(USD 기준 교차)."""
    get = get or _http_get
    out: Dict[str, str] = {}
    try:
        j = get("https://api.frankfurter.app/latest?from=KRW&to=" + ",".join(EXTRA))
        for c, v in ((j or {}).get("rates") or {}).items():
            if c in EXTRA and float(v) > 0:
                out[c] = str(round(1 / float(v), 6))
    except Exception as exc:                                       # noqa: BLE001 — 다음 출처로
        logger.info("[환율 표 넓히기] frankfurter 못 받음: %s", exc)
    miss = [c for c in EXTRA if c not in out]
    if miss:
        try:
            j = get("https://open.er-api.com/v6/latest/USD")
            r = (j or {}).get("rates") or {}
            krw = float(r.get("KRW") or 0)
            for c in miss:
                if krw > 0 and float(r.get(c) or 0) > 0:
                    out[c] = str(round(krw / float(r[c]), 6))
        except Exception as exc:                                   # noqa: BLE001
            logger.info("[환율 표 넓히기] open.er-api 못 받음: %s", exc)
    return out


def rates(*, now: Optional[float] = None, get: Optional[Callable] = None, fresh_only: bool = False) -> Dict[str, Decimal]:
    """지금 쓸 수 있는 넓힌 환율 — 없으면 빈 표(그 통화는 예전처럼 못 바꿈)."""
    t = now if now is not None else time.time()
    if _MEM["rates"] and 0 <= t - _MEM["at"] < TTL_SEC:
        return {c: Decimal(v) for c, v in _MEM["rates"].items()}
    saved = {}
    try:
        saved = dict(_st().state_get(KEY) or {})
    except Exception:                                              # noqa: BLE001
        saved = {}
    s_at = float(saved.get("ts") or 0)
    if saved.get("rates") and 0 <= t - s_at < TTL_SEC:
        _MEM.update(at=s_at, rates=dict(saved["rates"]))
        return {c: Decimal(v) for c, v in saved["rates"].items()}
    if not _disabled() and t - float(_MEM.get("fail_at") or 0) > RETRY_SEC:
        got = fetch_live(get)
        if got:
            rec = {"rates": got, "ts": t, "at": datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds"),
                   "via": "frankfurter(ECB) · open.er-api"}
            try:
                _st().state_set(KEY, rec)
            except Exception:                                      # noqa: BLE001
                pass
            _MEM.update(at=t, rates=got)
            return {c: Decimal(v) for c, v in got.items()}
        _MEM["fail_at"] = t
    if not fresh_only and saved.get("rates") and 0 <= t - s_at < MAX_AGE_SEC:              # 새로 못 받았으면 3일 안 표까지만
        return {c: Decimal(v) for c, v in saved["rates"].items()}
    return {}


def pairs() -> Dict[str, Decimal]:
    """`src/price.py`가 합치는 꼴 — {'GBPKRW': Decimal, …}."""
    try:
        return {f"{c}KRW": v for c, v in rates().items()}
    except Exception:                                              # noqa: BLE001 — 환율 표 넓히기 실패가 기본 4통화를 막지 않게
        return {}
