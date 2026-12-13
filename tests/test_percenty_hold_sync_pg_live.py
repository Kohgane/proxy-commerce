"""Real PG serialization and durability; isolated schema, no market calls."""
import contextlib
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from src.services import percenty_hold_sync as sync
from src.services.percenty_takeover import Hold
from src.services.percenty_takeover_holds import snapshot


@pytest.mark.skipif(not os.getenv("DATABASE_URL_DIRECT"), reason="PostgreSQL integration lane only")
def test_policy_commits_and_concurrent_old_delivery_cannot_overwrite(monkeypatch):
    import psycopg
    from psycopg import sql
    schema = "hold_sync_test_" + uuid.uuid4().hex
    url = os.environ["DATABASE_URL_DIRECT"]
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        admin.execute(sql.SQL("CREATE TABLE {}.app_state (key text PRIMARY KEY,value jsonb,updated_at timestamptz)").format(sql.Identifier(schema)))

        @contextlib.contextmanager
        def tx():
            with psycopg.connect(url) as conn:
                conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
                with conn.cursor() as cur:
                    yield cur

        monkeypatch.setattr(sync, "_pg", lambda: SimpleNamespace(tx=tx))
        now = time.time()
        def incoming(n):
            return {"snapshot": snapshot('{"1":{"acc":"gogane"}}', observed_at=now + n / 1000),
                    "run_number": n, "run_attempt": 1, "run_id": str(n),
                    "source_commit": "a" * 40, "received_at": now + 1}
        try:
            with pytest.raises(Hold, match="snapshot_required"): sync.load(now=now)
            assert sync.save(incoming(1))
            assert not sync.save(incoming(1))
            def send(n):
                try: return sync.save(incoming(n))
                except Hold as exc:
                    assert str(exc) == "operator_holds_delivery_superseded"
                    return False
            with ThreadPoolExecutor(max_workers=2) as executor:
                assert any(executor.map(send, [2, 3]))
            assert sync.load(now=now + 1) == incoming(3)["snapshot"]
            with tx() as cur:
                cur.execute("SELECT value FROM app_state WHERE key=%s", (sync.KEY,))
                assert cur.fetchone()[0]["run_number"] == 3
            with pytest.raises(Hold, match="superseded"): sync.save(incoming(1))
            with pytest.raises(Hold, match="stale_or_future"): sync.load(now=now + 90000)
        finally:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
