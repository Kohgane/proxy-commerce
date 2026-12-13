import copy
import importlib.util
import json
import time
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from flask import Flask

from src.pricing.cron import cron_bp
from src.services import percenty_hold_sync as sync
from src.services.percenty_takeover import Hold
from src.services.percenty_takeover_holds import snapshot, require_allowed


@pytest.fixture
def signed(monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(sync, '_keys', lambda: SimpleNamespace(
        get_signing_key_from_jwt=lambda _: SimpleNamespace(key=key.public_key())))
    now = int(time.time())
    claims = {'iss': sync.ISSUER, 'aud': sync.AUDIENCE, 'iat': now, 'nbf': now,
              'exp': now + 300, 'jti': 'test-job', 'sub': 'repo:' + sync.REPO + ':ref:refs/heads/main',
              'repository': sync.REPO, 'repository_id': '1337910027', 'repository_owner_id': '226647685',
              'ref': 'refs/heads/main', 'workflow_ref': sync.WORKFLOW, 'runner_environment': 'github-hosted',
              'event_name': 'schedule', 'sha': 'a' * 40, 'workflow_sha': 'a' * 40,
              'run_number': '10', 'run_attempt': '1', 'run_id': '999'}
    def sign(changes=None):
        return jwt.encode({**claims, **(changes or {})}, key, algorithm='RS256', headers={'kid': 'test'})
    return claims, sign


def test_real_signature_and_immutable_subject(signed):
    claims, sign = signed
    assert sync.verify_token(sign())['run_id'] == '999'
    subject = 'repo:Kohgane@226647685/kohgane-vault@1337910027:ref:refs/heads/main'
    assert sync.verify_token(sign({'sub': subject}))['sub'] == subject
    wrong = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    token = jwt.encode(claims, wrong, algorithm='RS256', headers={'kid': 'test'})
    with pytest.raises(Hold): sync.verify_token(token)


@pytest.mark.parametrize('changes', [
    {'aud': 'other'}, {'iss': 'https://example.com'}, {'repository': 'attacker/vault'},
    {'repository_id': '1'}, {'repository_owner_id': '1'}, {'ref': 'refs/heads/other'},
    {'workflow_ref': sync.WORKFLOW.replace('gogabridj-holds', 'other')},
    {'sub': 'repo:' + sync.REPO + ':pull_request'}, {'event_name': 'pull_request'},
    {'event_name': 'pull_request_target'}, {'runner_environment': 'self-hosted'},
    {'workflow_sha': 'b' * 40}, {'sha': 'bad'}, {'run_number': '0'},
    {'run_attempt': True}, {'run_id': '1; SELECT'}, {'exp': 1}, {'iat': 1},
])
def test_wrong_sender_rejected(signed, changes):
    _, sign = signed
    with pytest.raises(Hold, match='sender_invalid'): sync.verify_token(sign(changes))


def test_bad_token_does_not_fetch_keys(monkeypatch):
    monkeypatch.setattr(sync, '_keys', lambda: pytest.fail('must not fetch keys'))
    for token in ('', 'a' * 16385, 'not a token', jwt.encode({'exp': 1}, 'x', algorithm='HS256')):
        with pytest.raises(Hold): sync.verify_token(token)


def test_exact_snapshot_exporter_protocol():
    spec = importlib.util.spec_from_file_location('hold_publisher', 'scripts/gogabridj_holds_publish.py')
    pub = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pub)
    raw = '{"22":{"acc":"woojoo","price":99},"1":{"acc":"gogane","note":"고정"}}'
    assert pub.compact(raw.encode(), 1000) == snapshot(raw, observed_at=1000)
    assert '"price"' not in json.dumps(pub.compact(raw.encode(), 1000))
    for raw in (b'{"1":{"acc":"gogane"},"1":{"acc":"woojoo"}}', b'{"01":{"acc":"gogane"}}', b'[]'):
        with pytest.raises(ValueError): pub.compact(raw, 1000)


def test_ordering_replays_and_expired_old_policy(signed):
    claims, _ = signed
    now = time.time()
    data = snapshot('{"1":{"acc":"gogane"}}', observed_at=now)
    one = sync.envelope(data, claims, now=now)
    assert sync._ordered(None, one)
    assert not sync._ordered(one, copy.deepcopy(one))
    other = copy.deepcopy(one)
    other['snapshot'] = snapshot('{}', observed_at=now)
    with pytest.raises(Hold, match='conflict'): sync._ordered(one, other)
    older_run = {**one, 'run_number': 9, 'run_attempt': 50}
    with pytest.raises(Hold, match='superseded'): sync._ordered(one, older_run)
    old = copy.deepcopy(one)
    old['snapshot'] = snapshot('{}', observed_at=now - 90000)
    assert sync._ordered(old, {**one, 'run_number': 11})
    with pytest.raises(Hold, match='superseded'):
        sync._ordered(one, {**old, 'run_number': 11})


def test_stale_delivery_does_not_renew_timestamp(signed):
    claims, _ = signed
    now = time.time()
    for at in (now - 301, now + 1):
        with pytest.raises(Hold): sync.envelope(snapshot('{}', observed_at=at), claims, now=now)


def test_pg_policy_cannot_be_bypassed_by_old_file_or_env(monkeypatch, tmp_path):
    now = time.time()
    path = tmp_path / 'empty.json'
    path.write_text(json.dumps(snapshot('{}', observed_at=now)))
    monkeypatch.setenv('PERCENTY_PRICE_HOLD_STORE', 'postgres')
    monkeypatch.setattr(sync, 'load', lambda **kw: snapshot('{"1":{"acc":"gogane"}}', observed_at=now))
    row = {'market': 'coupang', 'account': 'gogane', 'seller_product_id': '1'}
    with pytest.raises(Hold, match='fixed_price_hold'): require_allowed(row, now=now, path=path)
    def failed(**kw): raise Hold('operator_holds_store_unavailable')
    monkeypatch.setattr(sync, 'load', failed)
    with pytest.raises(Hold, match='store_unavailable'): require_allowed(row, now=now, path=path)


def test_route_auth_before_store_and_private_body_logging(monkeypatch, signed):
    from src.middleware.request_logger import RequestLogger
    _, sign = signed
    app = Flask(__name__)
    app.register_blueprint(cron_bp)
    client = app.test_client()
    monkeypatch.setenv('PERCENTY_PRICE_HOLD_STORE', 'postgres')
    saved = []
    monkeypatch.setattr(sync, 'save', lambda incoming: saved.append(incoming) or True)
    body = snapshot('{"1":{"acc":"gogane"}}', observed_at=time.time())
    assert client.post('/cron/operator-price-holds', json=body).status_code == 401
    assert saved == []
    headers = {'Authorization': 'Bearer ' + sign()}
    response = client.post('/cron/operator-price-holds', json=body, headers=headers)
    assert response.status_code == 200
    assert response.json['receipt'] == sync.receipt(body)
    assert len(saved) == 1
    assert 'snapshot' not in response.json
    assert client.post('/cron/operator-price-holds', data='{"a":1,"a":2}',
                       content_type='application/json', headers=headers).status_code == 400
    assert len(saved) == 1
    logger = RequestLogger()
    logger._log_body = True
    with app.test_request_context('/cron/operator-price-holds', method='POST', json=body, headers=headers):
        from flask import request
        entry = logger._build_log_entry(request, app.response_class(), 'test', 1)
        assert entry['request_body'] == '<private operator policy omitted>'
        assert entry['request_headers']['Authorization'] == '***'


def test_body_limit_and_store_failure(monkeypatch, signed):
    _, sign = signed
    app = Flask(__name__)
    app.register_blueprint(cron_bp)
    client = app.test_client()
    monkeypatch.setenv('PERCENTY_PRICE_HOLD_STORE', 'postgres')
    assert client.post('/cron/operator-price-holds', data=b'x' * (sync.MAX_BODY + 1)).status_code == 413
    def fail(_): raise Hold('operator_holds_store_unavailable')
    monkeypatch.setattr(sync, 'save', fail)
    response = client.post('/cron/operator-price-holds', json=snapshot('{}', observed_at=time.time()),
                           headers={'Authorization': 'Bearer ' + sign()})
    assert response.status_code == 503 and response.json['ok'] is False
