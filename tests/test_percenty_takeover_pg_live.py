"""Real PostgreSQL contract; isolated schema, never a marketplace call."""
import os
import uuid

import pytest

from src.services.percenty_takeover import Hold
from src.services.percenty_takeover_pg import PostgresJournal


@pytest.mark.skipif(not os.getenv("DATABASE_URL_DIRECT"), reason="PostgreSQL integration lane only")
def test_committed_event_survives_crash_and_excludes_second_session():
    import psycopg
    from psycopg import sql
    schema = "takeover_test_" + uuid.uuid4().hex
    url = os.environ["DATABASE_URL_DIRECT"]
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        admin.execute(sql.SQL("CREATE TABLE {}.app_state (key text PRIMARY KEY, value jsonb, updated_at timestamptz)").format(sql.Identifier(schema)))

        def connect():
            conn = psycopg.connect(url, autocommit=True)
            conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
            return conn

        one = PostgresJournal("naver", "gocosmos", connect=connect)
        two = PostgresJournal("naver", "gocosmos", connect=connect)
        event = {"plan_id": "crash-test", "state": "prepared", "before": {"price": 1},
                 "after": {"price": 2}, "listing": {"market": "naver", "account": "gocosmos", "listing_id": "1"}}
        try:
            with pytest.raises(Hold, match="journal_database_unavailable"):
                with one.locked() as (_, append):
                    append(event)
                    with psycopg.connect(url, autocommit=True) as observer:
                        result = observer.execute(sql.SQL("SELECT value FROM {}.app_state WHERE key=%s").format(sql.Identifier(schema)), (one.key,)).fetchone()[0]
                        assert result["events"] == [event]  # committed before outer exit
                    with pytest.raises(Hold, match="journal_busy"):
                        with two.locked(): pass
                    raise RuntimeError("simulate interrupted process")
            with two.locked() as (events, append):
                assert events == [event]
                append({**event, "state": "not_applied"})
            with one.locked() as (events, _):
                assert [e["state"] for e in events] == ["prepared", "not_applied"]
        finally:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
