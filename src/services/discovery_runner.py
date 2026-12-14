"""Opt-in, bounded GET-only discovery with restart-persistent scheduling.

The existing boot/cron tick only wakes a campaign explicitly pinned to this
service. PostgreSQL owns the singleton lock and retry budget across instances.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import time
from contextlib import contextmanager
from pathlib import Path

from .coupang_discovery import connect_runtime_session
from .percenty_takeover import Hold

COMMAND = 'percenty:discovery-runner:command:v1'
STATE = 'percenty:discovery-runner:state:v1'
LOCK = int.from_bytes(hashlib.sha256(STATE.encode()).digest()[:8], 'big', signed=True)
JOBS = ('parents:gogane', 'options:woojoo', 'options:gogane')
TERMINAL = ('complete', 'blocked', 'budget_exhausted')
LEGACY_LOCK = '/tmp/gogabridj-discovery-1214.lock'
STATES = ('running', 'waiting', 'paused', 'paused_memory') + TERMINAL


def stamp(value):
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value < 1e12


def validate(command, state):
    try:
        if not isinstance(command, dict) or not isinstance(state, dict):
            raise ValueError
        if not (command['version'] == 1 and type(command['enabled']) is bool):
            raise ValueError
        if not (isinstance(command['generation'], str) and len(command['generation']) == 32):
            raise ValueError
        if not (isinstance(command['service_id'], str) and command['service_id'].startswith('srv-')):
            raise ValueError
        if not (stamp(command['created_at']) and stamp(command['expires_at'])):
            raise ValueError
        if not (0 < command['expires_at'] - command['created_at'] <= 7 * 86400):
            raise ValueError
        if not (type(command['max_steps']) is int and 1 <= command['max_steps'] <= 3000):
            raise ValueError
        if not (state['generation'] == command['generation'] and state['status'] in STATES):
            raise ValueError
        if not (type(state['steps']) is int and 0 <= state['steps'] <= command['max_steps']):
            raise ValueError
        if not (type(state['cursor']) is int and 0 <= state['cursor'] < len(JOBS)):
            raise ValueError
        if not (stamp(state['heartbeat_at']) and stamp(state['wake_at'])):
            raise ValueError
        if not (isinstance(state['done'], list) and len(set(state['done'])) == len(state['done'])):
            raise ValueError
        if not (set(state['done']) <= set(JOBS)):
            raise ValueError
        if not all(isinstance(state.get(k), dict) for k in ('due', 'cooldowns', 'last_cooldown')):
            raise ValueError
        if not (set(state['due']) == set(JOBS) and all(stamp(v) for v in state['due'].values())):
            raise ValueError
        if not (set(state['cooldowns']) == {'gogane', 'woojoo'}):
            raise ValueError
        if not (all(type(v) is int and 0 <= v <= 4 for v in state['cooldowns'].values())):
            raise ValueError
        if not (set(state['last_cooldown']) == {'gogane', 'woojoo'}):
            raise ValueError
        if not (all(stamp(v) for v in state['last_cooldown'].values())):
            raise ValueError
    except (AssertionError, KeyError, TypeError, ValueError):
        raise Hold('runner_checkpoint_invalid') from None


class Store:
    def __init__(self, connect=None):
        self.connect = connect or connect_runtime_session

    @staticmethod
    def read(conn, key):
        row = conn.execute('SELECT value FROM app_state WHERE key=%s', (key,)).fetchone()
        return row[0] if row else None

    @staticmethod
    def write(conn, key, value):
        conn.execute('INSERT INTO app_state (key,value,updated_at) VALUES (%s,%s::jsonb,now()) '
                     'ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()',
                     (key, json.dumps(value, allow_nan=False)))

    @contextmanager
    def locked(self):
        conn = self.connect()
        try:
            if conn.autocommit is not True:
                raise Hold('runner_requires_autocommit_session')
            if conn.execute('SELECT pg_try_advisory_lock(%s)', (LOCK,)).fetchone()[0] is not True:
                raise Hold('runner_busy')
            yield conn
        finally:
            conn.close()

    def snapshot(self):
        with self.connect() as conn:
            return self.read(conn, COMMAND), self.read(conn, STATE)


def begin(*, service_id, seconds=21600, max_steps=300, store=None, now=None):
    """Explicit operator action only. Import, boot, and tick never create campaigns."""
    import uuid
    now = time.time() if now is None else now
    command = dict(version=1, enabled=True, generation=uuid.uuid4().hex,
                   service_id=service_id, created_at=now, expires_at=now + seconds, max_steps=max_steps)
    state = dict(generation=command['generation'], status='waiting', steps=0, cursor=0,
                 heartbeat_at=now, wake_at=now, done=[], due={j: now for j in JOBS},
                 cooldowns={'gogane': 0, 'woojoo': 0}, last_cooldown={'gogane': 0, 'woojoo': 0})
    validate(command, state)
    store = store or Store()
    with store.locked() as conn:
        old = store.read(conn, COMMAND)
        if old and old.get('enabled') and old.get('expires_at', 0) > now:
            raise Hold('runner_campaign_already_enabled')
        with conn.transaction():
            store.write(conn, COMMAND, command)
            store.write(conn, STATE, state)
    return command


def set_enabled(enabled, *, store=None):
    if type(enabled) is not bool:
        raise Hold('runner_invalid_enabled')
    store = store or Store()
    # Separate command row: a finishing batch cannot overwrite an operator pause.
    with store.connect() as conn:
        with conn.transaction():
            row = conn.execute('SELECT value FROM app_state WHERE key=%s FOR UPDATE', (COMMAND,)).fetchone()
            if not row:
                raise Hold('runner_campaign_missing')
            command = dict(row[0])
            command['enabled'] = enabled
            store.write(conn, COMMAND, command)


def run(read_command, save, state, run_one, *, service_id, clock=time.time,
        sleep=time.sleep, safe=lambda: True, stop=lambda: False, process_seconds=21600):
    """Persist the reserved batch budget before calls, including across crashes."""
    state = copy.deepcopy(state)
    deadline = clock() + process_seconds
    while True:
        command = read_command()
        validate(command, state)
        now = clock()
        if command['service_id'] != service_id or state['status'] in TERMINAL:
            return state
        def finish(status, reason, wake=0):
            state.update(status=status, reason=reason, heartbeat_at=now, wake_at=wake)
            save(state)
            return state
        if now < state['heartbeat_at'] or now < command['created_at']:
            return finish('blocked', 'clock_rollback')
        if not command['enabled']:
            return finish('paused', 'operator_pause')
        if len(state['done']) == len(JOBS):
            return finish('complete', 'all_scans_complete')
        if now >= command['expires_at'] or state['steps'] >= command['max_steps']:
            return finish('budget_exhausted', 'campaign_budget')
        if stop() or now >= deadline:
            return finish('waiting', 'process_yield', now)
        if not safe():
            return finish('paused_memory', 'memory_headroom', now + 600)
        ordered = JOBS[state['cursor']:] + JOBS[:state['cursor']]
        eligible = [j for j in ordered if j not in state['done'] and
                    (j != 'options:gogane' or 'parents:gogane' in state['done'])]
        due = min(state['due'][j] for j in eligible)
        job = next((j for j in eligible if state['due'][j] <= now), None)
        if job is None:
            finish('waiting', 'saved_cooldown', due)
            sleep(min(30, due - now))
            continue
        state.update(status='running', reason='batch_started', heartbeat_at=now, wake_at=now,
                     steps=state['steps'] + 1)
        save(state)  # A failed commit must prevent the marketplace request.
        try:
            result, http = run_one(job)
        except Hold as exc:
            if str(exc) == 'discovery_busy':
                return finish('waiting', 'account_busy', clock() + 600)
            return finish('blocked', 'discovery_validation_failed')
        except Exception:
            return finish('blocked', 'runner_exception')
        now = clock()
        if not isinstance(result, dict):
            return finish('blocked', 'invalid_result')
        status = result.get('status')
        account = job.split(':')[1]
        if status == 'complete':
            state['done'].append(job)
        elif status in ('ready', 'paused'):
            next_at = result.get('next_request_at')
            if not stamp(next_at) or next_at > now + 3600:
                return finish('blocked', 'invalid_wait_deadline')
            state['due'][job] = max(now, next_at)
            if status == 'paused':
                if http not in (None, 429, 500, 502, 503, 504):
                    return finish('blocked', 'request_failure')
                if next_at > state['last_cooldown'][account]:
                    state['cooldowns'][account] += 1
                    state['last_cooldown'][account] = next_at
                if state['cooldowns'][account] > 3:
                    return finish('blocked', 'cooldown_budget')
                for candidate in JOBS:
                    if candidate.endswith(':' + account):
                        state['due'][candidate] = max(state['due'][candidate], next_at)
        else:
            return finish('blocked', 'discovery_blocked_or_invalid')
        state.update(cursor=(JOBS.index(job) + 1) % len(JOBS), heartbeat_at=now,
                     reason='batch_saved', status='waiting')
        save(state)


def memory_ok():
    try:
        return 0 <= int(Path('/sys/fs/cgroup/memory.current').read_text()) < int(Path('/sys/fs/cgroup/memory.max').read_text()) * .82
    except (OSError, ValueError):
        return False


def drive():
    import fcntl
    from .cp_sale_fix import _uploader
    from .coupang_discovery import PostgresDiscovery, discover as parents
    from . import coupang_option_discovery as options
    from src.utils import shutdown
    store = Store()
    # Cooperate with the previous standalone runner during migration.
    with open(LEGACY_LOCK, 'a') as legacy_lock:
        try:
            fcntl.flock(legacy_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {'ok': True, 'state': 'legacy_worker_running'}
        try:
            with store.locked() as conn:
                command, state = store.read(conn, COMMAND), store.read(conn, STATE)
                if not command or not state:
                    return {'ok': True, 'state': 'not_configured'}
                uploaders = {}
                def one(job):
                    kind, account = job.split(':')
                    up = uploaders.setdefault(account, None)
                    if up is None:
                        up = uploaders[account] = _uploader(account)
                    up.last_sign = {}
                    if kind == 'parents':
                        result = parents(up, PostgresDiscovery(account, up.vendor_id), pages=10)
                    else:
                        result = options.discover(up, options.PostgresOptions(account, up.vendor_id), products=20, interval=10.0)
                    return result, (getattr(up, 'last_sign', {}) or {}).get('status')
                result = run(lambda: store.read(conn, COMMAND), lambda s: store.write(conn, STATE, s),
                             state, one, service_id=os.getenv('RENDER_SERVICE_ID', ''),
                             safe=memory_ok, stop=shutdown.stopping)
                return {'ok': True, 'state': result['status']}
        except Hold as exc:
            return {'ok': False, 'state': str(exc)}
        except Exception:
            return {'ok': False, 'state': 'runner_database_unavailable'}


def kick():
    """Called by existing boot/cron. No credentials or marketplace calls here."""
    from src.utils import bg_job, shutdown
    if shutdown.stopping() or not os.getenv('RENDER_SERVICE_ID'):
        return False
    command, state = Store().snapshot()
    if not command or not state:
        return False
    validate(command, state)
    now = time.time()
    if (not command['enabled'] or command['service_id'] != os.getenv('RENDER_SERVICE_ID')
            or state['status'] in TERMINAL or now < state['wake_at'] or now >= command['expires_at']):
        return False
    started, _ = bg_job.start('durable-discovery', drive)
    return started
