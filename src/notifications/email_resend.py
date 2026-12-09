"""src/notifications/email_resend.py — Resend 이메일 발송 (Phase 133).

ADAPTER_DRY_RUN=1 또는 RESEND_API_KEY 미설정 시 silently noop.
"""
from __future__ import annotations

import logging
import os
from typing import Optional

logger = logging.getLogger(__name__)


def send_email(
    to: str,
    subject: str,
    html: str,
    from_email: Optional[str] = None,
    text: Optional[str] = None,
) -> bool:
    """Resend API로 이메일 발송.

    Args:
        to: 수신자 이메일 주소
        subject: 제목
        html: HTML 본문
        from_email: 발신자 (기본값: RESEND_FROM_EMAIL env)
        text: 텍스트 본문 (선택)

    Returns:
        발송 성공 시 True
    """
    if os.getenv("ADAPTER_DRY_RUN", "0") == "1":
        logger.info("ADAPTER_DRY_RUN=1 — 이메일 전송 차단: to=%s subject=%s", to, subject)
        return False

    api_key = os.getenv("RESEND_API_KEY")
    if not api_key:
        logger.debug("RESEND_API_KEY 미설정 — 이메일 비활성")
        return False

    sender = from_email or os.getenv("RESEND_FROM_EMAIL", "noreply@kohganepercentiii.com")

    payload: dict = {
        "from": sender,
        "to": [to],
        "subject": subject,
        "html": html,
    }
    if text:
        payload["text"] = text

    try:
        import requests
        resp = requests.post(
            "https://api.resend.com/emails",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json=payload,
            timeout=10,
        )
        if resp.ok:
            msg_id = resp.json().get("id", "")
            logger.info("이메일 발송 성공: to=%s id=%s", to, msg_id)
            _log(True, to, subject, status=resp.status_code)
            return True
        logger.warning("이메일 발송 실패 HTTP %s: %s", resp.status_code, resp.text[:200])
        _log(False, to, subject, status=resp.status_code, err=_err_name(resp))
        return False
    except Exception as exc:
        logger.warning("이메일 발송 오류: %s", exc)
        _log(False, to, subject, err=type(exc).__name__)
        return False


def _err_name(resp) -> str:
    """Resend 오류 이름(예 `validation_error`) — 받는 곳·본문이 섞일 수 있는 message는 싣지 않는다."""
    try:
        j = resp.json()
        if not isinstance(j, dict):
            return ""
        name = str(j.get("name") or "")[:40]
        why = _err_why(j.get("message"))
        return f"{name}:{why}" if (name and why) else (name or why)
    except Exception:                                            # noqa: BLE001
        return ""


def _err_why(message) -> str:
    """오류 문구를 **갈래 이름**으로만 줄인다(문구 원문에는 계정 주인 주소가 들어 있을 수 있어 싣지 않는다).

    감독 12-09 밤 3: 운영 첫 발송 두 건이 403 `validation_error`였는데 이 이름 하나로는 무엇을 고쳐야 하는지 알 수 없었다.
    Resend 오류 문서의 403 `validation_error` 두 문구를 가른다 — 시험용 발신 주소(계정 주인에게만 발송) / 발신 도메인 미인증."""
    m = str(message or "").lower()
    if "testing emails" in m:
        return "testing_only"
    if "not verified" in m:
        return "domain_not_verified"
    if "api key is invalid" in m:
        return "key_invalid"
    return ""


def _log(ok: bool, to, subject, *, status=None, err: str = "", kind: str = "") -> None:
    """감독 12-08 밤 17 — 발송 결과 한 줄(받는 곳 가림 · `notifications.mail_log`). 기록이 실패해도 발송 결과는 그대로."""
    try:
        from src.notifications import mail_log
        mail_log.record(ok, to, subject, status=status, err=err, kind=kind)
    except Exception:                                            # noqa: BLE001
        pass


def send_admin_email(subject: str, html: str) -> bool:
    """운영자(ADMIN_EMAILS)에게 이메일 발송.

    ADMIN_EMAILS: 쉼표로 구분된 이메일 목록
    """
    admin_emails_raw = os.getenv("ADMIN_EMAILS", "")
    if not admin_emails_raw:
        logger.debug("ADMIN_EMAILS 미설정 — 운영자 이메일 비활성")
        return False

    admin_emails = [e.strip() for e in admin_emails_raw.split(",") if e.strip()]
    ok = False
    for email in admin_emails:
        if send_email(email, subject, html):
            ok = True
    return ok


def health_check() -> dict:
    """/health/deep용 — 순찰 157(2026-10-28): 이 함수가 없어서 체크가 **항상 fail**이었다(import 오류를 삼킨 거짓 장애).
    정직 판정: 키 없음 → skip(비활성) · 키 있음 → Resend `GET /domains`로 실제 인증 1회(타임아웃 5s). 값은 로그·응답에 안 적는다."""
    if os.getenv("ADAPTER_DRY_RUN", "0") == "1":
        return {"status": "skip", "detail": "dry-run — 발송 비활성"}
    api_key = os.getenv("RESEND_API_KEY")
    if not api_key:
        return {"status": "skip", "detail": "RESEND_API_KEY 미설정 — 이메일 알림 비활성"}
    try:
        import requests
        r = requests.get("https://api.resend.com/domains", headers={"Authorization": f"Bearer {api_key}"}, timeout=5)
    except Exception as exc:                                     # noqa: BLE001
        return {"status": "fail", "detail": f"Resend 연결 실패 — {type(exc).__name__}"}
    if r.status_code == 200:
        try:
            n = len((r.json() or {}).get("data") or [])
        except Exception:                                        # noqa: BLE001
            n = -1
        return _with_sent({"status": "ok", "detail": f"Resend 인증 OK · 도메인 {n}개" if n >= 0 else "Resend 인증 OK"})
    # 감독 12-08 후속 6: 전에는 401·403을 전부 「인증 실패」로 적었다 — 그런데 Resend는 **발송 전용 키**(Sending access)로
    #   도메인 조회를 하면 401 `restricted_api_key`를 준다(키는 살아 있고 발송은 된다). 지워진 키는 400 `validation_error`
    #   「API key is invalid」다(Resend 오류 문서). 응답의 오류 이름·문구를 읽어 갈라 적는다(키 값은 응답에 없다).
    name, msg = "", ""
    try:
        j = r.json()
        j = j if isinstance(j, dict) else {}
        name, msg = str(j.get("name") or "")[:40], str(j.get("message") or "")[:120]
    except Exception:                                            # noqa: BLE001
        pass
    raw = f"HTTP {r.status_code} {name} 「{msg}」" if (name or msg) else f"HTTP {r.status_code}"
    if r.status_code == 401 and (name == "restricted_api_key" or "only send emails" in msg):
        return _with_sent({"status": "ok", "detail": f"Resend 발송 전용 키 — 키는 살아 있음(도메인 조회만 권한 밖 · {raw}). 발송이 되는지는 실제 발송 기록으로만 확인"})
    if r.status_code == 400 and "invalid" in msg.lower():
        return _with_sent({"status": "fail", "detail": f"Resend 키가 없거나 지워짐 — {raw} · RESEND_API_KEY 새로 발급"})
    if r.status_code in (401, 403):
        return _with_sent({"status": "fail", "detail": f"Resend 인증 실패 {raw} — RESEND_API_KEY 확인"})
    return _with_sent({"status": "warn", "detail": f"Resend 응답 {raw}"})


def _with_sent(out: dict) -> dict:
    """감독 12-08 밤 17 — 키 점검 결과에 **실제 발송 기록**을 붙인다: 마지막 발송 성공 시각 · 성공/실패 수. 기록이 없으면 없다고 적는다."""
    try:
        from src.notifications import mail_log
        s = mail_log.summary()
        out["sent"] = mail_log.line()
        out["detail"] = f"{out.get('detail', '')} · {out['sent']}"
        for k in ("last_ok_at", "last_fail_at", "n_ok", "n_fail"):
            if s.get(k) is not None:
                out[f"sent_{k}"] = s[k]
    except Exception:                                            # noqa: BLE001 — 기록을 못 읽어도 키 점검 결과는 그대로
        pass
    return out
