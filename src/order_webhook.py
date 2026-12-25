import hmac
import logging
import os
import sys
import time

from flask import Flask, Blueprint, request, jsonify, redirect, render_template, session
from flask_cors import CORS

from .vendors.shopify_client import verify_webhook
from .vendors.woocommerce_client import verify_woo_webhook
from .orders.router import OrderRouter
from .orders.notifier import OrderNotifier
from .orders.tracker import OrderTracker
from .dashboard.order_status import OrderStatusTracker
from .utils.rate_limiter import create_limiter, LIMIT_WEBHOOK, LIMIT_HEALTH
from .middleware.request_logger import RequestLogger
from .middleware.security import SecurityMiddleware
from .validation.order_validator import OrderValidator, DUPLICATE_ORDER_TAG
from .audit.audit_logger import AuditLogger
from .audit.event_types import EventType
from .utils.branding import get_brand_name, get_brand_name_ko

logger = logging.getLogger(__name__)

# v44 0-1: 부팅 시 환경변수 도달 여부를 1줄로(값 마스킹) — '키 있는데 미설정' 헛걸음 방지.
# v45 P8: 리포트 전에 키를 in-place 정제 → 이후 모든 모듈(AI 초안 copywriter·번역 translator 등)이
#   raw os.getenv로 읽어도 따옴표/공백 없는 값을 본다(단일 소스, AI 초안·번역 실동작 보장).
try:
    from src.utils.env import boot_env_report, sanitize_env_inplace
    _cleaned = sanitize_env_inplace()
    if _cleaned:
        logger.info("환경변수 정제(따옴표/공백 제거): %s", ", ".join(_cleaned))
    logger.info(boot_env_report())
except Exception:
    pass
# Z3-P/Z3-B: 타오바오 자동 경로 부팅 1줄 — proxy인데 프록시 주소가 비면 경고(조용한 relay2 폴백 없음),
#   공급자 onebound인데 키가 비면 경고(그 건은 수동 카드)
try:
    from src.services.taobao_auto import startup_check as _z3_startup
    _z3_startup()
except Exception:
    pass

# PG-only 전환: 1차 저장소 = Supabase Postgres. 부팅 시 연결·스키마 부트스트랩(성공 시 'DB 연결: Supabase OK').
#   프로덕션(APP_ENV=production)에서 DATABASE_URL이 없거나 연결 실패면 **조용한 폴백 대신 부팅 실패**
#   (명확한 에러) — 셀러 데이터가 비영속 인메모리로 새는 것을 원천 차단. 개발/테스트는 인메모리 허용.
# F21-3: 외부 호출 계측 겹을 **부팅 때 한 번** 씌운다(멱등, 재기만 함).
#   공용 HTTP 래퍼가 없어 호출부마다 심으면 **모르는 자리**가 빠진다 —
#   원인을 모르는 채 아는 자리만 재면 그게 바로 이번 판에서 피하려는 것이다.
try:
    from src.utils.perf import install_external_probe as _install_ext_probe
    _install_ext_probe()
    # Z9: urllib3를 직접 쓰는 SDK(Cloudinary 등)도 — `requests` 겹이 센 호출은 건너뛴다(이중 계상 0)
    from src.utils.perf import install_urllib3_probe as _install_u3_probe
    _install_u3_probe()
except Exception as _probe_exc:
    logger.warning("외부 호출 계측 설치 실패(계속): %s", _probe_exc)

try:
    from src.db import pg as _pgboot
    _pg_ok = _pgboot.pg_enabled()     # 성공 시 pg.py가 'DB 연결: Supabase OK' 로깅
    if _pg_ok:
        _pgboot.init_schema()         # 이관 테이블 idempotent 생성(직접 연결)
        # P0-운영(오너 2026-10-23): 정체성 부트스트랩·CDN 백필은 **포트 바인드 뒤**(백그라운드 `boot-chores`) — 아래 `start_background_threads`.
    else:
        # v87-W3: '조용한 휘발' 봉인. 예전 가드는 APP_ENV==production일 때만 실패해, 그 값을
        #   안 두면 배포서도 조용히 in-memory로 폴백 → 수집 이력이 배포마다 소실됐다. 이제
        #   **배포 컨테이너(Render 등)면 PG 없이는 부팅 실패**(데이터가 새는 걸 원천 차단).
        #   의도적 휘발 운영은 ALLOW_VOLATILE_STORAGE=1로만 허용(명시적 옵트인).
        _deployed = _pgboot.is_deployed()
        _allow_volatile = str(os.getenv("ALLOW_VOLATILE_STORAGE", "")).strip().lower() in ("1", "true", "yes", "on")
        if _deployed and not _allow_volatile:
            raise RuntimeError(
                "DATABASE_URL(Supabase Postgres)이 설정되지 않았거나 연결에 실패했습니다. "
                "배포 컨테이너에서는 수집 이력 등이 컨테이너 로컬(in-memory)로 저장돼 **배포마다 소실**됩니다. "
                "Render 환경변수 DATABASE_URL(6543 풀러)·DATABASE_URL_DIRECT(5432)를 설정하세요. "
                "(의도적 휘발 운영이면 ALLOW_VOLATILE_STORAGE=1)"
            )
        elif _deployed:
            logger.error(
                "⚠️ 저장 휘발 경고: DATABASE_URL 미도달 — 수집 이력이 in-memory로 배포마다 소실됩니다"
                " (ALLOW_VOLATILE_STORAGE=1로 명시 허용됨). DATABASE_URL 확인 권장."
            )
except RuntimeError:
    raise                              # 부팅 실패는 그대로 전파(프로세스 기동 중단)
except Exception as _pgexc:
    logger.warning("Supabase 부팅 연결/스키마 확인 실패: %s", _pgexc)
    try:
        from src.db.pg import is_deployed as _is_dep
        _dep = _is_dep()
    except Exception:
        _dep = str(os.getenv("APP_ENV", "")).strip().lower() == "production"
    if _dep and str(os.getenv("ALLOW_VOLATILE_STORAGE", "")).strip().lower() not in ("1", "true", "yes", "on"):
        raise

# V(2026-10-03): 스마트스토어 두 스토어 토큰 실측 — 부팅을 기다리게 하지 않게 백그라운드로 한 번.
#   결과(원문·상품 수·시각)는 로그 1줄 + app_state `smartstore:probe`. 토큰 값은 어디에도 안 남긴다.
#   테스트는 SMARTSTORE_LIVE_PROBE=0(conftest)이라 네트워크에 나가지 않는다.
def _smartstore_boot_probe():
    try:
        from src.seller_console import smartstore_routing as _ssr
        _ssr.probe_all(force=True)
    except Exception as _ssexc:
        logger.warning("스마트스토어 부팅 실측 실패(계속): %s", _ssexc)


def _warm_screen_values() -> dict:
    """화면용 값 미리 읽기 — `{이름: 읽었나}`. 부팅 부가 작업(뒤 스레드)에서 부른다. 시트가 없으면 전부 False."""
    out: dict = {}
    for name, mod, fn in (("billing", "src.seller_console.billing_store", "warm_view"),
                          #   소싱처 줄 = 대시보드의 수 + 수집 화면의 칩(감독 12-09 밤 2 · 수집 화면 2.4초 중 시트 4번 2.1초) — 한 번 읽어 둘 다
                          ("sources", "src.seller_console.my_sources_store", "warm_view"),
                          ("market_status", "src.seller_console.widgets", "warm_market_status"),
                          ("catalog", "src.orders.catalog_lookup", "warm_view"),
                          #   목록 화면(감독 12-09 아침 · 심사 계정 6.3~7.4초 중 시트 12번): 번역 무료 횟수 · 그룹
                          ("translation_usage", "src.seller_console.translation_usage", "warm_view"),
                          ("collect_groups", "src.seller_console.collect_groups", "warm_view")):
        try:
            import importlib
            out[name] = bool(getattr(importlib.import_module(mod), fn)())
        except Exception as exc:                                 # noqa: BLE001 — 하나가 실패해도 나머지는 읽는다
            out[name] = False
            logger.warning("화면용 값 미리 읽기 실패(%s): %s", name, type(exc).__name__)
    return out


def _boot_chores():
    """부팅 부가 작업 — 포트 바인드를 붙잡지 않게 백그라운드에서. 실패해도 서비스는 계속."""
    try:
        from src.db import pg as _pgc
        if not _pgc.pg_enabled():
            return
    except Exception:                                            # noqa: BLE001
        return
    # 감독 12-09 아침 1: 첫 대시보드가 환율 API를 기다리지 않게 뒤에서 미리 받아 둔다(실패해도 계속 · 값이 있으면 아무것도 안 함).
    try:
        from src.seller_console import data_aggregator as _da_fx
        _da_fx.warm_fx_async()
    except Exception as _fxexc:                                  # noqa: BLE001
        logger.debug("환율 미리 받기 건너뜀: %s", _fxexc)
    # 감독 12-09 아침 1: 배포 뒤 **첫 화면**이 구글 시트를 기다리지 않게 화면용 값을 뒤에서 미리 읽어 둔다.
    #   운영 실측(#1128 뒤 · 심사 계정): 대시보드 첫 열기 9.2초(시트 12번 7.1초) · 둘째 0.9초 — 기억이 비어 있는 첫 한 번이 문제였다.
    #   읽기 4번(요금제 · 소싱처 수 · 마켓 상품 현황 · 주문 화면용 카탈로그) · 하나가 실패해도 나머지는 읽는다 · 실패는 화면이 예전처럼 그 자리에서 읽는다.
    _warm_screen_values()
    # C-F19: 로그인 정체성 고정·정리. **배포와 함께 자동**으로 돌고 멱등이다(오너 Shell 불필요).
    #   실측(2026-09-13 16:02): 로그인할 때마다 새 user_id가 나서 데이터를 쥔 UUID와 흩어졌다.
    #   표를 세우고, **같은 사람임이 증명된 고아만** 정본으로 합친다(백업 후). 실패해도 계속.
    try:
        from src.auth.identity import bootstrap as _identity_bootstrap
        _identity_bootstrap()
    except Exception as _idexc:
        logger.warning("정체성 부트스트랩 실패(계속): %s", _idexc)
    # D2b: 번역본에 **외부에서 열리는 주소**를 붙인다(CDN 백필, 멱등). Cloudinary가 없으면 아무것도 하지 않는다.
    try:
        from src.services.image_cdn_backfill import run_quietly as _cdn_backfill
        _cdn_backfill()
    except Exception as _cbexc:
        logger.warning("번역본 CDN 백필 건너뜀(계속): %s", _cbexc)
    # P0-운영(오너 2026-10-23): 강제 종료·OOM으로 죽은 프로세스가 남긴 「running」 사전검증 잡·일회성 줄을 닫고 안전한 것만 다시 넣는다.
    #   판정 창(최대 20분) 뒤 한 번 더 보므로 따로 띄운다(부가 작업·임포트를 붙잡지 않게).
    if os.getenv("RESTART_RECOVERY", "1").strip().lower() not in ("0", "false", "no", "off"):
        try:
            from src.services import restart_recovery as _rr
            from src.utils import shutdown as _sd_rr
            _sd_rr.start_daemon(_rr.boot_sweep, "restart-recovery")
        except Exception as _rrexc:                              # noqa: BLE001
            logger.warning("재시작 회수 시작 실패(계속): %s", _rrexc)
        # 오너 11-27 02:07 ②: 관리자 긴 작업 줄 — 새로 뜬 일꾼이 10분 틱을 기다리지 않고 멈춘 줄을 이어서
        try:
            from src.services import durable_job as _dj
            _dj.boot_resume()
        except Exception as _djexc:                              # noqa: BLE001
            logger.warning("긴 작업 부팅 이어하기 시작 실패(계속): %s", _djexc)


_BG_STARTED = {"pid": None}


def start_background_threads(chores_inline: bool = False) -> bool:
    """P0-운영(오너 2026-10-23 Render 로그): 상시 백그라운드 일을 **이 프로세스에서** 한 번 띄운다.

    gunicorn `preload_app`이면 앱 임포트가 **마스터**에서 일어나 여기서 띄운 스레드가 전부 마스터에 붙었다 — 마스터가 SIGTERM에
    「Shutting down」을 찍고도 그 일(스레드 풀 포함)을 기다리느라 안 끝났다(10-23 09:10 vssjj). 그래서 gunicorn 아래선 임포트 때
    띄우지 않고(`KGP_DEFER_BG_THREADS=1` — `gunicorn.conf.py`가 세운다) **워커가 포크된 뒤**(`post_fork`) 여기를 부른다. 마스터는 감독만.
    gunicorn 밖(개발 서버·테스트)은 예전처럼 임포트 때. 같은 프로세스에서 두 번 부르면 아무것도 안 한다."""
    if _BG_STARTED["pid"] == os.getpid():
        return False
    _BG_STARTED["pid"] = os.getpid()
    from src.utils import shutdown as _sd
    if chores_inline:                                            # gunicorn 밖(개발·테스트): 예전처럼 임포트 때 끝낸다
        _boot_chores()
    else:
        _sd.start_daemon(_boot_chores, "boot-chores")
    if os.getenv("SMARTSTORE_LIVE_PROBE", "1").strip().lower() not in ("0", "false", "no", "off"):
        _sd.start_daemon(_smartstore_boot_probe, "smartstore-boot-probe")
    # 순찰 43(2026-10-23): 틱 공백 30분 텔레그램 — 틱이 안 들어오는 날(도메인·cron 끊김)은 /cron 안에서 알 수 없어 서버 안 타이머로 본다.
    try:
        from src.services import tick_watch as _tick_gap
        _tick_gap.start_gap_watch()
    except Exception as _tgexc:                               # noqa: BLE001
        logger.warning("틱 공백 감시 시작 실패(계속): %s", _tgexc)
    # Y4(2026-10-04): 이미지 번역 차단기 — 글자 없는 사진을 실패에서 뺀 재계산이 상한 아래면 풀고 대기분을 다시 돈다.
    #   워커 서비스(WORKERS_ENABLED)에서만. 사람이 멈춘 것은 그대로.
    try:
        from src.services import workers as _wk
        if _wk.workers_enabled():
            from src.services import image_translate_auto as _imgauto
            logger.info("이미지 번역 차단기: %s", _imgauto.heal_breaker())
    except Exception as _hbexc:
        logger.warning("이미지 번역 차단기 재계산 실패(계속): %s", _hbexc)
    # W1·W2(2026-10-03): 네이버 주문 폴러 워커 — NAVER_ORDER_POLL=1 + WORKERS_ENABLED 서비스에서만(기본 꺼짐).
    try:
        from src.order_alerts.naver_worker import start_if_enabled as _naver_poll_start
        logger.info("네이버 주문 폴러: %s", _naver_poll_start())
    except Exception as _npexc:
        logger.warning("네이버 주문 폴러 시작 실패(계속): %s", _npexc)
    # Z3-C(2026-10-07): 온바운드 하루 한도 이월 대기 — 한도가 풀리면(베이징 자정·「새로 받기」) 자동 수집. 워커 서비스에서만.
    try:
        from src.services.onebound_carry import start_if_enabled as _carry_start
        logger.info("온바운드 이월 대기: %s", _carry_start())
    except Exception as _carry_exc:
        logger.warning("온바운드 이월 대기 시작 실패(계속): %s", _carry_exc)
    return True


if os.getenv("KGP_DEFER_BG_THREADS", "0") != "1":
    start_background_threads(chores_inline=True)

app = Flask(__name__)

# 프록시(Render/nginx) 뒤에서 X-Forwarded-Proto/Host를 신뢰하여 scheme/host를 올바르게 반영
# x_for=1, x_proto=1, x_host=1 — 단일 신뢰 프록시 환경(Render)에 맞춤
try:
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)
except ImportError:
    pass  # 극히 오래된 Werkzeug 환경 예외 처리 (0.9 이상이면 지원)


@app.context_processor
def inject_brand_name():
    from src.utils.build_info import get_build_sha
    from src.utils.app_shell import is_app_request
    return {"brand_name": get_brand_name(), "brand_name_ko": get_brand_name_ko(), "build_sha": get_build_sha(),
            "is_app": is_app_request(request)}


@app.after_request
def _remember_app_shell(response):
    """오너 11-23: 앱 시작 주소 `?app=1` → 쿠키로 기억(이후 링크도 앱 셸로 렌더)."""
    from src.utils.app_shell import remember_app
    return remember_app(request, response)

_AUTO_BLUEPRINT_CANDIDATE_MODULES = (
    "src.api.po_link_routes",
    "src.cs.inbox_routes",
    "src.cs.messaging_routes",
    "src.cs.autoreply_routes",
    "src.returns.routes",
    "src.settlement.routes",
    "src.me.routes",
    "src.orders.auto_routes",
    "src.shipping.routes",
    "src.inventory.omni_routes",
    "src.inventory.reorder_routes",
    "src.wholesale.routes",
    "src.subscriptions.routes",
    "src.marketing.routes",
    "src.sourcing.routes",
    "src.listing.routes",
    "src.media.routes",
    "src.ads.routes",
    "src.pricing.routes",
    "src.api.tokens_routes",
    "src.api.status_routes",
    "src.discovery.routes",
    "src.bookmarklet.routes",
    # Phase 149: AI 상품등록 자동화
    "src.ai_listing.routes",
    "src.proxy_buy.routes",
)


def _configure_logging() -> None:
    level_name = (os.getenv("GUNICORN_LOG_LEVEL") or os.getenv("LOG_LEVEL") or "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(level=level, stream=sys.stdout)
    root.setLevel(level)


_configure_logging()


def _auto_register_blueprints(flask_app: Flask, module_names: tuple[str, ...] | None = None) -> list[str]:
    """수동 등록 누락 대비용 블루프린트 자동 등록 안전망."""
    import importlib

    registered: list[str] = []
    for module_name in module_names or _AUTO_BLUEPRINT_CANDIDATE_MODULES:
        try:
            mod = importlib.import_module(module_name)
        except SyntaxError as exc:
            logger.error("자동 등록 후보 구문 오류(%s): %s", module_name, exc)
            raise
        except (ImportError, ModuleNotFoundError) as exc:
            logger.debug("자동 등록 후보 import 실패(%s): %s", module_name, exc)
            continue
        bp_obj = getattr(mod, "bp", None) or getattr(mod, "blueprint", None)
        if not isinstance(bp_obj, Blueprint):
            continue
        if bp_obj.name in flask_app.blueprints:
            continue
        try:
            flask_app.register_blueprint(bp_obj)
            registered.append(bp_obj.name)
            logger.info("[auto-register] %s (%s)", bp_obj.name, module_name)
        except (ValueError, AssertionError) as exc:
            logger.warning("[auto-register] Blueprint 등록 실패(%s): %s", module_name, exc)
    flask_app.config["AUTO_REGISTERED_BLUEPRINTS"] = registered
    return registered

# 대시보드 API Blueprint 등록 (DASHBOARD_API_ENABLED=1 시)
if os.getenv("DASHBOARD_API_ENABLED", "1") == "1":
    try:
        from .api import dashboard_bp
        app.register_blueprint(dashboard_bp)
        logger.info("대시보드 API Blueprint 등록 완료")
    except Exception as _bp_exc:
        logger.warning("대시보드 API Blueprint 등록 실패: %s", _bp_exc)

# 대시보드 웹 UI Blueprint 등록 (DASHBOARD_WEB_UI_ENABLED=1 시)
if os.getenv("DASHBOARD_WEB_UI_ENABLED", "1") == "1":
    try:
        from .dashboard.web_ui import web_ui_bp
        app.register_blueprint(web_ui_bp)
        logger.info("대시보드 웹 UI Blueprint 등록 완료")
    except Exception as _web_ui_exc:
        logger.warning("대시보드 웹 UI Blueprint 등록 실패: %s", _web_ui_exc)

# 설정 관리 API Blueprint 등록
try:
    from .api.config_routes import config_bp
    app.register_blueprint(config_bp)
    logger.info("설정 관리 API Blueprint 등록 완료")
except Exception as _cfg_bp_exc:
    logger.warning("설정 관리 API Blueprint 등록 실패: %s", _cfg_bp_exc)

# 리뷰 관리 API Blueprint 등록
try:
    from .api.reviews_api import reviews_bp
    app.register_blueprint(reviews_bp)
    logger.info("리뷰 API Blueprint 등록 완료")
except Exception as _rev_bp_exc:
    logger.warning("리뷰 API Blueprint 등록 실패: %s", _rev_bp_exc)

# 프로모션 관리 API Blueprint 등록
try:
    from .api.promotions_api import promotions_bp
    app.register_blueprint(promotions_bp)
    logger.info("프로모션 API Blueprint 등록 완료")
except Exception as _promo_bp_exc:
    logger.warning("프로모션 API Blueprint 등록 실패: %s", _promo_bp_exc)

# CRM API Blueprint 등록
try:
    from .api.crm_api import crm_bp
    app.register_blueprint(crm_bp)
    logger.info("CRM API Blueprint 등록 완료")
except Exception as _crm_bp_exc:
    logger.warning("CRM API Blueprint 등록 실패: %s", _crm_bp_exc)

# Marketing API Blueprint 등록
try:
    from .api.marketing_api import marketing_bp
    app.register_blueprint(marketing_bp)
    logger.info("마케팅 API Blueprint 등록 완료")
except Exception as _mkt_bp_exc:
    logger.warning("마케팅 API Blueprint 등록 실패: %s", _mkt_bp_exc)

# 리포트 API Blueprint 등록
try:
    from .api.reports_api import reports_bp
    app.register_blueprint(reports_bp)
    logger.info("리포트 API Blueprint 등록 완료")
except Exception as _rep_bp_exc:
    logger.warning("리포트 API Blueprint 등록 실패: %s", _rep_bp_exc)

# SEO API Blueprint 등록
try:
    from .api.seo_api import seo_bp
    app.register_blueprint(seo_bp)
    logger.info("SEO API Blueprint 등록 완료")
except Exception as _seo_bp_exc:
    logger.warning("SEO API Blueprint 등록 실패: %s", _seo_bp_exc)

# 경쟁사 분석 API Blueprint 등록
try:
    from .api.competitor_api import competitor_bp
    app.register_blueprint(competitor_bp)
    logger.info("경쟁사 분석 API Blueprint 등록 완료")
except Exception as _comp_bp_exc:
    logger.warning("경쟁사 분석 API Blueprint 등록 실패: %s", _comp_bp_exc)

# 수요 예측 API Blueprint 등록
try:
    from .api.forecast_api import forecast_bp
    app.register_blueprint(forecast_bp)
    logger.info("수요 예측 API Blueprint 등록 완료")
except Exception as _fc_bp_exc:
    logger.warning("수요 예측 API Blueprint 등록 실패: %s", _fc_bp_exc)

# 자동화 API Blueprint 등록
try:
    from .api.automation_api import automation_bp
    app.register_blueprint(automation_bp)
    logger.info("자동화 API Blueprint 등록 완료")
except Exception as _auto_bp_exc:
    logger.warning("자동화 API Blueprint 등록 실패: %s", _auto_bp_exc)

# 결제/정산 API Blueprint 등록
try:
    from .api.payments_api import payments_bp
    app.register_blueprint(payments_bp)
    logger.info("결제/정산 API Blueprint 등록 완료")
except Exception as _pay_bp_exc:
    logger.warning("결제/정산 API Blueprint 등록 실패: %s", _pay_bp_exc)

# 모니터링 API Blueprint 등록
try:
    from .api.monitoring_api import monitoring_bp
    app.register_blueprint(monitoring_bp)
    logger.info("모니터링 API Blueprint 등록 완료")
except Exception as _mon_bp_exc:
    logger.warning("모니터링 API Blueprint 등록 실패: %s", _mon_bp_exc)

# Auth API Blueprint 등록
try:
    from .api.auth_api import auth_api_bp
    app.register_blueprint(auth_api_bp)
    logger.info("Auth API Blueprint 등록 완료")
except Exception as _auth_api_exc:
    logger.warning("Auth API Blueprint 등록 실패: %s", _auth_api_exc)

# 관리자 패널 Blueprint 등록 (Phase 25)
try:
    from .dashboard.admin_views import admin_panel_bp
    app.register_blueprint(admin_panel_bp)
    logger.info("관리자 패널 Blueprint 등록 완료")
except Exception as _admin_bp_exc:
    logger.warning("관리자 패널 Blueprint 등록 실패: %s", _admin_bp_exc)

# 배송 추적 API Blueprint 등록 (Phase 27)
try:
    from .api.shipping_api import shipping_api
    app.register_blueprint(shipping_api)
    logger.info("배송 추적 API Blueprint 등록 완료")
except Exception as _ship_api_exc:
    logger.warning("배송 추적 API Blueprint 등록 실패: %s", _ship_api_exc)

# CS API Blueprint 등록 (Phase 28)
try:
    from .api.cs_api import cs_api
    app.register_blueprint(cs_api)
    logger.info("CS API Blueprint 등록 완료")
except Exception as _cs_api_exc:
    logger.warning("CS API Blueprint 등록 실패: %s", _cs_api_exc)

# 분석 API Blueprint 등록 (Phase 29)
try:
    from .api.analytics_api import analytics_api
    app.register_blueprint(analytics_api)
    logger.info("분석 API Blueprint 등록 완료")
except Exception as _analytics_api_exc:
    logger.warning("분석 API Blueprint 등록 실패: %s", _analytics_api_exc)

# 재고 동기화 API Blueprint 등록
try:
    from .api.inventory_sync_api import inventory_sync_bp
    app.register_blueprint(inventory_sync_bp)
    logger.info("재고 동기화 API Blueprint 등록 완료")
except Exception as _inv_sync_bp_exc:
    logger.warning("재고 동기화 API Blueprint 등록 실패: %s", _inv_sync_bp_exc)

# 번역 관리 API Blueprint 등록
try:
    from .api.translation_api import translation_bp
    app.register_blueprint(translation_bp)
    logger.info("번역 관리 API Blueprint 등록 완료")
except Exception as _trans_bp_exc:
    logger.warning("번역 관리 API Blueprint 등록 실패: %s", _trans_bp_exc)

# 가격 엔진 API Blueprint 등록
try:
    from .api.pricing_api import pricing_bp
    app.register_blueprint(pricing_bp)
    logger.info("가격 엔진 API Blueprint 등록 완료")
except Exception as _pricing_bp_exc:
    logger.warning("가격 엔진 API Blueprint 등록 실패: %s", _pricing_bp_exc)

# 공급자 관리 API Blueprint 등록
try:
    from .api.suppliers_api import suppliers_bp
    app.register_blueprint(suppliers_bp)
    logger.info("공급자 API Blueprint 등록 완료")
except Exception as _sup_bp_exc:
    logger.warning("공급자 API Blueprint 등록 실패: %s", _sup_bp_exc)

# 알림 관리 API Blueprint 등록
try:
    from .api.notifications_api import notifications_bp
    app.register_blueprint(notifications_bp)
    logger.info("알림 관리 API Blueprint 등록 완료")
except Exception as _notif_bp_exc:
    logger.warning("알림 관리 API Blueprint 등록 실패: %s", _notif_bp_exc)

# 반품/교환 API Blueprint 등록 (Phase 37)
try:
    from .api.returns_api import returns_bp
    app.register_blueprint(returns_bp)
    logger.info("반품/교환 API Blueprint 등록 완료")
except Exception as _ret_bp_exc:
    logger.warning("반품/교환 API Blueprint 등록 실패: %s", _ret_bp_exc)

# 쿠폰 API Blueprint 등록 (Phase 38)
try:
    from .api.coupons_api import coupons_bp
    app.register_blueprint(coupons_bp)
    logger.info("쿠폰 API Blueprint 등록 완료")
except Exception as _coup_bp_exc:
    logger.warning("쿠폰 API Blueprint 등록 실패: %s", _coup_bp_exc)

# 카테고리 API Blueprint 등록 (Phase 39)
try:
    from .api.categories_api import categories_bp
    app.register_blueprint(categories_bp)
    logger.info("카테고리 API Blueprint 등록 완료")
except Exception as _cat_bp_exc:
    logger.warning("카테고리 API Blueprint 등록 실패: %s", _cat_bp_exc)

# 스케줄러 API Blueprint 등록 (Phase 40)
try:
    from .api.scheduler_api import scheduler_bp
    app.register_blueprint(scheduler_bp)
    logger.info("스케줄러 API Blueprint 등록 완료")
except Exception as _sched_bp_exc:
    logger.warning("스케줄러 API Blueprint 등록 실패: %s", _sched_bp_exc)

# 감사 로그 API Blueprint 등록 (Phase 41)
try:
    from .api.audit_api import audit_bp
    app.register_blueprint(audit_bp)
    logger.info("감사 로그 API Blueprint 등록 완료")
except Exception as _audit_bp_exc:
    logger.warning("감사 로그 API Blueprint 등록 실패: %s", _audit_bp_exc)

# 위시리스트 API Blueprint 등록 (Phase 43)
try:
    from .api.wishlist_api import wishlist_bp
    app.register_blueprint(wishlist_bp)
    logger.info("위시리스트 API Blueprint 등록 완료")
except Exception as _wishlist_bp_exc:
    logger.warning("위시리스트 API Blueprint 등록 실패: %s", _wishlist_bp_exc)

# 번들 API Blueprint 등록 (Phase 44)
try:
    from .api.bundles_api import bundles_bp
    app.register_blueprint(bundles_bp)
    logger.info("번들 API Blueprint 등록 완료")
except Exception as _bundles_bp_exc:
    logger.warning("번들 API Blueprint 등록 실패: %s", _bundles_bp_exc)

# 멀티통화 API Blueprint 등록 (Phase 45)
try:
    from .api.multicurrency_api import multicurrency_bp
    app.register_blueprint(multicurrency_bp)
    logger.info("멀티통화 API Blueprint 등록 완료")
except Exception as _mc_bp_exc:
    logger.warning("멀티통화 API Blueprint 등록 실패: %s", _mc_bp_exc)

# 결제 게이트웨이 API Blueprint 등록 (Phase 45)
try:
    from .api.payment_api import payment_bp
    app.register_blueprint(payment_bp)
    logger.info("결제 게이트웨이 API Blueprint 등록 완료")
except Exception as _pay_bp_exc:
    logger.warning("결제 게이트웨이 API Blueprint 등록 실패: %s", _pay_bp_exc)

# 이미지 관리 API Blueprint 등록 (Phase 46)
try:
    from .api.images_api import images_bp
    app.register_blueprint(images_bp)
    logger.info("이미지 관리 API Blueprint 등록 완료")
except Exception as _img_bp_exc:
    logger.warning("이미지 관리 API Blueprint 등록 실패: %s", _img_bp_exc)

# 사용자 프로필 API Blueprint 등록 (Phase 47)
try:
    from .api.users_api import users_bp
    app.register_blueprint(users_bp)
    logger.info("사용자 프로필 API Blueprint 등록 완료")
except Exception as _users_bp_exc:
    logger.warning("사용자 프로필 API Blueprint 등록 실패: %s", _users_bp_exc)

# 검색 엔진 API Blueprint 등록 (Phase 48)
try:
    from .api.search_api import search_bp
    app.register_blueprint(search_bp)
    logger.info("검색 엔진 API Blueprint 등록 완료")
except Exception as _search_bp_exc:
    logger.warning("검색 엔진 API Blueprint 등록 실패: %s", _search_bp_exc)

# 멀티테넌시 API Blueprint 등록 (Phase 49)
try:
    from .api.tenancy_api import tenancy_bp
    app.register_blueprint(tenancy_bp)
    logger.info("멀티테넌시 API Blueprint 등록 완료")
except Exception as _tenancy_bp_exc:
    logger.warning("멀티테넌시 API Blueprint 등록 실패: %s", _tenancy_bp_exc)

# A/B 테스트 API Blueprint 등록 (Phase 50)
try:
    from .api.experiments_api import experiments_bp
    app.register_blueprint(experiments_bp)
    logger.info("A/B 테스트 API Blueprint 등록 완료")
except Exception as _experiments_bp_exc:
    logger.warning("A/B 테스트 API Blueprint 등록 실패: %s", _experiments_bp_exc)

# 웹훅 관리 API Blueprint 등록 (Phase 51)
try:
    from .api.webhooks_mgr_api import webhooks_mgr_bp
    app.register_blueprint(webhooks_mgr_bp)
    logger.info("웹훅 관리 API Blueprint 등록 완료")
except Exception as _webhooks_mgr_bp_exc:
    logger.warning("웹훅 관리 API Blueprint 등록 실패: %s", _webhooks_mgr_bp_exc)

# API 문서 Blueprint 등록 (Phase 52)
try:
    from .api.api_docs_api import api_docs_bp
    app.register_blueprint(api_docs_bp)
    logger.info("API 문서 Blueprint 등록 완료")
except Exception as _api_docs_bp_exc:
    logger.warning("API 문서 Blueprint 등록 실패: %s", _api_docs_bp_exc)

# 분산 추적 API Blueprint 등록 (Phase 53)
try:
    from .api.traces_api import traces_bp
    app.register_blueprint(traces_bp)
    logger.info("분산 추적 API Blueprint 등록 완료")
except Exception as _traces_bp_exc:
    logger.warning("분산 추적 API Blueprint 등록 실패: %s", _traces_bp_exc)

# 벤치마크 API Blueprint 등록 (Phase 54)
try:
    from .api.benchmark_api import benchmark_bp
    app.register_blueprint(benchmark_bp)
    logger.info("벤치마크 API Blueprint 등록 완료")
except Exception as _benchmark_bp_exc:
    logger.warning("벤치마크 API Blueprint 등록 실패: %s", _benchmark_bp_exc)

# 파일 스토리지 API Blueprint 등록 (Phase 55)
try:
    from .api.storage_api import storage_bp
    app.register_blueprint(storage_bp)
    logger.info("파일 스토리지 API Blueprint 등록 완료")
except Exception as _storage_bp_exc:
    logger.warning("파일 스토리지 API Blueprint 등록 실패: %s", _storage_bp_exc)

# 이메일 서비스 API Blueprint 등록 (Phase 56)
try:
    from .api.email_api import email_bp
    app.register_blueprint(email_bp)
    logger.info("이메일 서비스 API Blueprint 등록 완료")
except Exception as _email_bp_exc:
    logger.warning("이메일 서비스 API Blueprint 등록 실패: %s", _email_bp_exc)

# 검색 엔진 고급 API Blueprint 등록 (Phase 57)
try:
    from .api.search_engine_api import search_engine_bp
    app.register_blueprint(search_engine_bp)
    logger.info("검색 엔진 고급 API Blueprint 등록 완료")
except Exception as _search_engine_bp_exc:
    logger.warning("검색 엔진 고급 API Blueprint 등록 실패: %s", _search_engine_bp_exc)

# 작업 파이프라인 API Blueprint 등록 (Phase 58)
try:
    from .api.pipeline_api import pipeline_bp
    app.register_blueprint(pipeline_bp)
    logger.info("작업 파이프라인 API Blueprint 등록 완료")
except Exception as _pipeline_bp_exc:
    logger.warning("작업 파이프라인 API Blueprint 등록 실패: %s", _pipeline_bp_exc)

# 피쳐 플래그 API Blueprint 등록 (Phase 59)
try:
    from .api.flags_api import flags_bp
    app.register_blueprint(flags_bp)
    logger.info("피쳐 플래그 API Blueprint 등록 완료")
except Exception as _flags_bp_exc:
    logger.warning("피쳐 플래그 API Blueprint 등록 실패: %s", _flags_bp_exc)

# 외부 연동 허브 API Blueprint 등록 (Phase 60)
try:
    from .api.integrations_api import integrations_bp
    app.register_blueprint(integrations_bp)
    logger.info("외부 연동 허브 API Blueprint 등록 완료")
except Exception as _integrations_bp_exc:
    logger.warning("외부 연동 허브 API Blueprint 등록 실패: %s", _integrations_bp_exc)

# 백업/복원 API Blueprint 등록 (Phase 61)
try:
    from .api.backup_api import backup_bp
    app.register_blueprint(backup_bp)
    logger.info("백업/복원 API Blueprint 등록 완료")
except Exception as _backup_bp_exc:
    logger.warning("백업/복원 API Blueprint 등록 실패: %s", _backup_bp_exc)

# 레이트 리미팅 API Blueprint 등록 (Phase 62)
try:
    from .api.rate_limits_api import rate_limits_bp
    app.register_blueprint(rate_limits_bp)
    logger.info("레이트 리미팅 API Blueprint 등록 완료")
except Exception as _rate_limits_bp_exc:
    logger.warning("레이트 리미팅 API Blueprint 등록 실패: %s", _rate_limits_bp_exc)

# CMS API Blueprint 등록 (Phase 63)
try:
    from .api.cms_api import cms_bp
    app.register_blueprint(cms_bp)
    logger.info("CMS API Blueprint 등록 완료")
except Exception as _cms_bp_exc:
    logger.warning("CMS API Blueprint 등록 실패: %s", _cms_bp_exc)

# 이벤트 소싱 API Blueprint 등록 (Phase 64)
try:
    from .api.events_api import events_bp
    app.register_blueprint(events_bp)
    logger.info("이벤트 소싱 API Blueprint 등록 완료")
except Exception as _events_bp_exc:
    logger.warning("이벤트 소싱 API Blueprint 등록 실패: %s", _events_bp_exc)

# 캐시 계층 API Blueprint 등록 (Phase 65)
try:
    from .api.cache_api import cache_bp
    app.register_blueprint(cache_bp)
    logger.info("캐시 계층 API Blueprint 등록 완료")
except Exception as _cache_bp_exc:
    logger.warning("캐시 계층 API Blueprint 등록 실패: %s", _cache_bp_exc)

# 워크플로 엔진 API Blueprint 등록 (Phase 66)
try:
    from .api.workflows_api import workflows_bp
    app.register_blueprint(workflows_bp)
    logger.info("워크플로 엔진 API Blueprint 등록 완료")
except Exception as _workflows_bp_exc:
    logger.warning("워크플로 엔진 API Blueprint 등록 실패: %s", _workflows_bp_exc)

# 실시간 대시보드 API Blueprint 등록 (Phase 67)
try:
    from .api.realtime_api import realtime_bp
    app.register_blueprint(realtime_bp)
    logger.info("실시간 대시보드 API Blueprint 등록 완료")
except Exception as _realtime_bp_exc:
    logger.warning("실시간 대시보드 API Blueprint 등록 실패: %s", _realtime_bp_exc)

# 데이터 교환 API Blueprint 등록 (Phase 68)
try:
    from .api.data_exchange_api import data_exchange_bp
    app.register_blueprint(data_exchange_bp)
    logger.info("데이터 교환 API Blueprint 등록 완료")
except Exception as _data_exchange_bp_exc:
    logger.warning("데이터 교환 API Blueprint 등록 실패: %s", _data_exchange_bp_exc)

# 규칙 엔진 API Blueprint 등록 (Phase 69)
try:
    from .api.rules_api import rules_bp
    app.register_blueprint(rules_bp)
    logger.info("규칙 엔진 API Blueprint 등록 완료")
except Exception as _rules_bp_exc:
    logger.warning("규칙 엔진 API Blueprint 등록 실패: %s", _rules_bp_exc)

# KPI 대시보드 API Blueprint 등록 (Phase 70)
try:
    from .api.kpi_api import kpi_bp
    app.register_blueprint(kpi_bp)
    logger.info("KPI 대시보드 API Blueprint 등록 완료")
except Exception as _kpi_bp_exc:
    logger.warning("KPI 대시보드 API Blueprint 등록 실패: %s", _kpi_bp_exc)

# 마켓플레이스 동기화 API Blueprint 등록 (Phase 71)
try:
    from .api.marketplace_sync_api import marketplace_sync_bp
    app.register_blueprint(marketplace_sync_bp)
    logger.info("마켓플레이스 동기화 API Blueprint 등록 완료")
except Exception as _marketplace_sync_bp_exc:
    logger.warning("마켓플레이스 동기화 API Blueprint 등록 실패: %s", _marketplace_sync_bp_exc)

# 보안 강화 API Blueprint 등록 (Phase 72)
try:
    from .api.security_api import security_bp
    app.register_blueprint(security_bp)
    logger.info("보안 강화 API Blueprint 등록 완료")
except Exception as _security_bp_exc:
    logger.warning("보안 강화 API Blueprint 등록 실패: %s", _security_bp_exc)

# 고객 세그먼트 API Blueprint 등록 (Phase 73)
try:
    from .api.segmentation_api import segmentation_bp
    app.register_blueprint(segmentation_bp)
    logger.info("고객 세그먼트 API Blueprint 등록 완료")
except Exception as _seg_bp_exc:
    logger.warning("고객 세그먼트 API Blueprint 등록 실패: %s", _seg_bp_exc)

# 동적 폼 빌더 API Blueprint 등록 (Phase 74)
try:
    from .api.form_builder_api import form_builder_bp
    app.register_blueprint(form_builder_bp)
    logger.info("동적 폼 빌더 API Blueprint 등록 완료")
except Exception as _form_bp_exc:
    logger.warning("동적 폼 빌더 API Blueprint 등록 실패: %s", _form_bp_exc)

# 워크플로 엔진 고도화 API Blueprint 등록 (Phase 75)
try:
    from .api.workflow_engine_api import workflow_engine_bp
    app.register_blueprint(workflow_engine_bp)
    logger.info("워크플로 엔진 고도화 API Blueprint 등록 완료")
except Exception as _wf_engine_bp_exc:
    logger.warning("워크플로 엔진 고도화 API Blueprint 등록 실패: %s", _wf_engine_bp_exc)

# 파일 스토리지 추상화 API Blueprint 등록 (Phase 76)
try:
    from .api.file_storage_api import file_storage_bp
    app.register_blueprint(file_storage_bp)
    logger.info("파일 스토리지 추상화 API Blueprint 등록 완료")
except Exception as _fs_bp_exc:
    logger.warning("파일 스토리지 추상화 API Blueprint 등록 실패: %s", _fs_bp_exc)

# 이벤트 소싱 고도화 API Blueprint 등록 (Phase 77)
try:
    from .api.event_sourcing_api import event_sourcing_bp
    app.register_blueprint(event_sourcing_bp)
    logger.info("이벤트 소싱 고도화 API Blueprint 등록 완료")
except Exception as _es_bp_exc:
    logger.warning("이벤트 소싱 고도화 API Blueprint 등록 실패: %s", _es_bp_exc)

# 피처 플래그 고도화 API Blueprint 등록 (Phase 78)
try:
    from .api.feature_flags_api import feature_flags_bp
    app.register_blueprint(feature_flags_bp)
    logger.info("피처 플래그 고도화 API Blueprint 등록 완료")
except Exception as _ff_bp_exc:
    logger.warning("피처 플래그 고도화 API Blueprint 등록 실패: %s", _ff_bp_exc)

# 리뷰 분석 API Blueprint 등록 (Phase 79)
try:
    from .api.review_analytics_api import review_analytics_bp
    app.register_blueprint(review_analytics_bp)
    logger.info("리뷰 분석 API Blueprint 등록 완료")
except Exception as _review_analytics_bp_exc:
    logger.warning("리뷰 분석 API Blueprint 등록 실패: %s", _review_analytics_bp_exc)

# 배송비 계산기 API Blueprint 등록 (Phase 80)
try:
    from .api.shipping_calculator_api import shipping_calculator_bp
    app.register_blueprint(shipping_calculator_bp)
    logger.info("배송비 계산기 API Blueprint 등록 완료")
except Exception as _shipping_calc_bp_exc:
    logger.warning("배송비 계산기 API Blueprint 등록 실패: %s", _shipping_calc_bp_exc)

# 알림 템플릿 엔진 API Blueprint 등록 (Phase 81)
try:
    from .api.notification_templates_api import notification_templates_bp
    app.register_blueprint(notification_templates_bp)
    logger.info("알림 템플릿 엔진 API Blueprint 등록 완료")
except Exception as _notif_tmpl_bp_exc:
    logger.warning("알림 템플릿 엔진 API Blueprint 등록 실패: %s", _notif_tmpl_bp_exc)

# 결제 복구 API Blueprint 등록 (Phase 82)
try:
    from .api.payment_recovery_api import payment_recovery_bp
    app.register_blueprint(payment_recovery_bp)
    logger.info("결제 복구 API Blueprint 등록 완료")
except Exception as _payment_recovery_bp_exc:
    logger.warning("결제 복구 API Blueprint 등록 실패: %s", _payment_recovery_bp_exc)

# 상품 추천 API Blueprint 등록 (Phase 83)
try:
    from .api.recommendation_api import recommendation_bp
    app.register_blueprint(recommendation_bp)
    logger.info("상품 추천 API Blueprint 등록 완료")
except Exception as _recommendation_bp_exc:
    logger.warning("상품 추천 API Blueprint 등록 실패: %s", _recommendation_bp_exc)

# 주문 분할/병합 API Blueprint 등록 (Phase 84)
try:
    from .api.order_management_api import order_management_bp
    app.register_blueprint(order_management_bp)
    logger.info("주문 분할/병합 API Blueprint 등록 완료")
except Exception as _order_mgmt_bp_exc:
    logger.warning("주문 분할/병합 API Blueprint 등록 실패: %s", _order_mgmt_bp_exc)

# 재고 입출고 이력 API Blueprint 등록 (Phase 85)
try:
    from .api.inventory_transactions_api import inventory_transactions_bp
    app.register_blueprint(inventory_transactions_bp)
    logger.info("재고 입출고 이력 API Blueprint 등록 완료")
except Exception as _inv_tx_bp_exc:
    logger.warning("재고 입출고 이력 API Blueprint 등록 실패: %s", _inv_tx_bp_exc)

# 고객 세그멘테이션 API Blueprint 등록 (Phase 86)
try:
    from .api.customer_segmentation_api import customer_segmentation_bp
    app.register_blueprint(customer_segmentation_bp)
    logger.info("고객 세그멘테이션 API Blueprint 등록 완료")
except Exception as _cust_seg_bp_exc:
    logger.warning("고객 세그멘테이션 API Blueprint 등록 실패: %s", _cust_seg_bp_exc)

# 상품 비교 API Blueprint 등록 (Phase 87)
try:
    from .api.product_comparison_api import product_comparison_bp
    app.register_blueprint(product_comparison_bp)
    logger.info("상품 비교 API Blueprint 등록 완료")
except Exception as _prod_cmp_bp_exc:
    logger.warning("상품 비교 API Blueprint 등록 실패: %s", _prod_cmp_bp_exc)

# 이메일 마케팅 API Blueprint 등록 (Phase 88)
try:
    from .api.email_marketing_api import email_marketing_bp
    app.register_blueprint(email_marketing_bp)
    logger.info("이메일 마케팅 API Blueprint 등록 완료")
except Exception as _email_mkt_bp_exc:
    logger.warning("이메일 마케팅 API Blueprint 등록 실패: %s", _email_mkt_bp_exc)

# 창고 관리 API Blueprint 등록 (Phase 89)
try:
    from .api.warehouse_api import warehouse_bp
    app.register_blueprint(warehouse_bp)
    logger.info("창고 관리 API Blueprint 등록 완료")
except Exception as _warehouse_bp_exc:
    logger.warning("창고 관리 API Blueprint 등록 실패: %s", _warehouse_bp_exc)

# 세금 계산 엔진 API Blueprint 등록 (Phase 90)
try:
    from .api.tax_engine_api import tax_engine_bp
    app.register_blueprint(tax_engine_bp)
    logger.info("세금 계산 엔진 API Blueprint 등록 완료")
except Exception as _tax_bp_exc:
    logger.warning("세금 계산 엔진 API Blueprint 등록 실패: %s", _tax_bp_exc)

# 분쟁 관리 API Blueprint 등록 (Phase 91)
try:
    from .api.disputes_api import disputes_bp
    app.register_blueprint(disputes_bp)
    logger.info("분쟁 관리 API Blueprint 등록 완료")
except Exception as _disputes_bp_exc:
    logger.warning("분쟁 관리 API Blueprint 등록 실패: %s", _disputes_bp_exc)

# 포인트 API Blueprint 등록 (Phase 92)
try:
    from .api.points_api import points_bp
    app.register_blueprint(points_bp)
    logger.info("포인트 API Blueprint 등록 완료")
except Exception as _points_bp_exc:
    logger.warning("포인트 API Blueprint 등록 실패: %s", _points_bp_exc)

# 구독 관리 API Blueprint 등록 (Phase 92)
try:
    from .api.subscriptions_api import subscriptions_bp
    app.register_blueprint(subscriptions_bp)
    logger.info("구독 관리 API Blueprint 등록 완료")
except Exception as _subscriptions_bp_exc:
    logger.warning("구독 관리 API Blueprint 등록 실패: %s", _subscriptions_bp_exc)

# 글로벌 커머스 API Blueprint 등록 (Phase 93)
try:
    from .api.global_commerce_api import global_commerce_bp
    app.register_blueprint(global_commerce_bp)
    logger.info("글로벌 커머스 API Blueprint 등록 완료")
except Exception as _global_commerce_bp_exc:
    logger.warning("글로벌 커머스 API Blueprint 등록 실패: %s", _global_commerce_bp_exc)

# AI 추천 API Blueprint 등록 (Phase 94)
try:
    from .api.ai_recommendation_api import ai_recommendation_bp
    app.register_blueprint(ai_recommendation_bp)
    logger.info("AI 추천 API Blueprint 등록 완료")
except Exception as _ai_rec_bp_exc:
    logger.warning("AI 추천 API Blueprint 등록 실패: %s", _ai_rec_bp_exc)

# 모바일 API Blueprint 등록 (Phase 95)
try:
    from .api.mobile_api_routes import mobile_api_bp
    app.register_blueprint(mobile_api_bp)
    logger.info("모바일 API Blueprint 등록 완료")
except Exception as _mobile_bp_exc:
    logger.warning("모바일 API Blueprint 등록 실패: %s", _mobile_bp_exc)

# 자동 구매 API Blueprint 등록 (Phase 96)
try:
    from .api.auto_purchase_api import auto_purchase_bp
    app.register_blueprint(auto_purchase_bp)
    logger.info("자동 구매 API Blueprint 등록 완료")
except Exception as _auto_purchase_bp_exc:
    logger.warning("자동 구매 API Blueprint 등록 실패: %s", _auto_purchase_bp_exc)

# 물류 최적화 API Blueprint 등록 (Phase 99)
try:
    from .api.logistics_api import logistics_bp
    app.register_blueprint(logistics_bp)
    logger.info("물류 최적화 API Blueprint 등록 완료")
except Exception as _logistics_bp_exc:
    logger.warning("물류 최적화 API Blueprint 등록 실패: %s", _logistics_bp_exc)

# 배송대행지 API Blueprint 등록 (Phase 102)
try:
    from .api.forwarding_api import forwarding_bp
    app.register_blueprint(forwarding_bp)
    logger.info("배송대행지 API Blueprint 등록 완료")
except Exception as _forwarding_bp_exc:
    logger.warning("배송대행지 API Blueprint 등록 실패: %s", _forwarding_bp_exc)

# 풀필먼트 API Blueprint 등록
try:
    from .api.fulfillment_api import fulfillment_bp
    app.register_blueprint(fulfillment_bp)
    logger.info("풀필먼트 API Blueprint 등록 완료")
except Exception as _fulfillment_bp_exc:
    logger.warning("풀필먼트 API Blueprint 등록 실패: %s", _fulfillment_bp_exc)

# 중국 마켓플레이스 API Blueprint 등록 (Phase 104)
try:
    from .api.china_marketplace_api import china_marketplace_bp
    app.register_blueprint(china_marketplace_bp)
    logger.info("중국 마켓플레이스 API Blueprint 등록 완료")
except Exception as _china_marketplace_bp_exc:
    logger.warning("중국 마켓플레이스 API Blueprint 등록 실패: %s", _china_marketplace_bp_exc)

# 예외 처리 API Blueprint 등록 (Phase 105)
try:
    from .api.exception_handler_api import exception_handler_bp
    app.register_blueprint(exception_handler_bp)
    logger.info("예외 처리 API Blueprint 등록 완료")
except Exception as _exception_handler_bp_exc:
    logger.warning("예외 처리 API Blueprint 등록 실패: %s", _exception_handler_bp_exc)

# 자율 운영 대시보드 API Blueprint 등록 (Phase 106)
try:
    from .api.autonomous_ops_api import autonomous_ops_bp
    app.register_blueprint(autonomous_ops_bp)
    logger.info("자율 운영 대시보드 API Blueprint 등록 완료")
except Exception as _autonomous_ops_bp_exc:
    logger.warning("자율 운영 대시보드 API Blueprint 등록 실패: %s", _autonomous_ops_bp_exc)

# 실시간 채팅 고객 지원 API Blueprint 등록 (Phase 107)
try:
    from .api.live_chat_api import live_chat_bp
    app.register_blueprint(live_chat_bp)
    logger.info("실시간 채팅 API Blueprint 등록 완료")
except Exception as _live_chat_bp_exc:
    logger.warning("실시간 채팅 API Blueprint 등록 실패: %s", _live_chat_bp_exc)

# 소싱처 실시간 모니터링 API Blueprint 등록 (Phase 108)
try:
    from .api.source_monitor_api import source_monitor_bp
    app.register_blueprint(source_monitor_bp)
    logger.info("소싱처 모니터링 API Blueprint 등록 완료")
except Exception as _source_monitor_bp_exc:
    logger.warning("소싱처 모니터링 API Blueprint 등록 실패: %s", _source_monitor_bp_exc)

# 경쟁사 가격 모니터링 API Blueprint 등록 (Phase 111)
try:
    from .api.competitor_pricing_api import competitor_pricing_bp
    app.register_blueprint(competitor_pricing_bp)
    logger.info("경쟁사 가격 모니터링 API Blueprint 등록 완료")
except Exception as _competitor_pricing_bp_exc:
    logger.warning("경쟁사 가격 모니터링 API Blueprint 등록 실패: %s", _competitor_pricing_bp_exc)

# 주문 매칭 API Blueprint 등록 (Phase 112)
try:
    from .api.order_matching_api import order_matching_bp
    app.register_blueprint(order_matching_bp)
    logger.info("주문 매칭 API Blueprint 등록 완료")
except Exception as _order_matching_bp_exc:
    logger.warning("주문 매칭 API Blueprint 등록 실패: %s", _order_matching_bp_exc)

# 가상 재고 관리 API Blueprint 등록 (Phase 113)
try:
    from .api.virtual_inventory_api import virtual_inventory_bp
    app.register_blueprint(virtual_inventory_bp)
    logger.info("가상 재고 API Blueprint 등록 완료")
except Exception as _virtual_inventory_bp_exc:
    logger.warning("가상 재고 API Blueprint 등록 실패: %s", _virtual_inventory_bp_exc)

# 셀러 성과 리포트 API Blueprint 등록 (Phase 114)
try:
    from .api.seller_report_api import seller_report_bp
    app.register_blueprint(seller_report_bp)
    logger.info("셀러 성과 리포트 API Blueprint 등록 완료")
except Exception as _seller_report_bp_exc:
    logger.warning("셀러 성과 리포트 API Blueprint 등록 실패: %s", _seller_report_bp_exc)

# 소싱 발굴 API Blueprint 등록 (Phase 115)
try:
    from .api.sourcing_discovery_api import sourcing_discovery_bp
    app.register_blueprint(sourcing_discovery_bp)
    logger.info("소싱 발굴 API Blueprint 등록 완료")
except Exception as _sourcing_discovery_bp_exc:
    logger.warning("소싱 발굴 API Blueprint 등록 실패: %s", _sourcing_discovery_bp_exc)

# 보안 강화 API Blueprint 등록 (Phase 116)
try:
    from .api.security_advanced_api import security_advanced_bp
    app.register_blueprint(security_advanced_bp)
    logger.info("보안 강화 API Blueprint 등록 완료")
except Exception as _security_advanced_bp_exc:
    logger.warning("보안 강화 API Blueprint 등록 실패: %s", _security_advanced_bp_exc)

# 셀러 콘솔 Blueprint 등록 (Phase 122)
try:
    from .seller_console.views import bp as seller_bp
    app.register_blueprint(seller_bp)
    logger.info("셀러 콘솔 Blueprint 등록 완료 (/seller/)")
    # 공개 마진 계산 API 등록 (Phase 125)
    from .seller_console.views import _register_api_routes as _register_seller_api
    _register_seller_api(app)
    logger.info("공개 마진 계산 API 등록 완료 (/api/v1/pricing/calculate)")
except Exception as _seller_bp_exc:
    logger.warning("셀러 콘솔 Blueprint 등록 실패: %s", _seller_bp_exc)

try:
    from .cs_bot.views import bp as cs_bot_bp
    app.register_blueprint(cs_bot_bp)
    logger.info("CS Bot admin Blueprint 등록 완료 (/admin/cs/)")
except Exception as _cs_bot_bp_exc:
    logger.warning("CS Bot admin Blueprint 등록 실패: %s", _cs_bot_bp_exc)

try:
    from .cs_bot.inbound_telegram import bp as cs_telegram_inbound_bp
    app.register_blueprint(cs_telegram_inbound_bp)
    logger.info("CS Telegram inbound Blueprint 등록 완료 (/webhooks/telegram/cs)")
except Exception as _cs_tg_bp_exc:
    logger.warning("CS Telegram inbound Blueprint 등록 실패: %s", _cs_tg_bp_exc)

try:
    # M1-3: 오너가 봇에 던진 상품 URL 수집. CS 웹훅과 **별도 경로**(대상도 쓰기 권한도 다르다).
    from .api.telegram_collect import bp as telegram_collect_bp
    app.register_blueprint(telegram_collect_bp)
    logger.info("텔레그램 수집 Blueprint 등록 완료 (/webhooks/telegram/collect)")
except Exception as _tg_collect_bp_exc:
    logger.warning("텔레그램 수집 Blueprint 등록 실패: %s", _tg_collect_bp_exc)

# Phase 133: 인증 시스템 Blueprint 등록 (카카오/구글/네이버 로그인)
# SECRET_KEY 설정 — 인증 세션 필수
if not app.secret_key:
    _sk = os.getenv("SECRET_KEY")
    if _sk:
        app.secret_key = _sk
    else:
        # SECRET_KEY 미설정 — 로그인 직후 튕김의 주원인은 '세션 서명 키가 바뀜'(워커마다/재시작마다
        # 다른 임시 키). 아래 우선순위로 '한 번 정해진 키를 모두가, 재시작 뒤에도' 쓰게 한다:
        #   1) Google Sheets app_config(있으면 영속 — 재배포/재시작에도 동일, 오너 추가설정 불필요)
        #   2) 컨테이너 공유 파일(/tmp) — 워커 간 공유(재시작 시엔 회전)
        # 영구 100% 고정은 SECRET_KEY env가 최선.
        import secrets as _sec_mod
        _dev_key = None

        _sheet_id = os.getenv("GOOGLE_SHEET_ID")
        if _sheet_id:
            try:
                from src.utils.sheets import open_sheet
                _ws = open_sheet(_sheet_id, "app_config")
                try:
                    if not _ws.row_values(1):
                        _ws.insert_row(["key", "value"], index=1)
                except Exception:
                    pass
                for _r in _ws.get_all_records():
                    if str(_r.get("key", "")) == "session_secret" and str(_r.get("value", "")).strip():
                        _dev_key = str(_r.get("value")).strip()
                        break
                if not _dev_key:
                    _dev_key = _sec_mod.token_hex(32)
                    _ws.append_row(["session_secret", _dev_key])
                    logger.info("세션 서명 키를 Sheets(app_config)에 영속 생성 — 재시작에도 세션 유지")
            except Exception as _exc:
                logger.warning("Sheets 세션키 영속 실패(파일 폴백): %s", _exc)
                _dev_key = None

        if not _dev_key:
            import tempfile
            _key_file = os.getenv(
                "SESSION_SECRET_FILE",
                os.path.join(tempfile.gettempdir(), "kohgogane_session_secret"),
            )
            try:
                if os.path.exists(_key_file):
                    with open(_key_file, encoding="utf-8") as _f:
                        _dev_key = (_f.read() or "").strip() or None
                if not _dev_key:
                    _dev_key = _sec_mod.token_hex(32)
                    try:
                        _fd = os.open(_key_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                        with os.fdopen(_fd, "w") as _f:
                            _f.write(_dev_key)
                    except FileExistsError:
                        with open(_key_file, encoding="utf-8") as _f:
                            _dev_key = (_f.read() or "").strip() or _dev_key
            except Exception:
                _dev_key = _dev_key or _sec_mod.token_hex(32)
            if not _sheet_id:
                import warnings
                warnings.warn(
                    "SECRET_KEY 환경변수가 설정되지 않았습니다. "
                    "프로덕션에서는 SECRET_KEY(또는 GOOGLE_SHEET_ID)를 설정하세요. "
                    "현재 컨테이너 공유 임시 키 사용 (재배포/재시작 시 세션 만료).",
                    stacklevel=1,
                )
        app.secret_key = _dev_key

# 세션 쿠키 보안 설정
app.config.setdefault("SESSION_COOKIE_SECURE", os.getenv("SESSION_COOKIE_SECURE", "0") == "1")
app.config.setdefault("SESSION_COOKIE_HTTPONLY", True)
app.config.setdefault("SESSION_COOKIE_SAMESITE", "Lax")
# v72 STEP1: 북마클릿 세션 폴백 — 임의 쇼핑몰(크로스사이트)에서 우리 API로 세션 쿠키가 전송되려면
#   SameSite=None; Secure가 필요하다. 프로덕션(HTTPS)에서만 적용(개발/테스트는 Lax 유지 → HTTP 세션 정상).
#   Secure라 HTTPS에서만 전송되고, 세션 인증은 커스텀 헤더 X-KGP를 요구해 단순 폼 CSRF는 차단된다.
if os.getenv("APP_ENV", "").strip().lower() == "production":
    app.config["SESSION_COOKIE_SAMESITE"] = "None"
    app.config["SESSION_COOKIE_SECURE"] = True
# '자동 로그인' 선택 시에만 영구 세션 유지 기간(기본 14일). 미선택 시 브라우저 세션 쿠키
# (브라우저 종료 시 자동 로그아웃 → 공용 PC/개인정보 보호). establish_session()이 제어.
try:
    from datetime import timedelta as _td
    app.config.setdefault(
        "PERMANENT_SESSION_LIFETIME",
        _td(days=int(os.getenv("SESSION_REMEMBER_DAYS", "14"))),
    )
except Exception:
    pass

try:
    from .auth.views import auth_bp
    app.register_blueprint(auth_bp)
    logger.info("인증 시스템 Blueprint 등록 완료 (/auth/)")
except Exception as _auth_bp_exc:
    logger.warning("인증 시스템 Blueprint 등록 실패: %s", _auth_bp_exc)

try:
    # v40-D: 패스키(WebAuthn) 등록·인증
    from .auth.passkey import passkey_bp
    app.register_blueprint(passkey_bp)
    logger.info("패스키(WebAuthn) Blueprint 등록 완료 (/auth/passkey/)")
except Exception as _pk_bp_exc:
    logger.warning("패스키 Blueprint 등록 실패: %s", _pk_bp_exc)


# ---------------------------------------------------------------------------
# v8 속도 — gzip 응답 압축 + 정적 에셋 장기 캐시(전송량·왕복 감소, 체감 속도↑)
# ---------------------------------------------------------------------------
_GZIP_TYPES = ("text/html", "text/css", "application/javascript",
               "application/json", "image/svg+xml", "text/plain",
               "application/manifest+json")
_GZIP_MIN_BYTES = int(os.getenv("GZIP_MIN_BYTES", "600"))


# Z8(오너 2026-10-08 23:3x 워커 교착): 외부 호출 타임아웃 상한(connect 5s·read 15s, 한 곳) ·
#   30초 넘는 요청의 스택 덤프 · 요청 스레드 표시(pg 요청 연결의 주인 — 복사된 컨텍스트 스레드의 풀 누수 차단).
try:
    from src.utils.http_timeouts import install as _install_http_timeouts
    _install_http_timeouts()
    from src.utils.stall_guard import install as _install_stall_guard
    _install_stall_guard(app)
except Exception as _exc:                                  # 계측이 부팅을 막지 않는다
    logger.warning('Z8 가드 설치 실패: %s', _exc)

_NAVER_TREE_BOOT = {"pid": None}


@app.before_request
def _app_plan_gate():
    """앱(웹뷰)에서는 결제를 받지 않는다 — 결제 화면 대신 요금제·사용 한도 화면으로 보낸다. 웹 요청은 그대로."""
    from src.utils.app_shell import APP_PLAN_URL, is_app_request, is_payment_path
    if not is_payment_path(request.path) or not is_app_request(request):
        return None
    if request.method not in ("GET", "HEAD"):
        return jsonify({"ok": False, "error": "앱에서는 결제를 받지 않아요."}), 403
    return redirect(APP_PLAN_URL)


@app.before_request
def _naver_tree_boot():
    """Z8: 네이버 카테고리 트리는 워커(포크 뒤 프로세스)마다 첫 요청 때 **백그라운드로** 받기 시작 — 요청은 안 기다린다."""
    if _NAVER_TREE_BOOT["pid"] == os.getpid():
        return None
    # P0-운영(오너 2026-10-23): 헬스체크(Render 경로 `/health`)는 DB·네트워크를 안 만지는 가벼운 200 — 첫 요청이 헬스체크여도 여기서 안 받는다
    if request.path.startswith(("/health", "/static/", "/favicon")):
        return None
    _NAVER_TREE_BOOT["pid"] = os.getpid()
    try:
        from src.uploaders.naver_categories import boot_refresh
        boot_refresh()
        if not os.getenv("PYTEST_CURRENT_TEST"):
            from src.uploaders.coupang_categories import table as _cp_table   # Y7-E: 쿠팡 경로 표도 백그라운드로
            _cp_table()
    except Exception as _exc:                              # noqa: BLE001 — 부팅 보조가 요청을 막지 않는다
        logger.warning('네이버 카테고리 백그라운드 받기 시작 실패: %s', _exc)
    return None


@app.before_request
def _market_env_isolation_begin():
    """Y15 P0-2(fail-closed): 로그인한 **비공유** 사람의 요청은 처음부터 마켓 환경변수 격리 — 그 사람 저장값만 보인다.
    잡 스레드(copy_context)도 이 겹을 물려받는다. 공유(오너·가족)·비로그인·정적 경로는 영향 0."""
    from flask import g
    from src.seller_console.market_credentials import request_isolation_begin
    g._kgp_env_iso = request_isolation_begin()
    return None


@app.teardown_request
def _market_env_isolation_end(exc):
    from flask import g
    from src.seller_console.market_credentials import request_isolation_end, token_isolation_end
    token_isolation_end()                                        # 개인 토큰 요청이 뷰 안에서 연 겹 — 나중에 열었으니 먼저 닫는다
    request_isolation_end(g.pop("_kgp_env_iso", None))


@app.before_request
def _signup_first_visit():
    """Y15-B: 로그인 안 한 사람의 첫 화면 요청 — referrer·랜딩·utm을 세션에(가입 때 옮긴다)."""
    from src.auth.signup_origin import capture_first_visit
    capture_first_visit()
    return None


@app.teardown_request
def _close_request_db_conn(exc):
    """속도: 요청 범위에서 재사용한 PG 읽기 연결을 요청 종료 시 닫는다(연결 누수 0)."""
    try:
        from src.db.pg import close_request_conn
        close_request_conn(exc)
    except Exception:
        pass


# 화면 방문 카운터(오너 부수 승인) — 로그 기반·PII 0·화면 없음. 확산 순서를 사실로 정하기 위한 씨앗.
try:
    from src.observability.route_hits import install as _install_route_hits
    _install_route_hits(app)
except Exception as _exc:                                  # 계측이 부팅을 막지 않는다
    logger.warning('화면 방문 카운터 비활성: %s', _exc)

# Z10: /api/ 단일 관문 — 키 또는 공유 사용자 세션 없이는 닫는다(실패하면 부팅을 막는다 — 열린 채 뜨지 않게).
from src.api.api_gate import install as _install_api_gate
_install_api_gate(app)


_REQ_PROBE = {"pending": 0, "flushed_at": 0.0, "lock": __import__("threading").Lock()}
_REQ_PROBE_EVERY = int(os.getenv("REQ_PROBE_EVERY", "10") or 10)      # 순찰 62: 100 → 10(2시간 77건엔 샘플 줄 0이었다)
_REQ_PROBE_FLUSH_N = int(os.getenv("REQ_PROBE_FLUSH_N", "10") or 10)
_REQ_PROBE_FLUSH_SEC = float(os.getenv("REQ_PROBE_FLUSH_SEC", "60") or 60)
REQ_PROBE_KEY = "rss:req:count"


def _req_probe_flush(force: bool = False):
    """`(합계, 이번에 올린 수)` — 쌓인 요청 수를 DB 원자 카운터(`rss:req:count`)에 더한다. 안 올렸으면 None.

    순찰 57(오너 2026-10-23 「지금 0줄인 구멍」): 카운터가 프로세스 메모리에만 있어 재시작·배포마다 0부터 — 07:40~13:05에
    100개가 한 번도 안 찼다(13:05 스캔 400개만 4줄). DB 카운터는 재시작·인스턴스를 넘어 이어진다. 요청마다 쓰지 않고
    `REQ_PROBE_FLUSH_N`(10)개 또는 `REQ_PROBE_FLUSH_SEC`(60초)마다 한 번."""
    import time as _t
    with _REQ_PROBE["lock"]:
        due = _REQ_PROBE["pending"] >= _REQ_PROBE_FLUSH_N or \
            (_REQ_PROBE["pending"] and _t.monotonic() - _REQ_PROBE["flushed_at"] >= _REQ_PROBE_FLUSH_SEC)
        if not (due or (force and _REQ_PROBE["pending"])):
            return None
        by, _REQ_PROBE["pending"], _REQ_PROBE["flushed_at"] = _REQ_PROBE["pending"], 0, _t.monotonic()
    from src.db import image_translate_queue_pg as _st
    return _st.state_incr(REQ_PROBE_KEY, by), by


#: 감독 12-09 밤 4: 카운터 올리기·RSS 한 줄(DB 쓰기 둘 · 약 1초)을 **응답 길에서 하지 않는다** — 뒤 스레드로 보낸다. 테스트는 끈다(그 자리에서 쓴다).
_REQ_PROBE_ASYNC = str(os.getenv("REQ_PROBE_ASYNC", "1")).strip().lower() not in ("0", "false", "no", "off")


def _req_probe_spawn(fn) -> None:
    __import__("threading").Thread(target=fn, name="req-probe", daemon=True).start()


def _req_probe_record(endpoint: str, status: int) -> None:
    """쌓인 요청 수를 DB 카운터에 더하고, `REQ_PROBE_EVERY`의 배수를 넘었으면 RSS·스레드 한 줄(`rss:ticks`). 실패해도 조용히."""
    try:
        got = _req_probe_flush()
        if got:
            total, by = got
            if total // _REQ_PROBE_EVERY > (total - by) // _REQ_PROBE_EVERY:      # 이번에 EVERY의 배수를 넘었다
                from src.utils import render_worker as _rw
                if _rw.tick_probe_on():
                    _rw.record_tick("req", n=total, endpoint=endpoint, status=status, **_rw.probe_row())
    except Exception:                                      # noqa: BLE001 — 측정이 일을 막지 않는다
        pass


@app.after_request
def _req_rss_sample(response):
    """Y15 순찰 41(오너 2026-10-23): 요청 `REQ_PROBE_EVERY`개마다(기본 10 — 순찰 62) RSS·스레드 한 줄(`rss:ticks`) — 바닥이 틱 사이 어느 구간에서 오르는지.
    경로는 엔드포인트 이름만(쿼리·값 없음) — 맞는 라우트가 없으면 첫 경로 조각만. 순찰 57: 세는 건 DB 원자 카운터.

    감독 12-09 밤 4: 이 기록이 **열 번째 요청마다 응답을 약 1초 붙잡고 있었다**(운영: `/seller/m` 0.14초가 열 번 간격으로 1.09~1.11초 —
    서버 구간 합은 0.14초 그대로인데 응답 뒤 훅에서 DB 쓰기 둘). 정적 파일 요청도 세므로 화면 하나를 여는 동안에도 걸렸다.
    여기서는 세기만 하고(메모리), DB 쓰기는 뒤 스레드가 한다."""
    try:
        from src.utils import restart_log as _rl
        _rl.touch_request()                                       # 순찰 73: 요청이 끝난 시각(값만) — 「요청 없음」 감시가 본다
    except Exception:                                             # noqa: BLE001
        pass
    try:
        if _REQ_PROBE_EVERY <= 0:
            return response
        import time as _t
        with _REQ_PROBE["lock"]:
            _REQ_PROBE["pending"] += 1
            due = _REQ_PROBE["pending"] >= _REQ_PROBE_FLUSH_N or \
                _t.monotonic() - _REQ_PROBE["flushed_at"] >= _REQ_PROBE_FLUSH_SEC
        if not due:
            return response
        ep = str(request.endpoint or "")[:60] or ("path:/" + (request.path or "/").lstrip("/").split("/")[0][:30])
        st = int(response.status_code or 0)
        if _REQ_PROBE_ASYNC:
            _req_probe_spawn(lambda: _req_probe_record(ep, st))
        else:
            _req_probe_record(ep, st)
    except Exception:                                      # noqa: BLE001 — 측정이 응답을 막지 않는다
        pass
    return response


@app.after_request
def _perf_after_request(response):
    try:
        # 정적 에셋 장기 캐시(쿼리 v=로 버전 구분 → 안전). Flask 기본 no-cache를 덮어쓴다.
        path = request.path or ""
        if "/static/" in path and response.status_code == 200:
            # v40-B 속도: 버전드 에셋(?v=)은 내용 불변 → 1년 immutable(재검증 왕복 0). 비버전드는 1주.
            if request.args.get("v"):
                response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            else:
                response.headers["Cache-Control"] = "public, max-age=604800"
    except Exception:
        pass
    try:
        # gzip — 텍스트류 응답만, 일정 크기 이상, 이미 인코딩 안 됐고 클라이언트가 허용할 때.
        if (response.direct_passthrough
                or response.status_code < 200 or response.status_code >= 300
                or "Content-Encoding" in response.headers):
            return response
        ctype = (response.content_type or "").split(";")[0].strip()
        if ctype not in _GZIP_TYPES:
            return response
        accept = request.headers.get("Accept-Encoding", "")
        if "gzip" not in accept.lower():
            return response
        data = response.get_data()
        if data is None or len(data) < _GZIP_MIN_BYTES:
            return response
        import gzip as _gzip
        compressed = _gzip.compress(data, compresslevel=6)
        if len(compressed) >= len(data):
            return response
        response.set_data(compressed)
        response.headers["Content-Encoding"] = "gzip"
        response.headers["Content-Length"] = str(len(compressed))
        vary = response.headers.get("Vary")
        response.headers["Vary"] = (vary + ", Accept-Encoding") if vary and "Accept-Encoding" not in vary else (vary or "Accept-Encoding")
    except Exception:
        pass
    return response


try:
    from .auth.magic_link import magic_link_bp
    app.register_blueprint(magic_link_bp)
    logger.info("Magic Link Blueprint 등록 완료")
except Exception as _magic_link_bp_exc:
    logger.warning("Magic Link Blueprint 등록 실패: %s", _magic_link_bp_exc)

try:
    from .auth.bootstrap import bootstrap_bp
    app.register_blueprint(bootstrap_bp)
    logger.info("Bootstrap auth Blueprint 등록 완료")
except Exception as _bootstrap_bp_exc:
    logger.warning("Bootstrap auth Blueprint 등록 실패: %s", _bootstrap_bp_exc)

try:
    from .auth.diagnostic_token import bp as diagnostic_token_bp
    app.register_blueprint(diagnostic_token_bp)
    logger.info("Diagnostic token Blueprint 등록 완료")
except Exception as _diagnostic_token_bp_exc:
    logger.warning("Diagnostic token Blueprint 등록 실패: %s", _diagnostic_token_bp_exc)

try:
    from .legal.views import legal_bp
    app.register_blueprint(legal_bp)
    # L1(오너 2026-10-05): 공개 페이지(/pricing · /terms · /privacy · /contact) + 공통 푸터 site_info
    from .public_site.views import bp as _public_bp
    app.register_blueprint(_public_bp)
    logger.info("Legal Blueprint 등록 완료")
except Exception as _legal_bp_exc:
    logger.warning("Legal Blueprint 등록 실패: %s", _legal_bp_exc)

try:
    from .onboarding.views import onboarding_bp

    app.register_blueprint(onboarding_bp)
    logger.info("Onboarding Blueprint 등록 완료")
except Exception as _onboarding_bp_exc:
    logger.warning("Onboarding Blueprint 등록 실패: %s", _onboarding_bp_exc)

# Phase 135: 크롬 확장/북마클릿/벌크 수집 API
try:
    from .api.extension_api import extension_bp
    app.register_blueprint(extension_bp)
    logger.info("Extension API Blueprint 등록 완료 (/api/v1/collect/)")
except Exception as _ext_bp_exc:
    logger.warning("Extension API Blueprint 등록 실패: %s", _ext_bp_exc)

# 앱 v1.1(오너 11-23): 아이폰 앱 — 공유용 개인 토큰 · APNs 기기 등록
try:
    from .api.app_api import app_api_bp
    app.register_blueprint(app_api_bp)
except Exception as _app_api_exc:
    logger.warning("App API Blueprint 등록 실패: %s", _app_api_exc)

# Phase 136: 자동 재가격 Cron Blueprint 등록 (/cron/reprice)
try:
    from .pricing.cron import cron_bp
    app.register_blueprint(cron_bp)
    logger.info("재가격 Cron Blueprint 등록 완료 (/cron/reprice)")
except Exception as _cron_bp_exc:
    logger.warning("재가격 Cron Blueprint 등록 실패: %s", _cron_bp_exc)

# F22: 이미지 저장본 큐 소비자 (/cron/image-copies).
#   보강 요청 안에서 이미지를 내려받다 워커가 죽어 502가 났다 — 복사는 요청 밖으로 옮겼다.
try:
    from .api.media_cron import media_cron_bp
    app.register_blueprint(media_cron_bp)
    logger.info("이미지 저장본 Cron Blueprint 등록 완료 (/cron/image-copies)")
except Exception as _media_cron_exc:
    logger.warning("이미지 저장본 Cron Blueprint 등록 실패: %s", _media_cron_exc)

# Phase 132: /shop 블루프린트는 외부 kohganemultishop.org가 진짜 자체몰이므로 기본 비활성.
# 향후 데모/쇼윈도우 용도로 부활시키려면 ENABLE_INTERNAL_SHOP=1 환경변수 설정.
if os.getenv("ENABLE_INTERNAL_SHOP", "0") == "1":
    try:
        from .shop import shop_bp
        app.register_blueprint(shop_bp)
        logger.info("내부 /shop 블루프린트 등록 (옵트인)")
    except Exception as _shop_bp_exc:
        logger.warning("내부 /shop 블루프린트 등록 실패: %s", _shop_bp_exc)
else:
    logger.info("내부 /shop 블루프린트 비활성 (기본). kohganemultishop.org가 자체몰.")

_auto_registered_blueprints = _auto_register_blueprints(app)
logger.info("자동 Blueprint 등록 완료: %d개", len(_auto_registered_blueprints))

# Phase 149: AI 상품등록 API Blueprint (/api/ai-listing/*) 등록
try:
    from .ai_listing.routes import ai_api_bp as _ai_api_bp
    app.register_blueprint(_ai_api_bp)
    logger.info("AI listing API Blueprint 등록 완료 (/api/ai-listing/)")
except Exception as _ai_api_bp_exc:
    logger.warning("AI listing API Blueprint 등록 실패: %s", _ai_api_bp_exc)

# CORS 설정 — 허용 오리진은 환경변수로 제어
# 프로덕션에서는 CORS_ORIGINS에 허용할 도메인을 명시적으로 설정할 것
_cors_origins = os.getenv('CORS_ORIGINS', '*')
CORS(app, resources={
    r'/health/*': {'origins': _cors_origins},
    # 북마클릿/크롬확장 수집 — 임의 쇼핑몰 페이지에서 크로스오리진 POST가 들어온다.
    # Bearer 토큰 인증(쿠키 미사용)이라 origins '*' 안전. 미설정 시 브라우저가
    # preflight를 막아 'Failed to fetch'로 수집이 실패하므로 명시적으로 허용한다.
    # F-PROXY-1: 해외 구매자 공개 견적(Shopify 페이지에서 호출). 쿠키 미사용·읽기성 → origins '*' 안전.
    r'/proxy/*': {'origins': '*', 'methods': ['POST', 'OPTIONS'], 'allow_headers': ['Content-Type']},
    r'/api/v1/collect/*': {
        # v72 STEP1: 북마클릿 세션 폴백 — 자격(쿠키) 동반 크로스오리진. supports_credentials면 flask_cors가
        #   요청 Origin을 반영(리터럴 '*' 아님)하고 Access-Control-Allow-Credentials: true를 붙인다. 세션 인증은
        #   커스텀 헤더 X-KGP를 요구(엔드포인트에서 검증)하므로 단순 폼 위조는 통과 못 함(CSRF 방어).
        'origins': '*',
        'methods': ['GET', 'POST', 'OPTIONS'],
        'allow_headers': ['Content-Type', 'Authorization', 'X-KGP'],
        'supports_credentials': True,
    },
})

# Rate Limiter 초기화
limiter = create_limiter(app)

# 요청 로거 미들웨어 초기화
request_logger = RequestLogger(app)

# 보안 미들웨어 초기화
security = SecurityMiddleware(app)

# 서버 시작 시각 (uptime 계산용)
_START_TIME = time.time()

router = OrderRouter()
notifier = OrderNotifier()
tracker = OrderTracker()
status_tracker = OrderStatusTracker()

# 주문 검증기 + 감사 로거 초기화
order_validator = OrderValidator()
audit_logger = AuditLogger()


# Phase 132: 외부 자체몰 URL (kohganemultishop.org)
# 이 상수를 변경하거나 EXTERNAL_SHOP_URL 환경변수로 재정의 가능.
_EXTERNAL_SHOP_URL = os.getenv("EXTERNAL_SHOP_URL", "https://kohganemultishop.org")


# ---------------------------------------------------------------------------
# Phase 123 — 루트 라우트 + 에러 핸들러
# ---------------------------------------------------------------------------

def _visitor_lang() -> str:
    """방문자 언어 — `?lang=`이 먼저, 없으면 kgp_lang 쿠키, 아니면 한국어(기본). 콘솔과 같은 함수."""
    try:
        from src.seller_console.i18n import request_lang
        return request_lang(request)
    except Exception:
        return "ko"


def _show_region_banner() -> bool:
    """외국인 방문자에게만 지역/언어 배너 노출(한국인 미노출).

    조건: 닫지 않았고 + 언어 미선택 + Accept-Language 첫 언어가 한국어가 아님.
    """
    try:
        if request.cookies.get("kgp_region_dismissed") == "1":
            return False
        if request.cookies.get("kgp_lang") or request.args.get("lang") in ("ko", "en"):
            return False
        al = (request.headers.get("Accept-Language", "") or "").strip().lower()
        return bool(al) and not al.startswith("ko")
    except Exception:
        return False


# v18 PART A — 거래 방향 레인(수입형/수출형)
def _current_lane() -> str:
    try:
        from src.lane import get_lane
        return get_lane(request.cookies.get("kgp_lane", ""),
                        request.headers.get("Accept-Language", ""))
    except Exception:
        return "import"


@app.context_processor
def _inject_lane():
    """모든 템플릿에 현재 레인 정보 주입(가짜 분기 금지 — 실제 언어/통화/타깃 마켓)."""
    try:
        from src.lane import lane_info
        lid = _current_lane()
        return {"current_lane": lid, "lane": lane_info(lid)}
    except Exception:
        return {"current_lane": "import", "lane": None}


@app.get('/lane/set')
def lane_set():
    """레인 선택 적용 — 레인 + 그에 맞는 언어/통화를 쿠키로 기억(실제 컨텍스트 전환)."""
    from src.lane import normalize_lane, lane_info
    lane = normalize_lane(request.args.get("lane", "")) or "import"
    info = lane_info(lane)
    nxt = request.args.get("next", "/seller/")
    if not nxt.startswith("/"):
        nxt = "/seller/"
    resp = redirect(nxt, code=302)
    yr = 60 * 60 * 24 * 365
    resp.set_cookie("kgp_lane", lane, max_age=yr, samesite="Lax")
    # 한/영 자동전환 금지(오너): 레인(수입/수출) 선택은 **언어를 바꾸지 않는다.**
    #   예전엔 여기서 kgp_lang을 레인 언어로 덮어써 '수출형' 고르면 UI가 제멋대로 EN이 됐다.
    #   언어는 오직 명시적 토글(/i18n/set)로만 바뀐다(기본 ko). 통화만 레인 맥락으로 구성.
    resp.set_cookie("kgp_currency", info["currency"], max_age=yr, samesite="Lax")
    resp.set_cookie("kgp_region_dismissed", "1", max_age=yr, samesite="Lax")
    return resp


@app.get('/lane')
def lane_gate():
    """운영 방식 선택 게이트(수입형/수출형). 외국인=수출 강조, 한국=수입 강조."""
    from src.lane import LANES
    return render_template('lane_gate.html', lanes=LANES,
                           suggested=_current_lane(), lang=_visitor_lang())


def _render_landing():
    from src.version import get_current_phase
    version = os.getenv('APP_VERSION', 'dev')
    try:                                             # L1: 실측 숫자 3개 · 연동/준비 중 마켓(공개 페이지 blueprint가 단일 출처)
        from src.public_site.views import landing_context
        l1 = landing_context()
    except Exception as exc:                         # noqa: BLE001 — 랜딩은 숫자 없이도 뜬다(「—」)
        logger.warning("L1 랜딩 재료 실패: %s", exc)
        l1 = {}
    lang = _visitor_lang()
    return render_template('landing.html', version=version, current_phase=get_current_phase(),
                           lang=lang, page_lang=lang, show_region_banner=_show_region_banner(), **l1)


@app.get('/i18n/set')
def i18n_set():
    """언어 선택 적용(쿠키 기억) — 외국인 지역 배너의 'Continue'/드롭다운. 가짜 아님."""
    lang = (request.args.get("lang") or "ko").strip().lower()
    if lang not in ("ko", "en"):
        lang = "ko"
    nxt = request.args.get("next", "/")
    if not nxt.startswith("/") or nxt.startswith(("//", "/\\")):   # //host · /\host 는 남의 사이트로 나간다
        nxt = "/"
    # 돌아갈 주소에 `?lang=`이 남아 있으면 그게 방금 고른 쿠키를 이긴다(토글이 죽는다) — 떼고 돌려보낸다.
    try:
        from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
        u = urlsplit(nxt)
        kept = [(k, v) for k, v in parse_qsl(u.query, keep_blank_values=True) if k != "lang"]
        nxt = urlunsplit(("", "", u.path or "/", urlencode(kept), u.fragment)) if not u.netloc else nxt
    except Exception:
        pass
    resp = redirect(nxt, code=302)
    resp.set_cookie("kgp_lang", lang, max_age=60 * 60 * 24 * 365, samesite="Lax")
    resp.set_cookie("kgp_region_dismissed", "1", max_age=60 * 60 * 24 * 365, samesite="Lax")
    return resp


@app.get('/i18n/dismiss')
def i18n_dismiss():
    """지역 배너 닫기(쿠키 기억)."""
    nxt = request.args.get("next", "/")
    if not nxt.startswith("/") or nxt.startswith(("//", "/\\")):   # //host · /\host 는 남의 사이트로 나간다
        nxt = "/"
    resp = redirect(nxt, code=302)
    resp.set_cookie("kgp_region_dismissed", "1", max_age=60 * 60 * 24 * 365, samesite="Lax")
    return resp


# ---------------------------------------------------------------------------
# v15 모바일 양대 스토어 패키징 — TWA(구글 플레이) Digital Asset Links + iOS 앱 연동(AASA).
# 둘 다 도메인 루트의 /.well-known/ 에 있어야 한다. env 미설정 시 가짜 연동 대신 '빈' 응답(정직).
#   - 구글 플레이(TWA): TWA_PACKAGE_NAME + TWA_SHA256_FINGERPRINTS(콤마구분)
#   - App Store(iOS):  IOS_APP_ID = "TEAMID.com.bundle.id"
# ---------------------------------------------------------------------------
@app.get('/.well-known/assetlinks.json')
def well_known_assetlinks():
    """Android TWA(고가브릿지 플레이스토어 앱) ↔ 웹사이트 연동 검증용 Digital Asset Links."""
    pkg = os.getenv("TWA_PACKAGE_NAME", "").strip()
    fps = [f.strip() for f in os.getenv("TWA_SHA256_FINGERPRINTS", "").split(",") if f.strip()]
    statements = []
    if pkg and fps:
        statements.append({
            "relation": ["delegate_permission/common.handle_all_urls"],
            "target": {
                "namespace": "android_app",
                "package_name": pkg,
                "sha256_cert_fingerprints": fps,
            },
        })
    # 미설정 시 빈 배열(가짜 연동 금지). 설정하면 TWA 검증 통과.
    return jsonify(statements)


@app.get('/.well-known/apple-app-site-association')
def well_known_aasa():
    """iOS(고가브릿지 App Store 앱) Universal Links 연동(apple-app-site-association). 확장자 없음·application/json.

    감독 11-23(TestFlight): 앱 WKWebView의 「패스키로 로그인」은 associated-domains `webcredentials:` 가 이 파일의
    `webcredentials.apps`에 앱 ID가 있어야 허용된다(없으면 "not allowed by the user agent or the platform").
    applinks는 그대로. IOS_APP_ID 미설정이면 둘 다 빈 목록(가짜 연동 금지).
    """
    app_id = os.getenv("IOS_APP_ID", "").strip()
    details = [{"appID": app_id, "paths": ["/seller/*", "/auth/*"]}] if app_id else []
    payload = {"applinks": {"apps": [], "details": details},
               "webcredentials": {"apps": [app_id] if app_id else []}}
    return jsonify(payload)


@app.get('/')
def root():
    """루트 라우트 — ROOT_REDIRECT 환경변수로 동작 제어 (Phase 132).

    Phase 132: 도메인별 라우팅 정책
      kohganepercentiii.com   → 셀러 SaaS + 운영 백오피스 (이 앱)
        /                     → ROOT_REDIRECT 환경변수 따라 (기본: seller)
        /seller/*             → 셀러 콘솔
        /admin/*              → 어드민
        /api/*                → API
        /shop, /shop/         → 302 redirect → kohganemultishop.org
        /health/*             → 헬스체크
      kohganemultishop.org    → 외부 WordPress + WooCommerce 자체몰 (별도)
        본 앱이 WooCommerce REST API로 데이터 통합 조회/등록만 함

    ROOT_REDIRECT:
      "seller"       → /seller/ (셀러 콘솔, 기본값)
      "landing"      → 통합 랜딩 페이지
      "shop_external" → kohganemultishop.org로 외부 redirect
      "shop"         → kohganemultishop.org로 외부 redirect (레거시 호환)
    """
    redirect_target = os.getenv("ROOT_REDIRECT", "seller").strip().lower()

    if redirect_target in ("shop_external", "shop"):
        # "shop"은 "shop_external"의 레거시 별칭 (하위 호환)
        return redirect(_EXTERNAL_SHOP_URL, code=302)

    if redirect_target == "landing":
        return _render_landing()

    # 기본: "seller" (백워드 호환)
    # 단, 미로그인 방문자에게는 랜딩 페이지(개인정보처리방침 링크 포함)를 직접 렌더한다.
    # 루트(/)가 곧장 302로 /seller/ 로 튕기면 구글 OAuth 브랜딩 검증이
    # "홈페이지 URL에 개인정보처리방침 링크가 없습니다"로 실패한다(검증 크롤러가
    # 리다이렉트 체인을 따라가지 않음). 로그인 사용자는 기존대로 콘솔로 보낸다.
    if session.get("user_id"):
        try:
            from .seller_console.views import bp as _seller_bp  # noqa: F401
            # `/?lang=en`으로 온 로그인 사용자 — 고른 언어를 콘솔까지 들고 간다(302에서 떨어지면 한국어로 열린다).
            from .seller_console.i18n import query_lang as _query_lang
            _q = _query_lang(request)
            return redirect('/seller/' + (f'?lang={_q}' if _q else ''), code=302)
        except Exception:
            pass
    return _render_landing()


@app.route("/shop")
@app.route("/shop/")
def shop_external_redirect():
    """Phase 132: /shop → 외부 자체몰 (kohganemultishop.org) redirect."""
    return redirect(_EXTERNAL_SHOP_URL, code=302)


@app.get("/favicon.ico")
def root_favicon():
    """v40-A: 도메인 루트 파비콘 = 브릿지 마크. 크롬이 북마클릿 드래그 시 이 파비콘을 상속하므로
    루트 /favicon.ico가 404(회색)면 안 된다 → 브릿지 마크 favicon.ico를 서빙(상속 보강)."""
    import os as _os
    from flask import send_file
    path = _os.path.join(_os.path.dirname(__file__), "seller_console", "static", "favicon.ico")
    if _os.path.exists(path):
        return send_file(path, mimetype="image/x-icon", max_age=86400)
    return ("", 404)


@app.get("/bm/install")
def bm_install():
    """v40-A: 북마클릿 설치 페이지 단축 경로 → 셀러 북마클릿 페이지(파비콘=브릿지 마크, 글자 없이 아이콘만).
    이 페이지에서 드래그하면 브릿지 파비콘이 북마크에 상속된다(v39-B)."""
    return redirect("/seller/bookmarklet", code=302)


def _wants_json_error() -> bool:
    """API 경로(/api/)·JSON 요청이면 HTML 대신 JSON 에러를 반환해야 한다.

    P0: 확장/북마클릿이 부르는 /api/v1/collect/* 는 절대 HTML(DOCTYPE)을 주면 안 된다
    (클라이언트 r.json()이 '<!DOCTYPE' 파싱 실패 → 수집 전면 실패). API 경로는 항상 JSON.
    """
    try:
        p = request.path or ""
        if p.startswith("/api/") or p.startswith("/webhook/") or p.startswith("/cron/"):
            return True
        # v87-W10 item3: 부분 요청(fetch/XHR·드로어 AJAX)은 오류도 JSON — 전체 페이지 HTML 반환 금지
        #   (중첩 렌더 결함). 브라우저가 자동으로 붙이는 Sec-Fetch-Dest/X-Requested-With로 내비게이션과 구분.
        h = request.headers
        if h.get("X-Requested-With", "").lower() == "xmlhttprequest":
            return True
        # 문서 내비게이션은 언제나 페이지로 답한다. 콘솔 서비스 워커가 내비게이션을 fetch(event.request)로
        #   다시 보내면 Sec-Fetch-Mode 는 navigate 그대로인데 Sec-Fetch-Dest 가 empty 로 바뀐다 —
        #   이걸 부분 요청으로 읽으면 콘솔을 한 번 연 사람은 없는 주소에서 JSON 원문을 본다.
        if h.get("Sec-Fetch-Mode", "").lower() == "navigate":
            return False
        sec_dest = h.get("Sec-Fetch-Dest", "").lower()
        if sec_dest in ("empty",):        # fetch()/XHR = empty · 문서 내비게이션 = document(제외)
            return True
        acc = h.get("Accept", "")
        return "application/json" in acc and "text/html" not in acc
    except Exception:
        return False


def _i18n_page(name: str) -> None:
    """오류 화면(HTML)을 그리기 직전 — 이 응답이 어느 화면인지 영어 사전 장치에 알린다(등록부 `i18n_screens.PAGES`)."""
    try:
        from .seller_console.i18n import use_page
        use_page(name)
    except Exception:
        pass


@app.errorhandler(404)
def not_found(e):
    """404 — API 경로는 JSON, 그 외 커스텀 HTML 페이지."""
    if _wants_json_error():
        return jsonify({"ok": False, "error": "not_found", "path": request.path}), 404
    _i18n_page("errors.not_found")
    return render_template('errors/404.html'), 404


@app.errorhandler(405)
def method_not_allowed(e):
    if _wants_json_error():
        return jsonify({"ok": False, "error": "method_not_allowed"}), 405
    _i18n_page("errors.not_found")
    return render_template('errors/404.html', nf_code=405), 405


@app.errorhandler(500)
def server_error(e):
    """500 — API 경로는 JSON(스택은 서버 로그), 그 외 커스텀 HTML 페이지."""
    logger.exception("서버 500 오류: path=%s", getattr(request, "path", "?"))
    if _wants_json_error():
        return jsonify({"ok": False, "error": "서버 오류가 발생했습니다. 잠시 후 다시 시도하세요."}), 500
    _i18n_page("errors.server_error")
    return render_template('errors/500.html'), 500


@app.post('/webhook/shopify/order')
@limiter.limit(LIMIT_WEBHOOK)
def shopify_order():
    raw_body = request.get_data()
    hmac_header = request.headers.get('X-Shopify-Hmac-Sha256', '')
    if not verify_webhook(raw_body, hmac_header):
        audit_logger.log(
            EventType.WEBHOOK_REJECTED,
            actor="shopify_webhook",
            resource="webhook:/webhook/shopify/order",
            ip_address=request.remote_addr or "",
        )
        return jsonify({"error": "Invalid signature"}), 401

    data = request.get_json(force=True)

    # 주문 페이로드 검증
    is_valid, validation_errors = order_validator.validate_shopify(data)
    if not is_valid:
        logger.warning("Shopify 주문 검증 실패: %s", validation_errors)
        is_duplicate = any(e.startswith(DUPLICATE_ORDER_TAG) for e in validation_errors)
        audit_logger.log(
            EventType.ORDER_DUPLICATE_DETECTED if is_duplicate else EventType.WEBHOOK_REJECTED,
            actor="order_validator",
            resource=f"order:{data.get('id')}",
            details={"errors": validation_errors},
            ip_address=request.remote_addr or "",
        )
        # 중복 주문은 200 반환 (재전송 방지), 다른 검증 실패는 400
        if is_duplicate:
            return jsonify({"ok": True, "skipped": "duplicate"}), 200
        return jsonify({"error": "validation_failed", "details": validation_errors}), 400

    # 주문 라우팅
    routed = router.route_order(data)

    # 주문 상태 기록
    try:
        status_tracker.record_order(data, routed)
    except Exception as e:
        logger.warning("Failed to record order status: %s", e)

    # 알림 발송
    notifier.notify_new_order(routed)

    # 감사 로그 기록
    audit_logger.log_order(
        EventType.ORDER_ROUTED,
        order_id=data.get('id'),
        details={"summary": routed.get('summary', {})},
        ip_address=request.remote_addr or "",
    )

    return jsonify({"ok": True, "tasks": routed['summary']})


@app.post('/webhook/woo')
@limiter.limit(LIMIT_WEBHOOK)
def woocommerce_order():
    """WooCommerce 주문 웹훅 처리 엔드포인트."""
    raw_body = request.get_data()
    sig_header = request.headers.get('X-WC-Webhook-Signature', '')
    if not verify_woo_webhook(raw_body, sig_header):
        audit_logger.log(
            EventType.WEBHOOK_REJECTED,
            actor="woo_webhook",
            resource="webhook:/webhook/woo",
            ip_address=request.remote_addr or "",
        )
        return jsonify({"error": "Invalid signature"}), 401

    data = request.get_json(force=True)

    # 주문 페이로드 검증
    is_valid, validation_errors = order_validator.validate_woocommerce(data)
    if not is_valid:
        logger.warning("WooCommerce 주문 검증 실패: %s", validation_errors)
        is_duplicate = any(e.startswith(DUPLICATE_ORDER_TAG) for e in validation_errors)
        if is_duplicate:
            return jsonify({"ok": True, "skipped": "duplicate"}), 200
        return jsonify({"error": "validation_failed", "details": validation_errors}), 400

    routed = router.route_order(data)

    try:
        status_tracker.record_order(data, routed)
    except Exception as e:
        logger.warning("Failed to record woo order status: %s", e)

    notifier.notify_new_order(routed)

    audit_logger.log_order(
        EventType.ORDER_ROUTED,
        order_id=data.get('id'),
        details={"summary": routed.get('summary', {}), "source": "woocommerce"},
        ip_address=request.remote_addr or "",
    )

    return jsonify({"ok": True, "tasks": routed['summary']})


@app.post('/webhook/forwarder/tracking/single')
@app.post('/webhook/forwarder/tracking')
@limiter.limit(LIMIT_WEBHOOK)
def tracking_update():
    secret = os.getenv("FORWARDER_TRACKING_SECRET", "").strip()
    if not secret:
        return jsonify(ok=False, error="tracking_not_configured"), 503
    if not hmac.compare_digest(request.headers.get("Authorization", "").encode(), f"Bearer {secret}".encode()):
        return jsonify(ok=False, error="unauthorized"), 401
    if session.get("user_id"):
        return jsonify(ok=False, error="server_only"), 403
    data = request.get_json(silent=True)
    if request.path.endswith("/single"):
        import re
        if (not isinstance(data, dict) or data.get("marketplace") != "shopify"
                or data.get("status") != "shipped" or data.get("carrier") not in ("cj", "hanjin")
                or not isinstance(data.get("tracking_number"), str)
                or not re.fullmatch(r"[0-9]{10,14}", data["tracking_number"])):
            return jsonify(ok=False, error="invalid_tracking"), 400
        data["single_unit"] = True
    result = tracker.process_tracking(data)
    if result.get("error") == "invalid_tracking":
        return jsonify(result), 400
    if result.get("ok") is not True:
        return jsonify(result), 409
    if result.get("duplicate"):
        return jsonify(result)

    shipment = dict(
        order_id=data.get('order_id'),
        sku=data.get('sku', ''),
        tracking_number=data.get('tracking_number', '').strip(),
        carrier=data.get('carrier', '').strip(),
    )
    try:
        status_tracker.update_status(new_status='shipped_domestic', **shipment)
    except Exception as exc:
        logger.warning("배대지 송장 승인 후 주문 시트 갱신 실패 (%s)", type(exc).__name__)
        result["status_saved"] = False
    else:
        result["status_saved"] = True

    try:
        result["notification_sent"] = bool(notifier.notify_tracking_update(**shipment))
    except Exception:
        logger.warning("배송 알림 실패")
        result["notification_sent"] = False

    return jsonify(result)


@app.get('/health')
@limiter.limit(LIMIT_HEALTH)
def health():
    """Healthcheck 엔드포인트 — Docker/LB용."""
    from src.utils.build_info import get_build_sha
    # v87-W3: 저장 내구성 신호 — 배포마다 수집이력이 소실되는 '조용한 휘발'을 밖에서 볼 수 있게.
    #   durable=False(volatile_in_production=True)면 DATABASE_URL 미도달로 in-memory 운영 중.
    try:
        from src.db.pg import storage_status
        _storage = storage_status()
    except Exception:
        _storage = {"durable": None}
    # 순찰 106-F(10-25 19:35~22:14 159분 무응답): pid · 부팅 뒤 요청 수 · 마지막 틱 — 틱 공백이 `HEALTH_TICK_STALE_MIN`(20분) 이상이면
    #   503(Render가 이 인스턴스를 갈아끼운다). 부팅 뒤 아직 틱이 없으면 부팅 시각부터 잰다. 값만 읽는다(DB 없음 — 헬스체크는 가볍게).
    try:
        from src.utils.restart_log import health_snapshot
        _proc = health_snapshot()
    except Exception:                                            # noqa: BLE001 — 못 재면 예전처럼 200
        _proc = {"stale": False}
    stale = bool(_proc.get("stale"))
    return jsonify({
        "status": "stale" if stale else "ok",
        "service": "proxy-commerce",
        "version": os.getenv("APP_VERSION", "dev"),
        "build": get_build_sha(),   # v53 STEP0: 라이브 배포 커밋(7자리) — 배포 누락 판정용
        "storage": _storage,        # v87-W3: {durable, backend, url_set, deployed, volatile_in_production}
        "process": _proc,           # 순찰 106-F: {pid, requests, up_min, last_tick_at, tick_gap_min, stale}
    }), (503 if stale else 200)


@app.get('/health/ready')
@limiter.limit(LIMIT_HEALTH)
def readiness():
    """Readiness check — 외부 의존성(Sheets 등) 연결 확인.

    optional 시크릿(GOOGLE_SERVICE_JSON_B64, GOOGLE_SHEET_ID 등) 미설정 시에는
    HTTP 200 + degraded:true 를 반환합니다 (soft-fail).
    진짜 fatal한 의존성(코어 DB 연결 등)만 503을 반환합니다.
    """
    checks = {}
    degraded = False
    try:
        from .utils.secret_check import check_secrets
        result = check_secrets('core')
        secrets_ok = len(result['core']['missing']) == 0
        checks['secrets_core'] = secrets_ok
        # optional 시크릿 누락은 degraded 처리 (fatal 아님)
        if not secrets_ok:
            degraded = True
    except Exception:
        checks['secrets_core'] = False
        degraded = True

    # fatal 의존성이 없으면 200 반환 (optional 누락은 degraded:true로만 표시)
    return jsonify({
        "status": "ready",
        "degraded": degraded,
        "checks": checks,
    }), 200


@app.get('/health/deep')
@limiter.limit(LIMIT_HEALTH)
def deep_health():
    """Deep healthcheck + Y15 운영 틱 나이(`ticks`) — 틱 기록 공백이 인스턴스 응답 불능의 유일한 신호였다(10-21)."""
    resp = _deep_health_body()
    body, code = (resp if isinstance(resp, tuple) else (resp, 200))
    data = {}
    try:
        data = body.get_json() or {}
        data["ticks"] = _deep_health_ticks()
        data["instance"] = _deep_health_instance()
        try:                                                     # 오너 11-26 감독 1: 렌더 IP에서 짧은 링크 편 실측 한 줄
            from .services.link_selfprobe import health_line as _lp
            data["link_probe"] = _lp()
        except Exception as _lexc:                               # noqa: BLE001
            data["link_probe"] = {"measured": False, "error": type(_lexc).__name__}
        try:                                                     # 오너 브리프 12-16 6: 키 만료 임박(이름·날짜만 — 값은 안 읽는다)
            from .services import key_expiry as _ke
            data["keys"] = _ke.status()
        except Exception as _kexc:                               # noqa: BLE001
            data["keys"] = {"level": "unknown", "error": type(_kexc).__name__}
        return jsonify(data if _deep_health_full() else _deep_health_public(data)), code
    except Exception as exc:                                     # noqa: BLE001 — 틱 기록이 헬스체크를 깨지 않는다
        logger.warning("Deep health: 틱 기록 첨부 실패: %s", exc)
        return jsonify(data if _deep_health_full() else _deep_health_public(data)), code


#: 로그인 없이 볼 때 점검 한 줄에 적는 말 — 원래 사유에는 주소 · 바깥 서비스의 답이 섞일 수 있어 상태만 옮긴다
_PUBLIC_CHECK_TEXT = {"ok": "정상", "active": "정상", "missing": "설정 안 됨", "fail": "확인 필요", "warn": "주의", "skip": "건너뜀", "degraded": "주의"}
#: 정해진 문구만 내는 점검 — 운영 기록이 이 한 줄을 읽는다
_PUBLIC_CHECK_DETAIL = ("resend", "seventeentrack")


def _deep_health_full() -> bool:
    """자세한 진단(연결 목록 · 설정 안내)은 로그인한 관리자에게만."""
    try:
        from flask import session
        from .auth.admin_resolver import is_admin_session
        return bool(is_admin_session(session)[0])
    except Exception:                                            # noqa: BLE001 — 모르면 줄인 쪽
        return False


def _deep_health_public(data: dict) -> dict:
    """로그인 없이 보는 상태 — 무엇이 살아 있고 무엇이 멈췄는지(이름 · 상태 · 사유 한 줄)만.

    보여 줄 칸을 **고른다**(뺄 칸을 적지 않는다) — 진단에 새 칸이 생겨도 저절로 밖에 나가지 않게."""
    import re
    from .utils.redact import scrub_infra

    def _line(text) -> str:
        out = re.sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "[이메일]", str(text or ""))
        out = re.sub(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b", "[설정]", out)
        return scrub_infra(out)

    out = {k: data[k] for k in ("status", "timestamp", "uptime_seconds", "version", "ticks", "instance") if k in data}
    if isinstance(data.get("link_probe"), dict):
        out["link_probe"] = {k: data["link_probe"][k] for k in ("measured", "ok", "at") if k in data["link_probe"]}
    out["checks"] = [{"name": c.get("name"), "status": c.get("status"),
                      "detail": (_line(c.get("detail")) if c.get("name") in _PUBLIC_CHECK_DETAIL
                                 else _PUBLIC_CHECK_TEXT.get(str(c.get("status")), "확인 필요"))}
                     for c in (data.get("checks") or []) if isinstance(c, dict)]
    out["keys"] = {"level": (data.get("keys") or {}).get("level", "unknown")}
    return out


def _deep_health_instance() -> dict:
    """순찰 43(오너 2026-10-23): **어느 인스턴스가 응답했나** — 같은 빌드·같은 DB로 둘이 돌던 날(커스텀 도메인 쪽 ≠ onrender 쪽)
    응답만 봐선 가릴 수 없었다. `id` = `RENDER_INSTANCE_ID`(있으면) 아니면 호스트 이름 · `started_at` = 이 프로세스 기동 시각(UTC)."""
    from datetime import datetime, timezone
    from .utils.instance import instance_info
    return dict(instance_info(), started_at=datetime.fromtimestamp(_START_TIME, timezone.utc).isoformat(timespec="seconds"))


def _deep_health_ticks() -> dict:
    """`{last_tick_age_min, stale, stale_after_min, leases:[{name, age_min, queued}]}` — 나이만(보유자·원인 추정 없음).
    `queued`(순찰 42) = 그 리스가 처리할 대기 수 — 0이면 「돌 게 없음」, 0보다 큰데 오래됐으면 「멈춤」. 모르면 null."""
    from .services import tick_watch as _tw
    st = _tw.status()
    return {"seen": bool(st.get("seen")), "last_tick_age_min": st.get("age_min"), "stale": bool(st.get("stale")),
            "stale_after_min": _tw.stale_min(),
            "leases": [{"name": a["name"], "age_min": a["age_min"], "queued": _tw.queued_for(a["name"])}
                       for a in st.get("leases") or []]}


def _deep_health_body():
    """Deep healthcheck — 외부 의존성 상세 연결 확인.

    단계별 진단:
      1. secrets_core    — 필수 환경변수 존재 여부
      2. google_credentials — 자격증명 로드 (다중 소스)
      3. google_sheets   — 스프레드시트 열기
      4. google_worksheets — 필수 워크시트 존재 확인

    각 단계 실패 시 이후 단계는 skip 처리.
    """
    import datetime
    import re
    from .utils.google_credentials import GoogleCredentialsLoader, CredentialsLoadError

    check_list = []
    now_iso = datetime.datetime.now(tz=datetime.timezone.utc).isoformat()
    uptime = round(time.time() - _START_TIME, 1)

    def _safe_exc_msg(exc: Exception, max_len: int = 200) -> str:
        """예외 메시지를 안전하게 반환 (스택트레이스 노출 방지)."""
        msg = str(exc)
        return msg[:max_len] if len(msg) > max_len else msg

    # 시트 ID 마스킹 helper
    def _mask(sid: str) -> str:
        if len(sid) <= 8:
            return "***"
        return f"{sid[:4]}***{sid[-4:]}"

    # placeholder 시트 ID 감지
    _PLACEHOLDER_PATTERNS = {"your-sheet-id", "for-google-sheet-id", "xxx", "yyy", "test", "example"}

    def _validate_sheet_id(sid: str):
        """(cleaned_id, warning) 반환. warning=None 이면 이상 없음."""
        # URL 형식이면 ID 추출 시도
        m = re.search(r'/spreadsheets/d/([^/]+)', sid)
        if m:
            sid = m.group(1)
        lower = sid.lower()
        for ph in _PLACEHOLDER_PATTERNS:
            if ph in lower:
                return sid, f"GOOGLE_SHEET_ID가 placeholder 값처럼 보임: {_mask(sid)!r}"
        if len(sid) < 20:
            return sid, f"GOOGLE_SHEET_ID 길이가 너무 짧음 ({len(sid)}자): {_mask(sid)!r}"
        if len(sid) > 100:
            return sid, f"GOOGLE_SHEET_ID 길이가 너무 김 ({len(sid)}자)"
        return sid, None

    # ── 1) secrets_core ───────────────────────────────────────────────
    secrets_ok = False
    try:
        from .utils.secret_check import check_secrets
        secret_result = check_secrets('core')
        missing = secret_result['core']['missing']
        secrets_ok = len(missing) == 0
        check_list.append({
            "name": "secrets_core",
            "status": "ok" if secrets_ok else "fail",
            "detail": f"누락된 시크릿: {missing}" if missing else "필수 환경변수 모두 존재",
        })
    except Exception as exc:
        logger.warning("Deep health: secret check failed: %s", exc)
        check_list.append({"name": "secrets_core", "status": "fail", "detail": str(exc)})

    # ── 2) google_credentials ─────────────────────────────────────────
    cred_data = None
    cred_source = None
    try:
        loader = GoogleCredentialsLoader()
        cred_data = loader.load()
        cred_source = loader.source
        check_list.append({
            "name": "google_credentials",
            "status": "ok",
            "source": cred_source,
            "detail": "service_account 로드 성공",
            "service_account": cred_data.get("client_email", ""),
            "project_id": cred_data.get("project_id", ""),
        })
    except CredentialsLoadError as exc:
        logger.warning("Deep health: credentials load failed: %s", exc)
        check_list.append({
            "name": "google_credentials",
            "status": "fail",
            "detail": _safe_exc_msg(exc),
            "hint": (
                "Render Dashboard → Environment → Secret Files 에서 "
                "service-account.json 등록 또는 GOOGLE_SERVICE_JSON_B64 환경변수 설정"
            ),
        })
        # 이후 단계 skip
        check_list.append({"name": "google_sheets", "status": "skip", "detail": "google_credentials fail로 인해 스킵"})
        check_list.append({"name": "google_worksheets", "status": "skip", "detail": "google_credentials fail로 인해 스킵"})
        has_fail = any(c["status"] == "fail" for c in check_list)
        _ext_apis = []
        try:
            from .utils.env_catalog import get_api_status
            _ext_apis = get_api_status()
        except Exception:
            pass
        return jsonify({
            "status": "degraded" if has_fail else "ok",
            "timestamp": now_iso,
            "uptime_seconds": uptime,
            "version": os.getenv("APP_VERSION", "dev"),
            "checks": check_list,
            "external_apis": _ext_apis,
        }), 200
    except Exception as exc:
        logger.warning("Deep health: credentials load unexpected error: %s", exc)
        check_list.append({"name": "google_credentials", "status": "fail", "detail": _safe_exc_msg(exc)})
        check_list.append({"name": "google_sheets", "status": "skip", "detail": "google_credentials fail로 인해 스킵"})
        check_list.append({"name": "google_worksheets", "status": "skip", "detail": "google_credentials fail로 인해 스킵"})
        has_fail = True
        _ext_apis = []
        try:
            from .utils.env_catalog import get_api_status
            _ext_apis = get_api_status()
        except Exception:
            pass
        return jsonify({
            "status": "degraded",
            "timestamp": now_iso,
            "uptime_seconds": uptime,
            "version": os.getenv("APP_VERSION", "dev"),
            "checks": check_list,
            "external_apis": _ext_apis,
        }), 200

    # ── 3) google_sheets ──────────────────────────────────────────────
    sheet_id_raw = os.getenv('GOOGLE_SHEET_ID', '').strip()
    sheet_id, sid_warning = _validate_sheet_id(sheet_id_raw) if sheet_id_raw else ('', None)
    svc_email = cred_data.get("client_email", "") if cred_data else ""

    if not sheet_id_raw:
        check_list.append({
            "name": "google_sheets",
            "status": "skip",
            "detail": "GOOGLE_SHEET_ID 환경변수 미설정",
            "hint": "Render 환경변수 탭에서 GOOGLE_SHEET_ID 추가",
        })
        check_list.append({"name": "google_worksheets", "status": "skip", "detail": "google_sheets skip으로 인해 스킵"})
    elif sid_warning:
        check_list.append({
            "name": "google_sheets",
            "status": "fail",
            "detail": sid_warning,
            "sheet_id_masked": _mask(sheet_id),
            "hint": "시트 URL에서 /d/ 와 /edit 사이의 ID 값을 GOOGLE_SHEET_ID 로 등록하세요",
        })
        check_list.append({"name": "google_worksheets", "status": "skip", "detail": "google_sheets fail로 인해 스킵"})
    else:
        try:
            from .utils.sheets import diagnose_sheets_connection
            diag = diagnose_sheets_connection()
            # worksheets 체크는 diagnose_sheets_connection에서 통합하므로 여기서 분리
            sheets_status = diag.get("status", "fail")
            check_list.append({
                "name": "google_sheets",
                "sheet_id_masked": _mask(sheet_id),
                **{k: v for k, v in diag.items() if k not in ("status",)},
                "status": sheets_status,
            })
            if sheets_status != "ok":
                check_list.append({
                    "name": "google_worksheets",
                    "status": "skip",
                    "detail": "google_sheets fail로 인해 스킵",
                })
            else:
                # 워크시트 체크 (별도)
                try:
                    import gspread as _gspread
                    from oauth2client.service_account import ServiceAccountCredentials as _SAC
                    from .utils.sheets import SCOPES, _REQUIRED_WORKSHEETS
                    _creds = _SAC.from_json_keyfile_dict(cred_data, SCOPES)
                    _client = _gspread.authorize(_creds)
                    _sh = _client.open_by_key(sheet_id)
                    existing_ws = {ws.title for ws in _sh.worksheets()}
                    missing_ws = [ws for ws in _REQUIRED_WORKSHEETS if ws not in existing_ws]
                    if missing_ws:
                        check_list.append({
                            "name": "google_worksheets",
                            "status": "fail",
                            "detail": f"누락된 워크시트: {missing_ws}",
                            "hint": f"Google Sheets에 다음 워크시트 생성 필요: {missing_ws}",
                        })
                    else:
                        check_list.append({
                            "name": "google_worksheets",
                            "status": "ok",
                            "detail": f"필수 워크시트 모두 존재: {_REQUIRED_WORKSHEETS}",
                        })
                except Exception as ws_exc:
                    check_list.append({
                        "name": "google_worksheets",
                        "status": "fail",
                        "detail": f"워크시트 조회 실패: {_safe_exc_msg(ws_exc)}",
                    })
        except Exception as exc:
            logger.warning("Deep health: Google Sheets check failed: %s", exc)
            check_list.append({"name": "google_sheets", "status": "fail", "detail": _safe_exc_msg(exc)})
            check_list.append({"name": "google_worksheets", "status": "skip", "detail": "google_sheets fail로 인해 스킵"})

    # 전체 상태 판단
    has_fail = any(c["status"] == "fail" for c in check_list)
    overall = "degraded" if has_fail else "ok"

    # ── external_apis (Phase 128) ─────────────────────────────────────────
    external_apis = []
    try:
        from .utils.env_catalog import get_api_status
        external_apis = get_api_status()
    except Exception as _ext_exc:
        logger.debug("external_apis 로드 실패 (무시): %s", _ext_exc)

    # ── shop checks (Phase 131) — 내부 /shop 블루프린트 (ENABLE_INTERNAL_SHOP=1 시만 유효) ─────
    if os.getenv("ENABLE_INTERNAL_SHOP", "0") == "1":
        try:
            from .shop.catalog import get_catalog as _get_shop_catalog
            _cat = _get_shop_catalog()
            _products = _cat.list_all()
            _featured = [p for p in _products if p.featured]
            check_list.append({
                "name": "shop_catalog",
                "status": "ok",
                "detail": f"진열 상품 {len(_products)}개 (featured {len(_featured)}개)",
            })
        except Exception as _shop_cat_exc:
            check_list.append({
                "name": "shop_catalog",
                "status": "fail",
                "detail": str(_shop_cat_exc)[:200],
            })

        _toss_sandbox = not bool(os.getenv("TOSS_CLIENT_KEY"))
        check_list.append({
            "name": "shop_payments",
            "status": "ok",
            "detail": f"토스페이먼츠 활성 ({'sandbox' if _toss_sandbox else 'live'})",
            "provider": "toss",
            "mode": "sandbox" if _toss_sandbox else "live",
        })

    # ── WooCommerce 체크 (Phase 132) — kohganemultishop.org 실연동 ────────
    try:
        from .seller_console.market_adapters.woocommerce_adapter import WooCommerceAdapter as _WooAdapter
        _woo_result = _WooAdapter().health_check()
        check_list.append({
            "name": "woocommerce",
            **_woo_result,
        })
    except Exception as _woo_exc:
        check_list.append({
            "name": "woocommerce",
            "status": "fail",
            "detail": str(_woo_exc)[:200],
        })

    # ── Resend 체크 (Phase 133) ─────────────────────────────────────────
    try:
        from .notifications.email_resend import health_check as _resend_hc
        _resend_result = _resend_hc()
        check_list.append({
            "name": "resend",
            "category": "notification",
            **_resend_result,
        })
    except Exception as _resend_exc:
        logger.warning("Resend 헬스 체크 오류: %s", _resend_exc)
        check_list.append({
            "name": "resend",
            "category": "notification",
            "status": "fail",
            "detail": "Resend 헬스 체크 오류",
        })

    # ── 17TRACK 체크 (F44-b — TrackingMore 교체, 병존 금지) ─────────────
    #   ★ 헬스 체크는 **쿼터 조회**로 한다(등록과 달리 칸을 안 쓴다). 그리고 남은 칸을
    #     같이 싣는다 — 한도가 다 찬 뒤 4190으로 알게 되는 건 늦다(TrackingMore 실측).
    try:
        from .seller_console.orders.tracking_17track import SeventeenTrackClient as _T17
        _t17_result = _T17().health_check()
        check_list.append({
            "name": "seventeentrack",
            "category": "logistics",
            **_t17_result,
        })
    except Exception as _t17_exc:
        logger.warning("17TRACK 헬스 체크 오류: %s", _t17_exc)
        check_list.append({
            "name": "seventeentrack",
            "category": "logistics",
            "status": "fail",
            "detail": "17TRACK 헬스 체크 오류",
        })

    # ── 인증 프로바이더 체크 (Phase 133) ───────────────────────────────
    _auth_providers = [
        ("kakao_login", "KAKAO_REST_API_KEY"),
        ("google_oauth", "GOOGLE_OAUTH_CLIENT_ID"),
        ("naver_login", "NAVER_CLIENT_ID"),
    ]
    for _auth_name, _auth_env in _auth_providers:
        _auth_active = bool(os.getenv(_auth_env))
        check_list.append({
            "name": _auth_name,
            "category": "auth",
            "status": "active" if _auth_active else "missing",
            "detail": f"{_auth_env} {'설정됨' if _auth_active else '미설정'}",
        })

    return jsonify({
        "status": overall,
        "timestamp": now_iso,
        "uptime_seconds": uptime,
        "version": os.getenv("APP_VERSION", "dev"),
        "checks": check_list,
        "external_apis": external_apis,
    }), 200


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.getenv('PORT', 8000)))


_DELIVERY_COMPLETE_LEVEL = 6  # SweetTracker 배송완료 level


# ---------------------------------------------------------------------------
# Phase 131 — 주문 취소 라우트 + 운송장 자동 추적 cron
# ---------------------------------------------------------------------------

@app.post('/shop/checkout/cancel')
def shop_order_cancel():
    """자체몰 주문 취소 (Phase 131)."""
    data = request.get_json(force=True, silent=True) or {}
    order_id = str(data.get("order_id", "")).strip()
    reason = str(data.get("reason", "고객 요청")).strip()
    if not order_id:
        return jsonify({"ok": False, "error": "order_id 필수"}), 400
    try:
        from .shop.checkout import CheckoutService
        svc = CheckoutService()
        result = svc.cancel_payment(order_id, reason)
        return jsonify(result)
    except Exception as exc:
        logger.warning("주문 취소 실패: %s", exc)
        return jsonify({"ok": False, "error": "주문 취소 중 오류가 발생했습니다."}), 500


@app.get('/cron/track-shipments')
def cron_track_shipments():
    """운송장 자동 추적 cron — **F44-b로 공급사가 갈리면서 지금은 멈춰 있다.**

    ## 왜 멈췄나 (정직하게)

    이 크론은 TrackingMore의 `get_status`로 배송완료를 감지했다. 그 공급사는
    **무료 쿼터 소진(`4190`, 실측)으로 교체**됐고(오너 결정, 병존 금지), 17TRACK의
    **상태 조회 응답 모양은 아직 우리가 확인하지 못했다** — 문서에 실린 예시가
    갈려 있어(`data.trackings[]` vs `providers[]`) **짐작해 파서를 쓰면** 배송완료를
    잘못 찍거나 조용히 못 찍는다. 그건 주문 상태를 우리가 지어내는 것이다.

    ★ 그래서 **아무 일도 안 하고, 안 한다고 말한다.** 200 + `status: "paused"`이므로
    외부 크론은 계속 살아 있고(라우트가 404로 사라지지 않는다), 응답만 보면
    **왜 안 도는지**가 바로 보인다.

    판별·등록·쿼터는 17TRACK으로 이미 돌아간다(`tracking_17track`) —
    남은 건 **상태 조회 응답 모양 확인**뿐이다.
    """
    from .seller_console.orders.tracking_17track import API_KEY_ENV, SeventeenTrackClient

    client = SeventeenTrackClient()
    return jsonify({
        "status": "paused",
        "vendor": "17track",
        "key_present": client.active,
        "detail": ("공급사 교체(F44-b) 중 — 17TRACK 상태 조회 응답 모양을 확인한 뒤 잇습니다. "
                   f"키({API_KEY_ENV})는 " + ("있습니다." if client.active else "아직 없습니다.")),
        "updated": 0,
    }), 200


# Phase 135: Discovery 봇 cron
@app.route('/cron/discovery', methods=['GET', 'POST'])
def cron_discovery():
    """Discovery 봇 수동/자동 실행 (Phase 135).

    예약 작업 전용 — 헤더 `X-Cron-Secret` 이 `CRON_SECRET` 과 같아야 돈다(비밀값이 없으면 거부).
    화면의 「지금 찾아보기」는 로그인 확인이 있는 `/seller/discovery/run` 을 쓴다.
    Response: {ok: true, discovered: N, domains: [...]}
    """
    if os.getenv("ADAPTER_DRY_RUN", "0") == "1":
        return jsonify({"ok": True, "status": "dry_run", "discovered": 0, "domains": []}), 200
    _secret = os.getenv("CRON_SECRET") or ""
    if not _secret or not hmac.compare_digest(request.headers.get("X-Cron-Secret", "").encode(), _secret.encode()):
        return jsonify({"ok": False, "error": "unauthorized"}), 401

    try:
        from .discovery.scout import DiscoveryScout
        scout = DiscoveryScout()
        results = scout.run_once()
        domains = [r.get("domain", "") for r in results]
        logger.info("cron_discovery 완료: %d개 신규 도메인", len(results))
        return jsonify({"ok": True, "discovered": len(results), "domains": domains})
    except Exception as exc:
        logger.warning("cron_discovery 실패: %s", exc)
        return jsonify({"ok": False, "error": "Discovery 실행 중 오류가 발생했습니다."}), 500
