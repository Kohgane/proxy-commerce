"""가입 양식의 이메일은 권한을 주지 않는다 · 오너 한 벌짜리 저장소는 공유 사용자만.

배경(2026-12-24):
- `ADMIN_EMAILS` · `ADMIN_BOOTSTRAP_EMAIL` · `FAMILY_EMAILS` · 오너 로그인 주소는 그 주소의 주인에게 관리자 · 가족(오너 마켓 자격)
  권한을 준다. 비밀번호 가입은 주소 소유를 확인하지 않으므로(인증 메일 기본 끔) 낯선 사람이 그 주소를 **적기만 해도** 권한을 얻었다.
- 소싱처 등록소 · 가격 규칙 · 경쟁 가격 · 수집 결과 시트 저장은 셀러 칸이 없는 오너 한 벌 저장소인데 로그인한 누구나 읽고 썼다.
  진단 화면 둘은 새 셀러에게 오너 가게 이름 · 자체몰 주소를 보였다.

계약:
1. 권한이 걸린 주소로는 비밀번호 가입이 안 된다 — 응답은 「이미 가입된 이메일」과 같다.
2. 규칙 뒤에 만든 미인증 비밀번호 계정은 그 주소가 목록에 올라도 일반 셀러다. 메일함을 확인하면(비밀번호 재설정 링크) 권한이 열린다.
3. 인증된 계정 · 규칙 이전 계정 · 소셜 로그인 · 정본 오너 user_id 는 예전 그대로다.
4. 공유 사용자가 아닌 셀러는 오너 저장소 입구에서 403, 화면에는 오너 저장소의 내용이 없다. 오너 · 인증 꺼진 개발은 그대로.
5. 계정 삭제 요청에는 로그인 이메일(`user_email`)이 실린다.
"""
import re
import socket

import pytest

_PW = "correct-horse-battery"
_STRANGER = "u_fresh_seller_1224"
_OLD = "2000-01-01T00:00:00+00:00"        # 이 뒤에 만든 계정은 전부 「규칙 뒤」
_FUTURE = "2999-01-01T00:00:00+00:00"     # 지금 만드는 계정도 「규칙 이전」


@pytest.fixture
def no_net(monkeypatch):
    def _blocked(*_a, **_k):
        raise OSError("network blocked in test")
    monkeypatch.setattr(socket.socket, "connect", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)


@pytest.fixture
def app(no_net, monkeypatch):
    from src.order_webhook import app as _app
    from src.auth import password_accounts as accounts
    from src.db import user_identities_pg as ident
    from src.seller_console import market_credentials as mc
    _app.config["TESTING"] = True
    for k in ("ADMIN_EMAILS", "ADMIN_BOOTSTRAP_EMAIL", "FAMILY_EMAILS", "ADMIN_USER_IDS", "AUTH_REQUIRE_EMAIL_VERIFY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("AUTH_EMAIL_PROOF_SINCE", _OLD)
    monkeypatch.setattr("src.notifications.telegram.send_telegram", lambda *a, **k: True, raising=False)
    accounts.reset_for_tests()
    ident.reset_for_tests()
    mc._shared_cache.clear()
    yield _app
    accounts.reset_for_tests()
    ident.reset_for_tests()
    mc._shared_cache.clear()


@pytest.fixture
def V():
    from src.seller_console import views
    return views


@pytest.fixture
def auth_on(monkeypatch, V):
    monkeypatch.setattr(V, "_AUTH_ENABLED", True)
    return V


@pytest.fixture
def auth_off(monkeypatch, V):
    monkeypatch.setattr(V, "_AUTH_ENABLED", False)
    return V


def _signup(client, email, name="낯선 사람"):
    return client.post("/auth/signup", data={"email": email, "password": _PW, "name": name})


def _login(client, email, password=_PW):
    return client.post("/auth/login", data={"email": email, "password": password})


def _sess(client) -> dict:
    with client.session_transaction() as s:
        return dict(s)


def _as(client, uid, email="", role="seller"):
    with client.session_transaction() as s:
        s.clear()
        s["user_id"] = uid
        s["user_email"] = email
        s["user_role"] = role


def _owner_uid() -> str:
    from src.auth.identity import OWNER_USER_ID
    return OWNER_USER_ID


def _shared(uid) -> str:
    from src.seller_console import market_credentials as mc
    mc._shared_cache.clear()
    return mc.seller_shared_reason(uid)


def _admin(sess) -> bool:
    from src.auth.admin_resolver import is_admin_session
    return bool(is_admin_session(sess)[0])


# ── 1. 권한이 걸린 주소로는 비밀번호 가입이 안 된다 ────────────────────────────────

@pytest.mark.parametrize("env", ["ADMIN_EMAILS", "ADMIN_BOOTSTRAP_EMAIL", "FAMILY_EMAILS"])
def test_password_signup_with_a_listed_address_is_refused_like_an_existing_account(app, monkeypatch, env):
    from src.auth import password_accounts as accounts
    listed, taken = "boss@listed.invalid", "taken@plain.invalid"
    monkeypatch.setenv(env, f"someone@else.invalid, {listed.upper()}")
    assert _signup(app.test_client(), taken).status_code == 302          # 진짜 「이미 가입된」 계정 하나

    real = _signup(app.test_client(), taken)
    c = app.test_client()
    got = _signup(c, listed)

    assert (got.status_code, real.status_code) == (409, 409)
    assert got.get_data(as_text=True).replace(listed, "@") == real.get_data(as_text=True).replace(taken, "@")
    assert accounts.find(listed) is None                                 # 계정이 생기지 않았다
    assert not _sess(c).get("user_id")                                   # 로그인도 안 됐다


def test_password_signup_with_an_owner_login_address_is_refused(app):
    from src.auth import password_accounts as accounts
    from src.auth.identity import OWNER_LOGINS
    for _prov, mail in OWNER_LOGINS:
        c = app.test_client()
        assert _signup(c, mail).status_code == 409
        assert accounts.find(mail) is None and not _sess(c).get("user_id")


def test_signup_never_hands_out_the_admin_role(app):
    c = app.test_client()
    assert _signup(c, "new@plain.invalid").status_code == 302
    assert _sess(c)["user_role"] == "seller"


# ── 2. 규칙 뒤에 만든 미인증 계정 — 목록에 올라도 일반 셀러 ─────────────────────────

def test_unverified_account_gets_nothing_when_its_address_is_listed_later(app, monkeypatch):
    mail = "squatter@later.invalid"
    assert _signup(app.test_client(), mail).status_code == 302           # 목록에 없을 때 가입(주소 확인 없음)
    for env in ("ADMIN_EMAILS", "ADMIN_BOOTSTRAP_EMAIL", "FAMILY_EMAILS"):
        monkeypatch.setenv(env, mail)

    c = app.test_client()
    assert _login(c, mail).status_code == 302
    sess = _sess(c)
    assert sess["user_role"] == "seller"
    assert not _admin(sess)
    with app.test_request_context():
        from flask import session
        session.update(sess)
        assert _shared(sess["user_id"]) == ""                            # 오너 마켓 자격 아님
        from src.seller_console.market_pick import session_is_shared
        assert session_is_shared() is False
    assert _shared(sess["user_id"]) == ""                                # 요청 밖(잡 주인 판정)에서도


def test_unverified_owner_login_address_does_not_resolve_to_the_owner(app):
    """정체성 표가 그 주소를 오너로 알고 있어도, 미인증 비밀번호 계정의 세션 이메일은 열쇠가 아니다."""
    from src.auth import password_accounts as accounts
    from src.auth.identity import OWNER_LOGINS
    from src.db import user_identities_pg as ident
    mail = OWNER_LOGINS[1][1]
    ident.register("google", mail, _owner_uid())
    accounts.create(user_id="u_squat_owner_mail", email=mail, password_hash="x:y", role="seller")
    assert not _admin({"user_id": "u_squat_owner_mail", "user_email": mail, "user_role": "seller"})


def test_proving_the_mailbox_by_password_reset_opens_the_privileges(app, monkeypatch):
    from src.auth import password_accounts as accounts
    mail = "family@later.invalid"
    assert _signup(app.test_client(), mail).status_code == 302
    monkeypatch.setenv("FAMILY_EMAILS", mail)
    monkeypatch.setenv("ADMIN_EMAILS", mail)
    monkeypatch.setattr("src.notifications.email_resend.send_email", lambda **_k: True)

    c = app.test_client()
    assert c.post("/auth/forgot", data={"email": mail}).status_code == 200
    token = accounts.find(mail)["reset_token"]
    assert token
    assert c.post("/auth/reset", data={"token": token, "password": "new-" + _PW, "confirm": "new-" + _PW}).status_code == 200
    assert accounts.find(mail)["email_verified"] is True

    assert _login(c, mail, "new-" + _PW).status_code == 302
    sess = _sess(c)
    assert sess["user_role"] == "admin" and _admin(sess)
    with app.test_request_context():
        from flask import session
        session.update(sess)
        assert _shared(sess["user_id"]) == "FAMILY_EMAILS"


def test_proof_check_closes_when_the_account_store_cannot_be_read(app, monkeypatch):
    from src.auth import email_proof
    from src.db import password_accounts_pg as store

    def _down(_mail):
        raise RuntimeError("store down")
    monkeypatch.setattr(store, "get_by_email", _down)
    assert email_proof.email_proven("anyone@x.invalid") is False
    assert email_proof.email_proven("") is False


# ── 3. 확인된 사람은 예전 그대로 ──────────────────────────────────────────────

def test_verified_admin_still_resolves_as_admin(app, monkeypatch):
    from src.auth import password_accounts as accounts
    from src.auth.views import _hash_password
    mail = "admin@verified.invalid"
    monkeypatch.setenv("ADMIN_EMAILS", mail)
    monkeypatch.setenv("FAMILY_EMAILS", mail)
    accounts.create(user_id="u_verified_admin", email=mail, password_hash=_hash_password(_PW), role="admin",
                    email_verified=True)

    c = app.test_client()
    assert _login(c, mail).status_code == 302
    sess = _sess(c)
    assert sess["user_id"] == "u_verified_admin" and sess["user_role"] == "admin"
    from src.auth.admin_resolver import is_admin_session
    assert is_admin_session(sess) == (True, "session_role")
    assert is_admin_session(dict(sess, user_role="seller")) == (True, "ADMIN_EMAILS")   # 세션 role이 낡아도
    with app.test_request_context():
        from flask import session
        session.update(sess)
        assert _shared("u_verified_admin") == "FAMILY_EMAILS"


def test_accounts_made_before_the_rule_keep_working_unverified(app, monkeypatch):
    """인증 메일은 기본이 꺼져 있었다 — 오너가 확인한 기존 계정은 미인증이어도 닫히지 않는다."""
    mail = "family@old.invalid"
    assert _signup(app.test_client(), mail).status_code == 302
    monkeypatch.setenv("AUTH_EMAIL_PROOF_SINCE", _FUTURE)                # 이 계정은 「규칙 이전」
    monkeypatch.setenv("ADMIN_EMAILS", mail)
    monkeypatch.setenv("FAMILY_EMAILS", mail)

    c = app.test_client()
    assert _login(c, mail).status_code == 302
    sess = _sess(c)
    assert sess["user_role"] == "admin" and _admin(dict(sess, user_role="seller"))
    with app.test_request_context():
        from flask import session
        session.update(sess)
        assert _shared(sess["user_id"]) == "FAMILY_EMAILS"


def test_social_login_identity_keeps_admin_and_family(app, monkeypatch):
    """비밀번호 계정이 없는 사람(소셜 · 메일 링크) — 프로바이더가 주소를 확인했다."""
    mail = "kakao@family.invalid"
    monkeypatch.setenv("ADMIN_EMAILS", mail)
    monkeypatch.setenv("FAMILY_EMAILS", mail)
    sess = {"user_id": "u_social_family", "user_email": mail, "user_role": "seller"}
    assert _admin(sess)
    with app.test_request_context():
        from flask import session
        session.update(sess)
        assert _shared("u_social_family") == "FAMILY_EMAILS"


def test_owner_user_id_is_admin_and_shared_whatever_the_email_state(app):
    assert _admin({"user_id": _owner_uid(), "user_email": "", "user_role": "seller"})
    assert _shared(_owner_uid()) == "owner"


# ── 4. 오너 한 벌짜리 저장소 ───────────────────────────────────────────────────

def _rules(app, V):
    return [r for r in app.url_map.iter_rules() if r.endpoint in V.CONSOLE_OWNER_STORE_ENDPOINTS]


def _path(rule):
    return rule.build({a: "zz9" for a in rule.arguments}, append_unknown=False)[1]


def _spy_views(app, monkeypatch, endpoints):
    reached = []
    for ep in endpoints:
        monkeypatch.setitem(app.view_functions, ep, lambda _ep=ep, **_kw: (reached.append(_ep), ("", 204))[1])
    return reached


def test_owner_store_table_names_real_routes_with_reasons(app, V):
    endpoints = {r.endpoint for r in app.url_map.iter_rules()}
    for ep, reason in V.CONSOLE_OWNER_STORE_ENDPOINTS.items():
        assert ep in endpoints, f"표에 없는 라우트 이름: {ep}"
        assert isinstance(reason, str) and len(reason.strip()) >= 8
    assert not set(V.CONSOLE_OWNER_STORE_ENDPOINTS) & (set(V.CONSOLE_PUBLIC_ENDPOINTS) | set(V.CONSOLE_SELF_AUTH_ENDPOINTS))
    for ep in ("sourcing_my_sources_add", "sourcing_my_sources_remove", "sourcing_registry_add", "pricing_rules",
               "pricing_rules_create", "pricing_rules_reorder", "pricing_competitors", "pricing_competitors_create",
               "pricing_competitors_monitor_now", "pricing_history_rollback", "collect_save"):
        assert "seller_console." + ep in V.CONSOLE_OWNER_STORE_ENDPOINTS


def test_fresh_seller_never_reaches_an_owner_store_view(app, auth_on, monkeypatch):
    reached = _spy_views(app, monkeypatch, auth_on.CONSOLE_OWNER_STORE_ENDPOINTS)
    c = app.test_client()
    _as(c, _STRANGER, "fresh@seller.invalid")
    rules = _rules(app, auth_on)
    assert len(rules) == len(auth_on.CONSOLE_OWNER_STORE_ENDPOINTS)
    for rule in rules:
        for method in sorted(rule.methods - {"HEAD", "OPTIONS"}):
            r = c.open(_path(rule), method=method, json={"domain": "x.invalid"}) if method != "GET" \
                else c.get(_path(rule))
            assert r.status_code == 403, (rule.rule, method, r.status_code)
            if method != "GET":
                body = r.get_json()
                assert body["ok"] is False and body["error"]
    assert reached == []


def test_fresh_seller_page_request_gets_the_existing_forbidden_page(app, auth_on):
    c = app.test_client()
    _as(c, _STRANGER, "fresh@seller.invalid")
    r = c.get("/seller/pricing/rules", headers={"Accept": "text/html"})
    assert r.status_code == 403 and 'data-role="forbidden"' in r.get_data(as_text=True)
    r = c.get("/seller/sourcing/my-sources?format=json")
    assert r.status_code == 403 and r.get_json()["ok"] is False


def test_owner_reaches_every_owner_store_view(app, auth_on, monkeypatch):
    reached = _spy_views(app, monkeypatch, auth_on.CONSOLE_OWNER_STORE_ENDPOINTS)
    c = app.test_client()
    _as(c, _owner_uid(), "", "admin")
    for rule in _rules(app, auth_on):
        method = "GET" if "GET" in rule.methods else "POST"
        assert c.open(_path(rule), method=method, json={}).status_code == 204, rule.rule
    assert set(reached) == set(auth_on.CONSOLE_OWNER_STORE_ENDPOINTS)


def test_auth_off_without_identity_is_unchanged(app, auth_off, monkeypatch):
    reached = _spy_views(app, monkeypatch, auth_off.CONSOLE_OWNER_STORE_ENDPOINTS)
    c = app.test_client()
    for rule in _rules(app, auth_off):
        method = "GET" if "GET" in rule.methods else "POST"
        assert c.open(_path(rule), method=method, json={}).status_code == 204, rule.rule
    assert set(reached) == set(auth_off.CONSOLE_OWNER_STORE_ENDPOINTS)


def test_fresh_seller_cannot_write_the_owner_source_registry(app, auth_on, monkeypatch):
    from src.seller_console import my_sources_store as mss
    wrote = []
    for name in ("add_source", "remove_source", "touch_source", "update_last_collect", "save_diagnosis"):
        monkeypatch.setattr(mss, name, lambda *a, _n=name, **k: wrote.append(_n) or {})
    monkeypatch.setattr(mss.MySourcesStore, "add", lambda self, *a, **k: wrote.append("add"))
    monkeypatch.setattr(mss.MySourcesStore, "remove", lambda self, *a, **k: wrote.append("remove") or True)
    c = app.test_client()
    _as(c, _STRANGER, "fresh@seller.invalid")
    assert c.post("/seller/sourcing/my-sources/add", json={"domain": "mine.invalid"}).status_code == 403
    assert c.post("/seller/sourcing/my-sources/remove", json={"domain": "owner-shop.invalid"}).status_code == 403
    assert c.post("/seller/sourcing/my-sources", data={"action": "remove", "domain": "owner-shop.invalid"}).status_code == 403
    assert c.post("/seller/sourcing/registry/add", json={"url": "mine.invalid"}).status_code == 403
    assert c.post("/seller/sourcing/my-sources/diagnose", json={"domain": "owner-shop.invalid", "scraped": {}}).status_code == 403
    assert wrote == []

    _as(c, _owner_uid(), "", "admin")
    assert c.post("/seller/sourcing/my-sources/remove", json={"domain": "owner-shop.invalid"}).get_json() == {"ok": True}
    assert wrote == ["remove"]


_SECRET_SOURCE = "owner-secret-source.invalid"


def _plant_owner_sources(monkeypatch):
    from src.seller_console import my_sources_store as mss
    rows = [{"domain": _SECRET_SOURCE, "label": "오너비밀소싱처", "diag_json": ""}]
    monkeypatch.setattr(mss, "list_sources", lambda: [dict(r) for r in rows])
    monkeypatch.setattr(mss, "list_sources_view", lambda: [dict(r) for r in rows])
    monkeypatch.setattr(mss, "count_view", lambda: 7)


@pytest.mark.parametrize("page", ["/seller/sourcing", "/seller/collect"])
def test_owner_source_names_show_only_to_shared_users(app, auth_on, monkeypatch, page):
    _plant_owner_sources(monkeypatch)
    c = app.test_client()
    _as(c, _STRANGER, "fresh@seller.invalid")
    r = c.get(page)
    assert r.status_code == 200
    body = r.get_data(as_text=True)
    assert _SECRET_SOURCE not in body and "오너비밀소싱처" not in body

    _as(c, _owner_uid(), "", "admin")
    r = c.get(page)
    assert r.status_code == 200 and _SECRET_SOURCE in r.get_data(as_text=True)


def _text(resp) -> str:
    body = re.sub(r"<script.*?</script>|<style.*?</style>", " ", resp.get_data(as_text=True), flags=re.S)
    return re.sub(r"<[^>]+>", " ", body)


def test_diagnostics_page_hides_owner_accounts_and_queues_from_a_fresh_seller(app, auth_on, monkeypatch):
    from src.pipeline import ops_snapshot
    from src.db import image_translate_queue_pg as st
    monkeypatch.setattr(ops_snapshot, "account_tiles", lambda: [
        {"account": "a", "label": "오너가게타일", "vendor_id": "V-OWNER-1", "connected": True, "note": "",
         "market": "coupang", "market_ko": "쿠팡"}])
    asked = []
    monkeypatch.setattr(st, "state_get", lambda k: asked.append(k) or {"at": "", "note": "OWNER-QUEUE-ROW"})

    c = app.test_client()
    _as(c, _STRANGER, "fresh@seller.invalid")
    r = c.get("/seller/diagnostics")
    assert r.status_code == 200
    text = _text(r)
    assert "오너가게타일" not in text and "V-OWNER-1" not in text and "OWNER-QUEUE-ROW" not in text
    assert "4계정" not in text
    assert not [k for k in asked if k.endswith(":last")]                 # 서버 큐 기록은 읽지도 않는다

    _as(c, _owner_uid(), "", "admin")
    text = _text(c.get("/seller/diagnostics"))
    assert "오너가게타일" in text and "4계정" in text


def test_integration_diagnostics_does_not_name_the_owner_shop_to_a_fresh_seller(app, auth_on, monkeypatch):
    from src.seller_console import market_integration_diagnostics as mid
    host = auth_on._OWNER_SHOP_HOST
    row = {"market": "woocommerce", "ok": False, "status": "token_missing", "summary": f"{host} → WP 관리자 → 키 생성",
           "steps": [{"step": "auth", "ok": False, "detail": f"{host} → WP 관리자"}]}
    monkeypatch.setattr(mid, "run_all_market_diagnostics", lambda: [dict(row)])
    monkeypatch.setattr(mid, "run_market_diagnostic", lambda _m: dict(row))

    c = app.test_client()
    _as(c, _STRANGER, "fresh@seller.invalid")
    got = c.get("/seller/markets/integration-diagnostics")
    one = c.post("/seller/markets/integration-diagnostics", json={"market": "woocommerce"})
    assert got.status_code == 200 and one.status_code == 200
    for r in (got, one):
        assert host not in r.get_data(as_text=True) and host not in str(r.get_json())
        assert "내 쇼핑몰" in str(r.get_json())

    _as(c, _owner_uid(), "", "admin")
    assert host in str(c.get("/seller/markets/integration-diagnostics").get_json())


def test_account_delete_request_carries_the_login_email(app, auth_on, monkeypatch):
    from src.services import account_delete as AD
    seen = []
    monkeypatch.setattr(AD, "request", lambda uid, email, reason: seen.append((uid, email, reason)) or {"id": "req-1"})
    monkeypatch.setattr(AD, "pending_for", lambda _uid: None)
    c = app.test_client()
    _as(c, _STRANGER, "fresh@seller.invalid")                            # 로그인이 넣는 키는 `user_email` 뿐이다

    assert "fresh@seller.invalid" in c.get("/seller/me/delete").get_data(as_text=True)
    r = c.post("/seller/me/delete", json={"confirm": AD.CONFIRM_WORD, "reason": "그만 씀"})
    assert r.status_code == 200 and r.get_json()["ok"] is True
    assert seen == [(_STRANGER, "fresh@seller.invalid", "그만 씀")]
