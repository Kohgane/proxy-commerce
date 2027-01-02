"""tests/test_launch_readiness_0101.py — 좁은 기능 갭(배대지 엑셀·0쿼터 조회·카테고리 동의어) + 정식 오픈 관문(결제 영속화·확장 ZIP)."""
from __future__ import annotations

import copy
import json
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest


@pytest.fixture
def fake_pg(monkeypatch):
    from src.db import image_translate_queue_pg as st
    store: dict = {}

    def _get(k):
        v = store.get(k)
        return copy.deepcopy(v) if v is not None else None

    def _set(k, v):
        store[k] = copy.deepcopy(v)

    def _update(k, fn):
        cur = copy.deepcopy(store.get(k) or {})
        nxt = dict(fn(cur) or {})
        store[k] = copy.deepcopy(nxt)
        return copy.deepcopy(nxt)

    monkeypatch.setattr(st, "state_get", _get)
    monkeypatch.setattr(st, "state_get_fresh", _get)
    monkeypatch.setattr(st, "state_set", _set)
    monkeypatch.setattr(st, "state_update", _update)
    return store


@pytest.fixture
def billing_env(monkeypatch, fake_pg):
    from src.order_webhook import app
    from src.seller_console import billing_store as bs, usage_meter as um

    bs.clear_memory()
    um._plan_cache.clear()
    app.config["TESTING"] = True
    monkeypatch.setattr(bs, "_SHEET_ID", None, raising=False)
    monkeypatch.setattr(bs, "_durable_state_required", lambda: True)
    monkeypatch.setenv("TOSS_CLIENT_KEY", "live_ck_ready")
    monkeypatch.setenv("TOSS_SECRET_KEY", "live_sk_ready")
    monkeypatch.setenv("USAGE_LIMITS", "1")
    yield app.test_client(), bs, fake_pg
    bs.clear_memory()
    um._plan_cache.clear()


# ── 관문 1: Toss 멀티워커 영속화 · TTL · 키 모드 불일치 · 샌드박스 차단 · 커밋 지연 복구 ──────────

def test_toss_mode_blocks_mixed_or_missing_keys(monkeypatch):
    from src.public_site import site_info
    from src.seller_console import billing_store as bs

    for ck, sk, want in (
        ("", "", (False, False)),
        ("test_ck", "", (False, False)),
        ("", "live_sk", (False, False)),
        ("test_ck", "live_sk", (False, False)),
        ("live_ck", "test_sk", (False, False)),
        ("test_ck", "test_sk", (False, False)),
        ("live_ck", "live_sk", (False, False)),
        ("test_client", "test_private", (False, False)),
        ("placeholder", "todo", (False, False)),
        ("wrong_ck", "wrong_sk", (False, False)),
        ("live_ck", "wrong_sk", (False, False)),
        ("test_ck_valid", "test_sk_valid", (True, True)),
        ("live_ck_valid", "live_sk_valid", (True, False)),
    ):
        monkeypatch.setenv("TOSS_CLIENT_KEY", ck)
        monkeypatch.setenv("TOSS_SECRET_KEY", sk)
        assert bs.toss_mode() == want
        assert site_info.pay_ready() is want[0]


def test_billing_checkout_survives_worker_restart_and_ttl(billing_env):
    client, bs, _ = billing_env
    with client.session_transaction() as s:
        s.update(user_id="seller-mw", user_email="mw@example.com", user_role="seller")
    sel = client.post("/seller/billing/select", json={"plan": "plus"}).get_json()
    payload = sel["checkout_payload"]
    # Simulate Gunicorn handing callback to a different worker with empty RAM.
    bs.clear_memory()
    with patch("src.payments.toss.confirm_payment", return_value={
        "ok": True, "status": "DONE", "order_id": payload["order_id"], "amount": 19000, "sandbox": False,
    }) as mock_confirm:
        r = client.get(f"/seller/billing/success?paymentKey=pk_mw&orderId={payload['order_id']}&amount=19000")
    assert r.status_code == 302
    assert mock_confirm.call_count == 1
    assert bs.get_account("seller-mw")["plan"] == "plus"
    # Durable across workers even when GOOGLE_SHEET_ID is unset.
    bs.clear_memory()
    assert bs.get_account("seller-mw")["plan"] == "plus"

    # Expired pending order must be rejected without calling confirm_payment.
    old = bs.create_pending_payment(seller_id="seller-mw", plan="pro", order_id="BILL-EXPIRED", amount=49000)
    old_ts = (datetime.now(timezone.utc) - timedelta(seconds=bs.PENDING_TTL_SEC + 60)).isoformat()
    old["created_at"] = old_ts
    bs._state_set(bs._PENDING_PREFIX + "BILL-EXPIRED", old)
    bs.clear_memory()
    with patch("src.payments.toss.confirm_payment") as mock_confirm2:
        r2 = client.get("/seller/billing/success?paymentKey=pk_exp&orderId=BILL-EXPIRED&amount=49000")
    assert r2.status_code == 302
    assert mock_confirm2.call_count == 0
    assert bs.get_account("seller-mw")["plan"] == "plus"


def test_billing_select_fails_closed_when_state_write_fails(billing_env, monkeypatch):
    from src.db import image_translate_queue_pg as st
    client, _bs, _store = billing_env
    with client.session_transaction() as s:
        s.update(user_id="seller-fail", user_email="fail@example.com", user_role="seller")

    def _boom(_k, _v):
        raise RuntimeError("pg down")

    monkeypatch.setattr(st, "state_update", _boom)
    resp = client.post("/seller/billing/select", json={"plan": "plus"})
    data = resp.get_json()
    assert resp.status_code == 503
    assert data["ok"] is False and "checkout_payload" not in data


def test_billing_transient_read_error_preserves_unapplied_and_clears_delay_banner(billing_env, monkeypatch):
    from urllib.parse import quote
    from src.db import image_translate_queue_pg as st
    client, bs, store = billing_env
    sid = "seller-transient"
    with client.session_transaction() as s:
        s.update(user_id=sid, user_email="tr@example.com", user_role="seller")
    bs.record_confirmed_payment(
        seller_id=sid, plan="plus", order_id="BILL-TR-1", amount=19000, payment_key="pk_tr", strict=True
    )
    bs.clear_memory()
    orig_get = st.state_get_fresh

    def _fail_ledger(key):
        if key == bs._LEDGER_PREFIX + sid:
            raise RuntimeError("temporary pg timeout")
        return orig_get(key)

    monkeypatch.setattr(st, "state_get_fresh", _fail_ledger)
    with pytest.raises(bs.BillingCommitError):
        bs.recover_unapplied_plan(sid)
    assert "BILL-TR-1" in store[bs._LEDGER_PREFIX + sid]["unapplied"]

    monkeypatch.setattr(st, "state_get_fresh", orig_get)
    redir = client.get(f"/seller/billing?error={quote(bs.DELAY_NOTICE_ERROR)}")
    assert redir.status_code == 302
    assert "error=" not in redir.headers["Location"]
    html = client.get(redir.headers["Location"]).get_data(as_text=True)
    assert "Plus 요금제 결제가 완료되었습니다." in html
    assert bs.DELAY_NOTICE_ERROR not in html
    assert bs.get_account(sid)["plan"] == "plus"
    assert store[bs._LEDGER_PREFIX + sid]["unapplied"] == []

    # Refreshing the stale ?error=... URL again (or on another worker) still clears the banner.
    bs.clear_memory()
    redir2 = client.get(f"/seller/billing?error={quote(bs.DELAY_NOTICE_ERROR)}")
    assert redir2.status_code == 302
    assert "error=" not in redir2.headers["Location"]
    html2 = client.get(redir2.headers["Location"]).get_data(as_text=True)
    assert "Plus 요금제 결제가 완료되었습니다." in html2
    assert bs.DELAY_NOTICE_ERROR not in html2


@pytest.mark.parametrize("later_action", ["pro_upgrade", "manual_free"])
def test_stale_unapplied_receipt_never_downgrades_newer_plan(billing_env, later_action):
    client, bs, _store = billing_env
    sid = "seller-seq-" + later_action
    with client.session_transaction() as s:
        s.update(user_id=sid, user_email=f"{sid}@example.com", user_role="seller")
    bs.record_confirmed_payment(
        seller_id=sid, plan="plus", order_id="BILL-OLD-PLUS", amount=19000, payment_key="pk_old", strict=True
    )
    if later_action == "pro_upgrade":
        bs.record_confirmed_payment(
            seller_id=sid, plan="pro", order_id="BILL-NEW-PRO", amount=49000, payment_key="pk_new", strict=True
        )
        bs.apply_confirmed_payment("BILL-NEW-PRO", seller_id=sid)
        expected = "pro"
    else:
        bs.set_plan(sid, "free")
        expected = "free"

    bs.clear_memory()
    assert bs.recover_unapplied_plan(sid) is None
    assert bs.get_account(sid)["plan"] == expected
    # Replaying old Plus success callback must not overwrite the newer plan.
    r = client.get("/seller/billing/success?paymentKey=pk_old&orderId=BILL-OLD-PLUS&amount=19000")
    assert r.status_code == 302
    assert bs.get_account(sid)["plan"] == expected


def test_toss_confirm_payment_rejects_missing_or_mismatched_fields(monkeypatch):
    from unittest.mock import MagicMock
    from src.payments import toss

    monkeypatch.setenv("TOSS_CLIENT_KEY", "live_ck_x")
    monkeypatch.setenv("TOSS_SECRET_KEY", "live_sk_x")
    monkeypatch.setenv("ADAPTER_DRY_RUN", "0")

    for bad_json in (
        {"paymentKey": "pk_1", "orderId": "ORD-1", "totalAmount": 19000},                        # missing status
        {"paymentKey": "pk_1", "status": "DONE", "totalAmount": 19000},                          # missing orderId
        {"paymentKey": "pk_1", "orderId": "ORD-1", "status": "DONE"},                            # missing totalAmount
        {"orderId": "ORD-1", "totalAmount": 19000, "status": "DONE"},                            # missing paymentKey
        {"paymentKey": "pk_OTHER", "orderId": "ORD-1", "totalAmount": 19000, "status": "DONE"},  # mismatched paymentKey
        {"paymentKey": "pk_1", "orderId": "ORD-OTHER", "totalAmount": 19000, "status": "DONE"},  # mismatched orderId
        {"paymentKey": "pk_1", "orderId": "ORD-1", "totalAmount": 1000, "status": "DONE"},       # mismatched amount
        {"paymentKey": "pk_1", "orderId": "ORD-1", "totalAmount": 19000, "status": "CANCELED"},  # non-DONE status
        {"paymentKey": "pk_1", "orderId": "ORD-1", "totalAmount": 19000.9, "status": "DONE"},    # non-integer float amount
    ):
        resp = MagicMock()
        resp.status_code = 200
        resp.raise_for_status.return_value = None
        resp.json.return_value = bad_json
        with patch("requests.post", return_value=resp) as mock_post:
            out = toss.confirm_payment("pk_1", "ORD-1", 19000)
        assert mock_post.call_args.args[0] == "https://api.tosspayments.com/v1/payments/confirm"
        assert mock_post.call_args.kwargs["json"] == {"paymentKey": "pk_1", "orderId": "ORD-1", "amount": 19000}
        assert out["ok"] is False and out["sandbox"] is False

    # lookup_payment must reject mismatched paymentKey for both DONE and CANCELED.
    for st_val in ("DONE", "CANCELED"):
        lresp = MagicMock()
        lresp.status_code = 200
        lresp.json.return_value = {"paymentKey": "pk_OTHER", "orderId": "ORD-1", "totalAmount": 19000, "status": st_val}
        with patch("requests.get", return_value=lresp):
            lout = toss.lookup_payment(order_id="ORD-1", payment_key="pk_1", expected_amount=19000)
        assert lout["ok"] is False and lout["terminal_failure"] is False


@pytest.mark.parametrize("later_action", ["pro_upgrade", "manual_free"])
def test_interleaved_old_receipt_cannot_downgrade_concurrent_plan(billing_env, monkeypatch, later_action):
    client, bs, store = billing_env
    sid = "seller-race-" + later_action
    bs.record_confirmed_payment(
        seller_id=sid, plan="plus", order_id="BILL-RACE-1", amount=19000, payment_key="pk_r1", strict=True
    )
    if later_action == "pro_upgrade":
        bs.record_confirmed_payment(
            seller_id=sid, plan="pro", order_id="BILL-RACE-2", amount=49000, payment_key="pk_r2", strict=True
        )
        expected_plan = "pro"
    else:
        expected_plan = "free"

    orig_set_plan = bs.set_plan
    interleaved = {"done": False}

    def racing_set_plan(seller_id, plan):
        if not interleaved["done"] and plan == "plus":
            interleaved["done"] = True
            if later_action == "pro_upgrade":
                bs._apply_plan_and_ledger_atomic(sid, target_plan="pro", oid="BILL-RACE-2", manual=False)
            else:
                bs._apply_plan_and_ledger_atomic(sid, target_plan="free", manual=True)
        return orig_set_plan(seller_id, plan)

    monkeypatch.setattr(bs, "set_plan", racing_set_plan)
    outcome = bs.apply_confirmed_payment("BILL-RACE-1", seller_id=sid)
    assert outcome["superseded"] is True
    assert bs.get_account(sid)["plan"] == expected_plan
    assert store[bs._LEDGER_PREFIX + sid]["last_applied_seq"] == 2
    assert store[bs._LEDGER_PREFIX + sid]["unapplied"] == []
    assert bs.recover_unapplied_plan(sid) is None


def test_set_plan_preserves_token_balance_when_account_read_fails(billing_env, monkeypatch):
    from src.db import image_translate_queue_pg as st
    _client, bs, store = billing_env
    sid = "seller-tok-777"
    store[bs._ACCOUNT_PREFIX + sid] = {"plan": "free", "token_balance": 777}
    bs.clear_memory()
    orig_get = st.state_get_fresh

    def fail_acc_read(key):
        if key == bs._ACCOUNT_PREFIX + sid:
            raise RuntimeError("pg read timeout")
        return orig_get(key)

    monkeypatch.setattr(st, "state_get_fresh", fail_acc_read)
    with pytest.raises(bs.BillingCommitError):
        bs.set_plan(sid, "plus")
    assert store[bs._ACCOUNT_PREFIX + sid]["plan"] == "free"
    assert store[bs._ACCOUNT_PREFIX + sid]["token_balance"] == 777
    assert bs._LEDGER_PREFIX + sid not in store

    monkeypatch.setattr(st, "state_get_fresh", orig_get)
    updated = bs.set_plan(sid, "plus")
    assert updated["plan"] == "plus" and updated["token_balance"] == 777
    assert store[bs._ACCOUNT_PREFIX + sid]["plan"] == "plus"
    assert store[bs._ACCOUNT_PREFIX + sid]["token_balance"] == 777

    # Post-commit account read failure must NOT falsely raise after set_plan committed.
    call_count = {"n": 0}

    def fail_only_second_read(key):
        if key == bs._ACCOUNT_PREFIX + sid:
            call_count["n"] += 1
            if call_count["n"] >= 2:
                raise RuntimeError("post-commit read blip")
        return orig_get(key)

    monkeypatch.setattr(st, "state_get_fresh", fail_only_second_read)
    switched = bs.set_plan(sid, "free")
    assert switched["plan"] == "free" and switched["token_balance"] == 777
    assert store[bs._ACCOUNT_PREFIX + sid]["plan"] == "free"


@pytest.mark.parametrize("later_action", ["pro_upgrade", "manual_free"])
def test_reserved_seq_at_claim_prevents_late_lookup_downgrade(billing_env, monkeypatch, later_action):
    client, bs, store = billing_env
    sid = "seller-claim-seq-" + later_action
    with client.session_transaction() as s:
        s.update(user_id=sid, user_email=f"{sid}@example.com", user_role="seller")
    # Plus claims seq=1 before /confirm; simulate ledger failure after confirm so confirming remains.
    intent, st_tag = bs.claim_confirm_payment(
        seller_id=sid, plan="plus", order_id="BILL-CLM-1", amount=19000, payment_key="pk_c1", live=True
    )
    assert st_tag == "claimed" and intent["seq"] == 1

    if later_action == "pro_upgrade":
        bs.claim_confirm_payment(
            seller_id=sid, plan="pro", order_id="BILL-CLM-2", amount=49000, payment_key="pk_c2", live=True
        )
        bs.record_confirmed_payment(
            seller_id=sid, plan="pro", order_id="BILL-CLM-2", amount=49000, payment_key="pk_c2", live=True, strict=True
        )
        bs.apply_confirmed_payment("BILL-CLM-2", seller_id=sid)
        expected = "pro"
    else:
        bs.set_plan(sid, "free")
        expected = "free"

    bs.clear_memory()
    with patch("src.payments.toss.lookup_payment", return_value={
        "ok": True, "status": "DONE", "order_id": "BILL-CLM-1", "amount": 19000,
        "payment_key": "pk_c1", "sandbox": False, "terminal_failure": False,
    }):
        assert bs.recover_unapplied_plan(sid) is None
    assert bs.get_account(sid)["plan"] == expected
    rec1 = store[bs._LEDGER_PREFIX + sid]["receipts"]["BILL-CLM-1"]
    assert rec1["seq"] == 1 and rec1["superseded"] is True
    assert store[bs._LEDGER_PREFIX + sid]["unapplied"] == []


@pytest.mark.parametrize("status_code", [503, 401, 403])
def test_confirm_idempotency_never_recalls_confirm_on_lookup_errors(billing_env, status_code):
    from unittest.mock import MagicMock
    from src.payments import toss

    client, bs, store = billing_env
    sid = f"seller-idem-{status_code}"
    with client.session_transaction() as s:
        s.update(user_id=sid, user_email=f"{sid}@example.com", user_role="seller")
    payload = client.post("/seller/billing/select", json={"plan": "plus"}).get_json()["checkout_payload"]
    oid = payload["order_id"]
    bs.claim_confirm_payment(
        seller_id=sid, plan="plus", order_id=oid, amount=19000, payment_key="pk_idem", live=True
    )

    resp = MagicMock()
    resp.status_code = status_code
    with patch("requests.get", return_value=resp), patch("src.payments.toss.confirm_payment") as mock_confirm:
        r = client.get(f"/seller/billing/success?paymentKey=pk_idem&orderId={oid}&amount=19000")
        assert r.status_code == 302
        assert mock_confirm.call_count == 0
        assert oid in store[bs._LEDGER_PREFIX + sid]["confirming"]
        assert bs.recover_unapplied_plan(sid) is None
        assert oid in store[bs._LEDGER_PREFIX + sid]["confirming"]
    with patch("requests.get", return_value=resp):
        out = toss.lookup_payment(order_id=oid, payment_key="pk_idem", expected_amount=19000)
    assert out["ok"] is False and out["terminal_failure"] is False


def test_test_mode_payment_never_activates_plan_during_recovery(billing_env, monkeypatch):
    _client, bs, store = billing_env
    sid = "seller-test-rec"
    bs.claim_confirm_payment(
        seller_id=sid, plan="plus", order_id="BILL-TST-1", amount=19000, payment_key="pk_t1", live=False
    )
    with patch("src.payments.toss.lookup_payment", return_value={
        "ok": True, "status": "DONE", "order_id": "BILL-TST-1", "amount": 19000,
        "payment_key": "pk_t1", "sandbox": False, "terminal_failure": False,
    }) as mock_lookup:
        assert bs.recover_unapplied_plan(sid) is None
    assert mock_lookup.call_count == 0
    assert bs.get_account(sid)["plan"] == "free"
    # 진행 중 테스트 예약은 완료·종결 트랜잭션 전까지 유지된다(단, live 복구 대상으로 잡지 않는다).
    assert "BILL-TST-1" in store[bs._LEDGER_PREFIX + sid]["confirming"]
    bs.finish_test_confirm_payment(seller_id=sid, order_id="BILL-TST-1", completed=True, amount=19000, payment_key="pk_t1", plan="plus")
    assert "BILL-TST-1" not in store[bs._LEDGER_PREFIX + sid]["confirming"]

    # Even a live=True confirming entry must stay paused when keys switch to test mode.
    bs.claim_confirm_payment(
        seller_id=sid, plan="plus", order_id="BILL-LIVE-HOLD", amount=19000, payment_key="pk_lh", live=True
    )
    monkeypatch.setenv("TOSS_CLIENT_KEY", "test_ck_tmp")
    monkeypatch.setenv("TOSS_SECRET_KEY", "test_sk_tmp")
    with patch("src.payments.toss.lookup_payment") as mock_lookup2:
        assert bs.recover_unapplied_plan(sid) is None
    assert mock_lookup2.call_count == 0
    assert bs.get_account(sid)["plan"] == "free"
    assert "BILL-LIVE-HOLD" in store[bs._LEDGER_PREFIX + sid]["confirming"]


def test_repair_fence_respects_newer_manual_free_plan(billing_env, monkeypatch):
    _client, bs, store = billing_env
    sid = "seller-repair-fence"
    bs.record_confirmed_payment(
        seller_id=sid, plan="plus", order_id="BILL-RF-1", amount=19000, payment_key="pk_rf1", live=True, strict=True
    )
    bs.record_confirmed_payment(
        seller_id=sid, plan="pro", order_id="BILL-RF-2", amount=49000, payment_key="pk_rf2", live=True, strict=True
    )
    orig_set_plan = bs.set_plan
    orig_save = bs._save
    did_pro = {"done": False}
    did_free = {"done": False}

    def racing_set_plan(seller_id, plan):
        if not did_pro["done"] and plan == "plus":
            did_pro["done"] = True
            bs._apply_plan_and_ledger_atomic(sid, target_plan="pro", oid="BILL-RF-2", manual=False)
        return orig_set_plan(seller_id, plan)

    def racing_save(s_id, acc, **kw):
        if kw.get("is_repair") and not did_free["done"]:
            did_free["done"] = True
            bs._apply_plan_and_ledger_atomic(sid, target_plan="free", manual=True)
        return orig_save(s_id, acc, **kw)

    monkeypatch.setattr(bs, "set_plan", racing_set_plan)
    monkeypatch.setattr(bs, "_save", racing_save)
    outcome = bs.apply_confirmed_payment("BILL-RF-1", seller_id=sid)
    assert outcome["superseded"] is True
    assert bs.get_account(sid)["plan"] == "free"
    assert store[bs._LEDGER_PREFIX + sid]["last_applied_seq"] == 3
    assert store[bs._LEDGER_PREFIX + sid]["last_applied_plan"] == "free"
    assert store[bs._LEDGER_PREFIX + sid]["unapplied"] == []


def test_sheets_only_plan_updates_single_cell_preserving_concurrent_tokens(monkeypatch):
    from src.seller_console import billing_store as bs

    class _RaceWS:
        header = ["seller_id", "plan", "token_balance"]

        def __init__(self):
            self.rows = [["s-sheet", "free", "100"]]
            self.in_plan_write = False
            self.calls = []

        def row_values(self, idx):
            return list(self.header) if idx == 1 else []

        def get_all_records(self):
            return [dict(zip(self.header, r)) for r in self.rows]

        def get_all_values(self):
            return [list(self.header)] + [list(r) for r in self.rows]

        def update_cell(self, r, c, val):
            self.calls.append((c, val))
            if c == 2 and not self.in_plan_write:
                self.in_plan_write = True
                # Concurrent token top-up lands before plan cell update finishes.
                self.rows[r - 2][2] = str(int(self.rows[r - 2][2]) + 50)
            self.rows[r - 2][c - 1] = val

    ws = _RaceWS()
    bs.clear_memory()
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-race", raising=False)
    monkeypatch.setattr(bs, "_durable_state_required", lambda: False)
    monkeypatch.setattr(bs, "_real_pg_enabled", lambda: False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)

    bs.set_plan("s-sheet", "plus")
    assert ws.rows == [["s-sheet", "plus", "150"]]
    assert ws.calls == [(2, "plus")]  # touched only plan column, never token_balance


def test_live_checkout_fails_closed_even_when_pg_disabled_if_state_fails(monkeypatch):
    from src.db import image_translate_queue_pg as st
    from src.order_webhook import app
    from src.seller_console import billing_store as bs

    bs.clear_memory()
    app.config["TESTING"] = True
    monkeypatch.setattr(bs, "_SHEET_ID", None, raising=False)
    monkeypatch.setattr(bs, "_durable_state_required", lambda: False)
    monkeypatch.setattr(bs, "_real_pg_enabled", lambda: False)
    monkeypatch.setenv("TOSS_CLIENT_KEY", "live_ck_fc")
    monkeypatch.setenv("TOSS_SECRET_KEY", "live_sk_fc")

    def _boom(_k, _v):
        raise RuntimeError("state unavailable")

    monkeypatch.setattr(st, "state_update", _boom)
    c = app.test_client()
    with c.session_transaction() as s:
        s.update(user_id="seller-fc", user_email="fc@example.com", user_role="seller")
    resp = c.post("/seller/billing/select", json={"plan": "plus"})
    data = resp.get_json()
    assert resp.status_code == 503
    assert data["ok"] is False and "checkout_payload" not in data

    # Outside tests, volatile storage without PG (even if Sheets is set) must refuse live checkout.
    monkeypatch.setattr(bs, "_is_testing_env", lambda: False)
    with pytest.raises(bs.BillingCommitError):
        bs.create_pending_payment(seller_id="seller-fc", plan="plus", order_id="BILL-VOL", amount=19000)
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-only", raising=False)
    with pytest.raises(bs.BillingCommitError):
        bs.create_pending_payment(seller_id="seller-fc", plan="plus", order_id="BILL-VOL-SH", amount=19000)


def test_claim_persistence_failure_returns_http_503(billing_env, monkeypatch):
    from src.db import image_translate_queue_pg as st
    client, bs, _store = billing_env
    sid = "seller-claim-503"
    with client.session_transaction() as s:
        s.update(user_id=sid, user_email="c503@example.com", user_role="seller")
    payload = client.post("/seller/billing/select", json={"plan": "plus"}).get_json()["checkout_payload"]
    oid = payload["order_id"]

    orig_update = st.state_update

    def fail_claim(key, fn):
        if key == bs._LEDGER_PREFIX + sid:
            raise RuntimeError("ledger unavailable")
        return orig_update(key, fn)

    monkeypatch.setattr(st, "state_update", fail_claim)
    with patch("src.payments.toss.confirm_payment") as mock_confirm:
        resp = client.get(f"/seller/billing/success?paymentKey=pk_503&orderId={oid}&amount=19000")
    assert resp.status_code == 503
    assert mock_confirm.call_count == 0


def test_payment_env_immutability_across_key_switch(billing_env, monkeypatch):
    client, bs, store = billing_env
    sid = "seller-env-lock"
    with client.session_transaction() as s:
        s.update(user_id=sid, user_email="env@example.com", user_role="seller")

    # 1) live=False intent must never convert to live=True when keys change to live_.
    bs.create_pending_payment(seller_id=sid, plan="plus", order_id="BILL-ENV-TEST", amount=19000, live=False)
    bs.claim_confirm_payment(
        seller_id=sid, plan="plus", order_id="BILL-ENV-TEST", amount=19000, payment_key="pk_et", live=False
    )
    with patch("src.payments.toss.lookup_payment", return_value={
        "ok": True, "status": "DONE", "order_id": "BILL-ENV-TEST", "amount": 19000,
        "payment_key": "pk_et", "sandbox": False, "terminal_failure": False,
    }), patch("src.payments.toss.confirm_payment") as mock_confirm:
        r = client.get("/seller/billing/success?paymentKey=pk_et&orderId=BILL-ENV-TEST&amount=19000")
    assert r.status_code == 302 and mock_confirm.call_count == 0
    assert bs.get_account(sid)["plan"] == "free"
    with pytest.raises(ValueError):
        bs.record_confirmed_payment(
            seller_id=sid, plan="plus", order_id="BILL-ENV-TEST", amount=19000,
            payment_key="pk_et", live=True, strict=True,
        )

    # 2) live=True intent must never invoke /confirm or delete pending when keys switch to test_.
    bs.create_pending_payment(seller_id=sid, plan="plus", order_id="BILL-ENV-LIVE", amount=19000, live=True)
    bs.claim_confirm_payment(
        seller_id=sid, plan="plus", order_id="BILL-ENV-LIVE", amount=19000, payment_key="pk_el", live=True
    )
    monkeypatch.setenv("TOSS_CLIENT_KEY", "test_ck_sw")
    monkeypatch.setenv("TOSS_SECRET_KEY", "test_sk_sw")
    with patch("src.payments.toss.confirm_payment") as mock_confirm2:
        r2 = client.get("/seller/billing/success?paymentKey=pk_el&orderId=BILL-ENV-LIVE&amount=19000")
    assert r2.status_code == 302 and mock_confirm2.call_count == 0
    assert bs.get_pending_payment("BILL-ENV-LIVE", seller_id=sid) is not None
    assert "BILL-ENV-LIVE" in store[bs._LEDGER_PREFIX + sid]["confirming"]


def test_sheets_manual_set_plan_interleaved_with_stale_receipt(billing_env, monkeypatch):
    _client, bs, store = billing_env
    sid = "seller-sheet-mw"

    class _SimpleWS:
        header = ["seller_id", "plan", "token_balance"]

        def __init__(self):
            self.rows = [[sid, "plus", "40"]]
            self.raced = False

        def row_values(self, idx):
            return list(self.header) if idx == 1 else []

        def get_all_records(self):
            return [dict(zip(self.header, r)) for r in self.rows]

        def get_all_values(self):
            return [list(self.header)] + [list(r) for r in self.rows]

        def update_cell(self, r, c, val):
            self.rows[r - 2][c - 1] = val

    ws = _SimpleWS()
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-mw", raising=False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)
    bs.record_confirmed_payment(
        seller_id=sid, plan="plus", order_id="BILL-SMW-1", amount=19000, payment_key="pk_smw", live=True, strict=True
    )
    orig_update = bs._update_ledger

    def racing_update(s_id, fn, required=None):
        if getattr(fn, "__name__", "") == "_commit_manual_seq" and not ws.raced:
            ws.raced = True
            # Stale Plus receipt tries to land right after Free cell write, before manual ledger commit.
            bs.apply_confirmed_payment("BILL-SMW-1", seller_id=sid)
        return orig_update(s_id, fn, required=required)

    monkeypatch.setattr(bs, "_update_ledger", racing_update)
    bs.set_plan(sid, "free")
    assert ws.rows[0][1] == "free"
    assert store[bs._LEDGER_PREFIX + sid]["last_applied_plan"] == "free"
    assert bs.recover_unapplied_plan(sid) is None


def test_canceled_upgrade_terminates_order_and_never_fakes_success_for_plus_user(billing_env):
    client, bs, store = billing_env
    sid = "seller-plus-cancel"
    with client.session_transaction() as s:
        s.update(user_id=sid, user_email="pc@example.com", user_role="seller")
    bs.set_plan(sid, "plus")
    payload = client.post("/seller/billing/select", json={"plan": "pro"}).get_json()["checkout_payload"]
    oid = payload["order_id"]
    bs.claim_confirm_payment(
        seller_id=sid, plan="pro", order_id=oid, amount=49000, payment_key="pk_pc", live=True
    )
    # 1) Lookup returns 503 -> honest unconfirmed delay banner with order_id.
    with patch("src.payments.toss.lookup_payment", return_value={"ok": False, "error": "HTTP 503", "terminal_failure": False}):
        r503 = client.get(f"/seller/billing/success?paymentKey=pk_pc&orderId={oid}&amount=49000")
    assert r503.status_code == 302 and f"order_id={oid}" in r503.headers["Location"]
    assert "결제+승인+결과를+확인하고+있어요" in r503.headers["Location"] or "order_id=" in r503.headers["Location"]

    # 2) Next lookup returns CANCELED -> marks terminated, pops pending, redirects cleanly without ?error=.
    with patch("src.payments.toss.lookup_payment", return_value={
        "ok": False, "status": "CANCELED", "order_id": oid, "amount": 49000,
        "payment_key": "pk_pc", "sandbox": False, "terminal_failure": True,
    }):
        redir = client.get(r503.headers["Location"])
    assert redir.status_code == 302 and "error=" not in redir.headers["Location"]
    assert oid in store[bs._LEDGER_PREFIX + sid]["terminated"]
    assert bs._TERMINATED_PREFIX + oid in store
    assert bs.get_pending_payment(oid, seller_id=sid) is None
    page_html = client.get(redir.headers["Location"]).get_data(as_text=True)
    assert "Plus 요금제 결제가 완료되었습니다." not in page_html
    assert "결제 상태를 완료로 확인하지 못했어요." in page_html
    # Refreshing clean URL clears the one-time flash banner.
    refreshed_html = client.get(redir.headers["Location"]).get_data(as_text=True)
    assert "결제 상태를 완료로 확인하지 못했어요." not in refreshed_html
    with patch("src.payments.toss.confirm_payment") as mock_confirm:
        r_retry = client.get(f"/seller/billing/success?paymentKey=pk_pc&orderId={oid}&amount=49000")
    assert r_retry.status_code == 302 and "error=" not in r_retry.headers["Location"] and mock_confirm.call_count == 0
    assert bs.get_account(sid)["plan"] == "plus"


def test_terminated_order_blocks_delayed_record_and_survives_pruning(billing_env, monkeypatch):
    from src.db import image_translate_queue_pg as st
    client, bs, store = billing_env
    sid = "seller-term-race"
    with client.session_transaction() as s:
        s.update(user_id=sid, user_email="trc@example.com", user_role="seller")

    # 1) Delayed Worker A finishes /confirm with DONE after Worker B committed CANCELED.
    bs.claim_confirm_payment(
        seller_id=sid, plan="plus", order_id="BILL-TR-0", amount=19000, payment_key="pk_tr0", live=True
    )
    bs.mark_payment_terminated(seller_id=sid, order_id="BILL-TR-0", status="CANCELED")
    with pytest.raises(bs.BillingTerminatedError):
        bs.record_confirmed_payment(
            seller_id=sid, plan="plus", order_id="BILL-TR-0", amount=19000,
            payment_key="pk_tr0", live=True, strict=True, reserved_seq=1,
        )
    assert "BILL-TR-0" not in store[bs._LEDGER_PREFIX + sid]["receipts"]
    assert bs.get_account(sid)["plan"] == "free"

    # 2) Pruning >30 terminated ledger entries still blocks Order #0 via _TERMINATED_PREFIX.
    for i in range(1, 35):
        bs.mark_payment_terminated(seller_id=sid, order_id=f"BILL-TR-{i}", status="CANCELED")
    assert "BILL-TR-0" not in store[bs._LEDGER_PREFIX + sid]["terminated"]
    _rec, state = bs.claim_confirm_payment(
        seller_id=sid, plan="plus", order_id="BILL-TR-0", amount=19000, payment_key="pk_tr0", live=True
    )
    assert state == "terminated"
    with pytest.raises(bs.BillingTerminatedError):
        bs.record_confirmed_payment(
            seller_id=sid, plan="plus", order_id="BILL-TR-0", amount=19000,
            payment_key="pk_tr0", live=True, strict=True, reserved_seq=1,
        )

    # 3) Termination persistence failure returns HTTP 503 instead of silently succeeding.
    payload = client.post("/seller/billing/select", json={"plan": "plus"}).get_json()["checkout_payload"]
    oid_fail = payload["order_id"]
    orig_set = st.state_set

    def fail_term_set(key, val):
        if key == bs._TERMINATED_PREFIX + oid_fail:
            raise RuntimeError("pg down during terminate")
        return orig_set(key, val)

    monkeypatch.setattr(st, "state_set", fail_term_set)
    with patch("src.payments.toss.confirm_payment", return_value={
        "ok": False, "status": "CANCELED", "terminal_failure": True, "sandbox": False,
    }):
        r503 = client.get(f"/seller/billing/success?paymentKey=pk_tf&orderId={oid_fail}&amount=19000")
    assert r503.status_code == 503


def test_sheets_post_check_repair_race_converges_preserving_balance(billing_env, monkeypatch):
    _client, bs, store = billing_env
    sid = "seller-sheet-post"

    class _PostRaceWS:
        header = ["seller_id", "plan", "token_balance"]

        def __init__(self):
            self.rows = [[sid, "pro", "41"]]
            self.raced = False

        def row_values(self, idx):
            return list(self.header) if idx == 1 else []

        def get_all_records(self):
            return [dict(zip(self.header, r)) for r in self.rows]

        def get_all_values(self):
            return [list(self.header)] + [list(r) for r in self.rows]

        def update_cell(self, r, c, val):
            if c == 2 and val == "pro" and not self.raced:
                self.raced = True
                # Another worker commits manual Free (seq=3) AFTER pre-write check passed.
                bs._apply_plan_and_ledger_atomic(sid, target_plan="free", manual=True)
                self.rows[r - 2][c - 1] = "free"
            self.rows[r - 2][c - 1] = val

    ws = _PostRaceWS()
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-post-race", raising=False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)
    bs.record_confirmed_payment(
        seller_id=sid, plan="plus", order_id="BILL-PR-1", amount=19000, payment_key="pk_pr1", live=True, strict=True
    )
    bs.record_confirmed_payment(
        seller_id=sid, plan="pro", order_id="BILL-PR-2", amount=49000, payment_key="pk_pr2", live=True, strict=True
    )
    # Apply Pro (seq=2) into ledger first so repair tries to write Pro with expected_seq=2.
    monkeypatch.setattr(bs, "_SHEET_ID", None, raising=False)
    store[bs._ACCOUNT_PREFIX + sid] = {"plan": "free", "token_balance": 41, "last_seq": 0}
    bs._apply_plan_and_ledger_atomic(sid, target_plan="pro", oid="BILL-PR-2", manual=False)
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-post-race", raising=False)

    # Now run Sheets repair with expected_seq=2; post-write convergence must detect Free (seq=3) and rewrite Free.
    bs._save(sid, {"plan": "pro", "token_balance": 41}, only_plan=True, expected_seq=2, is_repair=True)
    assert ws.rows == [[sid, "free", "41"]]
    assert store[bs._LEDGER_PREFIX + sid]["last_applied_plan"] == "free"
    assert bs.recover_unapplied_plan(sid) is None


def test_unapplied_live_receipt_stays_paused_under_test_keys(billing_env, monkeypatch):
    _client, bs, store = billing_env
    sid = "seller-live-test-key"
    bs.create_pending_payment(seller_id=sid, plan="plus", order_id="BILL-LK-1", amount=19000, live=True)
    bs.record_confirmed_payment(
        seller_id=sid, plan="plus", order_id="BILL-LK-1", amount=19000, payment_key="pk_lk1", live=True, strict=True
    )
    # Also inject a stale live=False unapplied entry to confirm pruning still runs.
    store[bs._LEDGER_PREFIX + sid]["receipts"]["BILL-TST-DROP"] = {
        "seller_id": sid, "plan": "plus", "order_id": "BILL-TST-DROP", "seq": 99, "live": False, "applied": False
    }
    store[bs._LEDGER_PREFIX + sid]["unapplied"].append("BILL-TST-DROP")
    monkeypatch.setenv("TOSS_CLIENT_KEY", "test_ck_sw")
    monkeypatch.setenv("TOSS_SECRET_KEY", "test_sk_sw")

    with pytest.raises(bs.BillingCommitError):
        bs.apply_confirmed_payment("BILL-LK-1", seller_id=sid)
    assert bs.get_account(sid)["plan"] == "free"
    assert bs.get_pending_payment("BILL-LK-1", seller_id=sid) is not None
    assert "BILL-LK-1" in store[bs._LEDGER_PREFIX + sid]["unapplied"]

    assert bs.recover_unapplied_plan(sid) is None
    assert bs.get_account(sid)["plan"] == "free"
    assert "BILL-LK-1" in store[bs._LEDGER_PREFIX + sid]["unapplied"]
    assert "BILL-TST-DROP" not in store[bs._LEDGER_PREFIX + sid]["unapplied"]

    res_test = bs.apply_confirmed_payment("BILL-TST-DROP", seller_id=sid)
    assert res_test["applied"] is False and res_test["superseded"] is True


def test_delay_banner_targets_requested_order_and_initial_timeout_clears_cleanly(billing_env):
    from urllib.parse import quote
    client, bs, _store = billing_env
    sid = "seller-banner-oid"
    with client.session_transaction() as s:
        s.update(user_id=sid, user_email="bo@example.com", user_role="seller")

    # 1) Order A canceled while Order B recovers: ?order_id=A must NOT redirect to B's success message.
    bs.claim_confirm_payment(seller_id=sid, plan="plus", order_id="BILL-ORD-A", amount=19000, payment_key="pk_oa", live=True)
    bs.mark_payment_terminated(seller_id=sid, order_id="BILL-ORD-A", status="CANCELED")
    bs.record_confirmed_payment(seller_id=sid, plan="pro", order_id="BILL-ORD-B", amount=49000, payment_key="pk_ob", live=True, strict=True)
    r_a = client.get(f"/seller/billing?error={quote(bs.CONFIRM_CHECK_DELAY_ERROR)}&order_id=BILL-ORD-A")
    assert r_a.status_code == 302 and "notice=" not in r_a.headers["Location"] and "error=" not in r_a.headers["Location"]
    html_a = client.get(r_a.headers["Location"]).get_data(as_text=True)
    assert "결제 상태를 완료로 확인하지 못했어요." in html_a
    assert "Pro 요금제 결제가 완료되었습니다." not in html_a

    # 1b) Order A still confirming while Order C recovers: keep Order A delay banner instead of C's success.
    bs.claim_confirm_payment(seller_id=sid, plan="plus", order_id="BILL-ORD-PEND", amount=19000, payment_key="pk_op", live=True)
    bs.record_confirmed_payment(seller_id=sid, plan="pro", order_id="BILL-ORD-C", amount=49000, payment_key="pk_oc", live=True, strict=True)
    with patch("src.payments.toss.lookup_payment", return_value={"ok": False, "error": "HTTP 503", "terminal_failure": False}):
        html_p = client.get(f"/seller/billing?error={quote(bs.CONFIRM_CHECK_DELAY_ERROR)}&order_id=BILL-ORD-PEND").get_data(as_text=True)
    assert bs.CONFIRM_CHECK_DELAY_ERROR in html_p
    assert "Pro 요금제 결제가 완료되었습니다." not in html_p

    # 2) Initial /confirm timeout redirects with CONFIRM_CHECK_DELAY_ERROR + order_id; lookup recovery shows only completion notice.
    payload = client.post("/seller/billing/select", json={"plan": "pro"}).get_json()["checkout_payload"]
    oid_t = payload["order_id"]
    with patch("src.payments.toss.confirm_payment", return_value={"ok": False, "error": "timeout", "terminal_failure": False}):
        r_to = client.get(f"/seller/billing/success?paymentKey=pk_to&orderId={oid_t}&amount=49000")
    assert r_to.status_code == 302
    assert f"order_id={oid_t}" in r_to.headers["Location"]
    with patch("src.payments.toss.lookup_payment", return_value={
        "ok": True, "status": "DONE", "order_id": oid_t, "amount": 49000,
        "payment_key": "pk_to", "sandbox": False, "terminal_failure": False,
    }):
        r_ok = client.get(r_to.headers["Location"])
    assert r_ok.status_code == 302 and "error=" not in r_ok.headers["Location"] and "notice=" in r_ok.headers["Location"]
    html_ok = client.get(r_ok.headers["Location"]).get_data(as_text=True)
    assert "Pro 요금제 결제가 완료되었습니다." in html_ok
    assert bs.CONFIRM_CHECK_DELAY_ERROR not in html_ok
    assert "결제 승인 확인에 실패했어요." not in html_ok


def test_slow_record_confirmed_payment_never_downgrades_applied_flag(billing_env, monkeypatch):
    from src.db import image_translate_queue_pg as st
    _client, bs, store = billing_env
    sid = "seller-slow-rec"
    orig_update = st.state_update
    raced = {"done": False}

    def interleave_apply(key, fn):
        if key == bs._CONFIRMED_PREFIX + "BILL-SLOW-1" and not raced["done"]:
            raced["done"] = True
            # Worker B applies the receipt before Worker A writes _CONFIRMED_PREFIX.
            bs.apply_confirmed_payment("BILL-SLOW-1", seller_id=sid)
        return orig_update(key, fn)

    monkeypatch.setattr(st, "state_update", interleave_apply)
    out = bs.record_confirmed_payment(
        seller_id=sid, plan="plus", order_id="BILL-SLOW-1", amount=19000, payment_key="pk_sl1", live=True, strict=True
    )
    assert out["applied"] is True
    assert store[bs._CONFIRMED_PREFIX + "BILL-SLOW-1"]["applied"] is True

    # If _CONFIRMED_PREFIX is stale (applied=False), get_confirmed_payment prefers applied=True from ledger.
    store[bs._CONFIRMED_PREFIX + "BILL-SLOW-1"]["applied"] = False
    got = bs.get_confirmed_payment("BILL-SLOW-1", seller_id=sid)
    assert got is not None and got["applied"] is True


def test_sheets_pro_seq2_then_plus_seq1_reconciles_to_pro(billing_env, monkeypatch):
    _client, bs, store = billing_env
    sid = "seller-sheet-order"

    class _SeqWS:
        header = ["seller_id", "plan", "token_balance"]

        def __init__(self):
            self.rows = [[sid, "free", "41"]]

        def row_values(self, idx):
            return list(self.header) if idx == 1 else []

        def get_all_records(self):
            return [dict(zip(self.header, r)) for r in self.rows]

        def get_all_values(self):
            return [list(self.header)] + [list(r) for r in self.rows]

        def update_cell(self, r, c, val):
            self.rows[r - 2][c - 1] = val

    ws = _SeqWS()
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-seq", raising=False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)
    bs.record_confirmed_payment(
        seller_id=sid, plan="plus", order_id="BILL-SQ-1", amount=19000, payment_key="pk_sq1", live=True, strict=True
    )
    bs.record_confirmed_payment(
        seller_id=sid, plan="pro", order_id="BILL-SQ-2", amount=49000, payment_key="pk_sq2", live=True, strict=True
    )
    # 1) Pro(seq=2) writes Sheets before ledger completion.
    bs._save(sid, {"plan": "pro", "token_balance": 41}, only_plan=True, expected_seq=2)
    # 2) Plus(seq=1) writes Sheets and marks applied.
    bs._save(sid, {"plan": "plus", "token_balance": 41}, only_plan=True, expected_seq=1)
    bs.mark_confirmed_applied("BILL-SQ-1", seller_id=sid, superseded=False)
    # 3) Pro(seq=2) completes ledger; Sheets must converge back to Pro preserving balance 41.
    bs.mark_confirmed_applied("BILL-SQ-2", seller_id=sid, superseded=False)
    assert ws.rows == [[sid, "pro", "41"]]
    assert store[bs._LEDGER_PREFIX + sid]["last_applied_plan"] == "pro"
    assert store[bs._LEDGER_PREFIX + sid]["unapplied"] == []


def test_termination_revokes_unapplied_receipt_but_keeps_applied_receipt(billing_env):
    _client, bs, store = billing_env
    sid = "seller-term-unapp"
    # 1) Unapplied DONE receipt followed by CANCELED must revoke receipt and stop recovery.
    bs.record_confirmed_payment(
        seller_id=sid, plan="plus", order_id="BILL-TU-1", amount=19000, payment_key="pk_tu1", live=True, strict=True
    )
    assert "BILL-TU-1" in store[bs._LEDGER_PREFIX + sid]["unapplied"]
    bs.mark_payment_terminated(seller_id=sid, order_id="BILL-TU-1", status="CANCELED")
    assert bs._TERMINATED_PREFIX + "BILL-TU-1" in store
    assert "BILL-TU-1" not in store[bs._LEDGER_PREFIX + sid]["unapplied"]
    assert "BILL-TU-1" not in store[bs._LEDGER_PREFIX + sid]["receipts"]
    assert store[bs._CONFIRMED_PREFIX + "BILL-TU-1"].get("deleted") is True
    assert bs.recover_unapplied_plan(sid) is None
    assert bs.get_account(sid)["plan"] == "free"

    # 2) Already-applied receipt is NOT revoked by mark_payment_terminated.
    bs.record_confirmed_payment(
        seller_id=sid, plan="plus", order_id="BILL-TU-2", amount=19000, payment_key="pk_tu2", live=True, strict=True
    )
    bs.apply_confirmed_payment("BILL-TU-2", seller_id=sid)
    bs.mark_payment_terminated(seller_id=sid, order_id="BILL-TU-2", status="CANCELED")
    assert bs._TERMINATED_PREFIX + "BILL-TU-2" not in store
    assert bs.get_confirmed_payment("BILL-TU-2", seller_id=sid)["applied"] is True
    assert bs.get_account(sid)["plan"] == "plus"


def test_pruning_race_during_claim_and_record_blocks_terminated_order(billing_env, monkeypatch):
    from src.db import image_translate_queue_pg as st
    _client, bs, store = billing_env
    sid = "seller-prune-race"

    # Simulate another worker terminating and pruning BILL-PR-RACE right after pre-check read.
    orig_update = st.state_update
    raced = {"claim": False, "record": False}

    def race_claim(key, fn):
        if key == bs._LEDGER_PREFIX + sid and not raced["claim"]:
            raced["claim"] = True
            bs.mark_payment_terminated(seller_id=sid, order_id="BILL-PR-RACE", status="CANCELED")
            for i in range(32):
                bs.mark_payment_terminated(seller_id=sid, order_id=f"BILL-PR-FILL-{i}", status="CANCELED")
        return orig_update(key, fn)

    monkeypatch.setattr(st, "state_update", race_claim)
    _rec, state = bs.claim_confirm_payment(
        seller_id=sid, plan="plus", order_id="BILL-PR-RACE", amount=19000, payment_key="pk_prr", live=True
    )
    assert state == "terminated"
    assert "BILL-PR-RACE" not in store[bs._LEDGER_PREFIX + sid]["confirming"]

    def race_record(key, fn):
        if key == bs._LEDGER_PREFIX + sid and not raced["record"]:
            raced["record"] = True
            bs.mark_payment_terminated(seller_id=sid, order_id="BILL-PR-REC", status="CANCELED")
            for i in range(32):
                bs.mark_payment_terminated(seller_id=sid, order_id=f"BILL-PR-RFILL-{i}", status="CANCELED")
        return orig_update(key, fn)

    monkeypatch.setattr(st, "state_update", race_record)
    with pytest.raises(bs.BillingTerminatedError):
        bs.record_confirmed_payment(
            seller_id=sid, plan="plus", order_id="BILL-PR-REC", amount=19000,
            payment_key="pk_prrec", live=True, strict=True, reserved_seq=99,
        )
    assert "BILL-PR-REC" not in store[bs._LEDGER_PREFIX + sid]["receipts"]
    assert "BILL-PR-REC" not in store[bs._LEDGER_PREFIX + sid]["unapplied"]
    assert bs._CONFIRMED_PREFIX + "BILL-PR-REC" not in store


def test_billing_page_returns_503_when_termination_persist_fails(billing_env, monkeypatch):
    from src.db import image_translate_queue_pg as st
    client, bs, _store = billing_env
    sid = "seller-bp-503"
    with client.session_transaction() as s:
        s.update(user_id=sid, user_email="bp503@example.com", user_role="seller")
    bs.claim_confirm_payment(
        seller_id=sid, plan="plus", order_id="BILL-BP-503", amount=19000, payment_key="pk_bp503", live=True
    )
    orig_set = st.state_set

    def fail_term(key, val):
        if key == bs._TERMINATED_PREFIX + "BILL-BP-503":
            raise RuntimeError("pg write down")
        return orig_set(key, val)

    monkeypatch.setattr(st, "state_set", fail_term)
    with patch("src.payments.toss.lookup_payment", return_value={
        "ok": False, "status": "CANCELED", "terminal_failure": True, "sandbox": False,
    }):
        resp = client.get("/seller/billing")
    assert resp.status_code == 503
    assert "결제 상태를 저장하지 못했어요." in resp.get_data(as_text=True)


def test_in_progress_recovery_banner_and_free_plan_revisit_and_en_i18n(billing_env):
    from urllib.parse import quote
    from src.seller_console import i18n
    client, bs, _store = billing_env
    sid = "seller-inprog"
    with client.session_transaction() as s:
        s.update(user_id=sid, user_email="ip@example.com", user_role="seller")

    # 1) Non-terminal IN_PROGRESS redirects to delay banner with order_id; subsequent DONE shows only completion.
    payload = client.post("/seller/billing/select", json={"plan": "plus"}).get_json()["checkout_payload"]
    oid = payload["order_id"]
    with patch("src.payments.toss.confirm_payment", return_value={
        "ok": False, "status": "IN_PROGRESS", "terminal_failure": False, "sandbox": False,
    }):
        r_ip = client.get(f"/seller/billing/success?paymentKey=pk_ip&orderId={oid}&amount=19000")
    assert r_ip.status_code == 302 and f"order_id={oid}" in r_ip.headers["Location"]
    with patch("src.payments.toss.lookup_payment", return_value={
        "ok": True, "status": "DONE", "order_id": oid, "amount": 19000,
        "payment_key": "pk_ip", "sandbox": False, "terminal_failure": False,
    }):
        r_done = client.get(r_ip.headers["Location"])
    assert r_done.status_code == 302 and "error=" not in r_done.headers["Location"] and "notice=" in r_done.headers["Location"]
    html_done = client.get(r_done.headers["Location"]).get_data(as_text=True)
    assert "Plus 요금제 결제가 완료되었습니다." in html_done
    assert "결제 상태를 완료로 확인하지 못했어요." not in html_done

    # 2) After switching back to Free, revisiting the old delay URL never says "Free 요금제 결제가 완료되었습니다."
    bs.set_plan(sid, "free")
    r_rev = client.get(f"/seller/billing?error={quote(bs.CONFIRM_CHECK_DELAY_ERROR)}&order_id={oid}")
    assert r_rev.status_code == 302 and "notice=" in r_rev.headers["Location"]
    html_rev = client.get(r_rev.headers["Location"]).get_data(as_text=True)
    assert "현재 Free 요금제가 적용 중이에요." in html_rev
    assert "Free 요금제 결제가 완료되었습니다." not in html_rev

    # 3) English billing page translates all new messages without KO · misses.
    import re as _re
    i18n._message_misses.clear()
    for ko_msg, en_expected in (
        (bs.CONFIRM_CHECK_DELAY_ERROR, "Checking your payment approval status."),
        ("결제 환경이 변경되어 승인 상태를 확인하지 못했어요. 잠시 후 다시 확인해주세요.", "payment environment changed"),
        ("결제 승인 확인을 시작하지 못했어요. 잠시 후 다시 시도해주세요.", "Could not start payment approval verification."),
        ("결제 상태를 저장하지 못했어요. 잠시 후 다시 시도해주세요.", "Could not save the payment status."),
        ("현재 Free 요금제가 적용 중이에요.", "The Free plan is currently active."),
    ):
        if ko_msg == bs.CONFIRM_CHECK_DELAY_ERROR:
            # Delay banner redirects cleanly to current-plan notice while preserving ?lang=en.
            html_en = client.get(f"/seller/billing?lang=en&error={quote(ko_msg)}", follow_redirects=True).get_data(as_text=True)
            en_expected = "The Free plan is currently active."
        else:
            html_en = client.get(f"/seller/billing?lang=en&error={quote(ko_msg)}").get_data(as_text=True)
        statuses = " ".join(_re.findall(r'class="pc-status[^"]*".*?</div>', html_en, flags=_re.S))
        assert en_expected in statuses, (ko_msg, statuses)
        assert "KO · " not in statuses, (ko_msg, statuses)
    with client.application.test_request_context("/seller/billing?lang=en"):
        assert i18n.trmsg(bs.CONFIRM_CHECK_DELAY_ERROR) == "Checking your payment approval status. Please refresh this page shortly."
    assert not any(ep.endswith("billing_page") for ep, _m in i18n.message_misses())


def test_test_mode_payment_deduplicates_confirm_and_keeps_free(billing_env, monkeypatch):
    client, bs, _store = billing_env
    sid = "seller-test-idem"
    with client.session_transaction() as s:
        s.update(user_id=sid, user_email="ti@example.com", user_role="seller")
    monkeypatch.setenv("TOSS_CLIENT_KEY", "test_ck_idem")
    monkeypatch.setenv("TOSS_SECRET_KEY", "test_sk_idem")

    payload = client.post("/seller/billing/select", json={"plan": "plus"}).get_json()["checkout_payload"]
    oid = payload["order_id"]
    with patch("src.payments.toss.confirm_payment", return_value={"ok": False, "error": "timeout"}) as mock_confirm:
        r1 = client.get(f"/seller/billing/success?paymentKey=pk_ti&orderId={oid}&amount=19000")
    assert r1.status_code == 302 and mock_confirm.call_count == 1
    assert bs.get_account(sid)["plan"] == "free"

    # Visiting /seller/billing must not drop the test claim or activate any plan.
    client.get("/seller/billing")
    assert bs.get_account(sid)["plan"] == "free"

    with patch("src.payments.toss.confirm_payment") as mock_confirm2, patch(
        "src.payments.toss.lookup_payment",
        return_value={"ok": True, "status": "DONE", "order_id": oid, "amount": 19000, "payment_key": "pk_ti", "sandbox": False},
    ) as mock_lookup:
        r2 = client.get(f"/seller/billing/success?paymentKey=pk_ti&orderId={oid}&amount=19000")
    assert r2.status_code == 302
    assert mock_confirm2.call_count == 0
    assert mock_lookup.call_count == 1
    assert bs.get_account(sid)["plan"] == "free"


def test_sheets_cancel_race_never_resurrects_deleted_receipt(billing_env, monkeypatch):
    _client, bs, store = billing_env
    sid = "seller-sheet-cancel-race"

    class _CancelWS:
        header = ["seller_id", "plan", "token_balance"]

        def __init__(self):
            self.rows = [[sid, "free", "41"]]

        def row_values(self, idx):
            return list(self.header) if idx == 1 else []

        def get_all_records(self):
            return [dict(zip(self.header, r)) for r in self.rows]

        def get_all_values(self):
            return [list(self.header)] + [list(r) for r in self.rows]

        def update_cell(self, r, c, val):
            self.rows[r - 2][c - 1] = val

    ws = _CancelWS()
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-cancel-race", raising=False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)
    bs.record_confirmed_payment(
        seller_id=sid, plan="plus", order_id="BILL-SCR-1", amount=19000, payment_key="pk_scr1", live=True, strict=True
    )
    # Worker A persists baseline_plan="free" and applies Plus to Sheets, then Worker B terminates BILL-SCR-1 before mark_confirmed_applied runs.
    bs._ensure_sheet_baseline_plan(sid, store[bs._LEDGER_PREFIX + sid])
    bs._save(sid, {"plan": "plus", "token_balance": 41}, only_plan=True, expected_seq=1)
    assert ws.rows == [[sid, "plus", "41"]]
    bs.mark_payment_terminated(seller_id=sid, order_id="BILL-SCR-1", status="CANCELED")

    with pytest.raises(bs.BillingTerminatedError):
        bs.mark_confirmed_applied("BILL-SCR-1", seller_id=sid, superseded=False)
    assert bs.get_confirmed_payment("BILL-SCR-1", seller_id=sid) is None
    assert bs._TERMINATED_PREFIX + "BILL-SCR-1" in store
    assert "BILL-SCR-1" not in store[bs._LEDGER_PREFIX + sid]["receipts"]
    assert ws.rows == [[sid, "free", "41"]]


def test_sheets_plus_apply_no_oscillation_and_recovers_drifted_sheet(billing_env, monkeypatch):
    _client, bs, store = billing_env
    sid = "seller-sheet-no-osc"
    writes: list[str] = []

    class _OscWS:
        header = ["seller_id", "plan", "token_balance"]

        def __init__(self):
            self.rows = [[sid, "free", "41"]]

        def row_values(self, idx):
            return list(self.header) if idx == 1 else []

        def get_all_records(self):
            return [dict(zip(self.header, r)) for r in self.rows]

        def get_all_values(self):
            return [list(self.header)] + [list(r) for r in self.rows]

        def update_cell(self, r, c, val):
            if c == 2:
                writes.append(val)
            self.rows[r - 2][c - 1] = val

    ws = _OscWS()
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-no-osc", raising=False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)
    bs.set_plan(sid, "free")
    writes.clear()
    bs.record_confirmed_payment(
        seller_id=sid, plan="plus", order_id="BILL-OSC-1", amount=19000, payment_key="pk_osc1", live=True, strict=True
    )
    bs.apply_confirmed_payment("BILL-OSC-1", seller_id=sid)
    assert writes == ["plus"]  # never oscillates plus -> free -> plus
    assert ws.rows == [[sid, "plus", "41"]]

    # Simulate Sheets drifting back to free while ledger says plus with unapplied=[].
    ws.rows[0][1] = "free"
    assert bs.has_pending_recovery(sid) is True
    assert bs.recover_unapplied_plan(sid) == "plus"
    assert ws.rows == [[sid, "plus", "41"]]
    assert bs.has_pending_recovery(sid) is False


def test_test_mode_concurrent_pending_read_only_confirms_once(billing_env, monkeypatch):
    client, bs, store = billing_env
    sid = "seller-test-race"
    with client.session_transaction() as s:
        s.update(user_id=sid, user_email="tr@example.com", user_role="seller")
    monkeypatch.setenv("TOSS_CLIENT_KEY", "test_ck_race")
    monkeypatch.setenv("TOSS_SECRET_KEY", "test_sk_race")

    payload = client.post("/seller/billing/select", json={"plan": "plus"}).get_json()["checkout_payload"]
    oid = payload["order_id"]
    stale_pending = bs.get_pending_payment(oid, seller_id=sid)
    confirm_calls = {"n": 0}

    def _ok_confirm(**kw):
        confirm_calls["n"] += 1
        return {"ok": True, "status": "DONE", "order_id": kw["order_id"], "amount": kw["amount"], "payment_key": kw["payment_key"], "sandbox": False}

    with patch("src.payments.toss.confirm_payment", side_effect=_ok_confirm):
        r1 = client.get(f"/seller/billing/success?paymentKey=pk_trc&orderId={oid}&amount=19000")
        assert r1.status_code == 302
        assert store[bs._TEST_CLAIMED_PREFIX + oid]["done"] is True
        assert store[bs._TEST_CLAIMED_PREFIX + oid]["deleted"] is False
        # Simulate a second worker that already loaded pending before r1 popped it.
        with patch.object(bs, "get_pending_payment", return_value=stale_pending):
            r2 = client.get(f"/seller/billing/success?paymentKey=pk_trc&orderId={oid}&amount=19000")
        assert r2.status_code == 302
    assert confirm_calls["n"] == 1
    assert bs.get_account(sid)["plan"] == "free"


def test_success_replay_after_free_switch_and_en_503_rendering(billing_env, monkeypatch):
    from urllib.parse import unquote_plus
    from src.db import image_translate_queue_pg as st
    client, bs, _store = billing_env
    sid = "seller-replay-en"
    with client.session_transaction() as s:
        s.update(user_id=sid, user_email="ren@example.com", user_role="seller")

    payload = client.post("/seller/billing/select", json={"plan": "plus"}).get_json()["checkout_payload"]
    oid = payload["order_id"]
    with patch("src.payments.toss.confirm_payment", return_value={
        "ok": True, "status": "DONE", "order_id": oid, "amount": 19000, "payment_key": "pk_ren", "sandbox": False,
    }):
        r1 = client.get(f"/seller/billing/success?paymentKey=pk_ren&orderId={oid}&amount=19000")
    assert r1.status_code == 302 and bs.get_account(sid)["plan"] == "plus"

    # Switch back to Free, then replay /seller/billing/success?lang=en: must show current plan & preserve lang=en.
    bs.set_plan(sid, "free")
    r_rep = client.get(f"/seller/billing/success?lang=en&paymentKey=pk_ren&orderId={oid}&amount=19000")
    assert r_rep.status_code == 302
    loc = r_rep.headers["Location"]
    assert "lang=en" in loc
    assert "현재 Free 요금제가 적용 중이에요." in unquote_plus(loc)
    assert "Free 요금제 결제가 완료되었습니다." not in unquote_plus(loc)
    html_rep = client.get(loc).get_data(as_text=True)
    assert "The Free plan is currently active." in html_rep

    # Direct HTTP 503 render from /seller/billing/success?lang=en must render English (billing_success maps to billing_page).
    p2 = client.post("/seller/billing/select", json={"plan": "pro"}).get_json()["checkout_payload"]
    oid2 = p2["order_id"]
    orig_update = st.state_update

    def _boom_ledger(key, fn):
        if key == bs._LEDGER_PREFIX + sid:
            raise RuntimeError("pg down")
        return orig_update(key, fn)

    monkeypatch.setattr(st, "state_update", _boom_ledger)
    r503 = client.get(f"/seller/billing/success?lang=en&paymentKey=pk_503en&orderId={oid2}&amount=49000")
    assert r503.status_code == 503
    html_503 = r503.get_data(as_text=True)
    assert "Could not start payment approval verification." in html_503
    assert "This screen is still in Korean." not in html_503


def test_pg_billing_sql_lock_order_is_canonical(billing_env, monkeypatch):
    import contextlib
    from src.db import image_translate_queue_pg as st, pg
    _client, bs, store = billing_env
    sid = "seller-lock-order"
    rank_of = {
        bs._LEDGER_PREFIX + sid: 0,
        bs._ACCOUNT_PREFIX + sid: 1,
    }
    tx_logs: list[list[int]] = []

    class _SpyCur:
        def __init__(self, staged):
            self.staged = staged
            self.locks: list[str] = []
            self._last = None

        def execute(self, sql, params=()):
            s = str(sql)
            if "INSERT INTO app_state" in s:
                k = params[0]
                self.staged.setdefault(k, {})
            elif "FOR UPDATE" in s:
                k = params[0]
                self.locks.append(k)
                self._last = (copy.deepcopy(self.staged[k]),) if k in self.staged else None
            elif "UPDATE app_state" in s:
                import json as _json
                val, k = params
                self.staged[k] = _json.loads(val)

        def fetchone(self):
            return self._last

    def _key_rank(k: str) -> int:
        if k in rank_of:
            return rank_of[k]
        if k.startswith(bs._TERMINATED_PREFIX):
            return 2
        if k.startswith(bs._CONFIRMED_PREFIX):
            return 3
        if k.startswith(bs._PENDING_PREFIX):
            return 4
        if k.startswith(bs._TEST_CLAIMED_PREFIX):
            return 5
        raise AssertionError(f"unexpected lock key: {k}")

    @contextlib.contextmanager
    def _spy_tx():
        staged = copy.deepcopy(store)
        cur = _SpyCur(staged)
        try:
            yield cur
        except Exception:
            raise
        else:
            store.clear()
            store.update(staged)
            # First lock acquisition per key inside each tx must be monotonically non-decreasing.
            seen = []
            for k in cur.locks:
                if k not in seen:
                    seen.append(k)
            ranks = [_key_rank(k) for k in seen]
            assert ranks == sorted(ranks), f"lock order violated: {seen} -> {ranks}"
            tx_logs.append(ranks)

    def _spy_update_in_tx(cur, key, fn):
        cur.execute("INSERT INTO app_state (key, value, updated_at) VALUES (%s, '{}'::jsonb, now()) ON CONFLICT (key) DO NOTHING", (key,))
        cur.execute("SELECT value FROM app_state WHERE key=%s FOR UPDATE", (key,))
        row = cur.fetchone()
        cur_val = copy.deepcopy(row[0]) if row else {}
        nxt = dict(fn(cur_val) or {})
        import json as _json
        cur.execute("UPDATE app_state SET value=%s::jsonb, updated_at=now() WHERE key=%s", (_json.dumps(nxt), key))
        return copy.deepcopy(nxt)

    monkeypatch.setattr(bs, "_real_pg_enabled", lambda: True)
    monkeypatch.setattr(pg, "tx", _spy_tx)
    monkeypatch.setattr(st, "state_update_in_tx", _spy_update_in_tx)

    bs.claim_confirm_payment(seller_id=sid, plan="plus", order_id="BILL-LO-1", amount=19000, payment_key="pk_lo1", live=True)
    bs.record_confirmed_payment(seller_id=sid, plan="plus", order_id="BILL-LO-1", amount=19000, payment_key="pk_lo1", live=True, strict=True)
    bs.apply_confirmed_payment("BILL-LO-1", seller_id=sid)
    bs.claim_confirm_payment(seller_id=sid, plan="pro", order_id="BILL-LO-2", amount=49000, payment_key="pk_lo2", live=True)
    bs.mark_payment_terminated(seller_id=sid, order_id="BILL-LO-2", status="CANCELED")
    assert len(tx_logs) >= 5


def test_first_payment_sheet_crash_then_cancel_rolls_back_via_baseline(billing_env, monkeypatch):
    _client, bs, store = billing_env
    sid = "seller-first-cancel"

    class _CrashWS:
        header = ["seller_id", "plan", "token_balance"]

        def __init__(self):
            self.rows = [[sid, "free", "25"]]
            self.down = False

        def row_values(self, idx):
            if self.down:
                raise RuntimeError("sheets down")
            return list(self.header) if idx == 1 else []

        def get_all_records(self):
            if self.down:
                raise RuntimeError("sheets down")
            return [dict(zip(self.header, r)) for r in self.rows]

        def get_all_values(self):
            if self.down:
                raise RuntimeError("sheets down")
            return [list(self.header)] + [list(r) for r in self.rows]

        def update_cell(self, r, c, val):
            if self.down:
                raise RuntimeError("sheets down")
            self.rows[r - 2][c - 1] = val

    ws = _CrashWS()
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-first-cancel", raising=False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)
    bs.record_confirmed_payment(
        seller_id=sid, plan="plus", order_id="BILL-FC-1", amount=19000, payment_key="pk_fc1", live=True, strict=True
    )
    # Persist baseline_plan="free" and crash right after writing "plus" to Sheets (before mark_confirmed_applied).
    ledger = bs._ensure_sheet_baseline_plan(sid, store[bs._LEDGER_PREFIX + sid])
    assert ledger["baseline_plan"] == "free" and ledger["last_applied_seq"] == 0
    bs._save(sid, {"plan": "plus", "token_balance": 25}, only_plan=True, expected_seq=1)
    assert ws.rows == [[sid, "plus", "25"]]

    # Terminate while Sheets is transiently unreachable -> termination still commits, recovery stays True.
    ws.down = True
    bs.mark_payment_terminated(seller_id=sid, order_id="BILL-FC-1", status="CANCELED")
    bs.clear_memory()
    assert bs.has_pending_recovery(sid) is True

    # Once Sheets recovers, recover_unapplied_plan restores "free" and returns None.
    ws.down = False
    assert bs.recover_unapplied_plan(sid) is None
    assert ws.rows == [[sid, "free", "25"]]
    assert bs.has_pending_recovery(sid) is False


def test_pro_account_pruning_race_never_downgrades_to_free(billing_env, monkeypatch):
    _client, bs, store = billing_env
    sid = "seller-pro-prune"

    class _ProWS:
        header = ["seller_id", "plan", "token_balance"]

        def __init__(self):
            self.rows = [[sid, "pro", "90"]]
            self.writes: list[str] = []

        def row_values(self, idx):
            return list(self.header) if idx == 1 else []

        def get_all_records(self):
            return [dict(zip(self.header, r)) for r in self.rows]

        def get_all_values(self):
            return [list(self.header)] + [list(r) for r in self.rows]

        def update_cell(self, r, c, val):
            self.writes.append(val)
            self.rows[r - 2][c - 1] = val

    ws = _ProWS()
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-pro-prune", raising=False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)
    bs.record_confirmed_payment(
        seller_id=sid, plan="plus", order_id="BILL-PP-0", amount=19000, payment_key="pk_pp0", live=True, strict=True
    )
    orig_lock = bs._with_pg_seller_lock
    import contextlib
    raced = {"done": False}

    @contextlib.contextmanager
    def racing_lock(s_id):
        if not raced["done"]:
            raced["done"] = True
            bs.mark_payment_terminated(seller_id=sid, order_id="BILL-PP-0", status="CANCELED")
            for i in range(1, 33):
                bs.mark_payment_terminated(seller_id=sid, order_id=f"BILL-PP-{i}", status="CANCELED")
            assert "BILL-PP-0" not in store[bs._LEDGER_PREFIX + sid]["terminated"]
        with orig_lock(s_id):
            yield

    monkeypatch.setattr(bs, "_with_pg_seller_lock", racing_lock)
    with pytest.raises(bs.BillingTerminatedError):
        bs.apply_confirmed_payment("BILL-PP-0", seller_id=sid)
    assert ws.rows == [[sid, "pro", "90"]]
    assert ws.writes == []


def test_sheets_repair_respects_live_env_and_concurrent_free_winner(billing_env, monkeypatch):
    _client, bs, store = billing_env
    sid = "seller-sheet-env-rec"

    class _EnvWS:
        header = ["seller_id", "plan", "token_balance"]

        def __init__(self):
            self.rows = [[sid, "free", "10"]]
            self.writes: list[str] = []
            self.race_free = False

        def row_values(self, idx):
            return list(self.header) if idx == 1 else []

        def get_all_records(self):
            return [dict(zip(self.header, r)) for r in self.rows]

        def get_all_values(self):
            return [list(self.header)] + [list(r) for r in self.rows]

        def update_cell(self, r, c, val):
            self.writes.append(val)
            self.rows[r - 2][c - 1] = val

    ws = _EnvWS()
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-env-rec", raising=False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)
    bs.record_confirmed_payment(
        seller_id=sid, plan="plus", order_id="BILL-ER-1", amount=19000, payment_key="pk_er1", live=True, strict=True
    )
    bs.apply_confirmed_payment("BILL-ER-1", seller_id=sid)
    # Drift Sheets back to free; non-live keys must NOT re-activate paid Plus.
    ws.rows[0][1] = "free"
    ws.writes.clear()
    for ck, sk in (("test_ck", "test_sk"), ("", ""), ("test_ck", "live_sk")):
        monkeypatch.setenv("TOSS_CLIENT_KEY", ck)
        monkeypatch.setenv("TOSS_SECRET_KEY", sk)
        assert bs.has_pending_recovery(sid) is True
        assert bs.recover_unapplied_plan(sid) is None
        assert ws.rows == [[sid, "free", "10"]]
        assert ws.writes == []

    # Under live keys, if concurrent manual Free wins during repair, recover_unapplied_plan returns None (not "plus").
    monkeypatch.setenv("TOSS_CLIENT_KEY", "live_ck_ok")
    monkeypatch.setenv("TOSS_SECRET_KEY", "live_sk_ok")
    orig_save = bs._save

    def race_free_save(s_id, acc, **kw):
        if kw.get("is_repair") and not ws.race_free:
            ws.race_free = True
            store[bs._LEDGER_PREFIX + sid]["last_applied_seq"] = 9
            store[bs._LEDGER_PREFIX + sid]["last_applied_plan"] = "free"
            ws.rows[0][1] = "free"
        return orig_save(s_id, acc, **kw)

    monkeypatch.setattr(bs, "_save", race_free_save)
    assert bs.recover_unapplied_plan(sid) is None
    assert ws.rows == [[sid, "free", "10"]]

    # Without concurrent Free, restoring live keys repairs Sheets to Plus cleanly.
    store[bs._LEDGER_PREFIX + sid]["last_applied_seq"] = 1
    store[bs._LEDGER_PREFIX + sid]["last_applied_plan"] = "plus"
    monkeypatch.setattr(bs, "_save", orig_save)
    assert bs.recover_unapplied_plan(sid) == "plus"
    assert ws.rows == [[sid, "plus", "10"]]


def test_preconfirm_read_error_and_test_finish_error_return_honest_503(billing_env, monkeypatch):
    from src.db import image_translate_queue_pg as st
    client, bs, _store = billing_env
    sid = "seller-honest-503"
    with client.session_transaction() as s:
        s.update(user_id=sid, user_email="h503@example.com", user_role="seller")

    orig_get = st.state_get_fresh

    def fail_term_read(key):
        if key.startswith(bs._TERMINATED_PREFIX):
            raise RuntimeError("pg read timeout")
        return orig_get(key)

    monkeypatch.setattr(st, "state_get_fresh", fail_term_read)
    with patch("src.payments.toss.confirm_payment") as mock_confirm:
        r503 = client.get("/seller/billing/success?paymentKey=pk_h&orderId=BILL-H-1&amount=19000")
    assert r503.status_code == 503 and mock_confirm.call_count == 0
    html_503 = r503.get_data(as_text=True)
    assert bs.DELAY_NOTICE_ERROR not in html_503
    assert "결제 승인 확인을 시작하지 못했어요." in html_503

    # General ledger read error on /billing must NOT claim "결제는 승인됐으나..."
    def fail_ledger_read(key):
        if key == bs._LEDGER_PREFIX + sid:
            raise RuntimeError("ledger down")
        return orig_get(key)

    monkeypatch.setattr(st, "state_get_fresh", fail_ledger_read)
    html_bp = client.get("/seller/billing").get_data(as_text=True)
    assert bs.DELAY_NOTICE_ERROR not in html_bp
    assert "결제 정보를 불러오지 못했어요." in html_bp

    # Test-mode finish_test_confirm_payment write failure returns English 503 (not 500) and keeps claim.
    monkeypatch.setattr(st, "state_get_fresh", orig_get)
    monkeypatch.setenv("TOSS_CLIENT_KEY", "test_ck_f503")
    monkeypatch.setenv("TOSS_SECRET_KEY", "test_sk_f503")
    oid_t = client.post("/seller/billing/select", json={"plan": "plus"}).get_json()["checkout_payload"]["order_id"]
    orig_update = st.state_update

    def fail_test_finish(key, fn):
        if key == bs._TEST_CLAIMED_PREFIX + oid_t:
            raise RuntimeError("state_update failed")
        return orig_update(key, fn)

    monkeypatch.setattr(st, "state_update", fail_test_finish)
    with patch("src.payments.toss.confirm_payment", return_value={
        "ok": True, "status": "DONE", "order_id": oid_t, "amount": 19000, "payment_key": "pk_tf503", "sandbox": False,
    }):
        rt503 = client.get(f"/seller/billing/success?lang=en&paymentKey=pk_tf503&orderId={oid_t}&amount=19000")
    assert rt503.status_code == 503
    assert "Could not save the payment status." in rt503.get_data(as_text=True)


def test_test_cancel_never_upgrades_sheet_and_done_survives_late_term_and_revisit(billing_env, monkeypatch):
    from urllib.parse import unquote_plus
    client, bs, store = billing_env
    sid = "seller-test-sheet-iso"
    with client.session_transaction() as s:
        s.update(user_id=sid, user_email="tsi@example.com", user_role="seller")

    class _IsoWS:
        header = ["seller_id", "plan", "token_balance"]

        def __init__(self):
            self.rows = [[sid, "free", "5"]]
            self.writes: list[str] = []

        def row_values(self, idx):
            return list(self.header) if idx == 1 else []

        def get_all_records(self):
            return [dict(zip(self.header, r)) for r in self.rows]

        def get_all_values(self):
            return [list(self.header)] + [list(r) for r in self.rows]

        def update_cell(self, r, c, val):
            self.writes.append(val)
            self.rows[r - 2][c - 1] = val

    ws = _IsoWS()
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-test-iso", raising=False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)

    # Seed existing Pro ledger while Sheets drifted to Free; switch to test_ keys.
    store[bs._LEDGER_PREFIX + sid] = {
        "next_seq": 1, "last_applied_seq": 1, "last_applied_plan": "pro",
        "baseline_plan": "pro", "unapplied": [], "receipts": {}, "confirming": {}, "terminated": {},
    }
    monkeypatch.setenv("TOSS_CLIENT_KEY", "test_ck_iso")
    monkeypatch.setenv("TOSS_SECRET_KEY", "test_sk_iso")
    oid_c = client.post("/seller/billing/select", json={"plan": "plus"}).get_json()["checkout_payload"]["order_id"]
    with patch("src.payments.toss.confirm_payment", return_value={
        "ok": False, "status": "CANCELED", "terminal_failure": True, "sandbox": False,
    }):
        rc = client.get(f"/seller/billing/success?paymentKey=pk_tc&orderId={oid_c}&amount=19000")
    assert rc.status_code == 302
    assert ws.rows == [[sid, "free", "5"]] and ws.writes == []
    assert bs.get_account(sid)["plan"] == "free"

    # Completed test order survives revisit after pending popped AND survives late mark_payment_terminated.
    oid_d = client.post("/seller/billing/select", json={"plan": "plus"}).get_json()["checkout_payload"]["order_id"]
    with patch("src.payments.toss.confirm_payment", return_value={
        "ok": True, "status": "DONE", "order_id": oid_d, "amount": 19000, "payment_key": "pk_td", "sandbox": False,
    }):
        rd1 = client.get(f"/seller/billing/success?paymentKey=pk_td&orderId={oid_d}&amount=19000")
    assert rd1.status_code == 302 and bs.get_pending_payment(oid_d, seller_id=sid) is None
    bs.mark_payment_terminated(seller_id=sid, order_id=oid_d, status="CANCELED")
    assert store[bs._TEST_CLAIMED_PREFIX + oid_d]["done"] is True
    assert store[bs._TEST_CLAIMED_PREFIX + oid_d]["deleted"] is False
    with patch("src.payments.toss.confirm_payment") as mock_c2:
        rd2 = client.get(f"/seller/billing/success?paymentKey=pk_td&orderId={oid_d}&amount=19000")
    assert rd2.status_code == 302 and mock_c2.call_count == 0
    assert "테스트 결제가 승인됐어요" in unquote_plus(rd2.headers["Location"])


def test_get_pending_payment_strict_single_read_and_warm_cache_503(billing_env, monkeypatch):
    from src.db import image_translate_queue_pg as st
    client, bs, _store = billing_env
    sid = "seller-pend-strict"
    with client.session_transaction() as s:
        s.update(user_id=sid, user_email="ps@example.com", user_role="seller")
    oid = client.post("/seller/billing/select", json={"plan": "plus"}).get_json()["checkout_payload"]["order_id"]
    assert oid in bs._pending_payments

    orig_get = st.state_get_fresh
    calls = {"n": 0}

    def count_and_fail_second(key):
        if key == bs._PENDING_PREFIX + oid:
            calls["n"] += 1
            if calls["n"] >= 2:
                raise RuntimeError("second read blip")
        return orig_get(key)

    monkeypatch.setattr(st, "state_get_fresh", count_and_fail_second)
    # Single read succeeds and does not hit a second read.
    p = bs.get_pending_payment_strict(oid, seller_id=sid)
    assert p is not None and calls["n"] == 1

    # Next call fails on its single read -> HTTP 503 even with warm RAM cache.
    with patch("src.payments.toss.confirm_payment") as mock_confirm:
        r503 = client.get(f"/seller/billing/success?paymentKey=pk_ps&orderId={oid}&amount=19000")
    assert r503.status_code == 503 and mock_confirm.call_count == 0
    assert calls["n"] == 2


def test_baseline_pro_rollback_shows_current_plan_not_payment_complete(billing_env, monkeypatch):
    client, bs, store = billing_env
    sid = "seller-base-pro"
    with client.session_transaction() as s:
        s.update(user_id=sid, user_email="bp@example.com", user_role="seller")

    class _BaseWS:
        header = ["seller_id", "plan", "token_balance"]

        def __init__(self):
            self.rows = [[sid, "plus", "30"]]

        def row_values(self, idx):
            return list(self.header) if idx == 1 else []

        def get_all_records(self):
            return [dict(zip(self.header, r)) for r in self.rows]

        def get_all_values(self):
            return [list(self.header)] + [list(r) for r in self.rows]

        def update_cell(self, r, c, val):
            self.rows[r - 2][c - 1] = val

    ws = _BaseWS()
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-base-pro", raising=False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)
    store[bs._LEDGER_PREFIX + sid] = {
        "next_seq": 1, "last_applied_seq": 0, "last_applied_plan": "",
        "baseline_plan": "pro", "unapplied": [], "receipts": {}, "confirming": {},
        "terminated": {"BILL-BP-C": {"seller_id": sid, "order_id": "BILL-BP-C", "status": "CANCELED", "terminated_at": "2026-12-30T00:00:00+00:00"}},
    }
    html = client.get("/seller/billing").get_data(as_text=True)
    assert ws.rows == [[sid, "pro", "30"]]
    assert "현재 Pro 요금제가 적용 중이에요." in html
    assert "Pro 요금제 결제가 완료되었습니다." not in html
    assert bs.recover_unapplied_plan(sid) is None


def test_stale_recovery_worker_after_ledger_prune_never_reissues_new_seq(billing_env):
    _client, bs, store = billing_env
    sid = "seller-stale-prune"
    bs.claim_confirm_payment(
        seller_id=sid, plan="plus", order_id="BILL-SP-0", amount=19000, payment_key="pk_sp0", live=True
    )
    bs.record_confirmed_payment(
        seller_id=sid, plan="plus", order_id="BILL-SP-0", amount=19000,
        payment_key="pk_sp0", live=True, strict=True, reserved_seq=1,
    )
    bs.apply_confirmed_payment("BILL-SP-0", seller_id=sid)
    for i in range(1, 35):
        oid = f"BILL-SP-{i}"
        bs.record_confirmed_payment(
            seller_id=sid, plan="pro", order_id=oid, amount=49000, payment_key=f"pk_sp{i}", live=True, strict=True
        )
        bs.apply_confirmed_payment(oid, seller_id=sid)
    assert "BILL-SP-0" not in store[bs._LEDGER_PREFIX + sid]["receipts"]
    rec = bs.record_confirmed_payment(
        seller_id=sid, plan="plus", order_id="BILL-SP-0", amount=19000,
        payment_key="pk_sp0", live=True, strict=True, reserved_seq=1,
    )
    assert rec["seq"] == 1 and rec["applied"] is True
    assert store[bs._LEDGER_PREFIX + sid]["unapplied"] == []
    assert bs.get_account(sid)["plan"] == "pro"


def test_pruned_old_receipt_replay_is_idempotent(billing_env):
    _client, bs, store = billing_env
    sid = "seller-prune-35"
    for i in range(35):
        oid = f"BILL-P-{i}"
        plan = "plus" if i % 2 == 0 else "pro"
        bs.record_confirmed_payment(
            seller_id=sid, plan=plan, order_id=oid, amount=(19000 if plan == "plus" else 49000),
            payment_key=f"pk_{i}", live=True, strict=True,
        )
        bs.apply_confirmed_payment(oid, seller_id=sid)
    assert "BILL-P-0" not in store[bs._LEDGER_PREFIX + sid]["receipts"]
    assert bs._CONFIRMED_PREFIX + "BILL-P-0" in store
    out = bs.apply_confirmed_payment("BILL-P-0", seller_id=sid)
    assert out["applied"] is True and out["superseded"] is True
    assert out["plan"] == "plus"  # latest receipt i=34 is even -> plus


def test_pg_tx_branch_commits_atomically_and_rolls_back_on_mid_tx_error(billing_env, monkeypatch):
    import contextlib
    from src.db import image_translate_queue_pg as st, pg

    _client, bs, store = billing_env
    sid = "seller-pg-tx"
    fail_key = {"target": ""}

    @contextlib.contextmanager
    def fake_tx():
        staged = copy.deepcopy(store)
        try:
            yield staged
        except Exception:
            raise
        else:
            store.clear()
            store.update(staged)

    def fake_update_in_tx(staged, key, fn):
        if fail_key["target"] and key == fail_key["target"]:
            raise RuntimeError("mid-tx boom")
        cur = copy.deepcopy(staged.get(key) or {})
        nxt = dict(fn(cur) or {})
        staged[key] = copy.deepcopy(nxt)
        return copy.deepcopy(nxt)

    monkeypatch.setattr(bs, "_real_pg_enabled", lambda: True)
    monkeypatch.setattr(pg, "tx", fake_tx)
    monkeypatch.setattr(st, "state_update_in_tx", fake_update_in_tx)

    bs.record_confirmed_payment(
        seller_id=sid, plan="plus", order_id="BILL-TX-1", amount=19000, payment_key="pk_tx1", live=True, strict=True
    )
    store[bs._ACCOUNT_PREFIX + sid] = {"plan": "free", "token_balance": 55, "last_seq": 0}
    fail_key["target"] = bs._CONFIRMED_PREFIX + "BILL-TX-1"
    with pytest.raises(bs.BillingCommitError):
        bs.apply_confirmed_payment("BILL-TX-1", seller_id=sid)
    # Full rollback: neither account nor ledger advanced.
    assert store[bs._ACCOUNT_PREFIX + sid] == {"plan": "free", "token_balance": 55, "last_seq": 0}
    assert store[bs._LEDGER_PREFIX + sid]["last_applied_seq"] == 0
    assert "BILL-TX-1" in store[bs._LEDGER_PREFIX + sid]["unapplied"]

    fail_key["target"] = ""
    out = bs.apply_confirmed_payment("BILL-TX-1", seller_id=sid)
    assert out["applied"] is True and out["superseded"] is False and out["plan"] == "plus"
    assert store[bs._ACCOUNT_PREFIX + sid] == {"plan": "plus", "token_balance": 55, "last_seq": 1}
    assert store[bs._LEDGER_PREFIX + sid]["last_applied_seq"] == 1
    assert store[bs._LEDGER_PREFIX + sid]["unapplied"] == []


def test_post_confirm_ledger_write_failure_recovers_via_lookup(billing_env, monkeypatch):
    from src.db import image_translate_queue_pg as st
    client, bs, store = billing_env
    sid = "seller-fault-ledger"
    with client.session_transaction() as s:
        s.update(user_id=sid, user_email="fl@example.com", user_role="seller")
    payload = client.post("/seller/billing/select", json={"plan": "plus"}).get_json()["checkout_payload"]
    oid = payload["order_id"]

    orig_update = st.state_update
    ledger_calls = {"n": 0}
    confirm_calls = {"n": 0}
    lookup_calls = {"n": 0}

    def fail_second_ledger_update(key, fn):
        if key == bs._LEDGER_PREFIX + sid:
            ledger_calls["n"] += 1
            # Call #1 is begin_confirm_payment (succeeds); Call #2 is record_confirmed_payment (fails).
            if ledger_calls["n"] == 2:
                raise RuntimeError("ledger write down")
        return orig_update(key, fn)

    def fake_confirm(**kw):
        confirm_calls["n"] += 1
        return {"ok": True, "status": "DONE", "order_id": kw["order_id"], "amount": kw["amount"], "sandbox": False, "terminal_failure": False}

    def fake_lookup(**kw):
        lookup_calls["n"] += 1
        return {"ok": True, "status": "DONE", "order_id": kw["order_id"], "amount": kw["expected_amount"], "payment_key": "pk_fl", "sandbox": False, "terminal_failure": False}

    monkeypatch.setattr(st, "state_update", fail_second_ledger_update)
    with patch("src.payments.toss.confirm_payment", side_effect=fake_confirm), patch("src.payments.toss.lookup_payment", side_effect=fake_lookup):
        r1 = client.get(f"/seller/billing/success?paymentKey=pk_fl&orderId={oid}&amount=19000")
        assert r1.status_code == 302
        assert oid in store[bs._LEDGER_PREFIX + sid]["confirming"]
        assert bs.get_pending_payment(oid, seller_id=sid) is not None
        assert bs.get_account(sid)["plan"] == "free"

        # Restore ledger write and visit /seller/billing — reconciles via lookup without double confirm.
        monkeypatch.setattr(st, "state_update", orig_update)
        bs.clear_memory()
        html = client.get("/seller/billing").get_data(as_text=True)
    assert "Plus 요금제 결제가 완료되었습니다." in html
    assert confirm_calls["n"] == 1
    assert lookup_calls["n"] == 1
    assert bs.get_account(sid)["plan"] == "plus"
    assert store[bs._LEDGER_PREFIX + sid]["confirming"] == {}
    assert store[bs._LEDGER_PREFIX + sid]["unapplied"] == []


def test_post_confirm_account_write_failure_recovers_without_lookup(billing_env, monkeypatch):
    from src.db import image_translate_queue_pg as st
    client, bs, store = billing_env
    sid = "seller-fault-acc"
    with client.session_transaction() as s:
        s.update(user_id=sid, user_email="fa@example.com", user_role="seller")
    payload = client.post("/seller/billing/select", json={"plan": "plus"}).get_json()["checkout_payload"]
    oid = payload["order_id"]

    orig_update = st.state_update
    acc_fail = {"on": True}
    confirm_calls = {"n": 0}
    lookup_calls = {"n": 0}

    def maybe_fail_account(key, fn):
        if acc_fail["on"] and key == bs._ACCOUNT_PREFIX + sid:
            raise RuntimeError("account write down")
        return orig_update(key, fn)

    def fake_confirm(**kw):
        confirm_calls["n"] += 1
        return {"ok": True, "status": "DONE", "order_id": kw["order_id"], "amount": kw["amount"], "sandbox": False, "terminal_failure": False}

    def fake_lookup(**kw):
        lookup_calls["n"] += 1
        return {"ok": False}

    monkeypatch.setattr(st, "state_update", maybe_fail_account)
    with patch("src.payments.toss.confirm_payment", side_effect=fake_confirm), patch("src.payments.toss.lookup_payment", side_effect=fake_lookup):
        r1 = client.get(f"/seller/billing/success?paymentKey=pk_fa&orderId={oid}&amount=19000")
        assert r1.status_code == 302
        assert oid in store[bs._LEDGER_PREFIX + sid]["unapplied"]
        assert bs.get_account(sid)["plan"] == "free"

        acc_fail["on"] = False
        bs.clear_memory()
        html = client.get("/seller/billing").get_data(as_text=True)
    assert "Plus 요금제 결제가 완료되었습니다." in html
    assert confirm_calls["n"] == 1
    assert lookup_calls["n"] == 0
    assert bs.get_account(sid)["plan"] == "plus"
    assert store[bs._LEDGER_PREFIX + sid]["unapplied"] == []


@pytest.mark.parametrize("bad_result", [
    {"ok": True, "status": "DONE", "sandbox": True, "order_id": "REPLACE", "amount": 19000},
    {"ok": True, "status": "DONE", "order_id": "BILL-WRONG", "amount": 19000},
    {"ok": True, "status": "DONE", "order_id": "REPLACE", "amount": 1000},
])
def test_billing_success_blocks_sandbox_and_mismatched_confirm(billing_env, bad_result):
    client, bs, _ = billing_env
    with client.session_transaction() as s:
        s.update(user_id="seller-chk", user_email="chk@example.com", user_role="seller")
    payload = client.post("/seller/billing/select", json={"plan": "plus"}).get_json()["checkout_payload"]
    res = dict(bad_result)
    if res.get("order_id") == "REPLACE":
        res["order_id"] = payload["order_id"]
    with patch("src.payments.toss.confirm_payment", return_value=res):
        r = client.get(f"/seller/billing/success?paymentKey=pk_x&orderId={payload['order_id']}&amount=19000")
    assert r.status_code == 302
    assert bs.get_account("seller-chk")["plan"] == "free"


@pytest.mark.parametrize("recover_via", ["success_refresh", "billing_page"])
def test_billing_recovers_after_commit_error_without_double_confirm(billing_env, monkeypatch, recover_via):
    from src.seller_console import usage_meter as um
    client, bs, _ = billing_env
    sid = "seller-rec-" + recover_via
    with client.session_transaction() as s:
        s.update(user_id=sid, user_email=f"{sid}@example.com", user_role="seller")
    payload = client.post("/seller/billing/select", json={"plan": "plus"}).get_json()["checkout_payload"]
    orig_set_plan = bs.set_plan
    calls = {"confirm": 0, "set": 0}

    def fake_confirm(**kw):
        calls["confirm"] += 1
        return {"ok": True, "status": "DONE", "order_id": kw["order_id"], "amount": kw["amount"], "sandbox": False}

    def flaky_set_plan(seller_id, plan):
        calls["set"] += 1
        if calls["set"] == 1:
            raise bs.BillingCommitError("sheet unavailable")
        return orig_set_plan(seller_id, plan)

    monkeypatch.setattr(bs, "set_plan", flaky_set_plan)
    with patch("src.payments.toss.confirm_payment", side_effect=fake_confirm):
        url = f"/seller/billing/success?paymentKey=pk_rec&orderId={payload['order_id']}&amount=19000"
        first = client.get(url)
        assert first.status_code == 302
        assert bs.get_account(sid)["plan"] == "free"
        # Simulate another worker handling the refresh/visit.
        bs._pending_payments.clear()
        bs._confirmed_payments.clear()
        bs._unapplied_by_seller.clear()
        second = client.get(url if recover_via == "success_refresh" else "/seller/billing")
        assert second.status_code in (200, 302)
    assert calls["confirm"] == 1
    assert bs.get_account(sid)["plan"] == "plus"
    assert um.limit_for(sid, "collect") == 500


# ── 좁은 부분 1-B: 0쿼터 택배사 공식 실시간 조회 링크 ──────────────────────────────────────────

def test_courier_tracking_url_and_shipping_page(monkeypatch):
    from src.order_webhook import app
    from src.seller_console.orders import accounts, sheets_adapter
    from src.seller_console.orders.courier_shape import tracking_url

    assert "cjlogistics.com" in tracking_url("CJGLS", "0123-4567-8901")
    assert "epost.go.kr" in tracking_url("우체국택배", "6900004147609")
    assert "RetrieveEmsRigiTraceList" in tracking_url("", "EA123456789KR")
    assert "ups.com" in tracking_url("", "1Z602A6E0326718825")
    from src.seller_console.orders.coupang_courier_codes import INACTIVE
    assert tracking_url("DIRECT", "202012250930") == ""
    assert tracking_url("KOREX", "680405450931") == ""
    assert tracking_url("KOREX", "EA123456789KR") == ""     # retired code must not fall back to EMS
    for inactive_code in INACTIVE:
        assert tracking_url(inactive_code, "SF123456789012") == ""
        assert tracking_url(inactive_code, "012345678901") == ""
    assert "sf-international.com" in tracking_url("", "SF123456789012")
    assert tracking_url("", "680405450931") == ""          # ambiguous 12-digit numeric
    assert tracking_url("큐익스프레스", "QSP12345678") == ""
    assert tracking_url("", "QXP123456A") == ""            # alphanumeric Qxpress suffix

    db = sheets_adapter._InMemoryOrders()
    db.rows.extend([
        dict(order_id="SH-1", marketplace="coupang", status="shipped", courier="CJGLS", tracking_no="012345678901",
             placed_at="2026-12-30T10:00:00", total_krw="30000", items_json=json.dumps([{"title": "가방"}])),
        dict(order_id="SH-2", marketplace="smartstore", status="shipped", courier="DIRECT", tracking_no="20261230001",
             placed_at="2026-12-30T10:05:00", total_krw="30000", items_json=json.dumps([{"title": "의자"}])),
    ])
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    monkeypatch.setattr(sheets_adapter, "_order_backend", lambda: db)
    monkeypatch.setattr(accounts, "linked", lambda m: [])
    html = app.test_client().get("/seller/shipping/tracking").get_data(as_text=True)
    assert 'data-role="carrier-track-link"' in html
    assert "https://www.cjlogistics.com/ko/tool/parcel/tracking?gnbInvcNo=012345678901" in html
    assert "20261230001" in html and "20261230001</a>" not in html
    assert html.count('data-role="carrier-track-link"') == 1


# ── 좁은 부분 2: 네이버 스마트스토어 카테고리 동의어 매칭 ─────────────────────────────────────────

def test_naver_category_synonyms_and_literal_priority():
    from src.uploaders import naver_categories as NC

    assert NC.score_path("패션의류>여성의류>티셔츠>반팔티셔츠", "패션의류>여성의류>티셔츠>반소매티셔츠", "반팔티셔츠") > 0.85
    assert NC.score_path("패션의류>남성의류>티셔츠>긴팔티셔츠", "패션의류>남성의류>티셔츠>긴소매티셔츠", "긴팔티셔츠") > 0.85
    assert NC.score_path("패션의류>여성의류>티셔츠>나시", "패션의류>여성의류>티셔츠>민소매티셔츠", "여성 나시") >= 0.7
    assert NC.score_path("가전/디지털>휴대폰액세서리>핸드폰케이스", "디지털/가전>휴대폰액세서리>휴대폰케이스", "핸드폰케이스") > 0.85
    assert NC.score_path("가전/디지털>음향기기>무선이어폰", "디지털/가전>음향가전>블루투스이어폰", "무선이어폰") >= 0.7
    assert NC.score_path("패션잡화>소품>키홀더", "패션잡화>패션소품>키링", "키홀더") > 0.85

    exact = NC._tok_match("반소매티셔츠", ["반소매티셔츠"])
    syn = NC._tok_match("반팔티셔츠", ["반소매티셔츠"])
    assert exact == 1.0 and syn == 0.88 and exact > syn

    fake_tree = {
        "fetched_at": 9999999999,
        "leaves": {
            "500001": "패션잡화>패션소품>키링",
            "500002": "패션잡화>패션소품>키홀더",
            "500003": "패션잡화>남성가방>백팩",
            "500004": "패션잡화>가방>배낭",
        },
        "parents": [],
    }
    with patch.object(NC, "tree", return_value=fake_tree):
        ranked = NC.rank("패션잡화>키링", "키홀더")
        assert ranked[0]["name"] == "패션잡화>패션소품>키링"
        assert ranked[0]["score"] > ranked[1]["score"]
        ranked_bp = NC.rank("패션잡화>가방>백팩", "배낭")
        assert ranked_bp[0]["name"] == "패션잡화>남성가방>백팩"

    fake_tree_wbp = {
        "fetched_at": 9999999999,
        "leaves": {
            "500005": "패션잡화>여성>백팩",
            "500006": "패션잡화>가방>여성 백팩",
            "500007": "패션잡화>가방>여성백팩",
            "500008": "패션잡화>가방>백팩",
        },
        "parents": [],
    }
    with patch.object(NC, "tree", return_value=fake_tree_wbp):
        ranked_wbp = NC.rank("패션잡화>여성 백팩", "여성 백팩")
        assert ranked_wbp[0]["name"] == "패션잡화>가방>여성 백팩"
        # Full normalized leaf match ranks ahead of higher-scoring subset match even below auto_min().
        ranked_low = NC.rank("패션잡화>가방>여성가방>캐주얼가방>여성 백팩", "")
        assert ranked_low[0]["name"] in ("패션잡화>가방>여성 백팩", "패션잡화>가방>여성백팩")

    # Ranking must stay identical regardless of auto_min() threshold (0.55 vs 0.99).
    rank_tree = {
        "fetched_at": 9999999999,
        "leaves": {
            "600001": "패션잡화>가방>백팩",
            "600002": "패션잡화>가방>여성 배낭",
        },
        "parents": [],
    }
    with patch.object(NC, "tree", return_value=rank_tree):
        with patch.object(NC, "auto_min", return_value=0.55):
            r_55 = NC.rank("패션잡화>가방>여성 백팩", "")
        with patch.object(NC, "auto_min", return_value=0.99):
            r_99 = NC.rank("패션잡화>가방>여성 백팩", "")
    assert r_55 == r_99

    # Auto-assign must compare top[0] against the HIGHEST competing score (not just top[1] after leaf-first sorting).
    gap_cands = [
        {"id": "1", "name": "패션잡화>가방>여성 백팩", "score": 0.9756},
        {"id": "2", "name": "패션잡화>가방>여성가방>백팩", "score": 0.7250},
        {"id": "3", "name": "패션잡화>가방>여성 배낭", "score": 0.9240},
    ]
    fake_gap_tree = {
        "fetched_at": 9999999999,
        "leaves": {c["id"]: c["name"] for c in gap_cands},
        "parents": [],
    }
    with patch.object(NC, "tree", return_value=fake_gap_tree), patch.object(
        NC, "coupang_guess", return_value={"id": "99", "name": "여성 백팩", "path": "패션잡화>가방>여성 백팩", "why": ""}
    ), patch.object(NC, "rank", return_value=gap_cands), patch.object(NC, "fixed_for", return_value=None):
        s_out = NC.compute_suggestion({"title": "여성 백팩"}, remember=False)
    assert s_out["id"] == "" and len(s_out["candidates"]) == 3


# ── 관문 3: 크롬 웹스토어 업로드용 확장 ZIP 무결성 ────────────────────────────────────────────

def test_chrome_extension_store_zip_packages_manifest_assets(tmp_path):
    from src.build_extension import build_zip_bytes

    data, filename, info = build_zip_bytes()
    out = tmp_path / filename
    out.write_bytes(data)
    assert out.exists() and out.stat().st_size > 10000
    assert info["version"] == "1.5.168"
    with zipfile.ZipFile(out) as zf:
        names = set(zf.namelist())
        mani = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert mani["version"] == "1.5.168"
        for cs in mani.get("content_scripts", []):
            for js in cs.get("js", []):
                assert js in names, js
        sw = (mani.get("background") or {}).get("service_worker")
        if sw:
            assert sw in names, sw
        for icon in (mani.get("icons") or {}).values():
            assert icon in names, icon
        assert "build-info.json" in names
        assert zf.testzip() is None

    # Checked-in release ZIP must match freshly built files byte-for-byte (excluding build-info.json).
    checked_in = Path(__file__).resolve().parents[1] / "docs" / "extension" / filename
    assert checked_in.exists()
    with zipfile.ZipFile(checked_in) as z_old, zipfile.ZipFile(out) as z_new:
        assert z_old.testzip() is None
        old_names = {n for n in z_old.namelist() if n != "build-info.json"}
        new_names = {n for n in z_new.namelist() if n != "build-info.json"}
        assert old_names == new_names
        for name in sorted(new_names):
            assert z_old.read(name) == z_new.read(name), name
            assert z_old.getinfo(name).date_time == (2026, 1, 1, 0, 0, 0)
            assert z_old.getinfo(name).external_attr == (0o100644 << 16)
            if not name.startswith("icons/"):
                assert b"\r\n" not in z_old.read(name), f"CRLF in {name}"

    with patch.dict("os.environ", {"KGP_BUILD_COMMIT": "deadbeef", "KGP_BUILD_BRANCH": "main", "KGP_BUILD_TIME": "2026-01-01T00:00:00Z"}):
        b1, _, _ = build_zip_bytes()
        b2, _, _ = build_zip_bytes()
    assert b1 == b2

    # 저장소에 올린 스토어 ZIP은 같은 각인 값으로 다시 만들면 **ZIP 전체가 바이트 그대로** 같아야 한다
    # (build-info.json·중앙 디렉터리 헤더 포함). 커밋 뒤나 CI처럼 HEAD가 달라도 저장된 각인을 그대로 넘겨 재현한다.
    with zipfile.ZipFile(checked_in) as z_old:
        saved_info = json.loads(z_old.read("build-info.json").decode("utf-8"))
    assert saved_info["version"] == "1.5.168"
    assert saved_info["built_at"] == "2026-01-01T00:00:00Z"
    env = {
        "KGP_BUILD_COMMIT": saved_info["commit"],
        "KGP_BUILD_BRANCH": saved_info["branch"],
        "KGP_BUILD_TIME": saved_info["built_at"],
        "KGP_BUILD_SOURCE": saved_info["source"],
    }
    with patch.dict("os.environ", env):
        rebuilt_bytes, _, rebuilt_info = build_zip_bytes()
    assert rebuilt_info == saved_info
    assert checked_in.read_bytes() == rebuilt_bytes


def test_build_source_override_accepts_only_known_values():
    from src.build_extension import build_info

    root = Path(__file__).resolve().parents[1]
    with patch.dict("os.environ", {"KGP_BUILD_COMMIT": "abc1234", "KGP_BUILD_SOURCE": "git"}):
        assert build_info(root, "1")["source"] == "git"
    with patch.dict("os.environ", {"KGP_BUILD_COMMIT": "abc1234", "KGP_BUILD_SOURCE": "made-up"}):
        assert build_info(root, "1")["source"] in ("env", "ci")


# ── 좁은 부분 1-A: 배대지 엑셀 스마트 붙여넣기 & 번호 정규화 (Playwright) ───────────────────────

def test_baedaeji_excel_paste_and_tracking_normalization(monkeypatch):
    pw = pytest.importorskip("playwright.sync_api")
    from src.order_webhook import app
    from src.seller_console import net_profit
    from src.seller_console.orders import accounts, sheets_adapter

    db = sheets_adapter._InMemoryOrders()
    for oid, market, name in (("00", "coupang", "고가네"), ("02", "smartstore", "셰고가"), ("03", "smartstore", "고코스모스")):
        db.rows.append(dict(
            order_id=oid, marketplace=market, status="preparing",
            placed_at="2026-12-30T10:00:00", total_krw="30000",
            items_json=json.dumps([{"title": "가방", "order_account": "private-" + name}]),
        ))
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    monkeypatch.setattr(sheets_adapter, "_order_backend", lambda: db)
    monkeypatch.setattr(net_profit, "_default_find", lambda: lambda m, i: {})
    monkeypatch.setattr(accounts, "linked", lambda m: [(n, f"private-{n}", None) for n in accounts.LABELS[m]])

    html = app.test_client().get("/seller/orders").get_data(as_text=True)
    import re
    html = re.sub(r"<script(?![^>]*application/json).*?</script>", "", html, flags=re.S)

    hits = list(Path("/opt/pw-browsers").glob("chromium-*/chrome-linux*/chrome"))
    opts = {"executable_path": str(hits[0])} if hits else {}
    if Path("C:/Program Files/Google/Chrome/Application/chrome.exe").exists():
        opts = {"channel": "chrome"}

    with pw.sync_playwright() as api:
        with api.chromium.launch(**opts) as browser:
            page = browser.new_page()
            page.route("**/*", lambda r: r.abort())
            page.set_content(html)
            page.add_style_tag(path="src/static/vendor/bootstrap-5.3.3/bootstrap.min.css")
            page.add_script_tag(path="src/static/vendor/bootstrap-5.3.3/bootstrap.bundle.min.js")
            page.add_script_tag(path="src/seller_console/static/orders.js")

            for oid in ("00", "02", "03"):
                page.locator(f'.order-row-chk[data-order-id="{oid}"]').check()
            page.evaluate("openBulkTrackingModal()")
            page.wait_for_selector("#bulkTrackingModal.show")
            page.evaluate("""() => {
                window.previews = [];
                window.fetch = async (url, init) => {
                    const body = JSON.parse(init.body);
                    previews.push(body.items);
                    return Response.json({ok: true, items: body.items.map(i => ({...i, store: "가게", courier: "CJGLS", preview_token: "tok"}))});
                };
            }""")
            baedaeji = "\n".join([
                "묶음번호\t마켓주문번호\t수취인\t해외운송장번호\t택배사\t국내운송장번호",
                'B-1\t00\t홍길동\tYT999999\tCJ대한통운\t="012345678901"',
                "B-2\t02\t김철수\t1Z999\t한진택배\t'0098765432",
                "B-3\t03\t이영희\tSF888\tCJGLS\t1234-5678-9012",
            ])
            page.locator("#btm-paste").fill(baedaeji)
            page.evaluate("() => saveBulkTracking()")
            page.wait_for_selector("#bulkTrackingPreview div")
            assert page.evaluate("previews[0]") == [
                {"order_id": "00", "marketplace": "coupang", "courier": "CJ대한통운", "tracking_no": "012345678901"},
                {"order_id": "02", "marketplace": "smartstore", "courier": "한진택배", "tracking_no": "0098765432"},
                {"order_id": "03", "marketplace": "smartstore", "courier": "CJGLS", "tracking_no": "123456789012"},
            ]

            # 2-column paste requires common courier.
            page.locator("#btm-courier").fill("")
            page.locator("#btm-paste").fill("00\t012345678901\n02\t0098765432\n03\t123456789012")
            page.evaluate("() => saveBulkTracking()")
            assert "공통 택배사" in page.locator("#bulkTrackingModalFeedback").inner_text()
            page.locator("#btm-courier").fill("CJ대한통운")
            page.evaluate("() => saveBulkTracking()")
            assert len(page.evaluate("previews")) == 2 and page.evaluate("previews[1][0].courier") == "CJ대한통운"

            # Foreign-only header, duplicate header, and scientific notation must be rejected.
            page.locator("#btm-paste").fill("마켓주문번호\t해외운송장번호\n00\tYT9999")
            page.evaluate("() => saveBulkTracking()")
            assert "해외 송장이 아닌 국내 운송장" in page.locator("#bulkTrackingModalFeedback").inner_text()

            page.locator("#btm-paste").fill("주문번호\t국내운송장번호\t송장번호\n00\t1234\t5678")
            page.evaluate("() => saveBulkTracking()")
            assert "여러 개예요" in page.locator("#bulkTrackingModalFeedback").inner_text()

            page.locator("#btm-paste").fill("00,CJGLS,1.23E+11\n02,HANJIN,0098765432\n03,CJGLS,123456789012")
            page.evaluate("() => saveBulkTracking()")
            assert "지수(1.2E+11)" in page.locator("#bulkTrackingModalFeedback").inner_text()
            assert len(page.evaluate("previews")) == 2

            # Comma-separated Excel formula ="..." must unwrap cleanly (no leading =) and still catch scientific notation.
            page.locator("#btm-paste").fill('00,CJGLS,="012345678901"\n02,HANJIN,0098765432\n03,CJGLS,123456789012')
            page.evaluate("() => saveBulkTracking()")
            page.wait_for_selector("#bulkTrackingPreview div")
            assert page.evaluate("previews.at(-1)[0].tracking_no") == "012345678901"

            page.locator("#btm-paste").fill('00,CJGLS,="1.23E+11"\n02,HANJIN,0098765432\n03,CJGLS,123456789012')
            page.evaluate("() => saveBulkTracking()")
            assert "지수(1.2E+11)" in page.locator("#bulkTrackingModalFeedback").inner_text()
            assert len(page.evaluate("previews")) == 3

            for bad_sci in ("1.E+11", ".12E+12"):
                page.locator("#btm-paste").fill(f"00,CJGLS,{bad_sci}\n02,HANJIN,0098765432\n03,CJGLS,123456789012")
                page.evaluate("() => saveBulkTracking()")
                assert "지수(1.2E+11)" in page.locator("#bulkTrackingModalFeedback").inner_text()
                assert len(page.evaluate("previews")) == 3

            for bad_formula in ("=1-2", "=SUM(A1)", "-1-2", "-A1", "1E--11", "1234-"):
                page.locator("#btm-paste").fill(f"00,CJGLS,{bad_formula}\n02,HANJIN,0098765432\n03,CJGLS,123456789012")
                page.evaluate("() => saveBulkTracking()")
                assert "형식을 확인" in page.locator("#bulkTrackingModalFeedback").inner_text()
                assert len(page.evaluate("previews")) == 3

            page.locator("#btm-paste").fill("00,CJGLS,1234 - 5678\n02,HANJIN,0098765432\n03,CJGLS,123456789012")
            page.evaluate("() => saveBulkTracking()")
            page.wait_for_selector("#bulkTrackingPreview div")
            assert page.evaluate("previews.at(-1)[0].tracking_no") == "12345678"
            assert len(page.evaluate("previews")) == 4

            # Header starting with 주문번호 but missing tracking column must fail instead of guessing phone column.
            page.locator("#btm-paste").fill("주문번호\t택배사\t수취인연락처\n00\tCJ대한통운\t01012345678")
            page.evaluate("() => saveBulkTracking()")
            assert "주문번호와 운송장 번호 열을 모두 확인" in page.locator("#bulkTrackingModalFeedback").inner_text()
            assert len(page.evaluate("previews")) == 4

            # RFC-4180 CSV-escaped Excel text wrapper must unwrap cleanly and still catch scientific notation.
            page.locator("#btm-paste").fill('00,CJGLS,"=""012345678901"""\n02,HANJIN,0098765432\n03,CJGLS,123456789012')
            page.evaluate("() => saveBulkTracking()")
            page.wait_for_selector("#bulkTrackingPreview div")
            assert page.evaluate("previews.at(-1)[0].tracking_no") == "012345678901"

            page.locator("#btm-paste").fill('00,CJGLS,"=""1.23E+11"""\n02,HANJIN,0098765432\n03,CJGLS,123456789012')
            page.evaluate("() => saveBulkTracking()")
            assert "지수(1.2E+11)" in page.locator("#bulkTrackingModalFeedback").inner_text()
            assert len(page.evaluate("previews")) == 5

            # Header/row column count mismatch must fail instead of shifting phone number into tracking column.
            page.locator("#btm-paste").fill("주문번호,택배사,운송장번호,수취인연락처\n00,CJGLS,01012345678")
            page.evaluate("() => saveBulkTracking()")
            assert "열 개수가 머리글" in page.locator("#bulkTrackingModalFeedback").inner_text()
            assert len(page.evaluate("previews")) == 5

            # RFC-4180 multiline quoted memo field must parse cleanly; unclosed quote must be rejected.
            multiline_csv = (
                "주문번호,택배사,운송장번호,메모\r\n"
                '00,CJGLS,012345678901,"floor 2\r\nunit 1"\r\n'
                '02,HANJIN,0098765432,"leave at door"\r\n'
                '03,CJGLS,123456789012,"ok"'
            )
            page.locator("#btm-paste").fill(multiline_csv)
            page.evaluate("() => saveBulkTracking()")
            page.wait_for_selector("#bulkTrackingPreview div")
            assert len(page.evaluate("previews")) == 6
            assert page.evaluate("previews.at(-1)[0].tracking_no") == "012345678901"

            page.locator("#btm-paste").fill('00,CJGLS,012345678901,"unclosed memo')
            page.evaluate("() => saveBulkTracking()")
            assert "따옴표 형식" in page.locator("#bulkTrackingModalFeedback").inner_text()
            assert len(page.evaluate("previews")) == 6

            # Headerless paste must keep row 1's column count so a missing courier cannot shift phone into tracking.
            page.locator("#btm-courier").fill("CJ대한통운")
            page.locator("#btm-paste").fill("00,CJGLS,680405450931\n02,010123456789\n03,CJGLS,123456789012")
            page.evaluate("() => saveBulkTracking()")
            assert "열 개수가 첫 행(3열)과 달라요" in page.locator("#bulkTrackingModalFeedback").inner_text()
            assert len(page.evaluate("previews")) == 6

            # Delimiter-only blank rows (,,, / ,,) must NOT be silently dropped before column count validation.
            page.locator("#btm-paste").fill("00,CJGLS,012345678901\n02,HANJIN,0098765432\n03,CJGLS,123456789012\n,,,")
            page.evaluate("() => saveBulkTracking()")
            assert "열 개수가 첫 행(3열)과 달라요" in page.locator("#bulkTrackingModalFeedback").inner_text()
            assert len(page.evaluate("previews")) == 6

            page.locator("#btm-paste").fill("주문번호,택배사,운송장번호\n00,CJGLS,012345678901\n,,,\n02,HANJIN,0098765432\n03,CJGLS,123456789012")
            page.evaluate("() => saveBulkTracking()")
            assert "열 개수가 머리글(3열)과 달라요" in page.locator("#bulkTrackingModalFeedback").inner_text()
            assert len(page.evaluate("previews")) == 6

            # Single PC tracking modal rejects scientific notation before locking trackingLocks.
            page.evaluate("bootstrap.Modal.getInstance(document.querySelector('#bulkTrackingModal')).hide()")
            page.evaluate("openTrackingModal('coupang', '00')")
            page.locator("#tm-courier").fill("CJGLS")
            page.locator("#tm-tracking-no").fill("1.23E+11")
            page.evaluate("() => saveTracking()")
            assert "지수(1.2E+11)" in page.locator("#trackingModalFeedback").inner_text()
            assert page.evaluate("trackingLocks.size") == 0

            # Mobile 390x844 #mobileTracking rejects scientific notation without fetching or locking buttons.
            mobile_html = app.test_client().get("/seller/m?tab=orders").get_data(as_text=True)
            mobile_html = re.sub(r"<script(?![^>]*application/json).*?</script>", "", mobile_html, flags=re.S)
            mpage = browser.new_page(viewport={"width": 390, "height": 844})
            mpage.route("**/*", lambda r: r.abort())
            mpage.set_content(mobile_html)
            mpage.add_style_tag(path="src/static/vendor/bootstrap-5.3.3/bootstrap.min.css")
            mpage.add_script_tag(path="src/static/vendor/bootstrap-5.3.3/bootstrap.bundle.min.js")
            mpage.add_script_tag(path="src/seller_console/static/orders.js")
            mpage.evaluate("() => { window.mCalls = 0; window.fetch = async () => { window.mCalls++; throw new Error('unexpected'); }; }")
            m_btn = mpage.locator("[data-mobile-track]").first
            m_btn.click()
            sheet = mpage.locator("#mobileTracking")
            sheet.wait_for(state="visible")
            first_courier = sheet.locator("select option:not([disabled]):not([value=''])").first.get_attribute("value")
            sheet.locator("select").select_option(first_courier)
            for bad_no in ("1.23E+11", '="1.23E+11"', "1.E+11", ".12E+12"):
                sheet.locator("input[name='tracking_no']").fill(bad_no)
                sheet.locator("button[type='submit']").click()
                assert "지수(1.2E+11)" in sheet.locator("[role='status']").inner_text()
                assert sheet.locator("input[name='tracking_no']").is_enabled()
                assert sheet.locator("button[type='submit']").is_enabled()
            for bad_formula in ("=1-2", "=SUM(A1)", "-1-2", "-A1", "1E--11", "1234-"):
                sheet.locator("input[name='tracking_no']").fill(bad_formula)
                sheet.locator("button[type='submit']").click()
                assert "형식을 확인" in sheet.locator("[role='status']").inner_text()
                assert sheet.locator("input[name='tracking_no']").is_enabled()
                assert sheet.locator("button[type='submit']").is_enabled()
            assert mpage.evaluate("window.mCalls") == 0
            assert m_btn.is_enabled()
            mpage.close()


# ── 10차 교차 검수 회귀: 수동 Free 전환 fail-closed · 테스트 결제 영속·종결 보존 · 자동 복구 범위 · 기준선 Free 안내 ──

class _Round10WS:
    header = ["seller_id", "plan", "token_balance"]

    def __init__(self, sid, plan, tokens="0"):
        self.rows = [[sid, plan, tokens]]
        self.writes: list = []

    def row_values(self, idx):
        return list(self.header) if idx == 1 else []

    def get_all_records(self):
        return [dict(zip(self.header, r)) for r in self.rows]

    def get_all_values(self):
        return [list(self.header)] + [list(r) for r in self.rows]

    def update_cell(self, r, c, val):
        self.writes.append(val)
        self.rows[r - 2][c - 1] = val


def test_manual_free_in_live_mode_without_pg_never_touches_sheets(billing_env, monkeypatch):
    from src.db import image_translate_queue_pg as st
    _client, bs, store = billing_env
    sid = "seller-r10-live-nopg"
    ws = _Round10WS(sid, "pro", "7")
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-r10", raising=False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)

    # 이 작업자에서 PG가 안 보임(pg_enabled False) + 실결제 키 + 배포 환경 → Sheets를 건드리기 전에 멈춘다.
    monkeypatch.setattr(bs, "_durable_state_required", lambda: False)
    monkeypatch.setattr(bs, "_is_testing_env", lambda: False)
    with pytest.raises(bs.BillingCommitError):
        bs.set_plan(sid, "free")
    assert ws.rows == [[sid, "pro", "7"]] and ws.writes == []

    # 테스트 실행 중이라도 장부 조회가 실패하면(live 키) Sheets를 바꾸지 않는다.
    monkeypatch.setattr(bs, "_is_testing_env", lambda: True)

    def _boom(key):
        if key.startswith(bs._LEDGER_PREFIX):
            raise RuntimeError("ledger read blip")
        return store.get(key)

    monkeypatch.setattr(st, "state_get_fresh", _boom)
    with pytest.raises(bs.BillingCommitError):
        bs.set_plan(sid, "free")
    assert ws.rows == [[sid, "pro", "7"]] and ws.writes == []


def test_test_key_checkout_requires_durable_state_outside_tests(billing_env, monkeypatch):
    _client, bs, _store = billing_env
    monkeypatch.setenv("TOSS_CLIENT_KEY", "test_ck_r10")
    monkeypatch.setenv("TOSS_SECRET_KEY", "test_sk_r10")
    monkeypatch.setattr(bs, "_durable_state_required", lambda: False)
    monkeypatch.setattr(bs, "_is_testing_env", lambda: False)
    assert bs._test_persistence_required() is True
    with pytest.raises(bs.BillingCommitError):
        bs.create_pending_payment(seller_id="seller-r10-t", plan="plus", order_id="BILL-R10-T", amount=19000)
    assert "BILL-R10-T" not in bs._pending_payments


def test_test_payment_terminated_mid_confirm_is_not_resurrected_as_done(billing_env, monkeypatch):
    from urllib.parse import unquote_plus
    client, bs, store = billing_env
    sid = "seller-r10-term"
    with client.session_transaction() as s:
        s.update(user_id=sid, user_email="r10t@example.com", user_role="seller")
    monkeypatch.setenv("TOSS_CLIENT_KEY", "test_ck_r10")
    monkeypatch.setenv("TOSS_SECRET_KEY", "test_sk_r10")
    oid = client.post("/seller/billing/select", json={"plan": "plus"}).get_json()["checkout_payload"]["order_id"]

    def _confirm_then_cancelled_elsewhere(**_kw):
        # /confirm 응답을 기다리는 사이 다른 요청(취소 콜백)이 주문을 종결했다.
        bs.mark_payment_terminated(seller_id=sid, order_id=oid, status="CANCELED")
        return {"ok": True, "status": "DONE", "order_id": oid, "amount": 19000, "payment_key": "pk_r10", "sandbox": False}

    with patch("src.payments.toss.confirm_payment", side_effect=_confirm_then_cancelled_elsewhere):
        r = client.get(f"/seller/billing/success?paymentKey=pk_r10&orderId={oid}&amount=19000")
    assert r.status_code == 302
    assert "테스트 결제가 승인됐어요" not in unquote_plus(r.headers["Location"])
    tc = store.get(bs._TEST_CLAIMED_PREFIX + oid) or {}
    assert tc.get("done") is not True and tc.get("terminated") is True
    with client.session_transaction() as s:
        assert s.get("_billing_flash_error") == "결제 상태를 완료로 확인하지 못했어요."

    # 종결 기록이 없는 정상 완료는 셀러·금액·결제키를 채워 남긴다.
    bs.finish_test_confirm_payment(
        seller_id=sid, order_id="BILL-R10-FRESH", completed=True, amount=19000, payment_key="pk_fresh", plan="plus",
    )
    fresh = store[bs._TEST_CLAIMED_PREFIX + "BILL-R10-FRESH"]
    assert fresh["seller_id"] == sid and fresh["amount"] == 19000 and fresh["payment_key"] == "pk_fresh"
    assert fresh["done"] is True and fresh["live"] is False and fresh["deleted"] is False


def test_test_keys_billing_page_recovery_never_downgrades_sheet(billing_env, monkeypatch):
    client, bs, store = billing_env
    sid = "seller-r10-testkeys"
    with client.session_transaction() as s:
        s.update(user_id=sid, user_email="r10k@example.com", user_role="seller")
    ws = _Round10WS(sid, "pro", "3")
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-r10k", raising=False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)
    monkeypatch.setenv("TOSS_CLIENT_KEY", "test_ck_r10")
    monkeypatch.setenv("TOSS_SECRET_KEY", "test_sk_r10")

    # 1) 테스트 키 결제 + 취소 종결 리다이렉트를 따라가도(follow_redirects) 기존 Pro 시트를 건드리지 않는다.
    oid = client.post("/seller/billing/select", json={"plan": "plus"}).get_json()["checkout_payload"]["order_id"]
    with patch("src.payments.toss.confirm_payment", return_value={
        "ok": False, "status": "CANCELED", "terminal_failure": True, "sandbox": False,
    }):
        r_cancel = client.get(
            f"/seller/billing/success?paymentKey=pk_r10k&orderId={oid}&amount=19000",
            follow_redirects=True,
        )
    assert r_cancel.status_code == 200
    assert "결제 상태를 완료로 확인하지 못했어요." in r_cancel.get_data(as_text=True)
    assert ws.rows == [[sid, "pro", "3"]] and ws.writes == []
    assert bs.has_pending_recovery(sid) is False

    # 2) 원장 기준선(Free)과 시트(Pro)가 어긋난 상태라도 비실결제 키(test_/미설정/혼합)에서는 자동 복구가 시트를 덮지 않는다.
    #    has_pending_recovery는 여전히 True로 남아 실결제 지연 안내가 성급히 사라지지 않게 한다.
    store[bs._LEDGER_PREFIX + sid] = {
        "next_seq": 1, "last_applied_seq": 0, "last_applied_plan": "",
        "baseline_plan": "free", "unapplied": [], "receipts": {}, "confirming": {},
        "terminated": {"BILL-R10-K": {"seller_id": sid, "order_id": "BILL-R10-K", "status": "CANCELED",
                                      "terminated_at": "2026-12-30T00:00:00+00:00"}},
    }
    for ck, sk in (("test_ck_r10", "test_sk_r10"), ("", ""), ("test_ck_r10", "live_sk_r10")):
        monkeypatch.setenv("TOSS_CLIENT_KEY", ck)
        monkeypatch.setenv("TOSS_SECRET_KEY", sk)
        r = client.get("/seller/billing", follow_redirects=True)
        assert r.status_code == 200
        assert ws.rows == [[sid, "pro", "3"]] and ws.writes == []
        assert bs.has_pending_recovery(sid) is True
        assert bs.recover_unapplied_plan_outcome(sid) == {"plan": None, "restored_baseline": False}


def test_baseline_free_rollback_shows_current_free_notice(billing_env, monkeypatch):
    client, bs, store = billing_env
    sid = "seller-r10-basefree"
    with client.session_transaction() as s:
        s.update(user_id=sid, user_email="r10f@example.com", user_role="seller")
    ws = _Round10WS(sid, "plus", "4")
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-r10f", raising=False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)
    store[bs._LEDGER_PREFIX + sid] = {
        "next_seq": 1, "last_applied_seq": 0, "last_applied_plan": "",
        "baseline_plan": "free", "unapplied": [], "receipts": {}, "confirming": {},
        "terminated": {"BILL-R10-F": {"seller_id": sid, "order_id": "BILL-R10-F", "status": "CANCELED",
                                      "terminated_at": "2026-12-30T00:00:00+00:00"}},
    }
    html = client.get("/seller/billing").get_data(as_text=True)
    assert ws.rows == [[sid, "free", "4"]]
    assert "현재 Free 요금제가 적용 중이에요." in html
    assert "요금제 결제가 완료되었습니다." not in html
    assert bs.recover_unapplied_plan(sid) is None


def test_category_gap_counts_hidden_competitor_below_display_floor():
    from src.uploaders import naver_categories as NC

    cands = [
        {"id": "1", "name": "패션잡화>가방>여성 백팩", "score": 0.4693},
        {"id": "2", "name": "패션잡화>가방>백팩", "score": 0.226},   # 보이기 기준(0.25) 아래지만 경쟁 후보
    ]
    tree = {"fetched_at": 9999999999, "leaves": {c["id"]: c["name"] for c in cands}, "parents": []}
    with patch.object(NC, "tree", return_value=tree), patch.object(
        NC, "coupang_guess", return_value={"id": "99", "name": "여성 백팩", "path": "패션잡화>가방>여성 백팩", "why": ""}
    ), patch.object(NC, "rank", return_value=cands), patch.object(NC, "fixed_for", return_value=None), \
            patch.object(NC, "sole_min", return_value=0.45):
        out = NC.compute_suggestion({"title": "여성 백팩"}, remember=False)
    # 0.4693 - 0.226 = 0.2433 < 0.25 → 자동 확정하지 않고 후보로 남긴다(보이는 후보는 0.25 이상만).
    assert out["id"] == ""
    assert [c["id"] for c in out["candidates"]] == ["1"]
    assert NC.SUGGEST_KEY == "naver_cat_suggest:v5"


# ── 11차 교차 검수 회귀: 원장 선커밋·실패 롤백 · 배포 PG 부재 차단 · 멀티워커 권한 fail-closed · 어댑터 키 검증 · 종결 불변 · 테스트 결제 원자성 · 원복 안내 보존 ──

def test_apply_and_manual_plan_rollback_on_second_write_failure(billing_env, monkeypatch):
    from src.db import image_translate_queue_pg as st
    _client, bs, store = billing_env
    sid = "seller-r11-rollback"

    # 1) Sheets 모드 유료 승인: set_plan 후 원장 최종 반영(_update_ledger) 실패 시 Sheets를 baseline(free)으로 되돌린다.
    ws = _Round10WS(sid, "free", "9")
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-r11-rb", raising=False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)
    bs.record_confirmed_payment(
        seller_id=sid, plan="plus", order_id="BILL-R11-RB", amount=19000, payment_key="pk_r11rb", live=True, strict=True
    )
    orig_update = st.state_update
    fail_led = {"on": True}

    def _fail_ledger_on_mark(key, fn):
        if fail_led["on"] and key == bs._LEDGER_PREFIX + sid and bs._APPLYING_RECEIPT_SEQ.get() is None:
            raise RuntimeError("second ledger write down")
        return orig_update(key, fn)

    monkeypatch.setattr(st, "state_update", _fail_ledger_on_mark)
    # _ensure_sheet_baseline_plan을 미리 세팅해 두고 mark_confirmed_applied 시점의 원장 쓰기만 터뜨린다.
    monkeypatch.setattr(st, "state_update", orig_update)
    bs._ensure_sheet_baseline_plan(sid, store[bs._LEDGER_PREFIX + sid])
    monkeypatch.setattr(st, "state_update", _fail_ledger_on_mark)
    with pytest.raises(bs.BillingCommitError):
        bs.apply_confirmed_payment("BILL-R11-RB", seller_id=sid)
    assert ws.rows == [[sid, "free", "9"]]
    assert "BILL-R11-RB" in store[bs._LEDGER_PREFIX + sid]["unapplied"]

    # 복구되면 재결제 없이 Plus로 반영된다.
    fail_led["on"] = False
    monkeypatch.setattr(st, "state_update", orig_update)
    assert bs.recover_unapplied_plan(sid) == "plus"
    assert ws.rows == [[sid, "plus", "9"]]

    # 2) 수동 Free 전환: 원장 선커밋 후 Sheets 쓰기 실패 시 원장을 Pro(기존 스냅샷)로 되돌린다.
    def _fail_cell(_r, _c, _v):
        raise RuntimeError("sheets cell down")

    monkeypatch.setattr(ws, "update_cell", _fail_cell)
    with pytest.raises(bs.BillingCommitError):
        bs.set_plan(sid, "free")
    assert ws.rows == [[sid, "plus", "9"]]
    assert store[bs._LEDGER_PREFIX + sid]["last_applied_plan"] == "plus"

    # 3) 비-Sheets(PG) 모드 유료 승인: 원장 쓰기 실패 시 계정 플랜도 free로 되돌린다.
    sid2 = "seller-r11-nosheet-rb"
    monkeypatch.setattr(bs, "_SHEET_ID", None, raising=False)
    bs.record_confirmed_payment(
        seller_id=sid2, plan="plus", order_id="BILL-R11-NS", amount=19000, payment_key="pk_r11ns", live=True, strict=True
    )
    def _fail_ns_ledger(key, fn):
        if key == bs._LEDGER_PREFIX + sid2:
            raise RuntimeError("ledger write down")
        return orig_update(key, fn)

    monkeypatch.setattr(st, "state_update", _fail_ns_ledger)
    with pytest.raises(bs.BillingCommitError):
        bs.apply_confirmed_payment("BILL-R11-NS", seller_id=sid2)
    assert bs.get_account(sid2)["plan"] == "free"
    assert "BILL-R11-NS" in store[bs._LEDGER_PREFIX + sid2]["unapplied"]


def test_prod_pg_disabled_blocks_free_switch_and_callbacks_with_503(billing_env, monkeypatch):
    client, bs, _store = billing_env
    sid = "seller-r11-nopg"
    with client.session_transaction() as s:
        s.update(user_id=sid, user_email="r11nopg@example.com", user_role="seller")
    monkeypatch.setattr(bs, "_durable_state_required", lambda: False)
    monkeypatch.setattr(bs, "_is_testing_env", lambda: False)

    # live_ + Sheets 미설정
    monkeypatch.setenv("TOSS_CLIENT_KEY", "live_ck_r11")
    monkeypatch.setenv("TOSS_SECRET_KEY", "live_sk_r11")
    monkeypatch.setattr(bs, "_SHEET_ID", None, raising=False)
    r1 = client.post("/seller/billing/select", json={"plan": "free"})
    assert r1.status_code == 503 and r1.get_json()["ok"] is False
    assert client.get("/seller/billing").status_code == 503
    assert client.get("/seller/billing/success?paymentKey=pk&orderId=BILL-X&amount=19000").status_code == 503

    # test_ + Sheets 설정: 기존 Pro 행을 건드리지 않고 503 반환
    ws = _Round10WS(sid, "pro", "5")
    monkeypatch.setenv("TOSS_CLIENT_KEY", "test_ck_r11")
    monkeypatch.setenv("TOSS_SECRET_KEY", "test_sk_r11")
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-r11-t", raising=False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)
    r2 = client.post("/seller/billing/select", json={"plan": "free"})
    assert r2.status_code == 503 and r2.get_json()["ok"] is False
    assert ws.rows == [[sid, "pro", "5"]] and ws.writes == []
    assert client.get("/seller/billing").status_code == 503
    assert client.get("/seller/billing/success?paymentKey=pk&orderId=BILL-X&amount=19000").status_code == 503


def test_entitlement_check_fails_closed_instead_of_stale_pro_memory(billing_env, monkeypatch):
    from src.db import image_translate_queue_pg as st
    from src.seller_console import usage_meter as um
    _client, bs, store = billing_env
    sid = "seller-r11-stale-mem"
    # 작업자 1 메모리에 옛 Pro가 남아 있고, 다른 작업자가 PG 원장을 Free로 내린 상황
    bs._in_memory[sid] = {"plan": "pro", "token_balance": 10}
    store[bs._ACCOUNT_PREFIX + sid] = {"plan": "free", "token_balance": 10, "last_seq": 2}
    um._plan_cache.clear()
    orig_get = st.state_get_fresh

    def _fail_acc(key):
        if key == bs._ACCOUNT_PREFIX + sid:
            raise RuntimeError("pg read timeout")
        return orig_get(key)

    monkeypatch.setattr(st, "state_get_fresh", _fail_acc)
    assert bs.get_account(sid)["plan"] == "free"
    assert bs.is_unlimited(sid) is False
    assert um.limit_for(sid, "collect") == 30
    assert sid not in um._plan_cache

    # PG가 다시 살아나 Pro로 바뀌면 캐시 오염 없이 바로 Pro 한도로 열린다.
    store[bs._ACCOUNT_PREFIX + sid] = {"plan": "pro", "token_balance": 10, "last_seq": 3}
    monkeypatch.setattr(st, "state_get_fresh", orig_get)
    assert bs.is_unlimited(sid) is True
    assert um.limit_for(sid, "collect") is None


def test_toss_adapter_blocks_mixed_and_malformed_keys_before_http(monkeypatch):
    from src.payments import toss
    monkeypatch.setenv("ADAPTER_DRY_RUN", "0")
    for ck, sk in (("test_ck_1", "live_sk_1"), ("live_ck_1", "test_sk_1"), ("bad_ck", "bad_sk")):
        monkeypatch.setenv("TOSS_CLIENT_KEY", ck)
        monkeypatch.setenv("TOSS_SECRET_KEY", sk)
        with patch("requests.post") as mock_post, patch("requests.get") as mock_get:
            rc = toss.confirm_payment("pk_1", "BILL-1", 19000)
            rl = toss.lookup_payment(order_id="BILL-1", payment_key="pk_1", expected_amount=19000)
        assert mock_post.call_count == 0 and mock_get.call_count == 0
        assert rc["ok"] is False and rc["sandbox"] is True
        assert rl["ok"] is False and rl["sandbox"] is True


def test_mark_payment_terminated_is_immutable(billing_env):
    _client, bs, store = billing_env
    sid = "seller-r11-term-imm"
    bs.mark_payment_terminated(seller_id=sid, order_id="BILL-R11-A", status="CANCELED")
    first = dict(store[bs._TERMINATED_PREFIX + "BILL-R11-A"])
    assert first["status"] == "CANCELED"
    # 동일 마이크로초 충돌을 피해 A 취소 시각이 B 승인 시각보다 앞임을 고정한다.
    store[bs._TERMINATED_PREFIX + "BILL-R11-A"]["terminated_at"] = "2026-01-01T00:00:00+00:00"
    store[bs._LEDGER_PREFIX + sid]["terminated"]["BILL-R11-A"]["terminated_at"] = "2026-01-01T00:00:00+00:00"
    first["terminated_at"] = "2026-01-01T00:00:00+00:00"
    bs.record_confirmed_payment(
        seller_id=sid, plan="plus", order_id="BILL-R11-B", amount=19000, payment_key="pk_r11b", live=True, strict=True
    )
    bs.apply_confirmed_payment("BILL-R11-B", seller_id=sid)
    assert bs.latest_ledger_outcome(sid) == "applied"
    bs.mark_payment_terminated(seller_id=sid, order_id="BILL-R11-A", status="EXPIRED")
    after = store[bs._TERMINATED_PREFIX + "BILL-R11-A"]
    assert after["status"] == "CANCELED" and after["terminated_at"] == first["terminated_at"]
    assert bs.latest_ledger_outcome(sid) == "applied"


def test_finish_test_confirm_returns_503_when_confirming_cleanup_fails(billing_env, monkeypatch):
    from src.db import image_translate_queue_pg as st
    client, bs, store = billing_env
    sid = "seller-r11-tc-atom"
    with client.session_transaction() as s:
        s.update(user_id=sid, user_email="r11tc@example.com", user_role="seller")
    monkeypatch.setenv("TOSS_CLIENT_KEY", "test_ck_r11")
    monkeypatch.setenv("TOSS_SECRET_KEY", "test_sk_r11")
    oid = client.post("/seller/billing/select", json={"plan": "plus"}).get_json()["checkout_payload"]["order_id"]

    orig_update = st.state_update
    fail_led = {"on": False}

    def _fail_cleanup(key, fn):
        if fail_led["on"] and key == bs._LEDGER_PREFIX + sid:
            raise RuntimeError("confirming cleanup down")
        return orig_update(key, fn)

    def _confirm_and_arm(**kw):
        fail_led["on"] = True
        return {"ok": True, "status": "DONE", "order_id": kw["order_id"], "amount": 19000, "payment_key": "pk_tc11", "sandbox": False}

    monkeypatch.setattr(st, "state_update", _fail_cleanup)
    with patch("src.payments.toss.confirm_payment", side_effect=_confirm_and_arm):
        r = client.get(f"/seller/billing/success?paymentKey=pk_tc11&orderId={oid}&amount=19000")
    assert r.status_code == 503
    assert (store.get(bs._TEST_CLAIMED_PREFIX + oid) or {}).get("done") is not True
    # pending과 confirming도 모두 보존되어 장애 복구 후 재시도가 정상 완료된다.
    assert bs.get_pending_payment(oid, seller_id=sid) is not None
    assert oid in (store.get(bs._LEDGER_PREFIX + sid) or {}).get("confirming", {})
    fail_led["on"] = False
    monkeypatch.setattr(st, "state_update", orig_update)
    with patch("src.payments.toss.lookup_payment", return_value={
        "ok": True, "status": "DONE", "order_id": oid, "amount": 19000, "payment_key": "pk_tc11", "sandbox": False,
    }):
        r_retry = client.get(f"/seller/billing/success?paymentKey=pk_tc11&orderId={oid}&amount=19000")
    assert r_retry.status_code == 302
    assert store[bs._TEST_CLAIMED_PREFIX + oid]["done"] is True
    assert oid not in (store.get(bs._LEDGER_PREFIX + sid) or {}).get("confirming", {})


@pytest.mark.parametrize("baseline,expected_en", [
    ("free", "The Free plan is currently active."),
    ("pro", "The Pro plan is currently active."),
])
def test_baseline_rollback_with_order_id_preserves_en_notice_and_terminal_error(billing_env, monkeypatch, baseline, expected_en):
    from urllib.parse import quote
    client, bs, store = billing_env
    sid = f"seller-r11-base-{baseline}"
    with client.session_transaction() as s:
        s.update(user_id=sid, user_email=f"r11b_{baseline}@example.com", user_role="seller")
    ws = _Round10WS(sid, "plus", "4")
    monkeypatch.setattr(bs, "_SHEET_ID", f"sheet-r11-b-{baseline}", raising=False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)
    oid = f"BILL-R11-B-{baseline.upper()}"
    store[bs._LEDGER_PREFIX + sid] = {
        "next_seq": 1, "last_applied_seq": 0, "last_applied_plan": "",
        "baseline_plan": baseline, "unapplied": [], "receipts": {}, "confirming": {},
        "terminated": {oid: {"seller_id": sid, "order_id": oid, "status": "CANCELED",
                             "terminated_at": "2026-12-30T00:00:00+00:00"}},
    }
    store[bs._TERMINATED_PREFIX + oid] = {
        "seller_id": sid, "order_id": oid, "status": "CANCELED", "terminated_at": "2026-12-30T00:00:00+00:00"
    }
    r = client.get(
        f"/seller/billing?lang=en&error={quote(bs.DELAY_NOTICE_ERROR)}&order_id={oid}",
        follow_redirects=True,
    )
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    assert ws.rows == [[sid, baseline, "4"]]
    assert expected_en in html
    assert "Could not confirm that the payment was completed." in html


# ── 12차 교차 검수 회귀: 조건부 롤백 · 검증 실패 롤백 · PG 계정 미러 필수 · 캐시 재검증 · 무키 배포 차단 · 503 SDK 차단 · 테스트 이력 차단 · 재조회 종결 안내 · 공백 리프 점수 ──

def test_manual_rollback_preserves_concurrent_seq2_receipt(billing_env, monkeypatch):
    _client, bs, store = billing_env
    sid = "seller-r12-conc-rb"
    ws = _Round10WS(sid, "pro", "4")
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-r12-conc", raising=False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)
    store[bs._LEDGER_PREFIX + sid] = {
        "next_seq": 1, "last_applied_seq": 1, "last_applied_plan": "pro",
        "baseline_plan": "pro", "unapplied": [], "receipts": {}, "confirming": {}, "terminated": {},
    }
    orig_update_cell = ws.update_cell

    def _race_then_fail(r, c, val):
        # 수동 Free 전환(seq=2)이 원장에 커밋된 직후, Sheets 쓰기 전에 다른 워커가 seq=3 영수증을 기록한다.
        bs.record_confirmed_payment(
            seller_id=sid, plan="plus", order_id="BILL-R12-RACE", amount=19000, payment_key="pk_r12r", live=True, strict=True
        )
        raise RuntimeError("sheets write failed mid-race")

    monkeypatch.setattr(ws, "update_cell", _race_then_fail)
    with pytest.raises(bs.BillingCommitError):
        bs.set_plan(sid, "free")

    led = store[bs._LEDGER_PREFIX + sid]
    assert led["next_seq"] >= 3
    assert "BILL-R12-RACE" in led["unapplied"]
    assert led["last_applied_plan"] == "pro"
    assert bs.has_pending_recovery(sid) is True

    monkeypatch.setattr(ws, "update_cell", orig_update_cell)
    assert bs.recover_unapplied_plan(sid) == "plus"
    assert ws.rows == [[sid, "plus", "4"]]


def test_apply_post_update_verify_failure_and_pg_account_mirror_rollback(billing_env, monkeypatch):
    from src.db import image_translate_queue_pg as st
    _client, bs, store = billing_env
    sid = "seller-r12-verify-rb"
    ws = _Round10WS(sid, "free", "6")
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-r12-vrb", raising=False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)
    bs.record_confirmed_payment(
        seller_id=sid, plan="plus", order_id="BILL-R12-V1", amount=19000, payment_key="pk_r12v1", live=True, strict=True
    )
    bs._ensure_sheet_baseline_plan(sid, store[bs._LEDGER_PREFIX + sid])

    # 1) update_cell 직후 검증 조회(_sheet_account)만 실패 → Sheets를 free로 되돌려 is_unlimited() False 유지.
    orig_sheet_acc = bs._sheet_account
    fail_verify = {"on": True}

    def _fail_once(w, s):
        if fail_verify["on"]:
            fail_verify["on"] = False
            raise RuntimeError("post-write verify blip")
        return orig_sheet_acc(w, s)

    monkeypatch.setattr(bs, "_sheet_account", _fail_once)
    with pytest.raises(bs.BillingCommitError):
        bs.apply_confirmed_payment("BILL-R12-V1", seller_id=sid)
    assert ws.rows == [[sid, "free", "6"]]
    assert bs.is_unlimited(sid) is False
    assert "BILL-R12-V1" in store[bs._LEDGER_PREFIX + sid]["unapplied"]

    # 2) 수동 Free 전환 중 Sheets는 바뀌었지만 PG 계정 미러 쓰기가 실패 → Sheets와 원장 모두 Pro로 원복.
    store[bs._LEDGER_PREFIX + sid] = {
        "next_seq": 2, "last_applied_seq": 2, "last_applied_plan": "pro",
        "baseline_plan": "pro", "unapplied": [], "receipts": {}, "confirming": {}, "terminated": {},
    }
    store[bs._ACCOUNT_PREFIX + sid] = {"plan": "pro", "token_balance": 6, "last_seq": 2}
    ws.rows = [[sid, "pro", "6"]]
    orig_update = st.state_update

    def _fail_acc_mirror(key, fn):
        if key == bs._ACCOUNT_PREFIX + sid:
            raise RuntimeError("pg account mirror down")
        return orig_update(key, fn)

    monkeypatch.setattr(st, "state_update", _fail_acc_mirror)
    with pytest.raises(bs.BillingCommitError):
        bs.set_plan(sid, "free")
    assert ws.rows == [[sid, "pro", "6"]]
    assert store[bs._ACCOUNT_PREFIX + sid]["plan"] == "pro"
    assert store[bs._LEDGER_PREFIX + sid]["last_applied_plan"] == "pro"


def test_usage_meter_revalidates_warm_paid_plan_cache(billing_env, monkeypatch):
    import time
    from src.db import image_translate_queue_pg as st
    from src.seller_console import usage_meter as um
    _client, bs, store = billing_env
    sid = "seller-r12-warm-pro"
    um._plan_cache[sid] = (time.time(), "pro")
    store[bs._ACCOUNT_PREFIX + sid] = {"plan": "free", "token_balance": 0, "last_seq": 5}
    # 다른 워커가 이미 Free로 내린 경우 warm Pro 캐시가 남아 있어도 바로 Free 한도 적용
    assert um.plan_of(sid) == "free"
    assert um.limit_for(sid, "collect") == 30

    # 다시 warm Pro 캐시를 채운 뒤 PG 조회가 실패해도 캐시를 지우고 Free로 fail-closed
    um._plan_cache[sid] = (time.time(), "pro")
    orig_get = st.state_get_fresh

    def _boom(key):
        if key == bs._ACCOUNT_PREFIX + sid:
            raise RuntimeError("pg read down")
        return orig_get(key)

    monkeypatch.setattr(st, "state_get_fresh", _boom)
    assert um.plan_of(sid) == "free"
    assert um.limit_for(sid, "collect") == 30
    assert sid not in um._plan_cache


def test_prod_without_pg_blocks_even_with_missing_keys_and_503_hides_toss_sdk(billing_env, monkeypatch):
    client, bs, _store = billing_env
    sid = "seller-r12-nokey-nopg"
    with client.session_transaction() as s:
        s.update(user_id=sid, user_email="r12nk@example.com", user_role="seller")
    ws = _Round10WS(sid, "pro", "2")
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-r12-nk", raising=False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)
    monkeypatch.setattr(bs, "_durable_state_required", lambda: False)
    monkeypatch.setattr(bs, "_is_testing_env", lambda: False)

    # 키 미설정("") + 배포 PG 비활성 → Pro→Free 차단 및 /seller/billing 503
    monkeypatch.setenv("TOSS_CLIENT_KEY", "")
    monkeypatch.setenv("TOSS_SECRET_KEY", "")
    r_sel = client.post("/seller/billing/select", json={"plan": "free"})
    assert r_sel.status_code == 503 and ws.rows == [[sid, "pro", "2"]]
    assert client.get("/seller/billing").status_code == 503

    # 정상 live 키 쌍에서도 503 화면은 Toss JS SDK와 결제 버튼을 열지 않는다.
    monkeypatch.setenv("TOSS_CLIENT_KEY", "live_ck_r12")
    monkeypatch.setenv("TOSS_SECRET_KEY", "live_sk_r12")
    r_503 = client.get("/seller/billing")
    html_503 = r_503.get_data(as_text=True)
    assert r_503.status_code == 503
    assert "js.tosspayments.com" not in html_503
    assert "selectPlan('plus')" not in html_503
    assert "selectPlan('pro')" not in html_503


def test_store_blocks_live_claim_and_record_for_test_claimed_order(billing_env):
    _client, bs, _store = billing_env
    sid = "seller-r12-env-imm"
    oid = "BILL-R12-TESTONLY"
    bs.claim_confirm_payment(seller_id=sid, plan="plus", order_id=oid, amount=19000, payment_key="pk_t12", live=False)
    bs.finish_test_confirm_payment(seller_id=sid, order_id=oid, completed=True, amount=19000, payment_key="pk_t12", plan="plus")
    _rec, state = bs.claim_confirm_payment(seller_id=sid, plan="plus", order_id=oid, amount=19000, payment_key="pk_t12", live=True)
    assert state == "env_mismatch"
    with pytest.raises(ValueError):
        bs.record_confirmed_payment(
            seller_id=sid, plan="plus", order_id=oid, amount=19000, payment_key="pk_t12", live=True, strict=True
        )


def test_in_request_lookup_cancel_preserves_en_baseline_free_notice(billing_env, monkeypatch):
    from urllib.parse import quote
    client, bs, store = billing_env
    sid = "seller-r12-lookup-cancel"
    with client.session_transaction() as s:
        s.update(user_id=sid, user_email="r12lc@example.com", user_role="seller")
    ws = _Round10WS(sid, "plus", "8")
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-r12-lc", raising=False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)
    oid = "BILL-R12-LC"
    store[bs._LEDGER_PREFIX + sid] = {
        "next_seq": 1, "last_applied_seq": 0, "last_applied_plan": "",
        "baseline_plan": "free", "unapplied": [], "receipts": {},
        "confirming": {oid: {"seller_id": sid, "plan": "plus", "order_id": oid, "amount": 19000,
                             "payment_key": "pk_r12lc", "seq": 1, "live": True, "started_at": "2026-12-30T00:00:00+00:00"}},
        "terminated": {},
    }
    with patch("src.payments.toss.lookup_payment", return_value={
        "ok": False, "status": "CANCELED", "terminal_failure": True, "sandbox": False,
    }):
        r = client.get(
            f"/seller/billing?lang=en&error={quote(bs.CONFIRM_CHECK_DELAY_ERROR)}&order_id={oid}",
            follow_redirects=True,
        )
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    assert ws.rows == [[sid, "free", "8"]]
    assert "The Free plan is currently active." in html
    assert "Could not confirm that the payment was completed." in html


def test_naver_category_spaced_leaf_matches_compact_leaf():
    from src.uploaders import naver_categories as NC

    tree = {
        "fetched_at": 9999999999,
        "leaves": {
            "1": "패션잡화>가방",
            "2": "패션잡화>가방>백팩",
        },
        "parents": [],
    }
    with patch.object(NC, "tree", return_value=tree), patch.object(NC, "fixed_for", return_value=None):
        ranked = NC.rank("패션잡화>가방>백 팩", "캐주얼 백팩")
    assert ranked and ranked[0]["id"] == "2" and ranked[0]["score"] > 0.7


# ── 13차 교차 검수 회귀: PG 계정 조건부 원복 · confirmed/원장 롤백 · 수동 2단계 커밋 · 전 진입점 무키 배포 차단 · pending 환경 불변 · 잔액/신규행 미러 · 테스트 confirming 보존 · 다른 주문 완료 배너 억제 ──

def test_plus_to_pro_ledger_failure_rolls_back_pg_account_and_sheets(billing_env, monkeypatch):
    from src.db import image_translate_queue_pg as st
    _client, bs, store = billing_env
    sid = "seller-r13-pg-rb"
    ws = _Round10WS(sid, "plus", "5")
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-r13-rb", raising=False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)
    store[bs._LEDGER_PREFIX + sid] = {
        "next_seq": 1, "last_applied_seq": 1, "last_applied_plan": "plus",
        "baseline_plan": "plus", "unapplied": [], "receipts": {}, "confirming": {}, "terminated": {},
    }
    store[bs._ACCOUNT_PREFIX + sid] = {"plan": "plus", "token_balance": 5, "last_seq": 1}
    bs.record_confirmed_payment(
        seller_id=sid, plan="pro", order_id="BILL-R13-PRO", amount=49000, payment_key="pk_r13p", live=True, strict=True
    )
    orig_update = st.state_update

    def _fail_mark_ledger(key, fn):
        if key == bs._LEDGER_PREFIX + sid and bs._APPLYING_RECEIPT_SEQ.get() is None:
            raise RuntimeError("ledger write down during mark")
        return orig_update(key, fn)

    monkeypatch.setattr(st, "state_update", _fail_mark_ledger)
    with pytest.raises(bs.BillingCommitError):
        bs.apply_confirmed_payment("BILL-R13-PRO", seller_id=sid)

    assert ws.rows == [[sid, "plus", "5"]]
    assert store[bs._ACCOUNT_PREFIX + sid]["plan"] == "plus"
    assert store[bs._ACCOUNT_PREFIX + sid]["last_seq"] == 1
    assert "BILL-R13-PRO" in store[bs._LEDGER_PREFIX + sid]["unapplied"]

    # Sheets를 끄고 PG만으로 조회해도 Pro 권한이 되살아나지 않는다.
    monkeypatch.setattr(bs, "_SHEET_ID", None, raising=False)
    assert bs.get_account(sid)["plan"] == "plus"
    assert bs.has_pending_recovery(sid) is True


def test_mark_confirmed_applied_rolls_back_ledger_when_confirmed_write_fails(billing_env, monkeypatch):
    from src.db import image_translate_queue_pg as st
    _client, bs, store = billing_env
    sid = "seller-r13-conf-rb"
    ws = _Round10WS(sid, "plus", "3")
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-r13-crb", raising=False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)
    store[bs._LEDGER_PREFIX + sid] = {
        "next_seq": 1, "last_applied_seq": 1, "last_applied_plan": "plus",
        "baseline_plan": "plus", "unapplied": [], "receipts": {}, "confirming": {}, "terminated": {},
    }
    store[bs._ACCOUNT_PREFIX + sid] = {"plan": "plus", "token_balance": 3, "last_seq": 1}
    bs.record_confirmed_payment(
        seller_id=sid, plan="pro", order_id="BILL-R13-C1", amount=49000, payment_key="pk_r13c1", live=True, strict=True
    )
    orig_update = st.state_update

    def _fail_confirmed(key, fn):
        if key == bs._CONFIRMED_PREFIX + "BILL-R13-C1":
            raise RuntimeError("confirmed write down")
        return orig_update(key, fn)

    monkeypatch.setattr(st, "state_update", _fail_confirmed)
    with pytest.raises(bs.BillingCommitError):
        bs.apply_confirmed_payment("BILL-R13-C1", seller_id=sid)

    bs.clear_memory()
    assert ws.rows == [[sid, "plus", "3"]]
    assert store[bs._ACCOUNT_PREFIX + sid]["plan"] == "plus"
    assert store[bs._LEDGER_PREFIX + sid]["last_applied_plan"] == "plus"
    assert "BILL-R13-C1" in store[bs._LEDGER_PREFIX + sid]["unapplied"]
    assert store[bs._CONFIRMED_PREFIX + "BILL-R13-C1"]["applied"] is False
    assert bs.has_pending_recovery(sid) is True


def test_manual_free_double_pg_failure_preserves_unapplied_pro_receipt(billing_env, monkeypatch):
    from src.db import image_translate_queue_pg as st
    _client, bs, store = billing_env
    sid = "seller-r13-2phase"
    ws = _Round10WS(sid, "plus", "2")
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-r13-2p", raising=False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)
    store[bs._LEDGER_PREFIX + sid] = {
        "next_seq": 1, "last_applied_seq": 1, "last_applied_plan": "plus",
        "baseline_plan": "plus", "unapplied": [], "receipts": {}, "confirming": {}, "terminated": {},
    }
    store[bs._ACCOUNT_PREFIX + sid] = {"plan": "plus", "token_balance": 2, "last_seq": 1}
    bs.record_confirmed_payment(
        seller_id=sid, plan="pro", order_id="BILL-R13-UP", amount=49000, payment_key="pk_r13up", live=True, strict=True
    )
    orig_update = st.state_update
    pg_down = {"on": False}

    def _fail_after_reserve(key, fn):
        if key == bs._ACCOUNT_PREFIX + sid:
            pg_down["on"] = True
            raise RuntimeError("pg outage started")
        if pg_down["on"] and key == bs._LEDGER_PREFIX + sid:
            raise RuntimeError("pg still down")
        return orig_update(key, fn)

    monkeypatch.setattr(st, "state_update", _fail_after_reserve)
    with pytest.raises(bs.BillingCommitError):
        bs.set_plan(sid, "free")

    # PG가 완전히 죽은 동안에도 원장의 미반영 Pro 영수증은 superseded 처리되지 않고 Sheets도 Plus로 복귀.
    assert ws.rows == [[sid, "plus", "2"]]
    assert "BILL-R13-UP" in store[bs._LEDGER_PREFIX + sid]["unapplied"]
    assert store[bs._LEDGER_PREFIX + sid]["receipts"]["BILL-R13-UP"]["superseded"] is False
    assert store[bs._LEDGER_PREFIX + sid]["last_applied_plan"] == "plus"

    pg_down["on"] = False
    monkeypatch.setattr(st, "state_update", orig_update)
    assert bs.recover_unapplied_plan(sid) == "pro"
    assert ws.rows == [[sid, "pro", "2"]]


def test_prod_without_pg_and_keys_blocks_paid_select_and_direct_store_writes(billing_env, monkeypatch):
    client, bs, _store = billing_env
    sid = "seller-r13-nokey"
    with client.session_transaction() as s:
        s.update(user_id=sid, user_email="r13nk@example.com", user_role="seller")
    monkeypatch.setenv("TOSS_CLIENT_KEY", "")
    monkeypatch.setenv("TOSS_SECRET_KEY", "")
    monkeypatch.setattr(bs, "_durable_state_required", lambda: False)
    monkeypatch.setattr(bs, "_is_testing_env", lambda: False)

    r_paid = client.post("/seller/billing/select", json={"plan": "plus"})
    assert r_paid.status_code == 503 and r_paid.get_json()["ok"] is False

    with pytest.raises(bs.BillingCommitError):
        bs.create_pending_payment(seller_id=sid, plan="plus", order_id="BILL-R13-NK", amount=19000, live=True)
    with pytest.raises(bs.BillingCommitError):
        bs.claim_confirm_payment(seller_id=sid, plan="plus", order_id="BILL-R13-NK", amount=19000, payment_key="pk", live=True)
    with pytest.raises(bs.BillingCommitError):
        bs.record_confirmed_payment(seller_id=sid, plan="plus", order_id="BILL-R13-NK", amount=19000, payment_key="pk", live=True)


def test_pending_env_immutability_in_both_directions(billing_env):
    _client, bs, store = billing_env
    sid = "seller-r13-pend-env"

    # test pending(아직 미예약) → live 예약 차단
    bs.create_pending_payment(seller_id=sid, plan="plus", order_id="BILL-R13-TP", amount=19000, live=False)
    _rec, st_live = bs.claim_confirm_payment(
        seller_id=sid, plan="plus", order_id="BILL-R13-TP", amount=19000, payment_key="pk_tp", live=True
    )
    assert st_live == "env_mismatch"

    # live pending → test 예약·완료 차단 및 live pending 유지
    bs.create_pending_payment(seller_id=sid, plan="plus", order_id="BILL-R13-LP", amount=19000, live=True)
    _rec2, st_test = bs.claim_confirm_payment(
        seller_id=sid, plan="plus", order_id="BILL-R13-LP", amount=19000, payment_key="pk_lp", live=False
    )
    assert st_test == "env_mismatch"
    with pytest.raises(ValueError):
        bs.finish_test_confirm_payment(
            seller_id=sid, order_id="BILL-R13-LP", completed=True, amount=19000, payment_key="pk_lp", plan="plus"
        )
    assert store[bs._PENDING_PREFIX + "BILL-R13-LP"]["live"] is True
    assert not store[bs._PENDING_PREFIX + "BILL-R13-LP"].get("deleted")


def test_pg_mirror_preserves_sheet_balance_and_rolls_back_appended_row(billing_env, monkeypatch):
    from src.db import image_translate_queue_pg as st
    _client, bs, store = billing_env

    class _AppendWS:
        header = ["seller_id", "plan", "token_balance"]

        def __init__(self, rows):
            self.rows = [list(r) for r in rows]

        def row_values(self, idx):
            return list(self.header) if idx == 1 else []

        def get_all_records(self):
            return [dict(zip(self.header, r)) for r in self.rows]

        def get_all_values(self):
            return [list(self.header)] + [list(r) for r in self.rows]

        def update_cell(self, r, c, val):
            self.rows[r - 2][c - 1] = val

        def append_row(self, row):
            self.rows.append(list(row))

        def delete_rows(self, idx):
            del self.rows[idx - 2]

    # 1) 기존 Sheets 잔액 7인 행의 첫 PG 계정 미러는 잔액 7을 유지(0으로 덮지 않음).
    sid1 = "seller-r13-bal7"
    ws = _AppendWS([[sid1, "free", "7"]])
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-r13-bal", raising=False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)
    bs.set_plan(sid1, "plus")
    assert ws.rows == [[sid1, "plus", "7"]]
    assert store[bs._ACCOUNT_PREFIX + sid1]["token_balance"] == 7

    # 2) 신규 행 토큰 10 충전 중 PG 미러 실패 → 추가한 Sheets 행을 롤백해 재시도 후 양쪽 모두 10.
    sid2 = "seller-r13-new10"
    orig_update = st.state_update
    fail_once = {"on": True}

    def _fail_new_mirror(key, fn):
        if fail_once["on"] and key == bs._ACCOUNT_PREFIX + sid2:
            fail_once["on"] = False
            raise RuntimeError("mirror down")
        return orig_update(key, fn)

    monkeypatch.setattr(st, "state_update", _fail_new_mirror)
    with pytest.raises(bs.BillingCommitError):
        bs.add_tokens(sid2, 10)
    assert all(r[0] != sid2 for r in ws.rows)

    monkeypatch.setattr(st, "state_update", orig_update)
    bs.add_tokens(sid2, 10)
    row2 = next(r for r in ws.rows if r[0] == sid2)
    assert row2[2] == "10" and store[bs._ACCOUNT_PREFIX + sid2]["token_balance"] == 10


def test_active_test_confirming_survives_billing_page_until_finish(billing_env, monkeypatch):
    client, bs, store = billing_env
    sid = "seller-r13-test-conf"
    with client.session_transaction() as s:
        s.update(user_id=sid, user_email="r13tc@example.com", user_role="seller")
    monkeypatch.setenv("TOSS_CLIENT_KEY", "test_ck_r13")
    monkeypatch.setenv("TOSS_SECRET_KEY", "test_sk_r13")
    oid = client.post("/seller/billing/select", json={"plan": "plus"}).get_json()["checkout_payload"]["order_id"]
    bs.claim_confirm_payment(seller_id=sid, plan="plus", order_id=oid, amount=19000, payment_key="pk_r13tc", live=False)
    assert client.get("/seller/billing").status_code == 200
    assert oid in store[bs._LEDGER_PREFIX + sid]["confirming"]
    assert bs.get_pending_payment(oid, seller_id=sid) is not None
    assert bs.has_pending_recovery(sid) is False

    bs.finish_test_confirm_payment(
        seller_id=sid, order_id=oid, completed=True, amount=19000, payment_key="pk_r13tc", plan="plus"
    )
    assert oid not in store[bs._LEDGER_PREFIX + sid]["confirming"]
    assert bs.get_pending_payment(oid, seller_id=sid) is None


def test_canceled_order_a_redirect_suppresses_order_b_complete_banner(billing_env):
    from urllib.parse import quote
    client, bs, _store = billing_env
    sid = "seller-r13-ab-banner"
    with client.session_transaction() as s:
        s.update(user_id=sid, user_email="r13ab@example.com", user_role="seller")
    bs.claim_confirm_payment(seller_id=sid, plan="plus", order_id="BILL-R13-A", amount=19000, payment_key="pk_a13", live=True)
    bs.mark_payment_terminated(seller_id=sid, order_id="BILL-R13-A", status="CANCELED")
    bs.claim_confirm_payment(seller_id=sid, plan="pro", order_id="BILL-R13-B", amount=49000, payment_key="pk_b13", live=True)
    calls = {"n": 0}

    def _lookup_progressing(**_kw):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"ok": False, "error": "HTTP 503", "terminal_failure": False}
        return {"ok": True, "status": "DONE", "order_id": "BILL-R13-B", "amount": 49000, "payment_key": "pk_b13", "sandbox": False}

    with patch("src.payments.toss.lookup_payment", side_effect=_lookup_progressing):
        r = client.get(
            f"/seller/billing?error={quote(bs.CONFIRM_CHECK_DELAY_ERROR)}&order_id=BILL-R13-A",
            follow_redirects=True,
        )
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    assert "결제 상태를 완료로 확인하지 못했어요." in html
    assert "Pro 요금제 결제가 완료되었습니다." not in html
    assert bs.get_account(sid)["plan"] == "pro"


# ── 14차 교차 검수 회귀: MVCC 커서 일관성 · 자기 잠금 제거 · TimeoutError 보상 · 교차 셀러 행 보호 · 키 역할 검증 · test_claimed.live 보호 · pending 조회 오류 · 최초 미러 정합 · 빈 식별자 fail-closed ──

def test_mvcc_isolated_tx_applies_pro_to_sheet_and_avoids_self_deadlock_write(billing_env, monkeypatch):
    import contextlib
    from src.db import image_translate_queue_pg as st, pg
    _client, bs, store = billing_env
    sid = "seller-r14-mvcc"
    ws = _Round10WS(sid, "plus", "4")
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-r14-mvcc", raising=False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)
    store[bs._LEDGER_PREFIX + sid] = {
        "next_seq": 2, "last_applied_seq": 1, "last_applied_plan": "plus",
        "baseline_plan": "plus", "unapplied": ["BILL-R14-OLD"],
        "receipts": {
            "BILL-R14-OLD": {
                "seller_id": sid, "plan": "plus", "order_id": "BILL-R14-OLD",
                "amount": 19000, "payment_key": "pk_old14", "seq": 1, "live": True, "applied": False, "superseded": False,
            },
            "BILL-R14-NEW": {
                "seller_id": sid, "plan": "pro", "order_id": "BILL-R14-NEW",
                "amount": 49000, "payment_key": "pk_new14", "seq": 2, "live": True, "applied": False, "superseded": False,
            },
        },
        "confirming": {}, "terminated": {},
    }
    store[bs._LEDGER_PREFIX + sid]["unapplied"].append("BILL-R14-NEW")
    store[bs._ACCOUNT_PREFIX + sid] = {"plan": "plus", "token_balance": 4, "last_seq": 1}
    store[bs._CONFIRMED_PREFIX + "BILL-R14-OLD"] = dict(store[bs._LEDGER_PREFIX + sid]["receipts"]["BILL-R14-OLD"])
    store[bs._CONFIRMED_PREFIX + "BILL-R14-NEW"] = dict(store[bs._LEDGER_PREFIX + sid]["receipts"]["BILL-R14-NEW"])

    tx_open = {"n": 0}
    external_writes: list[str] = []

    @contextlib.contextmanager
    def _mvcc_tx():
        staged = copy.deepcopy(store)
        tx_open["n"] += 1
        try:
            yield staged
        except Exception:
            raise
        else:
            store.clear()
            store.update(staged)
        finally:
            tx_open["n"] -= 1

    def _mvcc_update_in_tx(staged, key, fn):
        cur = copy.deepcopy(staged.get(key) or {})
        nxt = dict(fn(cur) or {})
        staged[key] = copy.deepcopy(nxt)
        return copy.deepcopy(nxt)

    orig_set = st.state_set

    def _spy_external_set(key, val):
        if tx_open["n"] > 0:
            external_writes.append(key)
        return orig_set(key, val)

    monkeypatch.setattr(bs, "_real_pg_enabled", lambda: True)
    monkeypatch.setattr(pg, "tx", _mvcc_tx)
    monkeypatch.setattr(st, "state_update_in_tx", _mvcc_update_in_tx)
    monkeypatch.setattr(st, "state_set", _spy_external_set)

    out = bs.apply_confirmed_payment("BILL-R14-NEW", seller_id=sid)
    assert out["applied"] is True and out["plan"] == "pro"
    assert ws.rows == [[sid, "pro", "4"]]
    assert store[bs._ACCOUNT_PREFIX + sid]["plan"] == "pro"
    assert store[bs._LEDGER_PREFIX + sid]["last_applied_plan"] == "pro"
    assert store[bs._CONFIRMED_PREFIX + "BILL-R14-OLD"]["superseded"] is True
    assert external_writes == []


def test_timeout_error_compensates_manual_sheet_and_appended_token_row(billing_env, monkeypatch):
    _client, bs, store = billing_env

    class _ToWS:
        header = ["seller_id", "plan", "token_balance"]

        def __init__(self, rows):
            self.rows = [list(r) for r in rows]

        def row_values(self, idx):
            return list(self.header) if idx == 1 else []

        def get_all_records(self):
            return [dict(zip(self.header, r)) for r in self.rows]

        def get_all_values(self):
            return [list(self.header)] + [list(r) for r in self.rows]

        def update_cell(self, r, c, val):
            self.rows[r - 2][c - 1] = val

        def append_row(self, row):
            self.rows.append(list(row))

        def delete_rows(self, idx):
            del self.rows[idx - 2]

    sid = "seller-r14-to"
    ws = _ToWS([[sid, "pro", "5"]])
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-r14-to", raising=False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)
    orig_sheet_acc = bs._sheet_account
    boom = {"on": True}

    def _timeout_once(w, s):
        if boom["on"]:
            boom["on"] = False
            raise TimeoutError("sheet read timed out")
        return orig_sheet_acc(w, s)

    monkeypatch.setattr(bs, "_sheet_account", _timeout_once)
    with pytest.raises(bs.BillingCommitError):
        bs.set_plan(sid, "free")
    assert ws.rows == [[sid, "pro", "5"]]

    # 신규 행 토큰 10 추가 후 검증 조회 TimeoutError → 추가 행 삭제 후 재시도 결과는 10(20 아님).
    sid_new = "seller-r14-to-new"
    boom["on"] = True
    with pytest.raises(bs.BillingCommitError):
        bs.add_tokens(sid_new, 10)
    assert all(r[0] != sid_new for r in ws.rows)

    bs.add_tokens(sid_new, 10)
    row_new = next(r for r in ws.rows if r[0] == sid_new)
    assert row_new[2] == "10" and store[bs._ACCOUNT_PREFIX + sid_new]["token_balance"] == 10


def test_append_rollback_never_deletes_concurrent_other_seller_row(billing_env, monkeypatch):
    from src.db import image_translate_queue_pg as st
    _client, bs, _store = billing_env

    class _RaceAppendWS:
        header = ["seller_id", "plan", "token_balance"]

        def __init__(self):
            self.rows = []
            self.injected = False

        def row_values(self, idx):
            return list(self.header) if idx == 1 else []

        def get_all_records(self):
            return [dict(zip(self.header, r)) for r in self.rows]

        def get_all_values(self):
            return [list(self.header)] + [list(r) for r in self.rows]

        def update_cell(self, r, c, val):
            self.rows[r - 2][c - 1] = val

        def append_row(self, row):
            if not self.injected:
                self.injected = True
                # 셀러 A가 append 하기 직전 다른 셀러 B 행이 먼저 들어간다.
                self.rows.append(["seller-B", "pro", "500"])
            self.rows.append(list(row))

        def delete_rows(self, idx):
            del self.rows[idx - 2]

    ws = _RaceAppendWS()
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-r14-race", raising=False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)
    orig_update = st.state_update

    def _fail_a_mirror(key, fn):
        if key == bs._ACCOUNT_PREFIX + "seller-A":
            raise RuntimeError("pg mirror failed")
        return orig_update(key, fn)

    monkeypatch.setattr(st, "state_update", _fail_a_mirror)
    with pytest.raises(bs.BillingCommitError):
        bs.add_tokens("seller-A", 10)

    assert ws.rows == [["seller-B", "pro", "500"]]


def test_toss_keys_reject_swapped_roles_and_empty_bodies(billing_env, monkeypatch):
    from src.payments import toss
    client, bs, _store = billing_env
    for ck, sk in (
        ("live_sk_FAKE", "live_ck_FAKE"),
        ("test_sk_x", "test_ck_x"),
        ("live_ck_", "live_sk_"),
        ("live_ck_same", "live_ck_same"),
        ("test_ck_1", "live_sk_1"),
    ):
        monkeypatch.setenv("TOSS_CLIENT_KEY", ck)
        monkeypatch.setenv("TOSS_SECRET_KEY", sk)
        assert bs.toss_mode() == (False, False)
        assert toss._api_active() is False

    monkeypatch.setenv("TOSS_CLIENT_KEY", "live_sk_FAKE")
    monkeypatch.setenv("TOSS_SECRET_KEY", "live_ck_FAKE")
    html = client.get("/seller/billing").get_data(as_text=True)
    assert "live_sk_FAKE" not in html
    assert "js.tosspayments.com" not in html
    sel = client.post("/seller/billing/select", json={"plan": "plus"}).get_json()
    assert sel.get("pay_unconfigured") is True


def test_r14_p2_guards_live_tc_pending_read_mirror_init_and_empty_ids(billing_env, monkeypatch):
    from src.db import image_translate_queue_pg as st
    _client, bs, store = billing_env

    # 1) finish_test_confirm_payment rejects existing test_claimed with live=True
    store[bs._TEST_CLAIMED_PREFIX + "BILL-R14-LTC"] = {
        "seller_id": "s14", "order_id": "BILL-R14-LTC", "live": True, "deleted": False,
    }
    with pytest.raises(ValueError):
        bs.finish_test_confirm_payment(seller_id="s14", order_id="BILL-R14-LTC", completed=True)
    assert store[bs._TEST_CLAIMED_PREFIX + "BILL-R14-LTC"]["live"] is True
    assert not store[bs._TEST_CLAIMED_PREFIX + "BILL-R14-LTC"].get("done")

    # 2) record_confirmed_payment fails closed when pending read errors
    orig_get = st.state_get_fresh

    def _fail_pend(key):
        if key == bs._PENDING_PREFIX + "BILL-R14-PE":
            raise RuntimeError("pending read blip")
        return orig_get(key)

    monkeypatch.setattr(st, "state_get_fresh", _fail_pend)
    with pytest.raises(bs.BillingCommitError):
        bs.record_confirmed_payment(
            seller_id="s14", plan="plus", order_id="BILL-R14-PE", amount=19000, payment_key="pk", live=True, strict=True
        )
    monkeypatch.setattr(st, "state_get_fresh", orig_get)

    # 3) First PG mirror uses verified Sheets balance (12 after concurrent bump) and plan (pro on add_tokens)
    class _BalWS:
        header = ["seller_id", "plan", "token_balance"]

        def __init__(self, rows):
            self.rows = [list(r) for r in rows]
            self.bumped = False

        def row_values(self, idx):
            return list(self.header) if idx == 1 else []

        def get_all_records(self):
            return [dict(zip(self.header, r)) for r in self.rows]

        def get_all_values(self):
            return [list(self.header)] + [list(r) for r in self.rows]

        def update_cell(self, r, c, val):
            if not self.bumped and self.rows[r - 2][0] == "s14-bal":
                self.bumped = True
                self.rows[r - 2][2] = "12"
            self.rows[r - 2][c - 1] = val

    ws = _BalWS([["s14-bal", "free", "7"], ["s14-pro", "pro", "3"]])
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-r14-bal", raising=False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)
    bs.set_plan("s14-bal", "plus")
    assert store[bs._ACCOUNT_PREFIX + "s14-bal"]["token_balance"] == 12
    bs.add_tokens("s14-pro", 5)
    assert store[bs._ACCOUNT_PREFIX + "s14-pro"]["plan"] == "pro"
    assert store[bs._ACCOUNT_PREFIX + "s14-pro"]["token_balance"] == 8

    # 4) claim_confirm_payment with empty identifiers fails closed
    _rec, state = bs.claim_confirm_payment(seller_id="", plan="plus", order_id="", amount=19000, payment_key="pk", live=True)
    assert state == "mismatch"
    monkeypatch.setattr(bs, "_durable_state_required", lambda: False)
    monkeypatch.setattr(bs, "_is_testing_env", lambda: False)
    with pytest.raises(bs.BillingCommitError):
        bs.claim_confirm_payment(seller_id="", plan="plus", order_id="", amount=19000, payment_key="pk", live=True)


def _install_tx_pg(monkeypatch, store, *, fail_commit_on_call=None, fail_confirmed_oid=None, on_advisory=None):
    import contextlib as _cl
    import copy as _cp
    import json as _json
    from src.db import image_translate_queue_pg as st, pg

    tx_state = {"calls": 0, "tx_active": False}

    class _FakeCur:
        def __init__(self, staged):
            self.staged = staged
            self._rows = []

        def execute(self, sql, params=()):
            s = " ".join(str(sql).split())
            if "pg_advisory_xact_lock" in s:
                if on_advisory is not None:
                    on_advisory(params[0] if params else None)
                self._rows = []
                return
            if s.startswith("INSERT INTO app_state"):
                k = params[0]
                if k not in self.staged:
                    self.staged[k] = {}
                self._rows = []
                return
            if s.startswith("SELECT value FROM app_state"):
                k = params[0]
                v = self.staged.get(k)
                self._rows = [(_cp.deepcopy(v),)] if v is not None else []
                return
            if s.startswith("UPDATE app_state"):
                val, k = params[0], params[1]
                self.staged[k] = _json.loads(val) if isinstance(val, str) else _cp.deepcopy(val)
                self._rows = []
                return
            self._rows = []

        def fetchone(self):
            return self._rows[0] if self._rows else None

    @_cl.contextmanager
    def _fake_tx():
        tx_state["calls"] += 1
        call_no = tx_state["calls"]
        staged = _cp.deepcopy(store)
        cur = _FakeCur(staged)
        tx_state["tx_active"] = True
        try:
            yield cur
        except Exception:
            tx_state["tx_active"] = False
            raise
        if fail_commit_on_call is not None and fail_commit_on_call(call_no, staged):
            tx_state["tx_active"] = False
            raise RuntimeError(f"commit failed #{call_no}")
        store.clear()
        store.update(staged)
        tx_state["tx_active"] = False

    def _fake_state_update_in_tx(cur, key, fn):
        if fail_confirmed_oid and key == "billing:confirmed:" + fail_confirmed_oid:
            raise RuntimeError("confirmed write failed mid-tx")
        cur_val = _cp.deepcopy(cur.staged.get(key) or {})
        nxt = _cp.deepcopy(fn(cur_val))
        cur.staged[key] = nxt
        return nxt

    monkeypatch.setattr(pg, "pg_enabled", lambda: True)
    monkeypatch.setattr(pg, "tx", _fake_tx)
    monkeypatch.setattr(st, "state_update_in_tx", _fake_state_update_in_tx, raising=False)
    return tx_state


def test_r15_manual_set_plan_commit_failure_preserves_receipt_ledger_sheet_and_ram(billing_env, monkeypatch):
    _client, bs, store = billing_env
    sid = "seller-r15-manual"
    oid = "BILL-R15-PRO"
    bs.set_plan(sid, "plus")
    bs.record_confirmed_payment(
        seller_id=sid, plan="pro", order_id=oid, amount=49000, payment_key="pk_r15", live=True, strict=True
    )
    bs.clear_memory()

    class _WS:
        header = ["seller_id", "plan", "token_balance"]

        def __init__(self, rows):
            self.rows = [list(r) for r in rows]

        def row_values(self, idx):
            return list(self.header) if idx == 1 else []

        def get_all_records(self):
            return [dict(zip(self.header, r)) for r in self.rows]

        def get_all_values(self):
            return [list(self.header)] + [list(r) for r in self.rows]

        def update_cell(self, r, c, val):
            self.rows[r - 2][c - 1] = val

        def append_row(self, row):
            self.rows.append(list(row))

        def delete_rows(self, r):
            self.rows.pop(r - 2)

    ws = _WS([[sid, "plus", "7"]])
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-r15-manual", raising=False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)

    def _fail_first_commit(call_no, staged):
        return call_no == 1 and staged.get(bs._LEDGER_PREFIX + sid, {}).get("last_applied_plan") == "free"

    _install_tx_pg(monkeypatch, store, fail_commit_on_call=_fail_first_commit)
    with pytest.raises(bs.BillingCommitError):
        bs.set_plan(sid, "free")

    # Outer PG commit rolled back -> receipt, ledger, RAM, and Sheets must all remain at Plus / unapplied Pro
    assert store[bs._LEDGER_PREFIX + sid]["last_applied_plan"] == "plus"
    assert oid in store[bs._LEDGER_PREFIX + sid]["unapplied"]
    assert store[bs._CONFIRMED_PREFIX + oid]["applied"] is False
    assert not store[bs._CONFIRMED_PREFIX + oid].get("superseded")
    assert bs._confirmed_payments.get(oid) is None
    assert bs._in_memory.get(sid) is None
    assert ws.rows == [[sid, "plus", "7"]]


def test_r15_add_tokens_timeout_and_commit_failure_never_double_credit(billing_env, monkeypatch):
    _client, bs, store = billing_env

    class _FlakyWS:
        header = ["seller_id", "plan", "token_balance"]

        def __init__(self, rows):
            self.rows = [list(r) for r in rows]
            self.fail_update_once = False
            self.fail_append_once = False

        def row_values(self, idx):
            return list(self.header) if idx == 1 else []

        def get_all_records(self):
            return [dict(zip(self.header, r)) for r in self.rows]

        def get_all_values(self):
            return [list(self.header)] + [list(r) for r in self.rows]

        def update_cell(self, r, c, val):
            self.rows[r - 2][c - 1] = val
            if self.fail_update_once:
                self.fail_update_once = False
                raise TimeoutError("sheet updated then response timed out")

        def append_row(self, row):
            self.rows.append(list(row))
            if self.fail_append_once:
                self.fail_append_once = False
                raise TimeoutError("sheet appended then response timed out")

        def delete_rows(self, r):
            self.rows.pop(r - 2)

    ws = _FlakyWS([["s15-tok", "free", "5"]])
    ws.fail_update_once = True
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-r15-tok", raising=False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)
    _install_tx_pg(monkeypatch, store)

    with pytest.raises(bs.BillingCommitError):
        bs.add_tokens("s15-tok", 10)
    assert ws.rows == [["s15-tok", "free", "5"]]
    bs.add_tokens("s15-tok", 10)
    assert ws.rows == [["s15-tok", "free", "15"]]

    ws.fail_append_once = True
    with pytest.raises(bs.BillingCommitError):
        bs.add_tokens("s15-new", 10)
    assert ws.rows == [["s15-tok", "free", "15"]]
    bs.add_tokens("s15-new", 10)
    assert ["s15-new", "free", "10"] in ws.rows

    # Outer PG commit failure after update_cell succeeded must also revert Sheets
    _install_tx_pg(monkeypatch, store, fail_commit_on_call=lambda call_no, _s: call_no == 1)
    with pytest.raises(bs.BillingCommitError):
        bs.add_tokens("s15-tok", 10)
    assert ["s15-tok", "free", "15"] in ws.rows


def test_r15_apply_confirmed_mid_tx_and_commit_failure_restore_sheet_to_committed_plus(billing_env, monkeypatch):
    _client, bs, store = billing_env
    sid = "s15-apply"
    oid_plus = "BILL-R15-PLUS"
    oid_pro = "BILL-R15-PRO-2"

    class _ApplyWS:
        header = ["seller_id", "plan", "token_balance"]

        def __init__(self, rows):
            self.rows = [list(r) for r in rows]

        def row_values(self, idx):
            return list(self.header) if idx == 1 else []

        def get_all_records(self):
            return [dict(zip(self.header, r)) for r in self.rows]

        def get_all_values(self):
            return [list(self.header)] + [list(r) for r in self.rows]

        def update_cell(self, r, c, val):
            self.rows[r - 2][c - 1] = val

        def append_row(self, row):
            self.rows.append(list(row))

        def delete_rows(self, r):
            self.rows.pop(r - 2)

    ws = _ApplyWS([[sid, "free", "0"]])
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-r15-apply", raising=False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)

    bs.record_confirmed_payment(
        seller_id=sid, plan="plus", order_id=oid_plus, amount=19000, payment_key="pk_plus", live=True, strict=True
    )
    bs.apply_confirmed_payment(oid_plus, seller_id=sid)
    assert ws.rows == [[sid, "plus", "0"]]
    assert store[bs._LEDGER_PREFIX + sid]["last_applied_plan"] == "plus"

    bs.record_confirmed_payment(
        seller_id=sid, plan="pro", order_id=oid_pro, amount=49000, payment_key="pk_pro", live=True, strict=True
    )
    # 1) Mid-tx failure at _CONFIRMED_PREFIX + oid_pro after _tx_update_ledger wrote uncommitted "pro"
    _install_tx_pg(monkeypatch, store, fail_confirmed_oid=oid_pro)
    with pytest.raises(bs.BillingCommitError):
        bs.apply_confirmed_payment(oid_pro, seller_id=sid)
    assert store[bs._LEDGER_PREFIX + sid]["last_applied_plan"] == "plus"
    assert ws.rows == [[sid, "plus", "0"]]

    # 2) Outer pg.tx() commit failure after mark_confirmed_applied finished inside held_cur
    _install_tx_pg(monkeypatch, store, fail_commit_on_call=lambda call_no, _s: call_no == 1)
    with pytest.raises(bs.BillingCommitError):
        bs.apply_confirmed_payment(oid_pro, seller_id=sid)
    assert store[bs._LEDGER_PREFIX + sid]["last_applied_plan"] == "plus"
    assert ws.rows == [[sid, "plus", "0"]]


def test_r15_sheet_structure_lock_order_no_deadlock(billing_env, monkeypatch):
    import threading
    _client, bs, store = billing_env
    pg_struct_lock = threading.Lock()
    entered_b_pg = threading.Event()
    a_released_py = threading.Event()

    class _StructWS:
        header = ["seller_id", "plan", "token_balance"]

        def __init__(self):
            self.rows = []

        def row_values(self, idx):
            return list(self.header) if idx == 1 else []

        def get_all_records(self):
            return [dict(zip(self.header, r)) for r in self.rows]

        def get_all_values(self):
            return [list(self.header)] + [list(r) for r in self.rows]

        def append_row(self, row):
            self.rows.append(list(row))
            if row[0] == "sA":
                raise TimeoutError("fail after append to trigger rollback")

        def delete_rows(self, r):
            self.rows.pop(r - 2)

        def update_cell(self, r, c, val):
            self.rows[r - 2][c - 1] = val

    ws = _StructWS()
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-r15-lock", raising=False)
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)

    def _acquire_pg_struct(sid):
        # Simulate PG transaction holding billing:sheet:__structure__ until thread finishes
        if sid == "sA":
            if not pg_struct_lock.locked():
                pg_struct_lock.acquire()
        else:
            entered_b_pg.set()
            assert a_released_py.wait(timeout=2.0)
            with pg_struct_lock:
                pass

    order_log = []
    monkeypatch.setattr(bs, "_acquire_pg_sheet_structure_lock", lambda sid: (order_log.append(("pg", sid)), _acquire_pg_struct(sid)))

    class _SpyLock:
        def __enter__(self):
            order_log.append(("py_enter", threading.current_thread().name))
            bs._REAL_STRUCT_LOCK.__enter__() if hasattr(bs, "_REAL_STRUCT_LOCK") else orig_lock.__enter__()
            return self

        def __exit__(self, *a):
            if threading.current_thread().name == "tA" and not a_released_py.is_set():
                a_released_py.set()
                assert entered_b_pg.wait(timeout=2.0)
            orig_lock.__exit__(*a)

    orig_lock = bs._SHEET_STRUCTURE_LOCK
    monkeypatch.setattr(bs, "_SHEET_STRUCTURE_LOCK", _SpyLock())
    errors = []

    def _run_a():
        try:
            bs.add_tokens("sA", 5)
        except bs.BillingCommitError:
            pass
        except Exception as exc:
            errors.append(exc)
        finally:
            if pg_struct_lock.locked():
                pg_struct_lock.release()

    def _run_b():
        try:
            bs.add_tokens("sB", 5)
        except Exception as exc:
            errors.append(exc)

    ta = threading.Thread(target=_run_a, name="tA")
    tb = threading.Thread(target=_run_b, name="tB")
    ta.start()
    tb.start()
    ta.join(timeout=5.0)
    tb.join(timeout=5.0)
    assert not ta.is_alive() and not tb.is_alive()
    assert not errors
    # First PG structure lock acquisition for sA must precede first Python lock entry
    assert order_log[0] == ("pg", "sA")
    assert order_log[1][0] == "py_enter"
    assert ws.rows == [["sB", "free", "5"]]


def test_r15_p2_toss_cancel_clear_pop_and_get_account_view(billing_env, monkeypatch):
    from src.db import image_translate_queue_pg as st
    from src.payments import toss
    from src.utils import swr

    _client, bs, store = billing_env

    # 1) cancel_payment fails closed when keys are configured-but-invalid
    monkeypatch.setenv("TOSS_CLIENT_KEY", "live_sk_swapped")
    monkeypatch.setenv("TOSS_SECRET_KEY", "live_ck_swapped")
    res = toss.cancel_payment("pk_any", "test")
    assert res["ok"] is False and res["error"] == "invalid_toss_keys" and res["sandbox"] is True

    # 2) clear_confirming_payment & pop_pending_payment fail closed when persistence unavailable in prod
    monkeypatch.setattr(bs, "_persistence_unavailable_in_prod", lambda: True)
    with pytest.raises(bs.BillingCommitError):
        bs.clear_confirming_payment(seller_id="s15", order_id="BILL-15")
    with pytest.raises(bs.BillingCommitError):
        bs.pop_pending_payment("BILL-15", seller_id="s15")
    monkeypatch.setattr(bs, "_persistence_unavailable_in_prod", lambda: False)

    # 3) pop_pending_payment keeps RAM entry if durable delete fails while PG is enabled
    bs._pending_payments["BILL-R15-POP"] = {"order_id": "BILL-R15-POP", "seller_id": "s15", "plan": "plus", "amount": 19000}
    orig_set = st.state_update
    monkeypatch.setattr(st, "state_update", lambda k, v: (_ for _ in ()).throw(RuntimeError("pg down")) if k == bs._PENDING_PREFIX + "BILL-R15-POP" else orig_set(k, v))
    with pytest.raises(bs.BillingCommitError):
        bs.pop_pending_payment("BILL-R15-POP", seller_id="s15")
    assert "BILL-R15-POP" in bs._pending_payments
    monkeypatch.setattr(st, "state_update", orig_set)

    # 4) get_account_view returns conservative free/0 on SWR/Sheets failure even when _in_memory has pro/999
    bs._in_memory["s15-view"] = {"plan": "pro", "token_balance": 999}
    monkeypatch.setattr(bs, "_SHEET_ID", "sheet-r15-view", raising=False)
    monkeypatch.setattr(swr, "get", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("sheets down")))
    assert bs.get_account_view("s15-view") == {"plan": "free", "token_balance": 0}
    monkeypatch.setattr(swr, "get", lambda *a, **kw: (_ for _ in ()).throw(swr.RecentFailure("cached failure")))
    assert bs.get_account_view("s15-view") == {"plan": "free", "token_balance": 0}


def test_r15_playwright_orders_paste_rejects_multiline_tracking_allows_multiline_memo(tmp_path):
    import json
    from playwright.sync_api import sync_playwright
    repo_root = Path(__file__).resolve().parents[1]
    js_path = repo_root / "src" / "seller_console" / "static" / "orders.js"
    js_src = js_path.read_text(encoding="utf-8")
    en_dict = json.loads((repo_root / "src" / "seller_console" / "locale" / "en" / "orders.json").read_text(encoding="utf-8"))
    # Extract cleanTrackingInput + helpers from orders.js to verify exact runtime behavior in Chromium
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.set_content('<html lang="en"><body></body></html>')
        page.add_script_tag(content=(
            "window.KGP_I18N = " + json.dumps(en_dict, ensure_ascii=False) + ";\n"
            "window.kt = function (ko, vars) {"
            " var d = window.KGP_I18N, s = (d && Object.prototype.hasOwnProperty.call(d, ko)) ? d[ko] : ko;"
            " if (s && typeof s === 'object') s = s.other || ko;"
            " return vars ? String(s).replace(/\\{(\\w+)\\}/g, function (m, k) { return (k in vars) ? vars[k] : m; }) : s;"
            " };"
        ))
        start = js_src.index("function unwrapPasteCell(")
        end = js_src.index("\n// Only a complete batch may advance to dispatch.", start)
        page.add_script_tag(content=js_src[start:end])
        res = page.evaluate("""() => {
            let errMsg = "";
            try { cleanTrackingInput('"1234567890\\n0987654321"'); } catch (e) { errMsg = e.message; }
            let tabErr = "";
            try { cleanTrackingInput('"12345\\t67890"'); } catch (e) { tabErr = e.message; }
            const okNum = cleanTrackingInput('1234 5678-90');
            const parsed = parseTrackingPaste('ORD-1\\t1234567890\\t"line1\\nline2 memo"');
            const enCsvItems = trackingItems(
                [{ orderId: "ORD-1", marketplace: "smartstore" }],
                "Order no.\\tCourier\\tTracking number\\nORD-1\\tCJ대한통운\\t1234-5678-90",
                "",
                []
            );
            let dupOrderErr = "";
            try { classifyTrackingHeader(["Order no.", "Order ID", "Courier", "Tracking number"]); } catch (e) { dupOrderErr = e.message; }
            return { errMsg, tabErr, okNum, parsed, enCsvItems, dupOrderErr };
        }""")
        browser.close()
    assert res["errMsg"] == "Check the tracking number format."
    assert res["tabErr"] == "Check the tracking number format."
    assert res["okNum"] == "1234567890"
    assert len(res["parsed"]) == 1
    assert res["parsed"][0][2] == '"line1\nline2 memo"'
    assert res["enCsvItems"] == [{"order_id": "ORD-1", "marketplace": "smartstore", "courier": "CJ대한통운", "tracking_no": "1234567890"}]
    assert res["dupOrderErr"] == "There are multiple order number columns. Keep only the one you need."


@pytest.mark.parametrize("concurrent", [True, False])
def test_sheet_retry_uses_committed_balance_after_failed_recovery(billing_env, monkeypatch, concurrent):
    _, bs, store = billing_env
    sid = "recovery-balance"
    key = bs._ACCOUNT_PREFIX + sid
    ws = _Round10WS(sid, "free", "5")
    monkeypatch.setattr(bs, "_SHEET_ID", "recovery")
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)
    failed = False

    def fail_commit(_, staged):
        nonlocal failed
        if not failed and staged[key].get("token_balance") == 15:
            failed = True
            if concurrent:
                store[key] = {"plan": "free", "token_balance": 12}
                ws.rows[0][2] = "12"
            return True
        return False

    update = ws.update_cell

    def flaky_update(r, c, value):
        if failed and not concurrent and value == "5":
            raise TimeoutError("sheet restore unavailable")
        update(r, c, value)

    monkeypatch.setattr(ws, "update_cell", flaky_update)
    _install_tx_pg(monkeypatch, store, fail_commit_on_call=fail_commit)
    with pytest.raises(bs.BillingCommitError):
        bs.add_tokens(sid, 10)
    assert ws.rows[0][2] == ("12" if concurrent else "15")
    assert bs.get_account(sid)["token_balance"] == (12 if concurrent else 5)
    expected = 22 if concurrent else 15
    assert bs.add_tokens(sid, 10)["token_balance"] == expected
    assert store[key]["token_balance"] == expected
    assert ws.rows == [[sid, "free", str(expected)]]


def test_uncommitted_plan_and_termination_are_not_published(billing_env, monkeypatch):
    _, bs, store = billing_env
    sid, oid = "receipt-isolation", "BILL-ISOLATION"
    ws = _Round10WS(sid, "free", "7")
    monkeypatch.setattr(bs, "_SHEET_ID", "recovery")
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)
    store[bs._ACCOUNT_PREFIX + sid] = {"plan": "free", "token_balance": 7}
    store[bs._LEDGER_PREFIX + sid] = {"last_applied_plan": "free"}
    _install_tx_pg(monkeypatch, store, fail_commit_on_call=lambda n, _: n == 1)
    with pytest.raises(bs.BillingCommitError):
        with bs._with_pg_seller_lock(sid):
            bs._save(sid, {"plan": "pro", "token_balance": 7}, only_plan=True)
            assert ws.rows[0][1] == "pro"
            assert not bs.is_unlimited(sid)
            bs._cache_payment(bs._terminated_payments, oid, {"seller_id": sid})
            assert oid not in bs._terminated_payments
    assert ws.rows == [[sid, "free", "7"]]
    assert oid not in bs._terminated_payments


def test_recovery_does_not_write_another_sellers_row(billing_env, monkeypatch):
    _, bs, _ = billing_env
    ws = _Round10WS("other", "free", "7")
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)
    bs._direct_revert_sheet_cells("gone", fallback_row=2, plan_col_1based=2, old_plan="pro")
    assert not ws.writes


@pytest.mark.parametrize("committed", [True, False])
def test_first_token_mirror_preserves_only_ledger_backed_plan(billing_env, monkeypatch, committed):
    _, bs, store = billing_env
    sid = "first-token-mirror"
    ws = _Round10WS(sid, "pro", "5")
    monkeypatch.setattr(bs, "_SHEET_ID", "recovery")
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)
    if committed:
        store[bs._LEDGER_PREFIX + sid] = {"last_applied_seq": 1, "last_applied_plan": "pro"}
    _install_tx_pg(monkeypatch, store)
    bs.add_tokens(sid, 10)
    assert store[bs._ACCOUNT_PREFIX + sid]["plan"] == ("pro" if committed else "free")
    assert bs.is_unlimited(sid) is committed


@pytest.mark.parametrize("action", ["terminate", "apply"])
def test_receipt_commit_failure_does_not_publish_state(billing_env, monkeypatch, action):
    _, bs, store = billing_env
    sid, oid = "rollback-action", "BILL-TRANSACTION-FAIL"
    bs.record_confirmed_payment(
        seller_id=sid, plan="pro", order_id=oid, amount=49000,
        payment_key="pk_transaction_fail", live=True, strict=True,
    )
    ws = _Round10WS(sid, "free", "7")
    monkeypatch.setattr(bs, "_SHEET_ID", "recovery")
    monkeypatch.setattr(bs, "_get_worksheet", lambda: ws)
    _install_tx_pg(monkeypatch, store, fail_commit_on_call=lambda n, _: n == 1)
    with pytest.raises((bs.BillingCommitError, bs.BillingTerminationPersistError)):
        if action == "terminate":
            bs.mark_payment_terminated(seller_id=sid, order_id=oid)
        else:
            bs.mark_confirmed_applied(oid, seller_id=sid)
    assert ws.rows == [[sid, "free", "7"]]
    assert oid not in bs._terminated_payments
    assert not store[bs._CONFIRMED_PREFIX + oid].get("applied")
    assert not (bs.get_confirmed_payment(oid, seller_id=sid) or {"applied": True}).get("applied")


def test_pending_expiration_cannot_remove_replacement(billing_env, monkeypatch):
    from src.db import image_translate_queue_pg as state

    _, bs, store = billing_env
    sid, oid = "pending-owner", "BILL-EXPIRED-SWAP"
    key = bs._PENDING_PREFIX + oid
    active = bs.create_pending_payment(seller_id=sid, order_id=oid, plan="plus", amount=19000)
    expired = {**active, "created_at": "2020-01-01T00:00:00+00:00"}
    store[key] = expired
    for other in ("pending-other", "", None):
        assert bs.get_pending_payment_strict(oid, seller_id=other) is None
        assert bs.pop_pending_payment(oid, seller_id=other) is None
        assert store[key] == expired
    update = state.state_update

    def replace_before_lock(k, fn):
        assert k == key
        store[k] = active
        return update(k, fn)

    monkeypatch.setattr(state, "state_update", replace_before_lock)
    assert bs.get_pending_payment_strict(oid, seller_id=sid) is None
    assert store[key] == active
    assert bs.get_pending_payment_strict(oid, seller_id=sid) == active


def test_pending_retry_cannot_change_checkout(billing_env):
    _, bs, store = billing_env
    args = dict(seller_id="owner", order_id="BILL-IMMUTABLE", plan="plus", amount=19000, live=True)
    original = bs.create_pending_payment(**args)
    for change in ({"seller_id": "other"}, {"amount": 1}, {"plan": "pro"}, {"live": False}):
        with pytest.raises(bs.BillingCommitError):
            bs.create_pending_payment(**{**args, **change})
        assert store[bs._PENDING_PREFIX + args["order_id"]] == original
