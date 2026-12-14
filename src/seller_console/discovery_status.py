"""Read-only, administrator-only view of durable discovery checkpoints."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import time

ACCOUNTS = (('gogane', '고가네'), ('woojoo', '우주'))
PARENT = 'percenty:discovery:v1:coupang:'
OPTION = 'percenty:option-discovery:v1:coupang:'
# Aggregate parent pages in PostgreSQL; never download product/customer payloads.
SQL = """
SELECT key, jsonb_build_object(
 'status', value->'status', 'updated_at', value->'updated_at',
 'next_request_at', value->'next_request_at', 'in_flight', value->'in_flight',
 'cursor', value->'cursor', 'options', value->'options',
 'held_products', value->'held_products',
 'products', CASE WHEN jsonb_typeof(value->'pages') = 'array' THEN
   (SELECT COALESCE(SUM(jsonb_array_length(p->'rows')), 0)
    FROM jsonb_array_elements(value->'pages') AS p) ELSE NULL END)
FROM app_state WHERE key = ANY(%s)
"""


def read_saved():
    from src.db import pg
    if not pg.db_url():
        raise RuntimeError('discovery_database_unavailable')
    keys = [prefix + account for account, _ in ACCOUNTS for prefix in (PARENT, OPTION)]
    with pg.query() as cur:
        cur.execute(SQL, (keys,))
        records = dict(cur.fetchall())
        from src.services.discovery_runner import COMMAND, STATE
        cur.execute('SELECT key,value FROM app_state WHERE key = ANY(%s)', ([COMMAND, STATE],))
        records.update(dict(cur.fetchall()))
        return records


def _count(value):
    if type(value) is not int or value < 0:
        raise ValueError('invalid count')
    return value


def _stamp(value):
    if type(value) not in (int, float) or not 0 < value < 1e12:
        raise ValueError('invalid timestamp')
    return datetime.fromtimestamp(value, timezone.utc).astimezone(ZoneInfo('Asia/Seoul')).strftime('%Y-%m-%d %H:%M:%S KST')


def snapshot(*, read=None, now=None):
    now = time.time() if now is None else now
    try:
        saved = (read or read_saved)()
    except Exception:
        return {'available': False, 'rows': [], 'checked_at': _stamp(now)}
    runner = runner_summary(saved, now)
    rows = []
    for account, label in ACCOUNTS:
        row = {'label': label, 'state': '저장 기록 없음', 'parent_count': None,
               'processed': None, 'options': None, 'held': None, 'remaining': None,
               'saved_at': None, 'wait_until': None, 'percent': None}
        try:
            parent, option = saved.get(PARENT + account), saved.get(OPTION + account)
            if parent is not None:
                row['parent_count'] = _count(parent['products'])
            if option is not None:
                row.update(processed=_count(option['cursor']), options=_count(option['options']),
                           held=_count(option['held_products']), saved_at=_stamp(option['updated_at']))
                status = option['status']
                if status not in ('ready', 'paused', 'blocked', 'complete') or type(option['in_flight']) is not bool:
                    raise ValueError('invalid state')
                if row['held'] > row['processed']:
                    raise ValueError('invalid held count')
                if parent and parent.get('status') == 'complete':
                    total = row['parent_count']
                    if row['processed'] > total or (status == 'complete') != (row['processed'] == total):
                        raise ValueError('invalid cursor')
                    row['remaining'] = total - row['processed']
                    row['percent'] = round(row['processed'] / total * 100, 1) if total else 100
                elif status == 'complete':
                    raise ValueError('parent scan incomplete')
                row['state'] = {'ready': '다음 배치 대기 기록', 'paused': '재개 확인 필요',
                                'blocked': '중단 사유 확인 필요', 'complete': '옵션 식별 조회 완료'}[status]
                if option['in_flight']:
                    row['state'] = '응답 저장 대기 기록'
                elif status == 'paused':
                    next_at = option['next_request_at']
                    next_label = _stamp(next_at)
                    if next_at > now:
                        row.update(state='호출 제한·오류 후 대기', wait_until=next_label)
            elif parent:
                row['saved_at'] = _stamp(parent['updated_at'])
                row['state'] = '옵션 조회 시작 전' if parent.get('status') == 'complete' else '상품 목록 조회 기록'
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            row = {'label': label, 'state': '저장 기록 확인 필요', 'parent_count': None,
                   'processed': None, 'options': None, 'held': None, 'remaining': None,
                   'saved_at': None, 'wait_until': None, 'percent': None}
        rows.append(row)
    return {'available': True, 'rows': rows, 'checked_at': _stamp(now), 'runner': runner}


def runner_summary(saved, now):
    from src.services import discovery_runner as runner
    command, state = saved.get(runner.COMMAND), saved.get(runner.STATE)
    if command is None and state is None:
        return {'label': '자동 이어하기 미설정', 'heartbeat': None, 'until': None}
    try:
        runner.validate(command, state)
        label = {'running': '조회 배치 실행 기록', 'waiting': '자동 이어하기 설정됨',
                 'paused': '운영자 일시정지', 'paused_memory': '메모리 여유 후 재개 대기',
                 'complete': '조회 작업 완료', 'blocked': '중단 사유 확인 필요',
                 'budget_exhausted': '설정한 실행 한도 종료'}[state['status']]
        if not command['enabled']:
            label = '운영자 일시정지'
        elif now >= command['expires_at'] and state['status'] != 'complete':
            label = '설정한 실행 기간 종료'
        elif state['status'] not in runner.TERMINAL and now - state['heartbeat_at'] > 600:
            label = '최근 응답 없음 · 다음 정기 점검에서 재개 확인'
        return {'label': label, 'heartbeat': _stamp(state['heartbeat_at']),
                'until': _stamp(command['expires_at'])}
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return {'label': '자동 이어하기 기록 확인 필요', 'heartbeat': None, 'until': None}


def register(bp):
    @bp.get('/admin/discovery')
    def discovery_status_home():
        from flask import make_response, render_template
        from .views import _check_auth, _is_admin_user
        if not _check_auth():
            response = make_response('로그인이 필요합니다.', 401)
        elif not _is_admin_user():
            response = make_response('관리자만 볼 수 있습니다.', 403)
        else:
            data = snapshot()
            response = make_response(render_template('discovery_status.html', page='diagnostics', discovery=data),
                                     200 if data['available'] else 503)
        response.headers['Cache-Control'] = 'no-store'
        return response
