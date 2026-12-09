"""감독 12-09 아침 5·0 — 「이메일 로그인 안 된다」.

5a. 소셜로 가입한 이메일로 「비밀번호 찾기」 → 「등록되지 않은 이메일」이 아니라 비밀번호를 **만드는** 메일. 링크로 만들면 같은 user_id에 붙는다.
5b. AUTH-LOGIN-SOCIAL 안내 밑에 「비밀번호를 만들어 이메일로도 로그인」 버튼.
0.  로그인 실패는 코드별로 남는다(이메일 가림).
"""
import re

import pytest


@pytest.fixture()
def env(monkeypatch):
    from src.auth import password_accounts as accounts
    from src.db import image_translate_queue_pg as st, user_identities_pg as ident
    st.reset_for_tests(); ident.reset_for_tests(); accounts.reset_for_tests()
    sent = []
    import src.notifications.email_resend as R
    monkeypatch.setattr(R, "send_email", lambda to, subject, html, text=None, **k: sent.append({"to": to, "subject": subject, "html": html}) or True)
    ident.register("google", "owner@example.com", "uid-owner-1", is_primary=True, display_name="오너")
    from src.order_webhook import app
    yield {"c": app.test_client(), "sent": sent, "st": st, "ident": ident, "accounts": accounts}
    st.reset_for_tests(); ident.reset_for_tests(); accounts.reset_for_tests()


def _token(sent):
    return re.search(r"/auth/reset\?token=([\w\-]+)", sent[-1]["html"]).group(1)


def test_forgot_for_a_social_email_sends_a_make_password_link_not_unknown_email(env):
    r = env["c"].post("/auth/forgot", data={"email": "Owner@Example.com"})
    h = r.get_data(as_text=True)
    assert r.status_code == 200 and "등록되지 않은 이메일" not in h
    assert "구글로 가입된 계정이에요" in h and "비밀번호를 만드는 링크를 메일로 보냈어요" in h
    assert len(env["sent"]) == 1 and env["sent"][0]["to"] == "owner@example.com" and env["sent"][0]["subject"] == "[고가브릿지] 비밀번호 만들기"
    assert env["accounts"].find("owner@example.com") is None        # 링크를 누르기 전에는 아무 계정도 안 생긴다
    raw = str(env["st"].state_get("auth:pwlink"))
    assert _token(env["sent"]) not in raw and "uid-owner-1" in raw  # 토큰 원문은 저장하지 않는다(해시만)


def test_link_attaches_a_password_to_the_same_user_and_email_login_works(env):
    c = env["c"]
    c.post("/auth/forgot", data={"email": "owner@example.com"})
    tok = _token(env["sent"])
    page = c.get(f"/auth/reset?token={tok}").get_data(as_text=True)
    assert "비밀번호 만들기" in page and 'data-role="reset-making"' in page
    r = c.post("/auth/reset", data={"token": tok, "password": "correct-horse-9", "confirm": "correct-horse-9"})
    assert r.status_code == 200 and "비밀번호를 만들었어요" in r.get_data(as_text=True)
    acct = env["accounts"].find("owner@example.com")
    assert acct["user_id"] == "uid-owner-1" and acct["email_verified"] and acct["source"] == "social-link"   # 새 사람을 만들지 않았다
    assert env["ident"].resolve("password", "owner@example.com") == "uid-owner-1" and env["ident"].resolve("google", "owner@example.com") == "uid-owner-1"
    lg = c.post("/auth/login", data={"email": "owner@example.com", "password": "correct-horse-9", "next": "/seller/m"})
    assert lg.status_code == 302 and lg.headers["Location"].endswith("/seller/m")
    with c.session_transaction() as s:
        assert s["user_id"] == "uid-owner-1"
    again = c.post("/auth/reset", data={"token": tok, "password": "another-pass-1", "confirm": "another-pass-1"})
    assert again.status_code == 400 and "AUTH-RESET-INVALID" in again.get_data(as_text=True)                  # 링크는 한 번만


def test_expired_or_unknown_link_changes_nothing(env):
    from datetime import datetime, timedelta, timezone
    from src.auth import pw_link
    c = env["c"]
    c.post("/auth/forgot", data={"email": "owner@example.com"})
    tok = _token(env["sent"])
    cur = env["st"].state_get(pw_link.KEY)
    for v in cur["rows"].values():
        v["exp"] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    env["st"].state_set(pw_link.KEY, cur)
    r = c.post("/auth/reset", data={"token": tok, "password": "correct-horse-9", "confirm": "correct-horse-9"})
    assert r.status_code == 400 and env["accounts"].find("owner@example.com") is None
    assert "비밀번호 재설정" in c.get(f"/auth/reset?token={tok}").get_data(as_text=True)                       # 만료된 링크는 「만들기」 화면이 아니다


def test_a_second_request_invalidates_the_first_link(env):
    c = env["c"]
    c.post("/auth/forgot", data={"email": "owner@example.com"}); first = _token(env["sent"])
    c.post("/auth/forgot", data={"email": "owner@example.com"}); second = _token(env["sent"])
    assert first != second
    assert c.post("/auth/reset", data={"token": first, "password": "correct-horse-9", "confirm": "correct-horse-9"}).status_code == 400
    assert c.post("/auth/reset", data={"token": second, "password": "correct-horse-9", "confirm": "correct-horse-9"}).status_code == 200


def test_unknown_email_is_still_unknown_and_mail_failure_is_said(env, monkeypatch):
    c = env["c"]
    r = c.post("/auth/forgot", data={"email": "nobody@example.com"})
    assert r.status_code == 404 and "AUTH-LOGIN-NO-ACCOUNT" in r.get_data(as_text=True) and env["sent"] == []
    import src.notifications.email_resend as R
    monkeypatch.setattr(R, "send_email", lambda *a, **k: False)
    f = c.post("/auth/forgot", data={"email": "owner@example.com"})
    h = f.get_data(as_text=True)
    assert f.status_code == 503 and "AUTH-MAIL-OFF" in h and "구글로 로그인" in h and "보냈어요" not in h     # 못 보냈으면 보냈다고 하지 않는다


def test_social_login_error_offers_the_make_password_button(env):
    c = env["c"]
    r = c.post("/auth/login", data={"email": "owner@example.com", "password": "whatever-1"})
    h = r.get_data(as_text=True)
    assert r.status_code == 401 and 'data-code="AUTH-LOGIN-SOCIAL"' in h
    form = h[h.index('data-role="auth-make-password"'):][:500]
    assert 'action="/auth/forgot"' in h[h.index('data-role="auth-make-password"') - 60:][:200] and 'value="owner@example.com"' in form
    assert "비밀번호를 만들어 이메일로도 로그인" in form
    other = c.post("/auth/login", data={"email": "nobody@example.com", "password": "whatever-1"}).get_data(as_text=True)
    assert "auth-make-password" not in other                         # 다른 오류에는 안 보인다


def test_auth_failures_are_counted_by_code_with_masked_email(env):
    from src.auth import auth_log
    c = env["c"]
    c.post("/auth/login", data={"email": "owner@example.com", "password": "x-password-1"})
    c.post("/auth/login", data={"email": "nobody@example.com", "password": "x-password-1"})
    c.post("/auth/login", data={"email": "nobody@example.com", "password": "x-password-1"})
    c.post("/auth/login", data={"email": "", "password": ""})
    c.get("/auth/login")                                             # 실패가 아닌 화면은 안 남긴다
    s = auth_log.summary()
    assert s["by_code"] == {"AUTH-LOGIN-SOCIAL": 1, "AUTH-LOGIN-NO-ACCOUNT": 2, "AUTH-LOGIN-EMPTY": 1} and s["n"] == 4
    rows = auth_log.rows()
    assert rows[0]["to"] == "o***@e***.com" and rows[0]["st"] == 401 and rows[-1]["to"] == ""
    assert "owner@" not in str(rows) and "nobody@" not in str(rows) and "x-password" not in str(rows)


def test_email_login_inside_the_iphone_app_keeps_the_session_like_social_login(env):
    """5c — 앱 웹뷰(UA `GogabridjApp`)에서 이메일로 로그인하면 자동 로그인으로 본다(앱을 닫았다 열어도 로그인이 남게).
    브라우저에서는 체크 상자를 켰을 때만."""
    c = env["c"]
    c.post("/auth/forgot", data={"email": "owner@example.com"})
    c.post("/auth/reset", data={"token": _token(env["sent"]), "password": "correct-horse-9", "confirm": "correct-horse-9"})
    form = {"email": "owner@example.com", "password": "correct-horse-9", "next": "/seller/m"}
    web = c.post("/auth/login", data=form)
    assert web.status_code == 302 and "Expires=" not in (web.headers.get("Set-Cookie") or "")            # 브라우저: 세션 쿠키
    c.post("/auth/logout")
    app_ua = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_6 like Mac OS X) AppleWebKit/605.1.15 Version/18.6 Mobile/15E148 Safari/604.1 GogabridjApp/1"
    inapp = c.post("/auth/login", data=form, headers={"User-Agent": app_ua})
    assert inapp.status_code == 302 and inapp.headers["Location"].endswith("/seller/m")
    assert "Expires=" in (inapp.headers.get("Set-Cookie") or "")                                         # 앱: 남는 쿠키
