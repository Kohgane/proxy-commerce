"""아이폰 앱 토큰 — 공유 사용자가 아닌 셀러도 자기 토큰을 받고, 그 토큰은 자기 것만 만진다.

배경(2026-12-24): `/api/` 관문이 앱 입구 둘(`POST /api/app/token` · `POST /api/push/apns/register`)을 공유 사용자에게만 열어,
초대받은 셀러의 앱은 공유 확장용 토큰을 받지 못했다. 두 입구는 자기 인증(로그인 세션 + 다른 사이트 요청 거부)이 있고 자기 것만 만든다.

계약:
1. 로그인한 셀러는 누구나 자기 토큰을 받고 자기 기기를 등록한다. 미로그인 401 · 다른 사이트 403 은 그대로.
2. 관문의 나머지는 그대로 닫혀 있다(같은 세션으로도 다른 `/api/` 는 401).
3. A 의 토큰은 A 의 수집 줄만 읽고 쓴다 — B 의 상품은 「있음」으로도 안 보이고 고쳐지지도 않는다.
4. 공유 사용자가 아닌 셀러의 토큰 요청에서는 서버의 마켓 자격이 보이지 않는다(로그인 세션과 같은 격리). 공유 사용자 토큰은 예전 그대로.
"""
import os
import socket

import pytest

_A, _B, _OWNER = "u_invited_a_1224", "u_invited_b_1224", "u_shared_owner_1224"
_ENV, _SENTINEL = "COUPANG_ACCESS_KEY", "SERVER-KEY-SENTINEL-ZQ"
_URL_B = "https://www.amazon.com/dp/B0C38WV1F6"
_SHARE_FORM = {"text": "접이식 책상 https://e.tb.cn/h.abc123", "src": "ios-share"}
_SHARE_HDR = {"Accept": "application/json", "X-KG-Source": "ios-share"}
_DEVICE = "a1" * 32


class _NoUsers:
    def find_by_id(self, _uid):
        return None

    find_by_email = find_by_id


@pytest.fixture
def app(monkeypatch):
    def _blocked(*_a, **_k):
        raise OSError("network blocked in test")
    monkeypatch.setattr(socket.socket, "connect", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)

    def _no_dns(host, *_a, **_k):
        raise socket.gaierror(f"dns blocked in test: {host}")
    monkeypatch.setattr(socket, "getaddrinfo", _no_dns)

    from src.order_webhook import app as _app
    from src.auth import user_store
    from src.db import image_translate_queue_pg as st
    from src.seller_console import market_credentials as mc, views as V
    _app.config["TESTING"] = True
    for k in ("DASHBOARD_API_OPEN", "ADMIN_EMAILS", "ADMIN_BOOTSTRAP_EMAIL", "FAMILY_EMAILS", "APNS_TOPIC"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("DASHBOARD_API_KEY", "k-test")            # 관문이 실제로 닫히는 운영 모양
    monkeypatch.setenv("ADMIN_USER_IDS", _OWNER)
    monkeypatch.setenv("SHARE_FAST_ACCEPT", "0")
    monkeypatch.setenv(_ENV, _SENTINEL)
    monkeypatch.setattr(V, "_AUTH_ENABLED", True)
    monkeypatch.setattr(user_store, "_store", _NoUsers())
    state = {}
    monkeypatch.setattr(st, "state_get", lambda k: state.get(k))
    monkeypatch.setattr(st, "state_set", lambda k, v: state.__setitem__(k, v))
    monkeypatch.setattr(st, "state_update", lambda k, fn: state.__setitem__(k, fn(state.get(k) or {})) or state[k])
    mc._shared_cache.clear()
    yield _app
    mc._shared_cache.clear()


def _login(app, uid, email=""):
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"], s["user_email"], s["user_role"] = uid, email or f"{uid}@example.test", "seller"
    return c


def _token(app, uid):
    r = _login(app, uid).post("/api/app/token", headers={"Accept": "application/json", "Sec-Fetch-Site": "same-origin"})
    assert r.status_code == 200, (r.status_code, r.get_json())
    return r.get_json()["token"]


def _bearer(tok):
    return {"Authorization": "Bearer " + tok}


def test_invited_seller_gets_own_token_and_registers_own_device(app):
    from src.auth.personal_tokens import validate_token
    from src.notifications import apns
    from src.seller_console.market_pick import session_is_shared
    with app.test_request_context("/"):
        from flask import session
        session["user_id"] = _A
        assert session_is_shared() is False                      # 전제 — 공유 사용자가 아니다

    tok = _token(app, _A)
    assert tok.startswith("kgp_")
    assert (validate_token(tok, ["collect.write"]) or {}).get("user_id") == _A

    r = _login(app, _A).post("/api/push/apns/register", json={"token": _DEVICE, "env": "sandbox"})
    assert r.status_code == 200 and r.get_json() == {"ok": True, "devices": 1}
    assert [d["token"] for d in apns.devices(_A)] == [_DEVICE] and apns.devices(_B) == []


def test_the_rest_of_the_api_gate_is_unchanged(app):
    from src.api.api_gate import OPEN_BLUEPRINTS
    assert OPEN_BLUEPRINTS == {"extension_api", "monitoring", "api_docs", "app_api"}

    anon = app.test_client()
    for path in ("/api/app/token", "/api/push/apns/register"):
        r = anon.post(path, json={})
        assert r.status_code == 401 and r.get_json()["ok"] is False, path
        r = _login(app, _A).post(path, json={}, headers={"Sec-Fetch-Site": "cross-site"})
        assert r.status_code == 403, path
    assert anon.post("/api/app/token", headers={"X-API-Key": "k-test"}).status_code == 401      # 서버 키는 세션을 대신하지 않는다

    seller = _login(app, _A)
    for url in ("/api/v1/returns/", "/api/v1/email-campaigns/", "/api/v1/users/"):
        assert seller.get(url).status_code == 401, url
    assert seller.post("/api/v1/security/ip-filter/block", json={"ip": "192.0.2.1"}).status_code == 401


def test_token_reads_and_writes_only_its_own_collect_rows(app, monkeypatch):
    from src.api import extension_api as E
    from src.seller_console import collect_history_store as S, views as V
    from src.services import share_inbox as SI
    item_b = S.append(source="share", url=_URL_B, title="B 의 상품", price="1", currency="USD", image="",
                      seller_id=_B, extra={})
    before = dict(S.get(item_b, seller_id=_B))
    tok_a, tok_b = _token(app, _A), _token(app, _B)
    c = app.test_client()                                        # 쿠키 없는 공유 확장

    me = c.get("/api/v1/collect/me", headers=_bearer(tok_a)).get_json()
    assert me["ok"] is True and me["user_id"] == _A

    seen = c.post("/api/v1/collect/exists", json={"urls": [_URL_B]}, headers=_bearer(tok_a)).get_json()
    assert seen == {"ok": True, "collected": []}
    mine = c.post("/api/v1/collect/exists", json={"urls": [_URL_B]}, headers=_bearer(tok_b)).get_json()
    assert mine == {"ok": True, "collected": [_URL_B]}

    r = c.post("/api/v1/collect/enrich/blocked", json={"item_id": item_b, "reason": "x"}, headers=_bearer(tok_a))
    assert r.status_code == 404
    assert dict(S.get(item_b, seller_id=_B)) == before and S.get(item_b, seller_id=_A) is None

    wrote = {}

    def _core(raw, *, url, seller_id, seller_ids, final_url="", source="mobile"):
        wrote.update(seller_id=seller_id, seller_ids=set(seller_ids or ()))
        return ({"ok": True, "duplicate": False, "item_id": "new1", "title": "접이식 책상", "partial": True,
                 "message": "담았어요"}, {"ok": True})
    monkeypatch.setattr(E, "share_collect_core", _core)
    monkeypatch.setattr(V, "_get_owned_item", lambda iid: {"id": iid, "title": "접이식 책상", "image_url": ""})
    r = c.post("/seller/collect/share", data=_SHARE_FORM, headers={**_SHARE_HDR, **_bearer(tok_a)})
    assert r.status_code == 200 and r.get_json()["ok"] is True
    assert wrote == {"seller_id": _A, "seller_ids": {_A}}

    asked = []
    monkeypatch.setattr(SI, "for_user", lambda ids: asked.append(set(ids)) or {"pending": [], "failed": [], "recent_done": 0})
    assert c.get("/seller/collect/share/inbox.json", headers=_bearer(tok_a)).status_code == 200
    assert asked == [{_A}]

    assert c.get("/seller/collect/history", headers=_SHARE_HDR).status_code in (302, 401)       # 토큰 신원은 그 요청뿐
    assert c.post("/seller/collect/share", data=_SHARE_FORM,
                  headers={**_SHARE_HDR, **_bearer("kgp_not_a_token")}).status_code == 401


def _probe(seen):
    from src.seller_console import market_credentials as mc
    seen.append({"env": os.environ.get(_ENV), "fallback": mc.env_fallback_allowed(), "isolated": mc.isolation_active()})


@pytest.mark.parametrize("uid,expect", [
    (_A, {"env": None, "fallback": False, "isolated": True}),
    (_OWNER, {"env": _SENTINEL, "fallback": True, "isolated": False}),
])
def test_token_request_sees_server_market_keys_only_for_shared_users(app, monkeypatch, uid, expect):
    from src.api import extension_api as E
    from src.seller_console import collect_history_store as S, market_credentials as mc, views as V
    tok = _token(app, uid)
    c = app.test_client()
    seen = []

    def _core(raw, *, url, seller_id, seller_ids, final_url="", source="mobile"):
        _probe(seen)
        return ({"ok": True, "duplicate": False, "item_id": "new1", "title": "t", "partial": True, "message": "담았어요"},
                {"ok": True})
    monkeypatch.setattr(E, "share_collect_core", _core)
    monkeypatch.setattr(V, "_get_owned_item", lambda iid: {"id": iid, "title": "t", "image_url": ""})
    assert c.post("/seller/collect/share", data=_SHARE_FORM, headers={**_SHARE_HDR, **_bearer(tok)}).status_code == 200

    monkeypatch.setattr(S, "find_by_product_key", lambda *a, **k: _probe(seen))
    assert c.post("/api/v1/collect/exists", json={"urls": [_URL_B]}, headers=_bearer(tok)).status_code == 200

    assert seen == [expect, expect]
    assert mc.isolation_active() is False and os.environ.get(_ENV) == _SENTINEL                  # 요청이 끝나면 겹도 끝난다
    anon = []
    monkeypatch.setattr(S, "find_by_product_key", lambda *a, **k: _probe(anon))
    assert c.post("/api/v1/collect/exists", json={"urls": [_URL_B]}).status_code == 401 and anon == []


def test_origin_fallback_and_apns_json_requirement(app):
    from src.notifications import apns
    c = _login(app, _A)
    for path in ("/api/app/token", "/api/push/apns/register"):
        assert c.post(path, json={}, headers={"Origin": "https://evil.example"}).status_code == 403, path
        assert c.post(path, json={}, headers={"Origin": "null"}).status_code == 403, path
        assert c.post(path, json={}, headers={"Referer": "https://evil.example/p"}).status_code == 403, path
    ok = c.post("/api/app/token", headers={"Accept": "application/json", "Origin": "http://localhost"})
    assert ok.status_code == 200 and ok.get_json()["token"].startswith("kgp_")

    bad = c.post("/api/push/apns/register", data='{"token":"' + _DEVICE + '"}', content_type="text/plain")
    assert bad.status_code == 415 and apns.devices(_A) == []
