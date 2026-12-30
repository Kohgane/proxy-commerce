"""tests/test_round6_dispatch_1231.py — 등록·마켓 연결의 남은 거짓말과 개발 말(12-31 6차).

1 업로더를 못 불러오면 「대기」가 아니라 실패다(꺼내 보내는 것이 없는 대기열이었다) · 2 쇼피파이 연결 확인의 진단은 관리자와 기록에만 ·
3 스마트스토어 마켓 줄에 네이버 원문이 없다 · 4 쿠팡 불러오기 문장 · 5 인보이스 올리기 실패의 원문은 관리자 칸에만 ·
6 11번가 칸 이름 · 7 사전에 죽은 열쇠가 없다 · 8 쇼피파이가 상품을 거절한 사유를 고칠 말로.
함수는 진짜를 부르고, 마켓 호출만 가짜다(네트워크 없음).
"""
from __future__ import annotations

import importlib
import json
import logging
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
TPL = ROOT / "src" / "seller_console" / "templates"
LOCALE = ROOT / "src" / "seller_console" / "locale" / "en"
#: 판매자 문장에 나오면 안 되는 말 — 응답 번호, 설정 이름, 권한 이름, 내부 상태 이름, 예외 이름.
DEV = re.compile(r"HTTP|\b[1-5]\d\d\b|SHOPIFY_|COUPANG_|NAVER_|ELEVENST_|스코프|토큰|token|API|JSON|GraphQL|graphql|client_credentials|"
                 r"shpat_|shpss_|atkn_|http_status|Error\b|internal_error|api_error|None|null|큐에|Cloudinary|환경변수")
EMOJI = re.compile("[\u2600-\u27bf\ufe0f\U0001f000-\U0001faff]")


def _clean(text):
    assert text and not DEV.search(text) and not EMOJI.search(text), text
    return text


def _app():
    from src.order_webhook import app
    app.config["TESTING"] = True
    return app


class _As:
    """요청 안에서 그 사람으로 — 관리자 판정(`_viewer_is_admin`)이 세션을 진짜로 읽는다."""

    def __init__(self, role):
        self.role = role

    def __enter__(self):
        from flask import session
        self.ctx = _app().test_request_context("/seller/collect")
        self.ctx.push()
        session.update(user_id="r6-" + self.role, user_email=f"r6-{self.role}@example.com", user_role=self.role)
        return self

    def __exit__(self, *exc):
        self.ctx.pop()


def _en(name):
    return json.loads((LOCALE / name).read_text(encoding="utf-8"))


# ── 1: 업로더를 불러오지 못하면 실패다 ────────────────────────────────────────────────────
_MODULES = [
    ("coupang", "src.channel_sync", "coupang_uploader", "쿠팡"),
    ("smartstore", "src.channel_sync", "smartstore_uploader", "스마트스토어"),
    ("elevenst", "src.channel_sync", "elevenst_uploader", "11번가"),
    ("woocommerce", "src.vendors", "woocommerce_client", "WooCommerce"),
]


def _without_module(monkeypatch, package, name):
    """`from 패키지 import 이름`이 ImportError가 되게 — 이미 불러온 적이 있어도(패키지에 붙은 속성까지 뗀다)."""
    pkg = importlib.import_module(package)
    monkeypatch.delattr(pkg, name, raising=False)
    monkeypatch.setitem(sys.modules, f"{package}.{name}", None)


@pytest.mark.parametrize("market, package, name, label", _MODULES, ids=[m[0] for m in _MODULES])
def test_missing_uploader_is_an_honest_failure(monkeypatch, caplog, market, package, name, label):
    from src.seller_console import upload_dispatcher as U
    _without_module(monkeypatch, package, name)
    product = {"title": "머그컵", "price": 1000}
    with caplog.at_level(logging.WARNING, logger=U.logger.name), _As("seller"):
        out = getattr(U.UploadDispatcher(), "_upload_" + market)(product)
    assert out.success is False and out.queued is False and out.prepared is False
    assert out.error_code == "module_missing"
    assert _clean(out.message) == f"지금은 {label}에 올릴 수 없어요. 문의해 주세요."
    assert out.details == [] and not out.hint                           # 연결 키를 다시 넣으라고 하지 않는다(키 문제가 아니다)
    assert any(name in rec.getMessage() for rec in caplog.records)       # 불러오기 오류 원문은 기록에 남는다
    with _As("admin"):
        seen = getattr(U.UploadDispatcher(), "_upload_" + market)(product)
    assert seen.queued is False and seen.message == out.message
    assert len(seen.details) == 1 and "Error" in seen.details[0] and name in seen.details[0]


def test_failed_module_counts_as_failed_in_the_answer(monkeypatch):
    from src.seller_console import upload_dispatcher as U
    _without_module(monkeypatch, "src.channel_sync", "elevenst_uploader")
    with _As("seller"):
        row = U.UploadDispatcher()._upload_elevenst({"title": "머그컵", "price": 1000})
    result = U.DispatchResult(product_url="", results=[row], total=1, failed=1)
    body = result.to_dict()
    assert body["queued"] == 0 and body["failed"] == 1
    assert body["results"][0]["queued"] is False and body["results"][0]["success"] is False
    assert body["results"][0]["retryable"] is False                      # 다시 눌러도 같은 답이다
    assert not hasattr(U, "_pending_queue")
    assert not hasattr(U.UploadDispatcher, "get_pending_queue") and not hasattr(U.UploadDispatcher, "clear_pending_queue")


def test_result_screens_no_longer_say_waiting():
    preview = (TPL / "collect_preview.html").read_text(encoding="utf-8")
    start = preview.index("function renderUploadResults")
    render = preview[start:preview.index("function _kgpSignalReady", start)]      # 결과 뱃지 + 마켓별 영수증 줄
    assert "등록 대기" not in render and "['대기'" not in render
    assert "— 실패" in render and "등록 결과 확인 필요" in render
    flow = (TPL / "_m5_flow.html").read_text(encoding="utf-8")
    assert "대기열에 들어감" not in flow and "(r.success ? '등록됨' : '실패')" in flow


# ── 2: 쇼피파이 연결 확인 — 진단은 관리자와 기록에만 ──────────────────────────────────────
def _response(status_code, body):
    response = Mock()
    response.status_code = status_code
    response.json.return_value = body
    response.headers = {}
    response.reason = "mock"
    response.text = json.dumps(body)
    return response


@pytest.fixture()
def shopify_env(monkeypatch):
    import os
    from src.markets.adapters import shopify as S
    for key in [k for k in os.environ if k.startswith("SHOPIFY_")]:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("SHOPIFY_SHOP", "round6-test.myshopify.com")
    monkeypatch.setenv("SHOPIFY_AUTO_TOKEN", "shpss_round6secretvalue")
    monkeypatch.setattr(S, "_cc_token_cache", {})


def _check(response):
    from src.markets.adapters.shopify import ShopifyAdapter
    session = Mock()
    session.request.return_value = response
    session.post.return_value = response
    return ShopifyAdapter(session=session, sleep_fn=lambda _: None).check_connection()


_AUTH_BODY = {"errors": "[API] Invalid API key or access token (unrecognized login or wrong password)"}


@pytest.mark.parametrize("code, must", [(401, "연결 정보를 다시 넣고 ‘연결 확인’을 눌러 주세요"), (403, "권한")])
def test_shopify_auth_failure_is_one_plain_sentence_for_sellers(shopify_env, caplog, code, must):
    from src.markets.adapters import shopify as S
    with caplog.at_level(logging.WARNING, logger=S.logger.name), _As("seller"):
        out = _check(_response(code, _AUTH_BODY))
    assert out["ok"] is False and out["status"] == "api_error" and out["http_status"] == code
    assert must in _clean(out["message"]) and "쇼피파이" in out["message"]
    assert "[" not in out["message"] and "접두사" not in out["message"]
    assert set(out) == {"ok", "status", "message", "http_status"}          # 원문·진단 칸은 판매자 답에 없다
    assert "shpss_round6secretvalue" not in json.dumps(out, ensure_ascii=False)
    logged = " ".join(rec.getMessage() for rec in caplog.records)
    assert "토큰 접두사" in logged and "round6-test.myshopify.com" in logged   # 진단은 기록에 남는다
    assert "round6secretvalue" not in logged                              # 값은 어디에도 남기지 않는다
    with _As("admin"):
        seen = _check(_response(code, _AUTH_BODY))
    assert seen["message"] == out["message"]                              # 문장은 같고, 진단은 따로 실린다
    assert "토큰 접두사: shpss_…" in seen["admin_detail"] and "Invalid API key" in seen["reason"]
    assert not EMOJI.search(json.dumps(seen, ensure_ascii=False))


def test_shopify_auth_failure_outside_a_request_keeps_the_diagnostics(shopify_env):
    out = _check(_response(401, _AUTH_BODY))                               # 요청 밖 = 서버 자신(크론·진단 스크립트)
    assert "테스트한 상점" in out["admin_detail"] and "테스트한 상점" not in out["message"]


def test_shopify_permission_answer_and_key_exchange_failure_are_plain(shopify_env, monkeypatch):
    denied = _response(200, {"errors": [{"message": "Access denied for shop field. Required access: `read_products` access scope."}]})
    with _As("seller"):
        out = _check(denied)
    assert out["status"] == "scope_insufficient" and "권한" in _clean(out["message"]) and "reason" not in out
    with _As("admin"):
        assert "read_products" in _check(denied)["admin_detail"]
    monkeypatch.setenv("SHOPIFY_CLIENT_ID", "cid")
    monkeypatch.setenv("SHOPIFY_CLIENT_SECRET", "shpss_bad")
    monkeypatch.delenv("SHOPIFY_AUTO_TOKEN", raising=False)
    with _As("seller"):
        grant = _check(_response(401, {"error": "invalid_client"}))
    assert grant["ok"] is False and set(grant) == {"ok", "status", "message"}
    assert _clean(grant["message"]).startswith("쇼피파이 연결 키가 맞지 않거나 권한이 부족해요.") and "마켓 연결 › 쇼피파이" in grant["message"]


def test_shopify_missing_settings_names_stay_with_admins(monkeypatch):
    import os
    from src.markets.adapters.shopify import ShopifyAdapter
    for key in [k for k in os.environ if k.startswith("SHOPIFY_")]:
        monkeypatch.delenv(key, raising=False)
    with _As("seller"):
        out = ShopifyAdapter().check_connection()
    assert out == {"ok": False, "status": "not_configured", "message": "쇼피파이 연결 설정이 누락되었습니다."}
    with _As("admin"):
        assert ShopifyAdapter().check_connection()["missing_env"]


def test_diagnostics_still_sort_the_shopify_failure_without_raw_fields(shopify_env, monkeypatch):
    from src.markets.adapters.shopify import ShopifyAdapter
    from src.seller_console import market_integration_diagnostics as D
    real = ShopifyAdapter.check_connection

    def _answer(code):
        session = Mock()
        session.request.return_value = session.post.return_value = _response(code, _AUTH_BODY)
        return real(ShopifyAdapter(session=session, sleep_fn=lambda _: None))

    for code, status in ((401, "token_expired"), (403, "scope_insufficient")):
        monkeypatch.setattr(ShopifyAdapter, "check_connection", lambda self, code=code: _answer(code))
        with _As("seller"):
            step = D._shopify_read_step()
        assert step["ok"] is False and step["error_code"] == status
        assert "접두사" not in step["detail"] and "Invalid API key" not in step["detail"]
        with _As("admin"):
            assert "Invalid API key" in D._shopify_read_step()["detail"]


# ── 3: 스마트스토어 마켓 줄 — 네이버 원문은 관리자에게만 ─────────────────────────────────
_NAVER_RAW = '토큰 발급 실패 — HTTP 403 {"code":"GW.IP_NOT_ALLOWED","message":"허용되지 않은 IP"}'


def _choices(monkeypatch, role, *, approved, isolated=False, count_raw=""):
    from src.seller_console import market_credentials as mc, smartstore_routing as R
    probe = {"ok": approved, "state": "ok" if approved else "fail", "raw": "" if approved else _NAVER_RAW,
             "count": None, "count_raw": count_raw, "suspended": None}
    monkeypatch.setattr(R, "probe_all", lambda **k: [])
    monkeypatch.setattr(R, "probe", lambda store="", **k: dict(probe))
    monkeypatch.setattr(R, "approved", lambda store="": approved)
    monkeypatch.setattr(mc, "isolation_active", lambda: isolated)
    with _As(role):
        return R.store_choices({"title": "머그컵"})


@pytest.mark.parametrize("isolated", [False, True], ids=["shared-store", "own-key"])
def test_store_rows_never_carry_the_naver_answer_for_sellers(monkeypatch, isolated):
    rows = _choices(monkeypatch, "seller", approved=False, isolated=isolated)
    assert rows
    for row in rows:
        for key in ("note", "pending_why", "pending_head", "limit_text"):
            assert "GW." not in row[key] and "403" not in row[key] and "토큰" not in row[key] and "{" not in row[key], (key, row[key])
        assert row["pending_why"] and row["pending_head"]
    if not isolated:
        from src.seller_console import smartstore_routing as R
        assert {row["pending_why"] for row in rows} == {R.SELLER_UNCONFIRMED}
        assert "GW.IP_NOT_ALLOWED" in _choices(monkeypatch, "admin", approved=False)[0]["pending_why"]   # 관리자는 원문


def test_store_count_failure_reason_is_for_admins_only(monkeypatch):
    raw = 'HTTP 500 {"code":"GW.INTERNAL","message":"boom"}'
    rows = _choices(monkeypatch, "seller", approved=True, count_raw=raw)
    for row in rows:
        assert row["limit_text"].endswith("— 지금은 상품 수를 확인하지 못했어요") and "?/" in row["limit_text"]
        assert "GW." not in row["limit_text"] and "500" not in row["limit_text"]
    assert all(raw in row["limit_text"] for row in _choices(monkeypatch, "admin", approved=True, count_raw=raw))


# ── 4: 쿠팡 「출고지·반품지 불러오기」 ────────────────────────────────────────────────────
def _fake_uploader(monkeypatch, **attrs):
    from src.seller_console import coupang_shipping_lookup as L
    up = SimpleNamespace(**{"access_key": "", "secret_key": "", "vendor_id": "", **attrs})
    monkeypatch.setattr(L, "_uploader", lambda account: up)
    return L


def test_coupang_lookup_without_keys_asks_for_connection_details(monkeypatch):
    L = _fake_uploader(monkeypatch)
    with _As("seller"):
        out = L.fetch("")
    assert out["ok"] is False
    assert _clean(out["reason"]) == "쿠팡 연결 정보를 먼저 저장해 주세요. 마켓 연결 › 쿠팡에서 넣을 수 있어요."


def test_coupang_lookup_blocked_keys_reason_is_for_admins_only(monkeypatch, caplog):
    from src.pipeline import coupang_replicate as C
    why = "두 이름에 다른 값: COUPANG_WOOJOO_ACCESS_KEY ≠ COUPANG_WJ_ACCESS_KEY"
    monkeypatch.setattr(C, "account_cred_problem", lambda account: why)
    L = _fake_uploader(monkeypatch, vendor_id="A00000001")
    with caplog.at_level(logging.WARNING, logger=L.logger.name), _As("seller"):
        out = L.fetch("woojoo")
    assert _clean(out["reason"]) == "쿠팡 연결 정보가 서로 맞지 않아요. 마켓 연결 › 쿠팡에서 연결 정보를 다시 넣고 저장해 주세요."
    assert any(why in rec.getMessage() for rec in caplog.records)
    with _As("admin"):
        assert L.fetch("woojoo")["reason"] == "쿠팡 키 사용 안 함 — " + why


def test_coupang_lookup_unreadable_keys_sentence(monkeypatch):
    from src.seller_console import coupang_shipping_lookup as L

    def boom(account):
        raise KeyError("COUPANG_ACCESS_KEY")
    monkeypatch.setattr(L, "_uploader", boom)
    with _As("seller"):
        out = L.fetch("gogane")
    assert out["ok"] is False
    assert _clean(out["reason"]) == "쿠팡 연결 정보를 읽지 못했어요. 마켓 연결 › 쿠팡에서 연결 정보를 다시 저장해 주세요."


# ── 5: 쿠팡 인보이스 파일 — 저장소 사유는 관리자 칸에만 ──────────────────────────────────
_PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32
_HOST_RAW = "Cloudinary 자격 미설정: CLOUDINARY_API_SECRET"


def test_invoice_upload_reason_goes_to_an_admin_only_field(monkeypatch, caplog):
    from src.media import image_pipeline as P
    from src.seller_console import coupang_invoice as I
    monkeypatch.setattr(P, "upload_bytes", lambda *a, **k: {"ok": False, "error": _HOST_RAW})
    with caplog.at_level(logging.WARNING, logger=I.logger.name), _As("seller"):
        out = I.upload_invoice(_PNG, "a.png")
    assert out["ok"] is False and "admin_detail" not in out
    assert out["error"] == "파일을 올리지 못했어요. 잠시 후 다시 올려 주세요. 계속되면 문의해 주세요."
    assert _HOST_RAW not in json.dumps(out, ensure_ascii=False)
    assert any(_HOST_RAW in rec.getMessage() for rec in caplog.records)
    with _As("admin"):
        seen = I.upload_invoice(_PNG, "a.png")
    assert seen["error"] == out["error"] and seen["admin_detail"] == _HOST_RAW


def test_invoice_save_reason_goes_to_an_admin_only_field(monkeypatch):
    from src.media import image_pipeline as P
    from src.seller_console import coupang_invoice as I, market_credentials as mc
    monkeypatch.setattr(P, "upload_bytes", lambda *a, **k: {"ok": True, "secure_url": "https://example.com/i.png"})

    def boom(*a, **k):
        raise RuntimeError("저장한 값이 다시 읽히지 않습니다(1칸: COUPANG_INVOICE_DOCUMENT_URL)")
    monkeypatch.setattr(mc, "save", boom)
    with _As("seller"):
        out = I.save_invoice("r6-seller", _PNG, "a.png")
    assert out["ok"] is False and "admin_detail" not in out and "COUPANG_" not in json.dumps(out, ensure_ascii=False)
    assert out["error"].startswith("파일은 올렸지만 저장하지 못했어요")
    with _As("admin"):
        seen = I.save_invoice("r6-seller", _PNG, "a.png")
    assert seen["error"] == out["error"] and "COUPANG_INVOICE_DOCUMENT_URL" in seen["admin_detail"]


# ── 6: 11번가 칸 이름 · 저장 거절 문장 ────────────────────────────────────────────────────
def test_elevenst_field_is_named_connection_key_and_help_keeps_the_site_label():
    from src.seller_console import market_credentials as mc
    (field,) = [f for f in mc.MARKET_CRED_FIELDS["elevenst"] if f["env"] == "ELEVENST_API_KEY"]
    assert field["label"] == "연결 키" and field["secret"] and field["required"]
    assert "‘API Key’" in field["help"] and "11번가 셀러오피스" in field["help"]   # 11번가 화면에서 찾을 이름은 도움말에 남긴다
    server = _en("markets_connect_server.json")
    assert server["연결 키"] == "Connection key" and "API Key" in server[field["help"]]
    shown = mc.status("r6-nobody", "elevenst")["fields"][0]
    assert shown["label"] == "연결 키" and shown["help"] == field["help"]


def test_elevenst_drawer_shows_the_new_name(monkeypatch):
    monkeypatch.delenv("SELLER_CONSOLE_AUTH", raising=False)
    client = _app().test_client()
    with client.session_transaction() as s:
        s.update(user_id="r6-seller", user_email="r6-seller@example.com", user_role="seller")
    html = client.get("/seller/markets/connect/elevenst").get_data(as_text=True)
    form = html[html.index('data-market="elevenst"'):]
    form = form[:form.index("</form>")]
    assert 'name="ELEVENST_API_KEY"' in form and "연결 키" in form and 'placeholder="연결 키 입력"' in form
    assert "‘API Key’라고 적힌 값이에요" in form and ">API Key" not in form and 'placeholder="API Key 입력"' not in form


def test_saving_unknown_names_does_not_print_them_to_sellers(monkeypatch, caplog, tmp_path):
    from src.seller_console import market_credentials as mc
    monkeypatch.setattr(mc, "_load_all", lambda sid: {})
    with caplog.at_level(logging.WARNING, logger=mc.logger.name), _As("seller"):
        with pytest.raises(ValueError) as seller:
            mc.save("r6-seller", "coupang", {"NOT_A_FIELD": "1"})
        with pytest.raises(ValueError) as profile:
            mc.save_account_profile("r6-seller", "gogane", {"COUPANG_ACCESS_KEY": "1"})
    for said in (str(seller.value), str(profile.value)):
        assert said == "저장할 값이 없어요. 칸에 값을 넣은 뒤 다시 저장해 주세요."
    assert any("NOT_A_FIELD" in rec.getMessage() for rec in caplog.records)
    with _As("admin"), pytest.raises(ValueError) as admin:
        mc.save("r6-seller", "coupang", {"NOT_A_FIELD": "1"})
    assert str(admin.value) == "저장할 값이 없습니다 — 이 마켓에 없는 칸: NOT_A_FIELD"
    server = _en("markets_connect_server.json")
    assert server["저장할 값이 없어요. 칸에 값을 넣은 뒤 다시 저장해 주세요."]


def test_server_side_secret_placeholder_has_no_developer_word(monkeypatch):
    from src.seller_console import market_credentials as mc
    monkeypatch.setattr(mc, "_load_all", lambda sid: {})
    monkeypatch.setattr(mc, "env_fallback_allowed", lambda: True)
    monkeypatch.setenv("ELEVENST_API_KEY", "server-side-value")
    shown = mc.status("r6-shared", "elevenst")["fields"][0]
    assert shown["from_global"] and shown["display"] == "(고가브릿지에 저장된 값)" and "server-side-value" not in json.dumps(shown)


# ── 7: 사전 — 죽은 열쇠가 없고, 새 문장마다 영어가 한 번 있다 ────────────────────────────
_GONE = (
    "접근 토큰 (선택)",
    "스마트스토어 키가 맞지 않아요 — 마켓 연결에서 애플리케이션 ID와 시크릿을 다시 넣어 주세요.",
    "파일을 올리지 못했습니다 — {why}",
    "파일은 올렸지만 저장하지 못했습니다 — {why}",
    "쿠팡 자격을 읽지 못했습니다.",
    "쿠팡 API 키와 업체코드를 먼저 저장해 주세요.",
    "이 마켓의 판매수수료율이 아직 없어요. 수수료율을 모르는 동안에는 준비도 보류해요 — 다른 마켓의 수수료율로 대신 계산하지 않아요.",
    "등록 시트는 마켓 판매자 화면에 넣을 값을 모아 점검한 것이에요. 시트를 열어도 마켓에는 아무것도 보내지 않아요.",
)
_NOW = (
    "쿠팡 연결 정보를 먼저 저장해 주세요. 마켓 연결 › 쿠팡에서 넣을 수 있어요.",
    "쿠팡 연결 정보를 읽지 못했어요. 마켓 연결 › 쿠팡에서 연결 정보를 다시 저장해 주세요.",
    "쿠팡 연결 정보가 서로 맞지 않아요. 마켓 연결 › 쿠팡에서 연결 정보를 다시 넣고 저장해 주세요.",
    "쿠팡 키 사용 안 함 — {why}",
    "저장할 값이 없어요. 칸에 값을 넣은 뒤 다시 저장해 주세요.",
    "연결 키",
    "파일을 올리지 못했어요. 잠시 후 다시 올려 주세요. 계속되면 문의해 주세요.",
    "파일은 올렸지만 저장하지 못했어요 — 저희 쪽 문제예요. 잠시 후 다시 올려 주세요. 계속되면 문의해 주세요.",
    "스마트스토어 키가 맞지 않아요 — 마켓 연결에서 Client ID와 Client Secret을 다시 넣어 주세요.",
)


def test_connect_catalogs_drop_dead_keys_and_hold_each_sentence_once():
    client, server, names = _en("markets_connect.json"), _en("markets_connect_server.json"), _en("market_names.json")
    for key in _GONE:
        assert key not in client and key not in server, key
    assert not set(client) & set(server) and not (set(client) | set(server)) & set(names)
    for key in _NOW:
        homes = [name for name, cat in (("client", client), ("server", server)) if key in cat]
        assert len(homes) == 1, (key, homes)
        value = (client if homes == ["client"] else server)[key]
        assert value and not re.search("[가-힣]", value), (key, value)
        assert '"' not in value and "'" not in value and "\\" not in value and not re.search(r"[<>]", value), (key, value)
        assert re.findall(r"\{\w+\}", key) == re.findall(r"\{\w+\}", value), key


def test_every_connect_field_text_has_one_english_entry():
    from src.seller_console import market_credentials as mc
    client, server = _en("markets_connect.json"), _en("markets_connect_server.json")
    for market, fields in mc.MARKET_CRED_FIELDS.items():
        for field in fields:
            for part in ("label", "help", "section"):
                text = field.get(part)
                if text and re.search("[가-힣]", text):
                    assert (text in client) + (text in server) == 1, (market, field["env"], part)


# ── 8: 쇼피파이가 상품을 거절했을 때 ──────────────────────────────────────────────────────
_REJECTS = [
    ({"errors": {"title": ["can't be blank"]}}, "title_missing", "상품명을 넣은 뒤 다시 등록해 주세요"),
    ({"errors": {"title": ["is too long (maximum is 255 characters)"]}}, "title_too_long", "상품명을 줄인 뒤 다시 등록해 주세요"),
    ({"errors": {"variants": ["price must be greater than or equal to 0"]}}, "price_invalid", "판매가가 0보다 큰 숫자인지 확인"),
    ({"errors": {"image": ["Could not download image: https://cdn.example.com/a.jpg"]}}, "image_unreachable", "다른 이미지로 바꾼 뒤"),
    ({"errors": {"base": ["Exceeded maximum number of variants allowed"]}}, "option_limit", "옵션을 줄인 뒤 다시 등록해 주세요"),
    ({"errors": {"options": ["can only have 3 options"]}}, "option_limit", "옵션을 줄인 뒤 다시 등록해 주세요"),
]


def _upload(monkeypatch, response):
    from src.markets.adapters.base import ListingPayload
    from src.markets.adapters.shopify import ShopifyAdapter
    monkeypatch.setattr(ShopifyAdapter, "_idempotency_map", {})
    session = Mock()
    session.request.return_value = response
    adapter = ShopifyAdapter(session=session, sleep_fn=lambda _: None)
    monkeypatch.setattr(adapter, "_shop_profile", lambda: ("USD", "en-US"))
    payload = ListingPayload(title="Blue mug", description="A mug", price=12.5, currency="USD", sku="R6-1", qty=1,
                             options={"images": ["https://example.com/a.jpg"], "idempotency_key": "r6-key"})
    return adapter.upload_product(payload)


@pytest.mark.parametrize("body, kind, must", _REJECTS, ids=[f"{r[1]}-{i}" for i, r in enumerate(_REJECTS)])
def test_shopify_rejection_names_what_to_fix(shopify_env, monkeypatch, body, kind, must):
    monkeypatch.setenv("SHOPIFY_AUTO_TOKEN", "shpat_round6")
    out = _upload(monkeypatch, _response(422, body))
    assert out.ok is False and out.raw["http_status"] == 422 and out.raw["reject_kind"] == kind
    assert must in _clean(out.message) and "쇼피파이" in out.message
    assert out.raw["reason"] and out.raw["reason"] not in out.message      # 원문은 문장이 아니라 기록·관리자 칸으로


def test_unknown_shopify_rejection_keeps_the_generic_sentence(shopify_env, monkeypatch):
    monkeypatch.setenv("SHOPIFY_AUTO_TOKEN", "shpat_round6")
    out = _upload(monkeypatch, _response(422, {"errors": {"product_type": ["is reserved"]}}))
    assert out.raw["reject_kind"] == "" and "is reserved" in out.raw["reason"]
    assert out.message == "쇼피파이가 등록을 받아 주지 않았어요. 상품 정보를 확인한 뒤 다시 등록해 주세요."
    # 422가 아닌 답은 사유 낱말이 비슷해도 건드리지 않는다(연결·권한 문장이 이긴다)
    denied = _upload(monkeypatch, _response(403, {"errors": {"title": ["can't be blank"]}}))
    assert denied.raw["reject_kind"] == "" and "권한" in denied.message


def test_dispatcher_passes_the_mapped_reason_and_keeps_raw_for_admins(monkeypatch, caplog):
    from src.markets.adapters import shopify as S
    from src.markets.adapters.base import ListingResult
    from src.seller_console import upload_dispatcher as U
    raw_reason = "title: [\"can't be blank\"]"
    kind, sentence = S.rejection_reason(raw_reason)

    class _Fake:
        def __init__(self, *a, **k):
            pass

        def validate_listing(self, payload):
            return ListingResult(ok=True, market="shopify", message="ok", raw={})

        def upload_product(self, payload):
            return ListingResult(ok=False, market="shopify", message=self.message,
                                 raw={"status": "api_error", "http_status": 422, "reason": raw_reason, "reject_kind": self.kind})

    monkeypatch.setattr(S, "ShopifyAdapter", _Fake)
    monkeypatch.setattr(U.UploadDispatcher, "sell_price_in", staticmethod(lambda *a, **k: (12.5, "")))
    monkeypatch.setattr(U, "shopify_title", lambda p: "Blue mug")
    product = {"title": "Blue mug", "images": ["https://example.com/a.jpg"]}
    _Fake.message, _Fake.kind = sentence, kind
    with caplog.at_level(logging.WARNING, logger=U.logger.name), _As("seller"):
        out = U.UploadDispatcher()._upload_shopify(product)
    assert out.success is False and _clean(out.message) == sentence and out.details == []
    assert not out.hint                                                   # 문장이 이미 무엇을 고칠지 말한다
    assert any("can't be blank" in rec.getMessage() for rec in caplog.records)
    with _As("admin"):
        seen = U.UploadDispatcher()._upload_shopify(product)
    assert any("can't be blank" in line for line in seen.details) and any("422" in line for line in seen.details)
    _Fake.message, _Fake.kind = "쇼피파이가 등록을 받아 주지 않았어요. 상품 정보를 확인한 뒤 다시 등록해 주세요.", ""
    with _As("seller"):
        generic = U.UploadDispatcher()._upload_shopify(product)
    assert generic.hint == U._SHOPIFY_PRODUCT_HINT and generic.details == []
