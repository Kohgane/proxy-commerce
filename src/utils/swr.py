"""감독 12-09 아침 1·2 — 화면이 바깥(구글 시트·환율)을 기다리지 않게 하는 작은 기억.

실측(12-09 운영): 로그인한 화면마다 요금제 조회가 구글 시트를 통째로 읽어 **요청마다 1.3초**가 나갔다
(`/seller/m` 1.5초 중 1.33초 · 대시보드는 여기에 소싱처 시트·환율이 더 붙어 바깥 5.9초).

규칙
- 값이 있고 `ttl` 안이면 그대로 돌려준다(바깥 호출 0).
- 값이 묵었으면 **묵은 값을 바로 돌려주고** 뒤에서 한 번만 다시 읽는다(같은 열쇠로 동시에 둘이 읽지 않는다).
- 값이 아예 없을 때만 그 자리에서 읽는다(프로세스가 뜬 뒤 첫 한 번).
- 읽기가 실패하면 묵은 값을 그대로 둔다 — 실패를 값으로 기억하지 않는다.
- 값이 없는데 읽기가 실패하면 `fail_ttl`(30초) 동안은 **다시 부르지 않고 바로 실패를 올린다** — 바깥이 죽었을 때
  화면마다 그 시간을 다시 기다리지 않게(부르는 쪽은 예전처럼 자기 폴백으로 간다).
- 쓰는 쪽은 `drop(열쇠)`로 지운다 — 쓴 프로세스는 다음 읽기에서 새 값을 본다.

프로세스 안 기억이다. 일꾼이 여럿이면 다른 일꾼은 `ttl`만큼 늦게 본다 — 그래서 **보여 주기용 값**에만 쓴다
(돈을 깎거나 한도를 재는 자리는 원본을 읽는다).
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Dict, Tuple

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_VAL: Dict[str, Tuple[float, Any]] = {}
_BUSY: Dict[str, bool] = {}
_FAIL: Dict[str, float] = {}
_ERR: Dict[str, str] = {}
STATS = {"hit": 0, "stale": 0, "load": 0, "bg": 0, "bg_fail": 0, "fail_fast": 0}


class RecentFailure(RuntimeError):
    """방금 읽기에 실패했다 — 잠시 다시 부르지 않는다."""


def get(key: str, loader: Callable[[], Any], *, ttl: float = 60.0, background: bool = True, fail_ttl: float = 30.0,
        fail_behind: bool = False) -> Any:
    """`fail_behind=True`(화면용 값): 한 번 실패한 열쇠는 **다시는 그 자리에서 읽지 않는다** — `fail_ttl` 안에는 바로 실패를 올리고,
    지난 뒤에는 뒤에서 다시 읽기를 걸어 두고 역시 바로 실패를 올린다(부르는 쪽 폴백). 읽히면 그다음부터 값이 나온다.
    12-09 운영: 소싱처 수·마켓 상품 현황 읽기가 매번 실패(또는 빈 시트)로 끝나 기억되지 않아, 대시보드가 열 때마다 4~5초를 다시 기다렸다."""
    now = time.time()
    with _LOCK:
        hit = _VAL.get(key)
        failed_at = _FAIL.get(key)
    if hit is not None:
        at, val = hit
        if now - at < ttl:
            STATS["hit"] += 1
            return val
        if background:
            STATS["stale"] += 1
            _refresh_async(key, loader)
            return val
    if hit is None and failed_at is not None:
        if now - failed_at < fail_ttl:
            STATS["fail_fast"] += 1
            raise RecentFailure(key[:40])
        if fail_behind:
            STATS["fail_fast"] += 1
            _refresh_async(key, loader)
            raise RecentFailure(key[:40])
    STATS["load"] += 1
    try:
        val = loader()
    except Exception as exc:
        with _LOCK:
            _FAIL[key] = time.time()
            _ERR[key] = f"{type(exc).__name__}: {str(exc)[:120]}"
        raise
    with _LOCK:
        _VAL[key] = (time.time(), val)
        _FAIL.pop(key, None)
        _ERR.pop(key, None)
    return val


def _refresh_async(key: str, loader: Callable[[], Any]) -> None:
    with _LOCK:
        if _BUSY.get(key):
            return
        _BUSY[key] = True
    _spawn(key, loader)


def _spawn(key: str, loader: Callable[[], Any]):
    """뒤에서 다시 읽는 스레드(테스트는 이 함수만 바꿔 그 자리에서 돌린다)."""
    t = threading.Thread(target=_work, args=(key, loader), name="swr-" + key[:24], daemon=True)
    t.start()
    return t


def _work(key: str, loader: Callable[[], Any]) -> None:
    try:
        val = loader()
        with _LOCK:
            _VAL[key] = (time.time(), val)
            _FAIL.pop(key, None)
            _ERR.pop(key, None)
        STATS["bg"] += 1
    except Exception as exc:                                       # noqa: BLE001 — 실패는 묵은 값을 그대로 둔다
        STATS["bg_fail"] += 1
        with _LOCK:
            _FAIL[key] = time.time()
            _ERR[key] = f"{type(exc).__name__}: {str(exc)[:120]}"
        logger.warning("[기억 갱신] %s 실패: %s", key[:40], type(exc).__name__)
    finally:
        with _LOCK:
            _BUSY.pop(key, None)


def ages() -> Dict[str, int]:
    """기억하고 있는 열쇠 → 묵은 초(진단용 · 값은 싣지 않는다)."""
    now = time.time()
    with _LOCK:
        return {k: int(now - at) for k, (at, _v) in _VAL.items()}


def errors() -> Dict[str, str]:
    """열쇠 → 마지막 읽기 실패(종류: 글 120자) — 진단용. 읽히면 지워진다."""
    with _LOCK:
        return dict(_ERR)


def peek(key: str):
    """기억에 있는 값(없으면 None) — 바깥을 부르지 않는다."""
    with _LOCK:
        hit = _VAL.get(key)
    return hit[1] if hit is not None else None


def drop(key: str = "", *, prefix: str = "") -> None:
    with _LOCK:
        if key:
            _VAL.pop(key, None)
            _FAIL.pop(key, None)
            _ERR.pop(key, None)
        if prefix:
            for k in [k for k in list(_VAL) + list(_FAIL) if k.startswith(prefix)]:
                _VAL.pop(k, None)
                _FAIL.pop(k, None)


def clear() -> None:
    with _LOCK:
        _VAL.clear()
        _BUSY.clear()
        _FAIL.clear()
        _ERR.clear()


def refresh_failed(key: str) -> bool:
    """A previous value may still be cached after a failed refresh."""
    with _LOCK:
        return key in _FAIL
