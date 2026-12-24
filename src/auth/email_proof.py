"""src/auth/email_proof.py — 가입 양식에 적은 이메일은 **증명이 아니다**.

`ADMIN_EMAILS` · `ADMIN_BOOTSTRAP_EMAIL` · `FAMILY_EMAILS` · 오너 로그인 주소는 「이 주소의 주인」에게 권한(관리자 · 가족 ·
오너 마켓 자격)을 준다. 비밀번호 가입은 주소 소유를 확인하지 않으므로(`AUTH_REQUIRE_EMAIL_VERIFY` 기본 끔),
그 주소를 **적기만 한** 사람이 권한을 얻으면 안 된다. 두 겹으로 막는다.

1. `listed(email)` — 권한이 걸린 주소는 비밀번호 가입을 받지 않는다(`auth.views.signup_post`, 「이미 가입된 이메일」과 같은 응답).
2. `email_proven(email)` — 이메일로 권한을 줄 때(관리자 판정 · 가족 공유 판정 · 로그인 role) 그 주소가 확인된 것인지 본다.
   - 비밀번호 계정이 없다 → 소셜 · 메일 링크 · 비상 토큰으로 들어온 사람(프로바이더 · 메일함이 확인) → 예.
   - 비밀번호 계정이 인증됐다(메일의 인증 링크 · 비밀번호 재설정 링크 · 소셜 계정에 붙인 비밀번호) → 예.
   - 이 규칙이 생기기 **전에** 만든 계정(`proof_since()` 이전 · 옛 시트 계정) → 예 — 오너가 2026-12-24에 권한 주소의 계정을
     전부 확인했다. 인증 메일은 기본이 꺼져 있어 그때까지의 계정은 거의 다 「미인증」이라, 이걸 빼면 쓰던 가족 계정이 닫힌다.
   - 그 뒤에 만든 미인증 비밀번호 계정 → **아니오**(나중에 그 주소가 목록에 올라도 「비밀번호 재설정」으로 메일함을 확인하기 전엔 일반 셀러).
   - 저장소를 못 읽으면 아니오(닫는다).

user_id로 주는 권한(정본 오너 · `ADMIN_USER_IDS`)은 여기와 상관없다 — 이메일이 열쇠가 아니다.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

#: 이 시각 뒤에 만든 비밀번호 계정부터 이메일 확인을 요구한다(`AUTH_EMAIL_PROOF_SINCE`로 바꿀 수 있다 — ISO 시각).
_DEFAULT_SINCE = "2026-12-24T00:00:00+09:00"


def _norm(email) -> str:
    return str(email or "").strip().lower()


def _env_emails(key: str) -> set:
    return {e.strip().lower() for e in os.getenv(key, "").split(",") if e.strip()}


def listed_emails() -> set:
    """권한이 걸린 주소 전부 — 관리자 목록 · 비상 관리자 · 가족 목록 · 오너 로그인 주소."""
    out = _env_emails("ADMIN_EMAILS") | _env_emails("ADMIN_BOOTSTRAP_EMAIL") | _env_emails("FAMILY_EMAILS")
    try:
        from .identity import OWNER_LOGINS, OWNER_PRIMARY_EMAIL
        out |= {_norm(e) for _p, e in OWNER_LOGINS} | {_norm(OWNER_PRIMARY_EMAIL)}
    except Exception as exc:                                     # noqa: BLE001
        logger.warning("[이메일 확인] 오너 로그인 주소를 못 읽음: %s", type(exc).__name__)
    out.discard("")
    return out


def listed(email) -> bool:
    mail = _norm(email)
    return bool(mail) and mail in listed_emails()


def proof_since() -> datetime:
    for raw in (os.getenv("AUTH_EMAIL_PROOF_SINCE", ""), _DEFAULT_SINCE):
        try:
            at = datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
            return at if at.tzinfo else at.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    raise AssertionError("기본 시각은 늘 읽힌다")                 # pragma: no cover


def email_proven(email) -> bool:
    """이 주소로 **권한을 줘도 되는가** — 위 규칙. 주소가 비면 아니오."""
    mail = _norm(email)
    if not mail:
        return False
    try:
        from src.db import password_accounts_pg as store
        acct = store.get_by_email(mail)
        if not acct:
            return True
        if acct.get("email_verified") or str(acct.get("source") or "") == "sheets":
            return True
        made = store.created_at(mail)
        if made is not None and made.tzinfo is None:
            made = made.replace(tzinfo=timezone.utc)
        return bool(made is not None and made < proof_since())
    except Exception as exc:                                     # noqa: BLE001 — 못 읽으면 닫는다
        logger.warning("[이메일 확인] 계정 저장소 조회 실패 — 닫음: %s", type(exc).__name__)
        return False
