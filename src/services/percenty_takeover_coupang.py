"""Existing Coupang options: exact ownership, one write, readback and journal rollback.

Inventory salePrice excludes seller coupons. Price plans therefore require a fresh
explicit coupon-absence audit; active/unknown coupons are never treated as zero.
No calls or credential loading at import.
"""
from __future__ import annotations

import copy
import time
from urllib.parse import urlencode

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
    def __init__(self, uploader, *, clock=time.time, price_holds=None):
        if uploader.account not in ("gogane", "woojoo") or not uploader.vendor_id:
            raise Hold("explicit_coupang_account_required")
        self.up, self.clock = uploader, clock
        self.price_holds = price_holds

    def _operator_guard(self, listing):
        from src.services.percenty_takeover_holds import require_allowed
        return require_allowed(listing, now=self.clock(), path=self.price_holds)

    def _call(self, method, path):
        # A timeout can follow a successful write. The uploader must not retry it.
        result = self.up._api_request(method, path, max_attempts=1)
        if (not isinstance(result, dict) or "error" in result
                or result.get("code") != "SUCCESS"):
            raise Hold("coupang_request_failed")
        return result

    def listings(self, *, now, max_pages=1000):
        """Enumerate pages, then resolve exact options; never infer source variants.

        Page failures abort the snapshot. Detail failures are explicit held parents.
        Pagination completion is not a transactionally consistent market snapshot.
        """
        if type(max_pages) is not int or not 1 <= max_pages <= 10000:
            raise Hold("coupang_page_limit_invalid")
        products, tokens, token = {}, set(), None
        for _ in range(max_pages):
            query = {"vendorId": self.up.vendor_id, "maxPerPage": 100}
            if token is not None:
                query["nextToken"] = token
            page = self._call("GET", PRODUCT.format("").rstrip("/") + "?" + urlencode(query))
            rows, next_token = page.get("data"), page.get("nextToken")
            if not isinstance(rows, list) or not isinstance(next_token, str):
                raise Hold("coupang_pagination_incomplete")
            for row in rows:
                if not isinstance(row, dict) or row.get("vendorId") != self.up.vendor_id:
                    raise Hold("coupang_product_owner_mismatch")
                sid = str(row.get("sellerProductId") or "")
                if not sid.isascii() or not sid.isdigit() or int(sid) <= 0:
                    raise Hold("coupang_product_id_invalid")
                if sid in products:
                    raise Hold("coupang_pagination_duplicate_product")
                products[sid] = row
            if next_token == "":
                break
            if not rows or next_token in tokens:
                raise Hold("coupang_pagination_cycle")
            tokens.add(next_token)
            token = next_token
        else:
            raise Hold("coupang_page_limit_reached")
        listings, held, seen = [], [], set()
        for sid in products:
            try:
                doc = self._call("GET", PRODUCT.format(sid)).get("data")
                if (not isinstance(doc, dict) or str(doc.get("sellerProductId")) != sid
                        or doc.get("vendorId") != self.up.vendor_id):
                    raise Hold("coupang_product_owner_mismatch")
                items = doc.get("items")
                if not isinstance(items, list) or not items:
                    raise Hold("coupang_options_incomplete")
                pending = []
                for item in items:
                    if not isinstance(item, dict):
                        raise Hold("coupang_options_incomplete")
                    vid = str(item.get("vendorItemId") or "")
                    sku = item.get("externalVendorSku")
                    if not vid.isascii() or not vid.isdigit() or int(vid) <= 0:
                        raise Hold("coupang_option_id_missing")
                    if not isinstance(sku, str) or not sku.strip():
                        raise Hold("coupang_seller_code_missing")
                    pending.append({"market": "coupang", "account": self.up.account,
                        "listing_id": vid, "seller_product_id": sid, "seller_code": sku,
                        "observed_at": now, "variant_coverage": "unverified",
                        "detail_hold": "fresh_inventory_detail_required"})
                ids = [r["listing_id"] for r in pending]
                if len(set(ids)) != len(ids) or seen.intersection(ids):
                    raise Hold("coupang_option_identity_conflict")
                seen.update(ids)
                listings.extend(pending)
            except Hold as exc:
                # Duplicate identities cannot leave an earlier actionable row behind.
                if str(exc) == "coupang_option_identity_conflict":
                    raise
                held.append({"market": "coupang", "account": self.up.account,
                             "seller_product_id": sid, "reason": str(exc)})
        return {"listings": listings, "held": held, "products": len(products),
                "pagination_complete": True, "details_complete": not held,
                "observed_at": now}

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
        row.pop("detail_hold", None)
        try:
            coupon_absence(row, now=now)
            row["buyer_price"] = state["list_price"]
            row.pop("pricing_hold", None)
        except Hold as exc:
            row["pricing_hold"] = str(exc)
        return row

    def prepare(self, plan):
        listing = plan["listing"]
        self._operator_guard(listing)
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
        self._operator_guard(listing)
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
        # A hold can be added while the marketplace read is in flight.
        self._operator_guard(listing)
        self._call("PUT", path)
        _, actual = self.read(listing)
        if actual != desired:
            raise Hold("coupang_readback_mismatch")
        return actual
