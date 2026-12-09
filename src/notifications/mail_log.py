"""감독 12-08 밤 17 — 메일 발송 결과를 한 줄씩 남긴다(받는 곳은 가려서) → 「메일이 실제로 나가는가」를 기록으로 답한다.

배경: 12-08에 health가 Resend 401을 「인증 실패」로 적어 「메일이 안 나간다」고 잘못 보고했다(실제는 발송 전용 키).
키가 살아 있다는 것과 메일이 나간다는 것은 다른 사실이다 — 발송 결과는 로그에만 있었고 화면·진단에서 읽을 길이 없었다.

- 저장: app_state `mail:log` — 최근 `KEEP`줄 + 누적 수 + 마지막 성공·실패 시각. 줄: {at, ok, kind, to(가림), status, err}.
- **받는 곳은 가린다**: `k***@g***.com`(앞 글자 하나씩 + 최상위 도메인). 본문·제목 원문은 저장하지 않는다(제목은 종류 한 낱말만).
- 못 적어도 발송 결과는 바뀌지 않는다(기록은 곁가지). 같은 순간 두 통이 겹치면 한 줄이 빠질 수 있다(누적 수가 아니라 마지막 시각을 본다).
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional

logger = logging.getLogger(__name__)

KEY = "mail:log"
KEEP = 200
_KST = timezone(timedelta(hours=9))


def _st():
    from src.db import image_translate_queue_pg as st
    return st


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def mask(addr) -> str:
    """`kim.owner@gmail.com` → `k***@g***.com`. 꼴이 아니면 `***`."""
    s = str(addr or "").strip()
    m = re.match(r"^([^@\s])[^@\s]*@([^@\s.])[^@\s]*\.([A-Za-z]{2,})$", s)
    return f"{m.group(1)}***@{m.group(2)}***.{m.group(3).lower()}" if m else "***"


def kind_of(subject) -> str:
    """제목 → 종류 한 낱말(제목 원문은 저장하지 않는다 — 주문 번호·이름이 섞일 수 있다)."""
    t = str(subject or "")
    for word, kind in (("이메일 인증", "가입 확인"), ("비밀번호 재설정", "비밀번호 재설정"), ("비밀번호 만들기", "비밀번호 만들기"), ("로그인 링크", "메일 링크 로그인"),
                       ("로그인", "메일 링크 로그인"), ("CS 답변", "CS 답장")):
        if word in t:
            return kind
    return "알림"


def record(ok: bool, to, subject="", *, status: Optional[int] = None, err: str = "", kind: str = "", via: str = "") -> None:
    """발송을 **시도한 뒤** 한 줄. `err`는 오류 이름·짧은 사유만(받는 곳·본문 금지). `via`는 Resend 가 아닌 길일 때만(예: smtp)."""
    try:
        cur = dict(_st().state_get(KEY) or {})
        at = _now()
        row = {"at": at, "ok": bool(ok), "kind": (kind or kind_of(subject))[:20], "to": mask(to),
               **({"status": int(status)} if status is not None else {}), **({"err": str(err)[:80]} if err and not ok else {}),
               **({"via": str(via)[:12]} if via else {})}
        rows = (list(cur.get("rows") or []) + [row])[-KEEP:]
        cur.update(rows=rows, n_ok=int(cur.get("n_ok") or 0) + (1 if ok else 0), n_fail=int(cur.get("n_fail") or 0) + (0 if ok else 1),
                   since=cur.get("since") or at)
        cur["last_ok_at" if ok else "last_fail_at"] = at
        if not ok:
            cur["last_fail"] = {k: row.get(k) for k in ("kind", "status", "err", "via") if row.get(k) is not None}
        _st().state_set(KEY, cur)
    except Exception as exc:                                       # noqa: BLE001 — 기록 실패가 발송 결과를 바꾸지 않는다
        logger.warning("메일 발송 기록 못 적음: %s", type(exc).__name__)


def summary() -> Dict:
    """`{since, n_ok, n_fail, last_ok_at, last_fail_at, last_fail}` — 기록이 없으면 {}."""
    try:
        cur = dict(_st().state_get(KEY) or {})
    except Exception as exc:                                       # noqa: BLE001
        logger.warning("메일 발송 기록 못 읽음: %s", type(exc).__name__)
        return {}
    return {k: cur.get(k) for k in ("since", "n_ok", "n_fail", "last_ok_at", "last_fail_at", "last_fail") if cur.get(k) is not None}


def _kst(iso) -> str:
    try:
        d = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return ""
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).astimezone(_KST).strftime("%m-%d %H:%M KST")


def line() -> str:
    """health 한 줄 — 「마지막 발송 성공 12-08 21:03 KST(성공 3 · 실패 1)」 / 「발송 기록 없음」. 성공이 없으면 그렇게 말한다(지어내지 않는다)."""
    s = summary()
    if not s:
        return "발송 기록 없음(기록은 12-08 밤 배포부터 — 그 뒤 보낸 메일이 아직 없다)"
    ok, fail = int(s.get("n_ok") or 0), int(s.get("n_fail") or 0)
    head = f"마지막 발송 성공 {_kst(s['last_ok_at'])}" if s.get("last_ok_at") else "발송 성공 기록 없음"
    tail = ""
    if s.get("last_fail_at") and str(s.get("last_fail_at")) > str(s.get("last_ok_at") or ""):
        lf = s.get("last_fail") or {}
        tail = f" · 그 뒤 실패 {_kst(s['last_fail_at'])}({lf.get('kind') or ''} HTTP {lf.get('status') or '?'} {lf.get('err') or ''})".rstrip()
    return f"{head}(성공 {ok} · 실패 {fail} · {_kst(s.get('since'))}부터){tail}"
