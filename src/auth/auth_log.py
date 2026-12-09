"""감독 12-09 아침 0 — 로그인·가입·재설정 **실패 기록**(코드별 · 이메일 가림).

12-09 아침 오너가 「이메일 로그인 안 된다」고 했는데 서버에는 실패 기록이 남는 곳이 없었다(화면에만 코드가 뜨고 끝).
이제 `AUTH-*` 코드가 화면에 나갈 때마다 한 줄을 DB 칸(`auth:log`)에 남긴다.

- 남기는 것: 시각 · 코드 · HTTP 상태 · 이메일 **가린 꼴**(`k***@g***.com`) · 앱 웹뷰인지(UA로 본 값).
- 남기지 않는 것: 이메일 원문 · 비밀번호 · 토큰 · 주소.
- 최근 300줄. 기록 실패가 로그인 화면을 막지 않는다.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Dict, List

logger = logging.getLogger(__name__)

KEY = "auth:log"
KEEP = 300


def _st():
    from src.db import image_translate_queue_pg as st
    return st


def record(code: str, email: str = "", *, status: int = 0, app: bool = False) -> None:
    if not code:
        return
    try:
        from src.notifications.mail_log import mask
        row = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "code": str(code)[:40], "st": int(status or 0),
               "to": mask(email) if email else "", **({"app": True} if app else {})}

        def _add(cur: Dict) -> Dict:
            by = dict(cur.get("by_code") or {})
            by[row["code"]] = int(by.get(row["code"]) or 0) + 1
            return {"rows": (list(cur.get("rows") or []) + [row])[-KEEP:], "by_code": by, "since": cur.get("since") or row["at"]}
        _st().state_update(KEY, _add)
    except Exception as exc:                                       # noqa: BLE001
        logger.warning("[로그인 실패 기록] 못 적음: %s", type(exc).__name__)


def rows() -> List[Dict]:
    try:
        return list((_st().state_get(KEY) or {}).get("rows") or [])
    except Exception:                                              # noqa: BLE001
        return []


def summary() -> Dict:
    try:
        cur = dict(_st().state_get(KEY) or {})
    except Exception:                                              # noqa: BLE001
        return {}
    return {"since": cur.get("since"), "by_code": dict(cur.get("by_code") or {}), "n": len(cur.get("rows") or [])}
