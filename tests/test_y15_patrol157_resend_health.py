"""순찰 157 — /health/deep의 resend 체크가 항상 fail이던 것(health_check 부재 → import 오류 삼킴). 이제 정직 3분: 키 없음 skip · 인증 OK · 인증 실패."""
from __future__ import annotations

from unittest import mock

from src.notifications import email_resend as R


def test_no_key_is_skip_not_fail(monkeypatch):
    monkeypatch.delenv("RESEND_API_KEY", raising=False); monkeypatch.setenv("ADAPTER_DRY_RUN", "0")
    r = R.health_check()
    assert r["status"] == "skip" and "미설정" in r["detail"]


def test_auth_ok_counts_domains(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "re_test_x"); monkeypatch.setenv("ADAPTER_DRY_RUN", "0")
    resp = mock.Mock(status_code=200); resp.json.return_value = {"data": [{"id": "a"}, {"id": "b"}]}
    with mock.patch("requests.get", return_value=resp) as g:
        r = R.health_check()
    assert r["status"] == "ok" and "2" in r["detail"]
    assert "re_test_x" not in str(r)                                       # 키 값 노출 0
    assert g.call_args.kwargs["timeout"] == 5


def test_auth_fail_is_fail_with_env_name(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "re_bad"); monkeypatch.setenv("ADAPTER_DRY_RUN", "0")
    with mock.patch("requests.get", return_value=mock.Mock(status_code=401)):
        r = R.health_check()
    assert r["status"] == "fail" and "RESEND_API_KEY" in r["detail"] and "re_bad" not in r["detail"]


# ── 감독 12-08 후속 6 — 401을 전부 「인증 실패」로 적지 않는다(Resend 오류 이름으로 가른다) ──

def _resp(code, body):
    r = mock.Mock(status_code=code); r.json.return_value = body
    return r


def test_send_only_key_is_alive_not_an_auth_failure(monkeypatch):
    """발송 전용 키(Sending access)로 도메인 조회를 하면 Resend는 401 `restricted_api_key`를 준다 — 키는 살아 있다."""
    monkeypatch.setenv("RESEND_API_KEY", "re_sendonly"); monkeypatch.setenv("ADAPTER_DRY_RUN", "0")
    body = {"statusCode": 401, "name": "restricted_api_key", "message": "This API key is restricted to only send emails"}
    with mock.patch("requests.get", return_value=_resp(401, body)):
        r = R.health_check()
    assert r["status"] == "ok" and "발송 전용 키" in r["detail"] and "restricted_api_key" in r["detail"]
    assert "실제 발송 기록으로만" in r["detail"]                             # 발송이 된다고 단정하지 않는다
    assert "re_sendonly" not in r["detail"]


def test_deleted_key_is_named_as_deleted(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "re_gone"); monkeypatch.setenv("ADAPTER_DRY_RUN", "0")
    with mock.patch("requests.get", return_value=_resp(400, {"statusCode": 400, "name": "validation_error", "message": "API key is invalid"})):
        r = R.health_check()
    assert r["status"] == "fail" and "없거나 지워짐" in r["detail"] and "API key is invalid" in r["detail"]


def test_other_401_keeps_failing_and_shows_the_error_name(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "re_x"); monkeypatch.setenv("ADAPTER_DRY_RUN", "0")
    with mock.patch("requests.get", return_value=_resp(401, {"name": "missing_api_key", "message": "Missing API Key"})):
        r = R.health_check()
    assert r["status"] == "fail" and "missing_api_key" in r["detail"] and "RESEND_API_KEY" in r["detail"]
    with mock.patch("requests.get", return_value=_resp(403, {"name": "restricted_api_key", "message": "API key is not active"})):
        r = R.health_check()
    assert r["status"] == "fail" and "not active" in r["detail"]            # 같은 이름이라도 403 「꺼진 키」는 실패다
