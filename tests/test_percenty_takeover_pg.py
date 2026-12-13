import copy
import json
import unittest
from unittest.mock import patch

from src.services.percenty_takeover import Hold, plan_one
from src.services.percenty_takeover_journal import apply, reconcile, rollback
from src.services.percenty_takeover_pg import PostgresJournal, connect_session
from tests.test_percenty_takeover import inputs, NOW


class Database:
    def __init__(self):
        self.docs, self.locks, self.fail_write = {}, set(), False

    def connect(self):
        db = self

        class Connection:
            autocommit = True
            lock = None
            result = None

            def cursor(self): return self
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def close(self):
                if self.lock is not None:
                    db.locks.discard(self.lock)

            def execute(self, sql, args):
                if "pg_try_advisory_lock" in sql:
                    got = args[0] not in db.locks
                    if got:
                        self.lock = args[0]
                        db.locks.add(self.lock)
                    self.result = (got,)
                elif sql.startswith("SELECT value"):
                    self.result = (copy.deepcopy(db.docs[args[0]]),) if args[0] in db.docs else None
                else:
                    if db.fail_write:
                        raise RuntimeError("private DSN must not escape")
                    db.docs[args[0]] = json.loads(args[1])

            def fetchone(self): return self.result

        return Connection()


class Driver:
    def __init__(self, database, journal):
        self.database, self.journal = database, journal
        self.value, self.calls, self.lose_response = 1, 0, False

    def prepare(self, plan): return {"price": self.value}, {"price": 2}
    def read(self, listing): return {}, {"price": self.value}
    def change(self, listing, before, after):
        events = self.database.docs[self.journal.key]["events"]
        assert events[-1]["state"] in ("prepared", "rollback_prepared")
        self.calls += 1
        self.value = after["price"]
        if self.lose_response: raise TimeoutError()
        return after


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.db = Database()
        self.journal = PostgresJournal("naver", "gocosmos", connect=self.db.connect)
        self.plan = plan_one(*inputs(), now=NOW)
        self.driver = Driver(self.db, self.journal)

    def test_write_ahead_survives_new_instance_and_rollback(self):
        apply(self.plan, self.driver, self.journal, now=NOW, execute=True)
        recovered = PostgresJournal("naver", "gocosmos", connect=self.db.connect)
        self.assertEqual(rollback(self.plan["plan_id"], self.driver, recovered, now=NOW, execute=True)["state"], "rolled_back")
        self.assertEqual(self.driver.value, 1)
        self.assertFalse(self.db.locks)

    def test_response_lost_blocks_resend_and_recovers(self):
        self.driver.lose_response = True
        with self.assertRaisesRegex(Hold, "outcome_unknown"):
            apply(self.plan, self.driver, self.journal, now=NOW, execute=True)
        with self.assertRaisesRegex(Hold, "plan_already_attempted"):
            apply(self.plan, self.driver, self.journal, now=NOW, execute=True)
        self.assertEqual(reconcile(self.plan["plan_id"], self.driver, self.journal, now=NOW)["state"], "verified")
        self.assertEqual(self.driver.calls, 1)

    def test_busy_account_does_not_unlock_other_writer(self):
        with self.journal.locked():
            other = PostgresJournal("naver", "gocosmos", connect=self.db.connect)
            with self.assertRaisesRegex(Hold, "journal_busy"):
                with other.locked(): pass
            self.assertIn(self.journal.lock_id, self.db.locks)
            with PostgresJournal("naver", "chezgoga", connect=self.db.connect).locked(): pass

    def test_failed_durable_write_never_sends_or_exposes_dsn(self):
        self.db.fail_write = True
        with self.assertRaisesRegex(Hold, "^journal_database_unavailable$"):
            apply(self.plan, self.driver, self.journal, now=NOW, execute=True)
        self.assertEqual(self.driver.calls, 0)

    def test_wrong_scope_and_corrupt_history_fail_closed(self):
        with self.assertRaisesRegex(Hold, "journal_account_mismatch"):
            apply(self.plan, self.driver, PostgresJournal("naver", "chezgoga", connect=self.db.connect), now=NOW, execute=True)
        self.assertEqual(self.driver.calls, 0)
        for doc in ({}, {"version": 1, "events": None}, {"version": 1, "events": [{}]}):
            self.db.docs[self.journal.key] = doc
            with self.assertRaisesRegex(Hold, "journal_corrupt"):
                with self.journal.locked(): pass

    def test_preview_never_opens_database(self):
        with patch.object(self.journal, "connect", side_effect=AssertionError):
            self.assertEqual(apply(self.plan, self.driver, self.journal, now=NOW)["state"], "preview")

    def test_session_configuration_and_render_file_guard(self):
        from scripts.percenty_takeover import make_journal
        for url in ("", "postgres://x:p@host:6543/db", "https://host/db", "postgres://host:bad/db"):
            with patch.dict("os.environ", {"DATABASE_URL_DIRECT": url}):
                with self.assertRaisesRegex(Hold, "journal_requires_session_database_url"):
                    connect_session()
        with patch.dict("os.environ", {"RENDER": "true"}):
            with self.assertRaisesRegex(Hold, "render_requires_postgres_journal"):
                make_journal("naver", "gocosmos", "/tmp/unsafe.jsonl")
            self.assertIsInstance(make_journal("naver", "gocosmos"), PostgresJournal)


if __name__ == "__main__": unittest.main()
