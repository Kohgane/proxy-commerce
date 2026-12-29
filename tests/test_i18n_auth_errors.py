"""로그인 · 가입 · 재설정 · 메일 링크 · 오류 화면의 영어(3단계) — 콘솔(/seller) 밖 화면도 같은 등록부 · 같은 가드로 잰다.

보는 것:
  1. 화면마다 영어 모드에서 한글이 남지 않는다(운영자 진단 묶음만 `lang="ko"` 섬 하나).
  2. 검증 · 오류 길마다(빈 칸 · 모르는 이메일 · 짧은 비밀번호 · 죽은 링크 …) 사유가 영어로 나온다.
  3. 말만 바뀐다 — 상태 코드 · 오류 코드(AUTH-…)는 한국어 모드와 같다(무엇을 알려 주는지는 그대로).
  4. 한국어 모드는 예전 문장 그대로이고 영어 모드의 흔적이 없다.
  5. JSON으로 답하는 404는 언어와 상관없이 같은 바이트다.

전부 테스트 클라이언트로 그린 응답을 본다(파이썬 소스 글자는 안 읽는다). 바깥 호출 없음 — 저장소 · 메일 · 소셜 · 패스키 서버를 부르지 않는 길만 탄다.
"""
from __future__ import annotations

import re

import pytest

from src.seller_console import i18n, i18n_screens
from tests import _i18n_guard as G
from tests.test_i18n_screen_guard import check_english_screen

SCREENS = {
    "auth.login": "/auth/login",
    "auth.signup": "/auth/signup",
    "auth.reset": "/auth/reset?token=abc",
    "magic_link.magic_link_request": "/auth/magic-link",
}
PAGES = {"errors.not_found": "/no-such-page-i18n", "errors.server_error": None}

# (이름, 메서드, 주소, 폼, 그려지는 화면, 상태 코드, 한국어 문장, 영어 문장)
PATHS = [
    ("login-empty", "POST", "/auth/login", {}, "auth.login", 400,
     "이메일과 비밀번호를 입력해 주세요.", "Enter your email and password."),
    ("login-unknown", "POST", "/auth/login", {"email": "nobody@example.com", "password": "x12345678"}, "auth.login", 401,
     "등록되지 않은 이메일입니다 — 아래 「회원가입」에서 먼저 가입해 주세요.",
     "This email is not registered. Sign up first with “Sign up” below."),
    ("signup-empty", "POST", "/auth/signup", {}, "auth.signup", 400,
     "이메일과 비밀번호를 입력해 주세요.", "Enter your email and password."),
    ("signup-short", "POST", "/auth/signup", {"email": "a@example.com", "password": "short"}, "auth.signup", 400,
     "비밀번호는 8자 이상이어야 합니다.", "The password must be 8 or more characters."),
    ("forgot-empty", "POST", "/auth/forgot", {}, "auth.login", 400,
     "이메일을 입력해 주세요.", "Enter your email."),
    ("forgot-unknown", "POST", "/auth/forgot", {"email": "nobody@example.com"}, "auth.login", 404,
     "등록되지 않은 이메일입니다 — 먼저 가입해 주세요.", "This email is not registered. Sign up first."),
    ("resend-unknown", "POST", "/auth/verify-email/resend", {"email": "nobody@example.com"}, "auth.login", 404,
     "등록되지 않은 이메일입니다.", "This email is not registered."),
    ("verify-empty", "GET", "/auth/verify-email", None, "auth.login", 400,
     "유효하지 않은 인증 링크입니다.", "This verification link is not valid."),
    ("verify-dead", "GET", "/auth/verify-email?token=zz", None, "auth.login", 400,
     "유효하지 않거나 이미 쓴 인증 링크입니다.", "This verification link is not valid or was already used."),
    ("reset-empty", "POST", "/auth/reset", {}, "auth.login", 400,
     "유효하지 않은 요청입니다.", "This request is not valid."),
    ("reset-mismatch", "POST", "/auth/reset", {"token": "x", "password": "a", "password2": "b"}, "auth.reset", 200,
     "비밀번호는 8자 이상이고 두 칸이 같아야 합니다.",
     "The password must be 8 or more characters and both fields must match."),
    ("magic-bad-email", "POST", "/auth/magic-link", {"email": "bad"}, "magic_link.magic_link_request", 200,
     "올바른 이메일을 입력하세요.", "Enter a valid email."),
    ("magic-no-token", "GET", "/auth/magic-link/verify", None, "magic_link.magic_link_request", 200,
     "잘못된 링크입니다.", "This link is not valid."),
    ("oauth-bad-state", "GET", "/auth/google/callback?error=denied", None, "auth.login", 200,
     "보안 오류가 발생했습니다. 다시 시도해주세요.", "A security error occurred. Try again."),
]
_CODE = re.compile(r"AUTH-[A-Z-]+")
_EN_MARKS = ('data-role="i18n-dict"', "window.kt = ", 'data-role="i18n-report"', "KO · ")


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    for key in ("DATABASE_URL", "SUPABASE_DB_URL", "DATABASE_URL_DIRECT"):
        monkeypatch.delenv(key, raising=False)
    from src.order_webhook import app as flask_app
    flask_app.config["TESTING"] = True
    return flask_app


def _client(app, lang):
    c = app.test_client()
    c.set_cookie("kgp_lang", lang)
    return c


def _open(app, lang, method, path, form):
    return _client(app, lang).open(path, method=method, data=form, follow_redirects=True)


def _boom(app, monkeypatch):
    """있는 주소 하나의 뷰를 잠깐 터지게 바꿔 500 화면을 그린다(주소를 새로 만들지 않는다)."""
    endpoint, _ = app.url_map.bind("localhost").match("/pricing", method="GET")

    def boom(**_kw):
        raise RuntimeError("i18n test boom")
    monkeypatch.setitem(app.view_functions, endpoint, boom)
    monkeypatch.setitem(app.config, "PROPAGATE_EXCEPTIONS", False)
    return "/pricing"


# ── 1. 화면마다 ──────────────────────────────────────────────────────────────
@pytest.mark.parametrize("endpoint", sorted(SCREENS))
def test_auth_screen_is_english(app, endpoint):
    assert i18n_screens.status(endpoint) == "en" and i18n_screens.outside(endpoint)
    r = _client(app, "en").get(SCREENS[endpoint])
    assert r.status_code == 200
    problems = check_english_screen(r.get_data(as_text=True), i18n_screens.entry(endpoint))
    assert not problems, f"{endpoint}:\n  " + "\n  ".join(problems)


@pytest.mark.parametrize("path", ["/auth/login?diag=1", "/auth/signup?diag=1"])
def test_operator_diag_block_is_one_marked_island(app, path):
    """운영자 진단(설정 이름 · 원문)은 한국어로 둔다 — `lang="ko"` 섬 하나로 표시하고, 그 밖에는 한글이 없다."""
    html = _client(app, "en").get(path).get_data(as_text=True)
    endpoint = "auth.login" if "login" in path else "auth.signup"
    assert not check_english_screen(html, i18n_screens.entry(endpoint))
    w = G.walk(html)
    assert w.islands == 1 and "(설정 필요)" in html and 'class="auth-diag mt-3 pt-3" lang="ko"' in html
    ko = _client(app, "ko").get(path).get_data(as_text=True)
    assert 'class="auth-diag mt-3 pt-3">' in ko and "(설정 필요)" in ko


def test_query_lang_switches_and_is_remembered(app):
    """`?lang=en` 한 번으로 영어가 되고, 화면이 실제로 영어로 그려졌으니 쿠키로 기억한다."""
    c = app.test_client()
    r = c.get("/auth/login?lang=en")
    assert '<html lang="en">' in r.get_data(as_text=True)
    assert any("kgp_lang=en" in v for v in r.headers.getlist("Set-Cookie"))
    assert '<html lang="en">' in c.get("/auth/signup").get_data(as_text=True)


def test_error_pages_are_english(app, monkeypatch):
    for path in ("/no-such-page-i18n", "/seller/no-such-page-i18n"):
        r = _client(app, "en").get(path)
        assert r.status_code == 404
        html = r.get_data(as_text=True)
        entry = dict(i18n_screens.entry("errors.not_found"), islands=1 if path.startswith("/seller/") else 0)
        problems = check_english_screen(html, entry)
        assert not problems, f"{path}:\n  " + "\n  ".join(problems)
        assert "We could not find that page" in html and "Go home" in html
    r = _client(app, "en").open("/auth/login", method="DELETE")
    html = r.get_data(as_text=True)
    assert r.status_code == 405 and "This address cannot be opened directly" in html
    assert not check_english_screen(html, i18n_screens.entry("errors.not_found"))
    r = _client(app, "en").get(_boom(app, monkeypatch))
    html = r.get_data(as_text=True)
    assert r.status_code == 500 and "Something went wrong on the server" in html
    assert '<a href="/seller/guide/business" class="text-decoration-none">Help</a>' in html
    problems = check_english_screen(html, i18n_screens.entry("errors.server_error"))
    assert not problems, "500:\n  " + "\n  ".join(problems)


def test_error_pages_korean_wording_is_the_old_one(app, monkeypatch):
    html = _client(app, "ko").get("/no-such-page-i18n").get_data(as_text=True)
    assert '<html lang="ko">' in html and "찾으시는 페이지가 없어요" in html and "홈으로" in html
    assert not [m for m in _EN_MARKS if m in html]
    html = _client(app, "ko").open("/auth/login", method="DELETE").get_data(as_text=True)
    assert "이 주소는 바로 열 수 없어요" in html and "화면 안의 버튼을 눌러야 열리는 주소예요." in html
    html = _client(app, "ko").get(_boom(app, monkeypatch)).get_data(as_text=True)
    assert '<html lang="ko">' in html and "잠시 문제가 생겼어요" in html
    assert '<a href="/seller/guide/business" class="text-decoration-none">도움말</a>을 보시거나' in html
    assert not [m for m in _EN_MARKS if m in html]


# ── 2 · 3 · 4. 검증 · 오류 길 ────────────────────────────────────────────────
@pytest.mark.parametrize("name,method,path,form,screen,status,ko,en", PATHS, ids=[p[0] for p in PATHS])
def test_validation_path_speaks_english_and_reveals_the_same(app, name, method, path, form, screen, status, ko, en):
    r_ko = _open(app, "ko", method, path, form)
    r_en = _open(app, "en", method, path, form)
    h_ko, h_en = r_ko.get_data(as_text=True), r_en.get_data(as_text=True)
    assert r_ko.status_code == r_en.status_code == status
    assert ko in h_ko and '<html lang="ko">' in h_ko and not [m for m in _EN_MARKS if m in h_ko]
    assert en in h_en and ko not in h_en
    problems = check_english_screen(h_en, i18n_screens.entry(screen))
    assert not problems, f"{name}:\n  " + "\n  ".join(problems)
    # 말만 바뀐다 — 알려 주는 것(오류 코드)은 같다.
    assert sorted(set(_CODE.findall(h_ko))) == sorted(set(_CODE.findall(h_en)))
    if _CODE.search(h_ko):
        code = _CODE.search(h_ko).group(0)
        assert f'data-code="{code}"' in h_ko and f'data-code="{code}"' in h_en


def test_logout_lands_on_an_english_screen_or_a_korean_one_never_a_mix(app):
    """로그아웃 뒤에 닿는 화면 — 로그인 화면이면 영어 가드를 통과하고, 그 밖의 화면이면 한국어 문서 그대로다."""
    r = _open(app, "en", "GET", "/auth/logout", None)
    html = r.get_data(as_text=True)
    if G.walk(html).html_lang == "en":
        assert not check_english_screen(html, i18n_screens.entry("auth.login"))
    else:
        assert 'data-role="i18n-dict"' not in html


def test_same_screen_aliases_are_real_and_point_at_english_screens(app):
    known = {r.endpoint for r in app.url_map.iter_rules()}
    for alias, screen in i18n_screens.SAME_SCREEN.items():
        assert alias in known, alias
        assert i18n_screens.status(screen) == "en", (alias, screen)
        # 로그인 · 가입의 다른 주소는 콘솔 밖 화면을 따른다. 콘솔 안의 폼 주소(자동 등록이 안 되는 마켓 화면)는 콘솔 안 화면을 따른다.
        assert i18n_screens.outside(screen) == (not alias.startswith("seller_console.")), (alias, screen)
    for name, entry in i18n_screens.PAGES.items():
        assert name not in known and entry["status"] == "en" and entry["outside"]
        for cat in entry["catalogs"]:
            assert cat in i18n.catalog_names()


def test_server_lines_with_values_are_translated_at_display(app):
    """값이 낀 문장(소셜 이름 · 저장소 사유 · 가린 주소)은 틀로 옮긴다. 모르는 문장은 지어내지 않고 한국어라고 표시한다."""
    from flask import render_template_string
    lines = {
        "이 이메일은 구글로 가입돼 있어요 — 위의 「구글로 로그인」을 눌러 주세요.":
            "This email is registered with Google. Select “Log in with Google” above.",
        "메일을 보내지 못했어요 — 메일 발송 설정이 꺼져 있거나 거절됐어요. 그동안은 위의 「카카오로 로그인」을 써 주세요.":
            "We could not send the email. Email sending is turned off or was rejected. For now, use “Log in with Kakao” above.",
        "네이버로 가입된 계정이에요 — 비밀번호를 만드는 링크를 메일로 보냈어요(1시간 유효). 만들고 나면 이메일로도 로그인할 수 있어요.":
            "This account was created with Naver. We emailed you a link to create a password (valid for 1 hour). "
            "After that you can also log in with your email.",
        "계정 저장소에 연결하지 못했어요 — OperationalError: could not connect to <주소 생략>":
            "We could not connect to the account store — OperationalError: could not connect to [address hidden]",
        "비밀번호를 저장하지 못했어요 — TimeoutError · 메일의 링크를 다시 요청해 주세요.":
            "We could not save the password — TimeoutError · Request the email link again.",
        "google 로그인이 설정되지 않았습니다.": "Google login is not set up.",
        "kakao 로그인이 설정되지 않았습니다.": "Kakao login is not set up.",
        "naver 로그인이 설정되지 않았습니다.": "Naver login is not set up.",
        "apple 로그인이 설정되지 않았습니다.": "Apple login is not set up.",
        "환영합니다, seller1@example.com님! (seller)": "Welcome, seller1@example.com. (seller)",
        "로그인 취소 또는 오류: access_denied": "Login canceled or failed: access_denied",
        "로그인 취소 또는 오류: 알 수 없는 오류": "Login canceled or failed: unknown error",
        "로그인 확인 실패: invalid_grant": "Sign-in could not be confirmed: invalid_grant",
        "인증 메일을 보냈어요.": "We sent the verification email.",
        "인증 메일을 보내지 못했어요(AUTH-MAIL-FAIL: SMTPException).":
            "We could not send the verification email (AUTH-MAIL-FAIL: SMTPException).",
        "재설정 링크를 메일로 보냈어요(1시간 유효).": "We emailed you a reset link (valid for 1 hour).",
        "비밀번호가 틀립니다 — 잊으셨으면 아래 「비밀번호 재설정」을 눌러 주세요.":
            "The password is incorrect. If you forgot it, select “Forgot password?” below.",
    }
    with app.test_request_context("/auth/login", headers={"Cookie": "kgp_lang=en"}):
        for ko, en in lines.items():
            assert i18n.trmsg(ko) == en, ko
        assert render_template_string("{{ trmsg(m) }}", m="사전에 없는 새 문장") == "KO · 사전에 없는 새 문장"
    with app.test_request_context("/auth/login", headers={"Cookie": "kgp_lang=ko"}):
        for ko in lines:
            assert i18n.trmsg(ko) == ko
    with app.test_request_context("/pricing", headers={"Cookie": "kgp_lang=en"}):      # 등록하지 않은 화면 = 그대로
        for ko in lines:
            assert i18n.trmsg(ko) == ko


def test_mails_follow_the_language_of_the_screen_that_sent_them(app, monkeypatch, tmp_path):
    """영어 화면이 「메일로 링크를 보냈어요」라고 하면 그 메일도 영어다 — 한국어 모드의 메일은 예전 글자 그대로."""
    import src.messaging.resend_adapter as resend_adapter
    import src.notifications.email_resend as email_resend
    from src.auth import pw_link, views as auth_views
    sent = []

    def fake_send(to, subject, html, text=None, **_kw):
        sent.append({"to": to, "subject": subject, "html": html, "text": text})
        return True
    monkeypatch.setattr(resend_adapter, "send_email", fake_send)
    monkeypatch.setattr(email_resend, "send_email", fake_send)
    monkeypatch.setattr(pw_link, "start", lambda _email: "tok-1")
    monkeypatch.setenv("MAGIC_LINK_TOKENS_PATH", str(tmp_path / "magic.jsonl"))
    monkeypatch.setenv("APP_BASE_URL", "https://app.example")

    def mails(lang):
        del sent[:]
        r = _client(app, lang).post("/auth/magic-link", data={"email": "seller1@example.com"})
        assert r.status_code == 302
        with app.test_request_context("/auth/signup", method="POST", headers={"Cookie": f"kgp_lang={lang}"}):
            auth_views._send_verify_mail("a@example.com", "Kim", "tok-2")
        with app.test_request_context("/auth/forgot", method="POST", headers={"Cookie": f"kgp_lang={lang}"}):
            auth_views._forgot_social("a@example.com", "구글")
        assert len(sent) == 3
        return [dict(m) for m in sent]

    magic, verify, create = mails("en")
    for m in (magic, verify, create):
        assert not G.HANGUL.search(m["subject"] + m["html"] + (m["text"] or "")), m["subject"]
    link = re.search(r'href="([^"]+)"', magic["html"]).group(1)
    assert magic["subject"] == "[gogabridj] Your login link" and magic["text"] == f"Login link (valid for 15 minutes): {link}"
    assert "<h2>Login link</h2><p>Select the button below to log in (valid for 15 minutes, single use).</p>" in magic["html"]
    assert f">Log in</a></p><p>Or copy this link: {link}</p><hr><p>If you did not request this, ignore this email.</p>" in magic["html"]
    assert verify["subject"] == "[gogabridj] Verify your email" and verify["text"] == "Verify your email: https://app.example/mail/verify-email?token=tok-2"
    assert verify["html"].startswith("<p>Hello, Kim.</p><p>Select the link below to verify your email:</p>") and ">Verify email</a>" in verify["html"]
    assert create["subject"] == "[gogabridj] Create a password" and ">Create a password</a>" in create["html"]
    assert "created with Google (valid for 1 hour)." in create["html"] and "Google login keeps working." in create["html"]
    assert create["text"] == "Create a password (valid for 1 hour): https://app.example/mail/reset?token=tok-1"

    magic, verify, create = mails("ko")
    link = re.search(r'href="([^"]+)"', magic["html"]).group(1)
    assert magic["subject"] == "[고가브릿지] 로그인 링크" and magic["text"] == f"로그인 링크 (15분 유효): {link}"
    assert magic["html"] == ("<h2>로그인 링크</h2><p>아래 버튼을 클릭하면 로그인됩니다 (15분 유효, 1회용).</p>"
                             f'<p><a href="{link}" style="background:#5850c8;color:#fff;padding:12px 24px;'
                             'border-radius:8px;text-decoration:none">로그인하기</a></p>'
                             f"<p>또는 링크 복사: {link}</p><hr><p>본인이 요청하지 않았다면 이 메일을 무시하세요.</p>")
    url = "https://app.example/mail/verify-email?token=tok-2"
    assert verify == {"to": "a@example.com", "subject": "[고가브릿지] 이메일 인증", "text": f"이메일 인증: {url}",
                      "html": f"<p>안녕하세요, Kim님!</p><p>아래 링크를 클릭하여 이메일을 인증해주세요:</p><p><a href='{url}'>이메일 인증하기</a></p>"}
    url = "https://app.example/mail/reset?token=tok-1"
    assert create == {"to": "a@example.com", "subject": "[고가브릿지] 비밀번호 만들기", "text": f"비밀번호 만들기(1시간 유효): {url}",
                      "html": "<p>구글로 가입하신 계정에 비밀번호를 만드는 링크입니다 (1시간 유효).</p>"
                              f"<p><a href='{url}'>비밀번호 만들기</a></p>"
                              "<p>만들고 나면 이 이메일과 비밀번호로도 같은 계정에 로그인할 수 있어요. 구글 로그인은 그대로 됩니다.</p>"
                              "<p>요청한 적이 없으면 이 메일을 무시해 주세요 — 아무것도 바뀌지 않습니다.</p>"}
    # 메일 문장은 서버에서만 읽는다 — 로그인 없이 받는 브라우저 사전에 싣지 않는다
    assert "auth_mail" in i18n.SERVER_ONLY_CATALOGS and "[고가브릿지] 로그인 링크" not in i18n.js_dictionary()


def test_passkey_login_reasons_follow_the_login_screen(app):
    """패스키 단추가 부르는 JSON의 실패 사유 — 영어 로그인 화면에서 불렀을 때만 영어, 한국어 모드는 예전 문장 그대로."""
    def reason(lang):
        r = _client(app, lang).post("/auth/passkey/login/verify", json={}, headers={"Referer": "/auth/login"})
        return r.status_code, r.get_json()
    assert reason("ko") == (400, {"ok": False, "error": "로그인 세션이 만료됐어요. 다시 시도해 주세요."})
    assert reason("en") == (400, {"ok": False, "error": "The login session expired. Try again."})
    r = _client(app, "en").post("/auth/passkey/login/options", json={}, headers={"Referer": "/auth/login"})
    assert not G.hangul_in_api(r.get_json())
    # 패스키 스크립트의 문장은 전부 브라우저 사전에 있다(가드가 파일을 재지만, 사전이 공개 쪽에 실리는지도 본다).
    public = i18n.js_dictionary()
    assert public["패스키 로그인에 실패했어요."] == "Passkey login failed."
    assert "시스템 상태 확인" not in public                  # 오류 화면 사전은 서버에서만 읽는다


# ── 5. JSON 404 ──────────────────────────────────────────────────────────────
@pytest.mark.parametrize("path,headers", [
    ("/no-such-page-i18n", {"X-Requested-With": "XMLHttpRequest"}),
    ("/webhook/no-such-hook-i18n", {}),
])
def test_json_404_is_untouched_by_language(app, path, headers):
    r_ko = _client(app, "ko").get(path, headers=headers)
    r_en = _client(app, "en").get(path, headers=headers)
    assert r_ko.status_code == r_en.status_code == 404
    assert r_ko.is_json and r_en.is_json and r_ko.get_data() == r_en.get_data()
    assert not any("kgp_lang" in v for v in r_en.headers.getlist("Set-Cookie"))


def test_out_of_scope_public_pages_stay_korean(app):
    """요금 안내 · 약관 · 개인정보처리방침 본문은 이번 범위가 아니다 — 영어 모드에서도 한국어 문서 그대로(영어 사전을 싣지 않는다)."""
    for path in ("/pricing", "/terms", "/privacy"):
        ko = _client(app, "ko").get(path)
        en = _client(app, "en").get(path)
        assert ko.status_code == en.status_code == 200
        assert 'data-role="i18n-dict"' not in en.get_data(as_text=True), path


def test_error_page_mark_does_not_follow_into_the_next_request():
    """오류 화면 표시는 그 요청에만 붙는다 — 앱 문맥이 겹쳐 남아 있어도(시험 묶음에서 실제로 그랬다) 다음 화면이 오류 화면 취급을 받지 않는다."""
    from src.order_webhook import app
    app.config["TESTING"] = True
    with app.app_context():                                   # 겹쳐 남은 문맥 — 요청들이 `g`를 같이 쓴다
        c = app.test_client()
        c.set_cookie("kgp_lang", "en")
        assert c.get("/no-such-page-for-i18n-mark").status_code == 404
        r = c.get("/pricing")
        assert r.status_code == 200
        from src.seller_console import i18n
        with app.test_request_context("/pricing"):
            assert i18n._page() is None
