import copy
import json
import tempfile
import unittest
from pathlib import Path

from src.services.percenty_takeover import Hold, fingerprint, landed_cost, link_sources, listing_key, number, plan_one, validate_plan
from src.services.percenty_takeover_journal import Journal, apply, reconcile, rollback
from src.services.percenty_takeover_naver import NaverTakeover, shopify_quote

NOW = 200000


def inputs(market="naver"):
    row = dict(market=market, account="gocosmos", listing_id="123", seller_code="a" * 24,
               list_price=10000, buyer_price=10000, status="SALE", observed_at=NOW, variant_coverage="exact")
    if market == "coupang":
        row.update(account="gogane", coupon_evidence={"account": "gogane", "vendor_item_id": "123",
                   "observed_at": NOW, "seller_coupon_active": False, "evidence": "fixture-coupon-audit"})
    source = {"a" * 24: {"u": "https://shop.example/products/widget", "f": "direct"}}
    mapping = link_sources([row], source)["map"][listing_key(row)]
    quote = dict(url=mapping["url"], variant_id="", observed_at=NOW, http_status=200,
                 identity_verified=True, price="10", currency="USD", available=True, evidence="fixture-current-price")
    costs = dict(currency="USD", observed_at=NOW, fx_krw="1500", usd_krw="1500", card_multiplier="1.02",
                 threshold_usd=150, threshold_basis="confirmed_route", taxable_freight_krw=0,
                 international_shipping_krw=1000, domestic_shipping_krw=3000, evidence="fixture-route")
    return row, mapping, quote, costs


class CoreTests(unittest.TestCase):
    def test_planning_preserves_mapping_conflict_hold(self):
        from src.services.percenty_takeover import plan_batch
        row, mapping, quote, costs = inputs()
        key = listing_key(row)
        linked = link_sources([row], {row["seller_code"]: {
            "u": "https://different.example/product", "f": "direct"}}, {key: mapping})
        self.assertEqual(linked["map"][key], mapping)
        plans = plan_batch([row], linked, {key: quote}, {key: costs}, now=NOW)
        self.assertEqual(plans, [{"key": key, "action": "hold", "reason": "source_mapping_conflict"}])

    def test_valid_and_unlinked_duplicate_cannot_use_preserved_map(self):
        from src.services.percenty_takeover import plan_batch
        row, mapping, quote, costs = inputs()
        key = listing_key(row)
        linked = link_sources([row, {**row, "seller_code": "missing"}],
                              {row["seller_code"]: {"u": mapping["url"], "f": "direct"}})
        self.assertIn(key, linked["map"])
        plans = plan_batch([row], linked, {key: quote}, {key: costs}, now=NOW)
        self.assertEqual(plans[0]["reason"], "percenty_id_not_found")

    def test_conflicting_inventory_rows_never_emit_price_plan(self):
        from src.services.percenty_takeover import plan_batch
        row, mapping, quote, costs = inputs()
        key = listing_key(row)
        plans = plan_batch([row, {**row, "buyer_price": 11000}],
                           {key: mapping}, {key: quote}, {key: costs}, now=NOW)
        self.assertEqual(plans, [{"key": key, "action": "hold", "reason": "listing_snapshot_conflict"}])

    def test_identical_inventory_duplicates_emit_one_action(self):
        from src.services.percenty_takeover import plan_batch
        row, mapping, quote, costs = inputs()
        key = listing_key(row)
        plans = plan_batch([row, copy.deepcopy(row)], {"map": {key: mapping}, "held": []},
                           {key: quote}, {key: costs}, now=NOW)
        self.assertEqual(len(plans), 1)
        self.assertEqual(plans[0]["action"], "price")

    def test_unidentifiable_mapping_hold_stops_batch(self):
        from src.services.percenty_takeover import plan_batch
        for held in ([{"key": None, "reason": "missing_market_account_listing"}], [None], "invalid"):
            with self.subTest(held=held), self.assertRaises(Hold):
                plan_batch([inputs()[0]], {"map": {}, "held": held}, {}, {}, now=NOW)

    def test_exact_id_and_account_isolation(self):
        row, _, _, _ = inputs()
        b = {**row, "account": "chezgoga"}
        result = link_sources([row, b], {row["seller_code"]: {"u": "https://x.example/p", "f": "taobao"}})
        self.assertEqual(result["added"], 2)

    def test_no_fuzzy_name_matching(self):
        row, _, _, _ = inputs()
        self.assertEqual(link_sources([row], {"other": {"n": "same name", "u": "https://x.example"}})["added"], 0)

    def test_preserve_existing_and_hold_conflicting_variants(self):
        row, _, _, _ = inputs()
        source = {row["seller_code"]: {"u": "https://x.example/p", "f": "direct"}}
        existing = {"legacy": {"unrelated": [1, 2]}}
        original = copy.deepcopy(existing)
        result = link_sources([row, {**row, "source_variant_id": "other"}], source, existing)
        self.assertEqual(result["map"], original)
        self.assertEqual(existing, original)
        self.assertEqual(result["held"][0]["reason"], "source_mapping_conflict")

    def test_existing_mapping_never_replaced(self):
        row, mapping, _, _ = inputs()
        existing = {listing_key(row): {**mapping, "url": "https://old.example/p"}}
        result = link_sources([row], {row["seller_code"]: {"u": mapping["url"], "f": "direct"}}, existing)
        self.assertEqual(result["map"], existing)
        self.assertEqual(len(result["held"]), 1)

    def test_27_percent_net_of_each_market_fee(self):
        # Gmarket/Auction have no rate in code; the test supplies one the way the owner would (env).
        import os
        from unittest.mock import patch
        env = {"MARKET_COMMISSION_PCT_GMARKET": "13", "MARKET_COMMISSION_PCT_AUCTION": "13"}
        for market, fee in (("naver", .06), ("coupang", .108), ("gmarket", .13), ("auction", .13)):
            with self.subTest(market=market), patch.dict(os.environ, env):
                p = plan_one(*inputs(market), now=NOW)
                self.assertEqual(p["action"], "price")
                price = p["target_buyer_price"]
                self.assertGreaterEqual((price * (1 - fee) - float(p["cost"]["landed_krw"])) / price, .27)
                self.assertEqual(price % 100, 0)

    def test_four_times_guard_and_boundary(self):
        r, m, q, c = inputs()
        c.update(card_multiplier=1, international_shipping_krw=0, domestic_shipping_krw=0)
        q["price"] = str(26800 / 1500)
        # Use exact decimal values rather than a rounded float at the boundary.
        c["fx_krw"] = 100
        q["price"] = 268
        p = plan_one(r, m, q, c, now=NOW)
        self.assertEqual(p["target_buyer_price"], 40000)
        q["price"] = 269
        self.assertEqual(plan_one(r, m, q, c, now=NOW)["reason"], "target_exceeds_four_times_current")

    def test_no_change_to_profitable_listing(self):
        r, m, q, c = inputs()
        r.update(list_price=40000, buyer_price=40000)
        self.assertEqual(plan_one(r, m, q, c, now=NOW)["action"], "keep")

    def test_currency_never_guessed(self):
        r, m, q, c = inputs()
        q["currency"] = "CNY"
        self.assertEqual(plan_one(r, m, q, c, now=NOW)["reason"], "currency_mismatch")

    def test_missing_shipping_or_fx_holds(self):
        for field in ("fx_krw", "international_shipping_krw", "domestic_shipping_krw", "taxable_freight_krw", "threshold_basis"):
            r, m, q, c = inputs()
            del c[field]
            self.assertEqual(plan_one(r, m, q, c, now=NOW)["action"], "hold")

    def test_tax_threshold_excludes_card_and_includes_taxable_freight(self):
        _, _, q, c = inputs()
        q["price"] = 150
        self.assertEqual(landed_cost(q, c, now=NOW)["tax_krw"], "0")
        q["price"] = 151
        c["taxable_freight_krw"] = 1000
        self.assertEqual(float(landed_cost(q, c, now=NOW)["tax_krw"]), (151 * 1500 + 1000) * .18)

    def test_untrusted_404_403_or_failed_json_cannot_stop(self):
        for status in (404, 403, 429, 500, 0):
            r, m, q, c = inputs()
            q["http_status"] = status
            self.assertEqual(plan_one(r, m, q, c, now=NOW)["action"], "hold")

    def test_confirmed_product_page_404_stops_without_cost(self):
        r, m, q, _ = inputs()
        q.update(http_status=404, not_found_confirmed=True, source_page_status=404, redirected=False)
        self.assertEqual(plan_one(r, m, q, {}, now=NOW)["action"], "stop")
        q["redirected"] = True
        self.assertEqual(plan_one(r, m, q, {}, now=NOW)["action"], "hold")

    def test_expired_or_future_observation_holds(self):
        for at in (NOW - 86401, NOW + 1):
            r, m, q, c = inputs()
            q["observed_at"] = at
            self.assertEqual(plan_one(r, m, q, c, now=NOW)["action"], "hold")

    def test_unknown_option_coverage_holds(self):
        r, m, q, c = inputs()
        r["variant_coverage"] = "unverified"
        self.assertEqual(plan_one(r, m, q, c, now=NOW)["action"], "hold")

    def test_plan_tampering_and_expiry(self):
        p = plan_one(*inputs(), now=NOW)
        validate_plan(p, now=NOW)
        with self.assertRaises(Hold):
            validate_plan(p, now=NOW + 3601)
        p["target_buyer_price"] = 1
        with self.assertRaises(Hold):
            validate_plan(p, now=NOW)

    def test_invalid_numbers(self):
        for v in (True, None, "NaN", "Infinity", -1):
            with self.subTest(v=v), self.assertRaises(Hold):
                number(v)


class FakeDriver:
    def __init__(self):
        self.current = {"price": 10000}
        self.calls = 0
        self.timeout = False

    def prepare(self, plan):
        return dict(self.current), {"price": plan["target_buyer_price"]}

    def read(self, listing):
        return {}, dict(self.current)

    def change(self, listing, expected, desired):
        if self.current != expected:
            raise Hold("conflict")
        self.calls += 1
        self.current = dict(desired)
        if self.timeout:
            raise TimeoutError
        return dict(self.current)


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "journal.jsonl"
        self.journal = Journal(self.path)
        self.driver = FakeDriver()
        self.plan = plan_one(*inputs(), now=NOW)

    def test_preview_never_writes_or_creates_journal(self):
        self.assertEqual(apply(self.plan, self.driver, self.journal, now=NOW)["state"], "preview")
        self.assertEqual(self.driver.calls, 0)
        self.assertFalse(self.path.exists())

    def test_durable_before_record_exists_before_send(self):
        change = self.driver.change
        def inspect(listing, before, after):
            first = json.loads(self.path.read_text().splitlines()[0])
            self.assertEqual(first["state"], "prepared")
            self.assertEqual(first["before"], before)
            return change(listing, before, after)
        self.driver.change = inspect
        self.assertEqual(apply(self.plan, self.driver, self.journal, now=NOW, execute=True)["state"], "verified")

    def test_timeout_reconcile_never_resends(self):
        self.driver.timeout = True
        with self.assertRaises(Hold):
            apply(self.plan, self.driver, self.journal, now=NOW, execute=True)
        with self.assertRaises(Hold):
            apply(self.plan, self.driver, self.journal, now=NOW, execute=True)
        self.assertEqual(self.driver.calls, 1)
        self.assertEqual(reconcile(self.plan["plan_id"], self.driver, self.journal, now=NOW)["state"], "verified")
        self.assertEqual(self.driver.calls, 1)

    def test_rollback_and_duplicate_prevention(self):
        apply(self.plan, self.driver, self.journal, now=NOW, execute=True)
        rollback(self.plan["plan_id"], self.driver, self.journal, now=NOW, execute=True)
        self.assertEqual(self.driver.current, {"price": 10000})
        with self.assertRaises(Hold):
            rollback(self.plan["plan_id"], self.driver, self.journal, now=NOW, execute=True)

    def test_rollback_preserves_other_operator_change(self):
        apply(self.plan, self.driver, self.journal, now=NOW, execute=True)
        self.driver.current = {"price": 99999}
        with self.assertRaises(Hold):
            rollback(self.plan["plan_id"], self.driver, self.journal, now=NOW, execute=True)
        self.assertEqual(self.driver.current, {"price": 99999})

    def test_journal_failure_prevents_market_write(self):
        self.path.write_text("broken json")
        with self.assertRaises(Hold):
            apply(self.plan, self.driver, self.journal, now=NOW, execute=True)
        self.assertEqual(self.driver.calls, 0)

    def uncertain(self, state="unknown", plan=None):
        plan = plan or self.plan
        before, after = self.driver.prepare(plan)
        with self.journal.locked() as (_, append):
            append({"plan_id": plan["plan_id"], "at": NOW, "listing": plan["listing"],
                    "before": before, "after": after, "state": state})

    def test_new_plan_id_cannot_retry_unresolved_listing(self):
        for state in ("prepared", "unknown", "rollback_prepared", "rollback_unknown", "conflict"):
            with self.subTest(state=state):
                self.path.write_text("")
                self.uncertain(state)
                newer = plan_one(*inputs(), now=NOW + 1)
                self.assertNotEqual(newer["plan_id"], self.plan["plan_id"])
                with self.assertRaisesRegex(Hold, "listing_has_unresolved_attempt"):
                    apply(newer, self.driver, self.journal, now=NOW + 1, execute=True)
                self.assertEqual(self.driver.calls, 0)

    def test_reconcile_not_applied_allows_fresh_plan(self):
        self.uncertain()
        self.assertEqual(reconcile(self.plan["plan_id"], self.driver, self.journal, now=NOW)["state"], "not_applied")
        newer = plan_one(*inputs(), now=NOW + 1)
        self.assertEqual(apply(newer, self.driver, self.journal, now=NOW + 1, execute=True)["state"], "verified")
        self.assertEqual(self.driver.calls, 1)

    def test_unresolved_other_account_does_not_block(self):
        self.uncertain()
        row, mapping, quote, costs = inputs()
        row["account"] = mapping["account"] = "chezgoga"
        other = plan_one(row, mapping, quote, costs, now=NOW)
        self.assertEqual(apply(other, self.driver, self.journal, now=NOW, execute=True)["state"], "verified")

    def test_unresolved_other_listing_does_not_block(self):
        self.uncertain()
        row, mapping, quote, costs = inputs()
        row["listing_id"] = mapping["listing_id"] = "456"
        other = plan_one(row, mapping, quote, costs, now=NOW)
        self.assertEqual(apply(other, self.driver, self.journal, now=NOW, execute=True)["state"], "verified")

    def test_rollback_blocked_by_another_unresolved_plan(self):
        apply(self.plan, self.driver, self.journal, now=NOW, execute=True)
        newer = plan_one(*inputs(), now=NOW + 1)
        self.uncertain(plan=newer)
        with self.assertRaisesRegex(Hold, "listing_has_unresolved_attempt"):
            rollback(self.plan["plan_id"], self.driver, self.journal, now=NOW, execute=True)
        self.assertEqual(self.driver.calls, 1)

    def test_reconcile_handles_legacy_multiple_uncertain_attempts(self):
        self.uncertain()
        newer = plan_one(*inputs(), now=NOW + 1)
        self.uncertain(plan=newer)
        for plan in (self.plan, newer):
            self.assertEqual(reconcile(plan["plan_id"], self.driver, self.journal, now=NOW)["state"], "not_applied")
        self.assertEqual(self.driver.calls, 0)

    def test_valid_json_with_missing_journal_fields_blocks_send(self):
        self.path.write_text('{"state":"unknown"}\n')
        with self.assertRaisesRegex(Hold, "journal_corrupt"):
            apply(self.plan, self.driver, self.journal, now=NOW, execute=True)
        self.assertEqual(self.driver.calls, 0)

    def test_torn_last_line_blocks_send(self):
        self.uncertain()
        self.path.write_text(self.path.read_text().rstrip("\n"))
        with self.assertRaisesRegex(Hold, "journal_corrupt"):
            apply(self.plan, self.driver, self.journal, now=NOW, execute=True)
        self.assertEqual(self.driver.calls, 0)

    def test_same_plan_cannot_change_listing_identity_in_journal(self):
        self.uncertain()
        changed = copy.deepcopy(self.plan)
        changed["listing"]["listing_id"] = "456"
        self.uncertain(plan=changed)
        with self.assertRaisesRegex(Hold, "journal_corrupt"):
            apply(self.plan, self.driver, self.journal, now=NOW, execute=True)
        self.assertEqual(self.driver.calls, 0)


def helpers():
    return (lambda op: {"kind": "none"}, lambda price, disc: price, lambda target, disc: target)


class FakeUploader:
    account = "gocosmos"
    def __init__(self):
        self.doc = {"originProduct": {"salePrice": 10000, "statusType": "SALE", "name": "unchanged",
                    "detailAttribute": {"sellerCodeInfo": {"sellerManagementCode": "a" * 24}}}}
        self.calls = []
    def _api_request(self, method, path, data=None, *, max_attempts=3):
        if max_attempts != 1:
            raise AssertionError("takeover must disable implicit retries")
        self.calls.append(method)
        if method == "PUT":
            self.doc = copy.deepcopy(data)
            return {}
        return copy.deepcopy(self.doc)


class AdapterTests(unittest.TestCase):
    def test_naver_price_readback_preserves_other_fields(self):
        up = FakeUploader()
        driver = NaverTakeover(up, helpers())
        p = plan_one(*inputs(), now=NOW)
        before, after = driver.prepare(p)
        driver.change(p["listing"], before, after)
        self.assertEqual(up.doc["originProduct"]["name"], "unchanged")
        self.assertEqual(up.calls, ["GET", "GET", "PUT", "GET"])

    def test_naver_mismatched_account_does_not_call(self):
        up = FakeUploader()
        driver = NaverTakeover(up, helpers())
        r, _, _, _ = inputs()
        r["account"] = "chezgoga"
        with self.assertRaises(Hold):
            driver.read(r)
        self.assertEqual(up.calls, [])

    def test_naver_external_price_edit_prevents_put(self):
        up = FakeUploader()
        driver = NaverTakeover(up, helpers())
        p = plan_one(*inputs(), now=NOW)
        before, after = driver.prepare(p)
        up.doc["originProduct"]["salePrice"] = 12300
        with self.assertRaises(Hold):
            driver.change(p["listing"], before, after)
        self.assertNotIn("PUT", up.calls)

    def test_naver_options_are_not_priced_as_single_item(self):
        up = FakeUploader()
        up.doc["originProduct"]["detailAttribute"]["optionInfo"] = {"optionCombinations": [{"id": 1}]}
        with self.assertRaises(Hold):
            NaverTakeover(up, helpers()).read(inputs()[0])

    def test_shopify_uses_exact_variant_and_presentment_currency(self):
        product = {"handle": "widget", "variants": [{"id": 1, "price": 100, "available": True}, {"id": 2, "price": 10000, "available": True}]}
        with self.assertRaises(Hold):
            shopify_quote(inputs()[1]["url"], product, {"currency": "JPY"}, variant_id="", now=NOW, evidence="capture")
        q = shopify_quote(inputs()[1]["url"], product, {"currency": "JPY"}, variant_id="2", now=NOW, evidence="capture")
        self.assertEqual(q["price"], "100")
        self.assertEqual(q["currency"], "JPY")
        with self.assertRaises(Hold):
            shopify_quote(inputs()[1]["url"], product, {}, variant_id="2", now=NOW, evidence="capture")

    def test_shopify_wrong_handle_never_becomes_quote(self):
        with self.assertRaises(Hold):
            shopify_quote(inputs()[1]["url"], {"handle": "other"}, {"currency": "USD"}, variant_id="", now=NOW, evidence="capture")


if __name__ == "__main__":
    unittest.main()
