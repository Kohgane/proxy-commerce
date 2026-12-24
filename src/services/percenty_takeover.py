"""Exact-ID takeover of externally registered listings. No I/O on import.

The 18% tax provision and 150/200 USD thresholds are owner pricing policy,
not a customs eligibility determination. Callers supply the applicable threshold,
shipping, FX and tax base explicitly; missing inputs never become zero costs.
"""
from __future__ import annotations

import copy
import hashlib
import json
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from urllib.parse import urlsplit, urlunsplit

# Measured/owner-set fee rates only. Gmarket and Auction have no rate in code: the
# 0.13 that used to sit here had no source. Their rate is read from the one fee
# lookup (src.markets.fees.commission -> MARKET_COMMISSION_PCT_<MARKET>), and an
# unknown rate is a Hold, never another market's rate.
FEES = {"coupang": "0.108", "naver": "0.06"}
LOOKUP_FEE_MARKETS = ("gmarket", "auction")
MARKETS = tuple(FEES) + LOOKUP_FEE_MARKETS
SOURCE_ALIASES = {"amz_us": "amazon", "amz_jp": "amazon", "direct": "direct",
                  "amz_it": "amazon", "amz_de": "amazon", "amz_uk": "amazon",
                  "amz_fr": "amazon", "amz_ca": "amazon", "amz_es": "amazon",
                  "amz_mx": "amazon", "tb": "taobao",
                  "amazon": "amazon", "taobao": "taobao", "1688": "1688",
                  "temu": "temu", "aliexpress": "aliexpress", "ali": "aliexpress"}


class Hold(ValueError):
    """Insufficient or conflicting evidence: no outbound change."""


def fee_rate(market):
    """Fee as a ratio (Decimal). Raises Hold("fee_rate_unknown") when nobody set it."""
    if market in FEES:
        return Decimal(FEES[market])
    if market in LOOKUP_FEE_MARKETS:
        from src.markets.fees import commission
        pct, _why = commission(market)
        if pct is not None:
            return Decimal(str(pct)) / 100
    raise Hold("fee_rate_unknown")


def number(value, *, positive=False):
    try:
        if isinstance(value, bool):
            raise ValueError
        d = Decimal(str(value))
        if not d.is_finite() or d < 0 or (positive and d <= 0):
            raise ValueError
        return d
    except (InvalidOperation, ValueError, TypeError):
        raise Hold("invalid_or_missing_number") from None


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


def source_url(value):
    try:
        p = urlsplit(str(value))
        if p.scheme not in ("http", "https") or not p.hostname or p.username or p.password:
            raise ValueError
        _ = p.port  # Validate malformed ports while still inside the Hold boundary.
        return urlunsplit((p.scheme, p.netloc.lower(), p.path, p.query, ""))
    except ValueError:
        raise Hold("invalid_source_url") from None


def listing_key(row):
    fields = [str(row.get(k) or "").strip() for k in ("market", "account", "listing_id")]
    if not all(fields) or fields[0] not in MARKETS:
        raise Hold("missing_market_account_listing")
    return json.dumps(fields, ensure_ascii=False, separators=(",", ":"))


def link_sources(listings, percenty, existing=None):
    """Produce an additive map; never match by title or overwrite existing sources.

    The caller owns atomic persistence. Keys include market+account+listing ID.
    Identical channel duplicates coalesce; conflicting duplicates are all held.
    """
    mapped = copy.deepcopy(existing or {})
    groups, held = {}, []
    for row in listings:
        key = None
        try:
            key = listing_key(row)
            code = str(row.get("seller_code") or "").strip()
            src = percenty.get(code)
            if not isinstance(src, dict):
                raise Hold("percenty_id_not_found")
            family = SOURCE_ALIASES.get(str(src.get("f") or ""))
            if not family:
                raise Hold("source_family_unverified")
            if not src.get("u"):
                raise Hold("source_url_missing")
            entry = {"market": row["market"], "account": row["account"],
                     "listing_id": str(row["listing_id"]), "percenty_id": code,
                     "url": source_url(src.get("u")), "family": family,
                     "source_variant_id": str(row.get("source_variant_id") or ""),
                     "source": "percenty_src_1123"}
            groups.setdefault(key, []).append(entry)
        except Hold as exc:
            held.append({"key": key, "market": row.get("market"), "account": row.get("account"),
                         "listing_id": str(row.get("listing_id") or ""),
                         "percenty_id": str(row.get("seller_code") or ""), "reason": str(exc)})
    for key, entries in groups.items():
        entry = entries[0]
        if any(e != entry for e in entries) or (key in mapped and mapped[key] != entry):
            held.append({"key": key, "reason": "source_mapping_conflict"})
        else:
            mapped[key] = entry
    return {"map": mapped, "held": held, "added": len(mapped) - len(existing or {})}


def fresh(at, now, max_age):
    age = number(now) - number(at)
    if age < 0 or age > number(max_age, positive=True):
        raise Hold("stale_or_future_evidence")


def landed_cost(quote, costs, *, now):
    """Require currency-matched FX and explicit shipping/tax calculation inputs."""
    currency = str(quote.get("currency") or "").upper()
    if not currency or currency != str(costs.get("currency") or "").upper():
        raise Hold("currency_mismatch")
    fresh(costs.get("observed_at"), now, 86400)
    rate = number(costs.get("fx_krw"), positive=True)
    usd_rate = number(costs.get("usd_krw"), positive=True)
    card = number(costs.get("card_multiplier"), positive=True)
    if card < 1 or (currency == "KRW" and rate != 1):
        raise Hold("invalid_card_or_krw_rate")
    threshold = number(costs.get("threshold_usd"), positive=True)
    if threshold not in (Decimal(150), Decimal(200)):
        raise Hold("threshold_not_confirmed")
    if not costs.get("threshold_basis") or not costs.get("evidence"):
        raise Hold("cost_evidence_missing")
    goods = number(quote.get("price"), positive=True) * rate
    # Customs value excludes card conversion costs and uses explicit taxable freight.
    tax_base = goods + number(costs.get("taxable_freight_krw"))
    tax = tax_base * Decimal("0.18") if goods / usd_rate > threshold else Decimal(0)
    total = goods * card + tax + number(costs.get("international_shipping_krw")) + number(costs.get("domestic_shipping_krw"))
    return {"goods_krw": str(goods), "tax_krw": str(tax), "landed_krw": str(total),
            "policy": "owner_27pct_18pct_provision"}


def plan_one(listing, mapping, quote, costs, *, now):
    result = {"key": listing_key(listing), "listing": copy.deepcopy(listing),
              "mapping": copy.deepcopy(mapping), "quote": copy.deepcopy(quote),
              "costs": copy.deepcopy(costs), "created_at": now, "action": "hold"}
    try:
        if listing_key(mapping) != result["key"] or str(listing.get("seller_code")) != mapping["percenty_id"]:
            raise Hold("listing_mapping_mismatch")
        if not quote.get("evidence") or quote.get("url") != mapping["url"]:
            raise Hold("source_evidence_mismatch")
        if str(quote.get("variant_id") or "") != mapping.get("source_variant_id", ""):
            raise Hold("variant_mismatch")
        if quote.get("identity_verified") is not True:
            raise Hold("source_identity_unverified")
        fresh(quote.get("observed_at"), now, 86400)
        fresh(listing.get("observed_at"), now, 3600)
        if listing.get("status") != "SALE":
            raise Hold("listing_not_on_sale")
        if quote.get("http_status") == 404:
            if (quote.get("not_found_confirmed") is not True or quote.get("redirected") is not False
                    or quote.get("source_page_status") != 404):
                raise Hold("404_not_confirmed")
            result.update(action="stop", reason="confirmed_source_404")
        elif quote.get("http_status") != 200 or quote.get("available") is not True:
            raise Hold("source_not_purchasable_or_unavailable")
        else:
            if listing.get("market") == "coupang":
                from src.services.percenty_takeover_coupang import coupon_absence
                coupon_absence(listing, now=now)
            if listing.get("variant_coverage") != "exact":
                raise Hold("market_options_not_fully_mapped")
            cost = landed_cost(quote, costs, now=now)
            landed = Decimal(cost["landed_krw"])
            pay = number(listing.get("buyer_price"), positive=True)
            fee = fee_rate(listing["market"])
            result.update(cost=cost, fee=str(fee), target_margin="0.27")
            if pay * (1 - fee) >= landed:
                result.update(action="keep", reason="not_loss")
            else:
                target = (landed / (1 - fee - Decimal("0.27")) / 100).to_integral_value(rounding=ROUND_CEILING) * 100
                if target > 4 * pay:
                    raise Hold("target_exceeds_four_times_current")
                result.update(action="price", target_buyer_price=int(target), reason="loss_to_27pct")
    except (Hold, KeyError) as exc:
        result.update(action="hold", reason=str(exc))
    result["plan_id"] = fingerprint(result)
    return result


def validate_plan(plan, *, now):
    original = dict(plan)
    plan_id = original.pop("plan_id", "")
    if not plan_id or fingerprint(original) != plan_id:
        raise Hold("plan_tampered")
    fresh(plan.get("created_at"), now, 3600)
    checked = plan_one(plan["listing"], plan["mapping"], plan["quote"], plan["costs"], now=now)
    if checked["action"] not in ("price", "stop") or checked["action"] != plan["action"]:
        raise Hold("plan_not_actionable")
    if checked.get("target_buyer_price") != plan.get("target_buyer_price"):
        raise Hold("plan_target_changed")
    return checked


def plan_batch(listings, mapping_result, quotes, costs, *, now):
    """Keep link-stage holds attached to their preserved mappings during planning.

    Existing map entries survive conflicts for recovery; they are not permission
    to write. Consume the whole link result, including its held rows.
    """
    mapping = mapping_result.get("map", mapping_result)
    held = mapping_result.get("held", []) if "map" in mapping_result else []
    if not isinstance(mapping, dict) or not isinstance(held, list):
        raise Hold("invalid_mapping_result")
    blocked = {}
    for row in held:
        if not isinstance(row, dict) or not row.get("key"):
            raise Hold("mapping_hold_identity_missing")
        blocked[row["key"]] = row.get("reason") or "source_mapping_held"
    # One listing cannot receive competing plans from different inventory rows.
    first = {}
    for row in listings:
        key = listing_key(row)
        if key in first and first[key] != row:
            blocked[key] = "listing_snapshot_conflict"
        first[key] = row
    plans = []
    for key, row in first.items():
        if key in blocked or key not in mapping:
            plans.append({"key": key, "action": "hold",
                          "reason": blocked.get(key, "mapping_missing")})
        else:
            plans.append(plan_one(row, mapping[key], quotes.get(key, {}),
                                  costs.get(key, {}), now=now))
    return plans
