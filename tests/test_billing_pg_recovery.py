"""Exercise the real PostgreSQL transaction boundary without calling Toss or Google."""
import os
from urllib.parse import urlparse
from uuid import uuid4

import pytest

from src.db import image_translate_queue_pg as state, pg
from src.seller_console import billing_store as billing


@pytest.fixture
def seller(monkeypatch):
    url = os.getenv("TEST_DATABASE_URL") or os.getenv("DATABASE_URL") or ""
    if urlparse(url).hostname not in ("localhost", "127.0.0.1", "::1"):
        pytest.skip("requires a local PostgreSQL test database")
    for name in ("DATABASE_URL", "DATABASE_URL_DIRECT", "SUPABASE_DB_URL"):
        monkeypatch.setenv(name, url)
    monkeypatch.setenv("TOSS_CLIENT_KEY", "live_ck_ready")
    monkeypatch.setenv("TOSS_SECRET_KEY", "live_sk_ready")
    pg.reset_state()
    assert pg.pg_enabled()
    pg.init_schema()
    sid = uuid4().hex
    billing.clear_memory()
    monkeypatch.setattr(billing, "_SHEET_ID", None)
    try:
        yield sid
    finally:
        billing.clear_memory()
        pg.reset_state()


@pytest.mark.parametrize("applied", [False, True])
def test_termination_and_replay_after_cache_loss(seller, applied):
    oid = "BILL-" + seller
    billing.record_confirmed_payment(
        seller_id=seller, plan="pro", order_id=oid, amount=49000,
        payment_key="pk_local_fixture", live=True, strict=True,
    )
    if applied:
        billing.apply_confirmed_payment(oid, seller_id=seller)
        billing.clear_memory()
        billing.apply_confirmed_payment(oid, seller_id=seller)
    billing.mark_payment_terminated(seller_id=seller, order_id=oid)
    billing.clear_memory()
    assert billing.recover_unapplied_plan(seller) is None
    assert billing.is_unlimited(seller) is applied
    assert billing.get_confirmed_payment(oid, seller_id=uuid4().hex) is None
    receipt = billing.get_confirmed_payment(oid, seller_id=seller)
    if applied:
        assert receipt["applied"] is True
    else:
        assert receipt is None
        assert billing.get_terminated_payment(oid, seller_id=seller)["status"] == "CANCELED"


def test_sql_abort_after_sheet_write_then_retry(seller, monkeypatch):
    from tests.test_launch_readiness_0101 import _Round10WS

    sheet = _Round10WS(seller, "free", "5")
    monkeypatch.setattr(billing, "_SHEET_ID", "local-test")
    monkeypatch.setattr(billing, "_get_worksheet", lambda: sheet)
    update = state.state_update_in_tx
    attempted = []

    def abort_after_write(cur, key, fn):
        result = update(cur, key, fn)
        if key == billing._ACCOUNT_PREFIX + seller and sheet.rows[0][2] == "15":
            attempted.append(key)
            cur.execute("SELECT 1 / 0")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(state, "state_update_in_tx", abort_after_write)
        with pytest.raises(billing.BillingCommitError):
            billing.add_tokens(seller, 10)
    assert attempted == [billing._ACCOUNT_PREFIX + seller]
    assert sheet.rows == [[seller, "free", "5"]]
    billing.clear_memory()
    assert billing.get_account(seller)["token_balance"] == 5
    billing.add_tokens(seller, 10)
    assert sheet.rows == [[seller, "free", "15"]]
    assert state.state_get_fresh(billing._ACCOUNT_PREFIX + seller)["token_balance"] == 15


def test_other_seller_cannot_replace_or_terminate_receipt(seller):
    oid = "BILL-" + seller
    other = uuid4().hex
    payment = dict(plan="pro", order_id=oid, amount=49000,
                   payment_key="pk_local_fixture", live=True, strict=True)
    billing.record_confirmed_payment(seller_id=seller, **payment)
    billing.clear_memory()
    assert billing.get_confirmed_payment(oid, seller_id=other) is None
    with pytest.raises(billing.BillingCommitError):
        billing.record_confirmed_payment(seller_id=other, **payment)
    with pytest.raises(billing.BillingCommitError):
        billing.mark_payment_terminated(seller_id=other, order_id=oid)
    billing.clear_memory()
    assert billing.get_confirmed_payment(oid, seller_id=seller)["seller_id"] == seller
    billing.apply_confirmed_payment(oid, seller_id=seller)
    assert billing.is_unlimited(seller)
    assert not billing.is_unlimited(other)


def test_simultaneous_first_receipt_has_one_owner(seller):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    oid = "BILL-" + seller
    start = Barrier(2)

    def record(sid):
        start.wait(timeout=5)
        try:
            billing.record_confirmed_payment(
                seller_id=sid, plan="pro", order_id=oid, amount=49000,
                payment_key="pk_local_fixture", live=True, strict=True,
            )
        except billing.BillingCommitError:
            return False
        return True

    sellers = [seller, uuid4().hex]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(record, sellers))
    assert results.count(True) == 1
    billing.clear_memory()
    for sid, expected in zip(sellers, results):
        assert bool(billing.get_confirmed_payment(oid, seller_id=sid)) is expected
        ledger = state.state_get_fresh(billing._LEDGER_PREFIX + sid) or {}
        assert (oid in ledger.get("receipts", {})) is expected


def test_pending_owner_and_single_consumer(seller):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    oid = "BILL-" + seller
    payment = dict(order_id=oid, plan="plus", amount=19000, live=True)
    def last_write():
        with pg.query() as cur:
            cur.execute("SELECT updated_at FROM app_state WHERE key=%s", (billing._PENDING_PREFIX + oid,))
            return cur.fetchone()[0]

    original = billing.create_pending_payment(seller_id=seller, **payment)
    created = last_write()
    other = uuid4().hex
    with pytest.raises(billing.BillingCommitError):
        billing.create_pending_payment(seller_id=other, **payment)
    assert billing.get_pending_payment_strict(oid, seller_id=other) is None
    assert billing.pop_pending_payment(oid, seller_id=other) is None
    assert billing.create_pending_payment(seller_id=seller, **payment) == original
    assert last_write() == created
    start = Barrier(2)

    def consume(_):
        start.wait(timeout=5)
        return billing.pop_pending_payment(oid, seller_id=seller)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(consume, range(2)))
    assert results.count(original) == results.count(None) == 1
    billing.clear_memory()
    assert billing.get_pending_payment_strict(oid, seller_id=seller) is None
    with pytest.raises(billing.BillingCommitError):
        billing.create_pending_payment(seller_id=seller, **payment)
