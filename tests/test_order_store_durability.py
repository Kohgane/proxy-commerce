"""A configured database outage must not turn an order sync into memory success."""
from unittest.mock import MagicMock
import pytest
from src.db import pg
from src.seller_console.orders import sheets_adapter as storage


@pytest.mark.parametrize('configured,deployed', [(True,False),(False,True),(True,True)])
def test_outage_never_falls_back(monkeypatch, configured, deployed):
    monkeypatch.setattr(pg,'pg_enabled',lambda:False)
    monkeypatch.setattr(pg,'db_url',lambda:'postgresql://test' if configured else '')
    monkeypatch.setattr(pg,'is_deployed',lambda:deployed)
    memory = MagicMock(); monkeypatch.setattr(storage,'_MEM',memory)
    with pytest.raises(RuntimeError, match='임시 메모리'):
        storage.OrderSheetsAdapter().bulk_upsert([])
    memory.upsert_rows.assert_not_called()


def test_schema_error_is_sanitized_and_never_saved(monkeypatch):
    monkeypatch.setattr(pg,'pg_enabled',lambda:True)
    def fail(): raise RuntimeError('private database password')
    monkeypatch.setattr(pg,'init_schema',fail)
    with pytest.raises(RuntimeError) as error: storage._order_backend()
    assert 'password' not in str(error.value)


def test_local_dev_memory_and_operator_fields(monkeypatch):
    monkeypatch.setattr(pg,'pg_enabled',lambda:False)
    monkeypatch.setattr(pg,'db_url',lambda:'')
    monkeypatch.setattr(pg,'is_deployed',lambda:False)
    memory = storage._InMemoryOrders(); monkeypatch.setattr(storage,'_MEM',memory)
    assert storage._order_backend() is memory
    memory.upsert_rows([{'order_id':'1','marketplace':'coupang','status':'paid',
        'notes':'[소싱완료]','source_url':'https://example.com/source','landed_cost_krw':'7000','user_id':'owner'}])
    update = {'order_id':'1','marketplace':'coupang','status':'shipped',
              'notes':'','landed_cost_krw':'','user_id':''}
    assert memory.upsert_rows([update]) == 0
    assert memory.all_row_dicts()[0]['status'] == 'paid'
    assert memory.upsert_rows([{**update, 'user_id':'owner'}]) == 1
    row = memory.all_row_dicts()[0]
    assert row['status'] == 'shipped' and row['notes'] == '[소싱완료]'
    assert row['source_url'] == 'https://example.com/source'
    assert row['landed_cost_krw'] == '7000' and row['user_id'] == 'owner'


@pytest.mark.parametrize("market", ["coupang", "smartstore"])
@pytest.mark.parametrize("status", ["new", "paid", "preparing"])
@pytest.mark.parametrize("previous,number", [("shipped", ""), ("delivered", "001"), ("split_hold", "001")])
def test_pending_sync_cannot_reopen_fulfilled_order(market, status, previous, number):
    db = storage._InMemoryOrders()
    original = dict(order_id="1", marketplace=market, status=previous, tracking_no=number)
    db.upsert_rows([original])
    assert db.upsert_rows([{**original, "status": status, "tracking_no": "", "_release_hold": previous}]) == 0
    assert db.all_row_dicts() == [original]


@pytest.mark.parametrize("market", ["coupang", "smartstore"])
def test_delivery_and_tracking_correction_and_claims_still_sync(market):
    db = storage._InMemoryOrders()
    row = dict(order_id="1", marketplace=market, status="shipped", tracking_no="001", courier="CJ", shipped_at="2026-12-01")
    db.upsert_rows([row])
    assert db.upsert_rows([{**row, "status": "delivered", "tracking_no": "", "courier": "", "shipped_at": ""}]) == 1
    assert db.all_row_dicts() == [{**row, "status": "delivered"}]
    for status in ("delivered", "refund_requested", "returned", "exchanged", "canceled"):
        revised = {**row, "status": status, "tracking_no": "002", "courier": "new"}
        assert db.upsert_rows([revised]) == 1
        assert db.all_row_dicts() == [revised]
    # 발송 전 취소 요청이 철회된 경우
    db.upsert_rows([dict(order_id="2", marketplace=market, status="refund_requested")])
    assert db.upsert_rows([dict(order_id="2", marketplace=market, status="paid")]) == 1


def test_legacy_migration_cannot_claim_seller_or_release_hold(monkeypatch):
    from scripts import migrate_to_supabase as migration
    from src.db import orders_pg

    row = dict(order_id="1", marketplace="coupang", status="preparing", user_id="seller", _release_hold="split_hold")
    monkeypatch.setattr(migration, "_sheet_order_rows", lambda: [row])
    cur = MagicMock(rowcount=0)
    cur.fetchone.return_value = (1,)
    assert migration.migrate_orders(cur) == (1, 0, 1)
    sql, args = cur.execute.call_args_list[0].args
    assert "COALESCE(orders.tracking_no" in sql and "COALESCE(orders.user_id" in sql
    assert args[orders_pg._INSERT_COLS.index("user_id")] == ""
    assert args[-2] is None and set(args[-1]) == {"shipped", "delivered"}
