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
   닫힌 사람의 화면에는 그 입구로 가는 버튼 · 양식 · 메뉴도 없다(403뿐인 죽은 버튼 금지).
5. 계정 삭제 요청에는 로그인 이메일(`user_email`)이 실린다.
6. 소셜 프로바이더가 「확인 안 됨」이라고 표시한 주소는 권한도 계정 연결도 주지 않는다.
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

    def _no_dns(host, *_a, **_k):                                # 이름 풀이도 밖으로 나가는 요청이다
        raise socket.gaierror(f"dns blocked in test: {host}")
    monkeypatch.setattr(socket, "getaddrinfo", _no_dns)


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


def _a_method(rule) -> str:
    return "GET" if "GET" in rule.methods else sorted(rule.methods - {"HEAD", "OPTIONS"})[0]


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
    for ep in ("sourcing_registry_recollect", "sourcing_my_sources_diagnose", "pricing_history",
               "pricing_history_rollback", "sourcing_watches", "sourcing_watches_add",
               "sourcing_watches_delete", "sourcing_watches_run", "sourcing_candidates",
               "sourcing_candidate_approve", "sourcing_candidate_reject",
               "sourcing_candidates_bulk_approve", "sourcing_candidate_publish",
               "ai_budget", "collect_save"):
        assert "seller_console." + ep in V.CONSOLE_OWNER_STORE_ENDPOINTS
    for ep in ("pricing_rules", "pricing_fx_impact", "pricing_fx_impact_reprice", "pricing_competitors",
               "pricing_competitors_create", "discovery", "discovery_run", "discovery_keywords",
               "marketing_campaigns", "marketing_campaigns_approve"):
        assert "seller_console." + ep not in V.CONSOLE_OWNER_STORE_ENDPOINTS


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
    r = c.get("/seller/pricing/history", headers={"Accept": "text/html"})
    assert r.status_code == 403 and 'data-role="forbidden"' in r.get_data(as_text=True)
    for path in ("/seller/pricing/rules", "/seller/pricing/competitors", "/seller/pricing/fx-impact",
                 "/seller/discovery", "/seller/marketing/campaigns"):
        assert c.get(path, headers={"Accept": "text/html"}).status_code == 200, path
    r = c.get("/seller/sourcing/my-sources?format=json")                  # 소싱처는 셀러 자기 목록이 있다(아직 비어 있다)
    assert r.status_code == 200 and r.get_json() == {"ok": True, "sources": []}


def test_owner_reaches_every_owner_store_view(app, auth_on, monkeypatch):
    reached = _spy_views(app, monkeypatch, auth_on.CONSOLE_OWNER_STORE_ENDPOINTS)
    c = app.test_client()
    _as(c, _owner_uid(), "", "admin")
    for rule in _rules(app, auth_on):
        assert c.open(_path(rule), method=_a_method(rule), json={}).status_code == 204, rule.rule
    assert set(reached) == set(auth_on.CONSOLE_OWNER_STORE_ENDPOINTS)


def test_auth_off_without_identity_is_unchanged(app, auth_off, monkeypatch):
    reached = _spy_views(app, monkeypatch, auth_off.CONSOLE_OWNER_STORE_ENDPOINTS)
    c = app.test_client()
    for rule in _rules(app, auth_off):
        assert c.open(_path(rule), method=_a_method(rule), json={}).status_code == 204, rule.rule
    assert set(reached) == set(auth_off.CONSOLE_OWNER_STORE_ENDPOINTS)


def test_fresh_seller_cannot_write_the_owner_source_registry(app, auth_on, monkeypatch):
    from src.seller_console import my_sources_store as mss
    wrote = []
    for name in ("add_source", "remove_source", "touch_source", "update_last_collect", "save_diagnosis"):
        monkeypatch.setattr(mss, name, lambda *a, _n=name, **k: wrote.append(_n) or {})
    monkeypatch.setattr(mss.MySourcesStore, "add", lambda self, *a, **k: wrote.append("add"))
    monkeypatch.setattr(mss.MySourcesStore, "remove", lambda self, *a, **k: wrote.append("remove") or True)
    from src.seller_console import own_sources
    monkeypatch.setattr(own_sources, "probe_collectability", lambda v: {"status": "open", "adapter_name": "generic_og"})
    monkeypatch.setattr(auth_on, "_register_discovery_candidate_from_collection", lambda *a, **k: wrote.append("candidate"))
    c = app.test_client()
    _as(c, _STRANGER, "fresh@seller.invalid")
    assert c.post("/seller/sourcing/my-sources/add", json={"domain": "mine.invalid"}).status_code == 200
    assert c.post("/seller/sourcing/my-sources/remove", json={"domain": "owner-shop.invalid"}).get_json() == {"ok": False}
    for action in ("remove", "touch", "add", "other"):
        assert c.post("/seller/sourcing/my-sources", data={"action": action, "domain": "owner-shop.invalid"}).status_code == 302
    assert c.post("/seller/sourcing/registry/add", json={"url": "mine.invalid"}).status_code == 200
    assert c.post("/seller/sourcing/registry/mine.invalid/recollect").status_code == 403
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
        # 12-31 사용성 3차(42): 일반 판매자에게는 기술 원문 자체를 보내지 않는다 — 쉬운 한 줄만 간다.
        assert "WP 관리자" not in str(r.get_json()) and "판매자센터에서 발급받은 키를 입력해 주세요." in str(r.get_json())

    _as(c, _owner_uid(), "", "admin")
    assert host in str(c.get("/seller/markets/integration-diagnostics").get_json())


def test_account_delete_request_carries_the_login_email(app, auth_on, monkeypatch):
    from src.services import account_delete as AD
    seen = []
    monkeypatch.setattr(AD, "request", lambda uid, email, reason: seen.append((uid, email, reason)) or {"id": "req-1"})
    monkeypatch.setattr(AD, "pending_for", lambda _uid: None)
    c = app.test_client()
    _as(c, _STRANGER, "fresh@seller.invalid")                            # 로그인이 넣는 키는 `user_email` 뿐이다

    assert c.get("/seller/me/delete").status_code == 200
    r = c.post("/seller/me/delete", json={"confirm": AD.CONFIRM_WORD, "reason": "그만 씀"})
    assert r.status_code == 200 and r.get_json()["ok"] is True
    assert seen == [(_STRANGER, "fresh@seller.invalid", "그만 씀")]


# ── 6. 셀러 칸 없는 시트는 남 셀러 요청에 열리지 않는다 ─────────────────────────────

#: 오너 한 벌짜리 시트(셀러 칸 없음) — 공유 사용자가 아닌 셀러의 요청이 이 이름을 열면 안 된다.
_OWNER_ONLY_SHEETS = {"discovery_keywords", "discovery_candidates", "my_sources", "pricing_rules", "price_history",
                      "competitor_prices", "competitor_targets", "sourcing_watches", "ai_spend", "fx_history"}
_SENTINEL = "OWNERROWZQ"


class _Row(dict):
    """어떤 칸을 물어도 표식을 돌려주는 줄 — 화면 어디에 실려도 잡힌다."""

    def get(self, key, default=None):
        return f"{_SENTINEL}_{key}"

    def __getitem__(self, key):
        return f"{_SENTINEL}_{key}"

    def __contains__(self, key):
        return True


class _Sheet:
    def __init__(self, title, ops):
        self.title, self._ops, self.row_count, self.col_count, self.id = title, ops, 1000, 26, 1

    def _note(self, op):
        from flask import has_request_context, request
        self._ops.append((op, self.title, request.endpoint if has_request_context() else ""))

    def get_all_records(self, *a, **k):
        self._note("read")
        return [_Row(domain=f"{_SENTINEL}.example", keyword=f"{_SENTINEL}_keyword")]

    def get_all_values(self, *a, **k):
        self._note("read")
        return [["domain", "keyword", "status"], [f"{_SENTINEL}.example", f"{_SENTINEL}_keyword", "pending"]]

    def row_values(self, *a, **k):
        self._note("read")
        return ["domain", "keyword", "status"]

    def col_values(self, *a, **k):
        self._note("read")
        return ["keyword", f"{_SENTINEL}_keyword"]

    def find(self, *a, **k):
        self._note("read")
        return None

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def _write(*a, **k):
            self._note("write:" + name)
        return _write


class _Book:
    def __init__(self, ops):
        self._ops = ops

    def worksheet(self, name):
        return _Sheet(name, self._ops)

    def add_worksheet(self, title, **k):
        self._ops.append(("write:add_worksheet", title, ""))
        return _Sheet(title, self._ops)

    def worksheets(self):
        return []


class _SheetClient:
    def __init__(self, ops):
        self._ops = ops

    def open_by_key(self, _key):
        return _Book(self._ops)

    open = open_by_url = open_by_key


@pytest.fixture
def owner_sheets(monkeypatch):
    """구글 시트 클라이언트 대역 — 어떤 시트를 누가(어느 입구가) 열었는지 적는다. 네트워크 0."""
    import gspread
    import src.utils.sheets as sheets
    import src.discovery.scout as scout
    ops = []
    monkeypatch.setenv("GOOGLE_SHEET_ID", "fake-owner-sheet")
    monkeypatch.setattr(scout, "_SHEET_ID", "fake-owner-sheet")
    monkeypatch.setattr(scout, "_DRY_RUN", False, raising=False)
    monkeypatch.setattr(gspread, "authorize", lambda *a, **k: _SheetClient(ops))
    monkeypatch.setattr(sheets, "_service_account", lambda: _SheetClient(ops))
    return ops


_DISCOVERY_CALLS = [
    ("GET", "/seller/discovery", None), ("GET", "/seller/discovery/keywords", None),
    ("POST", "/seller/discovery/keywords/add", {"keyword": "probe-keyword"}),
    ("POST", "/seller/discovery/keywords/remove", {"keyword": _SENTINEL + "_keyword"}),
    ("POST", "/seller/discovery/approve", {"domain": _SENTINEL.lower() + ".example"}),
    ("POST", "/seller/discovery/reject", {"domain": _SENTINEL.lower() + ".example"}),
    ("POST", "/seller/discovery/run", {}),
]


def test_fresh_seller_cannot_read_or_write_the_owner_discovery_sheets(app, auth_on, owner_sheets, monkeypatch):
    """발굴 키워드 · 후보 시트는 셀러 칸이 없는 오너 한 벌 — 새 셀러는 자기 `own_discovery`만 쓰고 오너 시트는 열지 않는다."""
    monkeypatch.setenv("ADAPTER_DRY_RUN", "0")
    from src.db import image_translate_queue_pg as st
    mem = {}
    monkeypatch.setattr(st, "state_get", lambda k: mem.get(k))
    monkeypatch.setattr(st, "state_update", lambda k, fn: (mem.__setitem__(k, fn(mem.get(k) or {})), mem[k])[1])
    c = app.test_client()
    _as(c, _STRANGER, "fresh@seller.invalid")
    expected = {
        ("GET", "/seller/discovery"): 200,
        ("GET", "/seller/discovery/keywords"): 200,
        ("POST", "/seller/discovery/keywords/add"): 200,
        ("POST", "/seller/discovery/keywords/remove"): 409,
        ("POST", "/seller/discovery/approve"): 409,
        ("POST", "/seller/discovery/reject"): 409,
        ("POST", "/seller/discovery/run"): 502,
    }
    for method, path, body in _DISCOVERY_CALLS:
        r = c.open(path, method=method, **({} if body is None else {"json": body}))
        assert r.status_code == expected[(method, path)], (method, path, r.status_code)
        assert _SENTINEL not in r.get_data(as_text=True)
    assert owner_sheets == []                                             # 시트를 열지도 않았다

    # 소싱 허브는 열리지만(셀러 화면) 오너 후보 시트는 읽지 않는다
    r = c.get("/seller/sourcing")
    assert r.status_code == 200 and _SENTINEL not in r.get_data(as_text=True)
    assert not [op for op in owner_sheets if op[1] in _OWNER_ONLY_SHEETS], owner_sheets


def test_owner_still_reads_the_discovery_sheets(app, auth_on, owner_sheets):
    c = app.test_client()
    _as(c, _owner_uid(), "", "admin")
    r = c.get("/seller/discovery/keywords")
    assert r.status_code == 200 and _SENTINEL + "_keyword" in r.get_data(as_text=True)
    assert ("read", "discovery_keywords", "seller_console.discovery_keywords") in owner_sheets
    owner_sheets.clear()
    assert c.get("/seller/sourcing").status_code == 200
    assert [op for op in owner_sheets if op[1] == "discovery_candidates"]


def test_no_console_request_of_a_fresh_seller_opens_an_owner_only_sheet(app, auth_on, owner_sheets):
    """전수 — 남 셀러로 `/seller` 라우트 전부(GET · 빈 JSON 쓰기)를 불러도 오너 한 벌짜리 시트는 열리지 않고 표식도 화면에 없다.

    셀러 칸이 있는 시트(요금제 · 금지어 · 통관번호 …)는 열려도 된다 — 새 오너 저장소가 생기면 `_OWNER_ONLY_SHEETS`에 더한다."""
    c = app.test_client()
    _as(c, _STRANGER, "fresh@seller.invalid")
    shown = []
    for rule in sorted(app.url_map.iter_rules(), key=lambda r: r.rule):
        if not (rule.rule == "/seller" or rule.rule.startswith("/seller/")) or rule.endpoint.endswith(".static"):
            continue
        path = rule.build({a: (1 if type(rule._converters.get(a)).__name__ in ("IntegerConverter", "FloatConverter") else "zz9")
                           for a in rule.arguments}, append_unknown=False)[1]
        for method in sorted(rule.methods - {"HEAD", "OPTIONS"}):
            _as(c, _STRANGER, "fresh@seller.invalid")                     # 로그아웃 같은 입구가 세션을 지워도 다음 요청은 다시 그 셀러
            r = c.open(path, method=method, **({} if method == "GET" else {"json": {}}))
            if _SENTINEL.encode() in r.get_data():
                shown.append((method, rule.rule))
    opened = sorted({(op[1], op[2]) for op in owner_sheets if op[1] in _OWNER_ONLY_SHEETS})
    assert opened == [] and shown == []


# ── 7. 닫힌 사람에게 죽은 버튼을 보이지 않는다 ──────────────────────────────────

_STORE_MENU = ()
_OWN_SELLER_MENU = (
    "/seller/sourcing#registryDomainInput",
    "/seller/pricing/rules",
    "/seller/pricing/competitors",
    "/seller/pricing/fx-impact",
    "/seller/discovery",
    "/seller/marketing/campaigns",
)


def _paid(monkeypatch):
    """유료(plus) 셀러 — 고급 메뉴가 열린 사람."""
    from src.seller_console import billing_store
    acct = {"plan": "plus", "token_balance": 0}
    monkeypatch.setattr(billing_store, "get_account", lambda _sid: dict(acct))
    monkeypatch.setattr(billing_store, "get_account_view", lambda _sid: dict(acct), raising=False)


def test_menu_does_not_offer_owner_store_screens_to_a_paying_seller(app, auth_on, monkeypatch):
    """유료 셀러에게는 셀러별 저장소로 분리된 메뉴 6개가 모두 보이고 200으로 열린다."""
    _paid(monkeypatch)
    c = app.test_client()
    _as(c, "u_paid_seller_1224", "paid@seller.invalid")
    html = c.get("/seller/dashboard").get_data(as_text=True)
    assert 'href="/seller/settlement"' in html                           # 고급 메뉴는 열려 있다(유료)
    for href in _OWN_SELLER_MENU:
        assert f'href="{href}"' in html, href
        if "#" not in href:
            assert c.get(href, headers={"Accept": "text/html"}).status_code == 200, href

    _as(c, _owner_uid(), "", "admin")
    html = c.get("/seller/dashboard").get_data(as_text=True)
    for href in _OWN_SELLER_MENU:
        assert f'href="{href}"' in html, href


def test_every_menu_entry_of_an_owner_store_screen_is_marked(app, V):
    """메뉴 표(`nav.GROUPS`)에서 오너 저장소 입구로 가는 줄은 전부 `store` 표시가 있다 — 새 줄이 죽은 링크로 남지 않게."""
    from src.seller_console import nav
    adapter = app.url_map.bind("localhost")
    for group in nav.GROUPS:
        for item in group["items"]:
            path = item["href"].split("#")[0].split("?")[0]
            endpoint = adapter.match(path, method="GET")[0]
            if endpoint in V.CONSOLE_OWNER_STORE_ENDPOINTS:
                assert item.get("store") or item.get("owner") or item.get("admin"), item["href"]
    seller_hrefs = {i["href"] for g in nav.tree("/seller/dashboard", owner_ok=False, is_admin=False, shared=False, advanced=True) for i in g["items"]}
    assert set(_OWN_SELLER_MENU) <= seller_hrefs


def test_collect_and_sourcing_screens_do_not_offer_owner_store_controls_to_a_fresh_seller(app, auth_on, monkeypatch):
    """P1 — 「내 상품에 저장」 버튼 · 소싱처 등록 양식이 남 셀러에게 보였고, 누르면 늘 403이었다."""
    _plant_owner_sources(monkeypatch)
    c = app.test_client()
    _as(c, _STRANGER, "fresh@seller.invalid")
    collect = c.get("/seller/collect").get_data(as_text=True)
    assert 'id="saveBtn"' not in collect and 'id="uploadBtn"' in collect  # 등록 버튼은 그대로
    assert 'href="/seller/sourcing#registryDomainInput"' in collect        # 자기 소싱처 목록이 있다
    hub = c.get("/seller/sourcing").get_data(as_text=True)
    assert 'action="/seller/sourcing/my-sources"' in hub and 'id="saveToRegistryBtn"' in hub
    assert 'class="sh-act registry-recollect-btn"' not in hub and 'class="sh-act registry-diag-btn"' not in hub
    assert 'id="shQuick"' in hub                                          # 주소로 바로 수집은 그대로

    _as(c, _owner_uid(), "", "admin")
    collect = c.get("/seller/collect").get_data(as_text=True)
    assert 'id="saveBtn"' in collect and 'href="/seller/sourcing#registryDomainInput"' in collect
    hub = c.get("/seller/sourcing").get_data(as_text=True)
    assert 'action="/seller/sourcing/my-sources"' in hub and 'id="saveToRegistryBtn"' in hub


def test_auth_off_session_keeps_every_owner_store_screen(app, auth_off, monkeypatch):
    """P1 — 인증을 끈 모드(개발 · 화면 비교)는 세션이 있어도 예전 그대로다: 오너 저장소 닫힘은 인증 ON에서만 산다."""
    reached = _spy_views(app, monkeypatch, auth_off.CONSOLE_OWNER_STORE_ENDPOINTS)
    c = app.test_client()
    _as(c, "u_ab_admin", "ab-admin@example.invalid", "admin")
    for rule in _rules(app, auth_off):
        assert c.open(_path(rule), method=_a_method(rule), json={}).status_code == 204, rule.rule
    assert set(reached) == set(auth_off.CONSOLE_OWNER_STORE_ENDPOINTS)
    monkeypatch.undo()
    monkeypatch.setattr(auth_off, "_AUTH_ENABLED", False)
    html = c.get("/seller/collect").get_data(as_text=True)
    assert 'id="saveBtn"' in html


# ── 8. 프로바이더가 미확인이라고 한 주소 ────────────────────────────────────────

class _FakeProvider:
    name = "kakao"

    def __init__(self, info):
        self._info = info

    def exchange_code(self, code, redirect_uri):
        return {"access_token": "fake-token"}

    def get_user_info(self, access_token):
        return dict(self._info)


def _social_login(app, monkeypatch, info):
    from src.auth import views as AV
    monkeypatch.setattr(AV, "_get_provider", lambda _p: _FakeProvider(info))
    c = app.test_client()
    with c.session_transaction() as s:
        s["oauth_state_kakao"] = "st-1"
    r = c.get("/auth/kakao/callback?state=st-1&code=c-1")
    assert r.status_code == 302
    return c


@pytest.mark.parametrize("listed_as", ["ADMIN_EMAILS", "FAMILY_EMAILS"])
def test_social_login_with_an_address_the_provider_marks_unverified_gets_nothing(app, auth_on, monkeypatch, listed_as):
    """P2 — 프로바이더가 준 주소면 무조건 「확인된 주소」로 믿었다. 미확인 표시가 붙은 주소는 없는 것으로 본다."""
    monkeypatch.setenv(listed_as, "boss@owner.invalid")
    c = _social_login(app, monkeypatch, {"provider": "kakao", "provider_user_id": "990011", "name": "낯선 사람",
                                         "email": "boss@owner.invalid", "email_verified": False})
    sess = _sess(c)
    assert sess["user_role"] == "seller" and sess.get("user_email", "") == ""
    assert not _admin(sess) and _shared(sess["user_id"]) == ""
    assert c.get("/seller/pricing/history", headers={"Accept": "text/html"}).status_code == 403

    # 프로바이더가 확인했다고 한(또는 표시가 없는) 주소는 예전 그대로
    for flag in (True, None):
        info = {"provider": "kakao", "provider_user_id": f"77{flag}", "name": "주인", "email": "boss@owner.invalid"}
        if flag is not None:
            info["email_verified"] = flag
        from src.auth import user_store
        from src.db import user_identities_pg as ident
        ident.reset_for_tests()
        try:
            user_store.get_store().reset_for_tests()
        except AttributeError:
            pass
        sess = _sess(_social_login(app, monkeypatch, info))
        assert sess["user_email"] == "boss@owner.invalid"
        assert (_admin(sess) if listed_as == "ADMIN_EMAILS" else _shared(sess["user_id"]) == "FAMILY_EMAILS"), flag


def test_unverified_social_address_does_not_link_to_an_existing_account(app, auth_on, monkeypatch):
    """미확인 주소로는 같은 주소의 기존 계정에 소셜 로그인을 붙이지 않는다(남의 계정에 들어가는 길)."""
    _signup(app.test_client(), "victim@example.invalid")
    from src.auth import password_accounts as accounts
    victim = accounts.find("victim@example.invalid")["user_id"]
    c = _social_login(app, monkeypatch, {"provider": "kakao", "provider_user_id": "990022", "name": "낯선 사람",
                                         "email": "victim@example.invalid", "email_verified": False})
    sess = _sess(c)
    assert sess["user_id"] and sess["user_id"] != victim and sess.get("user_email", "") == ""


def test_providers_report_the_verification_flag(monkeypatch):
    import requests
    from src.auth.providers.google import GoogleProvider
    from src.auth.providers.kakao import KakaoProvider

    class _Resp:
        def __init__(self, body):
            self._body = body

        def raise_for_status(self):
            return None

        def json(self):
            return self._body

    def _kakao(**flags):
        monkeypatch.setattr(requests, "get", lambda *a, **k: _Resp({"id": 1, "kakao_account": {"email": "a@b.invalid", **flags}}))
        return KakaoProvider().get_user_info("t")["email_verified"]

    assert _kakao(is_email_valid=False, is_email_verified=False) is False
    assert _kakao(is_email_valid=True, is_email_verified=False) is False
    assert _kakao(is_email_valid=True, is_email_verified=True) is True
    assert _kakao() is None

    def _google(**flags):
        monkeypatch.setattr(requests, "get", lambda *a, **k: _Resp({"sub": "1", "email": "a@b.invalid", **flags}))
        return GoogleProvider().get_user_info("t")["email_verified"]

    assert _google(email_verified=False) is False and _google(email_verified="false") is False
    assert _google(email_verified=True) is True and _google() is None


# ── 9. 권한 주소의 가입 거절은 갈 길을 말한다 ──────────────────────────────────

def test_refused_signup_names_a_way_in_and_reads_the_same_as_an_existing_account(app, monkeypatch):
    monkeypatch.setenv("FAMILY_EMAILS", "fam-new@example.invalid")
    refused = _signup(app.test_client(), "fam-new@example.invalid")
    _signup(app.test_client(), "plain@example.invalid")
    existing = _signup(app.test_client(), "plain@example.invalid")
    assert refused.status_code == existing.status_code == 409

    def _msg(resp):
        m = re.search(r"이미 가입된 이메일입니다[^<]*", resp.get_data(as_text=True))
        return m.group(0) if m else ""

    assert _msg(refused) and _msg(refused) == _msg(existing)             # 밖에서 가를 수 없다
    assert "구글" in _msg(refused) and "카카오" in _msg(refused)          # 비밀번호 계정이 없는 사람이 갈 길
