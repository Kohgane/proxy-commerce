"""Resumable, read-only parent discovery; never an actionable option inventory."""
from __future__ import annotations

import copy
import hashlib
import json
import time
from contextlib import contextmanager
from urllib.parse import urlencode, urlsplit

from src.services.percenty_takeover import Hold, fingerprint
from src.services.percenty_takeover_coupang import PRODUCT

COOLDOWN = 1800
INTERVAL = 2.5


def connect_runtime_session():
    """Use the app's runtime database, not an unrelated migration database.

    Requires a session-capable runtime URL. Never guess a pooler port or silently
    use DATABASE_URL_DIRECT: those can identify entirely different databases.
    """
    from src.db import pg
    url = pg.db_url()
    try:
        parsed = urlsplit(url)
        if (parsed.scheme not in ('postgres', 'postgresql') or not parsed.hostname
                or parsed.port == 6543 or '-pooler.' in parsed.hostname):
            raise ValueError
    except ValueError:
        raise Hold('discovery_requires_runtime_session_database') from None
    return pg._connect(url, autocommit=True)


def validate(state, account, vendor):
    try:
        if (state['version'] != 1 or state['account'] != account
                or state['vendor_id'] != vendor or not isinstance(state['pages'], list)
                or state['status'] not in ('ready', 'paused', 'blocked', 'complete')
                or type(state['in_flight']) is not bool):
            raise ValueError
        for field in ('started_at', 'updated_at', 'next_request_at'):
            if type(state[field]) not in (int, float) or not 0 <= state[field] < 1e12:
                raise ValueError
        previous, ids, tokens = None, set(), set()
        for page in state['pages']:
            if previous == '' or page['request_token'] != previous:
                raise ValueError
            rows, token = page['rows'], page['next_token']
            if (not isinstance(rows, list) or len(rows) > 100
                    or not isinstance(token, str) or len(token) > 200
                    or page['digest'] != fingerprint(rows)):
                raise ValueError
            if token and (not rows or token in tokens):
                raise ValueError
            for row in rows:
                sid = str(row.get('sellerProductId') or '')
                if (row.get('vendorId') != vendor or not sid.isascii()
                        or not sid.isdigit() or int(sid) <= 0 or sid in ids):
                    raise ValueError
                ids.add(sid)
            tokens.add(token)
            previous = token
        if state['next_token'] != previous or len(state['pages']) > 10000:
            raise ValueError
        if (state['status'] == 'complete') != (previous == ''):
            raise ValueError
    except (KeyError, ValueError, TypeError, AttributeError):
        raise Hold('discovery_checkpoint_invalid') from None


class PostgresDiscovery:
    """One session lock per account across this command's runs on a shared DB."""
    def __init__(self, account, vendor, *, connect=None):
        if account not in ('gogane', 'woojoo') or not isinstance(vendor, str) or not vendor:
            raise Hold('explicit_coupang_account_required')
        self.account, self.vendor = account, vendor
        self.key = f'percenty:discovery:v1:coupang:{account}'
        self.lock_id = int.from_bytes(hashlib.sha256(self.key.encode()).digest()[:8], 'big', signed=True)
        self.connect = connect or connect_runtime_session

    @contextmanager
    def locked(self):
        conn = None
        try:
            conn = self.connect()
            if conn.autocommit is not True:
                raise Hold('discovery_requires_autocommit_session')
            with conn.cursor() as cur:
                cur.execute('SELECT pg_try_advisory_lock(%s)', (self.lock_id,))
                if cur.fetchone()[0] is not True:
                    raise Hold('discovery_busy')
                cur.execute('SELECT value FROM app_state WHERE key=%s', (self.key,))
                row = cur.fetchone()
                state = row[0] if row else None
                if isinstance(state, str):
                    state = json.loads(state)
                if state is not None:
                    validate(state, self.account, self.vendor)

                def save(candidate):
                    validate(candidate, self.account, self.vendor)
                    cur.execute(
                        'INSERT INTO app_state (key,value,updated_at) VALUES (%s,%s::jsonb,now()) '
                        'ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()',
                        (self.key, json.dumps(candidate, ensure_ascii=False, allow_nan=False)),
                    )
                yield state, save
        except Hold:
            raise
        except Exception:
            raise Hold('discovery_database_unavailable') from None
        finally:
            if conn is not None:
                conn.close()


def summary(state):
    return {'account': state['account'], 'scope': 'seller_products_only',
            'status': state['status'], 'pages': len(state['pages']),
            'products': sum(len(p['rows']) for p in state['pages']),
            'pagination_complete': state['status'] == 'complete',
            'details_complete': False, 'listings': [],
            'held': [{'reason': 'fresh_option_inventory_required'}],
            'started_at': state['started_at'], 'observed_at': state['updated_at'],
            'next_request_at': state['next_request_at'], 'reason': state.get('reason')}


def discover(up, store, *, pages=10, clock=time.time, sleep=time.sleep):
    if type(pages) is not int or not 1 <= pages <= 100:
        raise Hold('discovery_page_budget_invalid')
    if up.account != store.account or up.vendor_id != store.vendor:
        raise Hold('discovery_account_mismatch')
    with store.locked() as (stored, save):
        now = clock()
        state = copy.deepcopy(stored) if stored is not None else {
            'version': 1, 'account': up.account, 'vendor_id': up.vendor_id,
            'status': 'ready', 'pages': [], 'next_token': None,
            'started_at': now, 'updated_at': now, 'next_request_at': now,
            'in_flight': False}
        validate(state, up.account, up.vendor_id)
        if state['status'] in ('complete', 'blocked'):
            return summary(state)
        if now < state['updated_at'] or now - state['started_at'] > 86400:
            state.update(status='blocked', reason='discovery_clock_or_age_invalid')
            save(state)
            return summary(state)
        if state['in_flight']:
            # A previous process may have died after sending. Preserve the cursor,
            # but don't immediately repeat even this GET after a restart.
            state.update(status='paused', in_flight=False, reason='interrupted_request',
                         next_request_at=max(state['next_request_at'], state['updated_at'] + COOLDOWN))
            save(state)
        if state['status'] == 'paused' and now < state['next_request_at']:
            return summary(state)
        for _ in range(pages):
            if len(state['pages']) >= 10000:
                state.update(status='blocked', reason='discovery_page_limit')
                save(state)
                break
            sleep(max(0, state['next_request_at'] - clock()))
            state.update(status='ready', reason=None, in_flight=True, updated_at=clock())
            save(state)  # durable before the request; failed commit prevents calls
            query = {'vendorId': up.vendor_id, 'maxPerPage': 100}
            if state['next_token'] is not None:
                query['nextToken'] = state['next_token']
            try:
                response = up._api_request('GET', PRODUCT.format('').rstrip('/') + '?' + urlencode(query), max_attempts=1)
            except Exception:
                response = None
            now = clock()
            state.update(in_flight=False, updated_at=now)
            if not isinstance(response, dict) or 'error' in response or response.get('code') != 'SUCCESS':
                state.update(status='paused', reason='market_request_failed', next_request_at=now + COOLDOWN)
                save(state)
                break
            candidate = copy.deepcopy(state)
            rows, token = response.get('data'), response.get('nextToken')
            candidate['pages'].append({'request_token': state['next_token'],
                                      'next_token': token, 'rows': rows, 'digest': fingerprint(rows),
                                      'observed_at': now})
            candidate.update(next_token=token, status='complete' if token == '' else 'ready',
                             next_request_at=now + INTERVAL)
            try:
                validate(candidate, up.account, up.vendor_id)
            except Hold:
                state.update(status='blocked', reason='market_page_invalid')
                save(state)  # retain the previous valid pages, never the bad page
                break
            save(candidate)
            state = candidate
            if state['status'] == 'complete':
                break
        return summary(state)
