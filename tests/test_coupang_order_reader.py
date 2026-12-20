"""v5 contract, complete pagination, precise money and no partial order upserts."""
import copy
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import MagicMock

import pytest

from src.seller_console.orders import coupang_reader as reader

START = datetime(2026, 12, 12, 15, tzinfo=timezone.utc)
END = datetime(2026, 12, 13, 15, tzinfo=timezone.utc)


def money(n):
    return {'currencyCode': 'KRW', 'units': n, 'nanos': 0}


def order(oid=100, box=200, status='ACCEPT'):
    return {'orderId': oid, 'shipmentBoxId': box, 'status': status,
        'orderedAt': '2026-12-13T01:00:00.123+09:00', 'paidAt': '2026-12-13T01:01:00+09:00',
        'shippingPrice': money(3000), 'remotePrice': money(1000),
        'invoiceNumber': '', 'deliveryCompanyName': '',
        'orderItems': [{'vendorItemId': 300, 'shippingCount': 2, 'cancelCount': 0,
            'holdCountForCancel': 0, 'salesPrice': money(20000), 'orderPrice': money(40000),
            'discountPrice': money(5000), 'vendorItemName': 'Test option', 'externalVendorSkuCode': 'SKU1'}]}


def test_six_statuses_and_signed_date_query():
    calls = []
    def request(method, path, params):
        calls.append((method, path, params.copy()))
        if params['status'] == 'ACCEPT' and not params.get('nextToken'):
            return {'code': 200, 'data': [order()], 'nextToken': 'page+2'}
        if params['status'] == 'ACCEPT':
            return {'code': 200, 'data': [order(101, 201)], 'nextToken': ''}
        return {'code': 200, 'data': [], 'nextToken': None}
    rows = reader.fetch(request, 'A001', since=START, until=END)
    assert len(rows) == 2 and len(calls) == 7
    assert calls[0][1] == '/v2/providers/openapi/apis/api/v5/vendors/A001/ordersheets'
    assert calls[0][2] == {'createdAtFrom': '2026-12-13+09:00', 'createdAtTo': '2026-12-15+09:00',
                          'status': 'ACCEPT', 'maxPerPage': 50}
    assert calls[1][2]['nextToken'] == 'page+2'
    assert {c[2]['status'] for c in calls} == set(reader.STATUSES)


def test_precise_values_and_utc_storage():
    result = reader.normalize(order())
    assert result.status.value == 'paid'
    assert result.total_krw == Decimal(39000)
    assert result.shipping_fee_krw == Decimal(4000)
    assert result.items[0].unit_price_krw == 20000 and result.items[0].qty == 2
    assert result.items[0].sku == 'SKU1'
    assert result.placed_at == datetime(2026, 12, 12, 16, 0, 0, 123000)
    assert result.paid_at == datetime(2026, 12, 12, 16, 1)
    assert result.raw['shipmentBoxId'] == '200'


@pytest.mark.parametrize('state,expected', [('ACCEPT','paid'),('INSTRUCT','preparing'),
    ('DEPARTURE','shipped'),('DELIVERING','shipped'),('FINAL_DELIVERY','delivered'),('NONE_TRACKING','shipped')])
def test_actual_status_codes(state, expected):
    assert reader.normalize(order(status=state)).status.value == expected


@pytest.mark.parametrize('field,value', [('orderedAt','bad'),('paidAt',None),('status','UNKNOWN'),
                                       ('shipmentBoxId',True),('orderItems',[])])
def test_bad_order_never_gets_today_or_zero(field, value):
    row = order(); row[field] = value
    with pytest.raises((ValueError, KeyError, TypeError)):
        reader.normalize(row)


@pytest.mark.parametrize('field,value', [('salesPrice',money(1)),('orderPrice',None),
    ('discountPrice',money(40001)),('shippingCount',True),('cancelCount',3),('vendorItemName',''),
    ('salesPrice',{'currencyCode':'USD','units':20000}),('salesPrice',{'currencyCode':'KRW','units':20000,'nanos':1})])
def test_bad_item_fails_whole_order(field, value):
    row = order(); row['orderItems'][0][field] = value
    with pytest.raises((ValueError, KeyError, TypeError)):
        reader.normalize(row)


def test_duplicate_item_and_cancel_notes():
    row = order(); row['orderItems'].append(copy.deepcopy(row['orderItems'][0]))
    with pytest.raises(ValueError): reader.normalize(row)
    row = order(); row['orderItems'][0]['cancelCount'] = 1
    assert '미차감' in reader.normalize(row).notes


@pytest.mark.parametrize('second', [order(), order(100,201)])
def test_duplicate_box_or_split_order_never_overwrites(second):
    def request(*args): return {'code':200,'data':[order(),second]}
    with pytest.raises(ValueError, match='duplicate_or_split'):
        reader.fetch(request,'A001',since=START,until=END)


def test_failure_on_later_page_never_returns_first_page():
    request = MagicMock(side_effect=[{'code':200,'data':[order()],'nextToken':'next'}, {'code':500,'data':[]}])
    with pytest.raises(ValueError): reader.fetch(request,'A001',since=START,until=END)
    assert request.call_count == 2


def test_cycle_page_limit_and_no_status_guess():
    request = MagicMock(side_effect=[{'code':200,'data':[order()],'nextToken':'same'},
                                    {'code':200,'data':[order(101,201)],'nextToken':'same'}])
    with pytest.raises(ValueError, match='pagination'):
        reader.fetch(request,'A001',since=START,until=END)
    with pytest.raises(ValueError, match='page_limit'):
        reader.fetch(lambda *a:{'code':200,'data':[]},'A001',since=START,until=END,max_pages=1)
    with pytest.raises(ValueError, match='changed'):
        reader.fetch(lambda *a:{'code':200,'data':[order(status='DEPARTURE')]},'A001',since=START,until=END)


def test_window_limits_before_network_and_exact_filter():
    request = MagicMock()
    with pytest.raises(ValueError): reader.fetch(request,'A',since='2024-01-01',until=END)
    request.assert_not_called()
    early = order(); early['orderedAt'] = '2026-12-13T00:01:00+09:00'
    request.side_effect = [{'code':200,'data':[early]}] + [{'code':200,'data':[]}]*5
    assert reader.fetch(request,'A',since=START.replace(hour=16),until=END) == []


def test_adapter_uses_one_attempt_and_keeps_signature_query_identical(monkeypatch):
    from urllib.parse import urlencode
    from src.seller_console.market_adapters import coupang_adapter as mod
    for key in ('COUPANG_VENDOR_ID','COUPANG_ACCESS_KEY','COUPANG_SECRET_KEY'):
        monkeypatch.setenv(key,'test')
    monkeypatch.setenv('ADAPTER_DRY_RUN','0')
    sign, request = MagicMock(return_value={}), MagicMock()
    request.return_value.json.return_value = {'code':200,'data':[]}
    monkeypatch.setattr(mod,'_hmac_sign',sign); monkeypatch.setattr(mod,'relay_request',request)
    assert mod.CoupangAdapter().fetch_orders_unified(since=START,until=END) == []
    assert request.call_count == 6
    for signed, sent in zip(sign.call_args_list,request.call_args_list):
        assert signed.args[2] == urlencode(sent.kwargs['params'])
        assert sent.kwargs['retries'] == 0


def test_invalid_second_row_prevents_any_store_write(monkeypatch):
    from src.seller_console.market_adapters.coupang_adapter import CoupangAdapter
    from src.seller_console.orders.sync_service import OrderSyncService
    good, bad = order(), order(101,201); bad['orderItems'][0]['orderPrice'] = None
    adapter = CoupangAdapter()
    monkeypatch.setattr(adapter,'fetch_orders',lambda **kw:[good,bad])
    service = OrderSyncService.__new__(OrderSyncService)
    service.viewer = None; service.adapters = {'coupang':adapter}; service.sheets = MagicMock()
    result = service.sync_one('coupang',since=START)
    assert result['status'] == 'fail'
    service.sheets.bulk_upsert.assert_not_called()


def test_pending_scan_includes_split_once_and_skips_invoiced(monkeypatch):
    from src.seller_console.orders import pending_scan
    source = MagicMock()
    def read(method, path, params):
        assert method == "GET"
        if params["status"] == "DEPARTURE":
            return {"code": 200, "data": [order(106, 207, "DEPARTURE"), order(107, 208, "DEPARTURE")]}
        if params["status"] != "ACCEPT":
            return {"code": 200, "data": []}
        canceled = order(105, 205)
        canceled["orderItems"][0]["holdCountForCancel"] = 1
        return {"code": 200, "data": [order(), order(100, 201), order(100, 202),
                                       dict(order(101, 203), invoiceNumber="123"), order(104, 204), canceled, order(106, 206)]}
    def fetch(created_at_from, created_at_to, box_group):
        return reader.fetch(read, "A", since=created_at_from, until=created_at_to,
                            box_group=box_group, split_ids=set())
    source.fetch_orders.side_effect = fetch
    rows = pending_scan._read(source, START, END)
    assert [r["id"] for r in rows] == ["100", "104", "105", "106"]
    assert rows[3]["review"] and "2상자" in rows[3]["status"]
    assert rows[0]["review"] and "3상자" in rows[0]["status"] and "quantity" not in rows[0]
    assert rows[1]["quantity"] == 2 and not rows[1]["review"]
    assert rows[2]["review"] and "취소" in rows[2]["status"]


def test_scan_ranges_and_incomplete_accounts(monkeypatch):
    from src.seller_console.orders import pending_scan as scan
    from datetime import timedelta
    good, bad = MagicMock(), MagicMock()
    good.fetch_orders.return_value = []
    bad.fetch_orders.side_effect = RuntimeError("private")
    first, second = scan.LABELS["coupang"]
    sources = [(first, "a", good), (second, "b", bad)]
    monkeypatch.setattr(scan, "linked", lambda _: sources)
    anchor = None
    for index in range(4):
        result = scan.scan(index, anchor)
        anchor = result["anchor"]
        assert not result["ok"] and result["failed"] == [second]
        assert result["stores"] == {first: []} and "private" not in str(result)
    windows = [c.kwargs for c in good.fetch_orders.call_args_list]
    assert all(w["box_group"] == "pending" for w in windows)
    for newer, older in zip(windows, windows[1:]):
        assert newer["created_at_from"] == older["created_at_to"]
    assert (windows[0]["created_at_from"] - windows[-1]["created_at_from"]) == timedelta(days=84)
    sources.pop()
    assert scan.scan(0)["failed"] == [second]
    sources.append((second, "a", good))
    with pytest.raises(RuntimeError):
        scan.scan(0)
    for index in (-1, 4, True, "1", None, 1):
        with pytest.raises(ValueError):
            scan.scan(index)

@pytest.mark.parametrize("history", [TimeoutError("private"), [order(100, 200, "DEPARTURE")]])
def test_shipment_history_failure_preserves_pending_without_claiming_complete(monkeypatch, history):
    from src.seller_console.orders import pending_scan as scan
    first, second = scan.LABELS["coupang"]
    source, empty = MagicMock(), MagicMock()
    source.fetch_orders.side_effect = [[order()], history]
    empty.fetch_orders.return_value = []
    monkeypatch.setattr(scan, "linked", lambda _: [(first, "a", source), (second, "b", empty)])
    result = scan.scan(0)
    assert not result["ok"] and result["unchecked"] == [first] and not result["failed"]
    row, = result["stores"][first]
    assert row["id"] == "100" and row["review"] and "미확인" in row["status"]
    assert "quantity" not in row and "private" not in str(result)
    assert empty.fetch_orders.call_count == 1
