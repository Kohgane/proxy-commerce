"""계정 삭제 — 실제 로그인이 넣는 세션 키로 끝까지 돈다.

배경(2026-12-24): 로그인은 세션에 `user_id` · `user_email` 을 넣는다(`email` 이라는 키는 넣지 않는다). 삭제 화면과 관리자 실행 기록이
`email` 을 읽어 빈 값을 썼고, 이메일+비밀번호 계정은 실행 뒤에도 같은 비밀번호로 로그인됐다(계정 행이 다른 표에 산다).

계약:
1. 비밀번호 · 메일 링크 · 소셜 로그인 모두 세션 키는 `user_id` · `user_email` 이고, 삭제 화면에 그 주소가 보이며 요청 줄에 실린다.
2. 요청은 로그인한 본인 것만 선다 — 본문에 남의 값을 적어도 쓰지 않는다. 확인 낱말 없이는 서지 않는다.
3. 실행(관리자만)은 그 사람의 수집 상품 · 토큰 · 마켓 키 · 로그인 계정만 건드린다. 다른 셀러 것은 그대로다.
4. 실행 뒤 그 비밀번호 계정은 로그인되지 않는다. 다른 셀러는 그대로 로그인된다.
"""
import socket

import pytest

_PW = "correct-horse-battery"


class _MemUsers:
    """사용자 시트 대신 — 외부 저장소에 닿지 않는다."""

    def __init__(self):
        self.rows = {}

    def _live(self, u):
        return u if (u is not None and u.active) else None

    def find_by_email(self, email):
        return self._live(next((u for u in self.rows.values() if u.email == email), None))

    def find_by_id(self, user_id):
        return self._live(self.rows.get(user_id))

    def find_by_provider(self, provider, provider_user_id):
        return self._live(next((u for u in self.rows.values()
                                if any(a.get("provider") == provider and a.get("provider_user_id") == provider_user_id
                                       for a in u.social_accounts)), None))

    def create(self, user):
        self.rows[user.user_id] = user
        return user

    def update(self, user):
        self.rows[user.user_id] = user
        return True

    def link_social(self, user_id, acc):
        self.rows[user_id].social_accounts.append(acc)
        return True


class _Provider:
    is_configured = True

    def get_authorize_url(self, state, redirect_uri):
        return "https://provider.invalid/authorize"

    def exchange_code(self, code, redirect_uri):
        return {"access_token": "t"}

    def get_user_info(self, access_token):
        return {"provider_user_id": "social-1", "email": "social@example.test", "name": "S", "avatar_url": "",
                "email_verified": True}


@pytest.fixture
def env(monkeypatch, tmp_path):
    def _blocked(*_a, **_k):
        raise OSError("network blocked in test")
    monkeypatch.setattr(socket.socket, "connect", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)

    def _no_dns(host, *_a, **_k):
        raise socket.gaierror(f"dns blocked in test: {host}")
    monkeypatch.setattr(socket, "getaddrinfo", _no_dns)

    from src.order_webhook import app
    from src.auth import password_accounts as accounts, user_store
    from src.db import image_translate_queue_pg as st, user_identities_pg as ident
    from src.seller_console import market_credentials as mc, views as V
    app.config["TESTING"] = True
    for k in ("ADMIN_EMAILS", "ADMIN_BOOTSTRAP_EMAIL", "FAMILY_EMAILS", "ADMIN_USER_IDS", "AUTH_REQUIRE_EMAIL_VERIFY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("MAGIC_LINK_TOKENS_PATH", str(tmp_path / "ml.jsonl"))
    monkeypatch.setattr("src.notifications.telegram.send_telegram", lambda *a, **k: True, raising=False)
    monkeypatch.setattr(V, "_AUTH_ENABLED", True)
    users = _MemUsers()
    monkeypatch.setattr(user_store, "_store", users)
    orig_legacy = accounts._legacy_sheet_account
    monkeypatch.setattr(accounts, "_legacy_sheet_account", lambda email: None)
    state = {}
    monkeypatch.setattr(st, "state_get", lambda k: state.get(k))
    monkeypatch.setattr(st, "state_set", lambda k, v: state.__setitem__(k, v))
    keys = {}                                                    # seller_id → {market: {...}} — 파일에 쓰지 않는다
    monkeypatch.setattr(mc, "_load_all", lambda sid: dict(keys.get(sid) or {}))
    monkeypatch.setattr(mc, "delete", lambda sid, m: keys.get(sid, {}).pop(m, None) is not None)
    monkeypatch.setattr("src.auth.apple_tokens.revoke", lambda uid: {"step": "해당 없음"})
    accounts.reset_for_tests()
    ident.reset_for_tests()
    yield {"app": app, "users": users, "keys": keys, "state": state, "orig_legacy": orig_legacy}
    accounts.reset_for_tests()
    ident.reset_for_tests()


def _password(app, email):
    c = app.test_client()
    assert c.post("/auth/signup", data={"email": email, "password": _PW, "name": "셀러"}).status_code == 302
    c = app.test_client()
    assert c.post("/auth/login", data={"email": email, "password": _PW}).status_code == 302
    return c


def _magic(app, email):
    from src.auth.magic_link import issue_magic_link
    link = issue_magic_link(email)
    c = app.test_client()
    assert c.get("/" + link.split("://", 1)[1].split("/", 1)[1]).status_code == 302
    return c


def _social(app, monkeypatch):
    monkeypatch.setattr("src.auth.views._get_provider", lambda provider: _Provider())
    c = app.test_client()
    with c.session_transaction() as s:
        s["oauth_state_kakao"], s["oauth_next_kakao"] = "st", "/seller/dashboard"
    assert c.get("/auth/kakao/callback?code=x&state=st").status_code == 302
    return c


def _session(c):
    with c.session_transaction() as s:
        return dict(s)


def _admin(app):
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"], s["user_email"], s["user_role"] = "u_admin_del", "admin@example.test", "admin"
    return c


@pytest.mark.parametrize("how,email", [("password", "pw@example.test"), ("magic", "ml@example.test"),
                                       ("social", "social@example.test")])
def test_every_login_method_carries_the_address_into_the_request(env, monkeypatch, how, email):
    from src.services import account_delete as AD
    app = env["app"]
    c = {"password": lambda: _password(app, email), "magic": lambda: _magic(app, email),
         "social": lambda: _social(app, monkeypatch)}[how]()
    sess = _session(c)
    assert sess.get("user_id") and sess.get("user_email") == email and "email" not in sess

    page = c.get("/seller/me/delete")
    assert page.status_code == 200 and email in page.get_data(as_text=True)

    r = c.post("/seller/me/delete", json={"confirm": AD.CONFIRM_WORD})
    assert r.status_code == 200 and r.get_json()["ok"] is True
    rows = AD.rows()
    assert [(x["user_id"], x["email"], x["state"]) for x in rows] == [(sess["user_id"], email, "requested")]
    assert not _session(c).get("user_id")                        # 요청하면 로그아웃된다 — 계정은 아직 그대로


def test_request_is_only_ever_for_the_logged_in_seller(env):
    from src.services import account_delete as AD
    app = env["app"]
    a, b = _password(app, "a@example.test"), _password(app, "b@example.test")
    uid_a, uid_b = _session(a)["user_id"], _session(b)["user_id"]

    assert a.post("/seller/me/delete", json={"reason": "x"}).status_code == 400          # 확인 낱말 없음
    assert AD.rows() == []
    r = a.post("/seller/me/delete", json={"confirm": AD.CONFIRM_WORD, "user_id": uid_b, "email": "b@example.test",
                                          "uid": uid_b, "target": uid_b})
    assert r.status_code == 200
    assert [(x["user_id"], x["email"]) for x in AD.rows()] == [(uid_a, "a@example.test")]
    assert AD.pending_for(uid_b) is None

    assert b.post("/seller/me/delete/cancel").get_json() == {"ok": False}                # 남의 요청은 못 거둔다
    assert AD.pending_for(uid_a) is not None

    anon = app.test_client()
    assert anon.post("/seller/me/delete", json={"confirm": AD.CONFIRM_WORD}).status_code in (302, 401)
    assert len(AD.rows()) == 1


def test_execute_touches_only_that_seller_and_closes_the_password_login(env):
    from src.auth import personal_tokens as pt
    from src.seller_console import collect_history_store as S
    from src.services import account_delete as AD
    app, keys = env["app"], env["keys"]
    a, b = _password(app, "a@example.test"), _password(app, "b@example.test")
    uid_a, uid_b = _session(a)["user_id"], _session(b)["user_id"]
    item = {}
    for uid in (uid_a, uid_b):
        item[uid] = S.append(source="share", url="https://www.amazon.com/dp/B0C38WV1F6", title="x", price="1",
                             currency="USD", image="", seller_id=uid, extra={})
        pt.generate_token(uid, scopes=["collect.write"])
        keys[uid] = {"coupang": {"K": "v"}}

    rid = a.post("/seller/me/delete", json={"confirm": AD.CONFIRM_WORD}).get_json()["id"]

    # 실행은 관리자만 — 본인도 다른 셀러도 못 누른다
    assert b.post(f"/seller/admin/account-deletes/{rid}/execute", json={"confirm": rid}).status_code == 403
    assert AD.rows()[0]["state"] == "requested"

    out = _admin(app).post(f"/seller/admin/account-deletes/{rid}/execute", json={"confirm": rid})
    assert out.status_code == 200, out.get_json()
    row = AD.rows()[0]
    assert row["state"] == "done" and row["done_by"] == "admin@example.test"
    assert row["steps"]["account"] == "비활성(로그인 불가)"

    assert S.get(item[uid_a], seller_id=uid_a) is None and S.get(item[uid_b], seller_id=uid_b) is not None
    assert all(t.get("revoked") for t in pt.list_tokens(uid_a))
    assert [t for t in pt.list_tokens(uid_b) if not t.get("revoked")]
    assert keys[uid_a] == {} and keys[uid_b] == {"coupang": {"K": "v"}}

    gone = app.test_client().post("/auth/login", data={"email": "a@example.test", "password": _PW})
    assert gone.status_code == 401
    still = app.test_client().post("/auth/login", data={"email": "b@example.test", "password": _PW})
    assert still.status_code == 302


def test_execute_reports_no_account_when_there_is_none(env):
    from src.services import account_delete as AD
    rec = AD.request("u_never_signed_up", "ghost@example.test")
    out = AD.execute(rec["id"], by="admin@example.test")
    assert out["ok"] is True and out["steps"]["account"] == "계정 없음(이미 지워짐)"


def test_legacy_sheet_account_with_different_uuid_does_not_resurrect_after_delete(env, monkeypatch):
    from src.auth import password_accounts as accounts
    from src.auth.models import User
    from src.auth.views import _hash_password
    from src.db import user_identities_pg as ident
    from src.services import account_delete as AD
    app = env["app"]
    monkeypatch.setattr(accounts, "_legacy_sheet_account", env["orig_legacy"])
    email = "legacy@example.test"
    env["users"].create(User(
        user_id="sheet-uuid-legacy-1",
        email=email,
        name="옛셀러",
        role="seller",
        password_hash=_hash_password(_PW),
        email_verified=True,
        active=True,
    ))
    ident.register("password", email, "canon-uid-legacy-1", is_primary=True)

    c = app.test_client()
    assert c.post("/auth/login", data={"email": email, "password": _PW}).status_code == 302
    assert _session(c)["user_id"] == "canon-uid-legacy-1"

    rid = c.post("/seller/me/delete", json={"confirm": AD.CONFIRM_WORD}).get_json()["id"]
    out = _admin(app).post(f"/seller/admin/account-deletes/{rid}/execute", json={"confirm": rid})
    assert out.status_code == 200 and out.get_json()["ok"] is True
    assert env["users"].rows["sheet-uuid-legacy-1"].active is False

    # 시트 쓰기 무음 실패로 옛 행이 다시 활성으로 남아 있어도 삭제 표시된 이메일은 되살아나지 않는다.
    env["users"].rows["sheet-uuid-legacy-1"].active = True
    retry = app.test_client().post("/auth/login", data={"email": email, "password": _PW})
    assert retry.status_code == 401
