"""tests/conftest.py — pytest 공통 fixture 모음.

모든 테스트 파일에서 재사용 가능한 mock fixture를 제공한다.
- mock_google_sheets: gspread 워크시트 mock
- mock_shopify: Shopify REST/GraphQL mock
- mock_woocommerce: WooCommerce REST API mock
- mock_telegram: Telegram 알림 mock
- mock_env: 기본 환경변수 mock
- flask_client: order_webhook Flask 테스트 클라이언트
"""

import os
import re
import sys
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

# 테스트는 마켓 API 서버를 부르지 않는다 — 목을 빠뜨린 테스트가 가짜 키로 진짜 쿠팡·네이버·11번가에 닿던 길을 이름 풀이에서 막는다
#   (네트워크가 없는 곳에서 돌 때와 같은 실패다). 다른 주소·루프백은 건드리지 않는다. 마켓 응답을 재는 테스트는 HTTP 층을 목으로 바꾼다.
import socket as _socket

_MARKET_API_HOSTS = ("coupang.com", "commerce.naver.com", "11st.co.kr")
_real_getaddrinfo = _socket.getaddrinfo


def _no_market_lookup(host, *args, **kwargs):
    name = host.decode("ascii", "replace") if isinstance(host, bytes) else str(host or "")
    name = name.lower().rstrip(".")
    if any(name == h or name.endswith("." + h) for h in _MARKET_API_HOSTS):
        raise _socket.gaierror(f"tests must not call a marketplace: {name}")
    return _real_getaddrinfo(host, *args, **kwargs)


_socket.getaddrinfo = _no_market_lookup

# 셀러 콘솔 인증 강제는 운영 기본 ON(SELLER_CONSOLE_AUTH 미설정 시 "1"). 단 테스트는
# 세션 없이 페이지를 직접 호출하므로 OFF로 고정한다(모듈 로드 전에 설정해야 반영됨).
os.environ.setdefault("SELLER_CONSOLE_AUTH", "0")
# 감독 12-09 아침: 느린 요청 기록(`perf_log`)은 운영 기본 ON — 뒤에서 쓰는 스레드가 다른 테스트의 상태 칸을 건드리지 않게 테스트는 끈다
#   (그 기록 자체의 계약은 `test_sup1209_speed`가 켜서 본다).
os.environ.setdefault("PERF_LOG", "0")
# 요청 표본(RSS 한 줄)은 운영에서 뒤 스레드가 쓴다 — 테스트는 그 자리에서 쓴다(뒤 스레드가 다른 테스트의 상태 칸을 건드리지 않게).
os.environ.setdefault("REQ_PROBE_ASYNC", "0")
# 순찰 106-C: 등록 전 AI 검수는 운영 기본 ON(`AI_REVIEW` 미설정 시 "1"). 사전검증 잡의 AI 호출 수를 재는 계약(Y8 등)이
#   그 한 번을 세지 않게 테스트 기본은 끈다 — 검수 자체의 계약(test_y15_patrol106_ai_review)은 켜고 잰다.
os.environ.setdefault("AI_REVIEW", "0")
# Y14: 잡 스레드 끝의 gc+malloc_trim(`rss.release`)이 큰 테스트 힙에서 GIL을 1초 넘게 쥐어 벽시계 계약을 깼다 — 테스트에선 끈다
#   (`release` 자체 계약은 tests/test_y14_memory.py가 켜고 잰다).
os.environ.setdefault("RSS_RELEASE", "0")
# Y15(순찰 32) 메모리 측정(gc 객체 전수·모듈 캐시)은 큰 테스트 힙에서 잡 끝마다 수 초 — 사전검증 시간·메모리 계약을 흔든다. 측정 테스트만 켠다.
os.environ.setdefault("MEMPROBE", "0")
# Y15 요금제 한도: 다른 테스트가 한 셀러로 수집 30개를 넘게 만든다 — 한도 테스트(test_y15_billing_limits)만 켠다.
os.environ.setdefault("USAGE_LIMITS", "0")
# Y15 순찰 41 틱 경계 프로브(리스 시작/끝·요청 100개마다 RSS) — 프로브 테스트만 켠다(리스를 잡는 테스트마다 기록이 쌓이지 않게).
os.environ.setdefault("TICK_PROBE", "0")
os.environ.setdefault("SELLER_ORDER_SYNC_ENABLED", "0")    # 틱이 셀러 주문 스레드를 띄우지 않게(그 테스트만 켠다)
os.environ.setdefault("TICK_GAP_WATCH", "0")              # 순찰 43: 틱 공백 감시 스레드는 테스트에서 안 띄운다(그 테스트만 켠다)
os.environ.setdefault("RESTART_RECOVERY", "0")            # P0-운영: 재시작 회수 스레드도 테스트에선 안 띄운다(sweep은 직접 부른다)
# Z8: 대시보드 API는 키가 비면 닫힌다(fail-closed). 테스트 레인만 명시적으로 연다 — 운영(APP_ENV=production)은 무시.
os.environ.setdefault("DASHBOARD_API_OPEN", "1")
# M5 후속: 진단의 img.alicdn.com HEAD(네트워크)는 테스트 레인에서 끈다.
os.environ.setdefault("ALICDN_PROBE", "0")
# M5 후속: 보강 뒤 동영상 백그라운드 작업(다운로드·ffmpeg)은 테스트 레인에서 끈다 — 테스트는 process()를 직접 부른다.
os.environ.setdefault("VIDEO_COLLECT", "0")
# Z3-2: 이미지 번역 전 로컬 OCR 사전판정은 운영 기본 ON. 테스트는 기본 OFF — 파이프라인 계약들이 글자 없는
#   합성 PNG를 쓰는데, 사전판정(Z7부터 텐센트 OCR API)이 켜져 있으면 「한자 없음」으로 건너뛰어 번역 경로를 못 잰다(켜졌는지에 따라
#   결과가 갈리면 안 된다). 사전판정 계약(test_z3_image_budget)은 스스로 켠다.
os.environ.setdefault("IMAGE_OCR_PRECHECK", "0")
# Y7: 쿠팡 대표 사진 판정(이미지 내려받기 + OCR)도 기본 끔 — 켜는 테스트는 직접 켠다(네트워크 0)
os.environ.setdefault("COUPANG_IMAGE_CHECK", "0")
# Z3 자동 경로: mtop 호출 간격(운영 2~3초)은 테스트에서 0 — 계약은 횟수·순서만 본다
os.environ.setdefault("TAOBAO_MTOP_GAP_SEC", "0")
# Z3-B: 진단 화면의 직결 출구 IP(icanhazip) — 테스트는 네트워크 0
os.environ.setdefault("TAOBAO_EXIT_IP_CHECK", "0")
# F51-b: 판매가 환율(`price.sell_fx_rates`)은 FX_USE_LIVE가 **명시적 0**일 때만 실시간을 안 본다(운영 = 실시간).
#   테스트는 네트워크·앞 테스트의 환율 캐시에 따라 값이 바뀌면 안 되므로 0으로 고정한다.
#   옛 `_build_fx_rates`는 미설정 = 0이었으므로 기존 경로엔 변화가 없다.
os.environ.setdefault("FX_USE_LIVE", "0")

# C-F11: 수집 경로가 단축 링크를 **직접 펴려고 밖으로 나간다**(운영 기본 ON).
#   테스트에서 그대로 켜 두면 계약마다 실 HTTP를 시도하다 타임아웃까지 멈춘다 —
#   그건 계약이 아니라 **환경을 재는 것**이다. 그래서 기본 OFF로 고정하고,
#   펴기를 재는 계약만 명시적으로 켜거나 `resolve_short_link`를 목킹한다.
os.environ.setdefault("KGP_SHORT_LINK_RESOLVE", "0")

# J1: 수집하면 옵션 값·상품명 번역 큐가 **백그라운드 스레드**로 번역기(외부 HTTP)를 부른다(운영 기본 ON).
#   테스트에서 켜 두면 계약마다 실 번역 API를 두드린다 — 큐 접수까지만 재고, 워커는 끈다.
#   워커를 재는 계약은 OPTION_TRANSLATE_AUTO_SYNC=1 + 번역기 목킹으로 명시적으로 돌린다.
os.environ.setdefault("OPTION_TRANSLATE_AUTO_OFF", "1")

# V(2026-10-03): 스마트스토어 승인은 **토큰을 실제로 발급해 보고** 판정한다(운영 기본 ON).
#   테스트에서 켜 두면 계약마다 네이버에 토큰 요청을 보낸다 — 끄고, 판정을 재는 계약은 `_issue`를 목킹한다.
os.environ.setdefault("SMARTSTORE_LIVE_PROBE", "0")
# Y7-H(2026-10-09): 네이버 A/S 전화번호(스토어 `NAVER_AS_PHONE`) — 운영엔 늘 있다(19:46 400이 이 칸을 말하지 않음).
#   없으면 사전검증이 `naver_required_afterServiceTelephoneNumber`로 보류한다(그 계약은 test_y7h가 따로 잰다).
os.environ.setdefault("NAVER_AS_PHONE", "010-0000-0000")
# Z10(2026-10-10): 운영은 사전검증 잡을 프로세스당 1개만 돌린다(메모리 보호 — 나머지는 줄 선다). 테스트는 마켓을 멈추게 하는
#   가짜(시간 초과 계약 등)가 많아 한 잡이 다음 테스트의 잡을 줄 세우면 순서에 따라 깨진다 — 여기선 넉넉히. 줄 서기 계약은
#   test_z10_prevalidate_memory가 1로 직접 건다.
os.environ.setdefault("PREVALIDATE_JOB_CONCURRENCY", "8")
# Z10: 잡 메모리 상한(PREVALIDATE_RSS_LIMIT_MB, 운영 400)은 **프로세스 RSS**를 본다 — 테스트 한 프로세스는 수천 개를 돌려 400MB를
#   넘으므로(CI 실측) 여기선 끈다. 상한 계약은 test_z10_prevalidate_memory가 값을 직접 건다.
os.environ.setdefault("PREVALIDATE_RSS_LIMIT_MB", "0")
# Z10-C: 새 잡·크론 시작 문지기(INSTANCE_MEM_START_MAX_MB, 운영 420)도 같다 — gunicorn 밖에선 이 프로세스만 세는데
#   테스트 프로세스는 500MB를 넘는다. 끄고, 문지기 테스트(test_z10c_instance_memory)가 직접 켠다.
os.environ.setdefault("INSTANCE_MEM_START_MAX_MB", "0")


# ──────────────────────────────────────────────────────────
# v86-K: KGP_REQUIRE_BROWSER — 인프라 부재 시 '조용한 skip' 금지(실패로 전환).
#
# 배경(v86-H2 교훈): CI가 collect-only라 실브라우저/노드 하네스가 항상 skip → "값 계약 그린인데
#   화면엔 버튼 없음" 류의 회귀가 통과했다(오너 실기기 사고의 구조적 원인). 이 플래그가 켜지면
#   브라우저/노드/jsdom/Pillow/PG 인프라 부재로 인한 skip을 **실패**로 바꿔, 게이트가 실제로 물게 한다.
#   플래그가 꺼져 있으면(기본) 종전대로 skip — 로컬 개발 편의는 유지.
#
# ※ 인프라 skip만 전환한다(정직). 의도적 로직/데이터 skip(주문 품질 등)은 그대로 둔다.
# ──────────────────────────────────────────────────────────
_REQUIRE_BROWSER = os.getenv("KGP_REQUIRE_BROWSER") == "1"
# 인메모리 하네스 인프라(브라우저/노드/jsdom/Pillow)만 전환한다 — 이것들의 조용한 skip이 곧 '값 그린인데
#   화면엔 버튼 없음' 류 false-green의 원인(v86-H2). PG(DATABASE_URL)는 **별도 인프라 레인**이다: 전역
#   DATABASE_URL은 앱을 PG 모드로 바꿔 인메모리 가정 테스트 다수를 깨므로, PG 계약은 격리된 pg-suite 잡에서
#   따로 돈다 → 여기서는 PG skip을 실패로 바꾸지 않는다(그러면 인메모리 레인이 거짓 red가 된다).
_INFRA_SKIP_RE = re.compile(
    r"(Playwright|chromium|node\s*미설치|jsdom|Pillow|브라우저)",
    re.I,
)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    if not _REQUIRE_BROWSER or not getattr(rep, "skipped", False):
        return
    lr = rep.longrepr
    reason = ""
    try:
        reason = str(lr[2]) if isinstance(lr, tuple) and len(lr) >= 3 else str(lr)
    except Exception:
        reason = str(lr)
    if _INFRA_SKIP_RE.search(reason):
        rep.outcome = "failed"
        rep.longrepr = (
            "KGP_REQUIRE_BROWSER=1: 인프라 부재로 조용한 skip 금지 → 실패 처리. "
            "사유: " + reason + " — CI/로컬에 해당 인프라(브라우저/노드/jsdom/Pillow/PG)를 설치하라."
        )


# ──────────────────────────────────────────────────────────
# 환경변수 fixture
# ──────────────────────────────────────────────────────────

BASE_ENV = {
    'GOOGLE_SERVICE_JSON_B64': 'dGVzdA==',  # base64('test')
    'GOOGLE_SHEET_ID': 'test_sheet_id_123',
    'SHOPIFY_SHOP': 'test-store.myshopify.com',
    'SHOPIFY_ACCESS_TOKEN': 'shpat_test_token',
    'SHOPIFY_CLIENT_SECRET': 'test_client_secret',
    'WOO_BASE_URL': 'https://test-shop.example.com',
    'WOO_CK': 'ck_test_consumer_key',
    'WOO_CS': 'cs_test_consumer_secret',
    'DEEPL_API_KEY': 'test-deepl-api-key:fx',
    'TELEGRAM_BOT_TOKEN': '123456:ABC-test-token',
    'TELEGRAM_CHAT_ID': '-100123456789',
    'APP_VERSION': '8.0.0',
    'TRANSLATE_PROVIDER': 'none',
    'FX_USE_LIVE': '0',
}


@pytest.fixture
def mock_env(monkeypatch):
    """기본 환경변수 mock. 테스트별로 오버라이드 가능."""
    for k, v in BASE_ENV.items():
        monkeypatch.setenv(k, v)
    yield BASE_ENV


# ──────────────────────────────────────────────────────────
# Google Sheets mock fixture
# ──────────────────────────────────────────────────────────

def _make_worksheet(rows: list = None):
    """gspread Worksheet mock을 생성한다."""
    ws = MagicMock()
    rows = rows or []
    ws.get_all_records.return_value = list(rows)
    ws.row_values.return_value = list((rows[0].keys() if rows else []))
    ws.update_cell.return_value = None
    ws.append_row.return_value = None
    ws.update.return_value = None
    return ws


@pytest.fixture
def mock_google_sheets():
    """gspread open_sheet를 mock으로 대체한다."""
    with patch('src.utils.sheets.open_sheet') as mock_open:
        ws = _make_worksheet()
        mock_open.return_value = ws
        yield mock_open, ws


@pytest.fixture
def mock_gspread_authorize():
    """gspread.authorize 전체를 mock으로 대체한다."""
    with patch('gspread.authorize') as mock_auth:
        client = MagicMock()
        mock_auth.return_value = client
        sh = MagicMock()
        client.open_by_key.return_value = sh
        ws = MagicMock()
        ws.get_all_records.return_value = []
        sh.worksheet.return_value = ws
        sh.add_worksheet.return_value = ws
        yield mock_auth, client, sh, ws


# ──────────────────────────────────────────────────────────
# Shopify mock fixture
# ──────────────────────────────────────────────────────────

@pytest.fixture
def mock_shopify_request():
    """Shopify REST API 요청을 mock으로 대체한다."""
    with patch('src.vendors.shopify_client._request_with_retry') as mock_req:
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {'products': [], 'orders': []}
        mock_req.return_value = resp
        yield mock_req


@pytest.fixture
def mock_shopify_graphql():
    """Shopify GraphQL 쿼리를 mock으로 대체한다."""
    with patch('src.vendors.shopify_client.graphql_query') as mock_gql:
        mock_gql.return_value = {
            'products': {'edges': []},
            'productVariants': {'edges': []},
        }
        yield mock_gql


# ──────────────────────────────────────────────────────────
# WooCommerce mock fixture
# ──────────────────────────────────────────────────────────

@pytest.fixture
def mock_woocommerce_request():
    """WooCommerce REST API 요청을 mock으로 대체한다."""
    with patch('src.vendors.woocommerce_client._request_with_retry') as mock_req:
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {'id': 1, 'sku': 'TEST-SKU', 'status': 'publish'}
        mock_req.return_value = resp
        yield mock_req


# ──────────────────────────────────────────────────────────
# Telegram mock fixture
# ──────────────────────────────────────────────────────────

@pytest.fixture
def mock_telegram():
    """Telegram 알림 발송을 mock으로 대체한다."""
    with patch('src.utils.telegram.send_tele') as mock_tele:
        mock_tele.return_value = None
        yield mock_tele


@pytest.fixture
def mock_telegram_requests():
    """Telegram requests.post를 mock으로 대체한다."""
    with patch('requests.post') as mock_post:
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {'ok': True}
        mock_post.return_value = resp
        yield mock_post


# ──────────────────────────────────────────────────────────
# Flask test client fixture
# ──────────────────────────────────────────────────────────

@pytest.fixture
def flask_client():
    """order_webhook Flask 앱의 테스트 클라이언트."""
    import src.order_webhook as wh
    wh.app.config['TESTING'] = True
    # rate limiter는 테스트에서 비활성화
    with wh.app.test_client() as c:
        yield c


# ──────────────────────────────────────────────────────────
# 샘플 데이터 fixture
# ──────────────────────────────────────────────────────────

@pytest.fixture
def sample_catalog_rows():
    """테스트용 카탈로그 행 데이터."""
    return [
        {
            'sku': 'PTR-TNK-001',
            'title_ko': '포터 탱커 브리프케이스',
            'title_en': 'Porter Tanker Briefcase',
            'src_url': 'https://www.yoshidakaban.com/product/100000.html',
            'buy_currency': 'JPY',
            'buy_price': 30800,
            'sell_price_krw': 370000,
            'margin_pct': 18.0,
            'stock': 5,
            'stock_status': 'in_stock',
            'vendor': 'porter',
            'source_country': 'JP',
            'forwarder': 'zenmarket',
            'status': 'active',
        },
        {
            'sku': 'MMP-EDP-001',
            'title_ko': '메모파리 아프리카 레더',
            'title_en': 'Memo Paris African Leather',
            'src_url': 'https://www.memoparis.com/products/african-leather',
            'buy_currency': 'EUR',
            'buy_price': 250.0,
            'sell_price_krw': 420000,
            'margin_pct': 20.0,
            'stock': 3,
            'stock_status': 'in_stock',
            'vendor': 'memo_paris',
            'source_country': 'FR',
            'forwarder': '',
            'status': 'active',
        },
    ]


@pytest.fixture
def sample_order_rows():
    """테스트용 주문 행 데이터."""
    return [
        {
            'order_id': '10001',
            'order_number': '#1001',
            'customer_name': '홍길동',
            'customer_email': 'hong@example.com',
            'order_date': '2026-03-01T10:00:00Z',
            'sku': 'PTR-TNK-001',
            'vendor': 'PORTER',
            'buy_price': 30800,
            'buy_currency': 'JPY',
            'sell_price_krw': 370000,
            'sell_price_usd': 266.0,
            'margin_pct': 18.0,
            'status': 'paid',
            'status_updated_at': '2026-03-01T10:01:00Z',
            'shipping_country': 'KR',
        },
        {
            'order_id': '10002',
            'order_number': '#1002',
            'customer_name': 'Jane Doe',
            'customer_email': 'jane@example.com',
            'order_date': '2026-03-02T11:00:00Z',
            'sku': 'MMP-EDP-001',
            'vendor': 'MEMO_PARIS',
            'buy_price': 250.0,
            'buy_currency': 'EUR',
            'sell_price_krw': 420000,
            'sell_price_usd': 300.0,
            'margin_pct': 20.0,
            'status': 'shipped',
            'status_updated_at': '2026-03-03T08:00:00Z',
            'shipping_country': 'US',
        },
    ]


@pytest.fixture
def sample_fx_rates():
    """테스트용 환율 데이터."""
    return {
        'USDKRW': Decimal('1380'),
        'JPYKRW': Decimal('9.2'),
        'EURKRW': Decimal('1500'),
    }


@pytest.fixture
def sample_shopify_order():
    """테스트용 Shopify 주문 payload."""
    return {
        'id': 12345,
        'order_number': 1001,
        'name': '#1001',
        'email': 'customer@example.com',
        'customer': {'first_name': '길동', 'last_name': '홍', 'email': 'customer@example.com'},
        'line_items': [
            {
                'id': 1,
                'sku': 'PTR-TNK-001',
                'title': 'Porter Tanker Briefcase',
                'quantity': 1,
                'price': '370000.00',
            }
        ],
        'shipping_address': {'country_code': 'KR', 'country': 'South Korea'},
        'financial_status': 'paid',
        'total_price': '370000.00',
        'currency': 'KRW',
    }


# ──────────────────────────────────────────────────────────
# Phase 10: 검증기 상태 리셋 fixture
# ──────────────────────────────────────────────────────────

def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "coupang_precheck: 쿠팡 사전검증의 **깊은 판정**(카테고리·메타·출고지 조회)을 실제로 돌린다 (F48)")
    config.addinivalue_line("markers", "price_precheck: 사전검증의 판매가 관문(등록과 같은 손해 검사)을 실제로 돌린다")


@pytest.fixture(autouse=True)
def _coupang_deep_precheck_not_measured(request, monkeypatch):
    """F48 — 쿠팡 사전검증은 이제 **네트워크로** 카테고리·메타·출고지를 판다.

    옛 계약 대부분은 그 **앞** 관문(자격·배송 칸·제목·가격)을 재는데, 목 없이 깊은 판정까지 가면
    실제 쿠팡 API를 두드린다(스로틀 재시도로 수십 초). 그래서 기본은 **「안 쟀다」(ok=None)**로 두고,
    깊은 판정을 재는 계약은 `@pytest.mark.coupang_precheck`로 **명시해서** 켠다.

    ★ 「안 쟀다」는 **통과가 아니다** — 사전검증은 사유 없이 앞 관문 결과만 돌려준다.
    """
    if request.node.get_closest_marker("coupang_precheck"):
        return
    try:
        import src.channel_sync.coupang_uploader as _cu
    except Exception:                                          # pragma: no cover
        return
    monkeypatch.setattr(_cu, "precheck",
                        lambda product_data: {"ok": None, "holds": [], "notes": []})


@pytest.fixture(autouse=True)
def _price_precheck_not_measured(request, monkeypatch):
    """사전검증이 등록과 같은 판매가 관문을 먼저 지난다(2026-12-27). 옛 계약의 상품은 대부분 원가·환율·수수료율 없이 **다른 칸**을
    재므로 기본은 「안 쟀다」(None)로 둔다. 관문 자체는 `@pytest.mark.price_precheck`로 켜서 잰다(`test_seller_first_sale`)."""
    if request.node.get_closest_marker("price_precheck"):
        return
    from src.seller_console.upload_dispatcher import UploadDispatcher
    monkeypatch.setattr(UploadDispatcher, "_price_precheck", lambda self, product_data, market: None)


@pytest.fixture(autouse=True)
def _fx_extra_no_network(monkeypatch):
    """12-04 오후: 통화 앱 밖 실시간 환율(`src.fx.extra`) — 테스트는 네트워크 0 · 모듈 메모리 표도 비움.
    CI는 네트워크가 열려 있어 SGD 같은 통화가 실제로 받아져 옛 계약(「SGD 못 바꿈」)이 흔들렸다. 재는 계약은 `get=`을 직접 넘긴다."""
    try:
        from src.fx import extra as _fx
    except Exception:                                          # pragma: no cover
        return
    monkeypatch.setattr(_fx, "_http_get", lambda url: {})
    _fx._MEM.update(at=0.0, rates={}, fail_at=0.0)


@pytest.fixture(autouse=True)
def _auth_throttle_reset():
    """로그인·가입·메일 횟수는 프로세스 메모리에 쌓인다 — 앞 테스트의 실패가 다음 테스트를 막지 않게 비운다."""
    from src.auth import throttle
    throttle.reset()
    yield
    throttle.reset()


@pytest.fixture(autouse=True)
def reset_order_validator():
    """각 테스트 후 OrderValidator 중복 감지 캐시를 초기화한다.

    order_webhook.py의 모듈 레벨 order_validator 싱글톤이 테스트 간
    상태를 공유하지 않도록 한다.
    """
    yield
    try:
        import src.order_webhook as wh
        if hasattr(wh, 'order_validator'):
            wh.order_validator.reset_duplicate_cache()
    except Exception:
        pass


@pytest.fixture(autouse=True)
def _reset_inmemory_stores():
    """PG-only 전환: PG 미설정(개발/테스트) 인메모리 스토어를 테스트 간 초기화(상태 누수 방지)."""
    def _clear():
        try:
            import src.seller_console.collect_history_store as ch
            ch._in_memory[:] = []
            # 테스트별 수집 상품 ID가 같아도 이전 테스트의 전송 선점을 상속하지 않는다.
            from src.db import image_translate_queue_pg as state
            with state._LOCK:
                for key in list(state._MEM_STATE):
                    if key.startswith("registration:attempt:"):
                        state._MEM_STATE.pop(key, None)
        except Exception:
            pass
        try:
            import src.auth.personal_tokens as pt
            pt._in_memory[:] = []
            pt._token_cache.clear()
        except Exception:
            pass
        try:
            import src.seller_console.orders.sheets_adapter as oa
            oa._MEM.rows[:] = []
        except Exception:
            pass
        try:                                          # Y15 P0-2: 공유 판정 60초 캐시(테스트마다 정체성 표를 바꿔 끼운다)
            import src.seller_console.market_credentials as mc
            mc._shared_cache.clear()
        except Exception:
            pass
        try:                                          # Y15 P0-1: 스마트스토어 실측 캐시(키 범위별)
            import src.seller_console.smartstore_routing as ssr
            ssr._probes.clear()
        except Exception:
            pass
    _clear()
    yield
    _clear()


# ──────────────────────────────────────────────────────────
# Phase 31-35 fixtures
# ──────────────────────────────────────────────────────────

@pytest.fixture
def mock_inventory_sync():
    """재고 동기화 mock fixture."""
    with patch('src.inventory_sync.sync_manager.InventorySyncManager') as mock_cls:
        mock_instance = MagicMock()
        mock_cls.return_value = mock_instance
        mock_instance.sync_all_channels.return_value = {'synced_count': 0, 'results': {}, 'timestamp': '2024-01-01'}
        mock_instance.sync_sku.return_value = {'sku': 'test', 'resolved_stock': 10}
        mock_instance.get_sync_status.return_value = {'channels': ['coupang', 'naver', 'internal'], 'last_sync': {}}
        yield mock_instance


@pytest.fixture
def mock_translation():
    """번역 관리자 mock fixture."""
    with patch('src.translation.translator.TranslationManager') as mock_cls:
        mock_instance = MagicMock()
        mock_cls.return_value = mock_instance
        mock_instance.get_all.return_value = []
        mock_instance.create_request.return_value = {
            'request_id': 'test-req-id',
            'status': 'review',
            'translated_text': '[ko] test',
        }
        yield mock_instance


@pytest.fixture
def mock_pricing_engine():
    """가격 엔진 mock fixture."""
    with patch('src.pricing_engine.auto_pricer.AutoPricer') as mock_cls:
        mock_instance = MagicMock()
        mock_cls.return_value = mock_instance
        mock_instance.run.return_value = {'dry_run': True, 'processed': 0, 'results': []}
        mock_instance.simulate.return_value = {'sku': 'test', 'prices': {'margin_based': '14286'}}
        yield mock_instance


@pytest.fixture
def mock_suppliers():
    """공급자 관리자 mock fixture."""
    with patch('src.suppliers.supplier_manager.SupplierManager') as mock_cls:
        mock_instance = MagicMock()
        mock_cls.return_value = mock_instance
        mock_instance.list_all.return_value = []
        yield mock_instance


@pytest.fixture
def mock_notification_hub():
    """알림 허브 mock fixture."""
    with patch('src.notifications.notification_hub.NotificationHub') as mock_cls:
        mock_instance = MagicMock()
        mock_cls.return_value = mock_instance
        mock_instance.dispatch.return_value = {}
        yield mock_instance


@pytest.fixture(autouse=True)
def _onebound_learned_limits_reset():
    """온바운드가 응답 api_info로 배운 키 한도(max)·오늘 4013 막음은 운영 상태다 — 테스트마다 비운다(다음 테스트로 새지 않게)."""
    try:
        from src.collectors import taobao_provider_onebound as _ob
        from src.db import image_translate_queue_pg as _st
        _st.state_set(_ob._LIMITS, {})
        _st.state_set(_ob._QUOTA + _ob._cst_day(), {})
        # 오늘 온바운드 호출 수(우리 계수기)도 테스트마다 0 — 배운 max(10)와 앞 테스트의 누적이 만나 상한에 걸리지 않게
        from src.db import option_translate_queue_pg as _oq
        with _oq._LOCK:
            _oq._MEM_DAY.pop(_ob._day_key(), None)
        if _oq._enabled():                       # PG 레인: 같은 app_state 표(take_n이 {"n": …}로 센다)
            _st.state_set(_ob._day_key(), {"n": 0})
        _st.state_set(_ob._REFRESH_TRY + _ob._cst_day(), {})   # Z3-D 새로 받기 쿨다운·출처 계수·마지막 새로 받기
        _st.state_set(_ob._src_key(), {})
        _st.state_set("onebound:last_refresh", {})
        from src.services import onebound_carry as _carry   # Z3-C 이월 대기·하루 1회 알림 기록도 비운다
        _st.state_set(_carry.KEY, {})
        _st.state_set(_carry._ALERT + _ob._cst_day(), {})
    except Exception:
        pass
    yield


@pytest.fixture(autouse=True)
def _naver_store_less_addresses(request, monkeypatch):
    """Y7-H(2026-10-09): 스토어 없는 맥락(테스트의 「smartstore」)의 출고지·반품지 주소 ID.

    운영 두 스토어(셰고가·고코스모스)는 업로더 기본값이 있다. 비어 있으면 사전검증이 `naver_required_shippingAddressId`로
    보류한다(정직 — 빈 주소로는 등록이 안 된다). 스토어별 기본값·주소록 계약을 재는 파일은
    `NAVER_ADDRESS_DEFAULTS = False`로 끈다.
    """
    if getattr(request.module, "NAVER_ADDRESS_DEFAULTS", True):
        for k, v in (("NAVER_SHIP_ADDRESS_ID", "1"), ("NAVER_RETURN_ADDRESS_ID", "2")):
            if not os.getenv(k):
                monkeypatch.setenv(k, v)


@pytest.fixture(autouse=True)
def _clear_coupang_shared_cache():
    """오너 11-27 ②: 쿠팡 카테고리 예측·메타 프로세스 캐시(6시간)가 시험 사이로 새지 않게 — 시험마다 비운다."""
    try:
        from src.uploaders import coupang_uploader as _cu
        with _cu._SHARED_LOCK:
            _cu._SHARED.clear()
    except Exception:
        pass
    yield
