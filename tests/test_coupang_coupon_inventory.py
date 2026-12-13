import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from src.services.percenty_takeover import Hold
from src.services.percenty_takeover_coupons import CoupangCouponInventory


class Up:
    account = "gogane"
    vendor_id = "A1"

    def __init__(self, replies):
        self.replies, self.calls = iter(replies), []

    def _api_request(self, method, path, *, max_attempts):
        assert method == "GET" and max_attempts == 1
        self.calls.append(path)
        return next(self.replies)


def coupon(cid=1):
    return {"couponId": cid, "status": "APPLIED", "discount": 10}


def item(vid=11, cid=1):
    return {"couponId": cid, "vendorItemId": vid, "status": "APPLIED"}


def page(rows, current=1, total=None):
    total = len(rows) if total is None else total
    return {"code": 200, "data": {"success": True, "content": rows,
        "pagination": {"currentPage": current, "countPerPage": 100,
                       "totalPages": (total + 99) // 100, "totalElements": total}}}


class CouponInventoryTests(unittest.TestCase):
    def test_default_pacing_spaces_same_vendor_requests(self):
        import src.market_throttle as throttle
        waits = []
        with patch.dict(os.environ, dict(os.environ), clear=True), \
                patch.object(throttle.time, "monotonic", return_value=0), \
                patch.object(throttle.time, "sleep", side_effect=waits.append):
            os.environ.pop("MARKET_RPS_COUPANG", None)
            throttle.reset_stats()
            try:
                for _ in range(5):
                    throttle.throttled_request(lambda: SimpleNamespace(status_code=200, headers={}),
                                               market="coupang", key="vendor-one", retries=0)
                throttle.pace("coupang", "vendor-two")
                self.assertEqual(waits, [1, 2, 3, 4])
                self.assertEqual(throttle.get_stats()["coupang:vendor-one"]["calls"], 5)
            finally:
                throttle.reset_stats()

    def test_pagination_uses_distinct_page_bases_and_counts_shared_items_once(self):
        coupons = page([coupon(1), coupon(2)])
        up = Up([coupons,
                 page([item(v) for v in range(1, 101)], 0, 101),
                 page([item(101)], 1, 101),
                 page([item(1, 2)], 0), coupons])
        result = CoupangCouponInventory(up, clock=iter([100, 120]).__next__).snapshot()
        self.assertEqual((result["coupon_count"], result["assignment_count"],
                          result["unique_item_count"]), (2, 102, 101))
        self.assertIn("page=1", up.calls[0])
        self.assertIn("page=0", up.calls[1])
        self.assertIn("page=1", up.calls[2])
        self.assertEqual((result["started_at"], result["finished_at"]), (100, 120))
        self.assertFalse(result["seller_coupon_absence_proven"])
        self.assertNotIn("seller_coupon_active", result)

    def test_empty_inventory_does_not_prove_absence(self):
        result = CoupangCouponInventory(Up([page([]), page([])])).snapshot()
        self.assertEqual(result["coupon_count"], 0)
        self.assertFalse(result["seller_coupon_absence_proven"])

    def test_request_errors_never_become_empty_inventory(self):
        for response in ({"code": "SUCCESS", "data": []},
                         {"code": 200, "error": "timeout"},
                         {"code": 200, "data": {"success": False}}, None):
            with self.subTest(response=response), self.assertRaisesRegex(Hold, "request_failed"):
                CoupangCouponInventory(Up([response])).snapshot()

    def test_invalid_pagination_aborts(self):
        for field, value in (("currentPage", 0), ("countPerPage", 10),
                             ("totalElements", True), ("totalPages", 2)):
            response = page([coupon()])
            response["data"]["pagination"][field] = value
            with self.subTest(field=field), self.assertRaisesRegex(Hold, "incomplete"):
                CoupangCouponInventory(Up([response])).snapshot()
        with self.assertRaisesRegex(Hold, "incomplete"):
            CoupangCouponInventory(Up([page([coupon()], total=101)])).snapshot()

    def test_page_count_change_and_page_limit_abort(self):
        first = page([coupon(i) for i in range(1, 101)], total=101)
        with self.assertRaisesRegex(Hold, "pagination_changed"):
            CoupangCouponInventory(Up([first, page([coupon(101), coupon(102)], 2, 102)])).snapshot()
        with self.assertRaisesRegex(Hold, "page_limit_reached"):
            CoupangCouponInventory(Up([first])).snapshot(max_pages=1)
        for invalid in (True, 0, 10001, "10"):
            with self.assertRaisesRegex(Hold, "page_limit_invalid"):
                CoupangCouponInventory(Up([])).snapshot(max_pages=invalid)

    def test_duplicate_coupons_or_invalid_identity_abort(self):
        with self.assertRaisesRegex(Hold, "duplicate"):
            CoupangCouponInventory(Up([page([coupon(1), coupon("01")])])).snapshot()
        for invalid in (None, True, 0, "-1", "１", "1/2"):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(Hold, "identity_invalid"):
                CoupangCouponInventory(Up([page([coupon(invalid)])])).snapshot()

    def test_item_owner_status_duplicates_and_missing_ids_abort(self):
        cases = [([item(cid=2)], "owner_mismatch"),
                 ([{**item(), "status": "PAUSED"}], "status_mismatch"),
                 ([item(), item()], "duplicate_item"),
                 ([item(vid=None)], "identity_invalid")]
        for rows, reason in cases:
            with self.subTest(reason=reason), self.assertRaisesRegex(Hold, reason):
                CoupangCouponInventory(Up([page([coupon()]), page(rows, 0)])).snapshot()

    def test_outer_list_change_aborts(self):
        changed = coupon(); changed["discount"] = 7
        with self.assertRaisesRegex(Hold, "list_changed"):
            CoupangCouponInventory(Up([page([coupon()]), page([], 0), page([changed])])).snapshot()

    def test_scoped_snapshot_cannot_unlock_existing_price_guard(self):
        from src.services.percenty_takeover_coupang import coupon_absence
        result = CoupangCouponInventory(Up([page([]), page([])])).snapshot()
        with self.assertRaisesRegex(Hold, "coupon_evidence_required"):
            coupon_absence({"account": "gogane", "listing_id": "11",
                            "coupon_evidence": result}, now=100)

    def test_cli_writes_private_snapshot_and_refuses_overwrite(self):
        from scripts.percenty_takeover import main
        up = Up([page([]), page([]), page([]), page([])])
        selected = []
        def uploader(account):
            selected.append(account)
            return up
        with tempfile.TemporaryDirectory() as folder, patch.dict("sys.modules", {
            "src.services.cp_sale_fix": SimpleNamespace(_uploader=uploader)
        }):
            path = Path(folder) / "coupons.json"
            args = ["coupang-coupons", "--account", "gogane", "--output", str(path)]
            self.assertEqual(main(args), 0)
            saved = json.loads(path.read_text())
            self.assertEqual(saved["scope"], "APPLIED_instant_coupons_only")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            before = path.read_bytes()
            with self.assertRaises(FileExistsError):
                main(args)
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(selected, ["gogane", "gogane"])


if __name__ == "__main__":
    unittest.main()
