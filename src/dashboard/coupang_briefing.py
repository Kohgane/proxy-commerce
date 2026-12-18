"""Read-only, account-separated order totals; unavailable is never zero.

Contract: https://developers.coupang.com/ko/api/shipments/po-list-query-paging-by-day
Order amounts include quantity already. These are observable order amounts,
not settlements/net revenue: returned orders are absent from this endpoint.
"""
from datetime import date, datetime, timedelta
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")
STATUSES = ("ACCEPT", "INSTRUCT", "DEPARTURE", "DELIVERING", "FINAL_DELIVERY", "NONE_TRACKING")
ACCOUNTS = ("gogane", "woojoo")


def report_date(value=None, *, now=None):
    if value:
        return date.fromisoformat(value)
    return ((now or datetime.now(KST)).astimezone(KST) - timedelta(days=1)).date()


def _identifier(value):
    if isinstance(value, bool) or not str(value).isdigit() or int(value) <= 0:
        raise ValueError("invalid_identifier")
    return str(value)


def _won(value):
    if not isinstance(value, dict) or value.get("currencyCode") != "KRW":
        raise ValueError("invalid_currency")
    units = value.get("units")
    if isinstance(units, bool) or not str(units).isdigit() or value.get("nanos", 0) != 0:
        raise ValueError("invalid_amount")
    return int(units)


def account_totals(account, day, *, uploader_factory=None, max_pages=100):
    if account not in ACCOUNTS:
        raise ValueError("invalid_account")
    from src.services.cp_sale_fix import _uploader
    up = (uploader_factory or _uploader)(account)
    if not up.access_key or not up.secret_key or not up.vendor_id:
        raise ValueError("credentials_unavailable")
    path = f"/v2/providers/openapi/apis/api/v5/vendors/{up.vendor_id}/ordersheets"
    boxes = {}
    for status in STATUSES:
        token, seen_tokens = "", set()
        for _ in range(max_pages):
            query = {"createdAtFrom": day.isoformat() + "+09:00",
                     "createdAtTo": (day + timedelta(days=1)).isoformat() + "+09:00",
                     "status": status, "maxPerPage": 50}
            if token:
                query["nextToken"] = token
            result = up._api_request("GET", path + "?" + urlencode(query), max_attempts=1)
            if (not isinstance(result, dict) or result.get("error")
                    or str(result.get("code")) != "200" or not isinstance(result.get("data"), list)):
                raise ValueError("orders_unavailable")
            for order in result["data"]:
                ordered = datetime.fromisoformat(order["orderedAt"].replace("Z", "+00:00"))
                if ordered.tzinfo is None:
                    ordered = ordered.replace(tzinfo=KST)
                if ordered.astimezone(KST).date() != day:
                    continue
                oid, box = _identifier(order["orderId"]), _identifier(order["shipmentBoxId"])
                items = order.get("orderItems")
                if not isinstance(items, list) or not items:
                    raise ValueError("items_unavailable")
                amounts = {}
                for item in items:
                    vid = _identifier(item["vendorItemId"])
                    if vid in amounts:
                        raise ValueError("duplicate_item")
                    amounts[vid] = _won(item.get("orderPrice"))
                fingerprint = (oid, tuple(sorted(amounts.items())))
                if box in boxes and boxes[box] != fingerprint:
                    raise ValueError("order_changed_during_scan")
                boxes[box] = fingerprint
            token = result.get("nextToken")
            if token in (None, ""):
                break
            if not isinstance(token, str) or token in seen_tokens or not result["data"]:
                raise ValueError("pagination_incomplete")
            seen_tokens.add(token)
        else:
            raise ValueError("pagination_limit")
    return {"status": "ok", "orders": len({v[0] for v in boxes.values()}),
            "order_amount_krw": sum(amount for _, items in boxes.values() for _, amount in items)}


def collect_briefing(value=None, *, uploader_factory=None, now=None):
    day = report_date(value, now=now)
    accounts = {}
    for account in ACCOUNTS:
        try:
            accounts[account] = account_totals(account, day, uploader_factory=uploader_factory)
        except Exception:
            # API/transport exceptions can contain signed URLs or customer data.
            accounts[account] = {"status": "unavailable", "orders": None, "order_amount_krw": None}
    return {"date": day.isoformat(), "coupang_accounts": accounts}
