"""오너 11-26 감독 3 — 앱스토어 심사 대비. 계약.

a 앱 안 계정 삭제: 더보기 › 계정 › 「계정 삭제」 → 두 번 확인(체크 → 「삭제」 적기) → **요청**만(줄) · 실제 삭제는 오너 탭
c 약관·개인정보·문의: 로그인 화면·더보기에서 같은 창으로(새 창 이탈 0)
d 심사 계정: 마켓 전송 입구 전부 403 + 등록기 안에서도 막힘 · 사전검증은 그대로
e 앱(UA gogabridjApp) 안: 결제는 받지 않고, 요금제를 누르면 지금 한도를 보인다 · 한도 문구가 요금제로 이끌지 않는다
"""
from __future__ import annotations

import re

import pytest

APP_UA = {"User-Agent": "Mozilla/5.0 (iPhone) AppleWebKit/605 gogabridjApp/1.2"}


@pytest.fixture
def store(monkeypatch):
    s = {}
    import src.db.image_translate_queue_pg as st
    monkeypatch.setattr(st, "state_get", lambda k: s.get(k))
    monkeypatch.setattr(st, "state_set", lambda k, v: s.__setitem__(k, v))
    return s


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    from src.order_webhook import app
    app.config["TESTING"] = True
    return app.test_client()


def _login(c, uid="u-del-1", email="del@example.com", role="seller"):
    with c.session_transaction() as s:
        s["user_id"], s["email"], s["user_role"] = uid, email, role


# ── a 계정 삭제 ─────────────────────────────────────────────────────────────

def test_more_tab_has_account_delete_and_legal_links(client):
    _login(client)
    h = client.get("/seller/m?tab=more").get_data(as_text=True)
    assert 'data-role="account-delete-link"' in h and 'href="/seller/me/delete"' in h
    legal = h[h.index('data-role="more-legal"'):][:400]
    for href in ("/privacy", "/terms", "/contact"):
        assert f'href="{href}"' in legal
    assert 'target="_blank"' not in legal


def test_delete_page_shows_scope_and_two_steps(client, store):
    _login(client)
    h = client.get("/seller/me/delete").get_data(as_text=True)
    assert "지워지는 것" in h and "남는 것" in h and "주문·정산 기록" in h and "5년" in h
    assert 'data-role="ad-step1"' in h and 'data-role="ad-step2" hidden' in h and 'data-role="ad-next" disabled' in h
    assert "del@example.com" in h


def test_request_needs_confirm_word_then_queues_and_logs_out(client, store):
    _login(client)
    r = client.post("/seller/me/delete", json={"confirm": "네"})
    assert r.status_code == 400 and not store.get("account_delete:requests")
    d = client.post("/seller/me/delete", json={"confirm": "삭제", "reason": "안 써요"}).get_json()
    assert d["ok"] and d["id"]
    rows = store["account_delete:requests"]["rows"]
    assert rows[0]["state"] == "requested" and rows[0]["user_id"] == "u-del-1" and rows[0]["reason"] == "안 써요"
    with client.session_transaction() as s:
        assert not s.get("user_id")                                   # 로그아웃
    # 같은 사람이 다시 들어오면 「요청을 받았어요」 + 거두기
    _login(client)
    h = client.get("/seller/me/delete").get_data(as_text=True)
    assert 'data-role="ad-pending"' in h and 'data-role="ad-cancel"' in h
    assert client.post("/seller/me/delete/cancel").get_json()["ok"]
    assert store["account_delete:requests"]["rows"][0]["state"] == "cancelled"


def test_request_alone_deletes_nothing(client, store, monkeypatch):
    """요청은 줄에 서는 것뿐 — 실행 함수는 오너 탭(관리자 경로)으로만 불린다."""
    from src.services import account_delete as AD
    called = []
    monkeypatch.setattr(AD, "execute", lambda *a, **k: called.append(a))
    _login(client)
    client.post("/seller/me/delete", json={"confirm": "삭제"})
    assert called == []


def test_execute_is_admin_only_and_needs_request_id(client, store):
    from src.services import account_delete as AD
    rec = AD.request("u-del-2", "d2@example.com")
    _login(client, uid="u-del-3", email="x@example.com", role="seller")
    assert client.post(f"/seller/admin/account-deletes/{rec['id']}/execute", json={"confirm": rec["id"]}).status_code == 403
    _login(client, uid="u-admin", email="admin@example.com", role="admin")
    assert client.post(f"/seller/admin/account-deletes/{rec['id']}/execute", json={"confirm": "x"}).status_code == 400
    assert AD.rows()[0]["state"] == "requested"
    h = client.get("/seller/admin/account-deletes").get_data(as_text=True)
    assert rec["id"] in h and 'data-role="ad-exec"' in h and "prompt(" not in h


def test_execute_removes_collected_tokens_and_keys(store):
    from src.auth import personal_tokens as pt
    from src.seller_console import collect_history_store as S
    from src.services import account_delete as AD
    uid = "u-del-exec"
    iid = S.append(source="share", url="https://www.amazon.com/dp/B0C38WV1F6", title="x", price="1", currency="USD",
                   image="", seller_id=uid, extra={})
    tok = pt.generate_token(uid, scopes=["collect.write"])
    rec = AD.request(uid, "")
    out = AD.execute(rec["id"], by="owner")
    assert out["state"] in ("done", "partial") and "collected" in out["steps"] and "tokens" in out["steps"]
    assert S.get(iid, seller_id=uid) is None
    assert all(t.get("revoked") for t in pt.list_tokens(uid))
    assert AD.execute(rec["id"], by="owner")["ok"] is False                 # 두 번 실행 안 됨
    assert tok


# ── e 앱 안 결제·요금제 ─────────────────────────────────────────────────────

PRICES = ("19,000", "49,000", "₩")


def _main(h):
    return h.split("<main", 1)[1].split("</main>", 1)[0]


def test_app_billing_opens_plan_and_limits_without_payment(client):
    """앱에서 요금제를 누르면 막힌 화면이 아니라 지금 한도가 열린다 — 결제 버튼도 유료 가격도 없다."""
    _login(client)
    for path in ("/seller/billing", "/seller/billing/fail", "/seller/billing/success"):
        r = client.get(path, headers=APP_UA)
        assert r.status_code == 302 and r.headers["Location"].endswith("/seller/usage"), path
    m = _main(client.get("/seller/usage", headers=APP_UA).get_data(as_text=True))
    assert 'data-role="usage-limits"' in m and "지금은 무료" in m and "결제를 받지 않" in m
    for kind in ("collect", "translate", "precheck"):
        assert f'data-role="usage-{kind}"' in m
    assert not any(p in m for p in PRICES) and "/seller/billing" not in m
    r = client.post("/seller/billing/select", json={"plan": "plus"}, headers=APP_UA)
    assert r.status_code == 403 and r.get_json()["ok"] is False
    web = client.get("/seller/billing")
    assert web.status_code == 200 and "19,000" in web.get_data(as_text=True)                # 웹은 그대로


def test_usage_page_is_the_same_on_web_and_app(client):
    _login(client)
    assert _main(client.get("/seller/usage").get_data(as_text=True)) == \
        _main(client.get("/seller/usage", headers=APP_UA).get_data(as_text=True))


def test_usage_page_says_so_when_usage_cannot_be_read(client, monkeypatch):
    from src.seller_console import usage_meter as U
    _login(client)

    def _boom(*_a, **_k):
        raise RuntimeError("no store")
    monkeypatch.setattr(U, "used", _boom)
    m = _main(client.get("/seller/usage").get_data(as_text=True))
    assert m.count("쓴 양을 지금 확인하지 못했어요") == 3


@pytest.mark.parametrize("lang,free", [("ko", "지금은 무료"), ("en", "free for now")])
def test_app_pricing_shows_free_limits_only(client, lang, free):
    h = _main(client.get(f"/pricing?lang={lang}", headers=APP_UA).get_data(as_text=True))
    assert 'data-role="plan-table"' in h and free in h and 'data-role="free-items"' in h
    assert "Plus" not in h and "Pro<" not in h and not any(p in h for p in PRICES)
    w = _main(client.get(f"/pricing?lang={lang}").get_data(as_text=True))
    assert "19,000" in w and "Plus" in w


def test_plan_links_are_in_the_app_too(client):
    """요금제로 가는 길을 앱에서만 지우지 않는다."""
    _login(client)
    for ua in (APP_UA, {}):
        assert 'data-role="billing-link"' in client.get("/seller/me", headers=ua).get_data(as_text=True)
        assert 'href="/seller/billing"' in client.get("/seller/m?tab=more", headers=ua).get_data(as_text=True)
        assert 'href="/pricing' in client.get("/terms", headers=ua).get_data(as_text=True)


def test_limit_message_in_app_does_not_upsell(client):
    from src.seller_console import usage_meter as U
    with client.application.test_request_context("/seller/m", headers=APP_UA):
        m = U.message("collect", "free", 30)
    assert "올리" not in m and "Plus" not in m and "다음 달 1일" in m
    with client.application.test_request_context("/seller/m"):
        assert "Plus로 올리거나" in U.message("collect", "free", 30)


# ── d 심사 계정 전용 분기 없음 (Guideline 5.6: 모든 비공유 셀러와 동일 경로) ──────────────

def test_no_special_review_account_gate_all_non_shared_sellers_use_same_path(client, monkeypatch):
    """심사 계정만 따로 403으로 막지 않는다 — 모든 일반/초대 셀러는 본인 마켓 자격 격리로 동일하게 동작한다."""
    from src.utils import test_accounts
    assert not hasattr(test_accounts, "review_session")
    assert not hasattr(test_accounts, "is_review_account")
    monkeypatch.setenv("REVIEW_ACCOUNT_EMAILS", "review@gogabridj.test")
    _login(client, uid="u-review", email="Review@gogabridj.test")
    for path in ("/seller/collect/upload", "/seller/collect/bulk-upload", "/seller/collect/abc/take-down",
                 "/seller/collect/abc/naver-resend-photos", "/seller/sourcing/candidates/c1/publish"):
        r = client.post(path, json={})
        body = r.get_json(silent=True) or {}
        assert not body.get("review_account"), path
        assert "심사용" not in str(body.get("error") or ""), path


def test_review_like_non_shared_seller_cannot_see_server_market_keys(monkeypatch):
    import os
    from flask import session
    from src.order_webhook import app
    from src.seller_console import market_credentials as mc, views as V
    for k in ("ADMIN_EMAILS", "ADMIN_BOOTSTRAP_EMAIL", "FAMILY_EMAILS", "ADMIN_USER_IDS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("COUPANG_ACCESS_KEY", "SERVER-SENTINEL-1126")
    monkeypatch.setattr(V, "_AUTH_ENABLED", True)
    mc._shared_cache.clear()
    try:
        with app.test_request_context("/seller/collect/upload", method="POST"):
            session["user_id"], session["user_email"], session["user_role"] = "u-review", "review@gogabridj.test", "seller"
            app.preprocess_request()
            try:
                assert mc.isolation_active() is True
                assert os.environ.get("COUPANG_ACCESS_KEY") is None
                with mc.job_market_env("u-review"):
                    assert mc.isolation_active() is True
                    assert os.environ.get("COUPANG_ACCESS_KEY") is None
            finally:
                app.do_teardown_request()
        assert os.environ.get("COUPANG_ACCESS_KEY") == "SERVER-SENTINEL-1126"
    finally:
        mc._shared_cache.clear()


def test_normal_account_is_not_blocked(client, monkeypatch):
    monkeypatch.setenv("REVIEW_ACCOUNT_EMAILS", "review@gogabridj.test")
    _login(client, uid="u-real", email="real@example.com")
    r = client.post("/seller/collect/abc/take-down", json={})
    assert r.status_code != 403 or not (r.get_json() or {}).get("review_account")


# ── c 로그인 화면 ───────────────────────────────────────────────────────────

def test_login_has_legal_and_contact_links_same_window(client):
    h = client.get("/auth/login").get_data(as_text=True)
    for href in ("/privacy", "/terms", "/contact"):
        m = re.search(r'<a href="' + re.escape(href) + r'"[^>]*>', h)
        assert m and "_blank" not in m.group(0), href
