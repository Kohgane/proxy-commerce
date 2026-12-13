import unittest
import json
import tempfile
from pathlib import Path
from src.services.percenty_takeover import Hold
from src.services.percenty_takeover_coupang import CoupangTakeover

class Up:
    account = "gogane"
    vendor_id = "A1"
    def __init__(self, responses):
        self.responses, self.calls = iter(responses), []
    def _api_request(self, method, path, *, max_attempts):
        assert method == "GET" and max_attempts == 1
        self.calls.append(path)
        return next(self.responses)

def page(ids, token=""):
    return {"code": "SUCCESS", "nextToken": token, "data": [
        {"sellerProductId": x, "vendorId": "A1"} for x in ids]}

def detail(sid=1, vid=11, sku="source"):
    return {"code": "SUCCESS", "data": {"sellerProductId": sid,
        "vendorId": "A1", "items": [{"vendorItemId": vid, "externalVendorSku": sku}]}}

class InventoryTests(unittest.TestCase):
    def test_two_pages_exact_options(self):
        up = Up([page([1], "2"), page([2]), detail(), detail(2, 22)])
        result = CoupangTakeover(up).listings(now=100)
        self.assertEqual([r["listing_id"] for r in result["listings"]], ["11", "22"])
        self.assertTrue(result["details_complete"])
        self.assertIn("nextToken=2", up.calls[1])
        self.assertTrue(all(r["detail_hold"] for r in result["listings"]))
    def test_page_failures_abort(self):
        cases = [([page([1], "2"), page([1])], "duplicate"),
                 ([page([1], "2"), page([2], "2")], "cycle"),
                 ([{"code": "SUCCESS", "data": []}], "incomplete"),
                 ([{"code": "ERROR"}], "request_failed"),
                 ([page([1], "2")], "page_limit")]
        for replies, reason in cases:
            with self.subTest(reason=reason), self.assertRaisesRegex(Hold, reason):
                CoupangTakeover(Up(replies)).listings(now=100, max_pages=1 if reason == "page_limit" else 100)
    def test_missing_option_or_sku_held(self):
        for doc in [detail(vid=None), detail(sku=""), {"code": "ERROR"}]:
            with self.subTest(doc=doc):
                result = CoupangTakeover(Up([page([1]), doc])).listings(now=100)
                self.assertFalse(result["details_complete"])
                self.assertEqual(result["listings"], [])
                self.assertEqual(len(result["held"]), 1)
    def test_duplicate_option_across_parents_aborts(self):
        with self.assertRaisesRegex(Hold, "identity_conflict"):
            CoupangTakeover(Up([page([1, 2]), detail(), detail(2)])).listings(now=100)
    def test_wrong_owner_aborts(self):
        doc = page([1]); doc["data"][0]["vendorId"] = "OTHER"
        with self.assertRaisesRegex(Hold, "owner_mismatch"):
            CoupangTakeover(Up([doc])).listings(now=100)
    def test_incomplete_snapshot_rejected_by_cli_reader(self):
        from scripts.percenty_takeover import read_listings
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "inventory.json"
            for snapshot in ({"listings": [], "pagination_complete": False},
                             {"listings": [], "pagination_complete": True, "details_complete": False},
                             {"listings": [], "pagination_complete": True, "details_complete": True, "held": [1]}):
                path.write_text(json.dumps(snapshot))
                with self.assertRaisesRegex(Hold, "incomplete"):
                    read_listings(path)
            path.write_text(json.dumps({"listings": [], "pagination_complete": True,
                                        "details_complete": True, "held": []}))
            self.assertEqual(read_listings(path), [])

    def test_empty_account(self):
        result = CoupangTakeover(Up([page([])])).listings(now=100)
        self.assertEqual(result["products"], 0)
        self.assertTrue(result["details_complete"])

if __name__ == "__main__":
    unittest.main()
