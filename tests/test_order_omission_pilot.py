from datetime import datetime, timedelta, timezone
import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from scripts.order_omission_pilot import Unverified, assess, main

NOW = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)


def snapshot(role, rows=(), **overrides):
    return {
        "role": role, "market": "coupang", "account": "gogane", "complete": True,
        "start": "2026-12-07T09:00:00Z", "end": "2026-12-07T11:50:00Z",
        "captured_at": "2026-12-07T11:55:00Z", "count": len(rows), "rows": list(rows),
        **overrides,
    }


def market_row(key, *, time="2026-12-07T11:15:00Z", actionable=True):
    return {"unit_id": key, "placed_at": time, "requires_fulfillment": actionable}


def check(market, ledger, *, now=NOW):
    return assess(market, ledger, "coupang", "gogane", now=now)


class TestOrderOmissionPilot(unittest.TestCase):
    def test_verified_empty_is_clear(self):
        self.assertEqual(check(snapshot("market"), snapshot("ledger"))["status"], "clear")

    def test_counts_no_ids_leaked(self):
        rows = [market_row("DEMO-001"), market_row("DEMO-002"),
                market_row("DEMO-003", time="2026-12-07T11:47:00Z"),
                market_row("DEMO-004", actionable=False)]
        result = check(snapshot("market", rows), snapshot("ledger", [{"unit_id": "DEMO-001"}]))
        self.assertEqual((result["status"], result["matched"], result["pending_grace"], result["missing"]),
                         ("missing", 1, 1, 1))
        self.assertNotIn("DEMO", json.dumps(result))

    def test_recent_missing_stays_pending(self):
        rows = [market_row("DEMO-001", time="2026-12-07T11:47:00Z")]
        self.assertEqual(check(snapshot("market", rows), snapshot("ledger"))["status"], "pending_grace")

    def test_incomplete_is_not_clear(self):
        for role in ("market", "ledger"):
            with self.subTest(role=role), self.assertRaisesRegex(Unverified, "incomplete_source"):
                check(*(snapshot(name, complete=role != name) for name in ("market", "ledger")))

    def test_bad_ledger_is_not_clear(self):
        for change, reason in [
            ({"role": "market"}, "wrong_source_or_account"),
            ({"account": "woojoo"}, "wrong_source_or_account"),
            ({"market": "smartstore"}, "wrong_source_or_account"),
            ({"count": 1}, "row_count_mismatch"),
            ({"start": "2026-12-07T10:00:00Z"}, "window_mismatch"),
            ({"end": "2026-12-07T11:50:00"}, "timezone_required"),
            ({"captured_at": "2026-12-07T12:01:00Z"}, "invalid_window"),
        ]:
            with self.subTest(change=change), self.assertRaisesRegex(Unverified, reason):
                ledger = snapshot("ledger")
                ledger.update(change)
                check(snapshot("market"), ledger)

    def test_stale_feed_is_not_clear(self):
        with self.assertRaisesRegex(Unverified, "stale_window"):
            check(snapshot("market"), snapshot("ledger"), now=NOW + timedelta(hours=2))

    def test_duplicate_unit_is_not_silently_collapsed(self):
        rows = [market_row("DEMO-001"), market_row("DEMO-001", actionable=False)]
        with self.assertRaisesRegex(Unverified, "duplicate_unit_id"):
            check(snapshot("market", rows), snapshot("ledger"))

    def test_arbitrary_export_columns_never_pass(self):
        row = {**market_row("DEMO-001"), "address": "synthetic address"}
        with self.assertRaisesRegex(Unverified, "invalid_row"):
            check(snapshot("market", [row]), snapshot("ledger"))

    def test_unexpected_ledger_unit_is_not_clear(self):
        with self.assertRaisesRegex(Unverified, "ledger_contains_unknown_unit"):
            check(snapshot("market"), snapshot("ledger", [{"unit_id": "DEMO-001"}]))

    def test_cli_failed_file_does_not_echo_path(self):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = main([
                "--market", "coupang", "--account", "gogane",
                "--market-snapshot", "not-a-local-file-abc-123",
                "--ledger-snapshot", "not-a-local-file-def-456",
            ])
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(out.getvalue()), {"status": "unverified", "reason": "unreadable_snapshot"})

    def test_cli_detects_missing_without_echoing_id(self):
        now = datetime.now(timezone.utc)
        end = now - timedelta(minutes=1)
        start = end - timedelta(hours=1)
        window = dict(start=start.isoformat(), end=end.isoformat(), captured_at=now.isoformat())
        files = {
            "market": snapshot("market", [market_row("DEMO-001", time=start.isoformat())], **window),
            "ledger": snapshot("ledger", **window),
        }
        out = io.StringIO()
        with patch("scripts.order_omission_pilot._read", files.__getitem__), redirect_stdout(out):
            rc = main([
                "--market", "coupang", "--account", "gogane",
                "--market-snapshot", "market", "--ledger-snapshot", "ledger",
            ])
        self.assertEqual(rc, 1)
        self.assertEqual(json.loads(out.getvalue())["missing"], 1)
        self.assertNotIn("DEMO", out.getvalue())


if __name__ == "__main__":
    unittest.main()
