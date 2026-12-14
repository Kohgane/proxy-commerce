from copy import deepcopy
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from src.seller_console.smartstore_orders import fetch, normalize
from src.seller_console.orders.models import OrderStatus

START = datetime(2026, 12, 1, tzinfo=timezone.utc)


def row(ident='101'):
    return {'productOrderId': ident, 'content': {
        'order': {'orderId': '100', 'orderDate': '2026-12-01T10:00:00+09:00',
                  'paymentDate': '2026-12-01T10:01:00+09:00', 'ordererName': '홍길동',
                  'ordererTel': '01012345678'},
        'productOrder': {'productOrderId': ident, 'productOrderStatus': 'PAYED', 'placeOrderStatus': 'OK',
                         'productId': '1', 'productName': 'test', 'quantity': 2, 'remainQuantity': 1,
                         'totalPaymentAmount': 10000, 'remainPaymentAmount': 5000, 'unitPrice': 5000,
                         'deliveryFeeAmount': 3000, 'shippingAddress': {'baseAddress': '서울시 강남구 테스트로 1'}}}}


def response(rows, page=1, more=False):
    r = MagicMock()
    r.json.return_value = {'data': {'contents': rows, 'pagination': {'page': page, 'size': 300, 'hasNext': more}}}
    return r


def test_product_order_identity_masking_remaining_amount_and_utc():
    order = normalize(row())
    assert order.order_id == '101' and order.status == OrderStatus.PREPARING
    assert order.placed_at == datetime(2026, 12, 1, 1)
    assert order.total_krw == 5000 and order.shipping_fee_krw == 3000
    assert order.items[0].qty == 1
    assert order.buyer_phone_masked == '*******5678'
    assert order.buyer_address_masked == '서울시 강남구 ***'
    assert order.raw == {}


def test_pagination_and_inclusive_day_boundary_deduplication():
    first, second = row(), row('102')
    request = MagicMock(side_effect=[response([first], more=True), response([second], page=2),
                                    response([second])])
    orders = fetch(request, 'https://api.commerce.naver.com', 'test', START, START + timedelta(days=2))
    assert [o.order_id for o in orders] == ['101', '102']  # same parent, separate product orders
    calls = request.call_args_list
    assert calls[0].args == ('GET', 'https://api.commerce.naver.com/external/v1/pay-order/seller/product-orders')
    assert [c.kwargs['params']['page'] for c in calls] == [1, 2, 1]
    assert calls[2].kwargs['params']['from'] == calls[0].kwargs['params']['to']
    assert calls[0].kwargs['params']['quantityClaimCompatibility'] == 'true'


def test_valid_empty_window():
    assert fetch(MagicMock(return_value=response([])), 'https://test', 'test', START, START + timedelta(days=1)) == []


@pytest.mark.parametrize('field,value', [('productOrderId', 'different'), ('productOrderStatus', 'UNKNOWN'),
                                       ('quantity', True), ('remainQuantity', -1), ('remainQuantity', 3),
                                       ('remainPaymentAmount', '5000'), ('unitPrice', -1),
                                       ('claimStatus', 'UNKNOWN')])
def test_invalid_order_fails(field, value):
    raw = row()
    raw['content']['productOrder'][field] = value
    with pytest.raises((ValueError, KeyError)):
        normalize(raw)


def test_timezone_is_required_for_upstream_date():
    raw = row()
    raw['content']['order']['orderDate'] = '2026-12-01T10:00:00'
    with pytest.raises(ValueError):
        normalize(raw)


def test_future_or_excessive_range_never_calls_network():
    for start, end in [(START, START), (START, START - timedelta(days=1)), (START, START + timedelta(days=32))]:
        request = MagicMock()
        with pytest.raises(ValueError):
            fetch(request, 'https://test', 'test', start, end)
        request.assert_not_called()


@pytest.mark.parametrize('failure', ['http', 'shape', 'repeated_page', 'duplicate', 'conflict'])
def test_later_page_or_day_failure_never_upserts(monkeypatch, failure):
    from tests.test_order_read_failures import service
    from src.seller_console.market_adapters import smartstore_adapter as mod
    monkeypatch.setattr(mod, '_api_active', lambda: True)
    monkeypatch.setattr(mod, '_dry_run', lambda: False)
    monkeypatch.setattr(mod, '_get_access_token', lambda: 'test')
    first = row()
    second = response([row('102')], page=2)
    if failure == 'http':
        second.raise_for_status.side_effect = RuntimeError('private details')
    elif failure == 'shape':
        second.json.return_value = {}
    elif failure == 'repeated_page':
        second = response([row('102')], page=1)
    elif failure == 'duplicate':
        second = response([first], page=2)
    elif failure == 'conflict':
        changed = deepcopy(first)
        changed['content']['productOrder']['remainPaymentAmount'] = 4000
        second = response([changed], page=2)
    monkeypatch.setattr(mod, 'relay_request', MagicMock(side_effect=[response([first], more=True), second]))
    svc = service(mod.SmartStoreAdapter())
    result = svc.sync_one('smartstore', since=datetime.now(timezone.utc) - timedelta(hours=1))
    assert result['status'] == 'fail' and 'private' not in result['error']
    svc.sheets.bulk_upsert.assert_not_called()


def test_request_budget_is_bounded():
    counter = 0
    def request(*args, **kwargs):
        nonlocal counter
        counter += 1
        return response([row(str(counter))], page=counter, more=True)
    with pytest.raises(ValueError, match='budget'):
        fetch(request, 'https://test', 'test', START, START + timedelta(hours=1))
    assert counter == 100
