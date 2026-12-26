"""tests/test_v45_supabase_stage3.py — 이관 3단계: orders(주문·정산 파생) → Postgres.

SheetsOrderAdapter가 pg_enabled면 orders_pg로 위임. (order_id,marketplace) upsert·필터·운송장/상태
갱신·KPI. 검증: upsert→재시작 유지·중복0·운송장 영속·상태 갱신·KPI 파생.
SUPABASE_DB_URL/DATABASE_URL 설정 시에만(미설정=Sheets 폴백, skip).
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from decimal import Decimal

import pytest

_PG = os.getenv("DATABASE_URL") or os.getenv("SUPABASE_DB_URL")
pytestmark = pytest.mark.skipif(not _PG, reason="DATABASE_URL 미설정 — PG 이관 테스트 skip")


@pytest.fixture
def adapter():
    import src.db.pg as pg
    pg.reset_state()
    assert pg.pg_enabled()
    pg.init_schema()
    with pg.tx() as cur:
        cur.execute("TRUNCATE orders")
    from src.seller_console.orders.sheets_adapter import OrderSheetsAdapter
    yield OrderSheetsAdapter(), pg
    pg.reset_state()


def _order(oid, mp, status, total="10000", items=None):
    from src.seller_console.orders.models import UnifiedOrder, OrderStatus, OrderLineItem
    return UnifiedOrder(order_id=oid, marketplace=mp, status=OrderStatus(status),
                        placed_at=datetime.now(timezone.utc), total_krw=Decimal(total),
                        items=items or [])


def test_option_discovery_commits_cursor_with_record_and_restarts(adapter):
    import copy
    from src.services.coupang_discovery import PostgresDiscovery, discover as parents
    from src.services.coupang_option_discovery import PostgresOptions, discover
    from src.services.percenty_takeover import Hold
    from tests.test_coupang_discovery import Clock
    from tests.test_coupang_takeover_inventory import Up, page, detail
    _, pg = adapter
    clock = Clock()
    parent_key = 'percenty:discovery:v1:coupang:gogane'
    option_key = 'percenty:option-discovery:v1:coupang:gogane'
    with pg.tx() as cur:
        cur.execute('DELETE FROM app_state WHERE key=%s OR key=%s OR key LIKE %s',
                    (parent_key, option_key, option_key + ':product:%'))
    parents(Up([page([1,2])]), PostgresDiscovery('gogane','A1'), clock=clock, sleep=clock.sleep)
    first = discover(Up([detail()]), PostgresOptions('gogane','A1'), products=1,
                     clock=clock, sleep=clock.sleep)
    assert first['processed'] == 1
    pg.reset_state()
    # A duplicate result insert must roll back the proposed cursor as well.
    with pytest.raises(Hold):
        with PostgresOptions('gogane','A1').locked() as (ids, source, state, seen, save):
            bad = copy.deepcopy(state); bad.update(cursor=2, status='complete')
            save(bad, {'seller_product_id':'1'})
    second_up = Up([detail(2,22)])
    final = discover(second_up, PostgresOptions('gogane','A1'), clock=clock, sleep=clock.sleep)
    assert final['identity_scan_complete'] and final['options'] == 2
    assert len(second_up.calls) == 1 and second_up.calls[0].endswith('/2')
    with PostgresOptions('gogane','A1').locked() as (_, _, state, seen, _):
        assert state['cursor'] == 2 and seen == {'11','22'}


def test_seller_rows_are_written_and_held_only_by_their_owner(adapter):
    a, _pg = adapter
    mine, pool = _order("OWN1", "coupang", "paid"), _order("OWN1", "coupang", "canceled")
    mine.raw["_owner"] = "seller-7"
    assert a.bulk_upsert([mine]) == 1 and a.bulk_upsert([pool]) == 0      # 오너 동기화가 셀러 행을 덮지 못한다
    row = a.find_row("OWN1", "coupang")
    assert (row["user_id"], row["status"]) == ("seller-7", "paid")
    from src.seller_console.orders.models import OrderLineItem
    line = OrderLineItem(sku="S", title="t", qty=1, unit_price_krw=Decimal("1"), options={})
    for oid in ("TAG1", "TAG2"):
        tagged = _order(oid, "coupang", "paid", items=[line])
        tagged.raw["order_account"] = "store-tag"
        assert a.bulk_upsert([tagged]) == 1
    a.bulk_upsert([_order("OWN1", "smartstore", "paid"), _order("ELSE", "coupang", "paid")])
    got = a.sync_rows("coupang", {"OWN1", "NONE"}, "store-tag")
    assert len(got) == 2 and ("OWN1", "seller-7") in {(r["order_id"], r["user_id"]) for r in got}      # 같은 가게 행은 주인마다 하나면 된다
    assert not a.mark_sync_hold({**row, "user_id": ""}, "split_hold")
    assert a.mark_sync_hold(row, "split_hold") and a.find_row("OWN1", "coupang")["status"] == "split_hold"


def test_upsert_dedup_and_persist(adapter):
    a, pg = adapter
    from src.seller_console.orders.models import OrderLineItem
    o1 = _order("ORD1", "coupang", "paid", items=[OrderLineItem(sku="S1", title="t", qty=1, unit_price_krw=Decimal("10000"), options={})])
    o2 = _order("ORD2", "smartstore", "new")
    assert a.bulk_upsert([o1, o2]) == 2
    assert a.bulk_upsert([o1]) == 1                # 같은 키 → update
    q = a.query(limit=50)
    assert len(q) == 2                             # 중복 0
    # 재시작 후에도 유지
    pg.reset_state()
    assert {o.order_id for o in a.query(limit=50)} == {"ORD1", "ORD2"}


def test_filter_and_tracking_persist(adapter):
    a, pg = adapter
    a.bulk_upsert([_order("ORD1", "coupang", "paid"), _order("ORD2", "smartstore", "new")])
    assert len(a.query(filters={"marketplace": "coupang"})) == 1
    assert a.update_tracking("ORD1", "coupang", "CJ", "999") is True
    pg.reset_state()
    got = {o.order_id: o for o in a.query(limit=50)}
    assert got["ORD1"].tracking_no == "999"
    assert (got["ORD1"].status.value if hasattr(got["ORD1"].status, "value") else got["ORD1"].status) == "shipped"


def test_status_update_and_kpi(adapter):
    a, pg = adapter
    a.bulk_upsert([_order("ORD1", "coupang", "paid"), _order("ORD2", "smartstore", "new")])
    a.update_status("ORD1", "coupang", "shipped", note="발송")
    a.update_status("ORD2", "smartstore", "preparing")
    kpi = a.kpi_summary()
    assert kpi["shipped"] == 1 and kpi["pending_ship"] == 1


def test_missing_order_update_false(adapter):
    a, _pg = adapter
    assert a.update_tracking("NOPE", "coupang", "CJ", "1") is False
    assert a.update_status("NOPE", "coupang", "shipped") is False


def test_fallback_contract_source():
    from pathlib import Path
    src = Path("src/seller_console/orders/sheets_adapter.py").read_text(encoding="utf-8")
    assert "def _pg_orders()" in src
    # PG-only 전환: 어댑터가 PG 또는 인메모리 백엔드로 위임(Sheets 제거)
    assert "_order_backend()" in src and ".upsert_rows(" in src and ".all_row_dicts()" in src
    sch = Path("src/db/schema_stage3.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS orders" in sch and "uq_orders_key" in sch


def test_sync_preserves_operator_fields_and_owner(adapter):
    a, pg = adapter
    a.bulk_upsert([_order('KEEP', 'coupang', 'paid')])
    with pg.tx() as cur:
        cur.execute("UPDATE orders SET notes=%s, source_url=%s, pcc=%s, landed_cost_krw=%s, user_id=%s WHERE order_id=%s",
                    ('[소싱완료] operator note', 'https://example.com/original', 'TEST-PCC', '7000', 'owner-test', 'KEEP'))
    assert a.bulk_upsert([_order('KEEP', 'coupang', 'shipped', total='12000')]) == 0
    pg.reset_state()
    row = a.find_row('KEEP', 'coupang')
    assert row['status'] == 'paid' and row['total_krw'] == '10000'
    assert row['notes'] == '[소싱완료] operator note'
    assert row['source_url'] == 'https://example.com/original'
    assert row['pcc'] == 'TEST-PCC' and row['landed_cost_krw'] == '7000'
    assert row['user_id'] == 'owner-test'


def test_hold_blocks_stale_writes_until_verified_sync(adapter):
    a, pg = adapter
    order = _order("BOX", "coupang", "preparing")
    assert a.bulk_upsert([order]) == 1
    assert a.update_cost("BOX", "coupang", "7000", "", viewer=None)
    assert a.mark_sync_hold(a.find_row("BOX", "coupang"), "split_hold")
    assert not a.update_tracking("BOX", "coupang", "CJGLS", "123")
    assert not a.update_status("BOX", "coupang", "paid")
    assert a.bulk_upsert([order]) == 0
    order.raw["_release_hold"] = "account_hold"
    assert a.bulk_upsert([order]) == 0
    order.raw["_release_hold"] = "split_hold"
    assert a.bulk_upsert([order]) == 1
    pg.reset_state()
    row = a.find_row("BOX", "coupang")
    assert row["status"] == "preparing" and row["landed_cost_krw"] == "7000"


@pytest.mark.parametrize("market", ["coupang", "smartstore"])
def test_late_pending_snapshot_does_not_erase_shipping(adapter, market):
    a, _ = adapter
    from src.seller_console.orders.models import OrderLineItem
    item = OrderLineItem("sku", "item", 1, 100, options={
        "shipment_box_id": "12", "cancel_count": 0, "hold_count_for_cancel": 0})
    pending = _order("LATE", market, "preparing", items=[item])
    pending.raw = {"order_account": "mine"}
    assert a.bulk_upsert([pending]) == 1
    assert a.update_tracking("LATE", market, "CJ", "001")
    protected = []
    assert a.bulk_upsert([pending], protected=protected) == 0
    assert protected == ["LATE"]
    pending.raw["order_account"] = "other"
    assert a.bulk_upsert([pending], protected=protected) == 0
    assert protected == ["LATE"]
    assert a.query()[0].tracking_no == "001"
    delivered = _order("LATE", market, "delivered")
    assert a.bulk_upsert([delivered]) == 1
    assert a.query()[0].tracking_no == "001"
    delivered.tracking_no = "002"
    assert a.bulk_upsert([delivered]) == 1
    assert a.query()[0].tracking_no == "002"
