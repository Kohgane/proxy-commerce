"""Read product orders using Naver's documented conditional query API.

https://apicenter.commerce.naver.com/docs/commerce-api/current/seller-get-product-orders-with-conditions-pay-order-seller
https://apicenter.commerce.naver.com/docs/commerce-api/current/schemas/상품-주문-정보-구조체
Each unified row uses productOrderId, not the shared parent orderId.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import re

from .orders.models import OrderLineItem, OrderStatus, UnifiedOrder, mask_name


def utc(value):
    if not isinstance(value, datetime):
        raise ValueError('invalid date')
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def timestamp(value):
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise ValueError('upstream date has no offset')
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def number(value, minimum=0):
    if type(value) is not int or value < minimum:
        raise ValueError('invalid integer')
    return value


def normalize(row):
    content = row['content']
    order, product = content['order'], content['productOrder']
    ident = row['productOrderId']
    if (not isinstance(ident, str) or not re.fullmatch(r'[0-9]{1,30}', ident)
            or product['productOrderId'] != ident):
        raise ValueError('product order identity mismatch')
    status = {'PAYMENT_WAITING': OrderStatus.NEW, 'PAYED': OrderStatus.PAID,
              'DELIVERING': OrderStatus.SHIPPED, 'DELIVERED': OrderStatus.DELIVERED,
              'PURCHASE_DECIDED': OrderStatus.DELIVERED, 'EXCHANGED': OrderStatus.EXCHANGED,
              'CANCELED': OrderStatus.CANCELED, 'RETURNED': OrderStatus.RETURNED,
              'CANCELED_BY_NOPAYMENT': OrderStatus.CANCELED}[product['productOrderStatus']]
    if status == OrderStatus.PAID and product.get('placeOrderStatus') == 'OK':
        status = OrderStatus.PREPARING
    claim = product.get('claimStatus')
    if claim in ('CANCEL_REQUEST', 'CANCELING', 'RETURN_REQUEST', 'ADMIN_CANCELING'):
        status = OrderStatus.REFUND_REQUESTED
    elif claim in ('EXCHANGE_REQUEST', 'EXCHANGE_REDELIVERING'):
        status = OrderStatus.EXCHANGED
    elif claim in ('COLLECTING', 'COLLECT_DONE'):
        if product.get('claimType') == 'EXCHANGE':
            status = OrderStatus.EXCHANGED
        elif product.get('claimType') == 'RETURN':
            status = OrderStatus.REFUND_REQUESTED
        else:
            raise ValueError('unsupported collection claim')
    elif claim and claim not in ('CANCEL_DONE', 'ADMIN_CANCEL_DONE', 'RETURN_DONE', 'EXCHANGE_DONE',
                                 'CANCEL_REJECT', 'ADMIN_CANCEL_REJECT', 'RETURN_REJECT', 'EXCHANGE_REJECT',
                                 'PURCHASE_DECISION_HOLDBACK', 'PURCHASE_DECISION_REQUEST',
                                 'PURCHASE_DECISION_HOLDBACK_RELEASE'):
        raise ValueError('unknown claim status')
    quantity = number(product.get('remainQuantity', product['quantity']))
    if quantity > number(product['quantity']) or (quantity == 0 and status not in
            (OrderStatus.CANCELED, OrderStatus.RETURNED, OrderStatus.EXCHANGED, OrderStatus.REFUND_REQUESTED)):
        raise ValueError('invalid remaining quantity')
    amount = number(product.get('remainPaymentAmount', product['totalPaymentAmount']))
    delivery = content.get('delivery') or {}
    address = product.get('shippingAddress') or {}
    phone = str(order.get('ordererTel') or '')
    address_parts = str(address.get('baseAddress') or '').split()
    return UnifiedOrder(
        order_id=ident, marketplace='smartstore', status=status,
        placed_at=timestamp(order['orderDate']),
        paid_at=timestamp(order['paymentDate']) if order.get('paymentDate') else None,
        buyer_name_masked=mask_name(str(order.get('ordererName') or '')),
        buyer_phone_masked=re.sub(r'\d', '*', phone[:-4]) + phone[-4:] if len(phone) > 4 else '****',
        buyer_address_masked=' '.join(address_parts[:2]) + ' ***' if len(address_parts) >= 2 else '***',
        total_krw=Decimal(amount), shipping_fee_krw=Decimal(number(product.get('deliveryFeeAmount', 0))),
        items=[OrderLineItem(sku=str(product.get('optionManageCode') or product.get('sellerProductCode') or product['productId']),
                             title=str(product['productName']), qty=quantity,
                             unit_price_krw=Decimal(number(product['unitPrice'])),
                             options={'option': str(product.get('productOption') or '')})],
        courier=delivery.get('deliveryCompany'), tracking_no=delivery.get('trackingNumber'),
        shipped_at=timestamp(delivery['sendDate']) if delivery.get('sendDate') else None,
    )


def fetch(request, base_url, token, since=None, until=None):
    end = utc(until or datetime.now(timezone.utc))
    start = utc(since or end - timedelta(days=7))
    if not start < end or end - start > timedelta(days=31):
        raise ValueError('order date range must be within 31 days')
    results, raw_seen, calls = {}, {}, 0
    while start < end:
        window_end = min(start + timedelta(days=1), end)
        page, window_ids = 1, set()
        while True:
            calls += 1
            if calls > 100:
                raise ValueError('order request budget exhausted')
            response = request('GET', base_url + '/external/v1/pay-order/seller/product-orders',
                               headers={'Authorization': 'Bearer ' + token},
                               params={'from': start.isoformat(timespec='milliseconds'),
                                       'to': window_end.isoformat(timespec='milliseconds'),
                                       'rangeType': 'ORDERED_DATETIME', 'pageSize': 300, 'page': page,
                                       'quantityClaimCompatibility': 'true'}, timeout=10, market='smartstore')
            response.raise_for_status()
            data = response.json()['data']
            rows, pagination = data['contents'], data['pagination']
            if (not isinstance(rows, list) or len(rows) > 300
                    or type(pagination['hasNext']) is not bool
                    or type(pagination['page']) is not int or pagination['page'] != page
                    or (pagination['hasNext'] and not rows)):
                raise ValueError('invalid orders page')
            for row in rows:
                unified = normalize(row)
                ident = unified.order_id
                if ident in window_ids or (ident in raw_seen and row != raw_seen[ident]):
                    raise ValueError('duplicate or conflicting product order')
                window_ids.add(ident)
                raw_seen[ident], results[ident] = row, unified
            if not pagination['hasNext']:
                break
            page += 1
        start = window_end
    return list(results.values())
