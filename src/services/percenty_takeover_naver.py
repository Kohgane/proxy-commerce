"""Naver takeover using the existing account-specific uploader and relay.

Only single-variant listings are writable until option-level source mapping is
available. No environment changes, token logging, scheduling or network at import.
"""
from __future__ import annotations

import copy
import json

from src.services.percenty_takeover import Hold, fingerprint


class NaverTakeover:
    def __init__(self, uploader, discount_helpers=None):
        if uploader.account not in ("gocosmos", "chezgoga"):
            raise Hold("explicit_naver_account_required")
        self.up = uploader
        if discount_helpers is None:
            from src.services.ss_price_relist import discount_of, buyer_of, list_for
            discount_helpers = (discount_of, buyer_of, list_for)
        self.discount_of, self.buyer_of, self.list_for = discount_helpers

    def _call(self, method, path, data=None):
        r = self.up._api_request(method, path, data=data, max_attempts=1)
        if not isinstance(r, dict) or "error" in r or "code" in r:
            # Do not put vendor responses or credentials into the audit journal.
            raise Hold("naver_request_failed")
        return r

    def listings(self, *, now, max_pages=100):
        rows, seen, total = [], set(), None
        for page in range(1, max_pages + 1):
            r = self._call("POST", "/v1/products/search", {"page": page, "size": 500,
                                                         "productStatusTypes": ["SALE"]})
            contents = r.get("contents")
            if not isinstance(contents, list) or not isinstance(r.get("totalElements"), int):
                raise Hold("naver_listing_response_incomplete")
            if total is not None and total != r["totalElements"]:
                raise Hold("naver_listing_changed_during_scan")
            total = r["totalElements"]
            for item in contents:
                origin = str(item.get("originProductNo") or "")
                if not origin or origin in seen:
                    raise Hold("naver_duplicate_or_missing_origin")
                seen.add(origin)
                channels = item.get("channelProducts") or []
                codes = {str(c.get("sellerManagementCode") or item.get("sellerManagementCode") or "") for c in channels}
                if len(codes) != 1 or not channels:
                    raise Hold("naver_channel_identity_conflict")
                ch = channels[0]
                rows.append({"market": "naver", "account": self.up.account, "listing_id": origin,
                             "seller_code": codes.pop(), "list_price": ch.get("salePrice"),
                             "buyer_price": ch.get("discountedPrice") if ch.get("discountedPrice") is not None else ch.get("salePrice"),
                             "status": ch.get("statusType"), "observed_at": now,
                             "variant_coverage": "unverified"})
            if len(seen) == total:
                return rows
            if len(seen) > total or len(contents) < 500:
                raise Hold("naver_listing_count_mismatch")
        raise Hold("naver_listing_page_limit")

    def read(self, listing):
        if listing.get("account") != self.up.account or listing.get("market") != "naver":
            raise Hold("naver_account_mismatch")
        origin = str(listing.get("listing_id") or "")
        if not origin.isdigit():
            raise Hold("naver_origin_id_invalid")
        doc = self._call("GET", f"/v2/products/origin-products/{origin}")
        op = doc.get("originProduct")
        if not isinstance(op, dict):
            raise Hold("naver_origin_response_missing")
        detail = op.get("detailAttribute") or {}
        options = detail.get("optionInfo") or {}
        if any(options.get(k) for k in ("optionCombinations", "optionStandards", "optionSimple", "optionCustom")):
            raise Hold("naver_options_require_exact_mapping")
        disc = self.discount_of(op)
        if disc.get("kind") == "odd":
            raise Hold("naver_discount_unverified")
        price = op.get("salePrice")
        if not isinstance(price, int) or price <= 0:
            raise Hold("naver_invalid_sale_price")
        state = {"list_price": price, "buyer_price": self.buyer_of(price, disc),
                 "status": op.get("statusType"),
                 "seller_code": (detail.get("sellerCodeInfo") or {}).get("sellerManagementCode"),
                 "discount_hash": fingerprint(op.get("customerBenefit") or {})}
        return doc, state

    def prepare(self, plan):
        doc, before = self.read(plan["listing"])
        listing = plan["listing"]
        for field in ("list_price", "buyer_price", "status", "seller_code"):
            if before[field] != listing.get(field):
                raise Hold("naver_listing_changed")
        after = copy.deepcopy(before)
        if plan["action"] == "price":
            disc = self.discount_of(doc["originProduct"])
            price = self.list_for(plan["target_buyer_price"], disc)
            after.update(list_price=price, buyer_price=self.buyer_of(price, disc))
            if (price <= before["list_price"] or price > 4 * before["list_price"]
                    or after["buyer_price"] < plan["target_buyer_price"]
                    or after["buyer_price"] > 4 * before["buyer_price"]):
                raise Hold("naver_discounted_target_guard")
        elif plan["action"] == "stop":
            after["status"] = "SUSPENSION"
        else:
            raise Hold("naver_action_not_allowed")
        return before, after

    def change(self, listing, expected, desired):
        # Read again immediately before send; change only the two owned fields.
        doc, current = self.read(listing)
        if current != expected:
            raise Hold("naver_changed_before_send")
        payload = {k: copy.deepcopy(doc[k]) for k in ("originProduct", "smartstoreChannelProduct") if k in doc}
        op = payload["originProduct"]
        op["salePrice"], op["statusType"] = desired["list_price"], desired["status"]
        self._call("PUT", f'/v2/products/origin-products/{listing["listing_id"]}', payload)
        _, actual = self.read(listing)
        if actual != desired:
            raise Hold("naver_readback_mismatch")
        return actual


def shopify_quote(url, product, cart, *, variant_id, now, evidence):
    """Normalize same-session product.js/cart.js evidence, never the cheapest option.

    Network caller must validate source URLs, redirects and HTTP responses. This
    function intentionally cannot turn a product.js 404 into a stop instruction.
    """
    from src.services.percenty_takeover import number, source_url
    from urllib.parse import urlsplit, unquote
    import re

    canonical = source_url(url)
    match = re.search(r"/products/([^/]+)$", urlsplit(canonical).path.rstrip("/"))
    if not match or unquote(match.group(1)) != str(product.get("handle") or ""):
        raise Hold("shopify_handle_mismatch")
    variants = product.get("variants") or []
    selected = [v for v in variants if str(v.get("id")) == str(variant_id)] if variant_id else variants
    if len(selected) != 1:
        raise Hold("shopify_variant_required")
    currency = str(cart.get("currency") or "").upper()
    if not re.fullmatch(r"[A-Z]{3}", currency) or not evidence:
        raise Hold("shopify_presentment_currency_missing")
    v = selected[0]
    return {"url": canonical, "variant_id": str(variant_id or ""), "observed_at": now,
            "http_status": 200, "identity_verified": True, "price": str(number(v.get("price"), positive=True) / 100),
            "currency": currency, "available": v.get("available") is True, "evidence": evidence}
