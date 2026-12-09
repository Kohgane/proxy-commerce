"""감독 12-09 아침 5a — 소셜(구글·카카오·네이버·애플)로 가입한 사람이 **비밀번호를 만들어 이메일로도 로그인**하는 길.

전에는 소셜 가입 이메일로 「비밀번호 찾기」를 누르면 「등록되지 않은 이메일」이 나왔다 — 틀린 안내다(가입돼 있다).
이제 그 이메일로 「비밀번호 만들기」 메일을 보낸다. 링크를 열어 비밀번호를 정하면 **같은 사람(user_id)** 에 비밀번호 로그인이 붙는다.

- 새 계정을 만들지 않는다: user_id는 정체성 표(`user_identities`)가 아는 그 사람 것을 쓴다.
- 메일 링크를 눌러야만 붙는다 — 그 메일함 주인이라는 증명이다(이메일만 안다고 남의 계정에 비밀번호를 못 건다).
- 링크는 1시간 · 한 번만. 토큰 원문은 저장하지 않는다(해시만).
- 칸: `auth:pwlink` = `{rows: {토큰 해시: {user_id, email, exp, at}}}`(최근 200개).
"""
from __future__ import annotations

import hashlib
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional

logger = logging.getLogger(__name__)

KEY = "auth:pwlink"
TTL_MIN = 60
KEEP = 200


def _st():
    from src.db import image_translate_queue_pg as st
    return st


def _h(token: str) -> str:
    return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _alive(row: Dict) -> bool:
    try:
        return _now() < datetime.fromisoformat(str(row.get("exp") or "").replace("Z", "+00:00"))
    except ValueError:
        return False


def owner_of(email: str) -> str:
    """이 이메일을 소셜 로그인으로 아는 사람의 정본 user_id. 모르면 ""."""
    try:
        from src.db import user_identities_pg as ident
        return str(ident.resolve_any_provider(email) or "")
    except Exception as exc:                                       # noqa: BLE001
        logger.warning("[비밀번호 만들기] 정체성 조회 실패: %s", type(exc).__name__)
        return ""


def start(email: str) -> str:
    """소셜 가입 이메일이면 1시간짜리 토큰을 만들어 돌려준다(원문은 여기서만 — 메일로 나간다). 아는 사람이 아니면 ""."""
    mail = str(email or "").strip().lower()
    uid = owner_of(mail)
    if not (mail and uid):
        return ""
    token = secrets.token_urlsafe(32)
    row = {"user_id": uid, "email": mail, "exp": (_now() + timedelta(minutes=TTL_MIN)).isoformat(timespec="seconds"),
           "at": _now().isoformat(timespec="seconds")}

    def _add(cur: Dict) -> Dict:
        rows = {k: v for k, v in dict(cur.get("rows") or {}).items() if isinstance(v, dict) and _alive(v) and v.get("email") != mail}
        rows[_h(token)] = row                                     # 같은 이메일의 옛 링크는 버린다(마지막 링크만 유효)
        if len(rows) > KEEP:
            for k in sorted(rows, key=lambda k: str(rows[k].get("at") or ""))[: len(rows) - KEEP]:
                rows.pop(k, None)
        return {"rows": rows}
    _st().state_update(KEY, _add)
    return token


def peek(token: str) -> Optional[Dict]:
    """토큰이 살아 있으면 `{user_id, email, exp}`. 없거나 만료면 None(지우지 않는다)."""
    row = dict(((_st().state_get(KEY) or {}).get("rows") or {}).get(_h(token)) or {})
    return row if row and _alive(row) else None


def take(token: str) -> Optional[Dict]:
    """토큰을 **쓰고 지운다**(한 번만). 살아 있으면 `{user_id, email}`, 아니면 None."""
    got: Dict = {}

    def _pop(cur: Dict) -> Dict:
        rows = dict(cur.get("rows") or {})
        row = rows.pop(_h(token), None)
        if isinstance(row, dict) and _alive(row):
            got.update(row)
        return {"rows": rows}
    _st().state_update(KEY, _pop)
    return got or None
