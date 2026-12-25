"""로그인 시도 제한(`src/auth/throttle.py`)과 로그인 없이 여는 상태 화면이 보이는 것."""
import pytest

from src.auth import throttle


@pytest.fixture
def clock(monkeypatch):
    now = {"t": 1000.0}
    monkeypatch.setattr(throttle, "_clock", lambda: now["t"])
    return now


@pytest.fixture
def client(monkeypatch):
    from src.auth import password_accounts as accounts
    from src.auth import views
    from src.order_webhook import app
    app.config["TESTING"] = True
    acct = {"user_id": "u-throttle", "email": "me@example.com", "password_hash": views._hash_password("right-password"),
            "role": "seller", "email_verified": True, "name": "me"}
    monkeypatch.setattr(accounts, "find", lambda email: dict(acct) if email == "me@example.com" else None)
    monkeypatch.setattr(accounts, "update", lambda *a, **k: None)
    monkeypatch.setattr(accounts, "touch_login", lambda *a, **k: None)
    monkeypatch.setattr(views, "_social_provider_for", lambda email: "")
    return app.test_client()


def _login(client, email="me@example.com", password="wrong", ip="203.0.113.5", **headers):
    # 앱은 바로 앞단이 적은 마지막 주소만 믿는다(ProxyFix 1단)
    return client.post("/auth/login", data={"email": email, "password": password},
                       headers={"X-Forwarded-For": ip, **headers})


def test_wrong_passwords_pause_then_open_again(client, clock):
    for _ in range(throttle.PAIR_FAILS):
        assert _login(client).status_code == 401
    r = _login(client, password="right-password")
    assert r.status_code == 429 and 0 < int(r.headers["Retry-After"]) <= throttle.WINDOW_SEC + 1
    assert "AUTH-LOGIN-SLOW" in r.get_data(as_text=True)
    clock["t"] += int(r.headers["Retry-After"])
    assert _login(client, password="right-password").status_code == 302


def test_case_and_spaces_are_the_same_account(client, clock):
    for i in range(throttle.PAIR_FAILS):
        _login(client, email=" ME@example.com " if i % 2 else "me@Example.com")
    assert _login(client).status_code == 429


def test_unknown_account_is_paused_the_same_way(client, clock):
    def codes(email):
        return [_login(client, email=email).status_code for _ in range(throttle.PAIR_FAILS + 1)]
    assert codes("nobody@example.com") == codes("me@example.com")


def test_made_up_first_hop_does_not_reset_the_count(client, clock):
    for i in range(throttle.PAIR_FAILS):
        _login(client, ip=f"198.51.100.{i}, 203.0.113.5")
    assert _login(client, ip="198.51.100.200, 203.0.113.5").status_code == 429


def test_cf_header_counts_only_on_render(monkeypatch):
    from flask import Flask, request
    app = Flask(__name__)
    with app.test_request_context(headers={"CF-Connecting-IP": "192.0.2.7"}, environ_base={"REMOTE_ADDR": "203.0.113.5"}):
        monkeypatch.delenv("RENDER", raising=False)
        assert throttle.client_address(request) == "203.0.113.5"
        monkeypatch.setenv("RENDER", "true")
        assert throttle.client_address(request) == "192.0.2.7"
    with app.test_request_context(environ_base={"REMOTE_ADDR": "2001:db8:1:2:aaaa::1"}):
        assert throttle.client_address(request) == "2001:db8:1:2::"


def test_strangers_cannot_keep_the_owner_out(client, clock):
    assert _login(client, password="right-password", ip="203.0.113.77").status_code == 302      # 주인이 쓰던 곳
    client.post("/auth/logout")
    for i in range(throttle.ACCOUNT_FAILS):
        assert _login(client, ip=f"198.51.100.{i}").status_code == 401
    assert _login(client, ip="198.51.100.250").status_code == 429                               # 처음 보는 곳은 쉰다
    assert _login(client, password="right-password", ip="203.0.113.77").status_code == 302      # 주인은 들어온다


def test_shared_address_is_not_paused_by_one_person(client, clock):
    for _ in range(throttle.PAIR_FAILS + 3):
        _login(client, email="someone@example.com")
    assert _login(client, password="right-password").status_code == 302


def test_one_address_trying_many_accounts_is_paused(client, clock):
    for i in range(throttle.ADDRESS_FAILS):
        assert _login(client, email=f"u{i}@example.com").status_code == 401
    assert _login(client, email="new@example.com").status_code == 429


@pytest.mark.parametrize("email", ["me@example.com", "nobody@example.com"])
def test_reset_mail_is_capped_per_email(client, clock, monkeypatch, email):
    sent = []
    monkeypatch.setattr("src.notifications.email_resend.send_email", lambda **k: sent.append(k["to"]) or True)
    codes = [client.post("/auth/forgot", data={"email": email}).status_code for _ in range(throttle.MAIL_PER_PAIR + 2)]
    assert codes[-2:] == [429, 429] and 429 not in codes[:throttle.MAIL_PER_PAIR]
    assert len(sent) == (throttle.MAIL_PER_PAIR if email == "me@example.com" else 0)
    clock["t"] += throttle.WINDOW_SEC + 1
    assert client.post("/auth/forgot", data={"email": email}).status_code != 429


def test_login_link_mail_is_capped(client, clock, monkeypatch):
    sent = []
    monkeypatch.setattr("src.auth.magic_link.issue_magic_link", lambda **k: "https://example.com/x")
    monkeypatch.setattr("src.messaging.resend_adapter.send_email", lambda **k: sent.append(1) or True)
    codes = [client.post("/auth/magic-link", data={"email": "me@example.com"}).status_code
             for _ in range(throttle.MAIL_PER_PAIR + 1)]
    assert codes == [302] * throttle.MAIL_PER_PAIR + [429] and len(sent) == throttle.MAIL_PER_PAIR
    client.set_cookie("kgp_lang", "en")
    page = client.post("/auth/magic-link", data={"email": "me@example.com"})
    assert page.status_code == 429 and page.headers["Retry-After"] and "Too many requests" in page.get_data(as_text=True)


@pytest.mark.parametrize("bad", ["me", "me@example", "a@example.com,b@example.com", "a@example.com b@example.com", "x <a@example.com>"])
def test_login_link_takes_one_plain_address(client, monkeypatch, bad):
    monkeypatch.setattr("src.auth.magic_link.issue_magic_link", lambda **k: pytest.fail("링크를 만들면 안 된다"))
    assert client.post("/auth/magic-link", data={"email": bad}).status_code == 302
    assert not throttle._HITS


def test_verify_mail_is_capped(client, clock, monkeypatch):
    monkeypatch.setattr("src.notifications.email_resend.send_email", lambda **k: True)
    codes = [client.post("/auth/verify-email/resend", data={"email": "nobody@example.com"}).status_code
             for _ in range(throttle.MAIL_PER_PAIR + 1)]
    assert codes[-1] == 429 and 429 not in codes[:-1]


def test_strangers_cannot_use_up_the_owners_mail(clock):
    for i in range(throttle.MAIL_PER_PAIR + 2):
        throttle.take_mail("me@example.com", "198.51.100.1")
    assert throttle.take_mail("me@example.com", "203.0.113.9") == 0             # 한 사람이 불러 대도 다른 곳은 된다
    throttle.login_ok("me@example.com", "203.0.113.77")
    for i in range(throttle.MAIL_PER_EMAIL):
        throttle.take_mail("me@example.com", f"198.51.100.{i + 10}")
    assert throttle.take_mail("me@example.com", "198.51.100.200") > 0
    assert throttle.take_mail("me@example.com", "203.0.113.77") == 0            # 들어온 적 있는 곳은 늘 된다


def test_new_password_opens_login_again(client, clock, monkeypatch):
    from src.auth import password_accounts as accounts
    for i in range(throttle.ACCOUNT_FAILS):
        _login(client, ip=f"198.51.100.{i}")
    assert _login(client, password="right-password").status_code == 429
    monkeypatch.setattr(accounts, "by_token", lambda kind, token: {"email": "me@example.com"})
    r = client.post("/auth/reset", data={"token": "t", "password": "right-password", "confirm": "right-password"},
                    headers={"X-Forwarded-For": "203.0.113.5"})
    assert r.status_code == 200
    assert _login(client, password="right-password").status_code == 302


def test_signup_is_capped_per_address(client, clock, monkeypatch):
    monkeypatch.setattr(throttle, "SIGNUP_PER_ADDRESS", 2)
    form = {"email": "me@example.com", "password": "long-enough"}
    assert [client.post("/auth/signup", data=form).status_code for _ in range(3)] == [409, 409, 429]


def test_switch_turns_it_off(client, clock, monkeypatch):
    monkeypatch.setenv("AUTH_THROTTLE_ENABLED", "0")
    assert {_login(client).status_code for _ in range(throttle.PAIR_FAILS + 2)} == {401}


def test_memory_is_bounded(clock, monkeypatch):
    monkeypatch.setattr(throttle, "MAX_KEYS", 50)
    for i in range(200):
        throttle.login_failed(f"u{i}@example.com", f"198.51.100.{i}")
    assert len(throttle._HITS) <= 50


# ── 로그인 없이 여는 상태 화면 ─────────────────────────────────────────

def _admin(client):
    with client.session_transaction() as s:
        s.update(user_id="health-admin", user_role="admin")


def test_console_health_is_liveness_only(client):
    assert set(client.get("/seller/health").get_json()) == {"ok", "service", "phase", "build", "auth_enabled"}
    _admin(client)
    assert client.get("/seller/health").get_json()["api_keys"]["total"] > 0


def test_deep_health_shows_only_chosen_fields():
    from src import order_webhook as wh
    raw = {"status": "ok", "ticks": {"stale": False}, "external_apis": {"apis": [1]}, "new_field": "x",
           "keys": {"level": "ok", "rows": [{"name": "coupang:gogane"}]},
           "checks": [{"name": "google_sheets", "status": "fail", "service_account": "svc@test.example.com", "hint": "h",
                       "detail": "HTTPSConnectionPool(host='db.internal.example', port=443): Max retries exceeded /v1/x"},
                      {"name": "resend", "status": "fail", "detail": "SOME_SETTING_NAME 미설정 · svc@test.example.com 권한 없음"}],
           "link_probe": {"measured": True, "ok": False, "at": "t", "build": "b", "line": "https://a.example/x"}}
    out = wh._deep_health_public(raw)
    assert out == {"status": "ok", "ticks": {"stale": False}, "keys": {"level": "ok"},
                   "link_probe": {"measured": True, "ok": False, "at": "t"},
                   "checks": [{"name": "google_sheets", "status": "fail", "detail": "확인 필요"},
                              {"name": "resend", "status": "fail", "detail": "[설정] 미설정 · [이메일] 권한 없음"}]}


def test_deep_health_words_match_the_status():
    from src import order_webhook as wh
    rows = wh._deep_health_public({"checks": [{"name": "kakao_login", "status": s, "detail": "x"} for s in ("active", "missing", "ok", "new")]})
    assert [c["detail"] for c in rows["checks"]] == ["정상", "설정 안 됨", "정상", "확인 필요"]


def test_deep_health_stays_filtered_when_a_part_breaks(client, monkeypatch):
    from src import order_webhook as wh

    def boom():
        raise RuntimeError("x")
    monkeypatch.setattr(wh, "_deep_health_ticks", boom)
    body = client.get("/health/deep").get_json()
    assert body["checks"] and body["status"] and "external_apis" not in body
    _admin(client)
    assert client.get("/health/deep").get_json()["external_apis"]


def test_deep_health_anonymous_vs_admin(client):
    anon = client.get("/health/deep")
    body = anon.get_json()
    assert anon.status_code == 200 and {"status", "checks", "ticks", "instance"} <= set(body)
    assert "external_apis" not in body
    assert all(set(c) == {"name", "status", "detail"} for c in body["checks"])
    _admin(client)
    assert client.get("/health/deep").get_json()["external_apis"]["apis"]
