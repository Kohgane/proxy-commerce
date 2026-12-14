import copy
import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from src.services.coupang_discovery import COOLDOWN, connect_runtime_session, discover, validate
from src.services.percenty_takeover import Hold
from tests.test_coupang_takeover_inventory import Up, page


class Clock:
    def __init__(self):
        self.now = 1000
    def __call__(self):
        return self.now
    def sleep(self, seconds):
        self.now += seconds


class Store:
    account, vendor = 'gogane', 'A1'
    def __init__(self):
        self.state = None
        self.fail = False
    @contextmanager
    def locked(self):
        def save(state):
            if self.fail:
                raise Hold('db_offline')
            validate(state, self.account, self.vendor)
            self.state = copy.deepcopy(state)
        yield copy.deepcopy(self.state), save


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.store, self.clock = Store(), Clock()
    def run_pages(self, responses, pages=10):
        up = Up(responses)
        result = discover(up, self.store, pages=pages, clock=self.clock, sleep=self.clock.sleep)
        return result, up

    def test_resume_exact_cursor_without_refetching_saved_pages(self):
        first, _ = self.run_pages([page([1], 'next')], pages=1)
        self.assertFalse(first['pagination_complete'])
        second, up = self.run_pages([page([2])])
        self.assertIn('nextToken=next', up.calls[0])
        self.assertEqual(second['products'], 2)
        self.assertTrue(second['pagination_complete'])
        self.assertFalse(second['details_complete'])
        self.assertGreaterEqual(self.clock.now, 1002.5)
        complete, up = self.run_pages([])
        self.assertEqual(up.calls, [])
        self.assertEqual(complete, second)

    def test_error_stops_preserves_pages_and_cooldown_survives_new_runner(self):
        result, up = self.run_pages([page([1], 'next'), {'error': 'HTTP429'}, page([2])])
        self.assertEqual(len(up.calls), 2)
        self.assertEqual(result['products'], 1)
        self.assertEqual(result['status'], 'paused')
        _, up = self.run_pages([])
        self.assertEqual(up.calls, [])
        self.clock.now += COOLDOWN
        result, up = self.run_pages([page([2])])
        self.assertIn('nextToken=next', up.calls[0])
        self.assertTrue(result['pagination_complete'])

    def test_crash_after_send_saves_inflight_and_cools_down(self):
        up = Up([])
        def interrupted(*args, **kwargs):
            raise KeyboardInterrupt
        up._api_request = interrupted
        with self.assertRaises(KeyboardInterrupt):
            discover(up, self.store, clock=self.clock, sleep=self.clock.sleep)
        self.assertTrue(self.store.state['in_flight'])
        result, up = self.run_pages([])
        self.assertEqual(up.calls, [])
        self.assertEqual(result['reason'], 'interrupted_request')
        self.clock.now += COOLDOWN
        result, _ = self.run_pages([page([])])
        self.assertTrue(result['pagination_complete'])

    def test_db_failure_prevents_network(self):
        self.store.fail = True
        up = Up([page([])])
        with self.assertRaisesRegex(Hold, 'db_offline'):
            discover(up, self.store, clock=self.clock, sleep=self.clock.sleep)
        self.assertFalse(up.calls)

    def test_corrupt_checkpoint_and_wrong_vendor_prevent_network(self):
        self.run_pages([page([1], 'next')], pages=1)
        original = copy.deepcopy(self.store.state)
        for mutate in (lambda s: s.update(vendor_id='OTHER'),
                       lambda s: s['pages'][0]['rows'][0].update(sellerProductId=7),
                       lambda s: s.update(next_token='different')):
            self.store.state = copy.deepcopy(original)
            mutate(self.store.state)
            up = Up([])
            with self.assertRaisesRegex(Hold, 'checkpoint_invalid'):
                discover(up, self.store, clock=self.clock, sleep=self.clock.sleep)
            self.assertFalse(up.calls)

    def test_duplicate_cycle_owner_and_schema_fail_closed(self):
        wrong = page([2]); wrong['data'][0]['vendorId'] = 'OTHER'
        for bad in (page([1]), page([2], 'next'), wrong,
                    {'code': 'SUCCESS', 'data': []}, page([], 'more')):
            with self.subTest(bad=bad):
                self.store = Store()
                result, up = self.run_pages([page([1], 'next'), bad])
                self.assertEqual(result['status'], 'blocked')
                self.assertEqual(result['products'], 1)
                self.assertEqual(len(up.calls), 2)
                _, again = self.run_pages([])
                self.assertFalse(again.calls)

    def test_connection_exception_redacted_and_stops(self):
        up = Up([])
        def failed(*args, **kwargs):
            raise RuntimeError('secret connection material')
        up._api_request = failed
        result = discover(up, self.store, clock=self.clock, sleep=self.clock.sleep)
        self.assertEqual(result['status'], 'paused')
        self.assertNotIn('secret', json.dumps(self.store.state))

    def test_page_budget_and_age_guard(self):
        for pages in (0, 101, True, 2.5):
            with self.assertRaisesRegex(Hold, 'budget'):
                self.run_pages([], pages=pages)
        self.run_pages([page([1], 'next')], pages=1)
        self.clock.now += 86401
        result, up = self.run_pages([])
        self.assertEqual(result['status'], 'blocked')
        self.assertFalse(up.calls)

    def test_complete_parent_summary_cannot_enter_pricing(self):
        from scripts.percenty_takeover import read_listings
        result, _ = self.run_pages([page([1])])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'parents.json'
            path.write_text(json.dumps(result))
            with self.assertRaisesRegex(Hold, 'inventory_snapshot_incomplete'):
                read_listings(path)

    def test_runtime_database_is_used_even_if_direct_points_elsewhere(self):
        from src.db import pg
        runtime = 'postgresql://app:password@runtime:5432/live'
        with patch.dict('os.environ', {'DATABASE_URL': runtime,
                        'DATABASE_URL_DIRECT': 'postgresql://old:password@migration:5432/other'}), \
                patch.object(pg, '_connect') as connect:
            connect_runtime_session()
            connect.assert_called_once_with(runtime, autocommit=True)

    def test_missing_or_transaction_runtime_url_never_uses_direct_fallback(self):
        from src.db import pg
        for runtime in ('', 'https://runtime/live', 'postgresql://runtime:6543/live',
                        'postgresql://runtime:invalid/live', 'postgresql://db-pooler.example:5432/live'):
            with self.subTest(runtime=runtime), patch.dict('os.environ', {
                    'DATABASE_URL': runtime, 'SUPABASE_DB_URL': '',
                    'DATABASE_URL_DIRECT': 'postgresql://old:password@migration:5432/other'}), \
                    patch.object(pg, '_connect') as connect:
                with self.assertRaisesRegex(Hold, 'requires_runtime_session'):
                    connect_runtime_session()
                connect.assert_not_called()
