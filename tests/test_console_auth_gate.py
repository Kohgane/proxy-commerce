"""콘솔 로그인 게이트 — `/seller/*`는 인증이 켜져 있으면 **기본이 「로그인 필요」**다.

배경(2026-12-24): 콘솔 라우트 343개 중 80개가 뷰 안에 로그인 확인이 없었다. 로그인 없는 `POST /seller/collect/upload`가
입력 검증(400)까지 갔고, 본문이 맞으면 등록 디스패처가 **오너 서버 자격**으로 돌았다.

계약:
1. 예외 표(`CONSOLE_PUBLIC_ENDPOINTS` · `CONSOLE_SELF_AUTH_ENDPOINTS`)에 없는 `/seller` 라우트는 로그인 없이 뷰에 닿지 않는다.
2. 막을 때: 화면 GET → 로그인 화면(`next=`), 그 밖(쓰기 · fetch · JSON) → 401 `{"ok": false, "error", "login"}`.
3. 로그인한 셀러는 바뀌는 게 없다. 인증을 끈 개발·테스트 모드도 그대로.
4. 토큰으로 오는 손님(앱 공유 확장 · 고가수집기 · 북마클릿 · 아이폰 단축어)은 예전 그대로 — 뷰가 확인하던 **같은 토큰**만 받는다.
5. 게이트가 뚫려도(겹): 신원 없는 등록은 디스패처·오너 자격에 닿지 않는다.
"""
import os
from datetime import datetime, timezone
import socket
from urllib.parse import parse_qs, urlsplit

import pytest

_SHARE_HDR = {"Accept": "application/json", "X-KG-Source": "ios-share"}
_SHARE_FORM = {"text": "【淘宝】https://e.tb.cn/h.abc?tk=x 「상품」", "url": "", "title": "", "src": "ios-share"}
_UPLOAD_BODY = {"product": {"title": "probe", "price": 10000, "currency": "USD"}, "markets": ["coupang"]}
_WRITE = ("POST", "PUT", "PATCH", "DELETE")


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
def app(no_net):
    from src.order_webhook import app as _app
    _app.config["TESTING"] = True
    return _app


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


def _login(client, uid="u_gate_seller", email="gate-seller@example.invalid"):
    with client.session_transaction() as s:
        s["user_id"] = uid
        s["user_email"] = email


def _seller_rules(app):
    return [r for r in app.url_map.iter_rules() if r.rule == "/seller" or r.rule.startswith("/seller/")]


def _path(rule):
    vals = {}
    for arg in rule.arguments:
        conv = type(rule._converters.get(arg)).__name__
        vals[arg] = 1 if conv in ("IntegerConverter", "FloatConverter") else ("sw.js" if arg == "filename" else "zz9")
    return rule.build(vals, append_unknown=False)[1]


def _is_login_redirect(resp) -> bool:
    return resp.status_code == 302 and urlsplit(resp.headers.get("Location", "")).path == "/auth/login"


def _allowed(V) -> set:
    return set(V.CONSOLE_PUBLIC_ENDPOINTS) | set(V.CONSOLE_SELF_AUTH_ENDPOINTS)


# ── 1. 예외 표 ────────────────────────────────────────────────────────────────

def test_allow_list_is_small_named_and_reasoned(app, V):
    endpoints = {r.endpoint for r in _seller_rules(app)}
    for table in (V.CONSOLE_PUBLIC_ENDPOINTS, V.CONSOLE_SELF_AUTH_ENDPOINTS):
        for ep, reason in table.items():
            assert ep in endpoints, f"예외 표에 없는 라우트 이름: {ep}"
            assert isinstance(reason, str) and len(reason.strip()) >= 8, f"이유가 없다: {ep}"
    assert not set(V.CONSOLE_PUBLIC_ENDPOINTS) & set(V.CONSOLE_SELF_AUTH_ENDPOINTS)
    assert len(V.CONSOLE_PUBLIC_ENDPOINTS) <= 14 and len(V.CONSOLE_SELF_AUTH_ENDPOINTS) <= 2
    # 돈·AI·셀러 데이터가 걸린 입구는 공개 표에 올라가지 않는다
    for ep in ("collect_upload", "collect_preview", "collect_save", "collect_prevalidate", "collect_ai_copy", "ai_budget",
               "bookmarklet_file", "bookmarklet_testpage", "changelog", "collect_receive", "billing_fail", "site_favicon"):
        assert "seller_console." + ep not in _allowed(V)
    assert "ai_listing.ai_listing_create" not in _allowed(V)


# ── 2. 기본이 닫힘 — url_map 전수 ─────────────────────────────────────────────

def test_every_seller_route_is_denied_by_default_for_anonymous(app, auth_on, monkeypatch):
    """예외 표 밖의 모든 `/seller` 라우트 × 선언한 모든 메서드 — 로그인 없이는 뷰 함수가 **한 번도 불리지 않는다**."""
    reached = []
    allowed = _allowed(auth_on)
    gated = [r for r in _seller_rules(app) if r.endpoint not in allowed]
    assert len(gated) > 300                                      # 모집단이 실제로 콘솔 전체다
    assert any(r.endpoint.startswith("ai_listing.") for r in gated)   # 다른 블루프린트가 `/seller` 아래에 건 화면도
    for ep in {r.endpoint for r in gated}:
        def _sentinel(*_a, _ep=ep, **_k):
            reached.append(_ep)
            return "REACHED", 200
        monkeypatch.setitem(app.view_functions, ep, _sentinel)

    wrong = []
    for rule in gated:
        path = _path(rule)
        for method in sorted(rule.methods - {"OPTIONS"}):
            c = app.test_client()
            if method in ("GET", "HEAD"):
                page = c.open(path, method=method)
                if rule.endpoint in auth_on.CONSOLE_JSON_GET_ENDPOINTS:      # 화면이 fetch로 읽는 JSON — 헤더와 상관없이 401
                    if page.status_code != 401 or not page.is_json:
                        wrong.append((method, rule.rule, "json", page.status_code))
                elif not _is_login_redirect(page):
                    wrong.append((method, rule.rule, "page", page.status_code))
                elif parse_qs(urlsplit(page.headers["Location"]).query).get("next") != [path]:
                    wrong.append((method, rule.rule, "next", page.headers["Location"]))
                api = c.open(path, method=method, headers={"Sec-Fetch-Dest": "empty", "Sec-Fetch-Mode": "cors"})
                if api.status_code != 401:
                    wrong.append((method, rule.rule, "fetch", api.status_code))
            else:
                r = c.open(path, method=method, json={})
                body = r.get_json(silent=True) or {}
                if r.status_code != 401 or body.get("ok") is not False or body.get("login") != "/auth/login" \
                        or "로그인" not in str(body.get("error")):
                    wrong.append((method, rule.rule, "write", r.status_code))
    assert not wrong, wrong[:20]
    assert not reached, sorted(set(reached))[:20]


def test_unknown_url_and_wrong_method_keep_their_answers(app, auth_on):
    c = app.test_client()
    assert c.get("/seller/no-such-screen-zz9").status_code == 404
    assert c.get("/seller/collect/upload").status_code == 405          # POST 전용 — 메서드 판정은 게이트보다 먼저
    assert c.delete("/seller/collect/history").status_code == 405


def test_refusal_shapes(app, auth_on):
    c = app.test_client()
    # 화면 GET → 로그인 화면, 돌아올 주소는 쿼리까지 · 로그인 쪽 검사(`_safe_next_url`)를 통과하는 내부 경로
    r = c.get("/seller/orders?tab=new&q=a b")
    assert _is_login_redirect(r)
    nxt = parse_qs(urlsplit(r.headers["Location"]).query)["next"][0]
    assert nxt.startswith("/seller/orders?") and parse_qs(urlsplit(nxt).query) == {"tab": ["new"], "q": ["a b"]}
    from src.auth.views import _safe_next_url
    assert _safe_next_url(nxt) == nxt
    # 본문만 갈아 끼우는 화면 전환(fetch지만 화면이다) → 로그인 화면(브라우저가 통째로 다시 연다)
    assert _is_login_redirect(c.get("/seller/orders", headers={"X-KGP-Nav": "1", "Sec-Fetch-Dest": "empty"}))
    # fetch · XHR · JSON을 달라는 GET → 401 JSON
    for hdr in ({"Sec-Fetch-Dest": "empty"}, {"X-Requested-With": "XMLHttpRequest"}, {"Accept": "application/json"}):
        r = c.get("/seller/collect/history/count", headers=hdr)
        assert r.status_code == 401 and r.is_json, hdr
        assert r.get_json() == {"ok": False, "error": "로그인이 필요합니다.", "login": "/auth/login"}
    # 쓰기 → 401 JSON. 브라우저 **양식 제출**(화면 이동)만 로그인 화면으로
    r = c.post("/seller/collect/upload", data={"x": "1"})
    assert r.status_code == 401 and r.get_json()["ok"] is False
    r = c.post("/seller/settings", data={"x": "1"}, headers={"Sec-Fetch-Dest": "empty", "Sec-Fetch-Mode": "cors"})
    assert r.status_code == 401 and r.get_json()["ok"] is False
    assert _is_login_redirect(c.post("/seller/settings", data={"x": "1"}, headers={"Sec-Fetch-Mode": "navigate"}))


def test_answer_tables_name_real_routes(app, V):
    endpoints = {r.endpoint: r for r in _seller_rules(app)}
    assert len(V.CONSOLE_JSON_GET_ENDPOINTS) >= 30 and len(V.CONSOLE_FORM_POST_ENDPOINTS) >= 15
    for ep in V.CONSOLE_JSON_GET_ENDPOINTS:
        assert ep in endpoints and "GET" in endpoints[ep].methods, ep
    for ep in V.CONSOLE_FORM_POST_ENDPOINTS:
        assert ep in endpoints and endpoints[ep].methods - {"GET", "HEAD", "OPTIONS"}, ep
    assert not (V.CONSOLE_JSON_GET_ENDPOINTS | V.CONSOLE_FORM_POST_ENDPOINTS) & _allowed(V)


def test_browsers_without_fetch_metadata_get_the_answers_they_got_before(app, auth_on):
    """`Sec-Fetch-*`를 안 보내는 브라우저(iOS 16.4 이전 사파리·앱 웹뷰) — 폴링 fetch는 401 JSON, 양식 제출은 로그인 화면.

    게이트가 헤더만 보고 가르면 이 브라우저의 폴링이 로그인 화면 HTML(200)을 받아 JSON 해석이 조용히 죽는다."""
    c = app.test_client()
    old_fetch = {"Accept": "*/*"}
    for path in ("/seller/collect/upload/job/" + "a" * 32, "/seller/collect/history/since?after=x",
                 "/seller/collect/translate/status", "/seller/markets/status", "/seller/catalog/count"):
        for hdr in (old_fetch, {}):
            r = c.get(path, headers=hdr)
            assert r.status_code == 401 and r.is_json and r.get_json()["login"] == "/auth/login", (path, hdr, r.status_code)
    # 화면은 여전히 로그인 화면으로
    assert _is_login_redirect(c.get("/seller/orders", headers={"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}))
    old_form = {"Accept": "text/html,application/xhtml+xml,*/*;q=0.8", "Content-Type": "application/x-www-form-urlencoded"}
    for path in ("/seller/settings", "/seller/settings/shipping", "/seller/settings/ship-route", "/seller/sourcing/watches"):
        r = c.post(path, data="x=1", headers=old_form)
        assert _is_login_redirect(r), (path, r.status_code)
    # 양식 입구가 아닌 쓰기는 이 브라우저에서도 401 JSON(화면의 fetch)
    r = c.post("/seller/collect/preview", data="x=1", headers=old_form)
    assert r.status_code == 401 and r.is_json


def test_form_post_comes_back_to_the_form_page_after_login(app, auth_on):
    """양식 제출을 로그인으로 돌려보낼 때 돌아올 곳은 **그 양식이 있던 화면**이다 — POST 전용 주소로 돌아가면 405 막다른 길."""
    c = app.test_client()
    nav = {"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
    r = c.post("/seller/bookmarklet/file", data={"x": "1"}, headers={**nav, "Referer": "http://localhost/seller/bookmarklet?from=guide"})
    assert _is_login_redirect(r)
    nxt = parse_qs(urlsplit(r.headers["Location"]).query)["next"][0]
    assert nxt == "/seller/bookmarklet?from=guide"
    assert c.get(nxt).status_code == 200                                  # 돌아온 곳은 열리는 화면이다
    # 남의 사이트·콘솔 밖 주소는 돌아올 곳이 되지 않는다
    for ref in ("https://evil.example/seller/bookmarklet", "http://localhost/auth/logout", "", "//evil.example/seller/x"):
        r = c.post("/seller/bookmarklet/file", data={"x": "1"}, headers={**nav, "Referer": ref})
        assert parse_qs(urlsplit(r.headers["Location"]).query)["next"] == ["/seller/"], ref


def test_options_preflight_is_untouched(app, auth_on, monkeypatch):
    c = app.test_client()
    with_gate = c.options("/seller/collect/upload", headers={"Origin": "https://item.taobao.com",
                                                             "Access-Control-Request-Method": "POST"})
    monkeypatch.setattr(auth_on, "_AUTH_ENABLED", False)          # 게이트가 아무것도 안 하는 상태
    without = c.options("/seller/collect/upload", headers={"Origin": "https://item.taobao.com",
                                                           "Access-Control-Request-Method": "POST"})
    assert with_gate.status_code == without.status_code == 200
    assert with_gate.headers.get("Allow") == without.headers.get("Allow") and "POST" in with_gate.headers["Allow"]
    assert with_gate.headers.get("Access-Control-Allow-Origin") == without.headers.get("Access-Control-Allow-Origin")


# ── 3. 공개 입구는 예전 그대로 ────────────────────────────────────────────────

_PUBLIC_GET = {
    "/seller/about": (200, "text/html"),
    "/seller/start": (200, "text/html"),
    "/seller/guide/iphone": (200, "text/html"),
    "/seller/guide/iphone/use": (200, "text/html"),
    "/seller/guide/iphone/photos": (200, "text/html"),
    "/seller/collect/receiver": (200, "text/html"),
    "/seller/bookmarklet": (200, "text/html"),
    "/seller/health": (200, "application/json"),
    "/seller/i18n/en.js": (200, "application/javascript"),
    "/seller/bookmarklet/run.js": (200, "application/javascript"),
    "/seller/static/sw.js": (200, None),
    "/seller/static/manifest.webmanifest": (200, None),
}


def test_public_allow_list_answers_without_login(app, auth_on):
    c = app.test_client()
    for path, (status, mime) in _PUBLIC_GET.items():
        r = c.get(path)
        assert r.status_code == status, (path, r.status_code)
        assert mime is None or r.mimetype == mime, (path, r.mimetype)
    r = c.get("/seller/guide/phone")
    assert r.status_code == 302 and urlsplit(r.headers["Location"]).path == "/seller/guide/iphone"
    assert c.get("/seller/bookmarklet/run.js").headers.get("Access-Control-Allow-Origin") == "*"
    assert c.get("/seller/health").get_json()["auth_enabled"] is True
    # 공개 표의 엔드포인트가 전부 여기서 한 번씩 열렸다(표만 늘리고 계약은 안 적는 일이 없게)
    served = {app.url_map.bind("localhost").match(p, method="GET")[0] for p in list(_PUBLIC_GET) + ["/seller/guide/phone"]}
    assert served | {"seller_console.collect_share_in"} == set(auth_on.CONSOLE_PUBLIC_ENDPOINTS)


def test_self_auth_endpoints_still_refuse_anonymous(app, auth_on):
    c = app.test_client()
    r = c.get("/seller/collect/share?text=https://e.tb.cn/h.abc")       # 공유 시트(브라우저) — 받은 글을 next에 실어 로그인으로
    assert _is_login_redirect(r) and "/seller/collect/share" in r.headers["Location"]
    assert _is_login_redirect(c.post("/seller/collect/share", data=_SHARE_FORM))
    r = c.post("/seller/collect/share", data=_SHARE_FORM, headers=_SHARE_HDR)   # 앱 공유 확장
    assert r.status_code == 401 and r.get_json()["login"] == "/auth/login"
    r = c.get("/seller/collect/share/inbox.json")
    assert r.status_code == 401 and r.get_json()["ok"] is False


# ── 4. 로그인한 셀러는 그대로 ─────────────────────────────────────────────────

#: origin/main(d800dd8e)에서 잰 값 — 로그인한 남(공유 아님) 셀러, 네트워크 0, 빈 JSON 본문.
#: 세 줄만 그 뒤에 바뀌었다 — 오너 시트 저장(`collect/save`) · 소싱처 추가(`my-sources/add` — 셀러 자기 목록이 생겨 빈 주소는 400) · 서버 AI 지출 장부(`ai-budget`)는
#: 오너 한 사람의 저장소라 남 셀러에게 400·200이 아니라 403이다(tests/test_console_owner_scope.py).
_LOGGED_IN_BASELINE = [
    ("GET", "/seller/about", 200), ("GET", "/seller/start", 200), ("GET", "/seller/health", 200),
    ("GET", "/seller/changelog", 200), ("GET", "/seller/bookmarklet", 200), ("GET", "/seller/bookmarklet/testpage", 200),
    ("GET", "/seller/ai-budget", 403), ("GET", "/seller/me/tokens", 200), ("GET", "/seller/guide/business", 200),
    ("GET", "/seller/catalog/count", 200), ("GET", "/seller/collect/history/count", 200),
    ("GET", "/seller/collect/share/inbox.json", 200), ("GET", "/seller/listing/ai-create", 200),
    ("GET", "/seller/ads/campaigns", 302), ("GET", "/seller/margin", 302), ("GET", "/seller/billing/fail", 302),
    ("GET", "/seller/me/subscriptions", 302), ("GET", "/seller/collect-history", 302),
    ("GET", "/seller/admin/diag/stores", 403), ("GET", "/seller/cs/inbox", 403), ("GET", "/seller/api-status/json", 403),
    ("POST", "/seller/collect/upload", 400), ("POST", "/seller/collect/preview", 400), ("POST", "/seller/collect/save", 403),
    ("POST", "/seller/collect/prevalidate", 400), ("POST", "/seller/collect/receive", 400),
    ("POST", "/seller/pricing/calc", 400), ("POST", "/seller/returns/bulk-approve", 400),
    ("POST", "/seller/sourcing/my-sources/add", 400), ("POST", "/seller/collect/classify", 200),
    ("POST", "/seller/orders/auto/process", 410), ("POST", "/seller/admin/courier-detect", 403),
]


def test_logged_in_seller_gets_the_same_answers_as_before(app, auth_on):
    assert len(_LOGGED_IN_BASELINE) >= 30
    c = app.test_client()
    _login(c)
    got = []
    for method, path, _status in _LOGGED_IN_BASELINE:
        r = c.open(path, method=method, **({} if method == "GET" else {"json": {}}))
        got.append((method, path, r.status_code))
        assert not _is_login_redirect(r), path
    assert got == _LOGGED_IN_BASELINE


def test_logged_in_seller_never_meets_the_gate(app, auth_on, monkeypatch):
    """전수 — 로그인한 요청은 게이트가 None(통과)만 돌려준다. 뷰는 대역이라 부수효과가 없다."""
    for ep in {r.endpoint for r in _seller_rules(app)} - {"seller_console.static"}:
        monkeypatch.setitem(app.view_functions, ep, lambda *_a, **_k: ("VIEW", 200))
    c = app.test_client()
    _login(c)
    from src.seller_console import views as _v
    owner_store = set(_v.CONSOLE_OWNER_STORE_ENDPOINTS)
    for rule in _seller_rules(app):
        if rule.endpoint == "seller_console.static":
            continue
        for method in sorted(rule.methods - {"OPTIONS", "HEAD"}):
            r = c.open(_path(rule), method=method)
            if rule.endpoint in owner_store:                     # 로그인 문이 아니라 오너 저장소 문 — 403이지 로그인 이동이 아니다
                assert r.status_code == 403 and not _is_login_redirect(r), (method, rule.rule, r.status_code)
                continue
            assert r.status_code == 200 and r.get_data(as_text=True) == "VIEW", (method, rule.rule, r.status_code)


def test_auth_off_mode_is_unchanged(app, auth_off):
    """인증을 끈 개발·테스트 모드(`SELLER_CONSOLE_AUTH=0`) — 게이트·겹 둘 다 아무것도 안 한다."""
    c = app.test_client()
    assert c.get("/seller/ai-budget").status_code == 200
    assert c.get("/seller/changelog").status_code == 200
    r = c.post("/seller/collect/upload", json={})
    assert r.status_code == 400 and "상품 데이터" in r.get_json()["error"]
    assert c.post("/seller/collect/classify", json={"title": "가방"}).get_json()["ok"] is True
    from src.seller_console import market_credentials as mc
    with app.test_request_context("/seller/collect/upload", method="POST"):
        assert auth_off._no_seller_identity() is False
        assert mc.fallback_reason() == "no_identity" and mc.env_fallback_allowed() is True


# ── 5. 토큰으로 오는 손님 ─────────────────────────────────────────────────────

@pytest.fixture
def share_core(monkeypatch, V):
    """수집 코어 대역 — **누구 이름으로** 담겼는지만 본다."""
    monkeypatch.setenv("SHARE_FAST_ACCEPT", "0")
    from src.api import extension_api as E
    seen = []

    def _core(raw, *, url, seller_id, seller_ids, final_url="", source="mobile"):
        seen.append({"seller_id": seller_id, "seller_ids": set(seller_ids or ())})
        return ({"ok": True, "duplicate": False, "item_id": "abc123", "title": "책상", "partial": True, "message": "담았어요"},
                {"ok": True})
    monkeypatch.setattr(E, "share_collect_core", _core)
    monkeypatch.setattr(V, "_get_owned_item", lambda iid: {"id": iid, "title": "책상", "image_url": ""})
    return seen


def _token(uid, scopes=("collect.write",)):
    from src.auth.personal_tokens import generate_token
    return generate_token(uid, scopes=list(scopes))["raw_token"]


def test_app_share_extension_bearer_token(app, auth_on, share_core):
    """아이폰 앱 공유 확장 — 쿠키 없이 `Authorization: Bearer <개인 토큰>`. 토큰 주인 이름으로만 담긴다."""
    c = app.test_client()
    tok_a, tok_b = _token("u-token-a"), _token("u-token-b")
    r = c.post("/seller/collect/share", data=_SHARE_FORM, headers={**_SHARE_HDR, "Authorization": "Bearer " + tok_a})
    assert r.status_code == 200 and r.get_json()["ok"] is True
    assert share_core == [{"seller_id": "u-token-a", "seller_ids": {"u-token-a"}}]
    # 남의 토큰은 그 사람 것으로 — A의 세션이 있어도 B의 토큰이면 B(섞이지 않는다)
    _login(c, uid="u-token-a")
    r = c.post("/seller/collect/share", data=_SHARE_FORM, headers={**_SHARE_HDR, "Authorization": "Bearer " + tok_b})
    assert r.status_code == 200 and share_core[-1] == {"seller_id": "u-token-b", "seller_ids": {"u-token-b"}}
    # 없음 · 틀림 · 권한 범위 밖 · 폐기 → 401, 아무것도 담지 않는다
    n = len(share_core)
    anon = app.test_client()
    assert anon.post("/seller/collect/share", data=_SHARE_FORM, headers=_SHARE_HDR).status_code == 401
    for bad in ("Bearer kgp_nope", "Bearer ", "Basic abc", "Bearer " + _token("u-read-only", scopes=("catalog.read",))):
        r = anon.post("/seller/collect/share", data=_SHARE_FORM, headers={**_SHARE_HDR, "Authorization": bad})
        assert r.status_code == 401 and r.get_json()["ok"] is False, bad
    from src.auth.personal_tokens import _hash_token, revoke_token
    assert revoke_token(_hash_token(tok_a), "u-token-a")
    r = anon.post("/seller/collect/share", data=_SHARE_FORM, headers={**_SHARE_HDR, "Authorization": "Bearer " + tok_a})
    assert r.status_code == 401
    assert len(share_core) == n


def test_app_share_inbox_reads_only_the_token_owner(app, auth_on, monkeypatch):
    from src.services import share_inbox as SI
    asked = []
    monkeypatch.setattr(SI, "for_user", lambda ids: asked.append(set(ids)) or {"pending": [], "failed": []})
    c = app.test_client()
    r = c.get("/seller/collect/share/inbox.json", headers={"Authorization": "Bearer " + _token("u-inbox-a")})
    assert r.status_code == 200 and r.get_json()["ok"] is True and asked == [{"u-inbox-a"}]
    assert c.get("/seller/collect/share/inbox.json", headers={"Authorization": "Bearer kgp_wrong"}).status_code == 401
    assert c.get("/seller/collect/share/inbox.json").status_code == 401
    assert asked == [{"u-inbox-a"}]


def test_personal_token_opens_nothing_else_in_the_console(app, auth_on, monkeypatch):
    """토큰은 그걸 확인하는 뷰(공유 수집 둘)에서만 신원이다 — 다른 콘솔 라우트는 유효한 토큰을 들고 와도 닫혀 있다."""
    called = []
    monkeypatch.setitem(app.view_functions, "seller_console.collect_upload", lambda: called.append(1) or ("X", 200))
    hdr = {"Authorization": "Bearer " + _token("u-token-c"), "X-KGP": "1"}
    c = app.test_client()
    assert c.post("/seller/collect/upload", json=_UPLOAD_BODY, headers=hdr).status_code == 401
    assert c.post("/seller/collect/receive", json={"url": "https://example.com/p/1"}, headers=hdr).status_code == 401
    assert c.get("/seller/me/tokens", headers=hdr).status_code == 302
    assert not called


def test_iphone_shortcut_share_in_needs_no_login_and_saves_nothing(app, auth_on, share_core):
    """아이폰 단축어 — 쿠키도 토큰도 없다. 봉인된 티켓 URL 한 줄만 받고, 상품은 로그인한 뒤 티켓을 열 때 담긴다."""
    c = app.test_client()
    r = c.post("/seller/collect/share-in", data={"text": _SHARE_FORM["text"]})
    assert r.status_code == 200 and r.mimetype == "text/plain"
    line = r.get_data(as_text=True).strip()
    assert "/seller/collect/share?v=3&t=" in line
    assert c.post("/seller/collect/share-in", data={"text": "x"}, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    # 티켓을 여는 건 로그인 뒤 — 로그인 없이는 로그인 화면으로(티켓만 next에 실린다), 아무것도 담기지 않았다
    opened = c.get("/seller/collect/share?" + urlsplit(line).query)
    assert _is_login_redirect(opened) and "t%3D" in opened.headers["Location"]
    assert share_core == []


def test_bookmarklet_receiver_page_is_open_but_saving_needs_login(app, auth_on, monkeypatch):
    c = app.test_client()
    assert c.get("/seller/collect/receiver").status_code == 200
    assert c.get("/seller/bookmarklet").status_code == 200                      # 설치 안내는 열려 있고
    for issue in ("/seller/bookmarklet/file", "/seller/bookmarklet/code"):      # 토큰이 든 파일·코드 발급은 로그인 뒤에만
        assert c.post(issue, json={}).status_code == 401, issue
    r = c.post("/seller/collect/receive", json={"url": "https://example.com/p/1", "title": "x"})
    assert r.status_code == 401 and r.get_json()["ok"] is False
    _login(c)
    assert c.post("/seller/collect/receive", json={"url": "not-a-url"}).status_code == 400      # 로그인하면 뷰가 답한다


def test_collector_extension_and_bookmarklet_api_is_outside_the_gate(app, auth_on):
    """고가수집기·북마클릿은 `/api/v1/collect/*`로 온다(`/seller` 밖) — 토큰 확인은 그쪽이 하던 그대로."""
    c = app.test_client()
    assert c.get("/api/v1/collect/me").status_code == 401
    assert c.get("/api/v1/collect/me", headers={"Authorization": "Bearer kgp_wrong"}).status_code == 401
    r = c.get("/api/v1/collect/me", headers={"Authorization": "Bearer " + _token("u-ext-a")})
    assert r.status_code == 200 and r.get_json()["user_id"] == "u-ext-a"
    r = c.post("/api/v1/collect/extension", json={"url": "https://example.com/p/1"})
    assert r.status_code == 401 and r.get_json()["login_required"] is True


# ── 6. 로그인 없는 등록 재현 — 이제 401에서 멈춘다 ────────────────────────────

@pytest.fixture
def upload_sentinels(monkeypatch, V):
    """등록 길의 디스패처·자격 코드에 표식 — 불리면 적는다(마켓 호출 0)."""
    from src.seller_console import market_credentials as mc
    from src.seller_console import market_pick
    monkeypatch.setenv("COUPANG_ACCESS_KEY", "FAKE_OWNER_KEY")
    monkeypatch.setenv("COUPANG_SECRET_KEY", "FAKE_OWNER_SECRET")
    monkeypatch.setenv("COUPANG_VENDOR_ID", "A00000000")
    seen = {"calls": []}

    class _Dispatcher:
        @staticmethod
        def dispatch(product, markets):
            seen["calls"].append("dispatch")
            seen.update(key=os.getenv("COUPANG_ACCESS_KEY"), sid=V._seller_id(), fallback=mc.fallback_reason(),
                        isolated=mc.isolation_active())
            return {"results": [], "success": False}

    def _mark(name, real):
        def _wrapped(*a, **k):
            seen["calls"].append(name)
            return real(*a, **k)
        return _wrapped

    monkeypatch.setattr(V, "_get_upload_dispatcher", lambda: seen["calls"].append("get_dispatcher") or _Dispatcher())
    monkeypatch.setattr(V, "_collect_upload_run", _mark("upload_run", V._collect_upload_run))
    monkeypatch.setattr(V, "_upload_start_job", _mark("start_job", V._upload_start_job))
    monkeypatch.setattr(mc, "seller_market_env", _mark("seller_market_env", mc.seller_market_env))
    monkeypatch.setattr(mc, "credential_env", _mark("credential_env", mc.credential_env))
    monkeypatch.setattr(market_pick, "save_last", lambda *a, **k: None)
    return seen


def test_anonymous_upload_stops_at_401_before_dispatcher_or_credentials(app, auth_on, upload_sentinels):
    c = app.test_client()
    for body in (_UPLOAD_BODY, {**_UPLOAD_BODY, "async": True}):
        r = c.post("/seller/collect/upload", json=body)
        assert r.status_code == 401 and r.get_json() == {"ok": False, "error": "로그인이 필요합니다.", "login": "/auth/login"}
    for path in ("/seller/collect/preview", "/seller/collect/prevalidate", "/seller/collect/save",
                 "/seller/collect/bulk-upload", "/seller/collect/ai-copy", "/seller/collect/localize"):
        assert c.post(path, json=_UPLOAD_BODY).status_code == 401, path
    assert upload_sentinels["calls"] == []


def test_logged_in_stranger_upload_runs_as_itself_without_owner_keys(app, auth_on, upload_sentinels):
    c = app.test_client()
    _login(c, uid="u_probe_stranger", email="stranger@example.invalid")
    r = c.post("/seller/collect/upload", json=_UPLOAD_BODY)
    assert r.status_code != 401
    assert "dispatch" in upload_sentinels["calls"]
    assert upload_sentinels["sid"] == "u_probe_stranger"
    assert upload_sentinels["key"] is None and upload_sentinels["isolated"] is True      # 오너 서버 키는 안 보인다


# ── 7. 겹 — 게이트가 뚫려도 ───────────────────────────────────────────────────

def test_upload_hard_stop_when_gate_is_bypassed(app, auth_on, upload_sentinels, monkeypatch):
    monkeypatch.setitem(auth_on.CONSOLE_PUBLIC_ENDPOINTS, "seller_console.collect_upload", "테스트 — 게이트를 일부러 연다")
    c = app.test_client()
    for body in (_UPLOAD_BODY, {**_UPLOAD_BODY, "async": True}):
        r = c.post("/seller/collect/upload", json=body)
        assert r.status_code == 401 and r.get_json()["ok"] is False
    assert upload_sentinels["calls"] == []                       # 등록 몸통·잡·디스패처·자격 어디에도 닿지 않았다
    # 몸통을 직접 불러도(일괄·잡 길) 같은 자리에서 멈춘다
    with app.test_request_context("/seller/collect/upload", method="POST", json=_UPLOAD_BODY):
        resp, code = auth_on._collect_upload_run(dict(_UPLOAD_BODY))
        assert code == 401 and resp.get_json()["ok"] is False
    assert "get_dispatcher" not in upload_sentinels["calls"] and "dispatch" not in upload_sentinels["calls"]


def test_owner_credentials_closed_for_identityless_console_request(app, auth_on, monkeypatch):
    """자격 층 — 인증 ON 콘솔 요청에 신원이 없으면 오너 서버 키로 폴백하지 않는다(`/cron` 등 서버 내부 요청은 그대로)."""
    from src.seller_console import market_credentials as mc
    monkeypatch.setenv("COUPANG_ACCESS_KEY", "FAKE_OWNER_KEY")
    with app.test_request_context("/seller/collect/upload", method="POST"):
        assert auth_on._no_seller_identity() is True
        assert mc.fallback_reason() == "console_anonymous" and mc.env_fallback_allowed() is False
        with mc.seller_market_env("default", ["coupang"]):
            assert os.getenv("COUPANG_ACCESS_KEY") is None
        assert os.getenv("COUPANG_ACCESS_KEY") == "FAKE_OWNER_KEY"
    with app.test_request_context("/cron/tick", method="POST"):
        assert mc.fallback_reason() == "no_identity" and mc.env_fallback_allowed() is True
    assert mc.fallback_reason() == "no_request" and mc.env_fallback_allowed() is True


def test_identityless_console_request_cannot_read_owner_keys_from_the_environment(app, auth_on, monkeypatch):
    """겹 — 게이트가 뚫려 뷰가 돌아도, 신원 없는 콘솔 요청은 격리 안이라 `os.getenv`로 오너 마켓 키를 읽지 못한다."""
    from src.seller_console import market_credentials as mc
    monkeypatch.setenv("COUPANG_ACCESS_KEY", "FAKE_OWNER_KEY")
    seen = {}

    def _view(**_kw):
        seen["key"] = os.getenv("COUPANG_ACCESS_KEY")
        seen["isolated"] = mc.isolation_active()
        seen["fallback"] = mc.env_fallback_allowed()
        return "", 204

    for name, funcs in app.before_request_funcs.items():         # 등록된 게이트를 빼서 「뚫린」 상태를 만든다
        kept = [fn for fn in funcs if getattr(fn, "__name__", "") not in ("console_login_gate", "_console_login_gate")]
        monkeypatch.setitem(app.before_request_funcs, name, kept)
    for ep, path, method in (("seller_console.pricing_calc", "/seller/pricing/calc", "POST"),
                             ("seller_console.index", "/seller", "GET"),
                             ("ai_listing.ai_listing_create", "/seller/listing/ai-create", "GET")):
        seen.clear()
        monkeypatch.setitem(app.view_functions, ep, _view)
        assert app.test_client().open(path, method=method, follow_redirects=True).status_code == 204, path
        assert seen == {"key": None, "isolated": True, "fallback": False}, (path, seen)
    # 로그인 없이 여는 입구 · 서버 내부 요청은 예전 그대로(격리 없음)
    with app.test_request_context("/seller/health"):
        assert mc.request_isolation_begin() is None
    with app.test_request_context("/cron/tick", method="POST"):
        assert mc.request_isolation_begin() is None


def test_path_without_trailing_slash_is_the_console_too(app, auth_on):
    from src.seller_console import market_credentials as mc
    with app.test_request_context("/seller", method="POST"):
        assert mc.fallback_reason() == "console_anonymous" and mc.env_fallback_allowed() is False


def test_owner_stores_are_closed_when_the_gate_is_bypassed(app, auth_on, monkeypatch):
    """겹 — 신원 없는 요청이 오너 저장소 입구에 닿으면(게이트가 뚫린 상태) 뷰 전에 403."""
    monkeypatch.setitem(auth_on.CONSOLE_PUBLIC_ENDPOINTS, "seller_console.pricing_history", "테스트 — 게이트를 일부러 연다")
    monkeypatch.setitem(auth_on.CONSOLE_PUBLIC_ENDPOINTS, "seller_console.ai_budget", "테스트 — 게이트를 일부러 연다")
    monkeypatch.setitem(auth_on.CONSOLE_PUBLIC_ENDPOINTS, "seller_console.pricing_rules", "테스트 — 게이트를 일부러 연다")
    monkeypatch.setitem(auth_on.CONSOLE_PUBLIC_ENDPOINTS, "seller_console.pricing_rules_delete", "테스트 — 게이트를 일부러 연다")
    monkeypatch.setitem(auth_on.CONSOLE_PUBLIC_ENDPOINTS, "seller_console.pricing_competitors_delete", "테스트 — 게이트를 일부러 연다")
    monkeypatch.setitem(auth_on.CONSOLE_PUBLIC_ENDPOINTS, "seller_console.discovery", "테스트 — 게이트를 일부러 연다")
    reached = []
    for ep in ("seller_console.pricing_history", "seller_console.ai_budget"):
        monkeypatch.setitem(app.view_functions, ep, lambda _ep=ep, **_kw: (reached.append(_ep), ("", 204))[1])
    c = app.test_client()
    assert c.get("/seller/pricing/history").status_code == 403
    assert c.get("/seller/ai-budget").status_code == 403
    assert c.get("/seller/pricing/rules").status_code in (302, 403)
    assert c.post("/seller/pricing/rules/r1/delete").status_code == 403
    assert c.post("/seller/pricing/competitors/c1/delete").status_code in (401, 403)
    assert c.get("/seller/discovery").status_code in (302, 401, 403)
    assert reached == []


def test_share_in_limit_does_not_trust_the_forwarded_header_alone(app, auth_on, monkeypatch):
    """단축어 입구의 분당 상한 — `X-Forwarded-For`를 바꿔 가며 보내도 접속 IP 상한에서 멈춘다."""
    from src.seller_console import share_tickets as T
    monkeypatch.setattr(T, "PEER_PER_MIN", 12)
    monkeypatch.setattr(T, "_now", lambda: datetime(2026, 12, 24, 3, 4, 5, tzinfo=timezone.utc))
    from src.db import option_translate_queue_pg as q
    monkeypatch.setattr(q, "_MEM_DAY", {})
    kinds = []
    for i in range(20):
        r = app.test_client().post("/seller/collect/share-in", data={"text": "https://item.taobao.com/item.htm?id=%d" % i},
                                   headers={"X-Forwarded-For": "10.9.%d.1, 203.0.113.9" % i})   # 앞 값 = 보낸 쪽이 적은 것, 끝 값 = 프록시가 붙인 접속 IP
        kinds.append("t" if "&t=" in r.get_data(as_text=True) else "rate" if "err=rate" in r.get_data(as_text=True) else "?")
    assert kinds == ["t"] * 12 + ["rate"] * 8


def test_bearer_identity_decides_owner_fallback(app, auth_on):
    """토큰으로 확인된 요청의 신원은 토큰 주인이다 — 공유 사용자가 아니면 오너 자격 폴백도 없다(세션 로그인과 같은 판정)."""
    from src.seller_console import market_credentials as mc
    with app.test_request_context("/seller/collect/share", method="POST"):
        from flask import request
        request.environ["kgp.bearer_uid"] = "u-token-stranger"
        assert auth_on._no_seller_identity() is False and auth_on._seller_id() == "u-token-stranger"
        assert mc.fallback_reason() == "not_shared" and mc.env_fallback_allowed() is False
