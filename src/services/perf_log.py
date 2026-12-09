"""감독 12-09 아침 1~3 — 느린 요청을 **운영에서 읽을 수 있게** 남긴다.

요청 로그(JSON)는 서버 출력에만 있어 CC가 읽을 수 없었다 — 「어디가 느린지」를 매번 감독이 손으로 재야 했다.
1초를 넘긴 요청과 지켜보는 화면(대시보드 · 앱 껍데기 · 판매 재개 · 공유 수집 · 로그인)의 요청을 한 줄씩 DB 칸(`perf:log`)에 남긴다.

- 남기는 것: 시각 · 경로(쿼리 없음) · 메서드 · 상태 · 걸린 ms · 구간 ms(db · render · 이름 붙인 구간) · DB 조회 수 · 새 연결 수 ·
  같은 순간 처리 중이던 다른 요청 수(`inflight`) · 누구(admin/user/anon — 계정 식별자 없음).
- 남기지 않는 것: 쿼리 글자 · 머리글 · 본문 · 계정.
- 쓰는 때: 요청이 끝난 **뒤** 프로세스 안 스레드가 모아서 쓴다 — 이 기록 때문에 요청이 느려지지 않는다.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from typing import Dict, List

logger = logging.getLogger(__name__)

KEY = "perf:log"
KEEP = 300
SLOW_MS = 1000.0
#: 느리지 않아도 남기는 화면(앞부분 일치) — 고친 전후를 같은 줄에서 비교하려고
WATCH = ("/seller/dashboard", "/seller/m", "/seller/admin/smartstore-relist", "/seller/collect/share", "/seller/collect/history",
         "/seller/orders", "/auth/login", "/auth/forgot")
FLUSH_SEC = 5.0

_LOCK = threading.Lock()
_BUF: List[Dict] = []
_THREAD = {"t": None}
_INFLIGHT = {"n": 0}


def enter() -> int:
    """요청 시작 — 지금 처리 중인 **다른** 요청 수를 돌려준다."""
    with _LOCK:
        n = _INFLIGHT["n"]
        _INFLIGHT["n"] = n + 1
        return n


def leave() -> None:
    with _LOCK:
        _INFLIGHT["n"] = max(0, _INFLIGHT["n"] - 1)


def inflight() -> int:
    with _LOCK:
        return _INFLIGHT["n"]


def wanted(path: str, elapsed_ms: float) -> bool:
    import os
    if os.getenv("PERF_LOG", "1") == "0":                          # 테스트는 끈다(뒤에서 쓰는 스레드가 다른 테스트의 상태 칸을 건드리지 않게)
        return False
    p = str(path or "")
    if p.startswith(("/static/", "/seller/static/")):
        return False
    return float(elapsed_ms or 0) >= SLOW_MS or p == "/seller/" or any(p.startswith(w) for w in WATCH)


def note(row: Dict) -> None:
    """한 줄을 쌓아 둔다(DB는 뒤에서). 쌓인 게 너무 많으면 오래된 것부터 버린다."""
    with _LOCK:
        _BUF.append(row)
        if len(_BUF) > KEEP:
            del _BUF[: len(_BUF) - KEEP]
        t = _THREAD["t"]
        if t is None or not t.is_alive():
            _THREAD["t"] = _spawn()


def _spawn():
    """뒤에서 쓰는 스레드를 띄운다(테스트는 이 함수만 바꿔 끈다)."""
    t = threading.Thread(target=_loop, name="perf-log-flush", daemon=True)
    t.start()
    return t


def _loop() -> None:
    while True:
        time.sleep(FLUSH_SEC)
        try:
            if not flush():
                with _LOCK:
                    if not _BUF:
                        _THREAD["t"] = None
                        return
        except Exception as exc:                                   # noqa: BLE001 — 기록 실패가 서버를 흔들지 않는다
            logger.warning("[느린 요청 기록] 쓰기 실패: %s", type(exc).__name__)


def flush() -> int:
    """쌓인 줄을 DB 칸에 붙인다(최근 `KEEP`줄만). 쓴 줄 수."""
    with _LOCK:
        rows, _BUF[:] = list(_BUF), []
    if not rows:
        return 0
    from src.db import image_translate_queue_pg as st

    def _add(cur: Dict) -> Dict:
        return {"rows": (list(cur.get("rows") or []) + rows)[-KEEP:], "at": rows[-1].get("at")}
    st.state_update(KEY, _add)
    return len(rows)


def make_row(*, path: str, method: str, status: int, elapsed_ms: float, perf: Dict, counts: Dict, inflight_at_start: int, who: str) -> Dict:
    seg = {k: round(float(v), 1) for k, v in (perf or {}).items() if isinstance(v, (int, float))}
    return {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "path": str(path or "")[:120], "m": str(method or "")[:6],
            "st": int(status or 0), "ms": round(float(elapsed_ms or 0), 1), "seg": seg,
            "q": int((counts or {}).get("db_query", 0) or 0), "conn": int((counts or {}).get("db_conn", 0) or 0),
            "ext": int((counts or {}).get("external_call", 0) or 0), "inflight": int(inflight_at_start or 0), "who": str(who or "")[:6],
            **({"hosts": _hosts(perf)} if _hosts(perf) else {})}


def _hosts(perf: Dict) -> Dict:
    """바깥 호출이 **어디로** 나갔는지(호스트 이름 → [ms, 건수]) — 주소·쿼리는 싣지 않는다. 많아도 8곳."""
    out: Dict = {}
    for h, v in list(((perf or {}).get("external_ms_by_host") or {}).items())[:8]:
        try:
            out[str(h)[:60]] = [round(float(v[0]), 1), int(v[1])]
        except Exception:                                          # noqa: BLE001
            continue
    return out


_LAST_HOSTS: Dict[str, Dict] = {}


def remember_hosts(path: str, perf: Dict) -> None:
    """방금 끝난 요청의 바깥 호출을 경로별로 하나만 기억한다(프로세스 안 · 진단 `pagetime`이 바로 읽는다)."""
    p = str(path or "")[:120]
    if len(_LAST_HOSTS) > 200:
        _LAST_HOSTS.clear()
    _LAST_HOSTS[p] = _hosts(perf)


def last_hosts(path: str) -> Dict:
    return dict(_LAST_HOSTS.get(str(path or "")[:120]) or {})


def rows() -> List[Dict]:
    try:
        from src.db import image_translate_queue_pg as st
        return list((st.state_get(KEY) or {}).get("rows") or [])
    except Exception:                                              # noqa: BLE001
        return []
