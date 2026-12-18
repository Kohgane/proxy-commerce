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
