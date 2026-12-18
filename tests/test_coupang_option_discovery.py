import copy
from contextlib import contextmanager

import pytest

from src.services.coupang_option_discovery import discover, parent_source, validate
from src.services.percenty_takeover import Hold
from tests.test_coupang_discovery import Clock, Store as ParentStore
from tests.test_coupang_takeover_inventory import Up, detail, page


class Store:
    account, vendor = 'gogane', 'A1'
    def __init__(self, ids=('1','2')):
        self.ids, self.source, self.state, self.records = list(ids), 'source', None, []
        self.fail = False
    @contextmanager
    def locked(self):
        def save(state, record=None):
            if self.fail:
                raise Hold('db_failure')
            validate(state, self.ids, self.source, self.account, self.vendor)
            self.state = copy.deepcopy(state)
            if record is not None:
                self.records.append(copy.deepcopy(record))
        seen = {o['listing_id'] for r in self.records for o in r['options']}
        yield self.ids, self.source, copy.deepcopy(self.state), seen, save


def run(store, responses, clock, **kw):
    up = Up(responses)
    result = discover(up, store, clock=clock, sleep=clock.sleep, **kw)
    return result, up


def test_resume_skips_committed_products_and_never_claims_live_inventory():
    store, clock = Store(), Clock()
    first, _ = run(store, [detail()], clock, products=1)
    assert first['processed'] == 1 and not first['identity_scan_complete']
    final, up = run(store, [detail(2,22)], clock)
    assert up.calls[0].endswith('/2') and len(up.calls) == 1
    assert final['identity_scan_complete'] and final['options'] == 2
    assert final['listings'] == [] and final['details_complete'] is False
    assert clock.now >= 1002.5
    same, up = run(store, [], clock)
    assert same == final and not up.calls


def test_failed_api_keeps_cursor_and_persisted_cooldown():
    store, clock = Store(), Clock()
    result, up = run(store, [detail(), {'error':'429'}], clock)
    assert result['processed'] == 1 and result['status'] == 'paused'
    _, up = run(store, [], clock)
    assert not up.calls
    clock.now += 1800
    result, up = run(store, [detail(2,22)], clock)
    assert len(up.calls) == 1 and result['identity_scan_complete']


def test_crash_preserves_inflight_and_waits_before_retry():
    store, clock, up = Store(), Clock(), Up([])
    def stop(*args, **kwargs): raise KeyboardInterrupt
    up._api_request = stop
    with pytest.raises(KeyboardInterrupt): discover(up, store, clock=clock, sleep=clock.sleep)
    assert store.state['in_flight']
    result, up = run(store, [], clock)
    assert not up.calls and result['reason'] == 'interrupted_request'


def test_missing_sku_is_explicit_held_parent_not_fake_mapping():
    store, clock = Store(), Clock()
    result, _ = run(store, [detail(sku=''), detail(2,22)], clock)
    assert result['identity_scan_complete'] and result['held_products'] == 1
    assert result['options'] == 1 and store.records[0]['options'] == []


@pytest.mark.parametrize('bad', [detail(2,11), {'code':'SUCCESS','data':{'sellerProductId':2,'vendorId':'OTHER'}}])
def test_conflicting_or_foreign_identity_blocks_without_advancing(bad):
    store, clock = Store(), Clock()
    result, _ = run(store, [detail(), bad], clock)
    assert result['status'] == 'blocked' and result['processed'] == 1
    assert len(store.records) == 1
    _, up = run(store, [], clock)
    assert not up.calls


def test_db_failure_prevents_request_and_commit_failure_does_not_advance():
    store, clock, up = Store(), Clock(), Up([])
    store.fail = True
    with pytest.raises(Hold): discover(up, store, clock=clock, sleep=clock.sleep)
    assert not up.calls
    store.fail = False
    def fail_after_send(*args, **kwargs):
        store.fail = True
        return detail()
    up._api_request = fail_after_send
    with pytest.raises(Hold): discover(up, store, clock=clock, sleep=clock.sleep)
    assert store.state['cursor'] == 0 and store.state['in_flight'] and not store.records


def test_parent_must_be_complete_and_identity_bound():
    from src.services.coupang_discovery import discover as parents
    store, clock = ParentStore(), Clock()
    parents(Up([page([1],'next')]), store, pages=1, clock=clock, sleep=clock.sleep)
    with pytest.raises(Hold, match='incomplete'): parent_source(store.state,'gogane','A1')
    parents(Up([page([2])]), store, clock=clock, sleep=clock.sleep)
    ids, source = parent_source(store.state,'gogane','A1')
    assert ids == ['1','2']
    altered = copy.deepcopy(store.state); altered['started_at'] += 1
    assert parent_source(altered,'gogane','A1')[1] != source


def test_invalid_budget_account_and_clock_prevent_requests():
    store, clock = Store(), Clock()
    for budget in (0,101,True,1.5):
        with pytest.raises(Hold): run(store, [], clock, products=budget)
    run(store,[detail()],clock,products=1)
    clock.now -= 1
    result, up = run(store,[],clock)
    assert result['status'] == 'blocked' and not up.calls
    store = Store(); store.account = 'woojoo'
    with pytest.raises(Hold,match='account'): run(store,[],clock)
