import copy
import json
import tempfile
import unittest
from pathlib import Path

from src.services.percenty_takeover import Hold, plan_one
from src.services.percenty_takeover_coupang import CoupangTakeover
from src.services.percenty_takeover_journal import Journal, apply, reconcile, rollback
from tests.test_percenty_takeover import inputs, NOW


class Transport:
    account, vendor_id = "gogane", "fixture-vendor"

    def __init__(self):
        self.product = {"sellerProductId": 456, "vendorId": self.vendor_id, "statusName": "승인완료",
                        "items": [{"vendorItemId": 123, "sellerProductItemId": 789,
                                   "externalVendorSku": "a" * 24, "itemName": "one"}]}
        self.inv = {"sellerItemId": 123, "salePrice": 10000, "onSale": True, "amountInStock": 9}
        self.calls, self.fail_after_write, self.bad_readback = [], False, False

    def _api_request(self, method, path, data=None, *, max_attempts=3):
        self.calls.append((method, path, max_attempts))
        if method == "PUT":
            if not self.bad_readback:
                if "/prices/" in path:
                    self.inv["salePrice"] = int(path.split("/prices/")[1].split("?")[0])
                else:
                    self.inv["onSale"] = path.endswith("/resume")
            if self.fail_after_write:
                raise TimeoutError("accepted but response lost")
            return {"code": "SUCCESS"}
        return {"code": "SUCCESS", "data": copy.deepcopy(self.inv if path.endswith("/inventories") else self.product)}


class CoupangTests(unittest.TestCase):
    def setUp(self):
        self.up = Transport()
        self.driver = CoupangTakeover(self.up, clock=lambda: NOW)
        row, self.mapping, self.quote, self.costs = inputs("coupang")
        row["seller_product_id"] = "456"
        self.row = self.driver.detail(row, now=NOW)
        self.plan = plan_one(self.row, self.mapping, self.quote, self.costs, now=NOW)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.journal = Journal(str(Path(self.tmp.name) / "journal.jsonl"))
        from src.services.percenty_takeover_holds import snapshot
        holds = Path(self.tmp.name) / "holds.json"
        holds.write_text(json.dumps(snapshot("{}", observed_at=NOW)), encoding="utf-8")
        self.driver.price_holds = str(holds)

    def test_successful_detail_clears_inventory_hold(self):
        row = self.driver.detail({**self.row, "detail_hold": "fresh_inventory_detail_required"}, now=NOW)
        self.assertNotIn("detail_hold", row)
        self.assertEqual(row["variant_coverage"], "exact")

    def test_price_apply_readback_and_rollback(self):
        self.assertEqual(self.plan["action"], "price")
        self.assertEqual(apply(self.plan, self.driver, self.journal, now=NOW, execute=True)["state"], "verified")
        self.assertEqual(self.up.inv["salePrice"], self.plan["target_buyer_price"])
        self.assertEqual(rollback(self.plan["plan_id"], self.driver, self.journal, now=NOW, execute=True)["state"], "rolled_back")
        self.assertEqual(self.up.inv["salePrice"], 10000)
        self.assertEqual(self.up.inv["amountInStock"], 9)
        self.assertTrue(all(n == 1 for _, _, n in self.up.calls))

    def test_timeout_records_unknown_then_reconciles_without_resend(self):
        self.up.fail_after_write = True
        with self.assertRaisesRegex(Hold, "outcome_unknown"):
            apply(self.plan, self.driver, self.journal, now=NOW, execute=True)
        self.assertEqual(reconcile(self.plan["plan_id"], self.driver, self.journal, now=NOW)["state"], "verified")
        self.assertEqual(sum(m == "PUT" for m, _, _ in self.up.calls), 1)

    def test_wrong_parent_owner_option_code_or_inventory_never_writes(self):
        for target, key, value in [(self.up.product, "vendorId", "other"),
                                   (self.up.product, "sellerProductId", 999),
                                   (self.up.product["items"][0], "externalVendorSku", "other"),
                                   (self.up.product["items"][0], "vendorItemId", 999),
                                   (self.up.inv, "sellerItemId", 999),
                                   (self.up.inv, "salePrice", True),
                                   (self.up.inv, "onSale", "true")]:
            with self.subTest(key=key):
                old = target[key]
                target[key] = value
                with self.assertRaises(Hold):
                    apply(self.plan, self.driver, self.journal, now=NOW, execute=True)
                target[key] = old
        self.assertFalse(any(m == "PUT" for m, _, _ in self.up.calls))

    def test_unknown_active_stale_or_wrong_account_coupon_blocks_pricing(self):
        for audit in [None, {**self.row["coupon_evidence"], "seller_coupon_active": True},
                      {**self.row["coupon_evidence"], "observed_at": NOW - 3601},
                      {**self.row["coupon_evidence"], "account": "woojoo"}]:
            row = {**self.row, "coupon_evidence": audit}
            self.assertEqual(plan_one(row, self.mapping, self.quote, self.costs, now=NOW)["action"], "hold")
            self.assertIsNone(self.driver.detail(row, now=NOW)["buyer_price"])

    def test_stop_and_rollback_without_coupon_assumption(self):
        row = {**self.row, "coupon_evidence": None, "buyer_price": None}
        quote = {**self.quote, "http_status": 404, "source_page_status": 404,
                 "not_found_confirmed": True, "redirected": False}
        plan = plan_one(row, self.mapping, quote, {}, now=NOW)
        self.assertEqual(plan["action"], "stop")
        apply(plan, self.driver, self.journal, now=NOW, execute=True)
        self.assertFalse(self.up.inv["onSale"])
        rollback(plan["plan_id"], self.driver, self.journal, now=NOW, execute=True)
        self.assertTrue(self.up.inv["onSale"])

    def test_external_change_blocks_write_and_rollback(self):
        before, after = self.driver.prepare(self.plan)
        self.up.inv["salePrice"] = 11000
        with self.assertRaisesRegex(Hold, "changed_before_send"):
            self.driver.change(self.row, before, after)
        self.up.inv["salePrice"] = 10000
        apply(self.plan, self.driver, self.journal, now=NOW, execute=True)
        self.up.inv["salePrice"] += 100
        with self.assertRaisesRegex(Hold, "changed_after_apply"):
            rollback(self.plan["plan_id"], self.driver, self.journal, now=NOW, execute=True)

    def test_wrong_account_rejected_before_network(self):
        self.up.calls.clear()
        with self.assertRaisesRegex(Hold, "account_mismatch"):
            self.driver.read({**self.row, "account": "woojoo"})
        self.assertEqual(self.up.calls, [])

    def test_unverified_write_response_is_not_success(self):
        self.up.bad_readback = True
        with self.assertRaisesRegex(Hold, "outcome_unknown"):
            apply(self.plan, self.driver, self.journal, now=NOW, execute=True)
        self.assertEqual(reconcile(self.plan["plan_id"], self.driver, self.journal, now=NOW)["state"], "not_applied")

    def test_multi_option_requires_explicit_source_variant(self):
        self.up.product["items"].append({"vendorItemId": 124, "externalVendorSku": "b" * 24})
        row = self.driver.detail(self.row, now=NOW)
        self.assertEqual(row["variant_coverage"], "unverified")
        self.assertEqual(plan_one(row, self.mapping, self.quote, self.costs, now=NOW)["action"], "hold")

    def test_cli_driver_rejects_cross_market_account_before_credentials(self):
        from scripts.percenty_takeover import make_driver
        for market, account in [("coupang", "chezgoga"), ("naver", "gogane")]:
            with self.assertRaises(Hold):
                make_driver(market, account)


if __name__ == "__main__":
    unittest.main()
