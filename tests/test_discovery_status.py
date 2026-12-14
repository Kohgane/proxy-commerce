from unittest.mock import MagicMock

import pytest

from src.seller_console import discovery_status as ds

NOW = 1800000000


def saved(status='paused', cursor=1):
    return {ds.PARENT + 'gogane': {'products': 3, 'status': 'complete'},
            ds.OPTION + 'gogane': {'status': status, 'cursor': cursor, 'options': 2,
                                  'held_products': 0, 'updated_at': NOW - 10,
                                  'next_request_at': NOW + 60, 'in_flight': False}}


def test_saved_progress_is_not_worker_liveness():
    row = ds.snapshot(read=saved, now=NOW)['rows'][0]
    assert row['remaining'] == 2 and row['percent'] == 33.3
    assert row['state'] == '호출 제한·오류 후 대기'
    assert row['wait_until'].endswith('KST')
    assert row['saved_at'] == '2027-01-15 16:59:50 KST'
    assert ds.snapshot(read=saved, now=NOW + 61)['rows'][0]['state'] == '재개 확인 필요'


def test_completion_and_absence_are_distinct():
    result = ds.snapshot(read=lambda: saved('complete', 3), now=NOW)
    assert result['rows'][0]['state'] == '옵션 식별 조회 완료'
    assert result['rows'][0]['remaining'] == 0
    assert result['rows'][1]['processed'] is None
    assert result['rows'][1]['state'] == '저장 기록 없음'


@pytest.mark.parametrize('field,value', [('cursor', True), ('cursor', 4), ('cursor', -1),
                                       ('options', '2'), ('updated_at', float('nan')),
                                       ('status', 'complete'), ('held_products', 2), ('in_flight', 'true')])
def test_corrupt_state_never_shows_success(field, value):
    records = saved()
    records[ds.OPTION + 'gogane'][field] = value
    row = ds.snapshot(read=lambda: records, now=NOW)['rows'][0]
    assert row['state'] == '저장 기록 확인 필요'
    assert row['processed'] is None


def test_database_error_is_not_zero():
    result = ds.snapshot(read=MagicMock(side_effect=RuntimeError('private-db-details')), now=NOW)
    assert result['available'] is False and result['rows'] == []
    assert 'private-db-details' not in str(result)


@pytest.fixture
def client(monkeypatch):
    from flask import Flask, Blueprint
    from jinja2 import ChoiceLoader, DictLoader, FileSystemLoader
    from src.seller_console import views
    app = Flask(__name__)
    app.config['TESTING'] = True
    app.jinja_loader = ChoiceLoader([DictLoader({'_base.html': '{% block content %}{% endblock %}'}),
                                    FileSystemLoader('src/seller_console/templates')])
    bp = Blueprint('seller_console', __name__, url_prefix='/seller')
    bp.add_url_rule('/diagnostics', 'diagnostics_home', lambda: '')
    ds.register(bp)
    app.register_blueprint(bp)
    monkeypatch.setattr(views, '_check_auth', lambda: True)
    monkeypatch.setattr(views, '_is_admin_user', lambda: True)
    return app.test_client()


@pytest.mark.parametrize('authenticated,admin,status', [(False, False, 401), (True, False, 403)])
def test_unprivileged_requests_cannot_read_database(client, monkeypatch, authenticated, admin, status):
    from src.seller_console import views
    monkeypatch.setattr(views, '_check_auth', lambda: authenticated)
    monkeypatch.setattr(views, '_is_admin_user', lambda: admin)
    read = MagicMock()
    monkeypatch.setattr(ds, 'read_saved', read)
    response = client.get('/seller/admin/discovery')
    assert response.status_code == status
    assert response.headers['Cache-Control'] == 'no-store'
    read.assert_not_called()


def test_admin_page_only_reads_saved_records(client, monkeypatch):
    read = MagicMock(side_effect=saved)
    monkeypatch.setattr(ds, 'read_saved', read)
    response = client.get('/seller/admin/discovery')
    assert response.status_code == 200 and response.headers['Cache-Control'] == 'no-store'
    html = response.get_data(as_text=True)
    assert '마지막 저장' in html and 'KST' in html and '33.3%' in html
    assert '실행 여부와 자동 재개를 보장하지 않습니다' in html
    assert 'private' not in html
    read.assert_called_once_with()


def test_database_failure_returns_retryable_error_page(client, monkeypatch):
    monkeypatch.setattr(ds, 'read_saved', MagicMock(side_effect=RuntimeError('private')))
    response = client.get('/seller/admin/discovery')
    assert response.status_code == 503
    assert '저장 기록을 읽지 못했습니다' in response.get_data(as_text=True)
    assert 'private' not in response.get_data(as_text=True)
