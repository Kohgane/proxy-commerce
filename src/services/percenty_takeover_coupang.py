"""Existing Coupang options: exact ownership, one write, readback and journal rollback.

Inventory salePrice excludes seller coupons. Price plans therefore require a fresh
explicit coupon-absence audit; active/unknown coupons are never treated as zero.
No calls or credential loading at import.
"""
from __future__ import annotations

import copy
import time

from src.services.percenty_takeover import Hold, fingerprint, fresh

PRODUCT = "/v2/providers/seller_api/apis/api/v1/marketplace/seller-products/{}"
ITEM = "/v2/providers/seller_api/apis/api/v1/marketplace/vendor-items/{}"


def coupon_absence(listing, *, now):
    audit = listing.get("coupon_evidence")
    if (not isinstance(audit, dict) or not audit.get("evidence")
            or audit.get("seller_coupon_active") is not False
            or str(audit.get("vendor_item_id")) != str(listing.get("listing_id"))
            or audit.get("account") != listing.get("account")):
        raise Hold("coupang_coupon_evidence_required")
    fresh(audit.get("observed_at"), now, 3600)


class CoupangTakeover:
    def __init__(self, uploader, *, clock=time.time):
        if uploader.account not in ("gogane", "woojoo") or not uploader.vendor_id:
            raise Hold("explicit_coupang_account_required")
        self.up, self.clock = uploader, clock

    def _call(self, method, path):
        # A timeout can follow a successful write. The uploader must not retry it.
        result = self.up._api_request(method, path, max_attempts=1)
        if (not isinstance(result, dict) or "error" in result
                or result.get("code") != "SUCCESS"):
            raise Hold("coupang_request_failed")
        return result

    def read(self, listing):
        if listing.get("market") != "coupang" or listing.get("account") != self.up.account:
            raise Hold("coupang_account_mismatch")
        vid, sid = str(listing.get("listing_id") or ""), str(listing.get("seller_product_id") or "")
        if not vid.isascii() or not vid.isdigit() or not sid.isascii() or not sid.isdigit():
            raise Hold("coupang_product_and_option_ids_required")
        product = self._call("GET", PRODUCT.format(sid)).get("data")
        if (not isinstance(product, dict) or str(product.get("sellerProductId")) != sid
                or str(product.get("vendorId")) != str(self.up.vendor_id)):
            raise Hold("coupang_product_owner_mismatch")
        items = product.get("items")
        if not isinstance(items, list) or any(not isinstance(x, dict) for x in items):
            raise Hold("coupang_options_incomplete")
        matches = [x for x in items if str(x.get("vendorItemId")) == vid]
        if len(matches) != 1:
            raise Hold("coupang_option_identity_conflict")
        item = matches[0]
        code = str(item.get("externalVendorSku") or "")
        if not code or code != listing.get("seller_code"):
            raise Hold("coupang_seller_code_mismatch")
        inv = self._call("GET", ITEM.format(vid) + "/inventories").get("data")
        if (not isinstance(inv, dict) or str(inv.get("sellerItemId")) != vid
                or type(inv.get("salePrice")) is not int or inv["salePrice"] <= 0
                or type(inv.get("onSale")) is not bool):
            raise Hold("coupang_inventory_incomplete")
        # Stock may move through orders; it is deliberately not a writable field.
        state = {"list_price": inv["salePrice"], "status": "SALE" if inv["onSale"] else "SUSPENSION",
                 "seller_code": code, "seller_product_id": sid,
                 "identity_hash": fingerprint({"vendor": product["vendorId"], "vid": vid,
                     "item_id": item.get("sellerProductItemId"), "name": item.get("itemName"),
                     "attributes": item.get("attributes"), "sku": code,
                     "approval": product.get("statusName"),
                     "siblings": sorted(str(x.get("vendorItemId")) for x in items)})}
        return {"product": product, "inventory": inv}, state

    def detail(self, listing, *, now):
        doc, state = self.read(listing)
        row = {**listing, **state, "observed_at": now, "buyer_price": None,
               "variant_coverage": "exact" if len(doc["product"]["items"]) == 1 or listing.get("source_variant_id") else "unverified"}
        try:
            coupon_absence(row, now=now)
            row["buyer_price"] = state["list_price"]
            row.pop("pricing_hold", None)
        except Hold as exc:
            row["pricing_hold"] = str(exc)
        return row

    def prepare(self, plan):
        listing = plan["listing"]
        doc, before = self.read(listing)
        for field in ("list_price", "status", "seller_code", "seller_product_id", "identity_hash"):
            if before[field] != listing.get(field):
                raise Hold("coupang_listing_changed")
        if doc["product"].get("statusName") != "승인완료":
            raise Hold("coupang_product_not_approved")
        if len(doc["product"]["items"]) > 1 and not plan["mapping"].get("source_variant_id"):
            raise Hold("coupang_source_option_required")
        after = copy.deepcopy(before)
        if plan["action"] == "price":
            coupon_absence(listing, now=self.clock())
            target = plan.get("target_buyer_price")
            if (listing.get("buyer_price") != before["list_price"] or type(target) is not int
                    or target % 10 or target <= before["list_price"] or target > 4 * before["list_price"]):
                raise Hold("coupang_price_guard")
            after["list_price"] = target
        elif plan["action"] == "stop":
            after["status"] = "SUSPENSION"
        else:
            raise Hold("coupang_action_not_allowed")
        return before, after

    def change(self, listing, expected, desired):
        _, current = self.read(listing)
        if current != expected:
            raise Hold("coupang_changed_before_send")
        changes = {k for k in current.keys() | desired.keys() if current.get(k) != desired.get(k)}
        path = ITEM.format(listing["listing_id"])
        if changes == {"list_price"}:
            price = desired["list_price"]
            if type(price) is not int or price <= 0 or price % 10:
                raise Hold("coupang_price_guard")
            path += f"/prices/{price}?forceSalePriceUpdate=true"
        elif changes == {"status"} and desired["status"] in ("SALE", "SUSPENSION"):
            path += "/sales/" + ("resume" if desired["status"] == "SALE" else "stop")
        else:
            raise Hold("coupang_single_field_change_required")
        self._call("PUT", path)
        _, actual = self.read(listing)
        if actual != desired:
            raise Hold("coupang_readback_mismatch")
        return actual
