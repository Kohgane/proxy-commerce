"""Validate v5 Korean purchase orders before the primary-account sync writes anything.

Contract: https://developers.coupang.com/ko/api/shipments/po-list-query-paging-by-day
Returns/cancellations are a separate API. Money here is the original buyer order
amount, not settlement revenue. Split boxes require a shipment-level store.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from .models import OrderLineItem, OrderStatus, UnifiedOrder

KST = ZoneInfo('Asia/Seoul')
PENDING_STATUSES = ('ACCEPT', 'INSTRUCT')
STATUSES = {
    'ACCEPT': OrderStatus.PAID, 'INSTRUCT': OrderStatus.PREPARING,
    'DEPARTURE': OrderStatus.SHIPPED, 'DELIVERING': OrderStatus.SHIPPED,
    'FINAL_DELIVERY': OrderStatus.DELIVERED, 'NONE_TRACKING': OrderStatus.SHIPPED,
}


def identifier(value):
    text = str(value)
    if isinstance(value, bool) or not text.isascii() or not text.isdigit() or int(text) <= 0:
        raise ValueError('invalid_order_identity')
    return text


def tracking_shipment(row):
    """Validate the complete saved box before preview or dispatch."""
    import json
    try:
        identifier(row["order_id"])
        items = json.loads(row["items_json"])
        if not isinstance(items, list) or not items:
            raise ValueError
        boxes, ids = set(), []
        for item in items:
            options = item["options"]
            for field in ("cancel_count", "hold_count_for_cancel"):
                if type(options[field]) is not int or options[field] != 0:
                    raise ValueError
            boxes.add(identifier(options["shipment_box_id"]))
            ids.append(identifier(options["vendor_item_id"]))
        if len(boxes) != 1 or len(set(map(int, ids))) != len(ids):
            raise ValueError
        return {"shipment_box_id": boxes.pop(), "vendor_item_ids": ids}
    except (KeyError, TypeError, ValueError, RecursionError):
        raise ValueError("쿠팡 주문·상품·묶음배송번호가 불분명하거나 취소·분리배송 주문입니다. 윙에서 확인하세요.") from None


def won(value):
    if not isinstance(value, dict) or value.get('currencyCode') != 'KRW':
        raise ValueError('invalid_order_currency')
    units = value.get('units')
    if (isinstance(units, bool) or not str(units).isascii() or not str(units).isdigit()
            or type(value.get('nanos', 0)) is not int or value.get('nanos', 0) != 0):
        raise ValueError('invalid_order_amount')
    return Decimal(str(units))


def instant(value, *, naive_tz=KST):
    if not isinstance(value, (datetime, str)) or not value:
        raise ValueError('missing_order_time')
    result = value if isinstance(value, datetime) else datetime.fromisoformat(value.replace('Z', '+00:00'))
    if result.tzinfo is None:
        result = result.replace(tzinfo=naive_tz)
    return result.astimezone(timezone.utc)


def window(since=None, until=None):
    end = instant(until, naive_tz=timezone.utc) if until is not None else datetime.now(timezone.utc)
    start = instant(since, naive_tz=timezone.utc) if since is not None else end - timedelta(days=7)
    first = start.astimezone(KST).date()
    last = end.astimezone(KST).date() + timedelta(days=1)
    if start >= end or (last - first).days > 31:
        raise ValueError('orders_window_must_be_within_31_days')
    return start, end, first, last


def fetch(request, vendor_id, *, since=None, until=None, max_pages=100, split_ids=None, box_group=None):
    """request(method,path,params) returns a decoded, HTTP-checked response. No retry."""
    start, end, first, last = window(since, until)
    if type(max_pages) is not int or not 1 <= max_pages <= 100:
        raise ValueError('invalid_page_budget')
    boxes, order_boxes, calls = {}, {}, 0
    path = f'/v2/providers/openapi/apis/api/v5/vendors/{vendor_id}/ordersheets'
    if box_group not in (None, "pending", "dispatched"):
        raise ValueError("invalid_box_group")
    for status in STATUSES:
        if box_group and (status in PENDING_STATUSES) != (box_group == "pending"):
            continue
        token, tokens = None, set()
        while True:
            if calls >= max_pages:
                raise ValueError('orders_page_limit')
            params = {'createdAtFrom': first.isoformat() + '+09:00',
                      'createdAtTo': last.isoformat() + '+09:00',
                      'status': status, 'maxPerPage': 50}
            if token:
                params['nextToken'] = token
            response = request('GET', path, params)
            calls += 1
            if (not isinstance(response, dict) or str(response.get('code')) != '200'
                    or not isinstance(response.get('data'), list) or response.get('error')):
                raise ValueError('orders_response_incomplete')
            rows = response['data']
            if len(rows) > 50:
                raise ValueError('orders_page_size_invalid')
            for row in rows:
                if not isinstance(row, dict) or row.get('status') != status:
                    raise ValueError('orders_changed_during_scan')
                oid, box = identifier(row.get('orderId')), identifier(row.get('shipmentBoxId'))
                # The existing table's key is orderId; never overwrite another box.
                if box in boxes or (oid in order_boxes and split_ids is None):
                    raise ValueError('orders_duplicate_or_split_shipment')
                if oid in order_boxes:
                    split_ids.add(oid)
                if not first <= instant(row.get('orderedAt')).astimezone(KST).date() < last:
                    raise ValueError('orders_date_outside_request')
                boxes[box], order_boxes[oid] = row, box
            token = response.get('nextToken')
            if token in (None, ''):
                break
            if not isinstance(token, str) or len(token) > 500 or token in tokens or not rows:
                raise ValueError('orders_pagination_incomplete')
            tokens.add(token)
    if box_group:
        # This view counts orders, including split shipments, without updating the order store.
        return [row for row in boxes.values() if start <= instant(row["orderedAt"]) < end]
    return [row for row in boxes.values() if identifier(row["orderId"]) not in (split_ids or ())
            and start <= instant(row["orderedAt"]) < end]


def normalize(row):
    oid, box = identifier(row.get('orderId')), identifier(row.get('shipmentBoxId'))
    status = STATUSES[row['status']]
    placed, paid = instant(row['orderedAt']), instant(row['paidAt'])
    rows = row.get('orderItems')
    if not isinstance(rows, list) or not rows:
        raise ValueError('missing_order_items')
    items, seen, amount, canceled = [], set(), Decimal(0), 0
    for item in rows:
        vid = identifier(item['vendorItemId'])
        qty = item['shippingCount']
        cancel, hold = item.get('cancelCount'), item.get('holdCountForCancel')
        if (vid in seen or any(type(n) is not int for n in (qty, cancel, hold))
                or qty <= 0 or cancel < 0 or hold < 0 or cancel + hold > qty):
            raise ValueError('invalid_order_quantity')
        seen.add(vid)
        unit, line, discount = won(item['salesPrice']), won(item['orderPrice']), won(item['discountPrice'])
        if unit * qty != line or discount > line:
            raise ValueError('inconsistent_order_amount')
        title = item.get('vendorItemName')
        if not isinstance(title, str) or not title.strip():
            raise ValueError('missing_order_title')
        sku = item.get('externalVendorSkuCode') or ''
        if not isinstance(sku, str):
            raise ValueError('invalid_order_sku')
        items.append(OrderLineItem(sku=sku, title=title, qty=qty, unit_price_krw=unit,
            options={'shipment_box_id': box, 'vendor_item_id': vid, 'cancel_count': cancel, 'hold_count_for_cancel': hold,
                     'discount_krw': str(discount)}))
        amount += line - discount
        canceled += cancel + hold
    shipping = won(row['shippingPrice']) + won(row['remotePrice'])
    return UnifiedOrder(order_id=oid, marketplace='coupang', status=status,
        placed_at=placed.replace(tzinfo=None), paid_at=paid.replace(tzinfo=None),
        total_krw=amount + shipping, shipping_fee_krw=shipping, items=items,
        courier=row.get('deliveryCompanyName') or None, tracking_no=row.get('invoiceNumber') or None,
        notes=('주문시 금액 · 취소/환불 금액 미차감' if canceled else ''),
        raw={'orderId': oid, 'shipmentBoxId': box, 'status': row['status']})
