"""src/payments/toss.py — 토스페이먼츠 결제 stub (Phase 130).

키 미설정 시 sandbox 시뮬레이션.
ADAPTER_DRY_RUN=1 시 외부 API 호출 차단.

Phase 132에서 PortOne과 통합 또는 별도 완전 구현 예정.

환경변수:
  TOSS_CLIENT_KEY   — 토스페이먼츠 클라이언트 키
  TOSS_SECRET_KEY   — 토스페이먼츠 시크릿 키 (서버용)
"""
from __future__ import annotations

import base64
import logging
import os
import uuid
from typing import Optional

logger = logging.getLogger(__name__)

_BASE_URL = "https://api.tosspayments.com"
_SANDBOX_BASE_URL = "https://api.tosspayments.com"  # sandbox와 동일 도메인, 테스트 키로 구분


def _valid_key_role(rest: str, *, is_client: bool) -> bool:
    if not rest:
        return False
    low = rest.lower()
    prefixes = ("ck", "gck", "client") if is_client else ("sk", "gsk", "secret", "private")
    for p in prefixes:
        if low.startswith(p + "_"):
            body = rest[len(p) + 1:]
            return bool(body.strip("_")) and not any(ch.isspace() for ch in body)
    return False


def validate_toss_keys(ck: Optional[str] = None, sk: Optional[str] = None) -> tuple[bool, bool]:
    """(결제 활성 여부, 테스트 모드 여부). 같은 환경(test_/live_)이고 클라이언트·시크릿 키 역할이 맞을 때만 연다."""
    c = (os.getenv("TOSS_CLIENT_KEY", "") if ck is None else ck)
    s = (os.getenv("TOSS_SECRET_KEY", "") if sk is None else sk)
    if not c or not s or c == s:
        return False, False
    for env_prefix, is_test in (("test_", True), ("live_", False)):
        if c.startswith(env_prefix) and s.startswith(env_prefix):
            if _valid_key_role(c[len(env_prefix):], is_client=True) and _valid_key_role(
                s[len(env_prefix):], is_client=False
            ):
                return True, is_test
            return False, False
    return False, False


def _api_active() -> bool:
    return validate_toss_keys()[0]


def _keys_configured() -> bool:
    return bool(os.getenv("TOSS_CLIENT_KEY") or os.getenv("TOSS_SECRET_KEY"))


def _dry_run() -> bool:
    return os.getenv("ADAPTER_DRY_RUN", "0") == "1"


def _auth_header() -> str:
    """토스페이먼츠 Basic 인증 헤더 값 생성."""
    secret_key = os.getenv("TOSS_SECRET_KEY", "")
    encoded = base64.b64encode(f"{secret_key}:".encode()).decode()
    return f"Basic {encoded}"


def _parse_exact_int(raw) -> Optional[int]:
    """정수 또는 순수 숫자 문자열만 허용(bool·float·소수 문자열 거부)."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float):
        return None
    if isinstance(raw, str):
        s = raw.strip()
        if s.isdigit():
            return int(s)
    return None


def confirm_payment(payment_key: str, order_id: str, amount: int) -> dict:
    """결제 승인 요청.

    Args:
        payment_key: 토스페이먼츠 paymentKey
        order_id: 주문 ID
        amount: 결제 금액 (원)

    Returns:
        {
          "ok": bool,
          "payment_key": str,
          "order_id": str,
          "amount": int,
          "status": str,   # "DONE" | "CANCELED" | "FAILED"
          "method": str,
          "sandbox": bool,
          "terminal_failure": bool,
        }
    """
    active = _api_active()
    if not active and _keys_configured():
        logger.warning("TOSS 키 환경 불일치/잘못된 접두사 — 외부 승인 차단: %s", order_id)
        return {
            "ok": False,
            "payment_key": payment_key,
            "order_id": order_id,
            "amount": amount,
            "status": "FAILED",
            "error": "invalid_toss_keys",
            "sandbox": True,
            "terminal_failure": False,
        }

    if _dry_run():
        logger.info("ADAPTER_DRY_RUN=1 — 토스 결제 승인 차단: %s", order_id)
        return _sandbox_response(payment_key, order_id, amount, reason="dry_run")

    if not active:
        logger.info("TOSS_CLIENT_KEY/SECRET_KEY 미설정 — sandbox 시뮬레이션")
        return _sandbox_response(payment_key, order_id, amount, reason="key_missing")

    try:
        import requests
        resp = requests.post(
            f"{_BASE_URL}/v1/payments/confirm",
            headers={
                "Authorization": _auth_header(),
                "Content-Type": "application/json",
            },
            json={"paymentKey": payment_key, "orderId": order_id, "amount": amount},
            timeout=10,
        )
        status_code = int(getattr(resp, "status_code", 200) or 200)
        if 400 <= status_code < 500 and status_code != 429:
            logger.warning("토스 결제 승인 거절 HTTP %s: %s", status_code, order_id)
            return {
                "ok": False,
                "error": f"HTTP {status_code}",
                "http_status": status_code,
                "sandbox": False,
                "terminal_failure": False,
            }
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict):
            logger.warning("토스 결제 승인 응답 형식 오류: %s", order_id)
            return {"ok": False, "error": "결제 승인 응답 형식이 올바르지 않습니다.", "sandbox": False, "terminal_failure": False}
        resp_payment_key = str(data.get("paymentKey") or "").strip()
        resp_order_id = str(data.get("orderId") or "").strip()
        resp_amount = _parse_exact_int(data.get("totalAmount"))
        raw_status = str(data.get("status") or "").strip()
        if not resp_payment_key or not resp_order_id or resp_amount is None or not raw_status:
            logger.warning("토스 결제 승인 필수 필드 누락: %s", order_id)
            return {"ok": False, "error": "결제 승인 응답 필수 값이 누락되었습니다.", "sandbox": False, "terminal_failure": False}
        if resp_payment_key != str(payment_key).strip():
            logger.warning("토스 결제 승인 키 불일치: %s", order_id)
            return {"ok": False, "error": "결제 승인 키가 요청과 일치하지 않습니다.", "sandbox": False, "terminal_failure": False}
        if resp_order_id != str(order_id) or resp_amount != int(amount):
            logger.warning("토스 결제 승인 값 불일치: expected=(%s,%s) got=(%s,%s)", order_id, amount, resp_order_id, resp_amount)
            return {"ok": False, "error": "결제 승인 응답 값이 요청과 일치하지 않습니다.", "sandbox": False, "terminal_failure": False}
        if raw_status.upper() != "DONE":
            logger.warning("토스 결제 승인 상태 미완료(%s): %s", raw_status, order_id)
            return {
                "ok": False,
                "payment_key": resp_payment_key,
                "order_id": resp_order_id,
                "amount": resp_amount,
                "status": raw_status,
                "error": f"결제 승인 상태가 완료(DONE)가 아닙니다: {raw_status}",
                "sandbox": False,
                "terminal_failure": raw_status.upper() in ("CANCELED", "ABORTED", "EXPIRED"),
            }
        return {
            "ok": True,
            "payment_key": resp_payment_key,
            "order_id": resp_order_id,
            "amount": resp_amount,
            "status": raw_status,
            "method": data.get("method", ""),
            "sandbox": False,
            "terminal_failure": False,
        }
    except Exception as exc:
        logger.warning("토스 결제 승인 실패: %s", exc)
        return {"ok": False, "error": str(exc), "sandbox": False, "terminal_failure": False}


def lookup_payment(*, order_id: str, payment_key: str = "", expected_amount: Optional[int] = None) -> dict:
    """주문번호로 토스 결제 상태를 재조회한다(승인 직후 DB 장애 복구용)."""
    if _dry_run() or not _api_active():
        return {"ok": False, "error": "not_live", "sandbox": True, "terminal_failure": False}
    try:
        import requests
        resp = requests.get(
            f"{_BASE_URL}/v1/payments/orders/{order_id}",
            headers={"Authorization": _auth_header()},
            timeout=10,
        )
        status_code = int(getattr(resp, "status_code", 200) or 200)
        if status_code == 404:
            return {"ok": False, "not_found": True, "terminal_failure": False, "sandbox": False}
        if status_code >= 400:
            logger.warning("토스 결제 조회 오류(%s) HTTP %s", order_id, status_code)
            return {
                "ok": False,
                "error": f"HTTP {status_code}",
                "http_status": status_code,
                "terminal_failure": False,
                "sandbox": False,
            }
        data = resp.json()
        if not isinstance(data, dict):
            logger.warning("토스 결제 조회 응답 형식 오류(%s)", order_id)
            return {"ok": False, "error": "invalid_lookup_body", "terminal_failure": False, "sandbox": False}
        resp_payment_key = str(data.get("paymentKey") or "").strip()
        resp_order_id = str(data.get("orderId") or "").strip()
        resp_amount = _parse_exact_int(data.get("totalAmount"))
        raw_status = str(data.get("status") or "").strip()
        if not resp_payment_key:
            logger.warning("토스 결제 조회 paymentKey 누락(%s)", order_id)
            return {"ok": False, "error": "missing_lookup_payment_key", "terminal_failure": False, "sandbox": False}
        if str(payment_key or "").strip() and resp_payment_key != str(payment_key).strip():
            logger.warning("토스 결제 조회 paymentKey 불일치(%s)", order_id)
            return {"ok": False, "error": "mismatched_lookup_payment_key", "terminal_failure": False, "sandbox": False}
        if not resp_order_id or resp_amount is None or not raw_status:
            logger.warning("토스 결제 조회 필수 필드 누락(%s)", order_id)
            return {"ok": False, "error": "missing_lookup_fields", "terminal_failure": False, "sandbox": False}
        if resp_order_id != str(order_id):
            logger.warning("토스 결제 조회 주문번호 불일치(%s != %s)", resp_order_id, order_id)
            return {"ok": False, "error": "mismatched_lookup_order_id", "terminal_failure": False, "sandbox": False}
        if expected_amount is not None and resp_amount != int(expected_amount):
            logger.warning("토스 결제 조회 금액 불일치(%s: %s != %s)", order_id, resp_amount, expected_amount)
            return {"ok": False, "error": "mismatched_lookup_amount", "terminal_failure": False, "sandbox": False}
        return {
            "ok": raw_status.upper() == "DONE",
            "payment_key": resp_payment_key,
            "order_id": resp_order_id,
            "amount": resp_amount,
            "status": raw_status,
            "method": data.get("method", ""),
            "sandbox": False,
            "terminal_failure": raw_status.upper() in ("CANCELED", "ABORTED", "EXPIRED"),
        }
    except Exception as exc:
        logger.warning("토스 결제 조회 실패(%s): %s", order_id, exc)
        return {"ok": False, "error": str(exc), "sandbox": False, "terminal_failure": False}


def cancel_payment(payment_key: str, cancel_reason: str = "고객 요청") -> dict:
    """결제 취소 요청.

    Args:
        payment_key: 취소할 결제의 paymentKey
        cancel_reason: 취소 사유

    Returns:
        {"ok": bool, "payment_key": str, "status": str, "sandbox": bool}
    """
    active = _api_active()
    if not active and _keys_configured():
        logger.warning("TOSS 키 환경 불일치/잘못된 접두사 — 외부 취소 차단: %s", payment_key)
        return {
            "ok": False,
            "payment_key": payment_key,
            "status": "FAILED",
            "error": "invalid_toss_keys",
            "sandbox": True,
        }

    if _dry_run():
        logger.info("ADAPTER_DRY_RUN=1 — 토스 결제 취소 차단: %s", payment_key)
        return {"ok": True, "payment_key": payment_key, "status": "CANCELED", "sandbox": True}

    if not active:
        logger.info("TOSS_CLIENT_KEY/SECRET_KEY 미설정 — sandbox 취소 시뮬레이션")
        return {"ok": True, "payment_key": payment_key, "status": "CANCELED", "sandbox": True}

    try:
        import requests
        resp = requests.post(
            f"{_BASE_URL}/v1/payments/{payment_key}/cancel",
            headers={
                "Authorization": _auth_header(),
                "Content-Type": "application/json",
            },
            json={"cancelReason": cancel_reason},
            timeout=10,
        )
        resp.raise_for_status()
        data = resp.json()
        return {
            "ok": True,
            "payment_key": payment_key,
            "status": data.get("status", "CANCELED"),
            "sandbox": False,
        }
    except Exception as exc:
        logger.warning("토스 결제 취소 실패: %s", exc)
        return {"ok": False, "error": str(exc), "sandbox": False}


def _sandbox_response(payment_key: str, order_id: str, amount: int, reason: str = "") -> dict:
    """sandbox/stub 응답."""
    return {
        "ok": True,
        "payment_key": payment_key or f"toss_sandbox_{uuid.uuid4().hex[:12]}",
        "order_id": order_id,
        "amount": amount,
        "status": "DONE",
        "method": "카드",
        "sandbox": True,
        "reason": reason,
    }
