"""Account-scoped durable takeover journal in the existing PostgreSQL app_state.

Use a dedicated session connection: session advisory locks must survive each
autocommitted write-ahead event. Never fall back to memory or a transaction pooler.
"""
from __future__ import annotations

import hashlib
import json
import os
from contextlib import contextmanager
from urllib.parse import urlsplit

from src.services.percenty_takeover import Hold
from src.services.percenty_takeover_journal import latest_attempts

ACCOUNTS = {"naver": {"gocosmos", "chezgoga"}, "coupang": {"gogane", "woojoo"}}


def connect_session():
    from src.db import pg
    url = os.getenv("DATABASE_URL_DIRECT", "").strip()
    try:
        parsed = urlsplit(url)
        if (parsed.scheme not in ("postgres", "postgresql") or not parsed.hostname
                or parsed.port == 6543):
            raise ValueError
    except ValueError:
        raise Hold("journal_requires_session_database_url") from None
    return pg._connect(url, autocommit=True)


class PostgresJournal:
    def __init__(self, market, account, *, connect=None):
        if account not in ACCOUNTS.get(market, set()):
            raise Hold("journal_account_invalid")
        self.market, self.account = market, account
        self.key = f"percenty_takeover:journal:v1:{market}:{account}"
        self.lock_id = int.from_bytes(hashlib.sha256(self.key.encode()).digest()[:8], "big", signed=True)
        self.connect = connect or connect_session

    def _validate(self, events):
        if not isinstance(events, list):
            raise Hold("journal_corrupt")
        latest_attempts(events)
        for event in events:
            row = event["listing"]
            if row.get("market") != self.market or row.get("account") != self.account:
                raise Hold("journal_account_mismatch")

    @contextmanager
    def locked(self):
        conn = None
        try:
            conn = self.connect()
            if conn.autocommit is not True:
                raise Hold("journal_requires_autocommit_session")
            with conn.cursor() as cur:
                cur.execute("SELECT pg_try_advisory_lock(%s)", (self.lock_id,))
                if cur.fetchone()[0] is not True:
                    raise Hold("journal_busy")
                cur.execute("SELECT value FROM app_state WHERE key=%s", (self.key,))
                stored = cur.fetchone()
                document = stored[0] if stored else {"version": 1, "events": []}
                if isinstance(document, str):
                    document = json.loads(document)
                if not isinstance(document, dict) or document.get("version") != 1:
                    raise Hold("journal_corrupt")
                events = document.get("events")
                self._validate(events)

                def append(event):
                    # Copy before persistence so caller mutation cannot change history.
                    candidate = json.loads(json.dumps(event, ensure_ascii=False))
                    updated = [*events, candidate]
                    self._validate(updated)
                    cur.execute(
                        "INSERT INTO app_state (key,value,updated_at) VALUES (%s,%s::jsonb,now()) "
                        "ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()",
                        (self.key, json.dumps({"version": 1, "events": updated}, ensure_ascii=False)),
                    )
                    # autocommit has completed before the caller may send to a market.
                    events.append(candidate)

                yield events, append
        except Hold:
            raise
        except Exception:
            # Database errors may contain DSNs; never expose them through the CLI.
            raise Hold("journal_database_unavailable") from None
        finally:
            if conn is not None:
                conn.close()  # dedicated session closure releases its advisory lock
