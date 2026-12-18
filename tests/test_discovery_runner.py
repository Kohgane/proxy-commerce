import copy
from unittest.mock import MagicMock

import pytest
from src.services import discovery_runner as r
from src.services.percenty_takeover import Hold


class Died(BaseException):
    pass


@pytest.fixture
def env():
    now = [1000.0]
    command = dict(version=1, enabled=True, generation='a' * 32, service_id='srv-test',
                   created_at=1000.0, expires_at=20000.0, max_steps=100)
    state = dict(generation='a' * 32, status='waiting', steps=0, cursor=0, heartbeat_at=1000.0,
                 wake_at=1000.0, done=[], due={j: 1000.0 for j in r.JOBS},
                 cooldowns={'gogane': 0, 'woojoo': 0}, last_cooldown={'gogane': 0, 'woojoo': 0})
    box = {'state': state}
    def save(s): box['state'] = copy.deepcopy(s)
    def sleep(t): now[0] += t
    def run(one, **kw):
        return r.run(lambda: command, save, box['state'], one, service_id='srv-test',
                     clock=lambda: now[0], sleep=sleep, **kw)
    return command, box, now, run


def test_complete_does_not_require_extra_budget(env):
    command, box, now, run = env
    command['max_steps'] = 3
    calls = []
    def one(job):
        calls.append(job)
        return {'status': 'complete'}, 200
    assert run(one)['status'] == 'complete'
    assert calls == list(r.JOBS) and box['state']['steps'] == 3


def test_crash_reserves_budget_and_keeps_completed_jobs(env):
    command, box, now, run = env
    calls = []
    def one(job):
        calls.append(job)
        if job.startswith('options'): raise Died()
        return {'status': 'complete'}, 200
    with pytest.raises(Died): run(one)
    assert box['state']['steps'] == 2 and box['state']['done'] == ['parents:gogane']
    assert run(lambda j: ({'status': 'complete'}, 200))['steps'] == 4
    assert calls == ['parents:gogane', 'options:woojoo']


def test_wait_and_retry_budget_survive_new_process(env):
    command, box, now, run = env
    called = []
    def one(job):
        called.append((job, now[0]))
        if job == 'options:woojoo':
            return {'status': 'paused', 'next_request_at': now[0] + 1800}, 429
        return {'status': 'complete'}, 200
    run(one, process_seconds=60)
    assert box['state']['cooldowns']['woojoo'] == 1
    assert box['state']['due']['options:woojoo'] == 2800
    result = run(one)
    assert [t for j,t in called if j == 'options:woojoo'] == [1000,2800,4600,6400]
    assert result['status'] == 'blocked' and result['reason'] == 'cooldown_budget'
    count = len(called)
    run(one)
    assert len(called) == count


def test_operator_pause_cannot_be_overwritten_by_batch(env):
    command, box, now, run = env
    calls = []
    def one(job):
        calls.append(job)
        command['enabled'] = False
        return {'status': 'complete'}, 200
    assert run(one)['status'] == 'paused'
    assert calls == ['parents:gogane'] and command['enabled'] is False


@pytest.mark.parametrize('http', [400,401,403,404])
def test_nonretryable_http_never_retries(env,http):
    command,box,now,run=env
    calls=[]
    def one(j):
        calls.append(j)
        return {'status':'paused','next_request_at':2800},http
    assert run(one)['reason']=='request_failure'
    assert len(calls)==1


def test_storage_failure_prevents_request(env):
    command,box,now,_=env
    one=MagicMock()
    with pytest.raises(OSError):
        r.run(lambda:command,MagicMock(side_effect=OSError()),box['state'],one,
              service_id='srv-test',clock=lambda:now[0])
    one.assert_not_called()


@pytest.mark.parametrize('mode,expected',[('expiry','budget_exhausted'),('memory','paused_memory'),
                                         ('shutdown','waiting'),('clock','blocked')])
def test_guards_stop_before_marketplace(env,mode,expected):
    command,box,now,run=env
    kw={}
    if mode=='expiry':now[0]=20000
    if mode=='memory':kw['safe']=lambda:False
    if mode=='shutdown':kw['stop']=lambda:True
    if mode=='clock':now[0]=999
    one=MagicMock()
    result=run(one,**kw)
    assert result['status']==expected
    one.assert_not_called()


@pytest.mark.parametrize('bad',[None,{}, {'status':'ready','next_request_at':float('nan')},
                                {'status':'paused','next_request_at':99999}, {'status':'blocked'}])
def test_invalid_results_stop(env,bad):
    *_,run=env
    assert run(lambda j:(bad,200))['status']=='blocked'


def test_role_and_disabled_campaign_never_start(monkeypatch,env):
    command,box,now,_=env
    from src.utils import bg_job,shutdown
    monkeypatch.setattr(shutdown,'stopping',lambda:False)
    monkeypatch.setattr(r.time,'time',lambda:1000)
    monkeypatch.setattr(r.Store,'snapshot',lambda self:(command,box['state']))
    start=MagicMock(return_value=(True,{}));monkeypatch.setattr(bg_job,'start',start)
    monkeypatch.setenv('RENDER_SERVICE_ID','srv-other')
    assert r.kick() is False
    monkeypatch.setenv('RENDER_SERVICE_ID','srv-test');command['enabled']=False
    assert r.kick() is False
    command['enabled']=True;box['state']['wake_at']=1100
    assert r.kick() is False
    start.assert_not_called()
    box['state']['wake_at']=1000
    assert r.kick() is True
    start.assert_called_once_with('durable-discovery',r.drive)


def test_missing_or_corrupt_campaign_is_not_created(monkeypatch,env):
    command,box,now,_=env
    monkeypatch.setenv('RENDER_SERVICE_ID','srv-test')
    monkeypatch.setattr(r.Store,'snapshot',lambda self:(None,None))
    assert r.kick() is False
    command['max_steps']=True
    with pytest.raises(Hold,match='runner_checkpoint_invalid'):r.validate(command,box['state'])


def test_busy_account_does_not_consume_retry_budget(env):
    *_,run=env
    result=run(MagicMock(side_effect=Hold('discovery_busy')))
    assert result['status']=='waiting' and result['wake_at']==1600
    assert result['cooldowns']=={'gogane':0,'woojoo':0}


def test_progress_page_distinguishes_stale_running_and_paused(env):
    from src.seller_console.discovery_status import runner_summary
    command,box,now,_=env
    saved={r.COMMAND:command,r.STATE:box['state']}
    assert runner_summary(saved,1000)['label']=='자동 이어하기 설정됨'
    assert '최근 응답 없음' in runner_summary(saved,1601)['label']
    command['enabled']=False
    assert runner_summary(saved,1601)['label']=='운영자 일시정지'
    command['enabled']=True
    assert runner_summary(saved,20000)['label']=='설정한 실행 기간 종료'
    box['state']['steps']=-1
    assert runner_summary(saved,1000)['label']=='자동 이어하기 기록 확인 필요'


def test_live_standalone_worker_prevents_new_driver(monkeypatch,tmp_path):
    fcntl = pytest.importorskip("fcntl", reason="POSIX 파일 잠금은 Linux CI에서 검증")
    lock=tmp_path/'worker.lock'
    monkeypatch.setattr(r,'LEGACY_LOCK',str(lock))
    store=MagicMock();monkeypatch.setattr(r,'Store',lambda:store)
    with open(lock,'a') as owner:
        fcntl.flock(owner,fcntl.LOCK_EX|fcntl.LOCK_NB)
        assert r.drive()['state']=='legacy_worker_running'
    store.locked.assert_not_called()


def test_option_request_interval_is_explicit_and_cannot_be_shortened():
    from src.services.coupang_option_discovery import discover
    for interval in [0,2.49,True,float('nan'),float('inf'),61]:
        with pytest.raises(Hold,match='option_interval_invalid'):
            discover(None,None,interval=interval)


@pytest.mark.parametrize('field', ['due', 'cooldowns', 'last_cooldown'])
def test_malformed_checkpoint_collections_fail_closed(env, field):
    from src.seller_console.discovery_status import runner_summary
    command, box, now, _ = env
    box['state'][field] = list(box['state'][field])
    with pytest.raises(Hold, match='runner_checkpoint_invalid'):
        r.validate(command, box['state'])
    assert runner_summary({r.COMMAND: command, r.STATE: box['state']}, 1000)['label'] == '자동 이어하기 기록 확인 필요'
