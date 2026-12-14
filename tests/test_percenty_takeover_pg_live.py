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


@pytest.mark.skipif(not os.getenv("DATABASE_URL_DIRECT"), reason="PostgreSQL integration lane only")
def test_discovery_page_commit_survives_disconnect_and_lock_excludes_peer():
    import psycopg
    from psycopg import sql
    from src.services.coupang_discovery import PostgresDiscovery, discover
    from tests.test_coupang_takeover_inventory import Up, page
    schema = "discovery_test_" + uuid.uuid4().hex
    url = os.environ["DATABASE_URL_DIRECT"]
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        admin.execute(sql.SQL("CREATE TABLE {}.app_state (key text PRIMARY KEY, value jsonb, updated_at timestamptz)").format(sql.Identifier(schema)))
        def connect():
            conn = psycopg.connect(url, autocommit=True)
            conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
            return conn
        one = PostgresDiscovery('gogane', 'A1', connect=connect)
        two = PostgresDiscovery('gogane', 'A1', connect=connect)
        try:
            discover(Up([page([1], 'next')]), one, pages=1)
            with pytest.raises(Hold, match='discovery_database_unavailable'):
                with one.locked() as (state, save):
                    assert len(state['pages']) == 1
                    with psycopg.connect(url, autocommit=True) as observer:
                        row = observer.execute(sql.SQL('SELECT value FROM {}.app_state WHERE key=%s').format(sql.Identifier(schema)), (one.key,)).fetchone()[0]
                        assert row['next_token'] == 'next'
                    with pytest.raises(Hold, match='discovery_busy'):
                        with two.locked(): pass
                    raise RuntimeError('simulated process interruption')
            result = discover(Up([page([2])]), two)
            assert result['pagination_complete'] is True
            assert result['products'] == 2
            assert result['details_complete'] is False
            with pytest.raises(Hold, match='discovery_checkpoint_invalid'):
                with PostgresDiscovery('gogane', 'WRONG', connect=connect).locked():
                    pytest.fail('owner mismatch must block')
        finally:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


@pytest.mark.skipif(not os.getenv('DATABASE_URL_DIRECT'), reason='PostgreSQL integration lane only')
def test_discovery_progress_reads_only_checkpoint_aggregates():
    import json
    import psycopg
    from psycopg import sql
    from src.seller_console.discovery_status import SQL, PARENT, OPTION, snapshot
    schema = 'progress_test_' + uuid.uuid4().hex
    with psycopg.connect(os.environ['DATABASE_URL_DIRECT'], autocommit=True) as conn:
        conn.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(schema)))
        try:
            conn.execute(sql.SQL('SET search_path TO {}').format(sql.Identifier(schema)))
            conn.execute('CREATE TABLE app_state (key text PRIMARY KEY, value jsonb)')
            parent = {'status': 'complete', 'pages': [{'rows': [{'sellerProductId': 1, 'private': 'hidden'},
                                                             {'sellerProductId': 2}]}, {'rows': []}]}
            option = {'status': 'ready', 'cursor': 1, 'options': 2, 'held_products': 0,
                      'updated_at': 1800000000, 'next_request_at': 1800000060, 'in_flight': False,
                      'vendor_id': 'private-vendor'}
            for key, value in [(PARENT + 'gogane', parent), (OPTION + 'gogane', option),
                               (OPTION + 'gogane:product:1', {'private': 'not returned'})]:
                conn.execute('INSERT INTO app_state VALUES (%s,%s::jsonb)', (key, json.dumps(value)))
            keys = [PARENT + 'gogane', OPTION + 'gogane', PARENT + 'woojoo', OPTION + 'woojoo']
            records = dict(conn.execute(SQL, (keys,)).fetchall())
            assert len(records) == 2
            assert records[PARENT + 'gogane']['products'] == 2
            assert 'private' not in json.dumps(records)
            result = snapshot(read=lambda: records, now=1800000010)
            assert result['rows'][0]['remaining'] == 1
            assert result['rows'][0]['percent'] == 50.0
            assert result['rows'][1]['state'] == '저장 기록 없음'
            assert conn.execute('SELECT count(*) FROM app_state').fetchone()[0] == 3
        finally:
            conn.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(schema)))
