"""Resumable GET-only option identity capture. Never a live pricing snapshot."""
from __future__ import annotations

import copy
import json
import time
from contextlib import contextmanager

from .coupang_discovery import COOLDOWN, INTERVAL, PostgresDiscovery, validate as validate_parents
from .percenty_takeover import Hold, fingerprint
from .percenty_takeover_coupang import PRODUCT


def parent_source(parent, account, vendor):
    validate_parents(parent, account, vendor)
    if parent['status'] != 'complete' or parent['in_flight']:
        raise Hold('option_parent_scan_incomplete')
    ids = [str(row['sellerProductId']) for page in parent['pages'] for row in page['rows']]
    return ids, fingerprint({'ids': ids, 'started_at': parent['started_at']})


def validate(state, ids, source, account, vendor):
    try:
        if (state['version'] != 1 or state['account'] != account or state['vendor_id'] != vendor
                or state['source'] != source or type(state['cursor']) is not int
                or not 0 <= state['cursor'] <= len(ids)
                or state['status'] not in ('ready', 'paused', 'blocked', 'complete')
                or type(state['in_flight']) is not bool
                or (state['status'] == 'complete') != (state['cursor'] == len(ids))):
            raise ValueError
        for key in ('started_at', 'updated_at', 'next_request_at'):
            if type(state[key]) not in (int, float) or not 0 <= state[key] < 1e12:
                raise ValueError
        for key in ('options', 'held_products'):
            if type(state[key]) is not int or state[key] < 0:
                raise ValueError
    except (KeyError, TypeError, ValueError):
        raise Hold('option_checkpoint_invalid') from None


def decode(doc, sid, vendor):
    if (not isinstance(doc, dict) or str(doc.get('sellerProductId')) != sid
            or doc.get('vendorId') != vendor):
        raise Hold('option_product_owner_mismatch')
    items = doc.get('items')
    if not isinstance(items, list) or not items:
        return [], 'option_items_missing'
    options, seen = [], set()
    for item in items:
        if not isinstance(item, dict):
            raise Hold('option_item_invalid')
        vid, sku = str(item.get('vendorItemId') or ''), item.get('externalVendorSku')
        if not vid.isascii() or not vid.isdigit() or int(vid) <= 0:
            return [], 'option_id_missing'
        if vid in seen:
            raise Hold('option_identity_conflict')
        seen.add(vid)
        if not isinstance(sku, str) or not sku.strip():
            return [], 'option_seller_code_missing'
        options.append({'listing_id': vid, 'seller_product_id': sid, 'seller_code': sku})
    return options, None


class PostgresOptions(PostgresDiscovery):
    """Share the parent scan's account lock; commit each result with its cursor."""
    def __init__(self, account, vendor, *, connect=None):
        super().__init__(account, vendor, connect=connect)
        self.parent_key = self.key
        self.key = f'percenty:option-discovery:v1:coupang:{account}'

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
                cur.execute('SELECT value FROM app_state WHERE key=%s', (self.parent_key,))
                row = cur.fetchone()
                if row is None:
                    raise Hold('option_parent_scan_missing')
                parent = json.loads(row[0]) if isinstance(row[0], str) else row[0]
                ids, source = parent_source(parent, self.account, self.vendor)
                cur.execute('SELECT value FROM app_state WHERE key=%s', (self.key,))
                row = cur.fetchone()
                state = (json.loads(row[0]) if isinstance(row[0], str) else row[0]) if row else None
                if state is not None:
                    validate(state, ids, source, self.account, self.vendor)
                # Prefix contains only a fixed string and one of two explicit accounts.
                cur.execute('SELECT value FROM app_state WHERE key LIKE %s', (self.key + ':product:%',))
                records = [json.loads(r[0]) if isinstance(r[0], str) else r[0] for r in cur.fetchall()]
                seen = set()
                ordered = sorted(records, key=lambda r: r['index'])
                count, held = 0, 0
                for index, record in enumerate(ordered):
                    payload = {k: v for k, v in record.items() if k != 'digest'}
                    if (record['index'] != index or record['source'] != source
                            or record['seller_product_id'] != ids[index]
                            or record['digest'] != fingerprint(payload)):
                        raise Hold('option_records_invalid')
                    for option in record['options']:
                        if option['listing_id'] in seen:
                            raise Hold('option_identity_conflict')
                        seen.add(option['listing_id'])
                    count += len(record['options'])
                    held += bool(record['reason'])
                if (state is None and records) or (state is not None and
                        (state['cursor'] != len(records) or state['options'] != count or state['held_products'] != held)):
                    raise Hold('option_records_invalid')

                def save(candidate, record=None):
                    validate(candidate, ids, source, self.account, self.vendor)
                    with conn.transaction():
                        if record is not None:
                            cur.execute('INSERT INTO app_state (key,value,updated_at) VALUES (%s,%s::jsonb,now())',
                                (self.key + ':product:' + record['seller_product_id'],
                                 json.dumps(record, ensure_ascii=False, allow_nan=False)))
                        cur.execute('INSERT INTO app_state (key,value,updated_at) VALUES (%s,%s::jsonb,now()) '
                                    'ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()',
                                    (self.key, json.dumps(candidate, ensure_ascii=False, allow_nan=False)))
                yield ids, source, state, seen, save
        except Hold:
            raise
        except Exception:
            raise Hold('option_database_or_checkpoint_unavailable') from None
        finally:
            if conn is not None:
                conn.close()


def summary(state, total):
    return {'account': state['account'], 'scope': 'option_identity_only', 'status': state['status'],
            'products': total, 'processed': state['cursor'], 'options': state['options'],
            'held_products': state['held_products'], 'identity_scan_complete': state['status'] == 'complete',
            'details_complete': False, 'listings': [], 'reason': state.get('reason'),
            'observed_at': state['updated_at'], 'next_request_at': state['next_request_at']}


def discover(up, store, *, products=50, clock=time.time, sleep=time.sleep, interval=None):
    interval = INTERVAL if interval is None else interval
    if type(interval) not in (int, float) or not 2.5 <= interval <= 60:
        raise Hold('option_interval_invalid')
    if type(products) is not int or not 1 <= products <= 100:
        raise Hold('option_budget_invalid')
    if up.account != store.account or up.vendor_id != store.vendor:
        raise Hold('option_account_mismatch')
    with store.locked() as (ids, source, stored, seen, save):
        now = clock()
        state = copy.deepcopy(stored) if stored is not None else {
            'version': 1, 'account': up.account, 'vendor_id': up.vendor_id, 'source': source,
            'status': 'ready' if ids else 'complete', 'cursor': 0, 'options': 0, 'held_products': 0,
            'started_at': now, 'updated_at': now, 'next_request_at': now, 'in_flight': False}
        validate(state, ids, source, up.account, up.vendor_id)
        if state['status'] in ('complete', 'blocked'):
            return summary(state, len(ids))
        if now < state['updated_at'] or now - state['started_at'] > 7 * 86400:
            state.update(status='blocked', reason='option_clock_or_age_invalid')
            save(state)
            return summary(state, len(ids))
        if state['in_flight']:
            state.update(status='paused', in_flight=False, reason='interrupted_request',
                         next_request_at=max(state['next_request_at'], state['updated_at'] + COOLDOWN))
            save(state)
        if now < state['next_request_at'] and state['status'] == 'paused':
            return summary(state, len(ids))
        for _ in range(products):
            sleep(max(0, state['next_request_at'] - clock()))
            state.update(status='ready', reason=None, in_flight=True, updated_at=clock())
            save(state)
            sid = ids[state['cursor']]
            try:
                response = up._api_request('GET', PRODUCT.format(sid), max_attempts=1)
            except Exception:
                response = None
            now = clock()
            state.update(in_flight=False, updated_at=now)
            if not isinstance(response, dict) or response.get('code') != 'SUCCESS' or 'error' in response:
                state.update(status='paused', reason='market_request_failed', next_request_at=now + COOLDOWN)
                save(state)
                break
            try:
                options, reason = decode(response.get('data'), sid, up.vendor_id)
                if seen.intersection(o['listing_id'] for o in options):
                    raise Hold('option_identity_conflict')
            except Hold as exc:
                state.update(status='blocked', reason=str(exc))
                save(state)
                break
            record = {'source': source, 'index': state['cursor'], 'seller_product_id': sid,
                      'observed_at': now, 'options': options, 'reason': reason}
            record['digest'] = fingerprint(record)
            candidate = copy.deepcopy(state)
            candidate.update(cursor=state['cursor'] + 1, options=state['options'] + len(options),
                             held_products=state['held_products'] + bool(reason), next_request_at=now + interval)
            if candidate['cursor'] == len(ids):
                candidate['status'] = 'complete'
            save(candidate, record)
            state = candidate
            seen.update(o['listing_id'] for o in options)
            if state['status'] == 'complete':
                break
        return summary(state, len(ids))
