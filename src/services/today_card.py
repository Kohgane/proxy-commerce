"""감독 12-09 아침 1 — 대시보드 「오늘 누를 것」 카드는 **요청 안에서 세지 않는다**.

배경: 대시보드가 스토어 둘에 `owner_today.screen_data`(판매 재개 화면 재료 전부)를 통째로 불러 17~18초가 걸렸다(감독 실측 3회).
이제 카드는 **마지막으로 센 값**과 「n분 전」만 보인다. 값이 묵었으면 뒤에서 다시 세고, 한 번도 센 적이 없으면 「세는 중」.

- 적는 때: `owner_today.screen_data`가 돌 때마다(판매 재개 화면 · 진단 · 뒤에서 세기) — 따로 세는 길을 만들지 않는다.
- 뒤에서 세기: 프로세스 안 스레드 하나(겹쳐 돌지 않는다) · DB 연결 하나를 물고(`pg.job_conn`) 스토어를 차례로.
- 칸: `owner_today:card:{스토어}` = `{at, todo_n, now_n, first, ms}`(숫자와 첫 단계 이름뿐 — 상품·손님 정보 없음).
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

KEY = "owner_today:card:{}"
FRESH_SEC = 600                                                   # 이보다 묵었으면 뒤에서 다시 센다
_LOCK = threading.Lock()
_RUNNING = {"on": False, "started": 0.0}
STUCK_SEC = 300                                                   # 뒤에서 세기가 이보다 오래 안 끝나면 죽은 것으로 보고 다시 띄운다


def _st():
    from src.db import image_translate_queue_pg as st
    return st


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def age_sec(at: str) -> Optional[float]:
    try:
        d = datetime.fromisoformat(str(at or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    d = d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    return max(0.0, (datetime.now(timezone.utc) - d).total_seconds())


def age_words(at: str) -> str:
    """「방금」 · 「7분 전」 · 「3시간 전」 · 「2일 전」 — 못 읽으면 ""."""
    s = age_sec(at)
    if s is None:
        return ""
    if s < 60:
        return "방금"
    if s < 3600:
        return f"{int(s // 60)}분 전"
    if s < 86400:
        return f"{int(s // 3600)}시간 전"
    return f"{int(s // 86400)}일 전"


def put(store: str, today: Dict, ms: Optional[float] = None) -> None:
    """`screen_data`가 막 센 값을 적는다. 못 적어도 화면은 그대로 간다."""
    try:
        t = today or {}
        _st().state_set(KEY.format(store), {"at": _now(), "todo_n": int(t.get("todo_n") or 0), "now_n": int(t.get("now_n") or 0),
                                             "first": str(t.get("first") or "")[:40],
                                             **({"ms": int(ms)} if ms is not None else {})})
    except Exception as exc:                                       # noqa: BLE001
        logger.warning("[오늘 누를 것 카드] 적기 실패(계속): %s", type(exc).__name__)


def get(store: str) -> Dict:
    try:
        return dict(_st().state_get(KEY.format(store)) or {})
    except Exception as exc:                                       # noqa: BLE001
        logger.warning("[오늘 누를 것 카드] 읽기 실패: %s", type(exc).__name__)
        return {}


def cards(stores, label_of=None) -> List[Dict]:
    """대시보드용 — 스토어마다 `{store, label, todo_n, now_n, first, age, stale}` 또는 `{…, pending: True}`(센 적 없음).
    DB는 **한 번**만 읽는다(칸 둘을 한 조회로). 세지 않는다."""
    stores = [str(s) for s in stores or []]
    out: List[Dict] = []
    with _st().read_scope(prefetch=[KEY.format(s) for s in stores]):
        for s in stores:
            c = get(s)
            base = {"store": s, "label": (label_of(s) if label_of else s)}
            if not c.get("at"):
                out.append({**base, "pending": True})
                continue
            a = age_sec(c.get("at"))
            out.append({**base, "todo_n": int(c.get("todo_n") or 0), "now_n": int(c.get("now_n") or 0), "first": c.get("first") or "",
                        "at": c.get("at"), "age": age_words(c.get("at")), "stale": bool(a is None or a > FRESH_SEC)})
    return out


def _work(stores: List[str]) -> None:
    try:
        from src.db import pg
        from src.services import owner_today as OT
        with pg.job_conn():
            for s in stores:
                try:
                    OT.screen_data(s)                              # 끝에 `put` 한다
                except Exception as exc:                           # noqa: BLE001 — 한 스토어 실패가 다른 스토어를 막지 않는다
                    logger.warning("[오늘 누를 것 카드] %s 뒤에서 세기 실패: %s: %s", s, type(exc).__name__, str(exc)[:160])
    finally:
        with _LOCK:
            _RUNNING["on"] = False


def refresh_async(stores) -> bool:
    """묵었거나 없는 카드를 뒤에서 다시 센다. 이미 세는 중이면 아무것도 안 한다. 띄웠으면 True."""
    stores = [str(s) for s in stores or [] if s]
    if not stores:
        return False
    with _LOCK:
        if _RUNNING["on"] and (time.monotonic() - _RUNNING["started"]) < STUCK_SEC:
            return False
        _RUNNING.update(on=True, started=time.monotonic())
    try:
        threading.Thread(target=_work, args=(stores,), name="today-card-refresh", daemon=True).start()
        return True
    except Exception as exc:                                       # noqa: BLE001
        with _LOCK:
            _RUNNING["on"] = False
        logger.warning("[오늘 누를 것 카드] 뒤에서 세기 못 띄움: %s", type(exc).__name__)
        return False


def refreshing() -> bool:
    with _LOCK:
        return bool(_RUNNING["on"])
