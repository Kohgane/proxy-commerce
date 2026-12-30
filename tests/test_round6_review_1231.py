"""tests/test_round6_review_1231.py — 6차 손질 검수에서 이어 붙인 자리들이 다시 떨어지지 않게.

- 휴대폰 문의 화면이 돌아온 경고를 **그 화면에서** 보여 주는가(예전엔 큰 화면 문의함을 열어야 보였다)
- 쿠팡 인보이스 올리기 실패의 원문 칸은 관리자 답에만 있는가
- 고친 이름(「쿠팡 윙 로그인 아이디」·「연결 키」)과 새 문장이 영어 사전에서 한 번씩 찾아지는가
- 없어진 「등록 대기」가 수동 수집 화면과 사전에 남지 않았는가

화면은 실제로 그려서 보고(Flask 테스트 클라이언트), 통신은 하지 않는다.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TPL = ROOT / "src" / "seller_console" / "templates"
LOCALE = ROOT / "src" / "seller_console" / "locale" / "en"


def _cat(name):
    return json.loads((LOCALE / name).read_text(encoding="utf-8"))


def _en(value):
    return value["en"] if isinstance(value, dict) else value


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("CS_FAQ_FALLBACK_PATH", str(tmp_path / "cs_faq.jsonl"))
    monkeypatch.setenv("CS_INBOX_FALLBACK_PATH", str(tmp_path / "cs_inbox.jsonl"))
    monkeypatch.setenv("CS_QUALITY_FALLBACK_PATH", str(tmp_path / "cs_quality.jsonl"))
    monkeypatch.setenv("SERVER_OUTBOUND_IP", "192.0.2.7")
    from src.order_webhook import app as flask_app
    return flask_app


def _login(app, uid, role):
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"], s["user_role"] = uid, role
    return c


# ── 1. 휴대폰 문의 화면: 돌아온 경고가 그 화면에 보인다 ─────────────────────────────
def test_phone_inbox_shows_the_warning_it_was_sent_back_with(app):
    from src.cs_bot.inbox_store import CSMessage, InboxStore
    InboxStore().upsert(CSMessage(
        message_id="email:r6:1", channel="email", direction="in", customer_id="c1", customer_name="손님",
        body="언제 오나요?", status="open", suggested_reply="추천 답변이에요.", final_reply="",
        received_at="2026-12-30T01:00:00+00:00"))
    owner = app.test_client()
    page = owner.get("/seller/cs/mobile")
    if page.status_code != 200:                                  # 이 자리에서 문의함을 열 수 없는 설정이면 볼 화면이 없다
        pytest.skip("문의함을 열 수 없는 설정")
    html = page.get_data(as_text=True)
    form = re.search(r'<form method="post" action="/seller/cs/inbox/respond">(.*?)</form>', html, re.S)
    assert form and '<input type="hidden" name="return_to" value="mobile">' in form.group(1)

    r = owner.post("/seller/cs/inbox/respond", data={"message_id": "email:r6:1", "action": "send",
                                                     "final_reply": "  ", "return_to": "mobile"})
    assert r.status_code == 302 and r.headers["Location"].endswith("/seller/cs/mobile")
    back = owner.get(r.headers["Location"]).get_data(as_text=True)
    shown = re.search(r'<div class="pc-inline-feedback pc-inline-feedback-warning[^"]*" role="alert">(.*?)</div>', back, re.S)
    assert shown and "답변을 입력해 주세요." in shown.group(1)
    with owner.session_transaction() as s:                       # 한 번 보였으면 남지 않는다
        assert not s.get("_flashes")


def test_phone_inbox_flash_classes_have_rules():
    css = (ROOT / "src" / "static" / "app.css").read_text(encoding="utf-8")
    for cls in ("pc-inline-feedback", "pc-inline-feedback-warning", "pc-inline-feedback-success"):
        assert re.search(r"\." + cls + r"\b[^{}]*\{", css), cls


# ── 2. 쿠팡 인보이스: 원문 칸은 관리자 답에만 ─────────────────────────────────────
@pytest.mark.parametrize("role,carries", [("seller", False), ("admin", True)])
def test_invoice_failure_detail_is_for_admins_only(app, monkeypatch, role, carries):
    import io
    from src.seller_console import coupang_invoice

    def _fail(seller_id, data, filename="", **kw):
        return {"ok": False, "secure_url": "", "kind": "",
                "error": "파일을 올리지 못했어요. 잠시 후 다시 올려 주세요. 계속되면 문의해 주세요.",
                "admin_detail": "CLOUDINARY_URL missing"}

    monkeypatch.setattr(coupang_invoice, "save_invoice", _fail)
    c = _login(app, "r6-invoice-" + role, role)
    r = c.post("/seller/markets/connect/coupang/invoice",
               data={"file": (io.BytesIO(b"%PDF-1.4 r6"), "invoice.pdf")}, content_type="multipart/form-data")
    body = r.get_json()
    assert r.status_code == 502 and body["ok"] is False and body["error"].startswith("파일을 올리지 못했어요")
    assert ("admin_detail" in body) is carries
    if not carries:
        assert "CLOUDINARY" not in r.get_data(as_text=True)


def test_invoice_screen_prints_the_admin_detail_escaped():
    html = (TPL / "markets_connect.html").read_text(encoding="utf-8")
    assert 'data-role="invoice-admin-detail">${kgpEscapeForHtml(data.admin_detail)}' in html


# ── 3. 이름: 쿠팡 윙 로그인 아이디 · 연결 키 ────────────────────────────────────────
def test_wing_login_label_is_one_name_everywhere():
    from src.seller_console import market_cred_view, market_credentials as mc
    from src.seller_console.market_guide import get_guide

    name = "쿠팡 윙 로그인 아이디"
    form = [f["label"] for f in mc.MARKET_CRED_FIELDS["coupang"] if f["env"] == "COUPANG_VENDOR_USER_ID"]
    assert form == [name]
    assert dict(market_cred_view.COUPANG_SHIP_FIELDS)["COUPANG_VENDOR_USER_ID"] == name
    guide = json.dumps([g for g in get_guide() if g.get("key") == "coupang"], ensure_ascii=False)
    assert name in guide and "Wing 로그인 ID" not in guide
    # 연결 화면은 두 사전을 함께 읽는다 — 이 이름은 한 사전에만 있다
    assert _en(_cat("markets_connect.json")[name]) == "Coupang Wing login ID"
    server = _cat("markets_connect_server.json")
    assert name not in server and "Wing 로그인 ID" not in server


def test_elevenst_guide_uses_the_form_label():
    from src.seller_console import market_credentials as mc
    from src.seller_console.market_guide import get_guide

    form = [f["label"] for f in mc.MARKET_CRED_FIELDS["elevenst"] if f["env"] == "ELEVENST_API_KEY"]
    rows = [f for g in get_guide() if g.get("key") == "elevenst" for f in g.get("fields") or []
            if f.get("env") == "ELEVENST_API_KEY"]
    assert form == ["연결 키"] and [f["label"] for f in rows] == form
    assert "API Key" in rows[0]["where"]                          # 11번가 화면에 적힌 이름은 찾을 수 있게 남긴다


def test_connection_key_has_one_english_per_place():
    assert _en(_cat("markets_connect_server.json")["연결 키"]) == "Connection key"
    tokens = _cat("personal_tokens.json")
    assert "연결 키" not in tokens and tokens["연결 키##page heading"] == "Connection keys"
    assert "{{ tx('연결 키', _ctx='page heading') }}" in (TPL / "personal_tokens.html").read_text(encoding="utf-8")


def test_tokens_page_heading_is_english_on_the_english_screen(app):
    c = _login(app, "r6-tokens", "seller")
    c.set_cookie("kgp_lang", "en")
    html = c.get("/seller/me/tokens").get_data(as_text=True)
    assert re.search(r'<div class="console-kpi-label mb-1">\s*Connection keys\s*</div>', html)


# ── 4. 새 문장의 영어 ────────────────────────────────────────────────────────────
def test_new_seller_sentences_have_english():
    from src.markets.adapters import shopify
    from src.seller_console import upload_dispatcher as ud, views as V

    cat = _cat("manual_collect.json")
    wanted = [sentence for _kind, _pattern, sentence in shopify._REJECT_RULES]
    wanted += list(ud._MODULE_MISSING_MESSAGES.values())
    wanted += [V._UPLOAD_FAIL_SELLER, "지금은 번역할 수 없어 원문 그대로 두었어요. 문의해 주세요."]
    for ko in wanted:
        en = _en(cat.get(ko) or "")
        assert en and not re.search(r"[가-힣]", en), ko
        assert not re.search(r"[\"'\\<>]", en), en


@pytest.mark.parametrize("market", ["coupang", "smartstore", "elevenst", "woocommerce"])
def test_unloaded_uploader_sentence_is_the_catalog_sentence(market):
    from src.seller_console import upload_dispatcher as ud

    r = ud._module_missing(market, "어느 마켓", ImportError("no module named x"))
    assert r.success is False and r.queued is False and r.error_code == "module_missing"
    assert r.message == ud._MODULE_MISSING_MESSAGES[market] and r.message in _cat("manual_collect.json")
    assert "no module" not in r.message


def test_localize_fallback_message_is_english_on_the_english_screen(app, monkeypatch):
    from src.seller_console import i18n

    with app.test_request_context("/seller/collect", headers={"Cookie": "kgp_lang=en"}):
        hit = i18n.lookup("지금은 번역할 수 없어 원문 그대로 두었어요. 문의해 주세요.", ("manual_collect",))
    assert hit and hit.startswith("Translation is not available")


# ── 5. 없어진 「등록 대기」 ──────────────────────────────────────────────────────────
def test_manual_collect_has_no_waiting_to_list_label():
    html = (TPL / "manual_collect.html").read_text(encoding="utf-8")
    assert "등록 대기" not in html and "result.queued" not in html and "item.queued" not in html
    assert "등록 대기" not in _cat("manual_collect.json")
