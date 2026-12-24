"""ESM Trading API 읽기 전용 클라이언트(`src/uploaders/esm_client.py`) — 꺼짐이 기본이고, 켜도 읽기만 한다.

- 스위치(`ESM_API_ENABLED=1`)와 비밀 값이 둘 다 있어야 움직인다. 하나라도 없으면 아무 데도 부르지 않는다.
- 토큰: HS256 · 머리말 `kid` = ESM+ 마스터 ID · 짧은 수명. 서명은 비밀 값으로 검증된다.
- 밖으로 나가는 요청은 GET뿐이고, 허용 목록의 주소로만 간다. 방식 · 주소 · 본문을 고르는 인자가 없다.
- 비밀 값 · 토큰은 로그 · 결과 · 오류 문장 · repr 어디에도 없다.
- 200이 아닌 응답 · 깨진 JSON · 통신 오류를 조용히 「있음」으로 바꾸지 않는다.

통신은 전부 가짜다(소켓도 막는다). 소스 파일을 글자로 읽지 않는다.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import inspect
import json
import logging
import socket
import subprocess
import sys
from urllib.parse import urlsplit

import pytest
import requests

from src.uploaders import esm_client as esm

SECRET = "FAKE-esm-secret-for-tests-0123456789"
MASTER = "fakemaster01"
SELLERS = {"gmarket": "fake_g_seller", "auction": "fake_a_seller"}


@pytest.fixture(autouse=True)
def no_net(monkeypatch):
    def _blocked(*_a, **_k):
        raise OSError("network blocked in test")
    monkeypatch.setattr(socket.socket, "connect", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.delenv(esm.ENABLE_ENV, raising=False)
    monkeypatch.delenv(esm.SECRET_ENV, raising=False)


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(esm.ENABLE_ENV, "1")
    monkeypatch.setenv(esm.SECRET_ENV, SECRET)


class _Resp:
    def __init__(self, status=200, body="[]"):
        self.status_code = status
        self._body = body
        self.text = body

    def json(self):
        return json.loads(self._body)


class _Wire:
    """`requests`의 가장 아래 문(Session.request)을 가로챈다 — 어떤 방식으로 무엇이 나가는지 전부 적는다."""

    def __init__(self, monkeypatch, answer=None):
        self.calls = []
        self.answer = answer or (lambda method, url, kw: _Resp(200, json.dumps([{"no": 1}])))

        def _request(_session, method, url, **kw):
            self.calls.append((str(method).upper(), url, kw))
            return self.answer(str(method).upper(), url, kw)
        monkeypatch.setattr(requests.sessions.Session, "request", _request)

    def tokens(self):
        return [kw["headers"]["Authorization"].split(" ", 1)[1] for _m, _u, kw in self.calls]


def _unb64(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def _leaks(text: str, *secrets: str) -> bool:
    return any(s and s in text for s in secrets)


# ── 꺼짐 ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("flag,secret,why", [
    (None, None, "flag_off"),
    (None, SECRET, "flag_off"),
    ("0", SECRET, "flag_off"),
    ("true", SECRET, "flag_off"),          # "1" 만 켠다
    ("1", None, "secret_missing"),
    ("1", "   ", "secret_missing"),
])
def test_off_unless_flag_and_secret(monkeypatch, flag, secret, why):
    if flag is not None:
        monkeypatch.setenv(esm.ENABLE_ENV, flag)
    if secret is not None:
        monkeypatch.setenv(esm.SECRET_ENV, secret)
    wire = _Wire(monkeypatch)

    assert not esm.enabled() and esm.disabled_reason() == why
    got = esm.check_connection(MASTER, SELLERS)
    assert got == {"enabled": False, "reason": why, "ok": False, "sites": {}}
    with pytest.raises(esm.EsmDisabled):
        esm.sign_token(MASTER, "gmarket", SELLERS["gmarket"])
    with pytest.raises(esm.EsmDisabled):
        esm._get_json("address", "x.y.z")
    assert wire.calls == [], "꺼져 있으면 아무 데도 부르지 않는다"


def test_console_modules_do_not_load_the_client():
    """콘솔 화면 · 등록 · 진단 모듈을 불러와도 이 클라이언트는 따라 들어오지 않는다(어느 화면도 부르지 않는다)."""
    code = ("import sys\n"
            "import src.markets.registry, src.seller_console.views\n"
            "import src.seller_console.market_integration_diagnostics, src.seller_console.upload_dispatcher\n"
            "assert 'src.uploaders.esm_client' not in sys.modules, 'esm_client imported by a console module'\n"
            "print('clean')\n")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=300)
    assert done.returncode == 0 and "clean" in done.stdout, done.stderr[-2000:]


def test_registry_still_says_hand_only(on):
    """켜도 등록부 상태는 그대로다 — 지마켓 · 옥션은 자동 등록 불가(심사 중)이고 키 칸 · 등록 분기 · 진단 줄이 없다."""
    from src.markets import registry as reg

    for mid in ("gmarket", "auction"):
        m = reg.get(mid)
        assert m.state == reg.STATE_REVIEW and m.hand_only and not m.capabilities, mid


def test_env_names_are_hidden_by_isolation(monkeypatch):
    """스위치 · 비밀 값 이름은 등록부 접두(ESM_)라 격리 중인 셀러에게 안 보인다 → 그 셀러에게는 늘 꺼져 있다."""
    from src.markets import registry as reg
    from src.seller_console import market_credentials as mc

    for name in (esm.ENABLE_ENV, esm.SECRET_ENV):
        assert name.startswith(reg.get("gmarket").env_prefixes), name
        assert mc._is_market_env(name) and name not in mc.SERVER_SETTING_ENVS, name
    monkeypatch.setenv(esm.ENABLE_ENV, "1")
    monkeypatch.setenv(esm.SECRET_ENV, SECRET)
    wire = _Wire(monkeypatch)
    assert esm.enabled()
    with mc.isolated_market_env():
        assert not esm.enabled()
        assert esm.check_connection(MASTER, SELLERS)["enabled"] is False
    assert wire.calls == []


# ── 토큰 ────────────────────────────────────────────────────────────────────

def test_token_header_claims_and_signature(on):
    token = esm.sign_token(MASTER, "gmarket", SELLERS["gmarket"], now=1_800_000_000)
    head, body, sig = token.split(".")
    header = json.loads(_unb64(head))
    claims = json.loads(_unb64(body))

    assert header["alg"] == "HS256" and header["kid"] == MASTER
    assert claims["ssi"] == "G:" + SELLERS["gmarket"]
    assert claims["iat"] == 1_800_000_000
    assert claims["exp"] - claims["iat"] == esm.TOKEN_TTL_SEC and 0 < esm.TOKEN_TTL_SEC <= 300
    want = hmac.new(SECRET.encode(), f"{head}.{body}".encode(), hashlib.sha256).digest()
    assert hmac.compare_digest(_unb64(sig), want)
    assert not _leaks(token, SECRET) and not _leaks(_unb64(body).decode(), SECRET)

    other = json.loads(_unb64(esm.sign_token(MASTER, "auction", SELLERS["auction"], now=1).split(".")[1]))
    assert other["ssi"] == "A:" + SELLERS["auction"]


def test_token_changes_with_the_secret(on, monkeypatch):
    a = esm.sign_token(MASTER, "gmarket", "s1", now=10)
    monkeypatch.setenv(esm.SECRET_ENV, SECRET + "x")
    b = esm.sign_token(MASTER, "gmarket", "s1", now=10)
    assert a.rsplit(".", 1)[0] == b.rsplit(".", 1)[0] and a != b


@pytest.mark.parametrize("master,site,seller", [
    ("", "gmarket", "s1"), (MASTER, "gmarket", ""), (MASTER, "elevenst", "s1"),
    (MASTER, "gmarket", "a,G:other"), (MASTER, "gmarket", "a:b"), ("ma ster", "gmarket", "s1"),
    (MASTER, "gmarket", "x" * 101),
])
def test_bad_ids_are_refused_without_leaking(on, master, site, seller):
    with pytest.raises(esm.EsmError) as err:
        esm.sign_token(master, site, seller)
    assert not isinstance(err.value, esm.EsmDisabled)
    assert not _leaks(str(err.value) + repr(err.value), SECRET)


# ── 읽기만 · 허용 목록 ─────────────────────────────────────────────────────

def test_only_get_to_allow_listed_paths(on, monkeypatch):
    wire = _Wire(monkeypatch)
    got = esm.check_connection(MASTER, SELLERS)

    assert got["enabled"] and got["ok"] is False        # 응답 모양 대조 전 — 부르기는 하되 연결됨이라 하지 않는다
    assert len(wire.calls) == len(esm.READ_PATHS) * 2
    base = urlsplit(esm.BASE_URL)
    assert base.scheme == "https" and base.netloc == "sa2.esmplus.com"
    allowed = set(esm.READ_PATHS.values())
    for method, url, kw in wire.calls:
        parts = urlsplit(url)
        assert method == "GET"
        assert (parts.scheme, parts.netloc) == (base.scheme, base.netloc)
        assert parts.path in allowed and not parts.query
        assert kw.get("data") is None and kw.get("json") is None and not kw.get("files")
        assert kw.get("allow_redirects") is False, "토큰을 들고 다른 주소로 따라가지 않는다"
        assert kw["headers"]["Authorization"].startswith("Bearer ")


def test_timeouts_are_set(on, monkeypatch):
    wire = _Wire(monkeypatch)
    esm.check_connection(MASTER, {"gmarket": "s1"})
    assert wire.calls
    for _m, _u, kw in wire.calls:
        connect, read = kw["timeout"]
        assert 0 < connect <= 10 and 0 < read <= 30


def test_unknown_check_never_reaches_the_wire(on, monkeypatch):
    wire = _Wire(monkeypatch)
    for name in ("goods", "/item/v1/goods", "https://example.invalid/x", "address/../goods", "", None):
        with pytest.raises(esm.EsmNotAllowed):
            esm._get_json(name, "x.y.z")
    assert wire.calls == []


def test_allow_list_is_read_only_and_frozen():
    assert set(esm.READ_PATHS) == set(esm.CHECK_LABELS) == {"address", "shipping_place", "bundle_policy", "dispatch_policy"}
    for path in esm.READ_PATHS.values():
        assert path.startswith("/") and "?" not in path and ".." not in path and "{" not in path
        assert path != "/item/v1/goods" and not path.startswith("/item/v1/goods/"), "상품 등록 · 수정 주소는 목록에 없다"
    with pytest.raises(TypeError):
        esm.READ_PATHS["goods"] = "/item/v1/goods"          # type: ignore[index]
    with pytest.raises(TypeError):
        esm.SITE_CODES["x"] = "X"                           # type: ignore[index]


def test_no_function_lets_the_caller_pick_method_url_or_body():
    """POST · PUT · DELETE를 보낼 손잡이가 없다 — 이 모듈의 어떤 함수도 방식 · 주소 · 본문을 인자로 받지 않는다."""
    forbidden = {"method", "verb", "url", "path", "endpoint", "data", "json", "body", "payload", "params", "files"}
    funcs = [f for _n, f in inspect.getmembers(esm, inspect.isfunction) if f.__module__ == esm.__name__]
    assert {f.__name__ for f in funcs} >= {"sign_token", "check_connection", "_get_json"}
    for f in funcs:
        names = set(inspect.signature(f).parameters)
        assert not names & forbidden, (f.__name__, names & forbidden)
        assert not any(p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD) for p in inspect.signature(f).parameters.values()), f.__name__
    for name in ("post", "put", "patch", "delete", "request", "session", "send"):
        assert not hasattr(esm, name) and not hasattr(esm, "_" + name), name


@pytest.mark.parametrize("verb", ["post", "put", "patch", "delete"])
def test_write_verbs_are_never_sent(on, monkeypatch, verb):
    """쓰기 방식이 한 번이라도 나가면 그 자리에서 터지게 해 두고 모든 길을 돌린다."""
    def _boom(*_a, **_k):
        raise AssertionError(f"write verb used: {verb}")
    monkeypatch.setattr(requests, verb, _boom)
    monkeypatch.setattr(requests.sessions.Session, verb, _boom)
    wire = _Wire(monkeypatch)
    esm.check_connection(MASTER, SELLERS)
    assert wire.calls and {m for m, _u, _k in wire.calls} == {"GET"}


# ── 연결 확인 결과 ─────────────────────────────────────────────────────────

#: 대조가 끝난 뒤의 모습을 흉내 내는 **시험용** 칸 이름(실제 ESM 응답의 이름이 아니다).
_FAKE_KEYS = {"address": "fakeAddresses", "shipping_place": "fakePlaces",
              "bundle_policy": "fakePolicies", "dispatch_policy": "fakeDispatch"}


@pytest.fixture
def confirmed(monkeypatch):
    monkeypatch.setattr(esm, "LIST_KEYS", dict(_FAKE_KEYS))


def test_response_shapes_are_not_confirmed_yet():
    """응답 모양은 아직 대조 전이다 — 칸 이름이 하나도 적혀 있지 않아야 한다(짐작으로 채우지 않는다)."""
    assert dict(esm.LIST_KEYS) == {}
    with pytest.raises(TypeError):
        esm.LIST_KEYS["address"] = "x"


#: 200으로 오는 응답 — 오류 봉투도, 그럴듯한 목록도 섞여 있다. 대조 전에는 어느 것도 「있음」이 아니다.
_BODIES_200 = [
    {"resultCode": 4001, "message": "invalid token", "errors": ["invalid token"]},
    {"resultCode": "E401", "message": "permission denied", "errors": [{"code": "NO_AUTH"}]},
    {"errors": ["invalid token"]},
    {"resultCode": 1000, "data": None, "warnings": ["deprecated"]},
    [None], {"data": [{}]}, [{"addrNo": 1}], {"data": [{"addrNo": 1}]}, [], {"data": []}, {}, "text", 7, None,
]


@pytest.mark.parametrize("body", _BODIES_200)
def test_a_200_is_never_read_as_exists_before_the_shape_is_confirmed(on, monkeypatch, body):
    wire = _Wire(monkeypatch, lambda m, url, kw: _Resp(200, json.dumps(body)))
    got = esm.check_connection(MASTER, SELLERS)

    assert got["enabled"] and got["ok"] is False, "거절된 토큰을 연결됨으로 읽지 않는다"
    assert len(wire.calls) == 2 * len(esm.READ_PATHS)
    for site in got["sites"].values():
        for check in site["checks"].values():
            assert check == {"state": esm.STATE_UNKNOWN, "error": "", "http_status": 200}


def test_result_says_what_exists_per_site_once_confirmed(on, confirmed, monkeypatch):
    bodies = {
        esm.READ_PATHS["address"]: json.dumps({"fakeAddresses": [{"addrNo": 1}, {"addrNo": 2}]}),
        esm.READ_PATHS["shipping_place"]: json.dumps({"fakePlaces": []}),
        esm.READ_PATHS["bundle_policy"]: json.dumps({"resultCode": 0, "fakePolicies": [{"policyNo": 9}]}),
        esm.READ_PATHS["dispatch_policy"]: json.dumps({"resultCode": 0, "message": "ok", "errors": ["x"]}),
    }
    _Wire(monkeypatch, lambda m, url, kw: _Resp(200, bodies[urlsplit(url).path]))
    got = esm.check_connection(MASTER, {"gmarket": "s1"})

    assert got["enabled"] and got["ok"] is False and got["reason"] == ""
    assert got["sites"]["auction"] == {"seller_id_set": False, "checks": {}}
    checks = got["sites"]["gmarket"]["checks"]
    assert list(checks) == list(esm.READ_PATHS)
    assert (checks["address"]["state"], checks["address"]["count"]) == (esm.STATE_EXISTS, 2)
    assert (checks["shipping_place"]["state"], checks["shipping_place"]["count"]) == (esm.STATE_MISSING, 0)
    assert checks["bundle_policy"]["state"] == esm.STATE_EXISTS
    assert checks["dispatch_policy"]["state"] == esm.STATE_UNKNOWN, "대조한 칸이 없으면 다른 목록을 대신 세지 않는다"


def test_ok_needs_every_check_to_exist(on, confirmed, monkeypatch):
    def _answer(_m, url, _kw):
        check = next(k for k, v in esm.READ_PATHS.items() if v == urlsplit(url).path)
        return _Resp(200, json.dumps({_FAKE_KEYS[check]: [{"no": 1}]}))
    _Wire(monkeypatch, _answer)
    assert esm.check_connection(MASTER, SELLERS)["ok"] is True

    def _one_unknown(m, url, kw):
        return _Resp(200, "{}") if urlsplit(url).path == esm.READ_PATHS["dispatch_policy"] else _answer(m, url, kw)
    _Wire(monkeypatch, _one_unknown)
    assert esm.check_connection(MASTER, SELLERS)["ok"] is False, "하나라도 unknown이면 ok가 아니다"


@pytest.mark.parametrize("data,count", [
    ({"fakeAddresses": []}, 0), ({"fakeAddresses": [{"a": 1}, {"a": 2}], "errors": ["x"]}, 2),
    ({"errors": ["invalid token"]}, None), ({"a": [1]}, None), ([{"a": 1}], None), ([], None),      # 다른 목록 · 맨 목록
    ({"fakeAddresses": [None]}, None), ({"fakeAddresses": [{}]}, None), ({"fakeAddresses": [1]}, None),   # 줄이 아닌 것
    ({"fakeAddresses": {"b": [1]}}, None), ({"fakeAddresses": None}, None),
    ({}, None), ("text", None), (None, None), (7, None),
])
def test_count_is_never_guessed(confirmed, data, count):
    assert esm._count_items("address", data) == count
    assert esm._count_items("not_a_check", data) is None


def test_count_is_none_for_everything_while_unconfirmed():
    for data in ([{"a": 1}], {"a": [{"b": 1}]}, {"fakeAddresses": [{"a": 1}]}, []):
        for check in esm.READ_PATHS:
            assert esm._count_items(check, data) is None


# ── 토큰 수명 · 비밀 값 ────────────────────────────────────────────────────

def test_every_request_carries_a_fresh_token(on, monkeypatch):
    """조회 하나가 20초 넘게 걸려도, 다음 조회는 수명이 다한 토큰으로 나가지 않는다."""
    clock = {"t": 1_800_000_000.0}
    monkeypatch.setattr(esm.time, "time", lambda: clock["t"])
    left = []

    def _slow(_m, _url, kw):
        claims = json.loads(_unb64(kw["headers"]["Authorization"].split(" ", 1)[1].split(".")[1]))
        left.append(claims["exp"] - clock["t"])
        clock["t"] += 21
        return _Resp(200, "[]")
    wire = _Wire(monkeypatch, _slow)
    esm.check_connection(MASTER, {"gmarket": "s1"})

    assert len(left) == len(esm.READ_PATHS) and all(s == esm.TOKEN_TTL_SEC for s in left), left
    assert len(set(wire.tokens())) == len(esm.READ_PATHS)


def test_unencodable_secret_does_not_leak(monkeypatch, caplog):
    bad = "FAKEsecretZZZ\udc80tail"
    real = esm.os.getenv
    monkeypatch.setenv(esm.ENABLE_ENV, "1")
    monkeypatch.setattr(esm.os, "getenv", lambda name, *a: bad if name == esm.SECRET_ENV else real(name, *a))
    wire = _Wire(monkeypatch)

    with caplog.at_level(logging.DEBUG):
        got = esm.check_connection(MASTER, SELLERS)
    assert got == {"enabled": True, "reason": "bad_secret", "ok": False, "sites": {}} and wire.calls == []
    with pytest.raises(esm.EsmError) as caught:
        esm.sign_token(MASTER, "gmarket", "s1")
    exc = caught.value
    assert str(exc) == "bad_secret" and exc.__cause__ is None and exc.__suppress_context__
    text = repr(got) + str(exc) + repr(exc) + repr(exc.args) + caplog.text
    assert "FAKEsecretZZZ" not in text


def test_client_does_not_claim_to_keep_the_http_library_unloaded():
    """모듈을 불러온다고 통신이 나가지는 않지만, 「통신 라이브러리를 안 불러온다」고 약속하지는 않는다(이미 불려 있을 수 있다)."""
    assert "불러오지도 않는다" not in (esm.__doc__ or "")


def test_no_seller_ids_or_master_id(on, monkeypatch):
    wire = _Wire(monkeypatch)
    assert esm.check_connection("", SELLERS) == {"enabled": True, "reason": "master_id_missing", "ok": False, "sites": {}}
    got = esm.check_connection(MASTER, {})
    assert got["ok"] is False and got["reason"] == "seller_id_missing"
    assert all(not s["seller_id_set"] for s in got["sites"].values())
    assert wire.calls == []


@pytest.mark.parametrize("status", [401, 403])
def test_auth_failure_stops_knocking(on, monkeypatch, status):
    wire = _Wire(monkeypatch, lambda m, u, kw: _Resp(status, json.dumps({"echo": kw["headers"]["Authorization"]})))
    got = esm.check_connection(MASTER, SELLERS)

    assert got["ok"] is False and len(wire.calls) == 2, "사이트마다 한 번만 두드린다"
    for site in got["sites"].values():
        states = [c["state"] for c in site["checks"].values()]
        assert states == [esm.STATE_ERROR] + [esm.STATE_SKIPPED] * (len(esm.READ_PATHS) - 1)
        first = site["checks"]["address"]
        assert first["http_status"] == status and first["error"] == "http"


# ── 실패해도 새지 않는다 ───────────────────────────────────────────────────

def _run_and_collect(caplog, monkeypatch, answer):
    wire = _Wire(monkeypatch, answer)
    with caplog.at_level(logging.DEBUG):
        got = esm.check_connection(MASTER, SELLERS)
    text = json.dumps(got, ensure_ascii=False) + repr(got) + caplog.text + "".join(
        repr(r.args) + str(r.msg) for r in caplog.records)
    return got, wire, text


def test_non_200_does_not_leak(on, monkeypatch, caplog):
    def answer(_m, _u, kw):
        return _Resp(500, "upstream said: " + kw["headers"]["Authorization"])
    got, wire, text = _run_and_collect(caplog, monkeypatch, answer)

    assert got["ok"] is False and len(wire.calls) == len(esm.READ_PATHS) * 2
    for site in got["sites"].values():
        for c in site["checks"].values():
            assert c == {"state": esm.STATE_ERROR, "error": "http", "http_status": 500}
    assert not _leaks(text, SECRET, *wire.tokens())


def test_malformed_json_does_not_leak(on, monkeypatch, caplog):
    def answer(_m, _u, kw):
        return _Resp(200, "<html>" + kw["headers"]["Authorization"] + "</html>")
    got, wire, text = _run_and_collect(caplog, monkeypatch, answer)

    assert got["ok"] is False
    for site in got["sites"].values():
        for c in site["checks"].values():
            assert c["state"] == esm.STATE_ERROR and c["error"] == "bad_json"
    assert not _leaks(text, SECRET, *wire.tokens())


def test_transport_error_does_not_leak(on, monkeypatch, caplog):
    seen = []

    def answer(_m, url, kw):
        seen.append(kw["headers"]["Authorization"])
        raise requests.exceptions.ConnectTimeout(f"timed out {url} headers={kw['headers']} secret={SECRET}")
    got, wire, text = _run_and_collect(caplog, monkeypatch, answer)

    assert got["ok"] is False and seen
    for site in got["sites"].values():
        for c in site["checks"].values():
            assert c == {"state": esm.STATE_ERROR, "error": "network:ConnectTimeout", "http_status": 0}
    assert not _leaks(text, SECRET, *wire.tokens(), *seen)


def test_success_logs_and_result_carry_no_secret(on, monkeypatch, caplog):
    monkeypatch.setattr(esm, "LIST_KEYS", {k: "fakeItems" for k in esm.READ_PATHS})
    got, wire, text = _run_and_collect(caplog, monkeypatch,
                                       lambda m, u, kw: _Resp(200, json.dumps({"fakeItems": [{"no": 1}]})))
    assert got["ok"] is True
    assert not _leaks(text, SECRET, *wire.tokens())
    assert not _leaks(repr(vars(esm)), SECRET, *wire.tokens()), "모듈이 비밀 값 · 토큰을 보관하지 않는다"


def test_error_text_is_fixed_words(on):
    for exc in (esm.EsmDisabled("flag_off"), esm.EsmNotAllowed("not_allowed"), esm.EsmError("bad_id")):
        assert isinstance(exc, esm.EsmError) and not _leaks(str(exc) + repr(exc), SECRET)
