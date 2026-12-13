"""Read-only Coupang applied instant-coupon inventory.

This scope does not prove absence of download coupons or other seller promotions.
It must never be converted into coupon-absence evidence for price writes.
"""
from __future__ import annotations

import time
from urllib.parse import quote, urlencode

from src.services.percenty_takeover import Hold


class CoupangCouponInventory:
    def __init__(self, uploader, *, clock=time.time):
        if uploader.account not in ("gogane", "woojoo") or not uploader.vendor_id:
            raise Hold("explicit_coupang_account_required")
        self.up, self.clock = uploader, clock
        self.vendor = quote(str(uploader.vendor_id), safe="")

    def _pages(self, path, *, start, max_pages):
        result, expected = [], None
        for offset in range(max_pages):
            page = start + offset
            query = urlencode({"status": "APPLIED", "page": page, "size": 100, "sort": "asc"})
            response = self.up._api_request("GET", path + "?" + query, max_attempts=1)
            if (not isinstance(response, dict) or "error" in response
                    or response.get("code") != 200):
                raise Hold("coupang_coupon_request_failed")
            data = response.get("data")
            if not isinstance(data, dict) or data.get("success") is not True:
                raise Hold("coupang_coupon_request_failed")
            rows, pagination = data.get("content"), data.get("pagination")
            if not isinstance(rows, list) or not isinstance(pagination, dict):
                raise Hold("coupang_coupon_pagination_incomplete")
            keys = ("currentPage", "countPerPage", "totalPages", "totalElements")
            if any(type(pagination.get(k)) is not int for k in keys):
                raise Hold("coupang_coupon_pagination_incomplete")
            total, count = pagination["totalElements"], pagination["totalPages"]
            if (pagination["currentPage"] != page or pagination["countPerPage"] != 100
                    or total < 0 or count < 0
                    or (total > 0 and count != (total + 99) // 100)
                    or (total == 0 and count not in (0, 1))):
                raise Hold("coupang_coupon_pagination_incomplete")
            if expected is None:
                expected = (total, count)
            if expected != (total, count):
                raise Hold("coupang_coupon_pagination_changed")
            expected_rows = min(100, max(0, total - offset * 100))
            if len(rows) != expected_rows or any(not isinstance(row, dict) for row in rows):
                raise Hold("coupang_coupon_pagination_incomplete")
            result.extend(rows)
            if offset + 1 >= count:
                if len(result) != total:
                    raise Hold("coupang_coupon_pagination_incomplete")
                return result
        raise Hold("coupang_coupon_page_limit_reached")

    @staticmethod
    def _id(value):
        if type(value) not in (int, str):
            raise Hold("coupang_coupon_identity_invalid")
        text = str(value)
        if not text.isascii() or not text.isdigit() or int(text) <= 0:
            raise Hold("coupang_coupon_identity_invalid")
        return str(int(text))

    def snapshot(self, *, max_pages=500):
        if type(max_pages) is not int or not 1 <= max_pages <= 10000:
            raise Hold("coupang_coupon_page_limit_invalid")
        started = int(self.clock())
        path = f"/v2/providers/fms/apis/api/v2/vendors/{self.vendor}/coupons"
        coupons = self._pages(path, start=1, max_pages=max_pages)
        by_id = {}
        for row in coupons:
            cid = self._id(row.get("couponId"))
            if cid in by_id:
                raise Hold("coupang_coupon_duplicate")
            if row.get("status") != "APPLIED":
                raise Hold("coupang_coupon_status_mismatch")
            by_id[cid] = row
        items, unique = {}, set()
        for cid in by_id:
            rows = self._pages(
                f"/v2/providers/fms/apis/api/v1/vendors/{self.vendor}/coupons/{cid}/items",
                start=0, max_pages=max_pages)
            seen = set()
            for row in rows:
                if self._id(row.get("couponId")) != cid:
                    raise Hold("coupang_coupon_item_owner_mismatch")
                if row.get("status") != "APPLIED":
                    raise Hold("coupang_coupon_item_status_mismatch")
                vid = self._id(row.get("vendorItemId"))
                if vid in seen:
                    raise Hold("coupang_coupon_duplicate_item")
                seen.add(vid)
            items[cid] = rows
            unique.update(seen)
        # Detect changes to the outer list while walking its items. This does not
        # promise an atomic marketplace snapshot; individual items can still change.
        if coupons != self._pages(path, start=1, max_pages=max_pages):
            raise Hold("coupang_coupon_list_changed")
        return {
            "account": self.up.account, "started_at": started,
            "finished_at": int(self.clock()), "scope": "APPLIED_instant_coupons_only",
            "pagination_complete": True, "seller_coupon_absence_proven": False,
            "coupon_count": len(coupons),
            "assignment_count": sum(len(rows) for rows in items.values()),
            "unique_item_count": len(unique), "coupons": coupons, "items": items,
        }
