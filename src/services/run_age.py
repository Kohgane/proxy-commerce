"""감독 12-05 오전 3 — 실패·멈춤 카드에 **실행 시각**과 「지금 배포 전 기록」 표시(옛 실패를 새 실패로 읽지 않게).

- 지금 판이 처음 뜬 시각(`since`) = 이 커밋(`get_build_sha`)을 처음 본 시각. app_state `app:build_since`에 {sha, since} 한 칸 —
  커밋이 바뀌면 그때 시각으로 새로 적는다(재시작만으로는 안 바뀐다). 커밋을 모르면(unknown) 표시하지 않는다(지어내지 않음).
- 실행 시각 = 기록의 끝·멈춤·시작 시각 중 있는 것(UTC ISO). 그 시각이 `since`보다 앞서면 stale."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional

logger = logging.getLogger(__name__)
KEY = "app:build_since"
_CACHE: Dict = {}
_KST = timezone(timedelta(hours=9))


def _st():
    from src.db import image_translate_queue_pg as st
    return st


def _parse(s) -> Optional[datetime]:
    try:
        d = datetime.fromisoformat(str(s or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def build_since() -> Dict:
    """{sha, since(UTC ISO)} — 프로세스마다 한 번 읽고(커밋이 바뀌었으면 적고) 기억한다."""
    if _CACHE:
        return dict(_CACHE)
    from src.utils.build_info import get_build_sha
    sha = get_build_sha()
    if not sha or sha == "unknown":
        return {}
    try:
        cur = _st().state_get(KEY) or {}
        if cur.get("sha") != sha or not cur.get("since"):
            cur = {"sha": sha, "since": datetime.now(timezone.utc).isoformat(timespec="seconds"), "prev": cur.get("sha") or ""}
            _st().state_set(KEY, cur)
    except Exception as exc:                                   # noqa: BLE001 — 표시용 · 실패해도 화면은 그대로
        logger.warning("build_since 못 읽음: %s", type(exc).__name__)
        return {}
    _CACHE.update(cur)
    return dict(cur)


def run_at(rec: Dict) -> str:
    rec = rec or {}
    for k in ("finished_at", "stopped_at", "halted_at", "started_at", "at"):
        if rec.get(k):
            return str(rec[k])
    return ""


def run_age(rec: Dict) -> Dict:
    """카드 한 줄 재료 — {at: 'MM-DD HH:MM KST', stale: bool, since: 'MM-DD HH:MM KST'}. 시각을 모르면 at ''."""
    t = _parse(run_at(rec))
    if not t:
        return {"at": "", "stale": False, "since": ""}
    b = build_since()
    s = _parse(b.get("since")) if b else None
    return {"at": t.astimezone(_KST).strftime("%m-%d %H:%M KST"), "stale": bool(s and t < s),
            "since": s.astimezone(_KST).strftime("%m-%d %H:%M KST") if s else ""}
