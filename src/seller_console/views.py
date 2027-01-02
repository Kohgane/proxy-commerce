"""src/seller_console/views.py — 셀러 콘솔 Flask Blueprint (Phase 127).

라우트:
  GET  /seller/              → 메인 대시보드
  GET  /seller/dashboard     → 메인 대시보드
  GET  /seller/collect       → 수동 수집기 페이지
  POST /seller/collect/preview → URL → 메타데이터 추출 결과 (JSON)
  POST /seller/collect/upload  → 마켓 업로드 트리거 (JSON)
  GET  /seller/pricing       → 마진 계산기
  POST /seller/pricing/calc  → 단일 마켓 마진 계산 (JSON)
  POST /seller/pricing/compare → 여러 마켓 비교 계산 (JSON)
  GET  /seller/market-status → 마켓 현황 (기존, 리다이렉트)
  GET  /seller/markets       → 마켓 현황 상세 페이지 (Phase 127)
  GET  /seller/markets/status → JSON: 모든 마켓 상태 (Phase 127)
  POST /seller/markets/sync  → 라이브 동기화 트리거 (Phase 127)
  GET  /seller/health        → 셀러 콘솔 헬스체크
  POST /api/v1/pricing/calculate → 공개 API (인증 stub)

인증: 현재 stub 미들웨어만 (다음 PR에서 Phase 24 OAuth 연결 예정).
"""
from __future__ import annotations

import functools
import json
import logging
import os
import threading
import re
import uuid
from typing import Any, Dict, Optional
from difflib import SequenceMatcher

from decimal import Decimal, InvalidOperation
from datetime import datetime, timedelta, timezone
from urllib.parse import quote_plus, urlparse

from flask import Blueprint, abort, jsonify, redirect, render_template, render_template_string, request, session, url_for, Response
from src.utils.branding import get_brand_name, get_brand_name_ko
from src.cs_bot.inbox_store import InboxStorageError
from .usage_meter import UsageLimitReached as _UsageLimitReached   # Y15 요금제 한도(가벼운 모듈 — 무거운 임포트 없음)

logger = logging.getLogger(__name__)
_CS_FAQ_SUPPORTED_LOCALES = {"ko", "ja", "en", "zh"}

# Blueprint 정의
bp = Blueprint(
    "seller_console",
    __name__,
    url_prefix="/seller",
    template_folder="templates",
    static_folder="static",
    static_url_path="/static",
)


@bp.app_template_global("run_age")
def _run_age_global(rec):
    """감독 12-05 오전 3 — 멈춤·실패 카드의 실행 시각 · 지금 배포 전 기록 여부(`src/services/run_age`)."""
    from src.services.run_age import run_age
    return run_age(rec if isinstance(rec, dict) else {})


@bp.app_template_global("run_skips")
def _run_skips_global(rec):
    """감독 12-08 후속 3 — 실행 기록 카드의 건너뜀 줄마다 사유 원문(`src/services/run_age.run_skips`)."""
    from src.services.run_age import run_skips
    return run_skips(rec if isinstance(rec, dict) else {})


@bp.app_template_global("run_fails")
def _run_fails_global(rec):
    """감독 12-08 오후 8 — 실행 기록 카드의 실패 줄마다 네이버 응답 원문(`src/services/run_age.run_fails`)."""
    from src.services.run_age import run_fails
    return run_fails(rec if isinstance(rec, dict) else {})


@bp.record_once
def _install_i18n_globals(state):
    """화면 단위 영어 도우미(`tx`·`txn`·`sx`·`won`·`EN`·`screen_en`)를 앱의 Jinja 환경 전역으로 싣는다.

    문맥 처리기 값은 문맥 없이 불러온 매크로(`partials/m_shell.html`·`_nav_tree.html`)에 닿지 않는다 — 환경 전역이어야 한다.
    앱이 하나의 환경을 쓰므로 로그인(`src/auth`)·오류 화면(`src/templates/errors`)에서도 같은 이름으로 닿는다."""
    from .i18n import install_jinja
    install_jinja(state.app.jinja_env)


@bp.app_template_filter("kst")
def _kst_filter(value) -> str:
    """Y1(오너 2026-10-04): 화면 시각은 **한국 시각**으로. 저장값은 UTC ISO(「16:05」가 실제론 01:05였다).
    시간대가 없는 값은 UTC로 읽는다(저장 규약). 못 읽으면 앞 16자 그대로(지어내지 않음).

    12-31 사용성 3차(37): 수집 목록과 같은 모양 「12-30 15:48」 — 올해가 아니면 해를 붙이고(「2025-12-30 15:48」), 「KST」 꼬리는 뗀다
    (같은 시각이 화면마다 다른 모양이었다). 해·꼬리가 다 필요한 자리(저장된 기록 문장)는 `_kst_full`."""
    return _kst_text(value, full=False)


def _kst_full(value) -> str:
    """해와 「KST」 꼬리까지 다 적은 한국 시각 — 「2026-12-04 01:01 KST」."""
    return _kst_text(value, full=True)


def _kst_text(value, *, full: bool) -> str:
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        d = _dt.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return raw[:16].replace("T", " ")
    if d.tzinfo is None:
        d = d.replace(tzinfo=_tz.utc)
    kst = _tz(_td(hours=9))
    k = d.astimezone(kst)
    if full:
        return k.strftime("%Y-%m-%d %H:%M") + " KST"
    return k.strftime("%m-%d %H:%M" if k.year == _dt.now(kst).year else "%Y-%m-%d %H:%M")

# ---------------------------------------------------------------------------
# 인증 stub — Phase 24 OAuth 연결 전까지 환경변수로 제어
# ---------------------------------------------------------------------------
# 기본 ON — 소비자별 로그인/개인화(수집·마켓·소싱처 격리). 끄려면 SELLER_CONSOLE_AUTH=0.
_AUTH_ENABLED = os.getenv("SELLER_CONSOLE_AUTH", "1") == "1"
_ONBOARDING_DISMISS_COOKIE = "seller_onboarding_dismissed"
_ONBOARDING_DISMISS_COOKIE_MAX_AGE = 60 * 60 * 24 * 180


@bp.app_context_processor
def inject_seller_template_flags():
    # v15 i18n: kgp_lang 쿠키(ko|en) 기반 현지화. t('key')로 템플릿에서 사용(영어 1급).
    from .i18n import request_lang, t as _t
    try:
        _lang = request_lang(request)
    except Exception:
        _lang = "ko"
    # F30: 관리자 여부는 **한 곳에서만** 판정한다. 사이드바는 `session['user_role']`만 봤는데,
    #   그건 세 번째 판정기이자 가장 약한 것이었다 — 오너가 구글로 로그인하면 role이 seller라
    #   자기 진단 화면 링크가 **아예 안 보였다**(그리고 F29 게이트는 들어가지도 못하게 막았다).
    #   `is_admin_session`이 정본이고, 거기에 정본 user_id·오너 로그인 이메일이 들어 있다.
    _is_admin = False
    try:
        _is_admin = _is_admin_user()
    except Exception:
        _is_admin = False
    # v34: 개인화 헤더용 내 플랜(로그인 시에만, 경량 — 인메모리/시트 1회 조회)
    _plan = None
    try:
        if session.get("user_id") or session.get("user_email"):
            from . import billing_store
            #   감독 12-09 아침 2: 화면마다 시트를 읽지 않는다 — 기억한 값(`get_account_view`). 요청마다 1.3초가 여기서 나갔다.
            _plan = (billing_store.get_account_view(_seller_id()) or {}).get("plan", "free")
    except Exception:
        _plan = None
    # v81 STEP7: 콘솔 상단 '이번 업데이트' 배너 요약(체인지로그 단일 소스). 실패해도 배너만 생략.
    _cl_banner = None
    try:
        from .changelog import banner_summary
        _cl_banner = banner_summary() or None
    except Exception:
        _cl_banner = None
    # C-F15-A2: **현재 세션 계정**을 모든 콘솔 화면이 알 수 있게 한 곳에서 주입한다.
    #   실측(오너 2026-09-12): PC 콘솔은 대기 0건, 폰 콘솔은 4건이었다 —
    #   단축어 토큰이 **다른 계정**으로 발급돼 있었고 **어느 화면도 그 사실을 말하지 않았다.**
    #   확장 폴러는 PC 계정으로 조회하니 폰 초안을 영영 못 본다(사람은 이유를 알 길이 없다).
    #   C-F17-A4: 폴백이 `user_id`(UUID)였다 — 세션에 이메일이 없으면 화면 머리줄이
    #   「지금 보고 있는 계정 f275b60d-…」라고 말했다. 사람이 못 읽는 값은 안내가 아니다.
    #   이름 짓기는 `account_label` 한 곳에서만 하고, 못 찾으면 **머리줄을 아예 안 그린다**.
    _acct = None
    try:
        from src.auth.account_label import account_label as _al
        #   이름은 로그인 때 세션에 실린다(`establish_session`) — 그리는 자리에서 또 묻지 않는다
        #   (`allow_lookup=False`: 캐시에 있으면 쓰고, 없으면 비운다. 쿼리 0).
        _acct = ((session.get("user_email") or "").strip()
                 or _al(session.get("user_id"), allow_lookup=False) or None)
    except Exception:
        _acct = None
    # F26: 사이드바 「고가수집기 다운로드」가 **어느 화면에서도** 최신 버전을 말해야 한다.
    #   manifest 1회 읽기(경량). 못 읽으면 비우고 — 버전 없는 버튼은 그냥 다운로드 버튼이다.
    _ext_ver = ""
    try:
        _ext_ver = _chrome_extension_version()
    except Exception:
        _ext_ver = ""
    # 순찰 122b(오너 10-26): 「고급 기능」 메뉴는 관리자·유료·직접 켠 사람에게만 — 한 곳(advanced_gate)에서 판정
    _adv = True
    try:
        from .advanced_gate import advanced_visible as _adv_vis
        #   인증을 끈 개발·테스트 모드(SELLER_CONSOLE_AUTH=0)는 전부 보인다 — 운영은 인증 ON이라 게이트가 산다
        _adv = (not _AUTH_ENABLED) or _adv_vis(is_admin=_is_admin, plan=_plan,
                                                sid=_seller_id() if (session.get("user_id") or session.get("user_email")) else "")
    except Exception:
        _adv = False
    _adv_route = False
    try:
        from .advanced_gate import is_advanced_path as _is_adv_path
        _adv_route = _is_adv_path(request.path)
    except Exception:
        _adv_route = False
    owner_ok = not _owner_pool_denied()
    store_ok = not _owner_store_denied()                         # 오너 한 벌짜리 저장소 화면(가격 규칙·소싱처 등록소 …) — 인증 OFF는 늘 True

    def nav_tree():
        from .nav import tree
        from src.utils.app_shell import is_app_request
        rows = tree(request.path, request.query_string.decode("utf-8", errors="replace"),
                    is_admin=_is_admin, owner_ok=owner_ok, store_ok=store_ok, shared=_adv and _viewer_shared(),
                    advanced=_adv, is_app=is_app_request(request), lang=_lang)
        if _lang == "en":           # 영어 모드: 가는 화면이 아직 한국어인 줄에 작은 KO 표(한국어 모드는 손대지 않는다)
            from .i18n import tag_nav
            tag_nav(rows, _endpoint_of_path)
        return rows

    def nav_page_label():
        from .nav import page_label
        return page_label(request.path, request.query_string.decode("utf-8", errors="replace"), _lang)

    return {
        "nav_page_label": nav_page_label,   # 영어 탭 제목 — 메뉴 줄이 숨겨진 화면도 그 메뉴의 영어 이름을 쓴다
        "advanced_visible": _adv,       # 순찰 122b: 사이드바 고급 접이식·숨김 URL 배너가 이 값 하나만 본다
        "advanced_route": _adv_route,
        "is_admin": _is_admin,          # F30: 화면은 이 값 하나만 본다(판정기 셋 금지)
        # Z9: 오너 풀 화면(CS·메시징·B2B·정기구독) 링크 — 막힌 사람에게 403뿐인 죽은 버튼을 보이지 않는다
        "owner_pool_ok": owner_ok,
        # 오너 한 벌짜리 저장소의 버튼·양식·링크 — 닫힌 사람에게 403뿐인 죽은 버튼을 보이지 않는다(`CONSOLE_OWNER_STORE_ENDPOINTS`)
        "owner_store_ok": store_ok,
        "nav_tree": nav_tree,
        # 순찰 43: 오너 도구(등록 파이프) 링크 — 그 화면 입구와 **같은 판정**(정체성 규칙). 부를 때만 잰다(요청 격리가 이미 데운 60초 캐시)
        "viewer_shared": _viewer_shared,
        # 오너 12-04 저녁: WooCommerce 이름 — 오너 자사몰 이름(코가네멀티샵)은 공유 사용자에게만(부를 때만 잰다)
        "woo_label": _woo_label,
        "latest_ext_version": _ext_ver,
        "session_account": _acct,
        "diagnostic_reveal_enabled": os.getenv("DIAGNOSTIC_REVEAL", "0") == "1",
        "sidebar_grouped": os.getenv("SIDEBAR_GROUPED", "1") == "1",
        "brand_name": get_brand_name(),
        "brand_name_ko": get_brand_name_ko(),
        "current_lang": _lang,
        "t": (lambda key, lang=_lang: _t(key, lang)),
        "account_plan": _plan,
        "changelog_banner": _cl_banner,
        "_auth_enabled": _AUTH_ENABLED,
        # True when the full console sidebar should be rendered:
        # • always when auth is OFF (dev/test mode — matches pre-existing behaviour)
        # • when auth is ON and a user session exists
        "_show_console_nav": (not _AUTH_ENABLED) or bool(
            session.get("user_id") or session.get("user_email")
        ),
    }


def _render_seller_page(title: str, body: str, page: str = "dashboard") -> str:
    from markupsafe import Markup

    return render_template_string(
        """
{% extends "_base.html" %}
{% block title %}{{ title }}{% endblock %}
{% block content %}{{ body }}{% endblock %}
        """,
        title=title,
        body=Markup(body),
        page=page,
    )


def _canon_price(d) -> str:
    """v72b STEP1: 정본 가격 단일 소스 — price(정본) → price_original(파생) 순 정규화. 이원화 제거."""
    from src.collectors.collect_sanitize import canonical_price
    d = d or {}
    return canonical_price(d.get("price"), d.get("price_original"))


def _bearer_uid() -> str:
    """앱 v1.1(오너 11-23) — 이 요청만 쓰는 **개인 토큰 신원**(공유 확장 `Authorization: Bearer`).

    세션 쿠키를 만들지 않는다(앱 공유 확장은 쿠키가 없다). `collect_share`가 토큰을 확인한 뒤에만
    **이 요청의 environ**에 싣는다 — `g`는 바깥 앱 컨텍스트가 살아 있으면 요청을 넘어 남는다(전체 스위트에서 실측).
    """
    try:
        return str(request.environ.get("kgp.bearer_uid") or "")
    except Exception:
        return ""


def _check_auth() -> bool:
    """인증 확인. SELLER_CONSOLE_AUTH=1 이면 실제 로그인 세션을 요구한다.

    로그인 시스템(src.auth)이 세션에 user_id/user_email 을 채운다.
    미설정(기본)일 때는 단일 테넌트(오너) 모드로 항상 통과한다.
    """
    if _bearer_uid():
        return True
    if not _AUTH_ENABLED:
        return True
    # F21-3: 인증 구간도 잰다. 여기는 세션 dict만 읽으므로 **0에 가까워야** 정상이다 —
    #   0이라는 사실 자체가 답이다(인증은 느림의 원인이 아니라는 증거).
    from src.utils.perf import perf_block as _pb_auth
    with _pb_auth("auth"):
        try:
            return bool(session.get("user_id") or session.get("user_email"))
        except Exception:
            return False


def _current_user_id() -> str | None:
    """현재 세션의 user_id(또는 user_email)를 반환한다. 없으면 None.

    _check_auth() 통과 후에 호출할 것 — 인증 게이트가 먼저 실행되므로
    이 함수가 반환하는 None은 실제로 인증되지 않은 요청에서만 발생한다.
    """
    if _bearer_uid():
        return _bearer_uid()
    try:
        return session.get("user_id") or session.get("user_email") or None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# 콘솔 로그인 게이트 — `/seller/*`는 **기본이 「로그인 필요」**다(인증 ON일 때). 아래 두 표에 이름이 있는 입구만 예외.
#   새 라우트는 아무것도 안 해도 닫힌다. 뷰 안의 `_check_auth()`는 그대로 둔다(겹).
# ---------------------------------------------------------------------------
#: 로그인 없이 여는 입구 — 엔드포인트 → 이유 한 줄. 셀러 데이터를 보이거나 돈·AI를 쓰는 화면은 여기 올리지 않는다.
CONSOLE_PUBLIC_ENDPOINTS = {
    "seller_console.static": "CSS·JS·아이콘·manifest·sw.js — 로그인 화면이 이 파일들로 그려진다",
    "seller_console.i18n_en_js": "화면 문구 사전(비밀 없음) — 공개 화면도 같은 사전을 부른다",
    "seller_console.bookmarklet_run_js": "임의 쇼핑몰이 <script>로 싣는 추출기(쿠키·토큰 없음, 저장은 /api/v1/collect/* 가 토큰으로 확인)",
    "seller_console.health": "헬스체크 JSON — 상태와 키 개수뿐(값·셀러 데이터 없음)",
    "seller_console.about_page": "소개 글(정적) — 공개 랜딩이 건다",
    "seller_console.onboarding_wizard": "/seller/start — 공개 랜딩이 걸고 첫 단계가 로그인이다(마켓 연결 수는 로그인했을 때만 읽는다)",
    "seller_console.guide_iphone": "아이폰 설치 안내 — 가입·설치 전에 읽는 화면(정적 + 공개 단축어 링크)",
    "seller_console.guide_iphone_use": "아이폰 사용 안내(정적)",
    "seller_console.guide_iphone_photos": "폰에서 사진·옵션 넣기 안내(정적)",
    "seller_console.guide_phone": "옛 주소 → /seller/guide/iphone 이동뿐",
    "seller_console.bookmarklet": "북마클릿 설치 안내(정적) — 공개 단축 주소 /bm/install·수집기 401의 재발급 주소가 여기로 온다. 파일·코드 발급 POST는 닫혀 있다",
    "seller_console.collect_receiver": "북마클릿 수신 화면 — 로그인 여부만 그린다(로그인 화면으로 튕기면 받은 상품이 사라진다). 저장 POST는 닫혀 있다",
    "seller_console.collect_share_in": "아이폰 단축어(쿠키·토큰 없음) — 봉인된 티켓만 만든다(분당 상한 — 적어 보낸 IP와 접속 IP 두 겹). 상품 저장은 로그인 뒤 티켓을 열 때",
}
#: 게이트는 지나가지만 **뷰가 직접** 신원을 확인하는 입구 — 세션 또는 `Authorization: Bearer <개인 토큰>`
#:   (`_share_bearer_auth` → `extension_api._require_token(collect.write)`). 신원이 없으면 뷰가 401/로그인으로 답한다.
CONSOLE_SELF_AUTH_ENDPOINTS = {
    "seller_console.collect_share": "앱 공유 확장·공유 시트 — 미로그인은 받은 글을 next(티켓)에 실어 로그인으로, 앱(JSON)은 401",
    "seller_console.collect_share_inbox": "앱이 읽는 「담는 중」 목록 — 같은 토큰 확인, 없으면 401 JSON",
}


#: 화면이 fetch로 읽는 **JSON GET** 입구 — 게이트 이전에도 미로그인에게 JSON으로 답하던 곳(2026-12-24 origin/main 실측).
#:   `Sec-Fetch-*`를 안 보내는 브라우저(iOS 16.4 이전 사파리·앱 웹뷰)의 폴링이 로그인 화면 HTML을 받지 않게, 헤더와 상관없이 401 JSON.
#:   여기 없는 새 JSON 입구는 아래 헤더 판정으로 간다(최신 브라우저는 그대로 401 JSON).
CONSOLE_JSON_GET_ENDPOINTS = frozenset("seller_console." + n for n in (
    "catalog_count", "collect_auto_enrich_state", "collect_coupang_detail_refresh_poll", "collect_coupang_exposure",
    "collect_coupang_exposure_check", "collect_coupang_name", "collect_detail_plan", "collect_field_loss",
    "collect_history_count", "collect_history_since", "collect_history_upload_markets", "collect_image_audit",
    "collect_image_polish", "collect_images_ko_status", "collect_item_state", "collect_item_timeline",
    "collect_live_fix", "collect_market_status", "collect_ocr_recheck", "collect_photo_fix_bundle",
    "collect_prevalidate_job", "collect_refetch_result", "collect_rep_candidates", "collect_review_status",
    "collect_translate_audit", "collect_translate_status", "collect_upload_job", "glossary_candidates",
    "image_translate_auto_status", "markets_integration_diagnostics", "markets_status", "messaging_log",
    "mobile_coupang_preview", "mobile_item_product", "order_detail", "owner_today_cards_json",
))
#: 화면의 **양식 제출**이 닿는 쓰기 입구 — 게이트 이전에 미로그인을 로그인 화면으로 보내던 곳(같은 실측).
#:   `Sec-Fetch-*`가 없는 브라우저의 양식 제출도 401 JSON 본문이 아니라 로그인 화면으로 간다.
CONSOLE_FORM_POST_ENDPOINTS = frozenset("seller_console." + n for n in (
    "admin_ko_polish", "collect_link_diag_page", "collect_naver_category", "cs_faq", "cs_inbox_respond", "cs_quality",
    "guide_iphone_make", "identity_audit_restore", "image_storage_backfill_now", "settings_markets",
    "settings_naver_notice", "settings_ship_route", "settings_shipping", "sourcing_candidate_approve",
    "sourcing_candidate_publish", "sourcing_candidate_reject", "sourcing_candidates_bulk_approve",
    "sourcing_my_sources", "sourcing_register_pipe", "sourcing_reject_watch", "sourcing_watches_add",
    "sourcing_watches_delete", "sourcing_watches_run",
))


def _gate_wants_json() -> bool:
    """막을 때 무엇으로 답할까 — 화면 이동이면 로그인 화면, 그 밖(fetch·XHR·JSON·양식 아닌 쓰기)은 401 JSON."""
    h = request.headers
    ep = request.endpoint or ""
    scripted = bool(request.is_json or h.get("X-Requested-With", "") == "XMLHttpRequest")
    if request.method not in ("GET", "HEAD"):
        if h.get("Sec-Fetch-Mode", "") == "navigate":           # 브라우저 양식 제출(화면 이동)은 로그인 화면으로
            return False
        if h.get("Sec-Fetch-Mode") or h.get("Sec-Fetch-Dest") or scripted:
            return True
        return ep not in CONSOLE_FORM_POST_ENDPOINTS             # Sec-Fetch 없는 브라우저 — 양식 입구만 로그인 화면으로
    if h.get("X-KGP-Nav") == "1":                                # 본문만 갈아 끼우는 화면 전환 — 화면이다
        return False
    if ep in CONSOLE_JSON_GET_ENDPOINTS:
        return True
    accept = str(h.get("Accept", "") or "").lower()
    return bool(scripted or h.get("Sec-Fetch-Dest", "") == "empty"
                or ("application/json" in accept and "text/html" not in accept))


def _gate_login_next() -> str:
    """로그인한 뒤 돌아올 곳. 화면(GET)은 그 주소, 양식 제출은 **그 양식이 있던 화면** — POST 전용 주소로 돌아가면 405다."""
    if request.method in ("GET", "HEAD"):
        return request.full_path.rstrip("?")
    try:
        ref = urlparse(request.referrer or "")
        if ref.path.startswith("/seller/") and (not ref.netloc or ref.netloc == request.host):
            return ref.path + (("?" + ref.query) if ref.query else "")
    except ValueError:
        pass
    return "/seller/"


def console_login_gate():
    """인증 ON인데 신원(세션)이 없는 `/seller/*` 요청을 뷰에 닿기 전에 돌려보낸다. 통과면 None."""
    if not _AUTH_ENABLED or request.method == "OPTIONS":         # 인증 OFF(개발·테스트)·preflight는 예전 그대로
        return None
    ep = request.endpoint or ""
    if ep in CONSOLE_PUBLIC_ENDPOINTS or ep in CONSOLE_SELF_AUTH_ENDPOINTS:
        return None
    if _check_auth():
        return None
    if _gate_wants_json():
        from .i18n import tr
        return jsonify({"ok": False, "error": tr("로그인이 필요합니다."), "login": "/auth/login"}), 401
    return redirect(url_for("auth.login", next=_gate_login_next()))


bp.before_request(console_login_gate)


#: 오너 한 사람의 저장소(셀러 번호 칸이 없는 시트·파일 한 벌)를 읽거나 쓰는 입구 — 공유 사용자(오너·관리자 계정 번호·가족)만.
#:   셀러별 저장소가 생기기 전까지 다른 셀러에게는 닫는다(화면 = 「이 화면은 열 수 없어요」 403, fetch·쓰기 = 403 JSON).
#:   신원 없는 요청(인증 꺼진 개발·서버 자신)은 예전 그대로 지나간다 — `_owner_pool_denied()`와 같은 판정.
_OWNER_STORE_MY_SOURCES = "소싱처 등록소 — 시트 `my_sources` 한 벌(셀러 칸 없음)"
_OWNER_STORE_PRICING = "가격 변동 이력 — 시트 가격 이력 한 벌"
_OWNER_STORE_WATCH = "관심 상품·수집 대기 — 시트 `sourcing_watches` 한 벌과 서버 한 벌짜리 후보 줄(셀러 칸 없음)"
CONSOLE_OWNER_STORE_ENDPOINTS = {
    "seller_console.sourcing_registry_recollect": _OWNER_STORE_MY_SOURCES,
    "seller_console.sourcing_my_sources_diagnose": _OWNER_STORE_MY_SOURCES,
    "seller_console.pricing_history": _OWNER_STORE_PRICING,
    "seller_console.pricing_history_rollback": _OWNER_STORE_PRICING,
    "seller_console.sourcing_watches": _OWNER_STORE_WATCH,
    "seller_console.sourcing_watches_add": _OWNER_STORE_WATCH,
    "seller_console.sourcing_watches_delete": _OWNER_STORE_WATCH,
    "seller_console.sourcing_watches_run": _OWNER_STORE_WATCH,
    "seller_console.sourcing_candidates": _OWNER_STORE_WATCH,
    "seller_console.sourcing_candidate_approve": _OWNER_STORE_WATCH,
    "seller_console.sourcing_candidate_reject": _OWNER_STORE_WATCH,
    "seller_console.sourcing_candidates_bulk_approve": _OWNER_STORE_WATCH,
    "seller_console.sourcing_candidate_publish": _OWNER_STORE_WATCH,
    "seller_console.ai_budget": "서버 한 벌짜리 AI 지출 장부(시트 `ai_spend`) — 오너의 지출이다",
    "seller_console.collect_save": "수집 결과를 오너 카탈로그 시트에 적는다(셀러 칸 없음) — 셀러의 저장은 수집 이력(`/collect/preview` save)이 한다",
}


def console_owner_store_gate():
    """오너 저장소 입구(위 표)에 공유 사용자가 아닌 로그인 셀러가 오면 뷰에 닿기 전에 403. 통과면 None."""
    if (request.endpoint or "") not in CONSOLE_OWNER_STORE_ENDPOINTS or not _owner_store_denied():
        return None
    if _gate_wants_json():
        return jsonify({"ok": False, "error": "이 계정에서는 쓸 수 없는 기능이에요.", "hint": _forbidden_hint()}), 403
    abort(403)


bp.before_request(console_owner_store_gate)


def _owner_store_denied() -> bool:
    """오너 한 벌짜리 저장소(위 표)를 이 요청에 닫을까.

    - 인증 OFF(개발·테스트·화면 비교): 아니오 — 이 닫힘은 인증 ON에서만 산다(예전 그대로).
    - 인증 ON인데 신원이 없다: 예 — 로그인 게이트가 먼저 막지만, 뚫려도 오너 저장소는 닫는다.
    - 로그인한 사람: 공유 사용자(오너·관리자 계정 번호·가족)가 아니면 예(`_owner_pool_denied()`와 같은 판정).
    """
    if not _AUTH_ENABLED:
        return False
    if not _check_auth():
        return True
    return _owner_pool_denied()


def _owner_store_rows(read):
    """오너 저장소 목록을 화면에 끼워 넣을 때 — 공유 사용자가 아니면 읽지 않고 빈 목록."""
    return [] if _owner_store_denied() else read()


def _own_store_owner() -> str:
    """셀러 자기 저장소를 다룰 사람의 번호. 공유 사용자·인증 OFF면 빈 값(= 오너 시트)."""
    if not _owner_store_denied():
        return ""
    if _no_seller_identity():
        abort(403)
    return _seller_id()


_own_sources_owner = _own_store_owner
_own_pricing_rules_owner = _own_store_owner


def _my_source_rows(read_owner):
    """화면에 보일 소싱처 줄 — 공유 사용자는 오너 등록소, 그 밖의 셀러는 자기 목록만."""
    owner = _own_sources_owner()
    if not owner:
        return read_owner()
    from . import own_sources
    return own_sources.rows(owner)


def _no_seller_identity() -> bool:
    """인증 ON인데 셀러 신원이 없다(`_seller_id()`가 서버 기본값) — 오너 서버 자격으로 흘러가면 안 되는 상태."""
    return bool(_AUTH_ENABLED) and _seller_id() in ("", "default")


def _cs_role_allowed() -> bool:
    role = (session.get("user_role") or "").strip().lower()
    if role and role not in {"admin", "seller"}:
        return False
    # Z9(2026-10-07): CS 인박스는 **오너 마켓 구매자 문의**(연락처 포함)·오너 채널 답장이다 — 공유 사용자만.
    if _owner_pool_denied():
        return False
    if not _AUTH_ENABLED:
        return True
    return role in {"admin", "seller"}


def _owner_pool_denied() -> bool:
    """Z9: 오너 풀 데이터(CS 인박스·메시징 로그·B2B 신청·정기구독)를 볼 수 없는 사람인가.

    주문 범위(Z7 `orders.scope.current_viewer`)와 같은 판정 — 로그인 신원이 있고 공유 사용자
    (관리자 · `FAMILY_EMAILS`)가 아니면 True. 신원이 없으면(크론·인증 꺼진 개발) 서버 자신이라 False.
    판정이 깨지면 닫는다."""
    try:
        from .orders.scope import current_viewer
        v = current_viewer()
        return v is not None and not v.shared
    except Exception as exc:
        logger.warning("오너 풀 범위 판정 실패 — 닫음: %s", exc)
        return True


def _forbidden_hint() -> str:
    """순찰 57(오너 2026-10-23 「403 힌트」): 왜 막혔는지 한 줄 — 공유 판정은 **로그인 계정 번호** 기준이라, 오너가 본인 다른 로그인으로
    들어왔을 때 무엇을 알려 주면 되는지. 계정 번호는 앞 8자리만(본인 화면에만) · 설정 이름·값은 안 보인다."""
    try:
        from .market_pick import owner_contact_hint
        return owner_contact_hint()
    except Exception:                                            # noqa: BLE001
        return ""


@bp.errorhandler(InboxStorageError)
def _inbox_unavailable(_err):
    """문의 원장 장애를 빈 목록이나 0건 통계로 표시하지 않는다."""
    return render_template("cs_inbox.html", page="cs_bot", unavailable=True), 503


@bp.errorhandler(403)
def _seller_forbidden(_err):
    """Z9: 콘솔 403은 한국어 안내로 — 영문 서버 기본 문구(「Forbidden … read-protected」)를 보이지 않는다."""
    hint = _forbidden_hint()
    if request.accept_mimetypes.best == "application/json" or request.is_json:
        return jsonify({"ok": False, "error": "이 계정에서는 볼 수 없는 화면이에요.", "hint": hint}), 403
    from markupsafe import escape as _esc
    # 12-30 사용성 2차 48: 폰에는 왼쪽 메뉴가 없다 · 안쪽 낱말(오너 마켓 계정·공유 목록)은 쓰지 않는다 · 계정 번호 안내는 「자세히」 안에.
    code = ""
    if hint:
        try:
            from .market_pick import session_identity
            code = str(session_identity() or "")[:8]
        except Exception:                                        # noqa: BLE001
            code = ""
    more = (f"<details class='fb-more' data-role='forbidden-hint'><summary>자세히</summary>"
            f"<p>운영자와 함께 쓰는 계정인데 이 화면이 보이면, 계정 번호 앞 8자리 <strong>{_esc(code)}</strong>를 운영자에게 알려 주세요. "
            "운영자가 등록하면 바로 열려요.</p></details>") if code else ""
    body = ('<div class="pc-status" data-role="forbidden"><h1 class="pc-h2">이 화면은 열 수 없어요</h1>'
            "<p>이 화면은 운영자와 함께 쓰는 계정만 볼 수 있어요. "
            "내 상품과 주문은 메뉴에서 그대로 쓸 수 있어요.</p>"
            + more
            + "<p><a class='btn btn-primary' href='/seller/'>홈으로</a></p></div>")
    return _render_seller_page("열 수 없는 화면", body, page="forbidden"), 403


def _owner_pool_gate(json_resp: bool = False):
    """Z9: 오너 풀 화면·API 입구. 통과면 None, 막히면 응답(로그인 없음 → 로그인/401, 공유 아님 → 403)."""
    from .i18n import tr                                     # 영어 화면이 부른 JSON 호출만 옮긴다(그 밖엔 받은 글자 그대로)
    if not _check_auth():
        if json_resp:
            return jsonify({"ok": False, "error": tr("로그인이 필요합니다.")}), 401
        return redirect(url_for("auth.login", next=request.full_path))
    if _owner_pool_denied():
        if json_resp:
            return jsonify({"ok": False, "error": "이 계정에서는 볼 수 없는 화면이에요.", "hint": _forbidden_hint()}), 403
        abort(403)
    return None


def _infer_customer_identity(msg) -> dict[str, str]:
    if not msg:
        return {}
    raw = f"{msg.customer_id or ''} {msg.body or ''}"[:1000]
    email_match = re.search(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,255}\.[A-Za-z]{2,24}", raw)
    phone_match = re.search(r"\+?\d[\d\-\s]{7,20}\d", raw)
    return {
        "name": msg.customer_name or "",
        "email": email_match.group(0) if email_match else "",
        "phone": re.sub(r"[\s\-]", "", phone_match.group(0)) if phone_match else "",
    }


def _find_cross_channel_messages(messages: list, identity: dict[str, str]) -> list:
    if not identity:
        return []
    out = []
    for row in messages:
        if not row:
            continue
        if identity.get("name") and row.customer_name == identity["name"]:
            out.append(row.channel)
            continue
        raw = f"{row.customer_id or ''} {row.body or ''}"
        if identity.get("email") and identity["email"] in raw:
            out.append(row.channel)
            continue
        if identity.get("phone") and identity["phone"] in re.sub(r"[\s\-]", "", raw):
            out.append(row.channel)
    uniq = []
    for ch in out:
        if ch not in uniq:
            uniq.append(ch)
    return uniq


# ---------------------------------------------------------------------------
# 헬퍼 — graceful import
# ---------------------------------------------------------------------------

def _get_widgets(seller_id=None, seller_ids=None) -> list:
    """위젯 데이터 목록 조회 (graceful import). seller_id/식별자집합으로 KPI 셀러 격리."""
    try:
        from .widgets import build_all_widgets
        return build_all_widgets(seller_id, seller_ids)
    except Exception as exc:
        logger.warning("위젯 로드 실패: %s", exc)
        return []


def _draft_is_meaningful(draft: Optional[dict]) -> bool:
    """수집 결과가 실데이터로 쓸 만한지 판단.

    제목·가격·이미지 중 하나라도 실제로 있으면 True (목업 폴백 방지용).
    """
    if not draft:
        return False
    title = (draft.get("title") or draft.get("title_en") or draft.get("title_ko") or "")
    if title and str(title).strip():
        return True
    if draft.get("price") or draft.get("price_original"):
        return True
    if draft.get("images"):
        return True
    return False


def _scraped_to_draft(scraped) -> dict:
    """UniversalScraper.ScrapedProduct → collect_preview draft 형식으로 변환."""
    options = []
    for opt in (getattr(scraped, "options", None) or []):
        if not isinstance(opt, dict):
            continue
        name = (opt.get("name") or "").strip()
        if not name:
            continue
        if isinstance(opt.get("values"), list):
            values = [str(v) for v in opt["values"] if v]
        elif opt.get("value"):
            values = [str(opt["value"])]
        else:
            values = []
        options.append({"name": name, "values": values})

    title = scraped.title or ""
    method = scraped.extraction_method or "heuristic"
    return {
        "url": scraped.source_url,
        "source": f"universal_{method}",
        "title": title,
        "title_en": title,
        "title_ko": title,
        "description": scraped.description or "",
        "images": list(scraped.images or []),
        "price": str(scraped.price) if scraped.price is not None else None,
        "price_original": float(scraped.price) if scraped.price is not None else 0.0,
        "currency": scraped.currency or "USD",
        "brand": scraped.brand or "",
        "specs": list(getattr(scraped, "specs", None) or []),   # 원산지 등 실측 소스(③ 배선)
        "sku": scraped.sku or "",
        "category": "",
        "options": options,
        "in_stock": scraped.in_stock,
        "confidence": scraped.confidence,
        "extraction_method": method,
        "is_mock": False,
        "adapter_used": "universal_scraper",
    }


def _translate_draft(draft: dict) -> dict:
    """수집 draft에 한국어 번역(title_ko/description_ko)·마켓 카피를 채운다.

    번역 키(OPENAI/DEEPL) 미설정·실패 시 원문 유지(목업 생성 안 함).
    """
    title = (draft.get("title") or draft.get("title_en") or "").strip()
    description = (draft.get("description") or "").strip()
    if not title and not description:
        return draft
    try:
        from .ai.translator import AITranslator

        tr = AITranslator().translate_product({"title": title, "description": description})
        provider = tr.get("provider", "stub")
        draft["title_ko"] = (tr.get("title_ko") or "").strip() or title
        draft["description_ko"] = (tr.get("description_ko") or "").strip() or description
        draft["translation_provider"] = provider
        # 실 번역기일 때만 마켓 카피 노출 (stub/fallback의 더미 카피는 숨김)
        if provider not in ("stub", "openai-fallback", "deepl-fallback"):
            draft["marketplace_copy"] = {
                "coupang": tr.get("copy_coupang"),
                "smartstore": tr.get("copy_smartstore"),
                "11st": tr.get("copy_11st"),
            }
    except Exception as exc:
        logger.warning("번역 실패, 원문 유지: %s", exc)
        draft.setdefault("title_ko", title)
        draft.setdefault("translation_provider", "none")
    return draft


def _collect_real_draft(url: str, translate: bool = True) -> Optional[dict]:
    """실 수집 파이프라인 (Phase 200 — 목업 제거).

    1) 도메인별 dispatcher (Amazon/Rakuten/Alo/Lululemon/OG·JSON-LD)
    2) 범용 스크래퍼 (JSON-LD/OG/Microdata/Heuristic + 옵션·색상)
    3) (옵션) 한국어 번역

    실데이터를 못 얻으면 None 반환 — 호출부에서 정직한 에러로 처리(목업 금지).
    """
    # C-F8: **타오바오는 여기서 멈춘다.** 가드를 호출부마다 두었더니 입구가 늘 때마다 새어 나갔다
    #   (실측: 미리보기·텔레그램·벌크잡·관리자 — 「요청 0」이 서 있던 곳은 두 입구뿐이었다).
    #   서버가 타오바오를 못 읽는 건 **어느 입구에서 부르든 같다** → 코어에 둔다.
    #   반환 None = "자동 추출 못 함"이고, 호출부는 이미 그걸 정직하게 다룬다(목업 금지 규율).
    from src.collectors.share_text import is_taobao_family as _is_tb
    if _is_tb(url):
        # C-F12-B: 상세 페이지는 여전히 못 읽는다(로그인 벽·실측 불변). 그렇다고 **None**을
        #   주면 호출부가 「수집 실패(실데이터 못 얻음)」이라 적는데, tmall 풀링크에는
        #   **상품번호가 URL에 박혀 있다** — 못 얻은 게 아니라 안 본 것이었다.
        #   그래서 있는 것만 담은 **부분 초안**을 준다(저장은 호출부 몫, 검수표는 저장 0).
        from src.collectors.share_collect import partial_draft_for_taobao
        _pd = partial_draft_for_taobao(url)
        if _pd:
            logger.info("수집 코어: 타오바오 부분 초안 — 상품번호=%s 가격=%s (%s)",
                        _pd.get("site_item_id"), _pd.get("price") or "-", url[:80])
            return _pd
        logger.info("수집 코어: 타오바오 상세는 서버에서 못 읽는다 — 요청 생략 (%s)", url[:80])
        return None

    draft: Optional[dict] = None
    source: Optional[str] = None
    warnings: list = []

    # 0) Z4(오너 2026-10-04): 브랜드 공식몰(등록 수집기 없는 도메인)의 `/products/<handle>` → Shopify JSON 먼저.
    try:
        from src.collectors.adapters.shopify_generic import NotShopify, ShopifyGenericAdapter, looks_like_shopify_product
        from urllib.parse import urlparse as _urlparse
        from src.seller_console.collectors.dispatcher import DOMAIN_MAP as _DM
        _host = (_urlparse(url).netloc or "").lower().removeprefix("www.")
        if looks_like_shopify_product(url) and not any(_host == d or _host.endswith("." + d) for d in _DM):
            try:
                _sp = ShopifyGenericAdapter().fetch(url)
                cand = _scraped_to_draft(_sp)
                cand["skus"] = list((_sp.raw_meta or {}).get("skus") or [])
                cand["options"] = list(_sp.options or [])
                # 상품 JSON엔 가게 통화가 없다 — USD로 짐작하지 않는다(v42 1-1 규칙). 화면이 「통화 확인」으로 말한다.
                cand["currency"] = ""
                cand["price_status"] = "needs_check"
                warnings.append("가게가 통화를 알려 주지 않았어요 — 가게 통화를 확인해 주세요")
                if _draft_is_meaningful(cand):
                    draft, source = cand, "shopify-json"
            except NotShopify as exc:
                logger.info("Shopify 아님(%s) — 다음 수집기로: %s", exc, url[:80])
    except Exception as exc:
        logger.debug("Shopify 수집 실패: %s", exc)

    # 1) 도메인 dispatcher
    try:
        if draft is not None:
            raise StopIteration                              # Shopify JSON으로 이미 채웠다
        from src.seller_console.collectors.dispatcher import collect as dispatcher_collect

        result = dispatcher_collect(url)
        if result.success:
            cand = result.to_dict()
            cand.update({
                "title_en": result.title or "",
                "title_ko": result.title or "",
                "price_original": float(result.price) if result.price else 0.0,
                "is_mock": False,
                "adapter_used": result.source,
            })
            if _draft_is_meaningful(cand):
                draft = cand
                source = result.source
                warnings = list(result.warnings or [])
    except StopIteration:
        pass
    except Exception as exc:
        logger.debug("dispatcher 수집 실패: %s", exc)

    # 2) 범용 스크래퍼 폴백
    if draft is None:
        try:
            from src.collectors.universal_scraper import UniversalScraper

            scraped = UniversalScraper().fetch(url)
            cand = _scraped_to_draft(scraped)
            if _draft_is_meaningful(cand):
                draft = cand
                source = cand["source"]
                if scraped.confidence < 0.5:
                    warnings.append("자동 추출 신뢰도가 낮습니다. 제목·가격·이미지를 확인·수정하세요.")
        except Exception as exc:
            logger.debug("universal_scraper 수집 실패: %s", exc)

    if draft is None:
        return None

    draft["source"] = source or draft.get("source") or "unknown"
    draft["warnings"] = warnings
    draft.setdefault("title_ko", draft.get("title") or draft.get("title_en") or "")
    if translate:
        draft = _translate_draft(draft)
    # v39 D: 소스 미치환 플레이스홀더 토큰({REGION_NAME...} 등)을 사용자 노출 필드에서 제거(가짜값 금지).
    try:
        from src.collectors.universal_scraper import strip_placeholder_tokens as _strip_ph
        for _k in ("title", "title_en", "title_ko", "description", "description_ko"):
            if draft.get(_k):
                draft[_k] = _strip_ph(draft[_k])
    except Exception:
        pass
    return draft


def _get_upload_dispatcher():
    """UploadDispatcher 인스턴스 반환 (graceful import)."""
    try:
        from .upload_dispatcher import UploadDispatcher
        return UploadDispatcher()
    except Exception as exc:
        logger.warning("UploadDispatcher 로드 실패: %s", exc)
        return None


_KEYWORD_PERIOD_LABELS = {"month": "월간"}


def _scrub_infra(text: str) -> str:
    """오류 문장에서 **인프라 흔적**을 지운다 — 세척기 정본은 `src/utils/redact`.

    F31: 같은 세척기가 세 군데로 늘어날 참이라 한 곳으로 합쳤다.
    여기는 이름만 남겨 호출부를 안 건드린다(재구현 0).
    """
    from src.utils.redact import scrub_infra
    return scrub_infra(text)


def _is_admin_user() -> bool:
    try:
        from src.auth.admin_resolver import is_admin_session
        admin_ok, _ = is_admin_session(session)
        return bool(admin_ok)
    except Exception:
        return (session.get("user_role") or "").strip().lower() == "admin"


def _plain_seller_view() -> bool:
    """로그인한 일반 판매자의 화면인가 — 관리자와 요청 밖(시험·크론)은 아니다. 내부 표기를 가릴 때 쓴다."""
    try:
        from flask import has_request_context
        return has_request_context() and bool(session.get("user_id")) and not _is_admin_user()
    except Exception:
        return False


_PV_FAIL_SELLER = "검증 못 함 — 잠시 뒤 다시 확인해 주세요"
_UPLOAD_FAIL_SELLER = "등록 결과를 확인하지 못했어요. 다시 등록하기 전에 마켓에서 먼저 확인해 주세요."


def _for_seller(seller_msg: str, raw: str = "") -> str:
    """보는 사람에 맞는 실패 문장 — 일반 판매자에게는 풀어 쓴 문장, 관리자와 요청 밖에는 원문(raw).

    원문(예외 이름·설정 이름)은 부르는 쪽이 로그에 남긴다. 여기는 화면에 나갈 글만 고른다.
    """
    return seller_msg if (_plain_seller_view() or not raw) else raw


def _parse_keywords(raw: str | None) -> list[str]:
    keywords = []
    for chunk in (raw or "").replace("\n", ",").split(","):
        kw = chunk.strip()
        if kw and kw not in keywords:
            keywords.append(kw)
    return keywords[:10]


def _keyword_context(keywords, *, include_shopping=True):
    from src.ads.keyword_optimizer import get_keyword_metrics, keyword_optimizer_stats

    metrics = get_keyword_metrics(keywords, include_shopping=include_shopping)
    return {
        "query_text": ", ".join(keywords),
        "rows": [{"keyword": m.keyword, "search_volume": m.monthly_search,
                  "product_count": m.product_count} for m in metrics],
        **keyword_optimizer_stats(),
    }


def _sourcing_search_links(query: str) -> "list[dict[str, str]]":
    """국내 상품명/키워드를 소싱처(타오바오/1688/알리/테무/아마존)에서 바로 검색하는 딥링크.

    실제 검색 URL로 연결한다(가짜 상품 카드 날조 금지). 사용자가 그 사이트에서
    크롬 확장 '고가수집기'로 바로 수집할 수 있다.
    """
    q = quote_plus((query or "").strip())
    if not q:
        return []
    # v34: 단일 버튼 마켓만(아마존은 국가 선택이라 템플릿 드롭다운). 이모지 0.
    return [
        {"name": "타오바오", "url": f"https://s.taobao.com/search?q={q}"},
        {"name": "1688", "url": f"https://s.1688.com/selloffer/offer_search.htm?keywords={q}"},
        {"name": "알리익스프레스", "url": f"https://www.aliexpress.com/wholesale?SearchText={q}"},
        {"name": "테무", "url": f"https://www.temu.com/search_result.html?search_key={q}"},
    ]


# v34 P1: 아마존 국가별 검색 도메인(주요국부터) — 소싱 카드 '아마존에서 검색' 드롭다운.
_AMAZON_SEARCH_COUNTRIES = [
    {"name": "미국", "tld": "com", "currency": "USD"},
    {"name": "일본", "tld": "co.jp", "currency": "JPY"},
    {"name": "영국", "tld": "co.uk", "currency": "GBP"},
    {"name": "독일", "tld": "de", "currency": "EUR"},
    {"name": "프랑스", "tld": "fr", "currency": "EUR"},
    {"name": "캐나다", "tld": "ca", "currency": "CAD"},
    {"name": "호주", "tld": "com.au", "currency": "AUD"},
    {"name": "싱가포르", "tld": "sg", "currency": "SGD"},
    {"name": "멕시코", "tld": "com.mx", "currency": "MXN"},
    {"name": "인도", "tld": "in", "currency": "INR"},
]


def _build_sourcing_analysis(domestic_products: "list[dict[str, Any]]",
                             keyword_context: "dict[str, Any] | None",
                             keyword: str,
                             domestic_total: "int | None" = None) -> "dict[str, Any]":
    """소싱 분석 패널 — 계산 가능한 것만 실데이터, 불가하면 None('데이터 없음').

    날조 금지: 해외직구 비율·리뷰 지수 등 우리가 계산 못 하는 지표는 None으로 두고
    템플릿이 '데이터 없음'으로 표시한다. domestic_total = 네이버 '검색' API 전국 결과 수(실데이터).
    """
    metrics: "list[dict[str, Any]]" = []
    products = domestic_products or []
    prices = [p["price"] for p in products if isinstance(p.get("price"), int) and p["price"] > 0]

    # 전국 검색 결과 수(네이버 쇼핑 '검색' API total — 시장 규모/노출량 실데이터)
    metrics.append({"label": "국내 검색 결과 수",
                    "value": (f"{domestic_total:,}개" if isinstance(domestic_total, int) and domestic_total > 0 else None),
                    "note": "네이버 쇼핑 전국 검색"})
    # 국내 판매 상품 수(이번 조회 표본)
    metrics.append({"label": "국내 판매 상품 수", "value": (f"{len(products)}개" if products else None),
                    "note": "네이버 쇼핑 검색 결과"})
    # 최저가 / 평균가(실데이터 계산)
    metrics.append({"label": "국내 최저가", "value": (f"₩{min(prices):,}" if prices else None), "note": "검색 결과 기준"})
    metrics.append({"label": "국내 평균가", "value": (f"₩{round(sum(prices) / len(prices)):,}" if prices else None), "note": "검색 결과 기준"})
    # 판매처(쇼핑몰) 수 — 검색 결과의 고유 몰 수 = 경쟁 강도 실데이터 신호
    _malls = {(p.get("mall") or "").strip() for p in products if (p.get("mall") or "").strip()}
    metrics.append({"label": "판매처(쇼핑몰) 수", "value": (f"{len(_malls)}곳" if _malls else None),
                    "note": "검색 결과 기준"})

    row = next((r for r in (keyword_context or {}).get("rows", [])
                if r["keyword"].casefold() == keyword.strip().casefold()), {})
    volume = row.get("search_volume")
    metrics.append({"label": "월 검색량", "value": f"{volume:,}" if volume is not None else None,
                    "note": "네이버 검색광고"})

    # 우리가 계산 못 하는 지표(날조 금지 → 데이터 없음)
    for label in ("해외직구 비율", "리뷰 지수", "실구매 리뷰"):
        metrics.append({"label": label, "value": None, "note": "데이터 연동 전"})

    return {"metrics": metrics, "has_any": any(m["value"] is not None for m in metrics)}


def _build_sourcing_recommendations(
    *,
    keyword: str,
    keyword_context: "dict[str, Any] | None" = None,
    discovery_candidates: "list[dict[str, Any]] | None" = None,
    queue_candidates: "list[Any] | None" = None,
) -> list[dict[str, Any]]:
    keyword_context = keyword_context or {}
    discovery_candidates = discovery_candidates or []
    queue_candidates = queue_candidates or []
    recommendations: list[dict[str, Any]] = []
    keyword_lower = (keyword or "").strip().lower()

    for row in keyword_context.get("rows", [])[:3]:
        kw = row["keyword"]
        volume = row.get("search_volume")
        if volume is not None:
            recommendations.append({
                "title": kw, "source": "네이버 검색광고", "reason": f"월 검색량 {volume:,}회",
                "margin_hint": "", "cta_href": f"/seller/keywords?q={quote_plus(kw)}",
                "cta_label": "검색어 흐름 보기",
                "secondary_href": f"/seller/sourcing?keyword={quote_plus(kw)}",
                "secondary_label": "국내 상품 보기",
            })

    # 화면에 그대로 나가는 글이다 — 내부 상태값(pending 등)과 영어 이름은 우리말로 바꿔 적는다.
    status_ko = {"pending": "검토 전", "approved": "승인됨", "rejected": "제외됨",
                 "listed": "등록됨", "registered": "등록됨", "ignored": "제외됨"}

    def _status_note(raw: Any) -> str:
        """상태를 아는 값이면 「(검토 전)」처럼, 모르는 값이면 비운다(모르는 것을 지어 적지 않는다)."""
        label = status_ko.get(str(getattr(raw, "value", raw) or "").strip().lower())
        return f"({label})" if label else ""

    for item in queue_candidates[:5]:
        name = str(getattr(item, "product_name", "") or "")
        if keyword_lower and keyword_lower not in name.lower():
            continue
        margin = float(getattr(item, "estimated_margin_pct", 0.0) or 0.0)
        recommendations.append(
            {
                "title": name or "후보 상품",
                "source": "수집 대기목록",
                "reason": f"담아 둔 소싱 후보{_status_note(getattr(item, 'status', 'pending'))} · 바로 승인·등록할 수 있습니다",
                "margin_hint": f"예상 마진 {margin:.1f}% · 출처 {getattr(item, 'platform', '-')}",
                "cta_href": f"/seller/sourcing/candidates?status={quote_plus(str(getattr(item, 'status', 'pending')))}",
                "cta_label": "대기목록에서 처리",
                "secondary_href": getattr(item, "product_url", "") or "/seller/sourcing/candidates",
                "secondary_label": "원본 보기",
            }
        )

    for cand in discovery_candidates[:6]:
        domain = (cand.get("domain") or "").strip()
        if not domain:
            continue
        if keyword_lower and keyword_lower not in (cand.get("keyword", "") or "").lower():
            continue
        status = (cand.get("status") or "pending").strip()
        recommendations.append(
            {
                "title": domain,
                "source": "새 소싱처 후보",
                "reason": f"새로 찾은 쇼핑몰{_status_note(status)} · 키워드: {cand.get('keyword') or '-'}",
                "margin_hint": "마진 계산기와 수집 대기목록에서 이어서 검토해 보세요",
                "cta_href": f"/seller/collect?url={quote_plus(f'https://{domain}')}",
                "cta_label": "원클릭 수집",
                "secondary_href": "/seller/discovery",
                "secondary_label": "소싱처 후보 관리",
            }
        )

    # 중복 제거(제목 기준) + 최대 12개
    unique: list[dict[str, Any]] = []
    seen_titles: set[str] = set()
    for rec in recommendations:
        title = rec.get("title") or ""
        if title in seen_titles:
            continue
        seen_titles.add(title)
        unique.append(rec)
        if len(unique) >= 12:
            break
    return unique


def _register_discovery_candidate_from_collection(url: str, keyword_hint: str = "") -> None:
    try:
        from flask import has_request_context
        if has_request_context() and _owner_store_denied():
            if _no_seller_identity():
                return
            from . import own_discovery
            own_discovery.OwnDiscoveryScout(_seller_id()).add_candidate(
                url, source_keyword=keyword_hint, source="manual_collect",
            )
            return
        from src.discovery.scout import register_collected_domain_candidate
        register_collected_domain_candidate(
            url,
            keyword=keyword_hint,
            source="manual_collect",
        )
    except Exception as exc:
        logger.debug("Discovery 자동 후보 등록 스킵: %s", exc)


# ---------------------------------------------------------------------------
# 라우트
# ---------------------------------------------------------------------------

def _build_dashboard_home_context(widgets: list[dict[str, Any]], dismissed: bool = False) -> dict[str, Any]:
    """통합 대시보드 홈 렌더링에 필요한 안전한 컨텍스트를 구성한다."""
    def _to_int(value: Any, default: int = 0) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    def _to_float(value: Any) -> float | None:
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def _trend(delta: Any) -> dict[str, str]:
        amount = _to_float(delta)
        if amount is None:
            return {"label": "전일 대비 데이터 없음", "direction": "neutral", "icon": "bi-dash"}
        if amount > 0:
            return {"label": f"전일 대비 +{amount:g}", "direction": "up", "icon": "bi-arrow-up-right"}
        if amount < 0:
            return {"label": f"전일 대비 {amount:g}", "direction": "down", "icon": "bi-arrow-down-right"}
        return {"label": "전일 대비 변동 없음", "direction": "neutral", "icon": "bi-arrow-left-right"}

    kpi_data = {}
    queue_data = {}
    market_data = {}
    fx_data = {}
    orders_data = {}
    alerts_data = {}
    for widget in widgets or []:
        widget_type = widget.get("type")
        data = widget.get("data") or {}
        if widget_type == "kpi":
            kpi_data = data
        elif widget_type == "queue":
            queue_data = data
        elif widget_type == "market_status":
            market_data = data
        elif widget_type == "fx":
            fx_data = data
        elif widget_type == "orders_kpi":
            orders_data = data
        elif widget_type == "alerts":
            alerts_data = data

    market_rows = market_data.get("markets") or []
    market_by_key: dict[str, dict[str, Any]] = {}
    for row in market_rows:
        if not isinstance(row, dict):
            continue
        key = str(row.get("market") or row.get("id") or row.get("code") or "").strip().lower()
        if key:
            market_by_key[key] = row

    market_name_map = {
        "coupang": "쿠팡",
        "smartstore": "스마트스토어",
        "woocommerce": "WooCommerce",
        "selfmall": "자체몰",
        "naver": "네이버",
    }
    preferred_market_keys = list(market_name_map.keys())
    extra_market_keys = [k for k in market_by_key.keys() if k not in preferred_market_keys]
    market_keys = preferred_market_keys + extra_market_keys

    low_stock = 0
    for row in market_by_key.values():
        try:
            low_stock += int(row.get("out_of_stock") or 0)
        except (TypeError, ValueError):
            continue

    recent_orders = orders_data.get("today_orders")
    if recent_orders is None:
        recent_orders = kpi_data.get("order_count", 0)

    summary_cards = [
        {
            "icon": "bi-bag-plus",
            "label": "오늘 수집 건수",
            "value": kpi_data.get("new_products_collected", 0),
            "trend": _trend(kpi_data.get("new_products_collected_delta")),
            "accent": "primary",
            "href": "/seller/collect-history",
        },
        {
            "icon": "bi-hourglass-split",
            "label": "등록 대기",
            "value": queue_data.get("pending", 0),
            "trend": _trend(queue_data.get("pending_delta")),
            "accent": "warning",
            "href": "/seller/catalog",
        },
        {
            "icon": "bi-exclamation-triangle",
            "label": "재고 부족",
            "value": low_stock,
            "trend": _trend(market_data.get("out_of_stock_delta")),
            "accent": "danger",
            "href": "/seller/catalog?stock=low",
        },
        {
            "icon": "bi-cart-check",
            "label": "오늘 주문 수",
            "value": recent_orders if recent_orders is not None else "—",
            "trend": _trend(orders_data.get("today_orders_delta")),
            "accent": "success",
            "href": "/seller/orders",
        },
    ]
    quick_actions = [
        {"label": "상품 수집하기", "href": "/seller/collect", "icon": "bi-search"},
        {"label": "마진 계산", "href": "/seller/pricing", "icon": "bi-calculator"},
        {"label": "마켓 동기화", "href": "/seller/markets", "icon": "bi-arrow-repeat"},
    ]

    market_connection_badges = []
    connected_count = 0
    for market_key in market_keys:
        row = market_by_key.get(market_key) or {}
        connected = bool(
            row.get("connected")
            or _to_int(row.get("total")) > 0
            or _to_int(row.get("active")) > 0
            or _to_int(row.get("total_registered")) > 0
        )
        if connected:
            connected_count += 1
        market_connection_badges.append(
            {
                "label": market_name_map.get(market_key) or str(row.get("label") or market_key.upper()),
                "connected": connected,
            }
        )
    disconnected_count = max(0, len(market_connection_badges) - connected_count)
    connection_banner = {
        "title": "마켓 연결 상태",
        "description": (
            f"{connected_count}개 연결됨 · {disconnected_count}개 미연결"
            if market_connection_badges
            else "마켓 연결 정보가 아직 없어요."
        ),
        "tone": "success" if disconnected_count == 0 else "warning",
        "cta_label": "마켓 연결 관리" if disconnected_count == 0 else "지금 연결하기",
        "cta_href": "/seller/markets",
        "badges": market_connection_badges,
    }

    market_grid_rows = []
    for market_key in market_keys:
        row = market_by_key.get(market_key) or {}
        market_grid_rows.append(
            {
                "market": market_name_map.get(market_key) or str(row.get("label") or market_key.upper()),
                "today_registered": _to_int(
                    row.get("today_registered") or row.get("today_uploaded") or row.get("uploaded_today")
                ),
                "today_synced": _to_int(row.get("today_synced") or row.get("synced_today")),
                "total_registered": _to_int(row.get("total_registered") or row.get("total") or row.get("active")),
                "total_synced": _to_int(row.get("total_synced") or row.get("active")),
                "stock_alerts": _to_int(row.get("out_of_stock")) + _to_int(row.get("error")),
            }
        )

    source_count = 0
    try:
        from src.seller_console import my_sources_store as _mss
        # 감독 12-09 아침 1: 화면마다 시트를 읽지 않는다(기억한 수) · 셀러는 자기 목록의 수
        source_count = len(_my_source_rows(list)) if _owner_store_denied() else _mss.count_view()
    except Exception as exc:
        logger.debug("온보딩 소싱처 수 조회 스킵: %s", exc)

    product_count = sum(max(0, _to_int(row.get("total_registered"))) for row in market_grid_rows)
    # v25 P1: 활성화 퍼널 첫 단계 = 상품 수집(실데이터). 본인 스코프로 집계.
    collected_count = 0
    try:
        from src.seller_console import collect_history_store as _chs
        collected_count = _to_int(_chs.summary(seller_ids=_seller_identities()).get("total"))
    except Exception as exc:
        logger.debug("온보딩 수집 수 조회 스킵: %s", exc)
    try:
        from src.seller_console.onboarding import compute_onboarding_state
        onboarding = compute_onboarding_state(
            connected_markets=connected_count,
            source_count=source_count,
            product_count=product_count,
            collected_count=collected_count,
            dismissed=dismissed,
        )
    except Exception as exc:
        logger.debug("온보딩 상태 계산 실패: %s", exc)
        onboarding = {
            "steps": [],
            "completed_steps": 0,
            "total_steps": 3,
            "progress_percent": 0,
            "is_completed": False,
            "dismissed": bool(dismissed),
            "visible": not dismissed,
            "show_completion_notice": False,
        }

    def _fx_change_pct(code: str) -> float | None:
        changes = fx_data.get("changes")
        if isinstance(changes, dict):
            value = _to_float(changes.get(code))
            if value is not None:
                return value
        return _to_float(fx_data.get(f"{code}_change_pct"))

    fx_meta = {
        "updated_at": fx_data.get("updated_at"),
        "source": fx_data.get("source") or "default",
        "is_mock": bool(fx_data.get("is_mock", True)),
    }
    fx_cards = []
    for code, label, icon in [
        ("USD", "미국 달러", "bi-currency-dollar"),
        ("JPY", "일본 엔", "bi-currency-yen"),
        ("CNY", "중국 위안", "bi-currency-exchange"),
        ("EUR", "유로", "bi-currency-euro"),
    ]:
        rate = _to_float(fx_data.get(code))
        change = _fx_change_pct(code)
        if change is None:
            trend = {"direction": "neutral", "label": "전일 대비 데이터 없음"}
        elif change > 0:
            trend = {"direction": "up", "label": f"+{change:.2f}%"}
        elif change < 0:
            trend = {"direction": "down", "label": f"{change:.2f}%"}
        else:
            trend = {"direction": "neutral", "label": "0.00%"}
        fx_cards.append(
            {
                "code": code,
                "label": label,
                "icon": icon,
                "rate": rate,
                "trend": trend,
            }
        )

    recent_activities = []
    for alert in (alerts_data.get("alerts") or [])[:5]:
        if not isinstance(alert, dict):
            continue
        severity = (alert.get("severity") or "info").lower()
        type_key = (alert.get("type") or "activity").lower()
        icon_map = {
            "price_change": "bi-graph-up-arrow",
            "out_of_stock": "bi-box-seam",
            "new_product": "bi-stars",
            "activity": "bi-clock-history",
        }
        severity_label_map = {
            "error": "긴급",
            "warning": "주의",
            "info": "안내",
        }
        recent_activities.append(
            {
                "title": alert.get("label") or "활동",
                "detail": alert.get("product") or "최근 활동 데이터가 없습니다.",
                "severity": severity,
                "severity_label": severity_label_map.get(severity, "안내"),
                "icon": icon_map.get(type_key, "bi-clock-history"),
                "timestamp": alert.get("timestamp") or "방금 전",
            }
        )

    recent_products = []
    for alert in (alerts_data.get("alerts") or [])[:5]:
        if not isinstance(alert, dict):
            continue
        product_name = alert.get("product")
        if not product_name:
            continue
        recent_products.append(
            {
                "title": product_name,
                "status": alert.get("label") or "활동",
                "href": "/seller/catalog",
            }
        )
        if len(recent_products) >= 5:
            break

    if not recent_products and queue_data.get("pending"):
        recent_products.append(
            {
                "title": f"등록 대기 상품 {queue_data.get('pending')}건",
                "status": "등록 대기",
                "href": "/seller/catalog",
            }
        )

    try:
        from src.version import get_version_string
        dashboard_version = get_version_string()
    except Exception:
        dashboard_version = "서비스 버전 확인 불가"

    return {
        "summary_cards": summary_cards,
        "quick_actions": quick_actions,
        "connection_banner": connection_banner,
        "onboarding": onboarding,
        "market_grid_rows": market_grid_rows,
        "market_grid_is_placeholder": not any(
            row.get("today_registered")
            or row.get("today_synced")
            or row.get("total_registered")
            or row.get("total_synced")
            for row in market_grid_rows
        ),
        "fx_cards": fx_cards,
        "fx_meta": fx_meta,
        "info_cards": [
            {
                "title": "마켓 연결 요약",
                "icon": "bi-diagram-3",
                "items": [
                    f"연결된 마켓 {connected_count}개",
                    f"등록 대기 {queue_data.get('pending', 0)}건",
                    f"재고 경고 {low_stock}건",
                ],
                "link_label": "마켓 연결 보기",
                "link_href": "/seller/markets",
            },
            {
                "title": "공지 / 릴리스 노트",
                "icon": "bi-megaphone",
                "items": [
                    "대시보드 홈 레이아웃과 정보 밀도를 개선했습니다.",
                    "환율/마켓 현황 위젯은 데이터 미연동 시 안전한 0값으로 표시됩니다.",
                    "신규 기능 없이 시각 품질과 사용성을 중심으로 리파인했습니다.",
                ],
                "link_label": "로드맵 보기",
                "link_href": "/admin/diagnostics",
            },
            {
                "title": "도움말 / 가이드",
                "icon": "bi-question-circle",
                "items": [
                    "상품 수집 → 등록: 수집기에서 시작하세요.",
                    "마진 계산: 환율/수수료를 반영해 판매가를 산출합니다.",
                    "마켓 동기화: 마켓 연결 뒤 상태 표를 확인하세요.",
                ],
                "link_label": "도움말 바로가기",
                "link_href": "/seller/cs/messaging",
            },
        ],
        "recent_activities": recent_activities,
        "recent_products": recent_products,
        "dashboard_footer": {
            "service_name": get_brand_name(),
            "version": dashboard_version,
            "policy_links": [
                {"label": "이용약관", "href": "/terms"},
                {"label": "개인정보처리방침", "href": "/privacy"},
                {"label": "도움말", "href": "/seller/cs/messaging"},
            ],
        },
    }


def _dash_state_keys(admin: bool) -> list:
    """대시보드가 읽는 상태 칸 이름 — 한 번에 미리 읽으려고 모은다(감독 12-09 아침 1: 칸마다 따로 읽어 DB 왕복이 17번이었다)."""
    keys: list = []
    try:
        from src.services import coupang_detail_refresh as _cdr, naver_detail_refresh as _ndr
        from src.services import image_translate_auto as _A, image_polish as _IP, ext_heartbeat as _HB, workers as _W
        keys += [_cdr.QUEUE_KEY, _ndr.QUEUE_KEY, _A._day_key(), _IP._day_key(), _W._RUNS_KEY]
        keys += [_HB.KEY + str(i) for i in (_seller_identities() or []) if i]
        if admin:
            from src.services import today_card as _TC
            keys += [_TC.KEY.format(st) for st in _TODAY_STORES]
    except Exception as exc:                                       # noqa: BLE001 — 못 모으면 예전처럼 칸마다 읽는다
        logger.debug("[대시보드] 상태 칸 이름 모으기 실패: %s", exc)
    return keys


def _render_dashboard_home():
    from src.db import image_translate_queue_pg as _stq
    #   상태 칸은 요청 처음에 **한 번** 읽는다 — 같은 요청 안의 `state_get`이 DB에 다시 가지 않는다.
    with _stq.read_scope(prefetch=_dash_state_keys(_is_admin_user())):
        return _render_dashboard_home_inner()


def _render_dashboard_home_inner():
    from src.utils.perf import perf_block as _pb
    with _pb("dash_widgets"):
        widgets = _get_widgets(_seller_id(), _seller_identities())
    dismissed = request.cookies.get(_ONBOARDING_DISMISS_COOKIE) == "1"
    context = _build_dashboard_home_context(widgets, dismissed=dismissed)
    context["onboarding"]["dismiss_href"] = url_for("seller_console.dismiss_onboarding", next=request.path)
    # Stage 6-a — 운영 스냅샷. 새 집계를 만들지 않고 기존 산출(계정 자격·등록 대장·수집 요약)만 모은다.
    #   블록별로 독립 실패하고, 실패는 화면에서 '미연결'로 정직 표기된다(0을 찍지 않는다).
    # Y12-A(오너 2026-10-17): 대시보드 = 세 묶음(손댈 것 · 돌아가는 것 · 오늘 쓴 것)만. 계정·마켓 연결 신호·등록 대장·
    #   소싱 대기는 「진단」(/seller/diagnostics) 한 곳으로 옮겼다.
    from .home_bundles import build as _bundles
    # 12-04 저녁 감독 1a: 마켓별 현황 4행(고가네·우주대행·셰고가·고코스모스)은 오너 서버 공유 계정 — 공유 사용자만. 나머지는 자기 마켓만.
    _admin = _is_admin_user()
    with _pb("dash_bundles"):
        context["home"] = _bundles(_seller_identities(), ticks=_admin, shared=_shared_markets(), seller_id=_seller_id())
    # 줄(할 일 · 돌아가는 것 · 최근 동작)은 아래층이 한국어로 만든다(일부는 저장된 값) — 영어로 등록된 화면의 영어 모드에서만
    # 화면에 낼 때 옮긴다. 그 밖엔 받은 객체 그대로다(`home_i18n` — 한 글자도 안 바뀐다).
    from . import home_i18n as _hi
    context["home"] = _hi.display(context["home"])
    # 처음 온 셀러에게 「0건 · 손댈 게 없어요」만 보이던 자리 — 무엇부터 할지 세 걸음. 오너 마켓을 함께 쓰는 사람에겐 필요 없다.
    context["start_steps"] = []
    if not _shared_markets():
        from .onboarding import start_steps as _steps
        _linked = any(s.get("key") == "market" and s.get("completed") for s in context["onboarding"].get("steps") or [])
        context["start_steps"] = _steps(_linked, (context["home"] or {}).get("products"))
    # 오너 12-03 추가: 대시보드 첫 화면에 스토어별 「오늘 누를 것 n단계」 카드(관리자만 · 누르면 그 화면).
    # 감독 12-09 아침 1: **요청 안에서 세지 않는다** — 스토어 둘에 판매 재개 화면 재료를 통째로 계산해 대시보드가 17~18초였다.
    #   마지막으로 센 값 + 「n분 전」만 보이고, 묵었거나 없으면 뒤에서 다시 센다(`today_card`). 화면은 조금 뒤 스스로 숫자를 바꾼다.
    context["owner_today"] = []
    if _admin:
        with _pb("dash_today"):
            context["owner_today"] = _hi.cards(_owner_today_cards())
    return render_template("dashboard.html", widgets=widgets, page="dashboard", **context)


_TODAY_STORES = ("chezgoga", "gocosmos")


def _owner_today_cards() -> list:
    """대시보드 「오늘 누를 것」 카드 — 저장된 마지막 값만 읽는다(DB 1회). 묵었거나 없는 스토어는 뒤에서 다시 세게 띄운다."""
    try:
        from src.services import today_card as _TC
        from src.seller_console import smartstore_routing as _R
        rows = _TC.cards(_TODAY_STORES, label_of=_R.store_label)
        todo = [r["store"] for r in rows if r.get("pending") or r.get("stale")]
        if todo:
            _TC.refresh_async(todo)
            for r in rows:
                if r["store"] in todo:
                    r["refreshing"] = True
        return rows
    except Exception as exc:                                       # noqa: BLE001 — 카드를 못 그려도 대시보드는 연다
        logger.warning("[대시보드] 오늘 누를 것 카드 못 읽음: %s", exc)
        return [{"store": s, "label": s, "error": "못 읽음"} for s in _TODAY_STORES]


@bp.get("/admin/today-cards.json")
def owner_today_cards_json():
    """대시보드 카드가 스스로 숫자를 바꿀 때 읽는 값(관리자만 · 저장된 값만 — 여기서도 세지 않는다)."""
    from .i18n import tr
    if not _check_auth():
        return jsonify({"ok": False, "error": tr("로그인이 필요합니다.")}), 401
    if not _is_admin_user():
        return jsonify({"ok": False, "error": tr("관리자만 볼 수 있어요.")}), 403
    from src.services import today_card as _TC
    from src.seller_console import smartstore_routing as _R
    from . import home_i18n as _hi
    return jsonify({"ok": True, "refreshing": _TC.refreshing(),
                    "cards": _hi.cards(_TC.cards(_TODAY_STORES, label_of=_R.store_label), paint=True)})


@bp.get("/diagnostics")
def diagnostics_home():
    """Y12-A — 「진단」 한 곳: 예전 대시보드 카드(등록 계정·마켓 연결 신호·반려 감시·등록 대장·소싱 대기) +
    관리자 진단 도구(OCR 비교·번역 다듬기·이미지 모드 비교·네이버 카테고리 표·naver-recent·갱신 큐·호출 기록) 링크."""
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.url))
    from src.pipeline import ops_snapshot
    ops = ops_snapshot.build(_seller_identities(), seller_id=_seller_id())
    queues = {}
    if _owner_store_denied():                                    # 오너 4계정 타일(가게 이름)·서버 큐 기록은 공유 사용자만 본다
        ops["accounts"] = []
    else:
        try:
            from src.db import image_translate_queue_pg as _st
            for k in ("coupang_detail_refresh:last", "naver_detail_refresh:last", "ops:oneshot:last"):
                queues[k] = _st.state_get(k) or {}
        except Exception as exc:                                 # noqa: BLE001
            logger.warning("[진단] 큐 기록 읽기 실패: %s", exc)
    return render_template("diagnostics_home.html", page="diagnostics", ops=ops, queues=queues)


@bp.get("/")
def index():
    """통합 셀러 대시보드 홈."""
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.url))
    return _render_dashboard_home()


@bp.get("/dashboard")
def dashboard():
    """메인 셀러 대시보드."""
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.url))
    return _render_dashboard_home()


@bp.get("/onboarding/dismiss")
def dismiss_onboarding():
    """대시보드 온보딩 가이드 닫기."""
    if not _check_auth():
        return redirect(url_for("seller_console.index"))

    next_url = (request.args.get("next") or url_for("seller_console.dashboard")).strip()
    if not next_url.startswith("/seller"):
        next_url = url_for("seller_console.dashboard")

    response = redirect(next_url)
    response.set_cookie(
        _ONBOARDING_DISMISS_COOKIE,
        "1",
        max_age=_ONBOARDING_DISMISS_COOKIE_MAX_AGE,
        httponly=True,
        samesite="Lax",
    )
    return response


@bp.get("/analytics")
def analytics_dashboard():
    if not _check_auth():
        return redirect(url_for("seller_console.index"))
    force_refresh = request.args.get("force_refresh", "0") == "1"
    # Z7: BI는 오너 풀 전체(주문·카탈로그·CS)로 계산된다 — 공유 사용자(관리자·가족)·서버 자신만.
    #   그 밖의 계정은 엔진을 부르지도 않는다(캐시 파일에 남은 오너 수치도 안 나간다).
    from .orders.scope import current_viewer
    _viewer = current_viewer()
    if _viewer is not None and not _viewer.shared:
        return render_template("analytics.html", page="analytics", data={}, bi_available=False)
    try:
        from src.analytics.bi_engine import BIEngine

        data = BIEngine().build_dashboard(force_refresh=force_refresh)
    except Exception:
        logger.warning("매출 분석 조회 실패")
        return render_template("analytics.html", page="analytics", data={}, load_failed=True), 503
    from .upload_dispatcher import MARKET_LABELS
    return render_template("analytics.html", page="analytics", data=data, market_labels=MARKET_LABELS)


@bp.get("/collect")
def collect():
    """수동 수집기 페이지 (Phase 128: API 상태 포함)."""
    if not _check_auth():
        return redirect(url_for("seller_console.index"))

    try:
        from src.utils.env_catalog import get_api_status
        _api_data = get_api_status()
        api_status = _api_data.get("apis", []) if isinstance(_api_data, dict) else _api_data
    except Exception as exc:
        logger.warning("API 상태 로드 실패: %s", exc)
        api_status = []

    marketplace_cards = [
        {"code": "coupang", **_marketplace_meta("coupang")},
        {"code": "smartstore", **_marketplace_meta("smartstore")},
        {"code": "elevenst", **_marketplace_meta("11st")},
        {"code": "woocommerce", **_marketplace_meta("woocommerce")},
        {"code": "amazon", **_marketplace_meta("amazon")},
        {"code": "ebay", **_marketplace_meta("ebay")},
        {"code": "shopify", **_marketplace_meta("shopify")},
        {"code": "shopee", **_marketplace_meta("shopee")},
    ]
    locale_options = []
    seen_locales: set[str] = set()
    for card in marketplace_cards:
        locale = str(card.get("locale") or "").strip()
        if locale and locale not in seen_locales:
            seen_locales.add(locale)
            locale_options.append(locale)
    locale_options = sorted(locale_options)

    try:
        from .localization_service import LocalizationService

        localization_configured = LocalizationService().is_configured()
    except Exception:
        localization_configured = False

    # 원클릭 수집 지원 마켓 — 상품 페이지에서 크롬확장 🛒'수집' 버튼으로 수집
    # 기본 소싱처 = 대형 크로스보더 마켓만(v13 P1: 요시다카반 등 니치는 제외 — 확장 '소싱처 관리'에서 직접 추가).
    # 각 항목에 domain을 넣어 사이트 로고(파비콘) 아이콘으로 표시.
    oneclick_markets = [
        {"name": "타오바오", "url": "https://www.taobao.com", "domain": "taobao.com"},
        {"name": "T몰", "url": "https://www.tmall.com", "domain": "tmall.com"},
        {"name": "1688", "url": "https://www.1688.com", "domain": "1688.com"},
        {"name": "테무", "url": "https://www.temu.com", "domain": "temu.com"},
        {"name": "알리익스프레스", "url": "https://www.aliexpress.com", "domain": "aliexpress.com"},
        # v15: 대형 크로스보더 마켓 디폴트 확장(도메인 검증된 것만).
        {"name": "아이허브", "url": "https://www.iherb.com", "domain": "iherb.com"},
        {"name": "DHgate", "url": "https://www.dhgate.com", "domain": "dhgate.com"},
        {"name": "큐텐", "url": "https://www.qoo10.com", "domain": "qoo10.com"},
        {"name": "메루카리", "url": "https://jp.mercari.com", "domain": "mercari.com"},
        {"name": "라쿠텐", "url": "https://www.rakuten.co.jp", "domain": "rakuten.co.jp"},
        # 아마존은 국가별 사이트가 달라 드롭다운으로 선택(v25 P1: 주요국 확장 + 통화 표기)
        {"name": "아마존", "domain": "amazon.com", "countries": [
            {"name": "미국 (.com)", "url": "https://www.amazon.com", "currency": "USD"},
            {"name": "일본 (.co.jp)", "url": "https://www.amazon.co.jp", "currency": "JPY"},
            {"name": "영국 (.co.uk)", "url": "https://www.amazon.co.uk", "currency": "GBP"},
            {"name": "독일 (.de)", "url": "https://www.amazon.de", "currency": "EUR"},
            {"name": "프랑스 (.fr)", "url": "https://www.amazon.fr", "currency": "EUR"},
            {"name": "이탈리아 (.it)", "url": "https://www.amazon.it", "currency": "EUR"},
            {"name": "스페인 (.es)", "url": "https://www.amazon.es", "currency": "EUR"},
            {"name": "캐나다 (.ca)", "url": "https://www.amazon.ca", "currency": "CAD"},
            {"name": "호주 (.com.au)", "url": "https://www.amazon.com.au", "currency": "AUD"},
            {"name": "싱가포르 (.sg)", "url": "https://www.amazon.sg", "currency": "SGD"},
            {"name": "멕시코 (.com.mx)", "url": "https://www.amazon.com.mx", "currency": "MXN"},
            {"name": "인도 (.in)", "url": "https://www.amazon.in", "currency": "INR"},
            {"name": "UAE (.ae)", "url": "https://www.amazon.ae", "currency": "AED"},
            {"name": "브라질 (.com.br)", "url": "https://www.amazon.com.br", "currency": "BRL"},
        ]},
    ]

    # v17 P1: 유저가 등록한 소싱처(My Sources)를 수집 페이지 '원클릭 마켓' 줄에 칩으로 표시.
    my_sources = []
    try:
        # 감독 12-09 밤 2: 화면이 열릴 때마다 시트를 통째로 읽지 않는다(2.1초) — 기억한 목록(5분 · 추가·삭제가 지움).
        from src.seller_console.my_sources_store import list_sources_view as _list_my_sources
        for s in _my_source_rows(_list_my_sources):
            dom = (s.get("domain") or "").strip()
            if dom:
                my_sources.append({"name": s.get("label") or dom, "domain": dom,
                                   "url": "https://" + dom})
    except Exception as exc:
        logger.debug("My Sources 칩 로드 실패: %s", exc)

    return render_template(
        "manual_collect.html",
        page="collect",
        api_status=api_status,
        marketplace_cards=marketplace_cards,
        locale_options=locale_options,
        localization_configured=localization_configured,
        oneclick_markets=oneclick_markets,
        my_sources=my_sources,
    )


@bp.get("/manual-collect")
def manual_collect_alias():
    """수동 수집기 별칭 경로 (Phase 145)."""
    return redirect(url_for("seller_console.collect"))


def preview_fail_message(url: str) -> str:
    """M4 — 미리보기 실패 사유(사이트 이름 + 이유 + 다음 행동). 수집 코어와 **같은 문장**(`fail_reason`)."""
    from src.collectors.fail_reason import fail_message
    return fail_message(url)


@bp.post("/collect/preview")
def collect_preview():
    """URL → 메타데이터 추출 결과 (JSON).

    Phase 200: 실 스크래핑(도메인 dispatcher → 범용 스크래퍼)으로 상세설명·이미지·
    가격·색상/옵션을 추출하고 한국어 번역을 채운다. 목업 폴백 제거 — 자동 추출
    실패 시 정직한 에러를 반환하고 수동 입력을 안내한다.

    Request body: {"url": "https://...", "keyword": "...", "translate": true}
    Response: {"ok": true, "draft": {...}, "source": "...", "warnings": [...]}
    """
    data = request.get_json(force=True, silent=True) or {}
    url = (data.get("url") or "").strip()
    keyword_hint = (data.get("keyword") or "").strip()
    translate = data.get("translate", True) is not False
    save = bool(data.get("save"))

    if not url:
        return jsonify({"ok": False, "error": "URL이 필요합니다."}), 400

    # C-F8-b: 미리보기도 **공유 텍스트를 받는다.** 여기만 파서를 안 타고 raw를 URL로 쓰고 있었다
    #   (실측: 오너가 공유 글을 「상품 링크 또는 공유 텍스트」 칸에 붙이자 노랑 배너).
    #   칸 이름이 '공유 텍스트'를 받는다고 말하는데 라우트가 안 받으면 그 이름이 거짓이 된다.
    from src.collectors.share_collect import collect_input
    from src.collectors.share_text import is_taobao_family, parse_share_text
    _share = parse_share_text(url)
    if _share.get("url"):
        url = _share["url"]

    # 타오바오는 서버가 못 읽는다 → 미리보기 자리에서 **초안을 만들어 보여 준다**(실패 배너 대신).
    if is_taobao_family(url):
        _r = collect_input(data.get("url") or "", seller_id=_seller_id(),
                           source="preview", translate=translate)
        if _r.get("ok"):
            # 응답 **모양은 갈래와 무관하게 같다** — `draft`·`source`·`trust`·`warnings`.
            #   갈래마다 키가 다르면 프런트가 갈래를 알아야 하고, 그게 곧 두 벌째 판단이 된다.
            _src = "taobao" if is_taobao_family(_r.get("url") or url) else "share_text"
            return jsonify({
                "ok": True, "kind": _r.get("kind"), "item_id": _r.get("item_id"),
                "preview_url": f"/seller/collect/preview/{_r.get('item_id')}",
                "draft": {"title": _r.get("title_ko") or _r.get("title", ""),
                          "title_ko": _r.get("title_ko", ""), "images": [],
                          "price": _r.get("price", ""), "currency": _r.get("currency", ""),
                          # 어느 **소싱처**인가를 말한다. 'share_text'는 어떻게 왔는지(경로)일 뿐이라
                          #   그걸 소싱처 자리에 넣으면 "타오바오 상품"이라는 사실이 사라진다.
                          "source": _src, "collected_via": "share_text"},
                "source": _src, "trust": None,
                "uncollected": _r.get("uncollected", []),
                "resolve_gap": _r.get("resolve_gap", ""),
                # F49-T — 서버가 못 여는 사이트다. **확장으로 여는 주소**를 준다(서버 fetch 시도 0).
                "open_url": extension_open_url(_r.get("url") or url) if _r.get("uncollected") else "",
                # C-F9-1: 문구는 `gap_message` 한 곳. VPN 상태는 서버가 모른다(단정 금지).
                "message": _r.get("message") or "담았어요.",
                "warnings": [],
            })
        return jsonify({"ok": False, "manual_entry": True, "user_message": True,
                        "error": _r.get("error") or "상품 정보를 담지 못했습니다."}), 200

    try:
        draft = _collect_real_draft(url, translate=translate)
    except Exception as exc:
        logger.warning("수집 파이프라인 오류: %s", exc)
        from urllib.parse import urlparse as _up
        return jsonify({"ok": False, "user_message": True,
                        "error": f"{_up(url).hostname or '이 주소'}를 읽다가 오류가 났어요 — 다시 눌러 주세요. "
                                 "같은 오류가 반복되면 PC 고가수집기로 담아 주세요."}), 500

    if draft is None:
        # 목업 대신 정직한 안내 — M4: **어느 사이트라 안 되는지**까지(표식이 있어야 화면이 덮어쓰지 않는다).
        return jsonify({"ok": False, "manual_entry": True, "user_message": True,
                        "error": preview_fail_message(url)}), 200

    _register_discovery_candidate_from_collection(url, keyword_hint=keyword_hint)

    response = {
        "ok": True,
        "draft": draft,
        "trust": None,
        "source": draft.get("source"),
        "warnings": draft.get("warnings", []),
    }

    # Phase 215: save=true 면 수집 이력에 저장해 결과 위치(편집/이력)를 돌려준다.
    # (소싱 허브 '즉시 수집'이 결과를 어디서 보는지 셀러가 바로 알 수 있게)
    if save:
        try:
            from . import collect_history_store

            images = draft.get("images") if isinstance(draft.get("images"), list) else []
            title = draft.get("title_ko") or draft.get("title") or draft.get("title_en") or "(제목 없음)"
            item_id = collect_history_store.append(
                source="quick",
                url=url,
                title=title,
                image=images[0] if images else "",
                price=_canon_price(draft),   # v72b STEP1: 정본 단일 소스(정규화·price 우선)
                currency=draft.get("currency") or "",
                extra=draft,
                seller_id=_seller_id(),
            )
            response["id"] = item_id
            response["preview_url"] = f"/seller/collect/preview/{item_id}"
            response["history_url"] = "/seller/collect/history"
        except _UsageLimitReached as exc:                     # Y15: 이번 달 한도 — 정직 안내 + 요금제 링크
            return jsonify(exc.payload()), 402
        except Exception as exc:
            logger.warning("수집 이력 저장 실패(%s): %s", url, exc)
            response["save_error"] = "수집은 됐지만 이력 저장에 실패했습니다."

    return jsonify(response)


def _quick_collect(url: str, source: str = "bookmarklet", share_raw: str = "") -> dict:
    """공통 수집 코어 — 로그인 세션으로 URL 수집해 이력에 저장.

    Returns: {ok, item_id, message, status} (status=HTTP 코드). 북마클릿/공유(Share Target) 공용.

    `share_raw`(C-T3): 앱 공유 텍스트 원문. 페이지를 못 읽었을 때 **제목만이라도 살리는** 근거다 —
    공유 글엔 제목이 들어 있으니, 빈손으로 돌려보내는 대신 '간이' 초안을 세운다.
    """
    if not url.startswith(("http://", "https://")):
        return {"ok": False, "item_id": None, "status": 400,
                "message": "상품 링크가 아니에요. 상품 상세 화면의 링크를 붙여 넣어 주세요."}

    draft = None
    # C-T4''(최종): 타오바오 계열은 **서버 수집을 건너뛴다** — 실측상 반드시 실패한다
    #   (단축 링크=해외 IP 연결 거부, 상세=IP 무관 로그인 벽). 실패 로그는 소음일 뿐이다.
    from src.collectors.share_text import is_taobao_family as _is_tb
    _skip_server = bool(share_raw) and _is_tb(url)
    if not _skip_server:
        try:
            draft = _collect_real_draft(url, translate=True)
        except Exception as exc:
            logger.warning("빠른 수집 파이프라인 오류(%s): %s", url[:80], exc)

    if not draft:
        t = (request.args.get("t") or "").strip()
        img = (request.args.get("img") or "").strip()
        price = (request.args.get("p") or "").strip()
        currency = (request.args.get("c") or "").strip() or "USD"
        if t or img:
            draft = {
                "title": t, "title_ko": t, "title_en": t,
                "price_original": price, "price": price, "currency": currency,
                "images": [img] if img else [], "image": img,
                "description": "", "description_ko": "",
                "source": f"{source}_meta",
            }

    if not draft:
        # C-T3: 페이지는 못 읽었지만 **공유 텍스트에 제목이 있으면** 그것만으로 초안을 세운다.
        #   가격·이미지·옵션은 '미수집'으로 남는다 — 0으로 채우지 않는다.
        # **제목이 있을 때만** 폴백한다. 이 경로의 근거가 "공유 글엔 제목이 있으니까"이기 때문이다.
        #   실측(이 슬라이스에서 계약이 잡음): 맨 URL을 그대로 넣었더니 제목도 가격도 이미지도 없는
        #   **빈 항목**이 '수집됨'으로 앉고 편집 화면으로 넘어갔다 — 그게 바로 가짜 성공이다.
        _share_title = ""
        if share_raw:
            try:
                from src.collectors.share_text import parse_share_text as _pst
                _share_title = _pst(share_raw).get("title", "")
            except Exception:
                _share_title = ""
        if _share_title:
            try:
                from src.collectors.share_collect import collect_from_share_text
                _fin = (request.args.get("final_url") or request.args.get("expanded_url") or "")
                r = collect_from_share_text(share_raw, seller_id=_seller_id(), source=source,
                                            final_url=_fin)
                if r.get("ok"):
                    # C-F9-1: 문구는 `gap_message`(share_collect가 이미 실어 준다) 한 곳에서만.
                    #   옛 문구는 VPN 설정 때문이라 단정했는데 서버는 VPN을 모른다 —
                    #   오너 실측에서 VPN이 꺼진 채로 같은 결과가 나와 그대로 오진이 됐다.
                    return {"ok": True, "item_id": r.get("item_id"), "status": 200,
                            "partial": True, "resolve_gap": r.get("resolve_gap", ""),
                            "message": r.get("message") or "담았어요."}
            except Exception as exc:
                logger.warning("공유 텍스트 폴백 실패: %s", exc)
        return {"ok": False, "item_id": None, "status": 200,
                "message": ("이 링크에서는 상품 정보를 읽지 못했어요. 상품 상세 화면인지 확인해 주세요. "
                            "테무·아마존 같은 곳은 컴퓨터의 고가수집기로 담으면 잘 돼요.")}

    images = draft.get("images") if isinstance(draft.get("images"), list) else []
    title = draft.get("title_ko") or draft.get("title") or draft.get("title_en") or "(제목 없음)"
    from . import collect_history_store
    # v42 1-3: 중복 수집 방지 — 같은 상품이 이미 있으면 기존 항목 안내(북마클릿/공유도 동일).
    try:
        _dup = collect_history_store.find_by_product_key(url, seller_ids=_seller_identities())
    except Exception:
        _dup = None
    if _dup and _dup.get("id"):
        return {"ok": True, "item_id": _dup.get("id"), "status": 200, "duplicate": True,
                "message": "이미 담은 상품이에요. ‘수집한 상품’에서 볼 수 있어요."}
    # v55 STEP2: 서버 단일 sanity — 북마클릿/공유 경로도 비상식 가격 폐기(9 저장 금지) + 이미지 필터.
    try:
        from src.collectors.collect_sanitize import sanitize_payload
        # v83 STEP1: url을 함께 넘겨 **도메인-통화 정합성**까지 이 경로에서 검증한다(코어 폴백이 로케일로
        #   통화를 오판해도 라쿠텐 상품이 KRW로 저장되지 않게 — 서버 단일 지점).
        _s = {"url": url, "price": draft.get("price_original") or draft.get("price") or "", "currency": draft.get("currency") or "",
              "images": images, "image": draft.get("image", "")}
        sanitize_payload(_s)
        draft["price"] = _s.get("price", ""); draft["price_original"] = _s.get("price", "")
        draft["price_status"] = _s.get("price_status", "")
        draft["images"] = _s.get("images", images); images = draft["images"]
        if _s.get("warnings"):
            draft["warnings"] = _s["warnings"]
    except Exception as exc:
        logger.debug("빠른 수집 sanity 스킵: %s", exc)
    try:
        item_id = collect_history_store.append(
            source=source, url=url, title=title,
            image=images[0] if images else draft.get("image", ""),
            price=str(draft.get("price") or ""),
            currency=draft.get("currency") or "",
            extra=draft, seller_id=_seller_id(),
        )
    except _UsageLimitReached as exc:                          # Y15: 이번 달 한도 — 정직 안내 + 요금제 링크
        return {"ok": False, "item_id": None, "status": 200, "message": exc.message, "limit_reached": True}
    except Exception as exc:
        logger.warning("빠른 수집 이력 저장 실패: %s", exc)
        return {"ok": False, "item_id": None, "status": 200,
                "message": "수집은 됐지만 이력 저장에 실패했습니다. 다시 시도해주세요."}

    _register_discovery_candidate_from_collection(url)
    return {"ok": True, "item_id": item_id, "status": 200,
            "message": "상품을 담았어요. ‘수집한 상품’에서 확인하고 고칠 수 있어요."}


@bp.get("/collect/quick")
def collect_quick():
    """북마클릿 '새 탭 네비게이션' 수집 (Phase 218 — 토큰 없이 로그인 세션으로 작동).

    북마클릿이 `fetch` 대신 새 탭으로 이 URL을 열어 수집한다. 임의 쇼핑몰의 CSP가
    `fetch`를 막아도 페이지 '이동'은 막히지 않으므로 실제로 수집된다. 로그인 세션을 쓴다.

    Query: u(상품URL, 필수), t(제목), img(이미지), p(가격), c(통화) — 페이지에서 읽은 메타.
    """
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.full_path))

    # C-T1: 공유 텍스트 통째를 받는다 — URL 추출은 `share_text` 한 곳(입력구별 정규식 금지).
    from src.collectors.share_text import parse_share_text
    _raw = (request.args.get("u") or request.args.get("url")
            or request.args.get("text") or request.args.get("title") or "")
    url = parse_share_text(_raw).get("url", "")

    res = _quick_collect(url, source="bookmarklet", share_raw=_raw)
    # 오너 11-23 B: 폰 수집 탭은 같은 화면에서 진행을 보이고 끝나면 그 상품 카드(M5)로 — JSON으로 받는다(북마클릿 화면은 그대로).
    if request.args.get("fmt") == "json":
        iid = res.get("item_id") or ""
        from .i18n import trmsg                                  # 폰 홈이 영어로 부른 호출만 옮긴다(그 밖엔 받은 값 그대로)
        return jsonify({"ok": bool(res["ok"]), "message": trmsg(res.get("message") or ""), "item_id": iid,
                        "limit_reached": bool(res.get("limit_reached")),
                        "next": (f"/seller/m/item/{iid}" if res["ok"] and iid else "")}), res["status"]
    # 북마클릿은 편집 페이지로 바로 안 보내고 '수집됨'만 표시(오너 결정, Phase 219).
    return render_template(
        "collect_quick_result.html", ok=res["ok"], message=res["message"],
        url=url, item_id=res.get("item_id"), limit_reached=bool(res.get("limit_reached")),
    ), res["status"]


_SHARE_KEYS = ("text", "title", "url", "u", "final_url", "src", "clip", "v", "t", "err")

# 결과 화면에 적는 「경로」 — 서버가 정한다(T5: 단축어엔 판단 로직 0).
_SHARE_SRC = {"share": "공유 시트", "clip": "클립보드"}
# O(2026-10-01): v=2 단축어는 text·clip에 **같은 값**(URL 인코딩된 단축어 입력)을 싣는다 — 어느 쪽에서 왔는지
#   서버가 가를 수 없다. 그래서 경로는 「단축어」 하나로 적는다(지어낸 구분 금지).
_SHARE_ROUTE_SHORTCUT = "단축어"


def _share_inputs() -> dict:
    """공유 진입이 넘긴 값 → `{v, text, clip, title, link, final_url, src}`.

    T5(오너 2026-09-30-H) — 단축어는 **동작 셋·판단 0**으로 고정한다:
      ① 공유 시트에서 받기(입력 없으면 계속) ② 클립보드 가져오기
      ③ URL 열기 `…/share?v=2&text=[①]&clip=[②]`
    단축어에는 변수에 붙일 「URL 인코딩」 수식이 없다 — 동작 셋이면 **인코딩 없이** 온다.
    그래서 원 쿼리에서 되살린다: `clip=`이 맨 뒤이므로 **마지막** `&clip=` 앞까지가 text다
    (text 속 `&`가 다른 키로 갈라져도 되살아난다). 인코딩돼 오면 평소대로 읽는다.
    """
    from urllib.parse import unquote_plus
    val = request.values
    text = str(val.get("text") or "")
    clip = str(val.get("clip") or "")
    if request.method == "GET" and ("text" in request.args or "clip" in request.args):
        extra = [k for k in request.args.keys() if k not in _SHARE_KEYS]
        qs = request.query_string.decode("utf-8", "replace")
        # O(오너 2026-10-01): 원칙 — **표준 디코드 1회.** 「URL 인코딩」 동작을 거친 쿼리는 되살리지 않는다 —
        #   값 안의 `https://…`·`?tk=`를 경계로 오인해 다시 자르고 풀 수 있다.
        #   판별은 「`%`가 하나도 없나」가 아니라 **`%3F`·`%3D`·`%26`이 있나**다: 인코딩 동작이 없는 옛 단축어도
        #   iOS가 공백·CJK는 `%20`·`%E3…`로 바꾸고 `?`·`=`·`&`만 그대로 둔다(test_m3_share_sheet 실측 계약) —
        #   `%`만 보면 그 경우의 `&` 되살리기가 죽는다. `?`·`=`·`&`가 인코딩돼 있으면 = 인코딩 동작을 거쳤다.
        _encoded = re.search(r"%(?:3[fFdD]|26)", qs) is not None
        if extra and not _encoded:
            body = qs
            ci = body.rfind("&clip=") if "clip" in request.args else -1
            if ci >= 0:
                clip = unquote_plus(body[ci + len("&clip="):])
                body = body[:ci]
            ti = body.find("text=")
            if ti >= 0 and (ti == 0 or body[ti - 1] == "&"):
                text = unquote_plus(body[ti + len("text="):])
    try:
        ver = int(str(val.get("v") or "0").strip() or 0)
    except ValueError:
        ver = 0
    # P1(오너 2026-10-01): iOS 「URL 열기」가 비ASCII 앞에서 URL을 잘랐다(운영 기록: 쿼리 9자 `v=2&text=`) →
    #   단축어가 「URL 인코딩」을 두 번 건다. 표준 디코드 1회 뒤에도 인코딩이 남았으면 한 번 더(최대 2회).
    from .share_tickets import decode_again, read as _ticket_read
    text, _dt = decode_again(text)
    clip, _dc = decode_again(clip)
    ticket, ticket_err = str(val.get("t") or "").strip(), str(val.get("err") or "").strip()[:20]
    if ticket:
        # P2: 티켓 — URL엔 ASCII 티켓만, 원문은 서버에(10분). 티켓이 있으면 그게 단축어 입력이다.
        got = _ticket_read(ticket)
        if got["ok"]:
            text = clip = got["text"]
        else:
            ticket_err = ticket_err or got["reason"]
    # Q(2026-10-01): 단축어 5동작은 `u=`(입력에서 URL 가져오기 → URL 인코딩)를 **맨 앞**에 싣는다 — 뒤(text)가
    #   잘려도 링크는 산다. 링크도 한 번 더 풀 수 있게(풀어서 사람 글이 될 때만 채택 — URL엔 보통 손대지 않음).
    link, _dl = decode_again(str(val.get("url") or val.get("u") or ""))
    return {"v": ver, "text": text.strip(), "clip": clip.strip(),
            "title": str(val.get("title") or "").strip(),
            "link": link.strip(),
            "final_url": str(val.get("final_url") or "").strip(),
            "src": str(val.get("src") or "").strip().lower(),
            "decodes": max(_dt, _dc), "ticket": ticket, "ticket_err": ticket_err}


def _share_pick(inp: dict) -> tuple:
    """`(raw, route)` — 공유 글에 링크가 있으면 그것(공유 시트), 없으면 클립보드의 링크.

    · 안드로이드 PWA(POST title·text·url)와 옛 단축어(`text=`·`url=`·`src=`)도 같은 자리로 온다.
    · 공유 글에 **제목만** 있고 링크가 없으면(타오바오 iOS 공유 — 제목+URL 두 조각 중 제목만 오는 경우)
      클립보드의 링크를 쓰고 제목은 곁에 붙인다.
    """
    from src.collectors.share_text import parse_share_text
    title, text, link = inp["title"], inp["text"], inp["link"]
    shared = "" if (not title or title in text) else title
    for part in (text, link):
        if part and part not in shared:
            shared = f"{shared} {part}".strip()
    old_src = inp["src"] if inp["src"] in _SHARE_SRC else ""
    if shared and parse_share_text(shared).get("url"):
        return shared, old_src or "share"
    clip = inp["clip"]
    if clip and parse_share_text(clip).get("url"):
        return (f"{shared} {clip}".strip() if shared and shared not in clip else clip), "clip"
    if shared:
        return shared, old_src or "share"
    if clip:
        return clip, "clip"
    return "", old_src


def _share_raw_from_request() -> tuple:
    """(하위 호환) `(raw, final_url)` — 공유 글·클립보드를 서버가 골라 합친 값."""
    inp = _share_inputs()
    return _share_pick(inp)[0], inp["final_url"]


def _share_src() -> str:
    """(하위 호환) 결과 화면 경로 — 서버 판단값."""
    return _share_pick(_share_inputs())[1]


def share_raw_preview(raw: str, limit: int = 60) -> str:
    """실패 화면·로그에 싣는 **받은 원문**(M3-iOS 실측 결함) — 스크럽 **먼저**, 자르기는 그 뒤.

    「길이 3자」만으로는 무엇이 왔는지 알 수 없었다. 주소는 경로+상품 id만 남긴다
    (`tk`·쿠키·계정 값은 지운다 — 자르기를 먼저 하면 잘린 비밀 조각이 스크럽을 빠져나간다).
    """
    from src.collectors.secret_scrub import scrub_line
    s = " ".join(scrub_line(str(raw or "")).split())
    return s if len(s) <= limit else s[:limit] + "…"


@bp.post("/collect/share-in")
def collect_share_in():
    """P2(오너 2026-10-01) — 단축어 「웹에서 콘텐츠 가져오기」(POST 양식 `text`) → **URL 한 줄**(ASCII 티켓).

    iOS 「URL 열기」는 비ASCII가 든 URL을 `text=` 직후에서 잘랐다(운영 기록). 원문을 URL에 싣지 않으면 자를 게 없다.
    로그인 불필요(단축어는 쿠키가 없다) — 상품은 **로그인한 뒤 티켓을 열 때** 저장한다. 실패해도 **URL 한 줄**을
    돌려준다(사유가 결과 화면에 뜨게 — 단축어가 오류 본문을 브라우저로 넘기면 사람이 못 읽는다).
    """
    from flask import Response
    from .share_tickets import RateLimited, create
    base = _share_base() + "/seller/collect/share?v=3&"
    if request.headers.get("Sec-Fetch-Site", "") in ("cross-site", "same-site"):
        return Response(base + "err=bad\n", status=403, mimetype="text/plain")
    xff = str(request.headers.get("X-Forwarded-For", "") or "").split(",")[0].strip()
    ip = xff or str(request.remote_addr or "")
    # 단축어 「요청 본문」이 양식이면 form, JSON이면 json, 텍스트면 본문 그대로 — 어느 쪽이든 받는다.
    _js = request.get_json(force=False, silent=True) if request.is_json else None
    text = str(request.form.get("text") or request.values.get("text") or
               ((_js or {}).get("text") if isinstance(_js, dict) else "") or
               (request.get_data(as_text=True) if (request.mimetype or "") == "text/plain" else "") or "")
    try:
        ticket = create(text, ip=ip, peer=str(request.remote_addr or ""))
        logger.info("[share-in] 티켓 발급 len=%d", len(text.strip()))      # 원문은 남기지 않는다(tk 봉인)
        return Response(base + "t=" + ticket + "\n", mimetype="text/plain")
    except RateLimited:
        logger.warning("[share-in] 레이트 상한(IP 분당 %s)", 10)
        return Response(base + "err=rate\n", mimetype="text/plain")
    except ValueError:
        return Response(base + "err=empty\n", mimetype="text/plain")


@bp.route("/collect/share", methods=["GET", "POST"])
def collect_share():
    """M3 모바일 1탭 수집 — 공유 시트(아이폰 단축어 `GET ?text=` · 안드로이드 PWA share_target `POST`).

    공유 글 → **붙여넣기와 같은 판단점**(`collect_input`, 공용 코어 `share_collect_core`) → 결과 화면.
    타오바오 계열은 초안(제목·공유 시점 가격·CNY) + 「PC 고가수집기가 켜지면 상세 보강」(5부 큐).
    v39-M2는 성공하면 편집 드로어로 보냈다 — 폰에서 제목만 있는 초안을 편집 화면에 던지면 할 일이 없다.
    오너 지시(2026-09-28): **결과 화면**(무엇을 담았고 무엇이 남았나) → 편집은 버튼 하나.
    """
    # 다른 사이트가 폼으로 쏘는 POST(위조)는 받지 않는다 — 공유 시트 진입은 `none`(브라우저 밖에서 시작).
    if request.method == "POST" and request.headers.get("Sec-Fetch-Site", "") in ("cross-site", "same-site"):
        return render_template("collect_share_result.html", out={"ok": False,
                               "error": "다른 사이트에서 보낸 요청은 받지 않아요 — 앱 공유 시트에서 다시 보내 주세요."},
                               raw=""), 403
    # 앱 v1.1(오너 11-23): 아이폰 앱 공유 확장은 **JSON**으로 받는다(`Accept: application/json` · `X-KG-Source: ios-share`).
    #   인증은 세션 쿠키 또는 `Authorization: Bearer <개인 토큰>`. 미로그인은 로그인 화면(302) 대신 **401 JSON**.
    _app_json = _share_wants_json()
    if _app_json:
        _auth_err = _share_bearer_auth()
        if _auth_err:
            return jsonify({"ok": False, "error": _auth_err, "login": "/auth/login"}), 401
        if not _check_auth():
            return jsonify({"ok": False, "error": "로그인이 풀렸어요 — 고가브릿지 앱을 열어 로그인해 주세요.",
                            "login": "/auth/login"}), 401
    inp = _share_inputs()
    raw, src = _share_pick(inp)
    final_url = inp["final_url"]
    # T5: 단축어 버전 — GET(단축어)인데 v<2면 옛 단축어(판단 로직이 든 것). 안드로이드 POST는 해당 없음.
    from .help_settings import (SHORTCUT_VERSION, bump_share_version, ios_shortcut_link_version, ios_shortcut_url,
                                record_share_arrival)
    # Z2(오너 2026-10-04, 「구버전」 무한 루프): 운영 기록 — 오늘 담긴 공유 6건은 전부 `?text=`만(v 없음 → 0)으로 왔다.
    #   iCloud 링크로 다시 깔아도 같은 단축어 → 또 「구버전」. **링크의 단축어가 실제로 더 새 버전일 때만** 띄운다:
    #   v를 **실제로 실어 보냈고** 그 값이 오너가 적어 둔 링크 버전보다 낮을 때. 링크 버전 모름(0)이면 안 띄운다.
    _link_v = ios_shortcut_link_version()
    old_shortcut = (request.method == "GET" and "v" in request.args and _link_v > 0 and inp["v"] < _link_v)
    _arrival = {"at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "method": request.method,
                "v": inp["v"], "qlen": len(request.query_string or b""), "text_len": len(inp["text"]),
                "clip_len": len(inp["clip"]), "keys": ",".join(sorted(request.values.keys()))[:80],
                "decodes": inp["decodes"], "ticket": bool(inp["ticket"]), "u_len": len(inp["link"])}
    if not _check_auth():
        record_share_arrival({**_arrival, "authed": False, "stage": "login",
                              "reason": "로그인 화면으로 보냄(받은 값은 next에 실어 둠)"})
        if inp["ticket"] and not inp["ticket_err"]:
            # P2: 티켓은 **로그인 뒤에** 연다(그때 저장) — next엔 원문 대신 짧은 티켓만 싣는다.
            from urllib.parse import urlencode
            return redirect(url_for("auth.login", next="/seller/collect/share?" + urlencode(
                {"v": str(inp["v"] or 3), "t": inp["ticket"]})))
        # 로그인하고 **같은 주소로** 돌아온다(POST도 GET 주소로 바꿔 싣는다 — 로그인 뒤엔 GET으로 온다).
        #   이미 서버가 고른 값(raw)을 싣는다 — 로그인 사이 클립보드가 바뀌어도 같은 상품이다.
        q = {"text": raw}
        if inp["v"]:
            q["v"] = str(inp["v"])                       # 버전 게이트가 로그인 뒤에도 같은 판정을 하게
        if final_url:
            q["final_url"] = final_url
        if src:
            q["src"] = src
        from urllib.parse import urlencode
        return redirect(url_for("auth.login", next="/seller/collect/share?" + urlencode(q)))
    bump_share_version(inp["v"])

    # M3-iOS 실측 결함: 단축어가 **무엇을 어떤 키로** 보냈는지 로그로 가른다(원 쿼리·폼 키 — 스크럽 후).
    from urllib.parse import unquote_plus
    _got = (unquote_plus(request.query_string.decode("utf-8", "replace")) if request.method == "GET"
            else "&".join(f"{k}={request.form.get(k, '')}" for k in request.form.keys()))
    logger.info("[share] in method=%s v=%s keys=%s len=%d q=%s", request.method, inp["v"],
                ",".join(sorted(request.values.keys())), len(raw), share_raw_preview(_got, 300))
    # 키마다 원문 길이 + 앞 60자(스크럽 후) — 공유 글·클립보드가 **둘 다 0이면** 앱도 클립보드도 비었다.
    _parts = " ".join(f"{k}(len={len(inp[k])},q={share_raw_preview(inp[k])!r})"
                      for k in ("title", "text", "link", "clip"))
    logger.info("[share] parts v=%s route=%s %s", inp["v"], src or "-", _parts)

    from urllib.parse import urlparse
    from src.collectors.share_text import is_short_link, link_failure_reason, parse_share_text
    preview = share_raw_preview(raw)
    _v2_get = request.method == "GET" and inp["v"] >= SHORTCUT_VERSION
    _route = (_SHARE_ROUTE_SHORTCUT if (_v2_get and raw) else _SHARE_SRC.get(src, "")) or \
        ("둘 다 비어 있음" if not raw else "")
    # Q: 링크는 `u`(URL만 담긴 칸)가 1순위 — text가 잘려 와도 u로 바로 편다. text는 제목 재료로 남는다.
    #   수집 코어(`collect_input`)는 글에서 **첫** 링크를 다시 읽으므로, u 링크를 글 맨 앞에 둔다.
    # 순서 바꾸기는 **단축어 `u=` 길에서만**(GET·v≥2·`u` 키) — 안드로이드 공유(`url=`)·옛 길의 원문 순서는 그대로(O·P 계약).
    _u_key = request.method == "GET" and inp["v"] >= 2 and "u" in request.args
    _u_url = parse_share_text(inp["link"], final_url=final_url).get("url", "") if (inp["link"] and _u_key) else ""
    if _u_url:
        _rest = raw.replace(inp["link"], " ").strip()
        raw = f"{inp['link']} {_rest}".strip()
    url = _u_url or parse_share_text(raw, final_url=final_url).get("url", "")
    # O-5: 실패 **단계** — 수신 길이 → 링크 추출 → 단축링크 해석 → 상품 ID. 어디서 멈췄는지 화면이 말한다.
    _ulen = f" · 링크 칸 {len(inp['link'])}자" if inp["link"] else ""
    stages = [{"key": "recv", "name": "받은 글", "ok": bool(raw),
               "detail": (f"{len(raw)}자" + (f" (단축어 {len(inp['text'])}자 · 클립보드 {len(inp['clip'])}자)"
                                              if not _v2_get else f" (글 {len(inp['text'])}자{_ulen})")) if raw else
               f"0자 — 받은 글이 비어 있어요 (단축어 {len(inp['text'])}자 · 클립보드 {len(inp['clip'])}자{_ulen})"},
              {"key": "link", "name": "링크 찾기", "ok": bool(url) if raw else None,
               "detail": ((urlparse(url).hostname or url[:40]) if url else ("링크 없음" if raw else ""))}]
    ctx = {"raw": raw, "raw_preview": preview, "share_src": _route, "stages": stages,
           "old_shortcut": old_shortcut, "reinstall_url": ios_shortcut_url() or "/seller/guide/iphone"}
    if inp["ticket_err"]:
        stages[0]["detail"] = _TICKET_ERR.get(inp["ticket_err"], inp["ticket_err"])
        record_share_arrival({**_arrival, "authed": True, "route": _route, "stage": "ticket",
                              "reason": inp["ticket_err"]})
        if _app_json:
            return _share_app_json({"ok": False, "error": _TICKET_ERR.get(inp["ticket_err"], "공유 내용을 받지 못했어요 — "
                                    "타오바오 앱에서 다시 공유해 주세요.")})
        return render_template("collect_share_result.html",
                               out={"ok": False, "error": _TICKET_ERR.get(inp["ticket_err"], "공유 내용을 받지 못했어요 — "
                                    "타오바오 앱에서 다시 공유해 주세요.")}, **ctx)
    if not url:
        record_share_arrival({**_arrival, "authed": True, "route": _route,
                              "stage": "recv" if not raw else "link", "reason": "빈 값" if not raw else "링크 없음"})
        if _app_json:
            return _share_app_json({"ok": False, "error": _share_empty_reason(src, raw, inp["v"]) or
                                    link_failure_reason(raw, final_url)})
        return render_template("collect_share_result.html",
                               out={"ok": False, "error": _share_empty_reason(src, raw, inp["v"]) or
                                    link_failure_reason(raw, final_url)}, **ctx)
    from src.api.extension_api import share_collect_core
    # 감독 12-05 밤 2: 아이폰 공유 확장이 사파리 화면에서 읽어 넘긴 값(`page_price`·`page_jsonld` …) — 서버 재수집보다 먼저
    from src.collectors.page_hint import from_values as _page_from
    _page = _page_from(request.values) if _app_json else {}
    # 감독 12-09 아침 6: 앱 공유는 **받아 적고 바로 답한다** — 상품 화면을 읽고 번역하는 8~13초(운영 실측) 동안 확장이 「담는 중…」에 서 있었다.
    #   읽기·저장은 뒤에서(같은 수집 코어), 결과는 앱 목록·푸시로. 이미 담은 상품이면 여기서 바로 그렇게 답한다(조회 1번 · 통신 0).
    if _app_json:
        _fast = _share_fast_accept(raw, url, final_url, _page, _arrival, _route)
        if _fast is not None:
            return _fast
    out, _res = share_collect_core(raw, url=url, seller_id=_seller_id(), seller_ids=_seller_identities(),
                                   final_url=final_url, source="share", **({"page": _page} if _page else {}))
    _rr = str((_res or {}).get("resolve_reason") or out.get("resolve_reason") or "")
    _pid = str(out.get("item_id_taobao") or (_res or {}).get("item_id_taobao") or "")
    if is_short_link(url):
        stages.append({"key": "resolve", "name": "단축 링크 펴기", "ok": _rr == "ok" or bool(_pid),
                       "detail": _SHORT_RESOLVE_LABEL.get(_rr.split(":")[0], _rr or "결과 없음")})
    stages.append({"key": "pid", "name": "상품 번호", "ok": bool(_pid) or (bool(out.get("ok")) and not out.get("partial")),
                   "detail": _pid or ("이미 담은 상품" if out.get("duplicate") else "못 찾음")})
    record_share_arrival({**_arrival, "authed": True, "route": _route,
                          "stage": "saved" if out.get("ok") else "collect",
                          "reason": ("" if out.get("ok") else str(out.get("error") or "")[:80]) or _rr})
    if inp["ticket"] and out.get("ok"):
        try:
            from .share_tickets import mark_used
            mark_used(inp["ticket"])
        except Exception:
            pass
    logger.info("[share] method=%s ok=%s dup=%s partial=%s item=%s", request.method, out.get("ok"),
                out.get("duplicate"), out.get("partial"), out.get("item_id"))
    if _app_json:
        return _share_app_json(out)
    # M5: 담은 그 자리에서 미리보기 → 마켓 선택 → 사전검증 → 등록.
    if out.get("ok") and out.get("item_id"):
        try:
            _it = _get_owned_item(str(out["item_id"]))
            if _it:
                ctx["m5"] = mobile_list_ctx(_it)
        except Exception as exc:
            logger.warning("[M5] 결과 화면 등록 흐름 준비 실패(담기는 됨): %s", exc)
    if not out.get("ok"):
        ctx["pc_hint"] = True   # 주소는 받았는데 못 읽은 경우만 — 「컴퓨터의 고가수집기로는 담을 수 있어요」가 맞는 자리
    return render_template("collect_share_result.html", out=out, **ctx)


def _share_fast_accept(raw: str, url: str, final_url: str, page: dict, arrival: dict, route: str):
    """앱 공유를 받아 적고 바로 답한다(감독 12-09 아침 6). 받아 적지 못했으면 None — 부르는 쪽이 예전 길(기다렸다 답하기)로 간다."""
    from src.services import share_inbox as SI
    from .help_settings import record_share_arrival
    if not SI.enabled():
        return None
    ids = _seller_identities()
    try:
        from .collect_history_store import find_by_product_key
        dup = find_by_product_key(url, seller_ids=ids)
    except Exception as exc:                                       # noqa: BLE001 — 중복 조회 실패가 받기를 막지 않는다(뒤에서 다시 본다)
        logger.warning("[share] 빠른 중복 조회 실패: %s", exc)
        dup = None
    if dup:
        record_share_arrival({**arrival, "authed": True, "route": route, "stage": "saved", "reason": "이미 담은 상품(바로 답함)"})
        return _share_app_json({"ok": True, "duplicate": True, "item_id": dup.get("id"), "title": dup.get("title", ""),
                                "message": "이미 수집한 상품입니다."})
    try:
        job = SI.accept(seller_id=_seller_id(), seller_ids=ids, raw=raw, url=url, final_url=final_url, page=page, source="share")
    except Exception as exc:                                       # noqa: BLE001 — 못 적었으면 「받았어요」라고 하지 않는다
        logger.warning("[share] 받아 적기 실패 — 예전 길로: %s: %s", type(exc).__name__, exc)
        return None
    SI.kick(job["id"])
    record_share_arrival({**arrival, "authed": True, "route": route, "stage": "queued", "reason": "받아 적음 — 뒤에서 담는 중"})
    logger.info("[share] fast-accept job=%s", job["id"])
    return jsonify({"ok": True, "pending": True, "job": job["id"], "dup": False,
                    "headline": "받았어요 ✓", "sub": "상품 내용을 읽는 중이에요 — 잠시 뒤 고가브릿지 앱 목록에 나타나요.",
                    "path": "/seller/collect/history", "source_icon": _source_icon(url)})


@bp.get("/collect/share/inbox.json")
def collect_share_inbox():
    """목록 화면이 읽는 「담는 중 · 담지 못한 줄」(자기 것만 · 공유 글 원문은 싣지 않는다)."""
    _auth_err = _share_bearer_auth()
    if _auth_err or not _check_auth():
        from .i18n import tr, trmsg
        return jsonify({"ok": False, "error": trmsg(_auth_err) or tr("로그인이 필요합니다.")}), 401
    from src.services import share_inbox as SI
    from .i18n import trmsg
    box = SI.for_user(_seller_identities())
    # 담지 못한 사유는 한국어로 저장돼 있다 — 영어로 등록된 화면이 부를 때만 옮긴다(저장된 값 · 한국어 화면은 그대로)
    box["failed"] = [dict(f, error=trmsg(f.get("error"))) for f in box.get("failed") or []]
    return jsonify({"ok": True, **box})


@bp.post("/collect/share/inbox/<job_id>/dismiss")
def collect_share_inbox_dismiss(job_id: str):
    if not _check_auth():
        from .i18n import tr
        return jsonify({"ok": False, "error": tr("로그인이 필요합니다.")}), 401
    from src.services import share_inbox as SI
    return jsonify({"ok": bool(SI.dismiss(job_id, _seller_identities()))})


def _share_wants_json() -> bool:
    """앱 공유 확장 요청인가 — `Accept: application/json` 또는 `X-KG-Source: ios-share`(둘 다 앱이 붙인다)."""
    accept = str(request.headers.get("Accept", "") or "").lower()
    return ("application/json" in accept or
            str(request.headers.get("X-KG-Source", "") or "").strip().lower() == "ios-share")


def _share_bearer_auth() -> str:
    """`Authorization: Bearer <개인 토큰>`이 있으면 확인해 **이 요청만** 그 신원으로 본다. 반환 = 실패 사유(없으면 "").

    헤더가 없으면 "" — 세션 쿠키로 판단한다. 헤더가 있는데 틀리면 사유(쿠키로 몰래 넘어가지 않는다).
    """
    hdr = str(request.headers.get("Authorization", "") or "")
    if not hdr.strip():
        return ""
    from src.api.extension_api import _require_token, auth_failure_reason
    user = _require_token(scopes=["collect.write"])
    uid = str((user or {}).get("user_id") or "")
    if not uid:
        return auth_failure_reason()
    request.environ["kgp.bearer_uid"] = uid
    return ""


def _share_thumb(item: dict) -> str:
    """담은 상품의 대표 사진 한 장(절대 https) — 우리 저장본이 있으면 그것(소싱처 핫링크 차단을 안 탄다)."""
    try:
        extra = json.loads(item.get("extra_json") or "{}") if isinstance(item.get("extra_json"), str) else \
            (item.get("extra") or {})
    except Exception:
        extra = {}
    for cand in list(extra.get("images_stored") or [])[:1] + [item.get("image_url") or ""] + \
            list(extra.get("images") or [])[:1]:
        c = str(cand or "").strip()
        if c.startswith("//"):
            c = "https:" + c
        if c.startswith("https://"):
            return c
        if c.startswith("/"):
            return request.url_root.rstrip("/") + c
    return ""


def _share_app_json(out: dict):
    """앱 공유 확장 응답 — `{ok, item_id, title, thumb, path, dup}`.

    수집 실패도 **200 + ok:false + 사람 말 사유**로 돌려준다 — 앱은 4xx를 「담지 못했어요 (코드)」로만 보여 사유가 묻힌다.
    401은 로그인 풀림에만 쓴다(앱이 「로그인이 풀렸어요」로 안내).
    """
    iid = str(out.get("item_id") or "")
    if out.get("ok") and iid:
        try:
            item = _get_owned_item(iid) or {}
        except Exception:
            item = {}
        _thumb = _share_thumb(item)
        _say = share_sheet_words(out, item, _thumb)
        return jsonify({"ok": True, "item_id": iid,
                        "title": str(out.get("title") or item.get("title") or ""),
                        "thumb": _thumb, "path": f"/seller/m/item/{iid}",
                        "dup": bool(out.get("duplicate")), "partial": bool(out.get("partial")),
                        "message": str(out.get("message") or ""), **_say})
    _err = str(out.get("error") or "담지 못했어요 — 다시 공유해 주세요.")
    return jsonify({"ok": False, "dup": False, "error": _err, "headline": "담지 못했어요", "sub": _err,
                    "source_icon": _source_icon(str(out.get("url") or ""))})


def _source_icon(url: str) -> str:
    """공유 시트 썸네일이 없을 때 쓸 **소싱처 아이콘**(빈 상자 대신). 호스트 파비콘 — 못 정하면 ''."""
    from urllib.parse import urlparse as _up
    host = (_up(url or "").hostname or "").lower()
    if not host:
        return ""
    for short, real in (("a.co", "amazon.com"), ("amzn.", "amazon.com"), ("aliexpress", "aliexpress.com"),
                        ("tb.cn", "taobao.com"), ("taobao", "taobao.com"), ("tmall", "tmall.com")):
        if short in host:
            host = real
            break
    return f"https://www.google.com/s2/favicons?domain={host}&sz=128"


def share_sheet_words(out: dict, item: dict, thumb: str = "") -> dict:
    """오너 11-25 15:56 ④ — 공유 시트 문구를 **담긴 그대로** 만든다(앱은 이 문장을 잘리지 않게 그대로 보인다).

    「수집 목록에 들어갔어요」인데 실제론 빈 초안이던 걸 사실대로: 사진·가격이 없으면 「주소만 담았어요」 +
    다음 행동 하나(「다시 가져오기」 → 그 상품 카드). 반환 `{headline, sub, next_label, next_path, source_icon}`."""
    try:
        ex = json.loads(item.get("extra_json") or "{}") if isinstance(item.get("extra_json"), str) else (item.get("extra") or {})
    except Exception:                                            # noqa: BLE001
        ex = {}
    title = str(out.get("title") or item.get("title") or "").strip()
    if title == "(제목 없음)":
        title = ""
    n_img = len([u for u in (ex.get("images") or []) if u]) or (1 if thumb or item.get("image_url") else 0)
    has_price = bool(str(item.get("price") or ex.get("price") or "").strip())
    iid = str(out.get("item_id") or "")
    words = {"source_icon": "" if thumb else _source_icon(str(item.get("url") or out.get("url") or "")),
             "next_label": "", "next_path": f"/seller/m/item/{iid}"}
    if out.get("duplicate"):
        words.update({"headline": "이미 담은 상품이에요 ✓", "sub": title})
    elif not n_img and not has_price:
        words.update({"headline": "주소만 담았어요",
                      "sub": (title + " — " if title else "") + "사진·가격·옵션은 아직 없어요. PC 고가수집기나 「다시 가져오기」로 채워요.",
                      "next_label": "다시 가져오기"})
    elif not n_img:
        words.update({"headline": "제목·가격만 담았어요",
                      "sub": (title + " — " if title else "") + "사진·옵션은 아직 없어요. 「다시 가져오기」로 채워요.",
                      "next_label": "다시 가져오기"})
    else:
        words.update({"headline": "담았어요 ✓", "sub": title or f"사진 {n_img}장"})
    return words


# P2: 티켓 갈래 → 사람 말.
_TICKET_ERR = {
    "expired": "공유한 지 10분이 지나 내용이 지워졌어요 — 타오바오 앱에서 다시 공유해 주세요.",
    "bad": "주소가 망가져서 공유 내용을 찾지 못했어요 — 타오바오 앱에서 다시 공유해 주세요.",
    "rate": "짧은 시간에 너무 많이 보냈어요 — 1분 뒤에 다시 공유해 주세요.",
    "empty": "단축어가 보낸 글이 비어 있어요 — 「复制链接(링크 복사)」을 누른 뒤 다시 실행해 주세요.",
}


# 단축 링크 펴기 결과(`resolve_short_link.reason`) → 사람 말. 원인은 서버가 본 것 그대로.
_SHORT_RESOLVE_LABEL = {"ok": "폈음", "no_item_in_body": "열렸지만 상품 번호 없음", "timeout": "시간 초과",
                        "error": "서버가 열지 못함", "disabled": "서버 설정으로 꺼 둠", "not_short_link": "필요 없음",
                        "http_200": "열렸지만 상품 번호 없음"}


def _share_empty_reason(src: str, raw: str, ver: int = 0) -> str:
    """받은 게 **비었을 때** 길을 아는 경우의 사유 — 누가 안 넘겼는지가 다르다."""
    if raw.strip():
        return ""
    if ver >= 2:
        return ("단축어가 보낸 글이 비어 있어요 — 타오바오 앱에서 「分享(공유)」 → 「复制链接(링크 복사)」을 "
                "누른 뒤 「고가브릿지수집」을 다시 눌러 주세요.")
    if src == "share":
        return ("공유 시트로 왔는데 내용이 비어 있어요 — 이 앱이 공유에 내용을 넘기지 않았어요. "
                "앱에서 「复制链接(링크 복사)」을 누른 뒤 단축어 앱에서 「고가브릿지수집」을 눌러 주세요.")
    if src == "clip":
        return ("클립보드가 비어 있어요 — 앱에서 「复制链接(링크 복사)」을 먼저 누른 뒤 "
                "「고가브릿지수집」을 눌러 주세요.")
    return ""


_M5_MARKETS = ("coupang", "smartstore", "elevenst", "shopify", "woocommerce")


def _sku_label(sku) -> str:
    if not isinstance(sku, dict):
        return str(sku or "")
    spec = sku.get("spec")
    if isinstance(spec, list) and spec:
        return " / ".join(str(x) for x in spec if str(x).strip())
    props = sku.get("props") or sku.get("options")
    if isinstance(props, list) and props:
        return " / ".join(str((p or {}).get("value") or (p or {}).get("name") or p) for p in props)
    return str(sku.get("name") or sku.get("title") or sku.get("sku_id") or "")


def source_url_example(url: str) -> str:
    """오너 11-25 15:56 — 「원본 주소 넣기」 입력칸 예시는 **그 상품의 소싱처**에 맞게(타오바오 고정 금지)."""
    from urllib.parse import urlparse as _up
    from src.collectors.link_diag import short_link_market
    host = (_up(url or "").hostname or "").lower() if url else ""
    mk = short_link_market(url) if url else ""
    if mk == "amazon" or "amazon." in host:
        return "https://www.amazon.com/dp/B0…"
    if mk == "aliexpress" or "aliexpress." in host:
        return "https://www.aliexpress.com/item/1005….html"
    if "1688." in host:
        return "https://detail.1688.com/offer/….html"
    if "temu." in host:
        return "https://www.temu.com/…-g-6017….html"
    if "tmall." in host:
        return "https://detail.tmall.com/item.htm?id=…"
    if mk == "taobao" or "taobao." in host or host.endswith("tb.cn"):
        return "https://item.taobao.com/item.htm?id=…"
    return "상품 페이지 주소(https://…)"


def _incomplete_reasons(item: dict, product: dict, has_price: bool) -> list:
    """오너 11-25 ③ — 「수집이 덜 됐어요」 사유(저장본만 본다 · 네트워크 0). 하나라도 있으면 등록 단계로 보내지 않는다.
    · 원본 주소로 상품번호(SKU)를 못 냄(공유 짧은 링크만) — 등록과 같은 빌더(`build_dispatch_payload`)
    · 옵션은 있는데 옵션별 가격·재고(SKU) 행이 0
    · 판매가를 낼 원가가 없음"""
    out = []
    try:
        # 주소가 아예 없거나, 공유용 짧은 링크(`e.tb.cn` 등)만 있고 읽어 둔 상품번호·넣은 주소도 없을 때만 — 다른 소싱처 주소는
        #   SKU 규칙이 없어도 멀쩡한 원본 주소다(막지 않는다).
        from src.collectors.share_text import is_short_link
        from .upload_dispatcher import share_item_url
        row_url = str((item or {}).get("url") or "").strip()
        if not row_url or (is_short_link(row_url) and not share_item_url(item)):
            out.append({"code": "no_source_url", "line": "원본 상품 주소가 없어요(공유용 짧은 링크만 있어요) — 주소를 넣거나 다시 가져와 주세요."})
    except Exception as exc:                                     # noqa: BLE001 — 판정 실패는 막는 사유가 아니다
        logger.warning("[M5] 원본 주소 판정 실패: %s", exc)
    try:                                                         # 오너 11-26 진단 1: 아마존 — 썸네일·배지·추천 사진만 있으면 반쪽 수집
        from src.collectors.amazon_pdp import usable_photo as _usable
        _imgs = [u for u in ((product or {}).get("images") or []) if isinstance(u, str)]
        if "amazon" in str((item or {}).get("url") or "").lower() and _imgs:
            _good = sum(1 for u in _imgs if _usable(u))
            if not _good:
                out.append({"code": "no_photos", "line": f"쓸 만한 사진이 없어요(사진 {len(_imgs)}장 모두 썸네일·배지예요) — 다시 가져와 주세요."})
            elif len(_imgs) - _good > _good:     # 옛 수집기(img 태그 긁기)로 읽은 행 — 썸네일·배지·추천이 더 많다(표본 b6809323: 1/14)
                out.append({"code": "no_photos", "line": f"사진 {len(_imgs)}장 중 쓸 만한 건 {_good}장이에요(나머지는 썸네일·배지·추천 상품) — 다시 가져와 주세요."})
    except Exception as exc:                                     # noqa: BLE001
        logger.warning("[M5] 사진 판정 실패: %s", exc)
    try:                                                         # 오너 11-26 오후 ①: 아마존 옵션별 가격(자식 ASIN)
        _ex = json.loads((item or {}).get("extra_json") or "{}") or {}
    except Exception:                                            # noqa: BLE001
        _ex = {}
    _fill = _ex.get("sku_fill") if isinstance(_ex.get("sku_fill"), dict) else {}
    _miss = [m for m in (_ex.get("sku_missing") or []) if isinstance(m, dict)]
    if _fill.get("state") == "pending":
        out.append({"code": "sku_filling", "line": f"옵션별 가격을 읽는 중이에요(조합 {len((_ex.get('amazon_variants') or {}).get('values_by_asin') or {})}개) — 잠시 뒤 다시 열어 주세요."})
        return out
    if _miss and not _ex.get("sku_missing_ack"):
        _k = len([x for x in (_ex.get("skus") or []) if isinstance(x, dict)])
        _ex1 = " · ".join(f"{' / '.join(map(str, m.get('spec') or []))}({m.get('why')})" for m in _miss[:3])
        if _k:
            out.append({"code": "sku_partial", "n": len(_miss),
                        "line": f"옵션 조합 {len(_miss)}개는 가격이 없어요 — {_ex1}{' 외' if len(_miss) > 3 else ''}. 빼고 등록하면 가격 있는 {_k}개만 올라가요."})
        else:
            out.append({"code": "sku_none", "line": f"옵션 조합 {len(_miss)}개 모두 가격을 못 읽었어요 — {_ex1}. 다시 가져와 주세요."})
        return out
    opts = [o for o in ((product or {}).get("options") or []) if isinstance(o, dict) and (o.get("values") or [])]
    if opts and not ((product or {}).get("skus") or []):
        out.append({"code": "no_skus", "line": "옵션은 있는데 옵션별 가격·재고를 못 가져왔어요 — 다시 가져와 주세요."})
    if not has_price:
        out.append({"code": "no_price", "line": "판매가를 낼 원가가 없어요 — 다시 가져와 주세요."})
    return out


def _mark_not_ready(markets: list, product: dict) -> None:
    """오너 11-25 ④ — 판매수수료율을 모르는 마켓(멀티샵 WC 등)은 **고를 수 없게**. 셀러가 판매가를 직접 적었으면 그 값이 이긴다(등록과 같은 판정).
    유저 화면엔 「이 마켓은 아직 준비 중」만, 관리자에겐 무엇을 설정할지(원문)."""
    from src.price import commission_pct
    try:
        if float((product or {}).get("sell_price_krw") or 0) > 0:
            return
    except (TypeError, ValueError):
        pass
    admin = _is_admin_user()
    for m in markets:
        rate, why = commission_pct(str(m.get("code") or "").split(":")[0])     # 계정 접미어(coupang:gogane)는 떼고 마켓으로 판정
        if rate is None:
            m["checked"] = False
            m["not_ready"] = why if admin else "이 마켓은 아직 준비 중"


_PC_FILL_SITES = (("aliexpress.", "알리익스프레스", "알리 앱에서 사진을 길게 눌러 「사진 저장」"),
                  ("amazon.", "아마존", "아마존 앱에서 사진을 길게 눌러 「이미지 저장」"))


def _pc_fill_hint(item: dict, ex: dict, product: dict, taobao: bool, n_images: int) -> dict:
    """오너 11-26 감독 2 — 공유로 **주소만** 담긴 초안(알리 등 서버가 상세를 못 읽는 곳)에 채우는 길 둘을 말한다.
    ① PC 크롬 + 고가수집기로 그 주소를 열면 사진·옵션·가격이 채워진다 ② 폰에서 바로 — 사진 올리기 · 원가 · 옵션.
    타오바오는 자동 보강 줄이 따로 있어 여기서 다루지 않는다. 다 채워진 상품엔 아무것도 안 띄운다."""
    if taobao:
        return {}
    url = str((product or {}).get("url") or (item or {}).get("url") or "")
    host = (urlparse(url).hostname or "").lower() if url else ""
    site = next((s for s in _PC_FILL_SITES if s[0] in host), None)
    if not site or str(ex.get("mode") or "") != "share":
        return {}
    has_price = str((product or {}).get("price") or "").strip() not in ("", "0", "0.0", "0.00")
    if has_price and n_images >= 1:
        return {}
    return {"site": site[1], "url": url, "photo_help": site[2]}


def mobile_list_ctx(item: dict) -> dict:
    """M5(오너 2026-09-30) — 폰에서 **미리보기 → 마켓 선택 → 사전검증 → 등록** 한 흐름의 재료.

    등록 요청은 데스크톱 서랍과 **같은 두 입구**(`/collect/prevalidate`·`/collect/upload`)로 간다 —
    캐너리 등록 경로를 두 벌로 만들지 않는다. 다른 점은 상품 몸통을 폼이 아니라 **저장된 값**에서
    만든다는 것뿐(일괄 등록과 같은 방식) — 폰에서 편집할 칸이 없으니까.
    못 읽은 칸은 비워 둔다(0·임의값 금지) — 부족한 건 「PC 확장에서 보강 필요」로 말한다.
    """
    try:
        ex = json.loads(item.get("extra_json") or "{}") or {}
    except Exception:
        ex = {}
    from src.collectors.collect_status import enrich_axes
    from src.collectors.share_text import is_taobao_family
    # T4: 등록 몸통은 **서버 빌더 하나**(`product_builder.build_product`) — 데스크톱 등록도 같은 빌더를 지난다.
    from .product_builder import build_product
    product = build_product(item, seller_id=_seller_id())
    images = list(product.get("images") or [])
    cp_name, cp_warn = product.get("coupang_name") or "", []
    try:
        from src.uploaders import coupang_title as ct
        cp_warn = list(ct.build_name(_coupang_name_input(item, ex), product.get("coupang_brand_pos") or "front")
                       .get("warnings") or [])[:3] if not ex.get("coupang_name") else []
    except Exception as exc:
        logger.warning("[M5] 쿠팡 상품명 규칙 경고 실패: %s", exc)

    skus = ex.get("skus") if isinstance(ex.get("skus"), list) else []
    # T2·Y6-C: 옵션 값은 등록 계획과 **같은 함수**(option_ko — 오너 수정 → 용어집 → 정리 규칙 → 번역기)로 보여 준다.
    from src.collectors.option_ko import value_ko as resolve_option_value
    from src.uploaders.coupang_options import value_ko_map
    _vko = value_ko_map(product)
    _ov = ex.get("option_value_overrides") if isinstance(ex.get("option_value_overrides"), dict) else {}
    unresolved = set()

    def _ko_label(sku) -> str:
        spec = (sku or {}).get("spec") if isinstance(sku, dict) else None
        if not isinstance(spec, list) or not spec:
            return _sku_label(sku)
        parts = []
        for v in spec:
            r = resolve_option_value(str(v), values_ko=_vko.get(str(v), ""), override=_ov.get(str(v), ""))
            if not r["value"]:
                unresolved.add(str(v))
            parts.append(r["value"] or str(v))
        return " / ".join(parts)

    for _s in skus:
        _ko_label(_s)                                   # 16개 전부 세되, 표는 5줄만
    # Y8 전압·플러그: 판매 제외 SKU는 뒤로·회색·사유(등록 대상에서 빠짐 — 국내 마켓)
    _ordered = sorted(skus, key=lambda s: bool(isinstance(s, dict) and s.get("sale_excluded")))
    sku_rows = [{"label": _ko_label(s) or "(이름 없음)",
                 "price": str((s or {}).get("price") or "") if isinstance(s, dict) else "",
                 "currency": str((s or {}).get("currency") or ex.get("currency") or "") if isinstance(s, dict) else "",
                 "excluded": str((s or {}).get("sale_excluded") or "") if isinstance(s, dict) else ""}
                for s in _ordered[:5]]
    try:
        from src.collectors.voltage_plug import plug_notice_needed as _pnn
        from .notice_texts import PLUG_CN_SHORT as _pcs
        plug_note = _pcs if _pnn(skus) else ""
    except Exception:
        plug_note = ""
    excluded_count = sum(1 for s in skus if isinstance(s, dict) and s.get("sale_excluded"))

    ax = enrich_axes(ex)
    has_price = bool(str(product.get("price") or "").strip() not in ("", "0", "0.0", "0.00"))
    missing = []
    if not has_price:
        missing.append("가격")
    taobao = is_taobao_family(str(product.get("url") or ""))
    if taobao and len(images) < 2:
        missing.append(f"사진(지금 {len(images)}장)")
    if taobao and not skus:
        missing.append("옵션별 가격")
    pc_fill = _pc_fill_hint(item, ex, product, taobao, len(images))   # 오너 11-26 감독 2: 알리 등 공유 초안 — 채우는 두 길
    if pc_fill and not images:
        missing.append("사진(지금 0장)")
    # T3: 위험 플래그(유통기한 임박·떨이 / 가구 레플리카 상표) — 카드에서 먼저 말한다. 사전검증이 같은 판정으로 보류.
    risks = []
    if isinstance(ex.get("risk_skip"), dict) and ex["risk_skip"].get("reason"):
        risks.append("등록 보류: " + str(ex["risk_skip"]["reason"]))          # Y10 「등록 안 함」
    try:
        from src.collectors import ko_polish as _kp3
        _rt = " ".join([str(product.get("title_src") or ""), str(product.get("title") or "")]
                       + [str(v) for o in ((product.get("options") or []) + (product.get("options_src") or []))
                          if isinstance(o, dict) for v in (o.get("values") or [])])
        if _kp3.expiry_hits(_rt):
            risks.append("유통기한 임박·떨이 소싱 — 등록 차단")
        # Y8: 중국 표준 콘센트(五孔·国标插座) — 소싱 제외. Z3-B: 규격표(공급자 props) 값도 본다(이 판정에만)
        _pl = _kp3.cn_plug_hits(_rt + " " + " ".join(str(x) for sp in (product.get("detail_specs") or [])
                                                      if isinstance(sp, (list, tuple)) for x in sp))
        if _pl:
            risks.append(f"중국 표준 콘센트({', '.join(_pl)}) — 소싱 제외(국내 콘센트 규격 다름·KC 대상)")
        _rp = _kp3.replica_hits(_rt)
        if _rp:
            risks.append(f"상표 위험({', '.join(_rp)}) — 등록 보류")
        _ipl = _kp3.ip_hits(_rt)                       # Y6: 영화·게임·애니 IP — 사전검증과 같은 판정
        if _ipl:
            risks.append(f"상표 확인 보류({', '.join(_ipl)}) — 라이선스 확인 전 등록 보류")
    except Exception as exc:
        logger.warning("[M5] 위험 플래그 판정 실패: %s", exc)
    # 픽스처 3호(오너 2026-10-07): 한 옵션 축에 상품 종류가 섞임(茶几 티테이블 · 电视柜 TV장) — 종류는 떼지 않고 값에 남기고 경고만
    mixed = []
    try:
        from src.collectors.option_split import mixed_types as _mt
        _osr = product.get("option_split") if isinstance(product.get("option_split"), dict) else {}
        mixed = list(_osr.get("mixed_types") or [])
        if not mixed:
            for o in (product.get("options_src") or product.get("options") or []):
                if isinstance(o, dict):
                    mixed = _mt([str(v.get("name") if isinstance(v, dict) else v) for v in (o.get("values") or [])])
                    if mixed:
                        break
    except Exception as exc:
        logger.warning("[M5] 상품 종류 섞임 판정 실패: %s", exc)
    brand_values = _brand_value_rows(product)            # F: 옵션 값·규격표 값의 상표 — 보류 아님, 값만 바꿀 말 제안
    try:                                                  # M5 후속: 음역 의심(「라오첸」) — 표시만, 상품명은 그대로
        from src.collectors.ko_polish import translit_suspects as _tls
        translit = _tls(" ".join([str(product.get("title") or ""), str(cp_name or "")]), str(product.get("title_src") or ""))
    except Exception:
        translit = []
    blocked = ""
    if ax["is_draft"] and not ax["gate_ready"]:
        blocked = ("가격이 없어 등록할 수 없어요 — 아래 「폰에서 사진·원가 넣기」에 원가를 적거나, PC에서 고가수집기로 이 상품을 열면 채워져요."
                   if pc_fill else "가격이 없어 등록할 수 없어요 — PC에서 고가수집기로 이 상품을 열면 채워집니다.")
    incomplete = _incomplete_reasons(item, product, has_price)       # 오너 11-25 ③: 반쪽 수집은 등록 단계로 보내지 않는다
    if incomplete and not blocked:
        blocked = "수집이 덜 됐어요 — " + incomplete[0]["line"]

    connected = {}
    try:
        from . import market_credentials as mc
        connected = mc.connected_markets(_seller_id(), _M5_MARKETS)
    except Exception as exc:
        logger.warning("[M5] 마켓 연결 상태 조회 실패: %s", exc)
    from .upload_dispatcher import MARKET_LABELS
    markets = [{"code": m, "label": MARKET_LABELS.get(m, m), "connected": bool(connected.get(m)),
                "checked": False} for m in _M5_MARKETS]
    markets, market_pick = _market_rows(markets, product)
    _mark_registered(markets, ex)                       # M7: 이미 등록한 마켓은 기본 체크 해제 + 경고
    _mark_not_ready(markets, product)                   # 오너 11-25 ④: 수수료율 모르는 마켓 = 체크박스 비활성(유저엔 env 이름 없이)
    # 12-30 감독(사용성 2차 3): 연결한 마켓이 하나도 없으면 아무것도 미리 고르지 않는다 — 「현재 선택 1개」 옆에 「연결 안 됨」이 떴다.
    none_connected = bool(markets) and not any(m.get("connected") for m in markets)
    if none_connected:
        for m in markets:
            m["checked"] = False
    from .listing_status import records as _mk_records
    from .listing_status import chips as _mk_chips
    from .listing_status import rejected as _ls_rejected, left_markets as _ls_left, left_label as _ls_left_label
    market_chips = _mk_chips(ex)                         # Y7-K: 마켓당 칩 하나 + 중복 배지
    return {"item_id": str(item.get("id") or ""), "title": product["title"] or "(제목 없음)",
            "thumb": product["thumbnail"], "images_count": len(images),
            "price": str(product.get("price") or "") if has_price else "",
            "currency": str(product.get("currency") or ""),
            "coupang_name": cp_name, "coupang_warnings": cp_warn,
            "sku_rows": sku_rows, "sku_count": len(skus), "missing": missing,
            "plug_note": plug_note, "excluded_count": excluded_count,
            "unresolved": sorted(unresolved),
            "brand_romanized": ex.get("brand_romanized") if isinstance(ex.get("brand_romanized"), dict) else None,
            "needs_pc": bool(missing), "pc_fill": pc_fill, "currencies": MANUAL_CURRENCIES, "blocked": blocked, "markets": markets, "market_pick": market_pick, "incomplete": incomplete,
            "none_connected": none_connected,
            "src_example": source_url_example(str(item.get("url") or "")),
            # 오너 11-25 15:56 ③: 쿠팡이 실제로 반려한 마켓(원문+한 줄) · 반쪽 등록으로 남은 마켓
            "rejected": _ls_rejected(ex), "left": _ls_left(ex), "left_label": _ls_left_label(_ls_left(ex)),
            "market_chips": market_chips,
            "market_records": _market_records(ex),       # M8: 「마켓 등록본」 — 데스크톱과 같은 줄
            "product": product,
            "risks": risks, "mixed_types": mixed, "brand_values": brand_values, "translit": translit, "auto_enrich": _m5_auto(ex, str(item.get("id") or ""), str(item.get("url") or "")), **_m5_ship(product),
            **_m5_video(ex), **_m5_photo_fix(ex, str(item.get("url") or "")),
            # 오너 11-27 ② ⓐ: 카드가 열리면 기억된 마켓으로 사전검증을 저절로(읽기 · 전송 0) — 덜 됐거나 막혔으면 안 돈다
            "auto_pv": _m5_auto_pv(markets, blocked, incomplete)}


def _m5_auto_pv(markets: list, blocked, incomplete) -> bool:
    if os.getenv("M5_AUTO_PREVALIDATE", "1").strip().lower() in ("0", "false", "no", "off"):
        return False
    if blocked or incomplete:
        return False
    return any(m.get("checked") and m.get("connected") and not m.get("registered") and not m.get("not_ready") for m in markets or [])


def _m5_photo_fix(ex: dict, url: str = "") -> dict:
    """오너 11-26 저녁 ①: 「다시 가져오기」 결과 한 줄 + 이미 스스에 올라간 상품이면 「바뀐 사진을 스스에 다시 보내기」(오너 탭 · 두 번).
    사진이 작은 판으로 올라갔는데 아직 다시 안 가져왔으면 「다시 가져오기」 버튼(아마존만 서버가 바로 읽는다)."""
    try:
        from src.services import photo_fix as _pf
        j = _pf.judge(ex) or {}
        kind = _server_refetch_kind(url)
        line = _pf.refetch_line(ex) if kind == "amazon" else (_pf.taobao_line(ex) if kind == "taobao" else "")
        return {"refetch_result": {"line": line, "resend": _pf.resend_targets(ex),
                                   "state": j.get("state") or "", "fix_line": j.get("line") or "",
                                   "can_refetch": bool(kind), "kind": kind,
                                   "images": len([u for u in (ex.get("images") or []) if isinstance(u, str) and u])}}
    except Exception as exc:                                     # noqa: BLE001 — 카드는 그대로 그린다
        logger.warning("[M5] 사진 고침 판정 실패: %s", exc)
        return {"refetch_result": {"line": "", "resend": [], "state": "", "fix_line": "", "can_refetch": False, "kind": "", "images": 0}}


def _m5_video(ex: dict) -> dict:
    """M5 후속: 무음 동영상 카드 재료 — 원본이 있었을 때만. 마켓마다 보내나(공식 근거 문장)."""
    src = str(((ex.get("provider_detail") or {}).get("video_url")) or "")
    rec = ex.get("video") if isinstance(ex.get("video"), dict) else None
    if not (src or rec):
        return {"video": None, "video_lines": [], "video_why": "", "video_why_raw": ""}
    from src.media.video_silent import market_lines
    # 실패 사유 원문(ProxyError: HTTPSConnectionPool… 같은 예외 글)은 일반 화면에 그대로 내지 않는다 — 앞 구절만,
    #   원문은 관리자에게만(진단용). 픽스처 3호 캡처가 잡음(2026-10-07).
    why = str((rec or {}).get("why") or "")
    short = why.split(" — ")[0].strip()
    if not short or ":" in short or "Error" in short:
        short = "동영상을 받거나 바꾸지 못했어요"
    try:
        from src.auth.admin_resolver import is_admin_session
        admin = bool(is_admin_session(session)[0])
    except Exception:
        admin = False
    return {"video": rec or {"state": "pending", "source_url": src}, "video_lines": market_lines(_M5_MARKETS),
            "video_why": short, "video_why_raw": why if admin else "", "video_code": str((rec or {}).get("code") or "")}


@bp.post("/collect/<item_id>/video-reconvert")
def collect_video_reconvert(item_id):
    """Y6-C D: 「다시 변환」 — 원본 동영상에서 무음 mp4를 다시 만든다(고정 인코딩 한 줄). 백그라운드, 응답은 기다리지 않는다."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if not item:
        return jsonify({"ok": False, "error": "상품을 찾지 못했어요."}), 404
    try:
        ex = json.loads(item.get("extra_json") or "{}") or {}
    except Exception:
        ex = {}
    rec = ex.get("video") if isinstance(ex.get("video"), dict) else {}
    src = str(rec.get("source_url") or (ex.get("provider_detail") or {}).get("video_url") or "")
    if not src:
        return jsonify({"ok": False, "error": "원본 동영상 주소가 없어요."}), 409
    from src.services import taobao_auto as _ta
    owner = str(item.get("seller_id") or item.get("user_id") or _seller_id())
    ex["video"] = {"state": "pending", "source_url": src, "at": datetime.now(timezone.utc).isoformat(), "retry": True}
    from . import collect_history_store as _chs
    _chs.update(str(item_id), seller_ids=_seller_identities(), extra_json=json.dumps(ex, ensure_ascii=False))
    if not _ta.kick_video(owner, str(item_id), src):
        return jsonify({"ok": False, "error": _for_seller("지금은 동영상을 다시 가져올 수 없어요. 문의해 주세요.", "동영상 수집이 꺼져 있어요(VIDEO_COLLECT=0).")}), 409
    return jsonify({"ok": True, "state": "pending"})


def _brand_value_rows(product: dict) -> list:
    """F(오너 2026-10-06) — 등록에 실제로 나가는 옵션 값(해석 체인 결과)·규격표 값에 상표·브랜드 색 이름이 있나.
    운영 실측: 쿠팡 고가네 16401838524 옵션 「디올 블루 미디 스커트」가 통과(상표 게이트가 상품명만 봤다).
    걸리면 상품은 보류하지 않고 값마다 바꿀 말을 낸다 — `{kind: option|spec, orig, where, value, suggest, hits, applicable, why}`.
    옵션은 `orig`(원문 값) → `option_value_overrides`로, 규격표는 그 칸 값을 바꾼다(`/collect/<id>/brand-value-fix`)."""
    try:
        from src.collectors import ko_polish as _kp
        from src.uploaders.coupang_options import _resolve_option_value as _resolve_raw, value_ko_map
        vko = value_ko_map(product)
        ov = product.get("option_value_overrides") if isinstance(product.get("option_value_overrides"), dict) else {}
        opts = [o for o in (product.get("options") or []) if isinstance(o, dict)]
        from src.collectors import option_ko as _okx
        _axn = [a["name_ko"] for a in _okx.options_view(product)]     # Y7-I: 축 이름은 한 함수(원문 열쇠)
        cand = []                                           # (kind, orig, where, 나가는 값)
        for k in product.get("skus") or []:
            spec = k.get("spec") if isinstance(k, dict) else None
            for i, v in enumerate(spec if isinstance(spec, list) else []):
                cand.append(("option", str(v), (_axn[i] if i < len(_axn) else "") or "옵션", str(v)))
        for i, o in enumerate(opts):
            for v in o.get("values") or []:
                sv = str(v.get("name") if isinstance(v, dict) else v)
                cand.append(("option", sv, (_axn[i] if i < len(_axn) else "") or "옵션", sv))
        for sp in product.get("detail_specs") or []:
            if isinstance(sp, (list, tuple)) and len(sp) >= 2:
                cand.append(("spec", str(sp[1]), f"규격표 {sp[0]}", str(sp[1])))
        rows, seen = [], set()
        for kind, orig, where, v in cand:
            if (kind, orig) in seen or not orig.strip():
                continue
            seen.add((kind, orig))
            out = v
            if kind == "option":
                # Y7-J: 카드는 **상표 게이트 전** 값을 본다(나가는 값은 게이트가 이미 고친다 — 카드는 무엇을 고쳤는지 보여 준다)
                out = _resolve_raw(v, values_ko=vko.get(v, ""), override=ov.get(v, "")).get("value") or v
            for r in _kp.brand_value_suggestions([(where, out)]):
                rows.append(dict(r, kind=kind, orig=orig))
        return rows
    except Exception as exc:
        logger.warning("[M5] 옵션 값 상표 판정 실패(막지 않음): %s", exc)
        return []


@bp.post("/collect/<item_id>/brand-value-fix")
def collect_brand_value_fix(item_id: str):
    """F — 카드의 「제안대로 바꾸기」: 서버가 같은 판정(`_brand_value_rows`)을 다시 돌려 바꿀 수 있는 값만 적용한다.
    옵션 = `option_value_overrides[원문] = 제안`(해석 순서 0번 — 원문·SKU는 그대로) · 규격표 = 그 칸 값(원본은 `detail_specs_src`)."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if item is None:
        return jsonify({"ok": False, "error": "항목을 찾을 수 없습니다."}), 404
    try:
        ex = json.loads(item.get("extra_json") or "{}") or {}
    except Exception:
        ex = {}
    from .product_builder import build_product
    rows = _brand_value_rows(build_product(item, seller_id=_seller_id()))
    todo = [r for r in rows if r["applicable"]]
    if not todo:
        return jsonify({"ok": False, "error": "바꿀 수 있는 값이 없어요 — 남은 값은 직접 넣어 주세요.", "rows": rows}), 400
    import copy as _copy
    import datetime as _dt
    ov = dict(ex.get("option_value_overrides") or {})
    specs = [list(sp) if isinstance(sp, (list, tuple)) else sp for sp in (ex.get("detail_specs") or [])]
    applied = []
    for r in todo:
        if r["kind"] == "option":
            ov[r["orig"]] = r["suggest"]
        else:
            ex.setdefault("detail_specs_src", _copy.deepcopy(ex.get("detail_specs") or []))
            for sp in specs:
                if isinstance(sp, list) and len(sp) >= 2 and str(sp[1]) == r["orig"]:
                    sp[1] = r["suggest"]
        applied.append({"kind": r["kind"], "value": r["value"], "suggest": r["suggest"]})
    ex["option_value_overrides"] = ov
    if specs:
        ex["detail_specs"] = specs
    ex["brand_value_fix"] = {"at": _dt.datetime.now(_dt.timezone.utc).isoformat(), "applied": applied,
                             "left": [r["value"] for r in rows if not r["applicable"]]}
    from . import collect_history_store
    ok = collect_history_store.update(item_id, seller_id=item.get("seller_id") or _seller_id(),
                                      extra_json=json.dumps(ex, ensure_ascii=False))
    if not ok:
        return jsonify({"ok": False, "error": "저장하지 못했어요 — 잠시 뒤 다시 눌러 주세요."}), 502
    return jsonify({"ok": True, "applied": applied, "left": ex["brand_value_fix"]["left"]})


def _m5_auto(ex: dict, item_id: str = "", url: str = "") -> dict:
    """Z3 자동 경로(오너 2026-10-05) — 서버 mtop 보강 상태 한 줄. 켜졌을 때만 「채우는 중」, 실패면 사유 + (c) 수동."""
    rec = ex.get("auto_enrich") if isinstance(ex.get("auto_enrich"), dict) else {}
    st = str(rec.get("state") or "")
    if st == "manual":
        code = str(rec.get("kind") or "")
        if code in ("provider_quota", "provider_cap") and item_id:
            # Z3-C(오너 2026-10-07): 하루 한도에 막힌 건은 이월 대기 — 한도가 풀리면 서버가 자동으로 채운다.
            try:
                from src.services import onebound_carry as _carry
                pos = _carry.position(item_id)
            except Exception:
                pos = 0
            if pos:
                return {"state": "carry", "kind": code, "position": pos,
                        "line": f"상품정보 일일 한도 — 내일 자동으로 채워져요 (대기 {pos}번째)"}
        if code == "provider_quota":
            # 오너 지시(2026-10-07): 온바운드 4013(已超量) — 키 일일 한도. 오늘은 자동 수집을 다시 부르지 않는다(건당 과금).
            return {"state": "manual", "kind": code,
                    "line": "상품정보 서비스 일일 한도 — 내일 다시 또는 충전 후. "
                            "지금 넣으려면 아래 「사진 추가」·「옵션 직접 입력」을 써 주세요."}
        return {"state": "manual", "kind": code,
                "line": f"자동 수집 실패{('(' + code + ')') if code else ''} — {str(rec.get('reason') or '사유 없음').rstrip('.')}. "
                        "아래 「사진 추가」·「옵션 직접 입력」으로 넣어 주세요."}
    if st == "done":
        c = rec.get("counts") or {}
        _pd = ex.get("provider_detail") if isinstance(ex.get("provider_detail"), dict) else {}
        return {"state": "done", "line": f"서버가 자동으로 채웠어요 — 사진 {c.get('images', 0)}장 · 옵션 {c.get('skus', 0)}개 · 상세 이미지 {c.get('detail_images', 0)}장"
                                         + (" · 동영상 없음" if _pd.get("name") and not _pd.get("video_url") else "")
                                         + (f" · 가격 기준 {rec['price_asof']}" if rec.get("price_asof") else "")}
    try:
        from src.services import taobao_auto as _ta
        from src.collectors.share_text import is_taobao_family as _is_tb
        # 오너 11-26 캡처에서 잡힘: 알리·아마존 초안에도 「서버가 채우는 중」이 떴다(서버 자동 보강은 타오바오만) — 주소로 가른다
        if _ta.enabled() and str(ex.get("enrich_state") or "") == "pending" and (not url or _is_tb(url) or ex.get("item_id_taobao")):
            return {"state": "running", "line": "서버가 사진·옵션을 채우는 중이에요(몇 초 — 새로고침하면 보여요)."}
    except Exception:
        pass
    return {}


def _m5_ship(product: dict) -> dict:
    """Z6(오너 2026-10-08): 폰 카드 배송비 — 배송비 엔진(퍼센티 배대지 요율표) 결과 그대로.
    세 줄(실제 무게 비용 / 부피 무게 비용 / 적용 배송비) · 해운/항공 토글 · 대형화물 배지 · LCL 견적 · 무게·치수 입력칸."""
    try:
        from .shipping_ratio import estimate, origin_of
        est = estimate(product, _seller_id())
        origin = origin_of(product)
        mi = product.get("ship_input") if isinstance(product.get("ship_input"), dict) else {}
        return {"ship_line": est.get("line") or "", "ship_origin": origin, "ship_est": est,
                "ship_mode": est.get("mode") or "", "ship_mode_label": est.get("mode_label") or "",
                "ship_lines": est.get("lines") or [], "ship_bulky": bool(est.get("bulky")),
                "ship_lcl_line": est.get("lcl_line") or "", "ship_jeju_line": est.get("jeju_line") or "",
                "ship_need_input": bool(est.get("need_input")), "ship_input": mi,
                "ship_version": est.get("table_date") or ""}
    except Exception as exc:
        logger.warning("[M5] 배송비 판정 실패: %s", exc)
        return {"ship_line": "", "ship_origin": "", "ship_est": {}, "ship_mode": "", "ship_mode_label": "",
                "ship_lines": [], "ship_bulky": False, "ship_lcl_line": "", "ship_jeju_line": "",
                "ship_need_input": False, "ship_input": {}, "ship_version": ""}


def coupang_preview_data(item: dict) -> dict:
    """T4(오너 2026-09-30-H) — 「쿠팡에서 보이는 모습」 재료. **전송 0회.**

    등록과 같은 사슬을 지난다: 서버 빌더(`build_product`) → `coupang_uploader.option_form`
    (= prepared_input → prepare_product → 카테고리 메타 → SKU 계획). 카테고리 메타를 못 받으면(자격·네트워크)
    **예상 모습**으로 보여 주고 그렇다고 적는다 — SKU 이름은 등록과 같은 해석 체인, 판매가는 같은 식(`with_sku_prices`).
    할인 전 가격은 보여 주지 않는다(오너 결정 대기 — 할인율 표시는 표시광고 금칙과 겹친다).
    """
    from .product_builder import build_product
    from . import market_credentials as mc
    from src.services import image_translate_store as its
    product = build_product(item, seller_id=_seller_id())
    ex = json.loads(item.get("extra_json") or "{}") or {}
    out = {"ok": True, "name": product.get("coupang_name") or product.get("title") or "",
           "images": list(product.get("images_effective") or [])[:10],
           "detail_images": its.effective_images(ex, kind="detail",
                                                 originals=product.get("detail_images") or [])[:12],
           "shipping": "해외구매대행 · 주문 후 출고까지 7일 · 개인통관고유부호 필요",
           "items": [], "holds": [], "notes": [], "category": "", "meta_ok": False, "estimated": False}
    summ = its.effective_summary(ex)
    out["promo_excluded"] = len(summ.get("promo_excluded") or [])
    from .upload_dispatcher import UploadDispatcher
    out["ad_claims"] = UploadDispatcher._ad_claim_hits(product, "coupang")
    form = None
    _why = ""
    try:
        from src.channel_sync import coupang_uploader as _cu
        with mc.seller_market_env(_seller_id(), ["coupang"]):
            form = _cu.option_form(product)
    except Exception as exc:
        _why = type(exc).__name__
        logger.warning("[쿠팡 미리보기] 카테고리 기준 조회 실패(예상 모습): %s", exc)
    if not _why and not (form and form.get("ok")):
        _why = "카테고리 예측 실패" if (form or {}).get("error") else "option_form 실패"
    # J4: 카테고리는 잡았는데 메타를 못 받은 경우도 「예상 모습」이다 — 계획이 메타 없이 짠 것.
    _meta_missing = bool(form and form.get("ok") and not form.get("meta_ok"))
    if _meta_missing:
        _why = "카테고리 메타 빈 응답"
    try:                                                     # J4: 「예상 모습」 발생률(24h) — 메타 캐시 판단 근거
        from src.services import preview_stats as _ps
        _ps.record(bool(_why), _why)
    except Exception:
        pass
    if form and form.get("ok"):
        out.update(category=str(form.get("category") or ""), meta_ok=bool(form.get("meta_ok")),
                   holds=list(form.get("holds") or []), notes=list(form.get("notes") or []),
                   # S3: 자동으로 붙인 옵션 축(폰 미리보기에도 「자동 매핑 — 확인」)
                   auto_axes=[a for a in (form.get("axis_names") or []) if a.get("confirm") and a.get("meta")])
        items = form.get("items") or []
        out["items"] = [{"label": str(i.get("label") or " / ".join(i.get("spec") or []) or "(이름 없음)"),
                         "price": i.get("sell_price_krw"), "stock": i.get("stock"),
                         "confirm": bool(i.get("confirm"))} for i in items]
        if _meta_missing:
            out["estimated"] = True
            out["notes"] = ["쿠팡 카테고리 기준을 받지 못해 예상 모습이에요 — 사전검증에서 다시 확인해요."] + out["notes"]
    else:
        out["estimated"] = True
        out["notes"] = ["쿠팡 카테고리 기준을 불러오지 못해 예상 모습이에요 — 사전검증에서 다시 확인해요."]
        try:
            from src.channel_sync.coupang_uploader import prepared_input
            pi = prepared_input(product)
        except Exception:
            pi = product
        from src.uploaders.coupang_options import resolve_option_value, value_ko_map
        vko = value_ko_map(product)
        ov = product.get("option_value_overrides") or {}
        for k in pi.get("skus") or []:
            if not isinstance(k, dict):
                continue
            parts, ok = [], True
            for v in k.get("spec") or []:
                r = resolve_option_value(str(v), values_ko=vko.get(str(v), ""), override=ov.get(str(v), ""))
                ok = ok and bool(r["value"])
                parts.append(r["value"] or str(v))
            out["items"].append({"label": " / ".join(parts) or "(이름 없음)", "price": k.get("sell_price_krw"),
                                 "stock": k.get("stock"), "confirm": True, "unresolved": not ok})
    out["unresolved"] = sum(1 for h in out["holds"] if "미해석" in h or "옮기지 못했습니다" in h) or \
        sum(1 for i in out["items"] if i.get("unresolved"))
    prices = [int(i["price"]) for i in out["items"] if isinstance(i.get("price"), (int, float)) and i["price"]]
    if not prices:
        # 12-30 감독(사용성 2차 2): 옵션이 없는 상품은 줄마다 값이 없어 「판매가를 아직 못 냈어요」였는데, 바로 아래
        #   「쿠팡 노출 미리보기」는 같은 상품에 값을 보였다. 두 카드가 같은 식(등록이 보내는 값 — `sell_price_in`)을 쓴다.
        #   그 식이 값을 못 내면 두 카드 다 값이 없다.
        try:
            _one, _ = UploadDispatcher.sell_price_in(dict(product), "KRW", "coupang")
            if _one:
                prices = [int(_one)]
        except Exception as exc:                                 # noqa: BLE001
            logger.warning("[쿠팡 미리보기] 판매가 산정 실패: %s", exc)
    out["price_min"], out["price_max"] = (min(prices), max(prices)) if prices else (None, None)
    return out


@bp.get("/m/item/<item_id>/coupang-preview")
def mobile_coupang_preview(item_id: str):
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if item is None:
        return jsonify({"ok": False, "error": "항목을 찾을 수 없습니다."}), 404
    try:
        return jsonify(coupang_preview_data(item))
    except Exception as exc:
        logger.warning("[쿠팡 미리보기] 실패: %s", exc)
        return jsonify({"ok": False, "error": _for_seller("미리보기를 만들지 못했어요. 잠시 뒤 다시 열어 주세요.", f"미리보기를 만들지 못했어요 — {type(exc).__name__}")}), 500


@bp.get("/m/item/<item_id>")
def mobile_list_flow(item_id: str):
    """M5 — 폰에서 담은 상품 하나를 미리보고 바로 마켓에 등록하는 화면(로그인 뒤 원래 자리로 복귀)."""
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.full_path.rstrip("?")))
    item = _get_owned_item(item_id)
    if item is None:
        return render_template("collect_share_result.html", out={
            "ok": False, "error": "이 상품을 찾을 수 없어요 — 목록에서 다시 골라 주세요."}), 404
    return render_template("mobile_list_flow.html", m5=mobile_list_ctx(item))


def item_timeline(item: dict) -> dict:
    """캐너리 측정(오너 2026-09-28 「쿠팡 성공률」) — **저장된 시각만으로** 단계별 소요를 낸다.

    수집(행 생성) → 보강 완료(`image_check.at`, 중국 소싱처) → 자동 번역 첫·마지막 장(`images_ko[].at`) →
    등록 성공(`uploaded[].at`, 마켓별). 기록이 없는 단계는 **없음**으로 둔다(지어낸 시각 0).
    오너 클릭 수는 서버가 모른다 — 측정표에 사람이 적는다.
    """
    from datetime import datetime as _dt

    def _p(s):
        s = str(s or "").strip().replace("Z", "+00:00")
        if not s:
            return None
        try:
            d = _dt.fromisoformat(s)
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    try:
        ex = json.loads(item.get("extra_json") or "{}")
    except Exception:
        ex = {}
    steps = [("수집", _p(item.get("collected_at")))]
    ic = ex.get("image_check") if isinstance(ex.get("image_check"), dict) else {}
    steps.append(("보강 완료", _p(ic.get("at"))))
    ko = [x for x in (ex.get("images_ko") or []) + (ex.get("detail_images_ko") or []) + (ex.get("sku_images_ko") or [])
          if isinstance(x, dict)]
    ts = sorted(t for t in (_p(x.get("at")) for x in ko if x.get("status") == "done") if t)
    steps.append(("번역 첫 장", ts[0] if ts else None))
    steps.append(("번역 마지막 장", ts[-1] if ts else None))
    for u in ex.get("uploaded") or []:
        if isinstance(u, dict) and u.get("market"):
            steps.append((f"등록 성공 · {u.get('label') or u.get('market')}", _p(u.get("at"))))
    base = steps[0][1]
    out, prev = [], base
    for name, t in steps:
        out.append({"step": name, "at": t.isoformat() if t else "",
                    "since_collect_s": int((t - base).total_seconds()) if (t and base) else None,
                    "since_prev_s": int((t - prev).total_seconds()) if (t and prev) else None})
        if t:
            prev = t
    return {"item_id": item.get("id"), "steps": out}


@bp.get("/collect/preview/<item_id>/timeline")
def collect_item_timeline(item_id: str):
    """캐너리 측정용 — 이 상품의 단계별 시각·소요(저장된 값만)."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if item is None:
        return jsonify({"ok": False, "error": "항목을 찾을 수 없습니다."}), 404
    return jsonify({"ok": True, **item_timeline(item)})


@bp.get("/guide/phone")
def guide_phone():
    """옛 주소(#799) — M3-iOS 보충(오너 2026-09-28)부터 「아이폰에서 수집하기」(공개)로 옮겼다."""
    return redirect(url_for("seller_console.guide_iphone"))


# M3-iOS 보충 — 캡처 자리 6개(A1~A3 설치 · B1~B3 사용). 오너 실기기 캡처를 이 폴더에 넣으면 그 자리에 뜬다.
_IPHONE_SHOTS_DIR = os.path.join(os.path.dirname(__file__), "static", "help", "iphone")


def _iphone_shots(keys) -> dict:
    """`{자리: 주소}` + `_dups`(R3). 같은 파일(내용 해시 같음)을 여러 자리에 올렸으면 **첫 자리만** 사진을 띄우고
    나머지 자리는 `_dups[자리] = 첫 자리`로 「같은 사진 — C1 참고」라고 말한다(같은 사진 넷이 줄줄이 뜨지 않게)."""
    import hashlib
    out, seen, dups = {}, {}, {}
    for k in keys:
        for ext in ("png", "jpg", "webp"):
            path = os.path.join(_IPHONE_SHOTS_DIR, f"{k}.{ext}")
            if os.path.exists(path):
                try:
                    with open(path, "rb") as f:
                        h = hashlib.md5(f.read()).hexdigest()
                except OSError:
                    h = ""
                if h and h in seen:
                    dups[k] = seen[h]
                else:
                    if h:
                        seen[h] = k
                    out[k] = f"/seller/static/help/iphone/{k}.{ext}"
                break
    out["_dups"] = dups
    return out


def _share_base() -> str:
    # 단축어에 넣을 주소는 **운영 주소**다(개발 서버의 localhost를 안내하면 폰에서 안 열린다).
    return (os.getenv("APP_BASE_URL", "") or "https://kohganepercentiii.com").strip().rstrip("/")


@bp.get("/guide/iphone")
def guide_iphone():
    """화면 A — 「설치하기」(유저용 · **로그인 없이** 본다: 설치 전에 보는 화면이다)."""
    from .help_settings import ios_shortcut_url
    return render_template("guide_iphone.html", screen="install", shots=_iphone_shots(("a1", "a2", "a3")),
                           shortcut_link=ios_shortcut_url(), host=_share_base().split("://", 1)[-1])


@bp.get("/guide/iphone/use")
def guide_iphone_use():
    """화면 B — 「사용하기」(유저용 · 공개)."""
    return render_template("guide_iphone.html", screen="use", shots=_iphone_shots(("b1", "b2", "b3")),
                           shortcut_link="", host=_share_base().split("://", 1)[-1])


@bp.get("/guide/iphone/photos")
def guide_iphone_photos():
    """화면 D(Z3, 오너 2026-10-04) — 「폰에서 사진·옵션 넣기」(공개). PC가 없는 유저가 등록까지 가는 수동 경로."""
    return render_template("guide_iphone.html", screen="photos", shots=_iphone_shots(("d1", "d2", "d3")),
                           shortcut_link="", host=_share_base().split("://", 1)[-1])


@bp.route("/admin/ko-polish", methods=["GET", "POST"])
def admin_ko_polish():
    """T1(오너 2026-09-30-H) — 번역 정리 규칙표(판촉어 삭제·용어 치환·표시광고 금칙) — **재배포 없이** 고친다.

    기본표는 `src/collectors/ko_polish_rules.json`, 여기서 저장한 JSON이 있으면 그것이 이긴다(app_state).
    「확인」은 입력한 문장 한 줄을 규칙에 돌려 결과를 바로 보여 준다.
    """
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.full_path))
    if not _is_admin_user():
        abort(403)
    from src.collectors import ko_polish as kp
    msg, err, trial = "", "", None
    if request.method == "POST":
        if request.form.get("action") == "reset":
            kp.save_rules_override(None)
            msg = "기본표로 되돌렸어요."
        elif request.form.get("action") == "try":
            t = request.form.get("sample", "")
            ov = kp.option_value(t)
            trial = {"in": t, "option": kp.shorten(ov["value"] or ov["draft"]), "left": ov["left"],
                     "cn": kp.strip_cn(t), "title": kp.polish_ko(t), "ban": kp.ban_hits(t)}
        else:
            try:
                data = json.loads(request.form.get("rules", "") or "{}")
                if not isinstance(data, dict):
                    raise ValueError("JSON 객체({ … })여야 합니다")
                kp.save_rules_override(data)
                msg = "저장했어요 — 1분 안에 모든 워커가 새 표를 씁니다."
            except (ValueError, json.JSONDecodeError) as exc:
                err = f"저장하지 못했어요 — {exc}"
    cur = kp.rules()
    return render_template("admin_ko_polish.html", rules_json=json.dumps(cur, ensure_ascii=False, indent=1),
                           version=cur.get("version", ""), rules_hash=kp.rules_hash(cur), msg=msg, err=err,
                           trial=trial)


@bp.route("/guide/iphone/make", methods=["GET", "POST"])
def guide_iphone_make():
    """화면 C — 오너용 「단축어 만들기」 + iCloud 설치 링크 붙여넣기(관리자만)."""
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.full_path))
    if not _is_admin_user():
        abort(403)
    from .help_settings import ios_shortcut_url, save_ios_shortcut_url
    msg, err = "", ""
    if request.method == "POST":
        try:
            saved = save_ios_shortcut_url(request.form.get("shortcut_url", ""), request.form.get("shortcut_version", ""))
            msg = "저장했어요 — 설치 화면의 버튼이 이 링크로 열립니다." if saved else "지웠어요 — 설치 화면은 「준비 중」으로 보입니다."
        except ValueError as exc:
            err = str(exc)
    from .help_settings import ios_shortcut_link_version, share_arrivals, share_version_counts
    # T5: 동작 셋 — `v=2&text=[단축어 입력]&clip=[클립보드]`(clip이 맨 뒤 — 인코딩 없이 와도 서버가 되살린다).
    return render_template("guide_iphone_make.html",
                           share_url=f"{_share_base()}/seller/collect/share?v=2&text=",
                           share_in_url=f"{_share_base()}/seller/collect/share-in", share_base=_share_base(),
                           shortcut_link=ios_shortcut_url(), shortcut_link_version=ios_shortcut_link_version(),
                           msg=msg, err=err,
                           version_counts=share_version_counts(), arrivals=share_arrivals(),
                           shots=_iphone_shots(("a1", "a2", "a3", "b1", "b2", "b3", "c1", "c2", "c3", "c4", "c5", "c6")))


def _extract_reviews(html: str, limit: int = 20) -> list[dict]:
    """페이지 HTML에서 리뷰를 best-effort 추출(JSON-LD 우선 + 보수적 휴리스틱).

    추출 못 하면 빈 리스트(정직 — 가짜 리뷰 생성 금지).
    """
    reviews: list[dict] = []
    if not html:
        return reviews
    try:
        from bs4 import BeautifulSoup
        import json as _json
        soup = BeautifulSoup(html, "html.parser")

        # 1) JSON-LD review (가장 신뢰도 높음)
        for s in soup.find_all("script", type="application/ld+json"):
            try:
                data = _json.loads(s.string or s.get_text() or "")
            except Exception:
                continue
            for obj in (data if isinstance(data, list) else [data]):
                if not isinstance(obj, dict):
                    continue
                revs = obj.get("review") or obj.get("reviews")
                if isinstance(revs, dict):
                    revs = [revs]
                if not isinstance(revs, list):
                    continue
                for r in revs:
                    if not isinstance(r, dict):
                        continue
                    body = str(r.get("reviewBody") or r.get("description") or "").strip()
                    if not body:
                        continue
                    rating = None
                    rr = r.get("reviewRating")
                    if isinstance(rr, dict):
                        rating = rr.get("ratingValue")
                    author = r.get("author")
                    if isinstance(author, dict):
                        author = author.get("name")
                    reviews.append({"body": body[:500], "rating": rating,
                                    "author": str(author or "")[:60]})

        # 2) 보수적 휴리스틱(JSON-LD가 적을 때만): class에 review가 포함된 짧은 텍스트 블록
        if len(reviews) < 3:
            for el in soup.find_all(attrs={"class": True}):
                cls = " ".join(el.get("class") or []).lower()
                if "review" not in cls or "reviews" == cls:
                    continue
                txt = el.get_text(" ", strip=True)
                if 15 <= len(txt) <= 400:
                    reviews.append({"body": txt[:400], "rating": None, "author": ""})
                if len(reviews) >= limit:
                    break
    except Exception as exc:
        logger.debug("리뷰 추출 실패: %s", exc)

    # 중복 제거
    seen, out = set(), []
    for r in reviews:
        b = r.get("body", "")
        if not b or b in seen:
            continue
        seen.add(b)
        out.append(r)
        if len(out) >= limit:
            break
    return out


@bp.get("/collect/receiver")
def collect_receiver():
    """북마클릿 postMessage 수신 페이지 (Phase 219).

    북마클릿이 새 탭으로 이 페이지를 열고(로그인 세션), 페이지 HTML·이미지·메타를
    postMessage로 전달한다. 이 페이지가 같은 출처로 `/seller/collect/receive`에 저장 요청 →
    '수집됨'만 표시하고 편집 페이지로 이동하지 않는다(내 계정 수집 이력에서 확인).

    ※ 로그인 페이지로 튕기지 않도록 페이지 렌더는 인증 게이트를 두지 않는다(저장 POST에서만
    인증 확인). 미로그인 시 페이지 안에서 친절히 '로그인' 버튼을 보여준다.
    """
    return render_template("collect_receiver.html", authed=_check_auth())


@bp.post("/collect/receive")
def collect_receive():
    """북마클릿이 보낸 페이지 데이터(HTML 포함)를 받아 이미지·상세·리뷰까지 수집·저장.

    Request JSON: {url, title, price, currency, description, images[], html, translate}
    Response: {ok, id, history_url}
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    data = request.get_json(force=True, silent=True) or {}
    url = (data.get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        return jsonify({"ok": False, "error": "올바른 상품 URL이 아닙니다."}), 400

    translate = data.get("translate", True) is not False
    html = data.get("html") if isinstance(data.get("html"), str) else ""
    client_images = [str(i).strip() for i in (data.get("images") or []) if str(i or "").strip()]

    # 1) 페이지 HTML 서버 파싱(이미지/상세/옵션) — 봇 차단 사이트도 브라우저 DOM 기반으로 수집
    draft = None
    if html:
        try:
            from src.collectors.universal_scraper import UniversalScraper
            scraped = UniversalScraper().parse_html(html, url)
            draft = _scraped_to_draft(scraped)
        except Exception as exc:
            logger.warning("receiver HTML 파싱 실패: %s", exc)

    if draft is None:
        draft = {
            "url": url, "source": "bookmarklet_meta", "title": "", "title_en": "",
            "title_ko": "", "description": "", "images": [], "price": None,
            "price_original": 0.0, "currency": "USD", "options": [],
        }

    # 2) 클라이언트가 보낸 메타/이미지로 빈 값 보강(사용자가 본 화면 우선)
    if not (draft.get("title") or "").strip() and data.get("title"):
        draft["title"] = draft["title_en"] = draft["title_ko"] = str(data["title"])[:300]
    if not (draft.get("description") or "").strip() and data.get("description"):
        draft["description"] = str(data["description"])
    if data.get("price") and not draft.get("price"):
        draft["price"] = str(data["price"])
        try:
            draft["price_original"] = float(str(data["price"]).replace(",", ""))
        except (TypeError, ValueError):
            pass
    if data.get("currency"):
        draft["currency"] = str(data["currency"]) or draft.get("currency") or "USD"
    # 이미지 병합(서버 파싱 + 클라이언트 DOM 이미지), 중복 제거·상한 30
    merged_imgs, seen = [], set()
    for src in list(draft.get("images") or []) + client_images:
        s = str(src or "").strip()
        if s and s not in seen and s.startswith(("http://", "https://")):
            seen.add(s)
            merged_imgs.append(s)
    draft["images"] = merged_imgs[:30]

    # 3) 리뷰 추출(best-effort)
    reviews = _extract_reviews(html) if html else []
    if reviews:
        draft["reviews"] = reviews

    # 의미있는 수집인지 확인
    if not (draft.get("title") or draft.get("images")):
        return jsonify({"ok": False, "error": "상품 정보를 읽지 못했습니다. 상품 상세 페이지인지 확인하세요."}), 200

    draft.setdefault("title_ko", draft.get("title") or "")
    if translate:
        try:
            draft = _translate_draft(draft)
        except Exception as exc:
            logger.warning("receiver 번역 실패(원문 유지): %s", exc)

    images = draft.get("images") or []
    title = draft.get("title_ko") or draft.get("title") or "(제목 없음)"
    try:
        from . import collect_history_store
        item_id = collect_history_store.append(
            source="bookmarklet",
            url=url,
            title=title,
            image=images[0] if images else "",
            price=_canon_price(draft),   # v72b STEP1: 정본 단일 소스(정규화·price 우선)
            currency=draft.get("currency") or "",
            extra=draft,
            seller_id=_seller_id(),
        )
    except _UsageLimitReached as exc:                          # Y15: 이번 달 한도 — 정직 안내 + 요금제 링크
        return jsonify(exc.payload()), 402
    except Exception as exc:
        logger.warning("receiver 수집 이력 저장 실패: %s", exc)
        return jsonify({"ok": False, "error": "수집은 됐지만 이력 저장에 실패했습니다."}), 200

    _register_discovery_candidate_from_collection(url)
    return jsonify({
        "ok": True, "id": item_id,
        "title": title,
        "image_count": len(images),
        "review_count": len(reviews),
        "translated": translate,
        "history_url": "/seller/collect/history",
        "edit_url": f"/seller/collect/preview/{item_id}",
    })


from .upload_dispatcher import market_description  # noqa: E402 — S2: 드로어 미리보기·등록이 같은 함수


def _ensure_outward(item: dict) -> dict:
    """S1 — 등록에 나갈 장 중 **아직 우리 주소인 것**을 보내기 직전에 Cloudinary로 올린다(그 상품만).

    원본은 `run_originals`(공급사에서 받아 올림 — 사이트 상대 경로는 소스 페이지 기준으로 폄),
    번역본은 blob 바이트를 올리고 초안이 그 주소를 가리키게 한다(`run`과 같은 단계, 이 상품만).
    CDN이 없으면 아무것도 안 한다 — 그 장은 아래 도달 확인이 이름을 대고 막는다(가짜 주소 0).
    돌려주는 것은 **다시 읽은 행**(올린 주소가 반영된 것).
    """
    try:
        from src.services import image_cdn_backfill as _cb
        from src.services import image_translate_store as _its
        ex = json.loads(item.get("extra_json") or "{}") or {}
        iid = str(item.get("id") or "")
        missing = _its.outbound_missing(ex, item_id=iid)
        if not missing or not _cb.cdn_ready():
            return item
        if any(p.get("source") != "translated" for p in missing):
            _cb.run_originals([item], limit=20)
        from src.db import image_ko_blobs_pg as _blobs
        _run = _cb._stamp("send")
        for p in missing:
            if p.get("source") != "translated":
                continue
            raw, _ct = _blobs.get(iid, int(p["idx"]), kind=p["kind"])
            if not raw:
                continue
            url, err = _cb._upload(raw, _cb._label(_run, iid, p["idx"], "TENCENT"))
            if url:
                _cb._point_entry_at_cdn(iid, int(p["idx"]), p["kind"], url)
                _blobs.set_cdn(iid, int(p["idx"]), url, kind=p["kind"])
            else:
                logger.warning("[등록] 번역본 CDN 업로드 실패 item=%s idx=%s: %s", iid, p["idx"], err)
        return _get_owned_item(iid) or item
    except Exception as exc:
        logger.warning("[등록] 보내기 전 CDN 올리기 건너뜀(도달 확인이 판정): %s", exc)
        return item


def apply_sku_images(skus, mapping: dict):
    """Y11-U — SKU마다 사진 주소를 번역본으로 바꾼 사본(번역본이 없는 SKU는 원본 그대로). 수집 원본(`extra.skus`)은 손대지 않는다."""
    if not isinstance(skus, list) or not mapping:
        return skus
    out = []
    for k in skus:
        if isinstance(k, dict):
            u = str(k.get("image") or k.get("img") or k.get("pic") or "").strip()
            out.append(dict(k, image=mapping[u]) if u in mapping else k)
        else:
            out.append(k)
    return out


def _outbound_images(product_data: dict, item_id) -> tuple:
    """등록에 **실제로 나갈** 이미지 배열을 만들고 마켓 관점 도달을 잰다 — `(product_data, warn_pages, reach)`.

    등록(`/collect/upload`)과 사전검증(`/collect/prevalidate`)이 **같은 함수**를 지난다(S1).
    `reach`는 `image_reachability.check_all` 결과(확인 자체가 실패하면 None — 막지 않는다).
    """
    _warn_pages = []
    # D2: 마켓에 나가는 이미지는 **번역본 사용 토글을 반영한 배열**이다.
    #   폼이 보낸 목록(사람이 방금 고친 원본 순서)을 기준으로, 저장된 토글을 서버가 매핑한다 —
    #   화면과 서버가 각자 계산하면 「서랍은 한국어인데 마켓은 중국어」가 된다.
    #   **원본 `images`는 건드리지 않는다**(저장 경로는 그대로 폼 값을 쓴다).
    try:
        if item_id:
            _uit = _get_owned_item(item_id)
            if _uit:
                _uit = _ensure_outward(_uit)               # S1: 아직 우리 주소인 장은 지금 CDN으로
                from src.services import image_translate_store as _its
                _uex = json.loads(_uit.get("extra_json") or "{}") or {}
                _eff = _its.effective_images(_uex, item_id=item_id,
                                             originals=product_data.get("images") or [])
                if _eff:
                    product_data["images"] = _eff
                    product_data["thumbnail"] = _eff[0]
                _dt = _its.effective_images(
                    _uex, kind="detail", item_id=item_id,
                    originals=product_data.get("detail_images") or [])
                if _dt:
                    product_data["detail_images"] = _dt
                # F42e: 상세에 **갤러리와 같은 장**이 섞여 있었다(실측: 상세 1·2 = 갤러리 1).
                _g, _d = _its.drop_cross_duplicates(product_data.get("images") or [],
                                                    product_data.get("detail_images") or [])
                product_data["images"], product_data["detail_images"] = _g, _d
                # Y11-U(오너 2026-10-16 14:58): 옵션(SKU) 사진도 번역본으로 — 쿠팡 대표·옵션 썸네일에 원문 사진이 나갔다
                product_data["skus"] = apply_sku_images(product_data.get("skus"), _its.sku_image_map(_uex, item_id=item_id))
                # Y7: 사전검증 판정(대표 사진·이미지 0장)도 **나갈 목록 그대로** — 화면이 렌더 때 받은 목록은 묵었을 수 있다
                #   (「이 장을 대표로」 누른 직후 재검증).
                if _g:
                    product_data["images_effective"] = list(_g)
                _warn_pages = _its.effective_summary(_uex).get("warn_idx") or []
                # Y7-I: 축 이름 덮어쓰기는 서버 저장값을 둘로 나눠 싣는다(화면이 보낸 표를 믿지 않는다 — 원문 아닌 열쇠·쿠팡 메타 이름 분리)
                from src.collectors.option_ko import split_name_overrides as _sno
                product_data["option_name_overrides"], product_data["coupang_option_names"] = _sno(_uex)
                # Y7-O: 옵션 발송 소요(저장본이 정본 — 편집 화면이 보내는 옵션엔 없다) · 「선주문 그래도 등록」
                _lts = [o.get("lead_time") for o in (_uex.get("options") or []) if isinstance(o, dict) and o.get("lead_time")]
                if _lts:
                    product_data["option_lead_time"] = _lts
                if _uex.get("lead_time_override"):
                    product_data["lead_time_override"] = _uex["lead_time_override"]
                # Y7-G: 사전검증이 만든 상세 자동 초안 — 등록도 같은 자리에서 싣는다(셀러 텍스트가 없을 때만 쓰인다)
                if isinstance(_uex.get("detail_auto"), dict):
                    product_data["detail_auto"] = _uex["detail_auto"]
                # 반려 사유 자동 수정(오너 2026-10-13) — 사전검증이 고친 글자를 등록도 같은 자리에서 싣는다
                #   (화면 값이 원래 값 그대로일 때만 — 셀러가 손으로 고친 칸은 셀러가 이긴다 · 되돌린 기록은 안 싣는다)
                if isinstance(_uex.get("reject_autofix"), dict):
                    from src.services import reject_autofix as _raf
                    product_data.update(_raf.apply(product_data, _uex["reject_autofix"]))
                # Y8: 사전검증 AI 수정 — 등록도 사전검증이 본 값 그대로(화면이 새로고침 전 값을 보내도)
                from src.services import ai_fix as _aif
                _aif.overlay(product_data, _uex)
                # 순찰 148 H-rep: 쿠팡 대표 자동 정리본·대표 바꾸기 필요는 저장본이 정본(등록·사전검증이 같은 값을 본다)
                from src.services import rep_auto_clean as _rac
                product_data["rep_need_change"] = str(_uex.get("rep_need_change") or "")
                if isinstance(_uex.get("rep_auto_clean"), dict):
                    product_data["rep_auto_clean"] = dict(_uex["rep_auto_clean"])
                    product_data["rep_auto_clean_valid"] = bool(_rac.valid(_uex))
    except Exception as exc:
        logger.warning("[등록] 번역본 반영 실패(원본으로 계속): %s", exc)

    # D2b: **외부 관점**으로 이미지가 열리는지 본다. 마켓은 우리 세션 쿠키가 없다.
    try:
        from src.services import image_reachability as _reach
        _gal = list(product_data.get("images") or [])
        _det = list(product_data.get("detail_images") or [])
        # F28: **어느 장인지**를 결과에 달아 보낸다.
        _labels = ([f"갤러리 {i + 1}번째" for i in range(len(_gal))]
                   + [f"상세 {i + 1}번째" for i in range(len(_det))])
        _rc = _reach.check_all(_gal + _det, labels=_labels)
    except Exception as exc:
        # 확인 자체가 실패하면 **막지 않는다** — 우리 네트워크 사정이 셀러의 벽이 되면 안 된다.
        logger.warning("[등록] 도달성 확인 건너뜀: %s", exc)
        _rc = None
    return product_data, _warn_pages, _rc


#: Y14-2 — 끝나면 힙을 돌려줄 무거운 요청(마켓 등록 = 사진 받기·축소·업로드 · 본문 다시 보내기)
_RELEASE_AFTER = {"seller_console.collect_upload", "seller_console.collect_naver_resend_detail"}


def _html_head(resp) -> bytes:
    """응답 본문 앞머리(평문). 앱의 gzip 훅이 먼저 돌아 압축돼 있으면 풀어서 본다."""
    data = resp.get_data()
    if (resp.headers.get("Content-Encoding") or "").lower() == "gzip":
        import gzip
        data = gzip.decompress(data)
    return data[:2048]


@bp.after_app_request
def _remember_query_lang(resp):
    """`?lang=en|ko`로 연 랜딩·콘솔·로그인 화면은 그 언어를 `/i18n/set`과 같은 쿠키로 기억한다(다음 화면도 같은 언어)."""
    try:
        from .i18n import query_lang
        lang = query_lang(request)
        path = request.path or ""
        if (lang and request.method == "GET" and resp.status_code == 200 and resp.mimetype == "text/html"
                and (path == "/" or path == "/seller" or path.startswith("/seller/") or path.startswith("/auth/"))
                # 그 언어로 실제로 그려진 화면만 기억한다 — 한국어로만 있는 화면(`<html lang="ko">`)이
                #   `?lang=en`을 받았다고 쿠키만 영어로 바꾸면, 화면은 그대로인데 다음 화면이 바뀐다.
                and not resp.is_streamed and not resp.direct_passthrough
                and f'<html lang="{lang}"'.encode() in _html_head(resp)):
            yr = 60 * 60 * 24 * 365
            resp.set_cookie("kgp_lang", lang, max_age=yr, samesite="Lax")
            resp.set_cookie("kgp_region_dismissed", "1", max_age=yr, samesite="Lax")
    except Exception:
        pass
    return resp


@bp.after_request
def _seller_worker_scope(resp):
    if request.endpoint == "seller_console.static" and request.view_args.get("filename") == "sw.js":
        resp.headers["Service-Worker-Allowed"] = "/seller/"
        resp.headers["Cache-Control"] = "no-cache"
    return resp


@bp.after_request
def _release_after_heavy(resp):
    if request.endpoint in _RELEASE_AFTER:
        from src.utils import rss as _rss_rel
        _rss_rel.release(str(request.endpoint).rsplit(".", 1)[-1])
    return resp


#: 상품 수집 화면(`/seller/collect`)이 부르는 JSON 주소 — 사유 한 줄은 아래층(수집 코어 · 등록 몸통 · 마켓)이 한국어로 만든다.
#: 만든 자리는 그대로 둔다(같은 값을 등록 잡 기록 · 폰 알림 · 텔레그램 회신 · 수집 목록이 읽는다) — **내보낼 때** 옮긴다.
_COLLECT_SAY = frozenset({
    "seller_console.collect_preview", "seller_console.collect_bulk", "seller_console.collect_localize",
    "seller_console.collect_save", "seller_console.collect_upload", "seller_console.collect_upload_job",
    "seller_console.collect_item_state",
    "seller_console.collect_receive"})                       # 북마클릿 받는 화면(/seller/collect/receiver)의 저장 주소
#: 사람이 읽는 칸(문장) · 정해진 이름이 드는 칸(마켓 · 항목 이름). 상품 제목 · 주소 · 초안은 데이터라 손대지 않는다.
_SAY_TEXT = ("error", "message", "reason", "hint", "carry", "save_error")
_SAY_NAME = ("market_label", "label")


def _collect_say_row(row: dict) -> None:
    from .i18n import tr, trl, trmsg
    for key in _SAY_TEXT:
        if isinstance(row.get(key), str) and row[key]:
            row[key] = trmsg(row[key])
    for key in _SAY_NAME:
        if isinstance(row.get(key), str) and row[key]:
            row[key] = trmsg(trl(row[key]))
    if row.get("title") == "(제목 없음)":                       # 제목을 못 읽은 줄에 서버가 채운 말 — 상품 제목이 아니다
        row["title"] = tr("(제목 없음)")


def _collect_say_body(body: dict) -> None:
    """수집 화면 JSON의 사람용 칸을 옮긴다 — 맨 위 · 줄 목록(`results` · `missing`) · 등록 결과(`result.results`) · 잡 본문(`body`)."""
    _collect_say_row(body)
    for key in ("results", "missing"):
        for row in body.get(key) or ():
            if isinstance(row, dict):
                _collect_say_row(row)
    result = body.get("result")
    if isinstance(result, dict):
        for row in result.get("results") or ():
            if isinstance(row, dict):
                _collect_say_row(row)
    if isinstance(body.get("body"), dict):
        _collect_say_body(body["body"])


@bp.after_request
def _collect_say(resp):
    """영어로 등록된 화면이 부른 수집 JSON만 옮긴다 — 한국어 화면 · 한국어 모드의 답은 한 바이트도 안 바뀐다."""
    if request.endpoint not in _COLLECT_SAY:
        return resp
    try:
        from flask import current_app
        from .i18n import screen_is_en
        if not screen_is_en() or not resp.is_json:
            return resp
        body = resp.get_json(silent=True)
        if isinstance(body, dict):
            _collect_say_body(body)
            resp.set_data(current_app.json.dumps(body))
    except Exception as exc:                                    # noqa: BLE001 — 옮기다 넘어져도 답은 나간다(한국어 그대로)
        logger.warning("[i18n] 수집 화면 응답 옮기기 실패: %s", exc)
    return resp


@bp.post("/collect/upload")
def collect_upload():
    """마켓 업로드 트리거 (JSON).

    Request body: {"product": {...}, "markets": ["coupang", "smartstore"], "target_margin_pct": 22}
    Response: {"ok": true, "result": {...}}

    순찰 77(오너 2026-10-24): 화면이 `"async": true`로 보내면 사전검증과 같은 잡 모양 — 즉시 202 + 잡 id, 몸통(아래 `_collect_upload_run`)은
    잡 스레드에서, 결과는 `GET /collect/upload/job/<id>`(끝나면 이 함수가 돌려줬을 **같은 JSON·상태 코드**). 등록 한 건이 네이버 CDN 업로드·
    쿠팡 SKU 호출로 25~30초 요청 스레드를 붙잡던 것을 없앤다. 일회성 줄(`oneshot_ops.register`)·`async` 없는 호출은 예전처럼 끝까지 동기.
    """
    if _no_seller_identity():                                    # 게이트 뒤의 겹 — 신원 없이 등록 잡·디스패처로 가지 않는다
        return jsonify({"ok": False, "error": "로그인이 필요합니다.", "login": "/auth/login"}), 401
    data = request.get_json(force=True, silent=True) or {}
    if data.get("async"):
        from src.services.oneshot_ops import current_row as _oneshot_row
        if _oneshot_row() is None:
            return _upload_start_job(data)
    return _collect_upload_run(data)


_UP_JOB_KEY = "upload_job:"
#: 등록 잡은 한 번에 하나 — 사진 업로드가 겹치면 인스턴스 메모리 상한(Z10-C)에 걸린다. 뒤 잡은 앞 잡이 끝나길 기다린다.
_UP_SEM = __import__("threading").Semaphore(1)


def _resp_parts(resp) -> tuple:
    """뷰 반환값(Response 또는 (Response, code)) → `(본문 dict, 상태 코드)`."""
    r, code = (resp if isinstance(resp, tuple) else (resp, None))
    body = r.get_json(silent=True) if hasattr(r, "get_json") else None
    return (body if isinstance(body, dict) else {"ok": False, "error": "등록 응답을 읽지 못했어요"}), int(code or getattr(r, "status_code", 200))


def _upload_start_job(data: dict, *, request_id=None, selection=None):
    import contextvars as _cv
    import threading as _th
    import uuid as _uuid
    from src.utils.instance import holder as _holder
    if request_id is not None and (not isinstance(request_id, str) or not re.fullmatch(r"[0-9a-f]{32}", request_id)):
        return jsonify(ok=False, error="등록 작업 번호가 올바르지 않습니다."), 400
    job_id = request_id or _uuid.uuid4().hex
    now = datetime.now(timezone.utc)
    _bulk_ids = data.get("item_ids") if isinstance(data.get("item_ids"), list) else None
    markets = [str(m) for m in (data.get("markets") or [])]
    initial = {
        "state": "running", "owner": _seller_id(), "item_id": str(data.get("item_id") or "")[:64],
        "markets": markets[:12] if _bulk_ids is None else markets,
        "started_at": now.isoformat(),
        "started_ts": now.timestamp(), "holder": _holder(),
        **({"bulk_total": len(_bulk_ids), "bulk_ids": _bulk_ids, "items": []} if _bulk_ids is not None else {})}
    # 복구용 선택 목록은 작업 기록에만 둔다. 워커에는 이번 묶음의 data만 전달한다.
    if selection is not None:
        initial["selection_ids"] = selection
    receipt = {"ok": True, "job_id": job_id, "poll": f"/seller/collect/upload/job/{job_id}", "poll_sec": 3}
    if request_id:
        import hashlib
        initial["request_hash"] = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
        created = False

        def reserve(current):
            nonlocal created
            if current:
                return current
            created = True
            return initial

        saved = _pv_store().state_update(_UP_JOB_KEY + job_id, reserve)
        if not created:
            if (saved.get("owner") != initial["owner"] or saved.get("request_hash") != initial["request_hash"]
                    or saved.get("selection_ids") != selection):
                return jsonify(ok=False, error="등록 작업 번호가 일치하지 않습니다. 등록 내역을 확인해 주세요."), 409
            return jsonify(receipt), 202
    else:
        _pv_store().state_set(_UP_JOB_KEY + job_id, initial)
    body = {k: v for k, v in data.items() if k != "async"}
    # 요청 컨텍스트(세션 — 셀러·공유 판정)를 그대로 잡 스레드로(사전검증 잡과 같은 방식)
    try:
        _th.Thread(target=_cv.copy_context().run, args=(_upload_job, job_id, body), daemon=True,
                   name=f"upload-job-{job_id[:8]}").start()
    except RuntimeError:
        _pv_store().state_update(_UP_JOB_KEY + job_id, lambda cur: {
            **cur, "state": "interrupted", "error": "등록 작업을 시작하지 못했습니다."
        } if cur == initial else cur)
        return jsonify(ok=False, error="등록 작업을 시작하지 못했습니다."), 503
    return jsonify(receipt), 202


def _upload_job(job_id: str, data: dict) -> None:
    import time as _time
    from src.utils import stall_guard as _sg
    t0 = _time.monotonic()
    _sg.begin("upload_job:" + job_id[:8], limit=120)
    # 순찰 80: 일회성 줄이 띄운 잡도 「화면 등록」처럼 잰다(`reg_job`) — 복사된 컨텍스트의 줄 표시를 잡 안에서만 지운다
    from src.services.oneshot_ops import _CURRENT_ROW as _oneshot_row_var
    _row_tok = _oneshot_row_var.set(None)
    # 여러 개 등록(`item_ids`)은 **상품 하나마다** 차례를 기다린다 — 오래 걸리는 묶음이 낱개 등록을 막지 않게.
    _bulk = isinstance(data.get("item_ids"), list)
    try:
        with (__import__("contextlib").nullcontext() if _bulk else _UP_SEM):
            waited = round(_time.monotonic() - t0, 1)
            try:
                body, code = _resp_parts(_bulk_upload_run(data, job_id=job_id) if _bulk else _collect_upload_run(data))
            except Exception as exc:                             # noqa: BLE001 — 잡이 죽어도 「끝남 + 사유」는 남긴다
                logger.warning("[등록 잡] %s 실패: %s", job_id[:8], exc)
                body, code = {"ok": False, "error": _for_seller(_UPLOAD_FAIL_SELLER, f"업로드 중 오류: {exc}")}, 500
        st = _pv_store()
        cur = st.state_get(_UP_JOB_KEY + job_id) or {}
        cur.update(state="done", http_status=code, body=body, wait_sec=waited,
                   sec=round(_time.monotonic() - t0, 1), finished_at=datetime.now(timezone.utc).isoformat())
        st.state_set(_UP_JOB_KEY + job_id, cur)
        logger.info("[등록 잡] %s 끝 status=%s %.1fs(대기 %.1fs)", job_id[:8], code, cur["sec"], waited)
        _push_upload_result(cur.get("owner"), cur.get("item_id"), body)
    finally:
        _oneshot_row_var.reset(_row_tok)
        _sg.end()


def push_upload_text(body: dict) -> tuple:
    """등록 잡 결과 → 알림 `(제목, 본문)`. 마켓이 확인한 결과만 말한다(성공 = `success: true`). 판정할 게 없으면 ("", "")."""
    body = body if isinstance(body, dict) else {}
    if body.get("bulk") and body.get("total"):                    # 여러 개 등록 — 상품마다 울리지 않고 끝에 한 번
        n, done = int(body["total"]), int(body.get("succeeded") or 0)
        partial = int(body.get("partial") or 0)
        counts = [("partial", "일부 등록"), ("failed", "실패"), ("waiting", "대기"), ("skipped", "건너뜀")]
        if body.get("unknown"):
            # unknown은 기존 failed 또는 partial에 포함되므로 중복 집계하지 않는다.
            detail = []
            for state, label in counts:
                count = sum(r.get("state") == state and not any(line.get("unknown") for line in r.get("lines", []))
                            for r in body.get("results", []))
                if count:
                    detail.append(f"{count}개 {label}")
            detail.append("다시 등록하기 전에 판매자센터에서 확인해 주세요")
            return f"상품 {n}개 중 {done}개 완료 · {body['unknown']}개 확인 필요", " · ".join(detail)
        if partial or body.get("waiting") or body.get("skipped"):
            detail = [f"{int(body[k])}개 {label}" for k, label in counts if body.get(k)]
            return f"상품 {n}개 중 {done}개 완료, " + ", ".join(detail), "눌러서 상품별 결과 보기"
        if done == n:
            return f"상품 {n}개를 모두 등록했어요", "눌러서 목록 보기"
        return (f"상품 {n}개 중 {done}개 등록했어요" if done else f"상품 {n}개를 등록하지 못했어요"), "상품별 이유는 수집한 상품 화면에 있어요"
    results = list(((body.get("result") or {}).get("results")) or [])
    ok = [r for r in results if r.get("success")]
    bad = [r for r in results if not r.get("success")]
    from .upload_dispatcher import MARKET_LABELS as _ML
    name = lambda r: (r.get("market_label") or _ML.get(str(r.get("market") or ""))  # noqa: E731
                      or str(r.get("market") or "마켓"))
    if body.get("registration_checks") or any(r.get("error_code") == "registration_unknown" for r in results):
        return ("일부 등록 · 확인 필요" if ok else "등록 결과 확인 필요"), "판매자센터에서 상품명과 등록 시각을 확인해 주세요"
    if results:
        if any(r.get("split_failures") for r in ok):
            return "일부만 등록됐어요", "등록 이력에서 실패한 묶음을 확인해 주세요"
        if ok and not bad:
            return "등록됐어요", " · ".join(name(r) for r in ok) + "에 올렸어요"
        if ok:
            return "일부만 등록됐어요", (" · ".join(name(r) for r in ok) + " 성공 · " +
                                     " · ".join(name(r) for r in bad) + " 실패 — 눌러서 사유 보기")
        return "등록하지 못했어요", " · ".join(name(r) for r in bad) + " — 눌러서 사유 보기"
    if body.get("ok") is False and (body.get("error") or body.get("risk")):
        return "등록하지 못했어요", str(body.get("error") or "위험 검사에서 멈췄어요")[:120]
    return "", ""


def _push_upload_result(owner, item_id, body) -> None:
    """앱 v1.1 — 등록 잡이 끝나면 폰에 알린다(키·기기 없으면 조용히). 화면을 떠나 있어도 결과를 안다."""
    try:
        title, text = push_upload_text(body)
        if not title:
            return
        from src.notifications.apns import notify
        iid = str(item_id or "")
        notify(str(owner or ""), title, text, f"/seller/m/item/{iid}" if iid else "/seller/collect/history")
    except Exception as exc:                                      # noqa: BLE001 — 알림이 등록 결과를 막지 않는다
        logger.warning("[apns] 등록 알림 준비 실패: %s", exc)


def _bulk_resume_scope():
    import hashlib
    return hashlib.sha256(_seller_id().encode()).hexdigest()


@bp.get("/collect/upload/job/<job_id>")
def collect_upload_job(job_id: str):
    """등록 잡 결과 — 끝나면 `body`가 동기 등록이 돌려줬을 그 JSON(`http_status` 같이). 재시작으로 끊긴 잡은 `interrupted`."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    # 다른 탭에서 계정을 바꾼 경우 기존 화면이 404를 기록 만료로 오인하지 않도록 한다.
    scope = request.headers.get("X-Bulk-Scope")
    if scope is not None and scope != _bulk_resume_scope():
        return jsonify(ok=False, error="일괄 등록을 시작한 계정으로 로그인해 주세요."), 403
    cur = _pv_store().state_get(_UP_JOB_KEY + str(job_id)[:64]) or {}
    if not cur or str(cur.get("owner") or "") != _seller_id():
        return jsonify({"ok": False, "error": "등록 작업을 찾지 못했어요 — 마켓 상태를 먼저 확인해 주세요."}), 404
    out = {"ok": True, "state": cur.get("state"), "http_status": cur.get("http_status"), "body": cur.get("body"),
           "error": cur.get("error") or "", "sec": cur.get("sec")}
    if "bulk_total" in cur:                                       # 여러 개 등록 — 끝난 상품부터 보여 준다
        out.update(total=cur["bulk_total"], items=cur.get("items") or [], current=cur.get("current") or {},
                   item_ids=cur.get("bulk_ids", []), markets=cur.get("markets", []))
        if "selection_ids" in cur:
            out["selection_ids"] = cur["selection_ids"]
    response = jsonify(out)
    response.cache_control.no_store = True
    return response


#: 한 번에 등록하는 상품 수 — 한 상품 25~30초(순찰 77 실측). 넘으면 조용히 자르지 않고 나눠 달라고 말한다.
BULK_UPLOAD_MAX = 100


def _bulk_market_line(market: str, state: str, message: str, **more) -> dict:
    from .upload_dispatcher import MARKET_LABELS, hand_label
    return {"market": market, "market_label": MARKET_LABELS.get(market) or hand_label(market), "state": state, "message": message, **more}


def _bulk_upload_one(item_id: str, markets: list, margin) -> dict:
    """여러 개 등록의 한 상품 — **낱개 등록과 같은 몸통**(`_collect_upload_run`)을 지나 같은 검사·같은 기록을 남긴다.

    이미 등록된 마켓·옛 등록본이 있는 마켓은 빼고 올린다(`confirm_duplicate`를 대신 눌러 주지 않는다).
    `state`: done 다 올라감 · partial 일부만 · waiting 나중에 보냄 · skipped 올릴 마켓 없음 · failed 못 올림.
    """
    item = _get_owned_item(item_id)
    if not item:
        return {"id": item_id, "title": "", "ok": False, "state": "failed", "lines": [],
                "error": "수집한 상품을 찾지 못했어요. 지운 상품인지 확인해 주세요."}
    try:
        extra = json.loads(item.get("extra_json") or "{}") or {}
    except (TypeError, ValueError):
        extra = {}
    row = {"id": item_id, "title": str(extra.get("title_ko") or item.get("title") or "(제목 없음)"), "lines": []}
    rest = []
    hand_only = 0
    from .upload_dispatcher import hand_market as _hand_market
    for m in markets:
        dup = _already_registered(item, [m])
        if _hand_market(m) is not None:
            hand_only += 1
            row["lines"].append(_bulk_market_line(m, "skipped", "자동 등록이 아직 안 되는 마켓이라 보내지 않았어요 — 마켓 연결 화면에서 준비해 주세요"))
        elif _relist_only(item, [m]):
            row["lines"].append(_bulk_market_line(m, "skipped", "예전에 올린 상품이 있어 새로 올리지 않았어요"))
        elif dup:
            no = str(dup[0].get("shown_no") or "")
            row["lines"].append(_bulk_market_line(m, "skipped", "이미 등록돼 있어 건너뛰었어요" + (f" (상품번호 {no})" if no else "")))
        else:
            rest.append(m)
    if not rest:
        if hand_only and hand_only == len(row["lines"]):          # 등록된 곳이 없는데 「이미 등록」이라고 하지 않는다
            return {**row, "ok": False, "state": "skipped",
                    "error": "자동 등록이 아직 안 되는 마켓만 골랐어요 — 마켓 연결 화면에서 준비해 주세요"}
        return {**row, "ok": False, "state": "skipped", "error": "고른 마켓에는 이미 등록돼 있어요"}
    # 마진: 상품에 따로 저장한 값이 먼저, 없으면 이번에 고른 값(편집창과 같은 순서)
    saved = extra.get("target_margin_pct")
    price = extra.get("price") or item.get("price")
    body, _code = _resp_parts(_collect_upload_run({
        "item_id": item_id, "product": {"item_id": item_id, **({"price": price} if price else {})}, "markets": rest,
        "target_margin_pct": saved if saved not in (None, "") else margin}))
    if not body.get("ok"):
        checks = body.get("registration_checks") or {}
        for m in rest:
            if checks and m not in checks:
                row["lines"].append(_bulk_market_line(m, "skipped", "다른 마켓의 결과 확인이 필요해 보내지 않았어요"))
            else:
                row["lines"].append(_bulk_market_line(m, "failed", str(body.get("error") or "등록하지 못했어요"),
                                                      unknown=m in checks))
        return {**row, "ok": False, "state": "failed", "error": str(body.get("error") or "등록하지 못했어요"),
                "reason": next((k for k in ("needs_dup_confirm", "risk", "unreachable", "needs_confirm", "enrich_required",
                                            "relist_only") if body.get(k)), "")}
    rd = body.get("result") or {}
    unloaded = 0
    for r in rd.get("results") or []:
        # 등록 기능을 불러오지 못한 줄은 「대기」가 아니다 — 뒤에서 다시 보내 주는 것이 없다. 실패로 적고 그 문장을 보인다.
        no_module = not r.get("success") and r.get("error_code") == "module_missing"
        if no_module and r.get("queued"):
            unloaded += 1
        st = "done" if r.get("success") else ("waiting" if r.get("queued") and not no_module else "failed")
        if r.get("split_failures"):
            st = "partial"
        row["lines"].append(_bulk_market_line(
            str(r.get("market") or ""), st, str(r.get("message") or ""), hint=r.get("hint") or "",
            unknown=r.get("error_code") == "registration_unknown",
            details=[str(d) for d in (r.get("details") or [])][:8], action_url=r.get("action_url") or "",
            action_label=r.get("action_label") or "", external_url=r.get("external_url") or ""))
    ok, bad, wait = (int(rd.get(k) or 0) for k in ("succeeded", "failed", "queued"))
    moved = min(unloaded, wait)                                   # 합계가 그 줄을 「대기」로 셌으면 실패 쪽으로 옮긴다
    bad, wait = bad + moved, wait - moved
    partial = any(line["state"] == "partial" for line in row["lines"])
    state = ("partial" if bad or wait or partial else "done") if ok else ("waiting" if wait and not bad else "failed")
    return {**row, "ok": state == "done", "state": state, "result": rd}


def _bulk_upload_run(data: dict, job_id: str = ""):
    """여러 개 등록 몸통 — 동기 호출과 등록 잡 공용. 잡이면 상품 하나가 끝날 때마다 결과를 적어 화면이 바로 보여 준다."""
    ids = list(dict.fromkeys(str(i) for i in (data.get("item_ids") or []) if str(i).strip()))
    markets = list(dict.fromkeys(str(m).strip() for m in (data.get("markets") or []) if str(m).strip()))
    results: list = []

    def _note(current: dict) -> None:
        if not job_id:
            return
        st = _pv_store()
        cur = st.state_get(_UP_JOB_KEY + job_id) or {}
        # `started_ts`도 같이 민다 — 재시작 회수가 「10분 넘게 도는 남의 잡」을 끊긴 것으로 보는데, 묶음은 10분을 넘긴다.
        cur.update(state="running", items=[{k: v for k, v in r.items() if k != "result"} for r in results],
                   current=current, started_ts=datetime.now(timezone.utc).timestamp())
        st.state_set(_UP_JOB_KEY + job_id, cur)

    for n, item_id in enumerate(ids, 1):
        _note({"n": n, "id": item_id})
        with (_UP_SEM if job_id else __import__("contextlib").nullcontext()):
            if job_id:
                from src.utils import stall_guard as _sg
                _sg.begin(f"upload_job:{job_id[:8]}:{n}", limit=120)
            try:
                results.append(_bulk_upload_one(item_id, markets, data.get("target_margin_pct")))
            except Exception as exc:                              # noqa: BLE001 — 한 상품이 죽어도 나머지는 올린다
                logger.warning("[여러 개 등록] %s 실패: %s", item_id, exc)
                results.append({"id": item_id, "title": "", "ok": False, "state": "failed", "lines": [],
                                "error": "등록 결과를 확인하지 못했어요. 다시 시도하기 전에 마켓에서 확인해 주세요."})
    _note({})
    try:                                                          # 건너뛴 마켓이 빠진 채 기억되지 않게 고른 그대로 다시 적는다
        from . import market_pick as _mp
        _mp.save_last(_mp.scope(_seller_id(), _shared_markets()), markets)
    except Exception as exc:                                      # noqa: BLE001
        logger.warning("[마켓 선택] 지난 선택 기억 실패: %s", exc)
    n_of = lambda s: sum(1 for r in results if r["state"] == s)   # noqa: E731
    if job_id:
        results = [{k: v for k, v in r.items() if k != "result"} for r in results]
    # 기존 집계와 별도로 일부 등록을 포함한 확인 대상 상품 수를 센다.
    unknown = sum(any(line.get("unknown") for line in r["lines"]) for r in results)
    return jsonify({"ok": True, "bulk": True, "unknown": unknown, "total": len(ids), "succeeded": n_of("done"), "partial": n_of("partial"),
                    "waiting": n_of("waiting"), "skipped": n_of("skipped"), "failed": n_of("failed"), "results": results})


def _collect_upload_run(data: dict):
    """등록 몸통 — 동기 호출과 등록 잡이 같은 함수를 지난다(게이트·중복·위험·도달성·보강 확인 그대로)."""
    if _no_seller_identity():                                    # 신원 없는 등록은 오너 서버 자격으로 나간다 — 여기서 멈춘다
        return jsonify({"ok": False, "error": "로그인이 필요합니다.", "login": "/auth/login"}), 401
    product_data = data.get("product") or {}
    markets = list(dict.fromkeys(data.get("markets") or []))

    if not product_data:
        return jsonify({"ok": False, "error": "상품 데이터가 필요합니다."}), 400
    # v72b STEP1: 마켓 등록도 정본 가격 단일 소스로 정규화(드로어가 "81800." 등 오염값을 보내도 거부 소멸).
    try:
        from src.collectors.collect_sanitize import canonical_price as _cp
        _cn = _cp(product_data.get("price"), product_data.get("price_original"))
        if _cn:
            product_data["price"] = _cn
    except Exception:
        pass

    if not markets:
        return jsonify({"ok": False, "error": "업로드 대상 마켓을 선택하세요."}), 400
    _acct_err = _account_codes_forbidden(markets)
    if _acct_err:
        return _acct_err

    # F40-b: 주소 채우기는 **공용 빌더 한 자리**에서, 그리고 아래 이미지·도달성 `try` **밖에서**.
    #   예전엔 그 블록 안에 있었는데 블록의 except가 모든 예외를 삼켜, 앞쪽에서 무엇 하나
    #   터지면 **주소 채우기가 조용히 건너뛰어졌다**(카나리 4차 실측: 뽑힌 값 '').
    from .upload_dispatcher import build_dispatch_payload as _build_payload
    _owned = _get_owned_item(data.get("item_id") or "")
    # Y7-K(오너 2026-10-10 18:09 KST — 셰고가 13742149801 새로 생성, 13741121333 이미 있음): 이미 등록된 마켓은
    #   **확인 없이 다시 올리지 않는다**. 화면 가드(M7 체크 해제)는 「다시 등록」·「실패 마켓 재시도」가 건너뛰었다 —
    #   입구 한 곳(서버)에서 막는다. 확인하면 `confirm_duplicate: true`로 다시 보낸다.
    # Y14(오너 2026-10-21 SPORTLINK 쿠팡 고가네 — 옛 등록본 16397045086): relist로만 올릴 마켓은 이 입구에서 막는다(「통과 마켓에
    #   업로드」·「다시 등록」 포함). relist 등록 단계만 `relist_register`로 지난다.
    _ro = _relist_only(_owned, markets)
    if _ro and not data.get("relist_register"):
        return jsonify({"ok": False, "relist_only": _ro,
                        "error": "이 마켓은 옛 등록본이 있어 「새로 등록 → 승인 → 옛 상품 판매중지」(relist) 경로로만 올려요: "
                                 + " · ".join(_ro)}), 409
    _dup = _already_registered(_owned, markets)
    if _dup and not data.get("confirm_duplicate"):
        return jsonify({"ok": False, "needs_dup_confirm": True, "registered": _dup,
                        "error": "이미 등록된 마켓이 있어요 — 다시 올리면 같은 상품이 하나 더 생겨요: "
                                 + " · ".join(f"{d['chip']} {d['shown_no']}" for d in _dup)}), 409
    # T4: 몸통의 기준은 **서버 빌더 하나** — 폼이 보낸 값은 오너가 방금 고친 값으로 얹는다(키 집합이 같아
    #   데스크톱 결과는 그대로, 폰·미리보기와 같은 빌더를 지난다).
    if _owned:
        from .product_builder import build_product as _build_product
        product_data = _build_product(_owned, edits=product_data, seller_id=_seller_id())
    product_data = _build_payload(product_data, _owned)
    # Y10: 리스크 게이트 — 결정 안 된 보류·차단·「등록 안 함」·이미지 검사 대기면 보내지 않는다(사전검증과 같은 판정, 직접 호출 우회 0).
    if _owned:
        try:
            from src.services import risk_gate as _rg
            _rex = json.loads(_owned.get("extra_json") or "{}") or {}
            _rsc = _risk_scan_for(str(data.get("item_id")), _rex, product_data)
            product_data["kc_notice_kinds"] = _rg.notice_kinds(_rsc)                      # Y10-B 본문 맨 위 KC 고지
            _rh = _rg.holds(_rsc)
            if _rh:
                return jsonify({"ok": False, "risk": _rg.card(_rsc), "user_message": True, "step": "위험 검사",
                                "error": "위험 항목을 먼저 정해 주세요 — " + " · ".join(h["short"] for h in _rh[:3])}), 409
        except Exception as exc:                                 # noqa: BLE001 — 검사 실패로 등록을 막지는 않는다(사유는 로그)
            logger.warning("[리스크] 등록 전 검사 실패 item=%s: %s", data.get("item_id"), exc)

    # S1(오너 2026-10-02): 이미지 배열·외부 도달 확인은 **사전검증과 같은 함수**(`_outbound_images`)를 지난다 —
    #   R2와 같은 교훈: 사전검증 「통과」 뒤 등록에서 「우리 서버 주소」로 막히던 자리.
    product_data, _warn_pages, _rc = _outbound_images(product_data, data.get("item_id"))
    if _rc is not None and not _rc["ok"]:
        logger.warning("[등록] 외부 도달성 실패 %s건: %s", len(_rc["bad"]),
                       [(b["url"][:80], b["status"], b["reason"]) for b in _rc["bad"]])
        # `user_message`: 이 문장은 **이미 셀러의 말**이다. 화면의 친절 처리기가
        #   다시 번역하면(F28 실측: 「이미지 처리에 실패했어요 — 잠시 후 다시 시도」)
        #   사유가 사라지고, 게다가 **틀린 조언**이 된다 — 다시 시도해도 똑같이 막힌다.
        from src.services import image_reachability as _reach
        return jsonify({"ok": False, "error": _reach.message(_rc),
                        "user_message": True, "step": "도달성 확인",
                        "unreachable": _rc["bad"]}), 409

    # 금칙어가 걸린 번역본을 쓰는 경우 — **막지는 않되 응답에 실어** 화면이 확인 문구를 띄운다.
    #   조용히 올리면 반려 사유를 나중에 반려 통지로 알게 된다.
    if _warn_pages and not data.get("confirm_warn"):
        return jsonify({"ok": False, "needs_confirm": True, "warn_pages": _warn_pages,
                        "error": "번역문에 금칙어가 걸린 이미지가 있습니다. 확인 후 등록해 주세요."}), 409

    # C-T3: **보강 전 등록 차단.** 공유 텍스트 초안은 가격이 없다 — 마진을 낼 수 없고,
    #   0으로 채우면 그건 계산이 아니라 날조다. 버튼을 숨기는 것으로는 부족하다(직접 호출이 남는다).
    #   게이트는 **서버**에 둔다.
    try:
        _gid = data.get("item_id")
        if _gid:
            _git = _get_owned_item(_gid)
            if _git:
                _gex = json.loads(_git.get("extra_json") or "{}") or {}
                # C-F14: 등록을 막는 근거는 **가격**(`gate_ready`)이지 보강 진행 상태가 아니다.
                #   전엔 `enrich_state=="pending"`으로 막아서, 가격이 있는데 이미지가 없는 초안도
                #   등록이 막혔고 화면은 그걸 「실패」로 읽었다(같은 필드, 두 뜻).
                # C-F14 회귀 수리: `gate_ready`가 **없는** 행(일반 수집 — 보강 축 자체가 없다)까지
                #   막으면 안 된다. 게이트는 **초안에만** 건다 — 일반 수집엔 아래 업로더의
                #   가격 검사(`price <= 0` 거부)가 이미 한 겹 있다(계약이 잡았다).
                from src.collectors.collect_status import enrich_axes as _eax14
                _ax14 = _eax14(_gex)
                if _ax14["is_draft"] and not _ax14["gate_ready"]:
                    return jsonify({
                        "ok": False, "enrich_required": True,
                        "error": "가격이 없어 마켓에 등록할 수 없어요. 마진을 낼 수 없습니다.",
                        "message": "PC에서 고가수집기로 가격을 채운 뒤 등록해 주세요.",
                    }), 409
    except Exception as _gexc:
        # 게이트 판정 자체가 깨졌을 때(extra_json 파손 등) 전 상품 등록을 멈추진 않는다 —
        #   **뒤에 가격 게이트가 한 겹 더 있기 때문**이다(upload_dispatcher: `price is None or price <= 0` 거부).
        #   즉 여기서 새어 나가도 가격 없는 초안은 거기서 막힌다. 그 사실이 없었다면 닫는 쪽이 맞다.
        logger.warning("보강 게이트 확인 실패(가격 게이트로 넘김): %s", _gexc)

    # S2(오너 2026-10-02): 마켓에 보내는 상세는 **한국어만**. 원문은 DB(`extra.description`)에만 보관한다.
    #   (v87-W7의 「한국어+원문 병기」 전송은 중단 — 쿠팡 상세에 중국어 가게 문구가 그대로 실렸다.)
    #   가게 통계·운영 줄(折扣店·好评率·平均N小时发货…)은 `detail_drop_lines`(원격 JSON)로 뺀다. 전 마켓 같은 규칙.
    #   (적용 자리는 `build_dispatch_payload` 한 곳 — 단건·일괄·재등록 공통. 위에서 이미 지났다.)

    # Phase 190: target_margin_pct를 payload에 반영 (마진율 실반영)
    target_margin_pct = data.get("target_margin_pct")
    if target_margin_pct is not None:
        try:
            product_data["target_margin_pct"] = float(target_margin_pct)
        except (TypeError, ValueError):
            pass

    dispatcher = _get_upload_dispatcher()
    if dispatcher is None:
        return jsonify({"ok": False, "error": "지금은 마켓에 등록할 수 없어요. 잠시 뒤 다시 시도해 주세요."}), 503

    try:
        from . import market_credentials as mc

        # Z5 후속: 이번 등록에서 고른 마켓을 기억 → 다음 카드의 처음 체크(계정 단위)
        try:
            from . import market_pick as _mp
            from .upload_dispatcher import hand_market as _hand_market
            _picked = [m for m in markets if _hand_market(m) is None]   # 준비만 하는 마켓은 「지난 등록 마켓」이 아니다
            if _picked:
                _mp.save_last(_mp.scope(_seller_id(), _shared_markets()), _picked)
        except Exception as _mpe:
            logger.warning("[마켓 선택] 지난 선택 기억 실패(등록은 진행): %s", _mpe)
        from . import registration_attempt as attempts
        claim = None
        if _owned:
            claim, blocked = attempts.begin(
                data["item_id"], markets, data.get("registration_checks") if data.get("confirm_duplicate") is True else None)
            if blocked:
                return jsonify(blocked), 409
        _mp0 = _reg_mem_before()
        try:
            with mc.seller_market_env(_seller_id(), markets):
                result = dispatcher.dispatch(product_data, markets)
        finally:
            _reg_mem_after(_mp0, data.get("item_id"), markets)
        rd = result.to_dict()
        # v44-1: 서버가 성공 확인한 마켓만 항목에 영속 저장 → 목록에 '등록됨' 뱃지 영구 표시(가짜 성공 0).
        _persist_upload_status(data.get("item_id"), rd)
        if claim:
            attempts.finish(claim, rd["results"])
        _carry_option_quota(data.get("item_id"), rd)
        _queue_register_report(data.get("item_id"), rd)
        return jsonify({"ok": True, "result": rd})
    except Exception as exc:
        # v11 P0: 가짜 일반 실패 금지 — 실제 사유를 패스스루로 노출.
        logger.warning("업로드 디스패처 오류: %s", exc)
        return jsonify({"ok": False, "error": _for_seller(_UPLOAD_FAIL_SELLER, f"업로드 중 오류: {exc}")}), 500


def _reg_mem_before():
    """순찰 73(오너 2026-10-24): 화면 「마켓 등록」에도 사전검증과 같은 틀 — 앞 스냅샷(gc type 수). 일회성 줄로 돈 등록은
    그 줄이 이미 잰다(`oneshot_ops._mem_mark` → `op_job`)라 여기선 안 잰다(두 번 세지 않게)."""
    try:
        from src.services import oneshot_ops as _oo
        if _oo.current_row() is not None:
            return None
        from src.utils import memprobe as _memp
        from src.utils import rss as _rss
        return {"probe": _memp.before(), "mb": _rss.read_mb()[0]}
    except Exception as exc:                                     # noqa: BLE001 — 측정 실패는 등록과 무관
        logger.debug("[등록] 메모리 측정 시작 실패: %s", exc)
        return None


def _reg_mem_after(mp0, item_id, markets) -> None:
    """끝에서 반환(gc + malloc_trim) 전·후 MB · 늘어난 type 상위 · 모듈 캐시를 `rss:recent`(`reg_job`)에 — 「등록 뒤 무엇이 남나」."""
    if mp0 is None:
        return
    try:
        from src.utils import memprobe as _memp
        from src.utils import render_worker as _rw
        from src.utils import rss as _rss
        rel = _rss.release("register")
        _rw.record("reg_job", item=str(item_id or "")[:8], markets=",".join(str(m) for m in markets or [])[:120],
                   start_mb=mp0.get("mb"), rel_before_mb=rel[0], rel_after_mb=rel[1], **_memp.after(mp0.get("probe")))
    except Exception as exc:                                     # noqa: BLE001
        logger.debug("[등록] 메모리 측정 실패: %s", exc)


def _carry_option_quota(item_id, result_dict) -> None:
    """Y13-F F1 — 쿠팡 일일 옵션 한도로 거부된 마켓은 이월 줄에 넣는다(KST 00:10 이후 같은 등록을 다시 보낸다)."""
    from src.services import coupang_option_quota as _coq
    for r in (result_dict or {}).get("results") or []:
        if isinstance(r, dict) and r.get("error_code") == _coq.CODE:
            r.pop("carry", None)
            r["message"] = "쿠팡 일일 옵션 한도 — 오늘은 등록할 수 없어요"
            try:
                if not item_id:
                    raise ValueError("이월할 상품 기록이 없음")
                _coq.carry_add(str(item_id), str(r.get("market") or ""), _seller_id())
                r["carry"] = "내일 KST 00:10 이후 자동 재시도 줄에 넣었어요"
                r["message"] = "쿠팡 일일 옵션 한도 — 내일 자동 재시도(KST 00:10 이후)"
            except Exception as exc:                             # noqa: BLE001 — 다른 마켓 결과는 그대로 돌려준다
                r["hint"] = "자동 재시도 대기를 저장하지 못했어요. 다음 날 등록 상태를 확인한 뒤 다시 등록해 주세요."
                logger.warning("[쿠팡 옵션 한도] 이월 기록 실패 item=%s: %s", item_id, exc)


def _relist_only(item, markets) -> list:
    """Y14 — 상품 기록 `relist_only`에 든 이번 대상 마켓(쿠팡 마켓 이름 그대로)."""
    if not item or not markets:
        return []
    try:
        extra = json.loads(item.get("extra_json") or "{}") or {}
    except Exception:
        return []
    ro = {str(m) for m in (extra.get("relist_only") or [])}
    return [str(m) for m in markets if str(m) in ro]


def _already_registered(item, markets) -> list:
    """Y7-K — 이 상품의 등록 기록 중 이번 대상 마켓에 이미 있는 것 `[{market, chip, shown_no, date}]`."""
    if not item or not markets:
        return []
    try:
        extra = json.loads(item.get("extra_json") or "{}") or {}
    except Exception:
        return []
    from .listing_status import records as _mk_records
    want = {str(m) for m in markets}
    out = []
    for r in _mk_records(extra):
        # Y14(10-21 SPORTLINK): 계정이 붙기 전 예전 기록(market 「coupang」)은 어느 쿠팡 계정 것인지 기록만으론 모른다 —
        #   쿠팡 계정 마켓을 올릴 때 중복 후보로 보여 준다(확인하면 올라간다 · 예전엔 「coupang:gogane」과 안 맞아 경고 없이 지났다).
        if r["market"] in want or (r["market"] == "coupang" and any(m.startswith("coupang:") for m in want)):
            out.append({"market": r["market"], "chip": r["chip"], "shown_no": r.get("shown_no") or r.get("product_id") or "",
                        "date": str(r.get("at") or "")[:10]})
    return out


def _queue_register_report(item_id, result_dict) -> None:
    """Y14-g(오너 10-20 「등록 버튼 뒤 즉시 등록 뒤 표」) — 등록에 성공한 마켓이 있으면 다음 틱(10분)에 등록 뒤 표(읽기만) 줄을 건다.
    기록 실패가 등록을 막지 않는다."""
    try:
        ok = sorted({str(r.get("market")) for r in (result_dict or {}).get("results") or []
                     if isinstance(r, dict) and r.get("success") and r.get("market")})
        if item_id and ok:
            from src.services import oneshot_ops as _oo
            _oo.enqueue({"op": "register_report", "item_id": str(item_id), "markets": ok})
    except Exception as exc:                                       # noqa: BLE001
        logger.warning("[등록 뒤 표] 줄 걸기 실패(등록은 그대로): %s", exc)


def _registration_receipts(results):
    """분할 성공 건은 상품번호별 전송 요약만 사용한다. 첫 상품의 가격·사진을 복제하지 않는다."""
    for result in results:
        parts = result.get("split_products")
        market = str(result.get("market") or "").partition(":")[0]
        if not parts or not result.get("success") or market != "smartstore":
            yield result
            continue
        for i, part in enumerate(parts):
            if not any(part.get(k) for k in ("product_id", "channel_product_no", "receipt_id")) and i:
                continue
            sent = part.get("sent")
            if not i and not sent and str(part.get("product_id")) == str(result.get("external_product_id")):
                sent = result.get("sent")
            yield {**result, "external_product_id": part.get("product_id"),
                   "external_url": part.get("url"), "channel_product_no": part.get("channel_product_no"),
                   "receipt_id": part.get("receipt_id"), "split_suffix": part.get("suffix") or "", "sent": sent or {}, "price": {}}


def _persist_upload_status(item_id, result_dict) -> None:
    """v44-1: 업로드 결과 중 '성공(success=true)' 마켓을 항목 extra_json.uploaded에 병합 저장.

    서버 응답이 확인한 성공만 저장(가짜 성공 금지). market 기준 dedup(재업로드 시 최신 url·시각으로 갱신).
    """
    if not item_id:
        return
    try:
        from .my_listings import note_failures                   # 마켓이 거절한 시도도 등록 이력에 남긴다(성공 기록과 별개)
        note_failures(item_id, (result_dict or {}).get("results"), _seller_identities())
    except Exception as exc:                                     # noqa: BLE001 — 실패 기록이 성공 저장을 막지 않는다
        logger.warning("[등록 이력] 실패 기록 저장 못 함 item=%s: %s", item_id, exc)
    try:
        from .my_listings import note_prepared                   # 자동 등록이 안 되는 마켓 — `uploaded`가 아닌 `prepared` 칸에만
        note_prepared(item_id, (result_dict or {}).get("results"), _seller_identities())
    except Exception as exc:                                     # noqa: BLE001
        logger.warning("[준비] 준비 기록 저장 못 함 item=%s: %s", item_id, exc)
    try:
        item = _get_owned_item(str(item_id))
        if not item:
            return
        extra = {}
        try:
            extra = json.loads(item.get("extra_json") or "{}") or {}
        except Exception:
            extra = {}
        uploaded = [u for u in (extra.get("uploaded") if isinstance(extra.get("uploaded"), list) else [])
                    if isinstance(u, dict) and u.get("market")]
        now = datetime.now(timezone.utc).isoformat()
        changed = False
        for r in _registration_receipts(result_dict.get("results") or []):
            if r.get("success") and r.get("market"):
                rec = {
                    "market": r["market"],
                    "market_label": r.get("market_label") or r["market"],
                    "external_url": r.get("external_url") or "",
                    # U2: 검토 상태 조회 재료 — 셀러 상품번호(sellerProductId)와 계정(U0 두 계정 중 어느 쪽)
                    "product_id": str(r.get("external_product_id") or ""),
                    # Y7-J: 네이버 채널 상품번호(구매자 주소·M6 상태 조회·M7 칩 링크) — 원상품번호(product_id)와 다른 번호
                    "channel_product_no": str(r.get("channel_product_no") or ""),
                    "account": (r["market"].partition(":")[2]
                                if r["market"].startswith(("coupang:", "smartstore:")) else ""),
                    "at": now,
                    "price": r.get("price") or {},           # M8-8: 이 등록의 판매가 재료(마진·환율·수수료·줄)
                    "sent": r.get("sent") or {},             # Y11-Q: 실제로 나간 몸통 요약(상세 줄·이미지·옵션·카테고리)
                }
                if "split_suffix" in r:
                    rec["split_suffix"] = r["split_suffix"]
                    if r.get("receipt_id"):
                        rec["receipt_id"] = r["receipt_id"]
                # Y7-K(오너 2026-10-10): 같은 마켓이라도 **상품번호가 다르면 쌓는다** — 예전엔 마켓당 1건으로 덮어써
                #   13742149801이 13741121333 기록을 지웠다(마켓엔 두 상품이 있는데 우리 기록엔 하나). 같은 번호면 갱신.
                def matches(u):
                    if u.get("market") != rec["market"]:
                        return False
                    if rec.get("receipt_id"):
                        return u.get("receipt_id") == rec["receipt_id"]
                    pid = str(u.get("product_id") or "")
                    if pid and rec["product_id"]:
                        return pid == rec["product_id"]
                    if "split_suffix" in rec or "split_suffix" in u:
                        return bool(rec["channel_product_no"]) and str(u.get("channel_product_no")) == rec["channel_product_no"]
                    return True

                same = next((i for i, u in enumerate(uploaded) if matches(u)), None)
                if same is None:
                    uploaded.append(rec)
                elif "split_suffix" in rec:
                    uploaded[same] = {**uploaded[same], **{k: v for k, v in rec.items()
                                                           if v or k in ("price", "sent", "split_suffix")}}
                else:
                    uploaded[same] = {**uploaded[same], **{k: v for k, v in rec.items() if v}}
                changed = True
                # 오너 11-25 15:56 ③: 쿠팡은 반려가 나중에 온다 — 승인 결과를 지켜보는 줄에 세운다(읽기만 · 반려면 푸시 1번)
                if rec["market"].startswith("coupang") and rec["product_id"]:
                    try:
                        from src.services import coupang_review_watch as _crw
                        _crw.add(str(item_id), rec["market"], rec["product_id"], seller_id=str(item.get("seller_id") or ""))
                    except Exception as _wexc:                                   # noqa: BLE001
                        logger.warning("[쿠팡 승인 지켜보기] 줄 세우기 실패: %s", _wexc)
        if not changed:
            return
        extra["uploaded"] = uploaded
        # 오너 11-25 15:56 ③: 반쪽 등록으로 남겨 둔 마켓이 이번에 올라갔으면 「남음」에서 뺀다
        _ok_m = {str(r.get("market")) for r in (result_dict.get("results") or []) if r.get("success")}
        if extra.get("left_markets"):
            extra["left_markets"] = [m for m in extra["left_markets"] if m not in _ok_m]
        from .collect_history_store import update as _update
        _update(str(item_id), seller_ids=_seller_identities(),
                extra_json=json.dumps(extra, ensure_ascii=False))
    except Exception as exc:
        logger.warning("업로드 상태 영속 실패(무시): %s", exc)


_BUSINESS_LABELS = (("gogane", "고가네"), ("woojoo", "우주대행"))


def _woo_label() -> str:
    from .listing_status import woo_label
    return woo_label()


def _shared_markets() -> bool:
    """Z5 후속(오너 2026-10-06): 오너 서버의 공유 마켓(쿠팡 고가네·우주대행 · 스마트스토어 셰고가·고코스모스)을 쓰는 사람 —
    관리자 + 가족(`FAMILY_EMAILS`). 공개 가입자는 아니다(L1 이후 누구나 가입한다).
    순찰 57: 판정 = 정체성 규칙(`market_pick.session_is_shared` — 계정 번호·가족 이메일). 세션 role은 안 본다."""
    from .market_pick import session_is_shared
    return session_is_shared()


def _account_codes_forbidden(markets):
    """계정·스토어 코드(`coupang:woojoo`·`smartstore:gocosmos`)는 오너 서버의 공유 마켓 — 관리자·가족만.
    화면에서 숨기는 것만으론 부족하다(직접 호출이 남는다). 해당 없으면 None."""
    acct = [str(m) for m in (markets or []) if ":" in str(m)]
    if acct and not _shared_markets():
        return jsonify({"ok": False, "error": "이 계정에서는 공유 마켓 계정으로 등록할 수 없어요.",
                        "markets": acct, "hint": _forbidden_hint()}), 403
    # 순찰 95: 가족 고정 묶음(`FAMILY_MARKET_BUNDLE`)이면 묶음 밖 마켓은 서버가 거부한다(화면 숨김만으론 직접 호출이 남는다)
    from .market_pick import family_bundle, family_bundle_label
    fb = family_bundle()
    out = [str(m) for m in (markets or []) if str(m).strip() and str(m) not in fb]
    if fb and out:
        return jsonify({"ok": False, "error": f"이 계정은 {family_bundle_label(fb)}로만 등록해요.",
                        "markets": out, "family_bundle": list(fb), "hint": _forbidden_hint()}), 403
    return None


def _mark_registered(rows: list, extra: Optional[dict]) -> Dict[str, dict]:
    """M7(오너 2026-10-08) — 이미 등록된 마켓 줄은 **기본 체크 해제** + 「이미 등록됨(번호·날짜)」. `{code: 등록 정보}`.

    등록 기록(`uploaded[]`)으로만 판정한다(마켓에 묻지 않음). 다시 올리면 마켓에 같은 상품이 하나 더 생긴다.
    """
    from .listing_status import records as _mk_records
    reg = {}
    for r in _mk_records(extra or {}):
        at = r.get("at") or ""
        try:
            at = datetime.fromisoformat(at.replace("Z", "+00:00")).astimezone(timezone(timedelta(hours=9))).strftime("%m-%d")
        except Exception:
            at = at[:10]
        reg[r["market"]] = {"product_id": r.get("product_id") or "", "date": at, "chip": r.get("chip") or "",
                            "channel_product_no": r.get("channel_product_no") or "",
                            "line": f"이미 등록됨 ({r.get('shown_no') or '번호 없음'}, {at}) — 다시 올리면 중복 상품"}
    for m in rows or []:
        info = reg.get(m.get("code"))
        if info:
            m["registered"] = info
            m["checked"] = False
    return reg


def _market_rows(markets: list, product: Optional[dict] = None):
    """검수 카드·데스크톱 공용 마켓 줄 — `(rows, pick)`. 공유 마켓이면 계정·스토어 줄로 펼치고, 그 밖의 마켓은
    **연결된 것만**(쿠팡 고가네·우주대행·셰고가·고코스모스·Shopify·WC). 체크박스는 전부 토글(disabled 0).
    기본 체크 = 지난 등록 → 설정 → 우주대행 묶음(`market_pick`)."""
    from . import market_pick as _mp
    shared = _shared_markets()
    rows = _with_coupang_accounts([dict(m) for m in markets], product)
    if shared:
        rows = [m for m in rows if m.get("group") or m.get("connected")]
        _fb = _mp.family_bundle()
        if _fb:                                                  # 순찰 95: 가족 고정 묶음 — 그 묶음 줄만 보인다
            rows = [m for m in rows if m.get("code") in _fb]
    pick = _mp.apply_checks(rows, _mp.scope(_seller_id(), shared), shared=shared)
    pick["label"] = _mp.source_label(pick["source"]) if shared or pick["source"] != "bundle" else ""
    if pick["source"] == "bundle" and shared and not pick["codes"]:
        # M5 후속: 묶음 줄(키·승인)이 준비 안 돼 아무것도 안 켰는데 「우주대행 묶음」이라고 쓰면 글과 상태가 어긋난다.
        pick["label"] = "우주대행 묶음 줄이 아직 준비 안 돼 비워 뒀어요"
    return rows, pick


def _with_coupang_accounts(markets: list, product: Optional[dict] = None) -> list:
    """U0·U0b(오너 2026-10-02 정정): 관리자 화면이면 「쿠팡」「스마트스토어」 한 줄씩을 **사업자 축**으로 펼친다 —
    고가네 = 쿠팡 고가네 + 스마트스토어 셰고가 · 우주대행 = 쿠팡 우주대행 + 스마트스토어 고코스모스.

    기본 체크: 쿠팡은 키가 있는 계정 둘 다(원래 쿠팡이 체크였을 때), 스마트스토어는 **자동 배정된 스토어 하나** —
    그 스토어 토큰이 실제로 발급될 때만(V). 안 나오는 스토어는 응답 원문이 보이고(체크하면 사전검증이 보류라고 말한다).
    다른 셀러에겐 원래 한 줄씩 그대로(계정·스토어는 오너 서버 설정).
    """
    if not _shared_markets():
        return markets
    try:
        from .market_cred_view import coupang_account_choices
        cps = {c["account"]: c for c in coupang_account_choices()}
    except Exception as exc:
        logger.warning("[마켓 선택] 쿠팡 계정 목록 실패(한 줄 유지): %s", exc)
        cps = {}
    try:
        from .smartstore_routing import store_choices
        sss = {c["business"]: c for c in store_choices(product)}
    except Exception as exc:
        logger.warning("[마켓 선택] 스마트스토어 스토어 목록 실패(한 줄 유지): %s", exc)
        sss = {}
    if not cps and not sss:
        return markets
    base = {m.get("code"): m for m in markets}
    # Z5 후속(오너 2026-10-06): 기본 체크는 여기서 정하지 않는다 — `_market_rows` → `market_pick.apply_checks`
    #   (지난 등록 → 설정 「기본 등록 마켓」 → 우주대행 묶음). 줄은 전부 토글 가능(묶음 강제 없음).
    out = []
    for biz, biz_label in _BUSINESS_LABELS:
        c = cps.get(biz)
        if c and "coupang" in base:
            out.append({"code": c["code"], "label": c["label"], "connected": c["ready"], "checked": False,
                        "account": c["account"], "missing": c["missing"],
                        "group": biz, "group_label": biz_label, "note": "" if c["ready"] else "키 없음"})
        st = sss.get(biz)
        if st and "smartstore" in base:
            out.append({"code": st["code"], "label": st["label"], "connected": st["ready"],
                        "checked": False,
                        "account": st["store"], "missing": [] if st["ready"] else ["스토어 키"],
                        "group": biz, "group_label": biz_label, "note": st["note"],
                        "pending": not st["approved"], "pending_head": st.get("pending_head") or "",
                        "pending_why": st.get("pending_why") or "", "limit_text": st["limit_text"],
                        "suspended_text": st.get("suspended_text") or "", "limit_explain": st.get("limit_explain") or ""})
    out += [m for m in markets if m.get("code") not in ("coupang", "smartstore")
            or (m.get("code") == "coupang" and not cps) or (m.get("code") == "smartstore" and not sss)]
    return out


_SID_IN_URL = re.compile(r"/vp/products/(\d+)")


def _coupang_uploads(extra: dict) -> list:
    """이 상품의 쿠팡 등록 기록들 — `[{market, account, sid, label, review}]`. 예전 기록은 주소에서 번호를 읽는다."""
    out = []
    for u in (extra.get("uploaded") or []):
        if not isinstance(u, dict) or not str(u.get("market") or "").startswith("coupang"):
            continue
        sid = str(u.get("product_id") or "").strip()
        if not sid:
            m = _SID_IN_URL.search(str(u.get("external_url") or ""))
            sid = m.group(1) if m else ""
        if sid:
            out.append({"market": u["market"], "account": u.get("account") or u["market"].partition(":")[2],
                        "sid": sid, "label": u.get("market_label") or "쿠팡", "review": u.get("review") or {}})
    return out


def _market_records(extra) -> list:
    """M8(오너 2026-10-10) — 「마켓 등록본」 카드 재료: 등록 기록 **전 마켓**(쿠팡만이 아니라). DB만 — 마켓에 묻지 않는다."""
    try:
        from .listing_status import records as _recs
        return _recs(extra if isinstance(extra, dict) else {})
    except Exception as exc:                                     # noqa: BLE001 — 카드 한 칸이라 화면을 막지 않는다
        logger.warning("[마켓 등록본] 기록 읽기 실패: %s", exc)
        return []


def _coupang_up_for(account: str):
    """그 계정 키로 만든 업로더(계정이 없으면 기존 판정 그대로)."""
    from src.seller_console.market_cred_view import coupang_account
    from src.channel_sync.coupang_uploader import make_uploader
    with coupang_account(account):
        return make_uploader()[0]


@bp.get("/collect/<item_id>/review-status")
def collect_review_status(item_id):
    """U2(오너 2026-10-02) — 「상품 페이지 열기」 대신 **검토 상태 보기**: 쿠팡 상품 조회로 승인·검토중·반려(사유).

    결과는 `uploaded[].review`에 남긴다(목록·완료 화면 배지가 다음에 열 때도 보이게). 못 물어보면 「확인 못 함」 —
    지어내지 않는다. 같은 응답에 쿠팡에 **지금 올라가 있는** 상품명·검색어·한자 칸도 싣는다(U1 정본 확인).
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if item is None:
        return jsonify({"ok": False, "error": "항목을 찾을 수 없습니다."}), 404
    try:
        extra = json.loads(item.get("extra_json") or "{}") or {}
    except Exception:
        extra = {}
    ups = _coupang_uploads(extra)
    if not ups:
        return jsonify({"ok": True, "rows": [], "message": "쿠팡에 등록한 기록이 없어요."})
    now = datetime.now(timezone.utc).isoformat()
    rows = []
    for u in ups:
        try:
            st = _coupang_up_for(u["account"]).review_status(u["sid"])
        except Exception as exc:
            st = {"sid": u["sid"], "state": "unknown", "label": "확인 못 함", "error": _for_seller("쿠팡에서 상태를 확인하지 못했어요. 잠시 뒤 다시 확인해 주세요.", str(exc)[:200]),
                  "wing_url": f"https://wing.coupang.com/vendor-inventory/list?searchKeywords={u['sid']}"}
        st.update(market=u["market"], market_label=u["label"], checked_at=now)
        rows.append(st)
    by = {r["market"]: r for r in rows}
    from .listing_status import state_word as _sw
    for u in extra.get("uploaded") or []:
        if isinstance(u, dict) and u.get("market") in by:
            r = by[u["market"]]
            old_rv = u.get("review") if isinstance(u.get("review"), dict) else {}
            if (r.get("state") == "reviewing" or (r.get("state") == "unknown" and r.get("error"))) and old_rv.get("state"):
                # Y12-A(오너 결정 8): 조회가 막히거나 실패하면 마지막 성공 값 그대로 — 「승인대기」로 바꾸지 않는다
                r.update(state=old_rv.get("state"), status_raw=old_rv.get("status_raw") or "", stale=True,
                         checked_at=old_rv.get("checked_at") or "", label=_sw(u["market"], old_rv.get("state"), old_rv.get("status_raw")))
                continue
            r["label"] = _sw(u["market"], r.get("state"), r.get("status_raw")) or r.get("label")
            u["review"] = {k: r.get(k) for k in ("state", "label", "comment", "link", "product_id", "checked_at", "live", "status_raw")}
            u["product_id"] = u.get("product_id") or r.get("sid")
    from .collect_history_store import update as _update
    _update(str(item_id), seller_ids=_seller_identities(), extra_json=json.dumps(extra, ensure_ascii=False))
    return jsonify({"ok": True, "rows": rows})


@bp.get("/collect/<item_id>/market-status")
def collect_market_status(item_id):
    """M6(오너 2026-10-08) — 등록한 마켓의 **지금 상태**(검토·판매)와 반려 사유. 팝업이 열릴 때만 묻는다(60초 캐시).

    `?market=coupang:woojoo`면 그 마켓만, 없으면 이 상품에 등록 기록이 있는 마켓 전부. 결과의 마지막 상태는
    `uploaded[].review`에 남겨 목록 칩(M7)이 다음에 마켓에 묻지 않고 그린다. 못 물어보면 원문을 그대로 싣는다.
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if item is None:
        return jsonify({"ok": False, "error": "항목을 찾을 수 없습니다."}), 404
    from . import listing_status as MS
    try:
        extra = json.loads(item.get("extra_json") or "{}") or {}
    except Exception:
        extra = {}
    want = str(request.args.get("market") or "").strip()
    recs = [r for r in MS.records(extra) if not want or r["market"] == want]
    if not recs:
        return jsonify({"ok": True, "rows": [], "message": "이 마켓에 등록한 기록이 없어요."})
    import time as _time
    t0 = _time.monotonic()
    # M8(오너 2026-10-10 22:13 폰): 1단 = **DB만**(마켓에 묻지 않음 — 번호·링크·「본문 다시 보내기」가 바로 뜬다)
    # Y11-R: 쿠팡 줄엔 상세 갱신 큐 상태 한 줄(번역 대기·승인 후 자동 갱신) — 큐는 한 번만 읽는다
    try:
        from src.services import coupang_detail_refresh as _cdr
        _q_rows = _cdr.queue_rows() if any(r["market"].startswith("coupang") for r in recs) else []
    except Exception:                                            # noqa: BLE001
        _cdr, _q_rows = None, []

    def _sync(row):
        if _cdr is not None and str(row.get("market") or "").startswith("coupang"):
            row["detail_sync_line"] = _cdr.sync_line(extra, row["market"], str(item_id), _q_rows)
            row["detail_sync_why"] = _cdr.sync_why(extra, row["market"], str(item_id), _q_rows)   # Y12-A: 접힘

    if str(request.args.get("phase") or "") == "db":
        rows = [MS.db_row(r) for r in recs]
        for _r in rows:
            _sync(_r)
        return jsonify({"ok": True, "phase": "db", "rows": rows, "elapsed_ms": int((_time.monotonic() - t0) * 1000)})

    def _price(rec, row):
        _sync(row)
        # Y11-S(오너 2026-10-16 07:46): 「지금 다시 내면」 줄(지금 마진으로 다시 계산)을 팝업에서 뺐다 — 마진 25%·3,013,210원이
        #   보낸 값처럼 읽혔다. 팝업은 등록 기록의 **실제 전송값**만(`registered_price` — 없으면 「등록 당시 값 기록 없음」).
    # 2단 = 마켓별 **병렬** + 12초 상한(넘은 마켓만 「상태 확인 실패」) — 60초 캐시는 그대로
    rows = MS.query_many(recs, extra_fn=_price)
    ms = int((_time.monotonic() - t0) * 1000)
    # Y11-S(오너 2026-10-16 07:46): 지금 네이버 상품명에 중괄호가 남아 있으면 **한 번** 이름만 고친다(백그라운드 · 기록이 있으면 다시 안 부름)
    try:
        from src.services import naver_name_fix as _nnf
        _by_rec = {(r["market"], str(r["product_id"])): r for r in recs}
        for _row in rows:
            _rec = _by_rec.get((str(_row.get("market") or ""), str(_row.get("product_id") or "")))
            if (_rec and str(_row.get("market") or "").startswith("smartstore") and _nnf.has_brace(_row.get("live_name"))
                    and not _rec.get("name_fix")):
                _row["name_fix_line"] = "상품명에 중괄호가 남아 있어 지금 고쳐 보내는 중(이름만)"
                _kick_naver_name_fix(item_id, _row["market"])
    except Exception as exc:                                     # noqa: BLE001 — 상태 팝업을 막지 않는다
        logger.warning("[네이버 상품명] 자동 고침 시작 실패: %s", exc)
    logger.info("[마켓 상태] item=%s 마켓 %d곳 병렬 %dms 캐시 %d 실패 %d", str(item_id)[:8], len(rows), ms,
                sum(1 for r in rows if r.get("cached")), sum(1 for r in rows if r.get("error")))
    # Y12-C: 대시보드 「마지막 조회」는 따로 적지 않는다 — 등록 기록 `review.checked_at`(아래 remember)을 그대로 읽는다.
    #   (옛 `market_status:last_check` 칸은 이 팝업만 적어 일회성 조회·감시 조회가 빠졌다 → 「기록 없음」 거짓)
    if any(MS.remember(extra, r) for r in rows if not r.get("cached")):
        from .collect_history_store import update as _update
        _update(str(item_id), seller_ids=_seller_identities(), extra_json=json.dumps(extra, ensure_ascii=False))
    return jsonify({"ok": True, "phase": "status", "rows": rows, "elapsed_ms": ms})


def _kick_naver_name_fix(item_id, market: str) -> None:
    """Y11-S — 네이버 상품명 고침을 백그라운드로(요청 문맥 복사 · 결과는 등록 기록 `name_fix`)."""
    import contextvars as _cv
    import threading as _th
    from src.services import naver_name_fix as _nnf
    from . import collect_history_store as _chs
    ids = _seller_identities()

    def _run():
        it = _chs.get(str(item_id), seller_ids=ids)
        if it:
            _nnf.fix_name(it, market, save=lambda e: _chs.update(str(item_id), seller_ids=ids,
                                                                 extra_json=json.dumps(e, ensure_ascii=False)))
    _th.Thread(target=_cv.copy_context().run, args=(_run,), daemon=True).start()


@bp.post("/collect/<item_id>/naver-name-fix")
def collect_naver_name_fix(item_id):
    """Y11-S(오너 2026-10-16 07:46) — 「상품명 다시 보내기」: 네이버 등록본의 상품명에서 중괄호 묶음만 정리해 이름만 수정.
    응답에 전·후 이름과 네이버 응답 원문. 지금 이름에 중괄호가 없으면 보내지 않는다(그대로)."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if item is None:
        return jsonify({"ok": False, "error": "항목을 찾을 수 없습니다."}), 404
    data = request.get_json(force=True, silent=True) or {}
    market = str(data.get("market") or "").strip()
    if not market.startswith("smartstore"):
        return jsonify({"ok": False, "error": "네이버(스마트스토어) 등록 기록에서만 상품명을 고칠 수 있어요."}), 400
    forbidden = _account_codes_forbidden([market])
    if forbidden:
        return forbidden
    from src.services import naver_name_fix as _nnf
    from . import collect_history_store as _chs
    ids = _seller_identities()
    out = _nnf.fix_name(item, market, save=lambda e: _chs.update(str(item_id), seller_ids=ids,
                                                                extra_json=json.dumps(e, ensure_ascii=False)))
    return jsonify({"ok": out["ok"], "result": out, "line": _nnf.line({"name_fix": out}),
                    **({"error": out["error"]} if not out["ok"] else {})})


@bp.post("/collect/<item_id>/upload-record/remove")
def collect_upload_record_remove(item_id):
    """Y7-K(오너 2026-10-10) — 「중복 n건 — 정리」: 같은 마켓 등록 기록 중 **하나를 우리 기록에서만** 뺀다.

    마켓의 상품은 지우지 않는다(되돌릴 수 없는 일 — 판매자센터·WING에서 오너가). 빼고 나면 그 번호는 칩·상태 팝업·
    「이미 등록됨」 판정에서 사라진다. 그 마켓 기록이 하나뿐이면 빼지 않는다(중복 정리용 — 등록 기록 지우기가 아님).
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if item is None:
        return jsonify({"ok": False, "error": "항목을 찾을 수 없습니다."}), 404
    data = request.get_json(force=True, silent=True) or {}
    market, pid = str(data.get("market") or "").strip(), str(data.get("product_id") or "").strip()
    forbidden = _account_codes_forbidden([market])
    if forbidden:
        return forbidden
    try:
        extra = json.loads(item.get("extra_json") or "{}") or {}
    except Exception:
        extra = {}
    from . import listing_status as MS
    same = [r for r in MS.records(extra) if r["market"] == market]
    # M8-7(오너 2026-10-10): 「다시 등록하려면 기록을 빼세요」 — 하나뿐인 기록도 **다시 등록용**으로는 뺄 수 있다(팝업에서 두 번 눌러야).
    reregister = str(data.get("purpose") or "") == "reregister"
    if len(same) < 2 and not reregister:
        return jsonify({"ok": False, "error": "이 마켓 등록 기록이 하나뿐이라 빼지 않았어요(중복 정리 전용)."}), 409
    hit = next((r for r in same if r["product_id"] == pid), None)
    if not hit:
        return jsonify({"ok": False, "error": "그 번호의 등록 기록을 찾지 못했어요."}), 404
    shown = hit.get("shown_no") or pid                            # 화면엔 채널 상품번호(네이버) — 원상품번호는 내부용
    kept, gone = [], []
    for u in extra.get("uploaded") or []:
        if isinstance(u, dict) and u.get("market") == market and MS.records({"uploaded": [u]})[0]["product_id"] == pid:
            gone.append(u)
            continue
        kept.append(u)
    extra["uploaded"] = kept
    # 지우지 않고 **삭제 표시로 보존**(오너 2026-10-10) — 무슨 번호를 언제 왜 뺐는지 남는다
    now = datetime.now(timezone.utc).isoformat()
    extra.setdefault("uploaded_removed", []).extend(
        {**u, "removed_at": now, "removed_reason": ("다시 등록하려고 뺌(우리 기록에서만 — 마켓 상품은 그대로)" if reregister
                                                    else "중복 정리(우리 기록에서 뺌 — 마켓 상품 삭제는 판매자센터)")} for u in gone)
    from .collect_history_store import update as _update
    _update(str(item_id), seller_ids=_seller_identities(), extra_json=json.dumps(extra, ensure_ascii=False))
    MS.reset_cache()
    logger.info("[등록 기록] 중복 정리 item=%s market=%s 뺀 번호=%s", str(item_id)[:8], market, pid)
    if reregister:
        return jsonify({"ok": True, "message": f"우리 기록에서 {shown}를 뺐어요 — 이제 다시 등록할 수 있어요(마켓의 그 상품은 그대로 남아요)."})
    return jsonify({"ok": True, "message": f"우리 기록에서 {shown}를 뺐어요 — 마켓의 상품은 판매자센터에서 지워 주세요."})


@bp.post("/collect/<item_id>/naver-resend-detail")
def collect_naver_resend_detail(item_id):
    """Y7-J(오너 2026-10-10) — 등록된 네이버 상품의 **상세 본문만 다시 보내기**(M6 팝업 버튼).

    본문은 등록과 **같은 조립**(서버 빌더 → `_outbound_images` → 셀러 글이 없으면 자동 초안(옛 형식이면 새로) →
    `_payload_for_market` → `naver_detail.judge`로 CDN 업로드 뒤 판정) — 그 결과를 `PUT origin-products/{원상품번호}`로.
    다른 칸(가격·옵션·사진·고시)은 조회한 값 그대로 되돌려 보낸다(`update_detail_content`). 결과는 등록 기록에 남긴다.
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if item is None:
        return jsonify({"ok": False, "error": "항목을 찾을 수 없습니다."}), 404
    data = request.get_json(force=True, silent=True) or {}
    market = str(data.get("market") or request.args.get("market") or "").strip()
    if not market.startswith("smartstore"):
        return jsonify({"ok": False, "error": "네이버(스마트스토어) 등록 기록에서만 본문을 다시 보낼 수 있어요."}), 400
    forbidden = _account_codes_forbidden([market])
    if forbidden:
        return forbidden
    from . import listing_status as MS
    try:
        extra = json.loads(item.get("extra_json") or "{}") or {}
    except Exception:
        extra = {}
    rec = next((r for r in MS.records(extra) if r["market"] == market), None)
    if not rec or not rec.get("product_id"):
        return jsonify({"ok": False, "error": "이 스토어에 등록한 기록이 없어요."}), 404
    from .product_builder import build_product as _build_product
    from .upload_dispatcher import build_dispatch_payload as _build_payload, UploadDispatcher, _for_market, mark_note
    from . import market_credentials as mc
    pd = _build_payload(_build_product(item, edits={}, seller_id=_seller_id()), item)
    pd, _w, _rc = _outbound_images(pd, item_id)
    pd["item_id"] = str(item_id)
    auto_info = None
    if _pv_needs_auto_text(pd, [market]):
        auto_info, pd = _pv_auto_detail(pd, {"item_id": str(item_id)}, [], force=True)
    try:
        with mc.seller_market_env(_seller_id(), [market]):
            _base, ctx = _for_market(market)
            with ctx:
                from src.channel_sync.smartstore_uploader import make_uploader
                from src.uploaders import naver_detail as _nd
                payload, _loc = UploadDispatcher._payload_for_market(dict(pd), "smartstore")
                up = make_uploader()
                v = _nd.judge(payload.get("description_html") or "", up, str(payload.get("sku") or item_id))
                if not v["ok"]:
                    return jsonify({"ok": False, "error": "보낼 상세 본문이 비었어요(사진을 하나도 못 올렸고 글도 없음)",
                                    "dropped": v["dropped"]}), 200
                res = up.update_detail_content(rec["product_id"], v["html"])
    except Exception as exc:                                     # noqa: BLE001 — 원문 그대로
        logger.warning("[본문 다시 보내기] item=%s market=%s 실패: %s", str(item_id)[:8], market, exc)
        return jsonify({"ok": False, "error": _for_seller("상세 본문을 다시 보내지 못했어요. 잠시 뒤 다시 시도해 주세요.",
                                                          f"{type(exc).__name__}: {str(exc)[:200]}")}), 200
    imgs = len(__import__("re").findall(r"<img\b", v["html"]))
    summary = {"images": imgs, "dropped": v["dropped"], "cached": v["cached"],
               "text_chars": len(__import__("re").sub(r"<[^>]+>", "", v["html"])),
               "marks": mark_note(pd), "auto": auto_info}
    logger.info("[본문 다시 보내기] item=%s market=%s 원상품=%s ok=%s 사진=%d 뺀 사진=%d 오류=%s", str(item_id)[:8], market,
                rec["product_id"], res.get("success"), imgs, len(v["dropped"]), str(res.get("error") or "")[:200])
    if not res.get("success"):
        return jsonify({"ok": False, "error": res.get("error") or "수정 실패", **summary}), 200
    for u in extra.get("uploaded") or []:
        if isinstance(u, dict) and u.get("market") == market:
            u["detail_resent"] = {"at": datetime.now(timezone.utc).isoformat(), "images": imgs,
                                  "dropped": [d.get("reason", "")[:160] for d in v["dropped"]]}
            from src.services import naver_detail_refresh as _ndr      # Y11-V: 손으로 보낸 본문도 자동 큐의 「같은 본문」 기준
            u["detail_sync"] = {"hash": _ndr._hash(payload.get("description_html") or ""), "ok": True,
                                "at": u["detail_resent"]["at"], "images": imgs, "by": "button"}
            if rec.get("channel_product_no") and not u.get("channel_product_no"):
                u["channel_product_no"] = rec["channel_product_no"]
    try:
        latest = _get_owned_item(item_id) or item
        lex = json.loads(latest.get("extra_json") or "{}") or {}
        lex["uploaded"] = extra.get("uploaded") or lex.get("uploaded") or []
        from .collect_history_store import update as _update
        _update(str(item_id), seller_ids=_seller_identities(), extra_json=json.dumps(lex, ensure_ascii=False))
    except Exception as exc:                                     # noqa: BLE001 — 기록 실패가 보낸 결과를 바꾸지 않는다
        logger.warning("[본문 다시 보내기] 기록 저장 실패: %s", exc)
    return jsonify({"ok": True, "message": f"상세 본문을 다시 보냈어요 — 사진 {imgs}장", **summary})


@bp.post("/collect/<item_id>/naver-resend-photos")
def collect_naver_resend_photos(item_id):
    """오너 11-25 감독 3 — 흐린 사진으로 올라간 네이버 상품의 **사진만 다시 보내기**(M6 팝업 · 오너가 누르고 한 번 더 확인).

    사진은 등록과 **같은 재료**(서버 빌더 → `_outbound_images` — 등록이 보낼 그 배열) → 네이버 CDN 업로드 → `PUT origin-products`
    (`update_images` — 다른 칸은 조회한 값 그대로). 사진이 **아직 전부 500px 미만**이면 보내지 않는다(다시 보내도 흐리다 — 사진부터).
    `{market, confirm: true}`. 결과·장 수는 등록 기록(`photo_resent`)에 남긴다."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if item is None:
        return jsonify({"ok": False, "error": "항목을 찾을 수 없습니다."}), 404
    data = request.get_json(force=True, silent=True) or {}
    if data.get("confirm") is not True:
        return jsonify({"ok": False, "error": "확인이 필요해요."}), 400
    market = str(data.get("market") or "").strip()
    if not market.startswith("smartstore"):
        return jsonify({"ok": False, "error": "네이버(스마트스토어) 등록 기록에서만 사진을 다시 보낼 수 있어요."}), 400
    forbidden = _account_codes_forbidden([market])
    if forbidden:
        return forbidden
    from . import listing_status as MS
    try:
        extra = json.loads(item.get("extra_json") or "{}") or {}
    except Exception:
        extra = {}
    rec = next((r for r in MS.records(extra) if r["market"] == market), None)
    if not rec or not rec.get("product_id"):
        return jsonify({"ok": False, "error": "이 스토어에 등록한 기록이 없어요."}), 404
    from .product_builder import build_product as _build_product
    from .upload_dispatcher import build_dispatch_payload as _build_payload, _for_market
    from . import market_credentials as mc
    pd = _build_payload(_build_product(item, edits={}, seller_id=_seller_id()), item)
    pd, _w, _rc = _outbound_images(pd, item_id)
    imgs = [u for u in (pd.get("images_effective") or pd.get("images") or []) if u][:10]
    if not imgs:
        return jsonify({"ok": False, "error": "보낼 사진이 없어요 — 사진을 먼저 넣어 주세요."}), 200
    # 아직 전부 작으면 보내지 않는다(사전검증 「사진이 작아요」와 같은 잣대)
    try:
        from src.services import coupang_image_check as _cic
        sizes = [int((_cic.size_of(u) or {}).get("long_side") or 0) for u in imgs[:8]]
        if sizes and all(sizes) and max(sizes) < _cic.MIN_LONG_SIDE:
            return jsonify({"ok": False, "small": True, "max": max(sizes),
                            "error": f"사진이 아직 작아요(가장 큰 장 긴 변 {max(sizes)}px · 500px 미만) — 사진을 고친 뒤 다시 보내 주세요."}), 200
    except Exception as exc:                                     # noqa: BLE001 — 크기를 못 재면 막지 않는다(사유는 로그)
        logger.warning("[사진 다시 보내기] 크기 재기 실패: %s", exc)
    try:
        with mc.seller_market_env(_seller_id(), [market]):
            _base, ctx = _for_market(market)
            with ctx:
                from src.channel_sync.smartstore_uploader import make_uploader
                up = make_uploader()
                upl = up.upload_images(imgs)
                if not upl.get("ok"):
                    logger.warning("[사진 다시 보내기] item=%s 사진 올리기 실패: %s", str(item_id)[:8], str(upl.get("reason") or "")[:300])
                    return jsonify({"ok": False, "error": _for_seller(
                        "네이버에 사진을 올리지 못했어요. 사진을 확인한 뒤 다시 시도해 주세요.",
                        "네이버에 사진을 올리지 못했어요 — " + str(upl.get("reason") or "")[:300])}), 200
                res = up.update_images(rec["product_id"], upl.get("urls") or [])
    except Exception as exc:                                     # noqa: BLE001 — 원문 그대로
        logger.warning("[사진 다시 보내기] item=%s market=%s 실패: %s", str(item_id)[:8], market, exc)
        return jsonify({"ok": False, "error": _for_seller("사진을 다시 보내지 못했어요. 잠시 뒤 다시 시도해 주세요.",
                                                          f"{type(exc).__name__}: {str(exc)[:200]}")}), 200
    logger.info("[사진 다시 보내기] item=%s market=%s 원상품=%s ok=%s %s→%s장 오류=%s", str(item_id)[:8], market, rec["product_id"],
                res.get("success"), res.get("before_n"), res.get("after_n"), str(res.get("error") or "")[:200])
    if not res.get("success"):
        return jsonify({"ok": False, "error": res.get("error") or "수정 실패"}), 200
    from . import collect_history_store as _chs
    _at = datetime.now(timezone.utc).isoformat()

    def _put(ex, _m=market):
        for u in ex.get("uploaded") or []:
            if isinstance(u, dict) and u.get("market") == _m:
                u["photo_resent"] = {"at": _at, "before": res.get("before_n"), "after": res.get("after_n")}
        return ex
    _chs.merge_extra(str(item_id), _put, seller_ids=_seller_identities())
    return jsonify({"ok": True, "message": f"사진을 다시 보냈어요 — {res.get('after_n')}장(전 {res.get('before_n')}장)",
                    "before": res.get("before_n"), "after": res.get("after_n")})


def _live_fix_target(item, up) -> dict:
    """U1b — 쿠팡 등록본을 **지금 우리 규칙으로** 다시 만든 상품명·검색어(등록과 같은 빌더를 지난다)."""
    from .product_builder import build_product as _build_product
    from .upload_dispatcher import build_dispatch_payload as _build_payload
    from src.channel_sync.coupang_uploader import prepared_input
    from src.channel_sync._channel_bridge import to_collected
    pd = _build_payload(_build_product(item, edits={}, seller_id=_seller_id()), item)
    prepared = up.prepare_product(to_collected(prepared_input(pd)))
    return {"name": prepared.get("title") or "", "name_source": prepared.get("coupang_name_source") or "",
            "search_tags": up.search_tags_for(prepared),
            "brand": str(prepared.get("brand") or "")}                 # M8: 등록과 같은 brand 해석 재료


def _market_refusal(up, err: str, body: str = "") -> tuple:
    """M8(오너 2026-10-10) — 마켓 호출 실패를 응답 코드로: 마켓이 **답을 했으면**(4xx·5xx·code 거부) 200 + ok:false +
    `market_status`·`body` 원문, 답이 없으면(릴레이·네트워크·키) 우리 쪽 장애 502. 22:13 실측: 쿠팡 400 「brandId … GENERIC」을
    우리가 502로 돌려 「서버 장애」로 보였다."""
    status = (getattr(up, "last_sign", None) or {}).get("status")
    if status:
        return {"market_status": int(status), "body": str(body or err or "")[:8000]}, 200
    return {"market_status": None, "body": str(body or "")[:8000]}, 502


@bp.route("/collect/<item_id>/live-fix", methods=["GET", "POST"])
def collect_live_fix(item_id):
    """U1b(오너 2026-10-02) — **쿠팡 등록본 점검·교정**. GET = 쿠팡 원본 vs 지금 규칙(바뀔 칸 목록). POST = 오너 버튼으로 보냄.

    고치는 칸은 **상품명(F53)·검색어** 둘뿐 — 가격·재고·옵션·이미지는 손대지 않는다. 수정은 쿠팡 「승인필요」 API라
    판매중 상품도 **다시 심사**에 들어간다(화면에 적는다). 관리자만(오너 계정 키를 쓴다).
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    if not _is_admin_user():
        return jsonify({"ok": False, "error": "관리자만 쿠팡 등록본을 고칠 수 있어요."}), 403
    item = _get_owned_item(item_id)
    if item is None:
        return jsonify({"ok": False, "error": "항목을 찾을 수 없습니다."}), 404
    try:
        extra = json.loads(item.get("extra_json") or "{}") or {}
    except Exception:
        extra = {}
    ups = _coupang_uploads(extra)
    data_in = request.get_json(force=True, silent=True) or {}
    want = str(data_in.get("market") or request.args.get("market") or "")
    ups = [u for u in ups if not want or u["market"] == want]
    if not ups:
        return jsonify({"ok": False, "error": "쿠팡에 등록한 기록이 없어요."}), 404
    u = ups[0]
    up = _coupang_up_for(u["account"])
    live = up.get_product(u["sid"])
    if "error" in live:
        extra_out, code = _market_refusal(up, str(live["error"]))
        return jsonify({"ok": False, "error": f"쿠팡 상품을 읽지 못했어요 — {live['error']}", "sid": u["sid"], **extra_out}), code
    target = _live_fix_target(item, up)
    plan = up.live_fix_plan(live, name=target["name"], search_tags=target["search_tags"], brand=target["brand"])
    out = {"ok": True, "sid": u["sid"], "market": u["market"], "market_label": u["label"],
           "changes": plan["changes"], "foreign_now": [list(x) for x in up.foreign_fields(live)],
           "note": "쿠팡 상품 수정은 승인필요 API예요 — 보내면 판매중 상품도 다시 심사를 받아요."}
    if request.method == "GET":
        return jsonify(out)
    if not plan["changes"]:
        return jsonify(dict(out, sent=False, message="고칠 칸이 없어요 — 쿠팡 원본이 이미 지금 규칙과 같아요."))
    res = up.modify_product(plan["body"])
    logger.info("[등록본 교정] sid=%s market=%s 바뀐 칸=%s 결과=%s", u["sid"], u["market"],
                [c["field"] for c in plan["changes"]], res.get("success"))
    if not res.get("success"):
        # M8: 쿠팡이 거부(4xx)한 건 마켓의 답 — 200 + ok:false + 원문. 502는 답을 못 받았을 때만(우리 쪽 장애).
        code = 200 if res.get("market_status") else 502
        return jsonify(dict(out, ok=False, sent=False, error=f"쿠팡이 수정을 받지 않았어요 — {res.get('error')}",
                            market_status=res.get("market_status"), body=str(res.get("body") or "")[:8000])), code
    return jsonify(dict(out, sent=True, message="쿠팡에 고친 칸을 보냈어요 — 다시 심사가 끝나면 반영돼요."))


@bp.post("/collect/coupang/options")
def collect_coupang_options():
    """F48-c — 편집 화면 「쿠팡 필수 옵션」 블록: 카테고리 메타의 MANDATORY 칸 + 고를 옵션 목록.

    Request: `{product: buildProductData()}` · Response: `{ok, category, fields, choices, holds, notes}`.
    값은 **계획이 실제로 찾은 것**만 채워 온다(기본값 채우기 0) — 비면 빈칸이고 보류는 그대로다.
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    data = request.get_json(silent=True) or {}
    product = data.get("product") if isinstance(data.get("product"), dict) else {}
    if not product:
        return jsonify({"ok": False, "error": "상품 데이터가 필요합니다."}), 400
    from . import market_credentials as mc
    # 12-30 감독(사용성 31): 쿠팡을 연결하지 않은 판매자에게 「잠시 후 다시」만 되풀이됐다 — 다시 눌러도 같다.
    #   연결이 없으면 쿠팡에 묻지 않고 그 사실을 알린다(화면이 「쿠팡 연결하기」로 안내한다).
    #   검수 12-30: 「연결」은 등록·사전검증과 **같은 읽기**로 판정한다 — 오너의 쿠팡 키는 계정 이름이 붙은 자리에만 있을 수 있다
    #   (화면에 저장한 값만 보면 연결된 오너에게 「쿠팡을 연결하세요」가 나가고 쿠팡에 묻지도 않는다).
    try:
        from src.channel_sync import coupang_uploader as _cu
        with mc.seller_market_env(_seller_id(), ["coupang"]):
            connected = mc.is_connected(_seller_id(), "coupang")
            if not connected:
                from .market_cred_view import coupang_api_state
                _api = coupang_api_state()
                connected = bool(_api.get("unknown")) or not _api.get("missing")
            if not connected:
                return jsonify({"ok": False, "reason": "not_connected",
                                "error": "쿠팡을 연결하면 필수 옵션을 확인할 수 있어요."})
            out = _cu.option_form(product)
        # Y7-N: 「사이즈」 값이 모델명 하나뿐인 축 → 옵션 이름 후보 「모델」(자동 적용 없음 · 쿠팡 메타 매핑은 그대로)
        from src.uploaders.option_model_hint import suggestions as _model_hints
        out["name_suggest"] = _model_hints(product)
    except Exception as exc:
        logger.warning("[쿠팡 옵션] 조회 실패: %s", exc)
        return jsonify({"ok": False, "user_message": True,
                        "error": _for_seller("쿠팡 기준을 불러오지 못했어요. 잠시 뒤 다시 시도해 주세요.",
                                             f"쿠팡 기준을 불러오지 못했습니다 — {type(exc).__name__}")}), 502
    return jsonify(out), (200 if out.get("ok") else 422)


def _merge_stored_translation(product_data: dict, item_id: str) -> dict:
    """X2: 저장된 번역(옵션 `values_ko`·`name_ko`·상품명 `title_ko`)을 화면이 보낸 상품에 덮는다 — 방금 옮긴 결과로 재검증."""
    try:
        item = _get_owned_item(item_id) or {}
        ex = json.loads(item.get("extra_json") or "{}") or {}
    except Exception:
        return product_data
    out = dict(product_data)
    if isinstance(ex.get("options"), list) and ex["options"]:
        out["options"] = ex["options"]
    if ex.get("title_ko"):
        out["title_ko"] = ex["title_ko"]
    return out


# ── Z3(c)(오너 2026-10-04): 폰만 쓰는 유저의 최후 경로 — 사진·옵션을 폰에서 직접 넣는다 ─────────────
#   PC 확장이 없으면 사진·옵션이 영영 빈칸이라 등록이 안 됐다. 타오바오 앱에서 사진을 길게 눌러 저장 → 앨범에서 올린다.
#   올린 사진·적은 옵션은 「직접 수정」으로 적어 둔다 — 뒤에 보강이 돌아도 덮지 않는다(source_merge 규칙).
MANUAL_PHOTO_MAX = 20                       # 한 번에 올릴 장 수
MANUAL_PHOTO_BYTES = 10 * 1024 * 1024       # 한 장 크기
MANUAL_OPTION_AXES = 3
MANUAL_SKU_MAX = 60
MANUAL_CURRENCIES = ("KRW", "USD", "CNY", "JPY", "EUR")   # 오너 11-26 감독 2: 직접 넣는 원가의 통화(공유 초안엔 통화가 빈 경우가 있다)


def _save_manual_extra(item_id: str, ex: dict, **row) -> bool:
    from . import collect_history_store as _chs
    from src.collectors.collect_status import still_uncollected as _stu
    if "uncollected" in ex:
        ex["uncollected"] = _stu(ex)
    try:                                         # 오너 11-26 감독 2: 직접 넣은 원가가 있으면 등록 게이트를 연다(gate_ready = 가격 있음)
        if float(str(ex.get("price") or "0").replace(",", "")) > 0:
            ex["gate_ready"] = True
    except (TypeError, ValueError):
        pass
    return bool(_chs.update(item_id, seller_ids=_seller_identities(),
                            extra_json=json.dumps(ex, ensure_ascii=False), **row))


@bp.post("/collect/<item_id>/manual-photos")
def collect_manual_photos(item_id):
    """앨범에서 고른 사진 여러 장 → Cloudinary → 이 상품 갤러리 끝에. 실패한 장은 사유 그대로(가짜 성공 0)."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if not item:
        return jsonify({"ok": False, "error": "상품을 찾지 못했어요."}), 404
    files = [f for f in request.files.getlist("photos") if f and f.filename]
    if not files:
        return jsonify({"ok": False, "error": "올릴 사진을 골라 주세요."}), 400
    if len(files) > MANUAL_PHOTO_MAX:
        return jsonify({"ok": False, "error": f"한 번에 {MANUAL_PHOTO_MAX}장까지 올릴 수 있어요(고른 장 {len(files)})."}), 400
    from src.media.image_pipeline import upload_bytes
    try:
        ex = json.loads(item.get("extra_json") or "{}") or {}
    except Exception:
        ex = {}
    added, failed = [], []
    for i, f in enumerate(files, 1):
        raw = f.read()
        if not raw:
            failed.append(f"{i}번째: 빈 파일")
            continue
        if len(raw) > MANUAL_PHOTO_BYTES:
            failed.append(f"{i}번째: {len(raw) // 1024 // 1024}MB — 10MB 이하만")
            continue
        if not (str(f.mimetype or "").startswith("image/") or raw[:4] in (b"\xff\xd8\xff\xe0", b"\xff\xd8\xff\xe1", b"\x89PNG")
                or raw[:3] == b"\xff\xd8\xff"):
            failed.append(f"{i}번째: 사진 파일이 아니에요({f.mimetype or '형식 모름'})")
            continue
        try:
            up = upload_bytes(raw, folder="manual")
        except Exception as exc:                          # noqa: BLE001
            logger.warning("[직접 올린 사진] item=%s %d번째 실패: %s", str(item_id)[:8], i, exc)
            up = {"ok": False, "error": _for_seller("잠시 뒤 다시 올려 주세요", f"{type(exc).__name__}: {str(exc)[:120]}")}
        if up.get("ok") and up.get("secure_url"):
            added.append(up["secure_url"])
        else:
            failed.append(f"{i}번째: 올리지 못했어요 — {up.get('error') or '주소를 못 받음'}")
    if not added:
        return jsonify({"ok": False, "error": "한 장도 올리지 못했어요.", "failed": failed}), 502
    imgs = [u for u in (ex.get("images") or []) if isinstance(u, str) and u]
    ex["images"] = imgs + [u for u in added if u not in imgs]
    ex.setdefault("field_sources", {})["images"] = "manual"
    man = dict(ex.get("manual_fields") or {}) if isinstance(ex.get("manual_fields"), dict) else {}
    man["images"] = datetime.now(timezone.utc).isoformat()
    ex["manual_fields"] = man
    ex["manual_photos"] = int(ex.get("manual_photos") or 0) + len(added)
    ok = _save_manual_extra(item_id, ex, image_url=ex["images"][0])
    if ok:                                                # Z3-C: 직접 채운 상품은 이월 대기에서 뺀다(자동으로 다시 부르지 않음)
        try:
            from src.services import onebound_carry as _carry
            _carry.remove(item_id, "사진 추가로 직접 채움")
        except Exception as exc:                          # noqa: BLE001
            logger.warning("[이월 대기] 빼기 실패: %s", exc)
    logger.info("[폰 사진 추가] item=%s 올림=%d 실패=%d 저장=%s", item_id, len(added), len(failed), ok)
    return jsonify({"ok": ok, "added": len(added), "failed": failed, "images_count": len(ex["images"]),
                    "error": "" if ok else "사진은 올렸지만 상품에 저장하지 못했어요."}), (200 if ok else 502)


def _manual_options(raw) -> tuple:
    """`[{name, values}]` 정리 → (옵션, 오류). 값은 쉼표·줄바꿈으로 나뉜 문자열이어도 된다."""
    opts, errs = [], []
    for o in (raw or [])[:MANUAL_OPTION_AXES + 1]:
        if not isinstance(o, dict):
            continue
        name = str(o.get("name") or "").strip()[:25]
        vals = o.get("values")
        if isinstance(vals, str):
            vals = re.split(r"[,，、\n]+", vals)
        vals = list(dict.fromkeys(str(v).strip()[:30] for v in (vals or []) if str(v).strip()))
        if not name and not vals:
            continue
        if not name:
            errs.append("옵션 이름(예: 색상)이 비었어요")
        elif not vals:
            errs.append(f"「{name}」 값이 비었어요")
        else:
            opts.append({"name": name, "values": vals})
    if len(opts) > MANUAL_OPTION_AXES:
        errs.append(f"옵션 축은 {MANUAL_OPTION_AXES}개까지예요")
    return opts[:MANUAL_OPTION_AXES], errs


def _manual_title(ex: dict, title: str) -> None:
    from src.collectors import ko_polish as _kp
    if _kp.has_foreign(title):
        ex["title"] = title                      # 중국어로 적었으면 원문 칸 — 번역(자동 번역·「번역하고 다시 검증」)이 옮긴다
        ex.pop("title_ko", None)
    else:
        ex["title"] = ex.get("title") or title
        ex["title_ko"] = title
    ex.setdefault("field_sources", {})["title"] = "manual"
    man = dict(ex.get("manual_fields") or {}) if isinstance(ex.get("manual_fields"), dict) else {}
    man["title"] = datetime.now(timezone.utc).isoformat()
    ex["manual_fields"] = man


@bp.post("/collect/<item_id>/manual-options")
def collect_manual_options(item_id):
    """옵션 축·값 직접 입력 → 옵션 + SKU(조합마다 **같은 가격** — 화면에 그렇게 적는다). 「직접 수정」으로 표시."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if not item:
        return jsonify({"ok": False, "error": "상품을 찾지 못했어요."}), 404
    data = request.get_json(force=True, silent=True) or {}
    title_in = re.sub(r"\s+", " ", str(data.get("title") or "")).strip()[:100]
    opts, errs = _manual_options(data.get("options"))
    try:
        ex = json.loads(item.get("extra_json") or "{}") or {}
    except Exception:
        ex = {}
    cur_in = str(data.get("currency") or "").strip().upper()
    if cur_in and cur_in not in MANUAL_CURRENCIES:
        return jsonify({"ok": False, "error": f"통화는 {'·'.join(MANUAL_CURRENCIES)} 중에서 골라 주세요."}), 400
    if cur_in:
        ex["currency"] = cur_in
    price_only = str(data.get("price") or "").replace(",", "").strip()
    if not opts and not errs and (title_in or price_only):
        # 상품명·원가만(옵션 없는 상품 — 알리 공유 초안처럼 가격만 비었을 때). 「직접 수정」으로 적는다.
        row = {}
        if title_in:
            _manual_title(ex, title_in)
            row["title"] = title_in
        if price_only:
            try:
                if float(price_only) <= 0:
                    raise ValueError
            except (TypeError, ValueError):
                return jsonify({"ok": False, "error": "원가는 0보다 큰 숫자로 적어 주세요."}), 400
            if not str(ex.get("currency") or item.get("currency") or "").strip():
                return jsonify({"ok": False, "error": "통화를 골라 주세요 — 원가가 어느 돈인지 모르면 판매가를 낼 수 없어요."}), 400
            ex["price"] = price_only
            ex["price_source"] = "manual"
            ex.setdefault("field_sources", {})["price"] = "manual"
            man = dict(ex.get("manual_fields") or {}) if isinstance(ex.get("manual_fields"), dict) else {}
            man["price"] = datetime.now(timezone.utc).isoformat()
            ex["manual_fields"] = man
            row.update(price=price_only, currency=str(ex.get("currency") or item.get("currency") or ""))
        ok = _save_manual_extra(item_id, ex, **row)
        return jsonify({"ok": ok, "title": title_in, "sku_count": 0, "price": price_only,
                        "currency": str(ex.get("currency") or ""), "error": "" if ok else "저장하지 못했어요."}), (200 if ok else 502)
    if errs or not opts:
        return jsonify({"ok": False, "error": " · ".join(errs) or "옵션을 하나 이상 적어 주세요."}), 400
    if title_in:
        _manual_title(ex, title_in)
    price_in = str(data.get("price") or "").replace(",", "").strip()
    price = price_in or str(ex.get("price") or item.get("price") or "").strip()
    try:
        if float(price) <= 0:
            raise ValueError
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "가격이 없어요 — 옵션 가격(모든 옵션 같음)을 적어 주세요."}), 400
    import itertools
    combos = list(itertools.product(*[o["values"] for o in opts]))
    if len(combos) > MANUAL_SKU_MAX:
        return jsonify({"ok": False, "error": f"옵션 조합이 {len(combos)}개예요 — {MANUAL_SKU_MAX}개 이하로 줄여 주세요."}), 400
    cur = str(ex.get("currency") or item.get("currency") or "")
    if not cur:
        return jsonify({"ok": False, "error": "통화를 골라 주세요 — 원가가 어느 돈인지 모르면 판매가를 낼 수 없어요."}), 400
    ex["options"] = opts
    ex["skus"] = [{"spec": list(c), "price": price, "currency": cur, "source": "manual_same_price"} for c in combos]
    ex["sku_price_note"] = "직접 입력 — 모든 옵션 같은 가격"
    fs = ex.setdefault("field_sources", {})
    fs["options"] = fs["sku"] = "manual"
    man = dict(ex.get("manual_fields") or {}) if isinstance(ex.get("manual_fields"), dict) else {}
    man["options"] = man["sku"] = datetime.now(timezone.utc).isoformat()
    ex["manual_fields"] = man
    if price_in:
        ex["price"] = price_in
        ex["price_source"] = "manual"
    ok = _save_manual_extra(item_id, ex, **({"title": title_in} if title_in else {}), **({"price": price_in, "currency": cur} if price_in else {}))
    logger.info("[폰 옵션 입력] item=%s 축=%d 조합=%d 저장=%s", item_id, len(opts), len(combos), ok)
    return jsonify({"ok": ok, "options": opts, "sku_count": len(combos), "price": price, "currency": cur,
                    "error": "" if ok else "저장하지 못했어요."}), (200 if ok else 502)


@bp.post("/collect/<item_id>/coupang-fields")
def collect_coupang_fields(item_id):
    """오너 11-26 저녁 ③ — 쿠팡 사전검증 보류를 폰 카드에서 채운다(저장만 · 전송 0).
    `{attributes: [{name, value}], value_overrides: {원문: 한국어}, origin}` — 넣은 칸만 합친다(빈 값은 무시 · 다른 칸 그대로).
    필수 옵션 = 편집 화면 F48-c와 같은 자리(`coupang_attributes`) · 옵션 값 = `option_value_overrides` · 원산지 = `origin`."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if item is None:
        return jsonify({"ok": False, "error": "항목을 찾을 수 없습니다."}), 404
    data = request.get_json(force=True, silent=True) or {}
    attrs = [{"attributeTypeName": str(a.get("name") or "").strip()[:40], "attributeValueName": str(a.get("value") or "").strip()[:60]}
             for a in (data.get("attributes") or []) if isinstance(a, dict)]
    attrs = [a for a in attrs if a["attributeTypeName"] and a["attributeValueName"]]
    ovs = {str(k).strip()[:60]: str(v).strip()[:60] for k, v in (data.get("value_overrides") or {}).items()
           if str(k).strip() and str(v).strip()} if isinstance(data.get("value_overrides"), dict) else {}
    origin = str(data.get("origin") or "").strip()[:40]
    if not (attrs or ovs or origin):
        return jsonify({"ok": False, "error": "넣은 값이 없어요."}), 400
    saved = []

    def _put(ex):
        if attrs:
            names = {a["attributeTypeName"] for a in attrs}
            keep = [a for a in (ex.get("coupang_attributes") or []) if isinstance(a, dict) and a.get("attributeTypeName") not in names]
            ex["coupang_attributes"] = attrs + keep
            saved.append(f"필수 옵션 {len(attrs)}칸")
        if ovs:
            ov = dict(ex.get("option_value_overrides") or {})
            ov.update(ovs)
            ex["option_value_overrides"] = ov
            saved.append(f"옵션 값 {len(ovs)}개")
        if origin:
            ex["origin"] = origin
            _mf = ex.get("manual_fields") if isinstance(ex.get("manual_fields"), dict) else {}
            _mf["origin"] = True
            ex["manual_fields"] = _mf
            saved.append("원산지")
        return ex
    from . import collect_history_store as _chs
    ok = _chs.merge_extra(str(item_id), _put, seller_ids=_seller_identities())
    if not ok:
        return jsonify({"ok": False, "error": "저장하지 못했어요 — 잠시 뒤 다시 눌러 주세요."}), 502
    return jsonify({"ok": True, "saved": saved, "message": "저장했어요 — " + " · ".join(saved) + ". 다시 사전검증해요."})


@bp.post("/collect/<item_id>/drop-unpriced")
def collect_drop_unpriced(item_id):
    """오너 11-26 오후 ① — 「가격 없음 n개 — 빼고 등록」: 가격을 못 읽은 옵션 조합을 등록에서 뺀다(가격 있는 SKU만 남김).
    축마다 어느 SKU에도 안 남는 값은 옵션에서도 뺀다. 무엇을 뺐는지 남긴다. 마켓 전송 0."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if not item:
        return jsonify({"ok": False, "error": "상품을 찾지 못했어요."}), 404
    try:
        ex = json.loads(item.get("extra_json") or "{}") or {}
    except Exception:
        ex = {}
    skus = [k for k in (ex.get("skus") or []) if isinstance(k, dict) and k.get("spec")]
    miss = [m for m in (ex.get("sku_missing") or []) if isinstance(m, dict)]
    if not skus:
        return jsonify({"ok": False, "error": "가격 있는 조합이 하나도 없어요 — 다시 가져와 주세요."}), 400
    kept_vals = [set() for _ in range(max(len(k["spec"]) for k in skus))]
    for k in skus:
        for i, v in enumerate(k["spec"]):
            kept_vals[i].add(str(v))
    dropped_vals = []
    opts = []
    for i, o in enumerate([o for o in (ex.get("options") or []) if isinstance(o, dict)]):
        if i < len(kept_vals):
            vals = [v for v in (o.get("values") or []) if str(v) in kept_vals[i]]
            dropped_vals += [f"{o.get('name')}: {v}" for v in (o.get("values") or []) if str(v) not in kept_vals[i]]
            opts.append({**o, "values": vals})
        else:
            opts.append(o)
    ex["options"] = opts
    ex["sku_missing_ack"] = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "by": str(session.get("email") or _seller_id()),
                             "dropped_combos": len(miss), "dropped_values": dropped_vals}
    from . import collect_history_store as _chs
    ok = bool(_chs.update(item_id, seller_ids=_seller_identities(), extra_json=json.dumps(ex, ensure_ascii=False)))
    return jsonify({"ok": ok, "kept": len(skus), "dropped": len(miss), "dropped_values": dropped_vals,
                    "error": "" if ok else "저장하지 못했어요."}), (200 if ok else 502)


@bp.post("/collect/<item_id>/ship-ratio-override")
def collect_ship_ratio_override(item_id):
    """Z5: 「배송비 비율 n% — 보류」를 **그래도 등록**으로 푼다(오너·그 분 모두). 누가·언제·무슨 사유였는지 남긴다."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if not item:
        return jsonify({"ok": False, "error": "상품을 찾지 못했어요."}), 404
    try:
        ex = json.loads(item.get("extra_json") or "{}") or {}
    except Exception:
        ex = {}
    from .product_builder import build_product
    from .shipping_ratio import estimate
    est = estimate(build_product(item, seller_id=_seller_id()), _seller_id())
    rec = {"at": datetime.now(timezone.utc).isoformat(), "by": str(session.get("email") or _seller_id()),
           "line": est.get("line") or "", "ratio_pct": est.get("ratio_pct")}
    ex["ship_ratio_override"] = rec
    from . import collect_history_store as _chs
    ok = bool(_chs.update(item_id, seller_ids=_seller_identities(), extra_json=json.dumps(ex, ensure_ascii=False)))
    logger.warning("[배송비 비율] 그래도 등록 — item=%s by=%s · %s", item_id, rec["by"], rec["line"])
    return jsonify({"ok": ok, "override": rec, "error": "" if ok else "저장하지 못했어요."}), (200 if ok else 502)


@bp.post("/collect/<item_id>/naver-split-ok")
def collect_naver_split_ok(item_id):
    """Y11-P(오너 2026-10-15): 네이버 옵션 가격 폭 보류 — 「가격대별로 나눠 등록」을 **오너가 확인**한다(누르기 전엔 나누지 않는다).

    지금 계산한 분할 묶음의 서명을 남긴다 — 환율·원가가 바뀌어 묶음이 달라지면 다시 묻는다. `{"cancel": true}`면 확인을 지운다.
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if not item:
        return jsonify({"ok": False, "error": "상품을 찾지 못했어요."}), 404
    data = request.get_json(force=True, silent=True) or {}
    try:
        ex = json.loads(item.get("extra_json") or "{}") or {}
    except Exception:
        ex = {}
    from . import collect_history_store as _chs
    if data.get("cancel"):
        ex.pop("naver_split_ok", None)
        ok = bool(_chs.update(item_id, seller_ids=_seller_identities(), extra_json=json.dumps(ex, ensure_ascii=False)))
        return jsonify({"ok": ok, "cancelled": True}), (200 if ok else 502)
    from .product_builder import build_product
    from src.channel_sync.coupang_uploader import with_sku_prices
    from src.uploaders import naver_options as _no
    from . import market_credentials as mc
    with mc.seller_market_env(_seller_id(), ["smartstore"]):
        op = _no.plan(with_sku_prices(build_product(item, seller_id=_seller_id()), market="smartstore"))
    if op.get("reason_code") != _no.REASON_SPLIT:
        return jsonify({"ok": False, "error": "지금 계산으로는 나눌 필요가 없어요 — 다시 사전검증해 주세요."}), 409
    rec = {"at": datetime.now(timezone.utc).isoformat(), "by": str(session.get("email") or _seller_id()),
           "sig": _no.split_sig(op.get("split") or []),
           "groups": [{"suffix": g.get("suffix"), "skus": g.get("skus"), "min": g.get("min"), "max": g.get("max")}
                      for g in op.get("split") or []]}
    ex["naver_split_ok"] = rec
    ok = bool(_chs.update(item_id, seller_ids=_seller_identities(), extra_json=json.dumps(ex, ensure_ascii=False)))
    logger.warning("[네이버 분할] 오너 확인 — item=%s by=%s 묶음 %d", item_id, rec["by"], len(rec["groups"]))
    return jsonify({"ok": ok, "split": rec, "error": "" if ok else "저장하지 못했어요."}), (200 if ok else 502)


def _kick_coupang_detail_refresh(item_id: str) -> bool:
    """Y11-Q(오너 2026-10-16) — 상세 번역이 성공했고 이 상품이 이미 쿠팡에 등록돼 있으면 등록본 상세를 수정 API로 갱신
    (백그라운드 · 같은 상세는 다시 안 보냄 · 막히면 「승인 후 자동 갱신」 큐). 시작했으면 True."""
    try:
        item = _get_owned_item(str(item_id))
        if not item:
            return False
        from src.services import coupang_detail_refresh as _cdr
        ex = json.loads(item.get("extra_json") or "{}") or {}
        if not _cdr.coupang_uploads(ex):
            return False
        import contextvars as _cv
        import threading as _th
        sid_, ids = _seller_id(), _seller_identities()
        from . import collect_history_store as _chs

        def _run():
            _cdr.refresh_item(item, seller_id=sid_, save=_cdr.store_save(str(item_id), ids))
        _th.Thread(target=_cv.copy_context().run, args=(_run,), daemon=True).start()
        return True
    except Exception as exc:                                         # noqa: BLE001 — 갱신 시작 실패가 검증을 막지 않는다
        logger.warning("[쿠팡 상세 갱신] 시작 실패 item=%s: %s", str(item_id)[:8], exc)
        return False


@bp.post("/collect/<item_id>/coupang-detail-refresh")
def collect_coupang_detail_refresh_now(item_id):
    """Y11-R 보강(오너 2026-10-16 모바일): 상태 팝업 쿠팡 줄 「지금 갱신」 — 크론 없이 **그 자리에서** 상세 갱신 1건.

    등록과 같은 빌더로 상세(이미지 블록 + 규격 글)를 만들고, 번역이 되면 쿠팡 상품 수정 API로 보낸다. 결과 줄
    (`sent·ok·state·error·market_status·body` + 이미지 블록 판정·번역 제공자/과금)을 그대로 돌려준다 — 팝업이 원문을 보인다.
    번역이 아직이면 보내지 않고 큐에 남긴다(지어낸 성공 0). 수정은 쿠팡 「승인필요」 — 판매중 상품도 다시 심사.
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if item is None:
        return jsonify({"ok": False, "error": "항목을 찾을 수 없습니다."}), 404
    data = request.get_json(force=True, silent=True) or {}
    market = str(data.get("market") or "").strip()
    if not market.startswith("coupang"):
        return jsonify({"ok": False, "error": "쿠팡 등록본만 갱신할 수 있어요."}), 400
    forbidden = _account_codes_forbidden([market])
    if forbidden:
        return forbidden
    from src.services import coupang_detail_refresh as _cdr
    from . import collect_history_store as _chs
    if not any(u["market"] == market for u in _cdr.coupang_uploads(json.loads(item.get("extra_json") or "{}") or {})):
        return jsonify({"ok": False, "error": "이 마켓에 쿠팡 등록 기록(상품번호)이 없어요."}), 404
    import contextvars as _cv
    import threading as _th
    import uuid as _uuid
    ids, sid_ = _seller_identities(), _seller_id()
    job = _uuid.uuid4().hex[:12]
    _CDR_NOW[job] = {"state": "running", "item": str(item_id), "market": market, "seller": sid_}

    def _run():
        # 번역(체인)·쿠팡 조회·수정(이미지 블록 거부면 글만 한 번 더)까지 20~30초 — 요청을 붙잡지 않고 팝업이 묻는다
        try:
            rows = _cdr.refresh_item(item, seller_id=sid_, markets=[market], save=_cdr.store_save(str(item_id), ids))
            r = rows[0] if rows else {"error": "보낼 등록본이 없어요"}
            try:
                r["sync_line"] = _cdr.sync_line(json.loads((_chs.get(str(item_id), seller_ids=ids) or {})
                                                           .get("extra_json") or "{}") or {}, market, str(item_id))
            except Exception:                                    # noqa: BLE001 — 한 줄 재료
                pass
            _CDR_NOW[job].update(state="done", row=r)
        except Exception as exc:                                 # noqa: BLE001 — 원문 그대로
            logger.warning("[쿠팡 상세 새로 고침] item=%s 실패: %s", str(item_id)[:8], exc)
            _CDR_NOW[job].update(state="done", row={"error": _for_seller(
                "쿠팡 상세를 새로 고치지 못했어요. 잠시 뒤 다시 시도해 주세요.", f"{type(exc).__name__}: {str(exc)[:300]}")})
    _th.Thread(target=_cv.copy_context().run, args=(_run,), daemon=True).start()
    while len(_CDR_NOW) > 50:                                    # 오래된 잡은 버린다(한 워커 메모리)
        _CDR_NOW.pop(next(iter(_CDR_NOW)))
    return jsonify({"ok": True, "job": job, "state": "running"}), 202


#: Y11-R 보강 — 「지금 갱신」 잡(한 워커 · 결과는 등록 기록 `coupang_detail_sync`에도 남는다)
_CDR_NOW: dict = {}


@bp.get("/collect/<item_id>/coupang-detail-refresh")
def collect_coupang_detail_refresh_poll(item_id):
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    j = _CDR_NOW.get(str(request.args.get("job") or ""))
    if not j or j.get("item") != str(item_id) or j.get("seller") != _seller_id():
        return jsonify({"ok": False, "error": "갱신 작업을 찾지 못했어요(서버가 다시 시작됐을 수 있어요) — 다시 눌러 주세요."}), 404
    return jsonify({"ok": True, "state": j["state"], "row": j.get("row")})


@bp.post("/collect/<item_id>/detail-retranslate")
def collect_detail_retranslate(item_id):
    """Y11P-2(오너 2026-10-15): 상세 규격 줄 번역 실패로 쿠팡 보류 → 「다시 번역」 — 60초 기다림 없이 지금 다시 묻는다(텐센트).
    성공하면 프로세스 캐시에 남아 바로 다음 사전검증·등록이 그 번역을 쓴다. 수집 원본은 그대로."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if not item:
        return jsonify({"ok": False, "error": "상품을 찾지 못했어요."}), 404
    from .product_builder import build_product
    from .upload_dispatcher import _market_desc_source
    from .ai.translator import _BILINGUAL_DIVIDER
    from src.uploaders import detail_translate as _dt
    pd = build_product(item, seller_id=_seller_id())
    o = _dt.outbound(str(_market_desc_source(pd) or "").split(_BILINGUAL_DIVIDER)[0], force=True)
    ok = not o["failed"]
    logger.info("[상세 번역] 다시 번역 item=%s 옮김 %s · 실패 %s(%s)", item_id, o["translated"], o["failed"], o["why"])
    if ok and o["translated"]:
        _kick_coupang_detail_refresh(item_id)                         # Y11-Q: 이미 쿠팡에 나간 상세도 갱신
    return jsonify({"ok": ok, "translated": o["translated"], "failed": o["failed"], "spec_failed": len(o["spec_failed"]),
                    "error": "" if ok else f"아직 번역하지 못했어요({o['why'] or '번역 실패'}) — 잠시 뒤 다시 눌러 주세요."}), 200


@bp.post("/collect/<item_id>/lead-time-override")
def collect_lead_time_override(item_id):
    """Y7-O: 선주문(옵션 값 발송 소요 꼬리) 보류를 **그래도 등록**으로 푼다 — 자동 등록 체인은 풀지 않는다(오너 방침).
    누가·언제·어떤 원문이었는지 남긴다."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if not item:
        return jsonify({"ok": False, "error": "상품을 찾지 못했어요."}), 404
    try:
        ex = json.loads(item.get("extra_json") or "{}") or {}
    except Exception:
        ex = {}
    from src.collectors import option_leadtime as _olt
    s = _olt.summary(ex) or {}
    rec = {"at": datetime.now(timezone.utc).isoformat(), "by": str(session.get("email") or _seller_id()),
           "raw": s.get("raw") or "", "max_days": s.get("max_days")}
    ex["lead_time_override"] = rec
    from . import collect_history_store as _chs
    ok = bool(_chs.update(item_id, seller_ids=_seller_identities(), extra_json=json.dumps(ex, ensure_ascii=False)))
    logger.warning("[선주문] 그래도 등록 — item=%s by=%s · %s", item_id, rec["by"], rec["raw"])
    return jsonify({"ok": ok, "override": rec, "error": "" if ok else "저장하지 못했어요."}), (200 if ok else 502)


@bp.post("/collect/<item_id>/voltage-override")
def collect_voltage_override(item_id):
    """Y8 전압·플러그: 「전압/플러그 불일치」(모든 SKU 국내 판매 제외)를 **그래도 등록**으로 푼다. 누가·언제·무슨 사유였는지 남긴다."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if not item:
        return jsonify({"ok": False, "error": "상품을 찾지 못했어요."}), 404
    try:
        ex = json.loads(item.get("extra_json") or "{}") or {}
    except Exception:
        ex = {}
    reasons = sorted({str(k.get("sale_excluded")) for k in (ex.get("skus") or []) if isinstance(k, dict) and k.get("sale_excluded")})
    rec = {"at": datetime.now(timezone.utc).isoformat(), "by": str(session.get("email") or _seller_id()),
           "line": " · ".join(reasons)}
    ex["voltage_override"] = rec
    from . import collect_history_store as _chs
    ok = bool(_chs.update(item_id, seller_ids=_seller_identities(), extra_json=json.dumps(ex, ensure_ascii=False)))
    logger.warning("[전압·플러그] 그래도 등록 — item=%s by=%s · %s", item_id, rec["by"], rec["line"])
    return jsonify({"ok": ok, "override": rec, "error": "" if ok else "저장하지 못했어요."}), (200 if ok else 502)


def coupang_exposure_data(item: dict) -> dict:
    """Y7(오너 2026-10-04) — 「쿠팡 노출」: 쿠팡 검색 카드(대표 1장 · 상품명 2줄 · 가격) + 상세 상단 줄(대표+추가 이미지) +
    대표 사진 자동 판정. **등록이 보낼 목록 그대로**(`effective_images` — 번역본 사용·대표 지정·프로모션 제외 반영)."""
    from .product_builder import build_product
    from .upload_dispatcher import UploadDispatcher
    from src.services import image_translate_store as its
    from src.services import coupang_image_check as cic
    iid = str(item.get("id") or "")
    product = build_product(item, seller_id=_seller_id())
    ex = json.loads(item.get("extra_json") or "{}") or {}
    originals = list(product.get("images") or [])
    plan = {p["idx"]: p for p in its.effective_plan(ex, originals=originals, item_id=iid)}
    eff = its.effective_images(ex, originals=originals, item_id=iid)
    _user_x = set(str(u) for u in (ex.get("images_excluded") or []) if u)          # 오너 11-25 ①d: 유저가 뺀 장
    order = [i for i, _u in its.rep_first([(p["idx"], p) for p in plan.values() if not p.get("promo_excluded")
                                           and str(p.get("original") or "") not in _user_x]
                                          or [(p["idx"], p) for p in plan.values()], originals, ex)]
    from src.services.image_translate_auto import per_item_cap as _cap
    _gal_cap = _cap("gallery")
    _upside = {int(e.get("idx", -1)): True for e in (ex.get("images_ko") or []) if isinstance(e, dict) and e.get("upside_down")}
    _edits = {int(e.get("idx", -1)): e.get("edit") for e in (ex.get("images_ko") or [])
              if isinstance(e, dict) and isinstance(e.get("edit"), dict) and e.get("url") == e["edit"].get("url")}
    strip = [{"idx": i, "url": eff[n] if n < len(eff) else plan[i]["url"], "original": plan[i]["original"],
              "source": plan[i]["source"], "translatable": plan[i]["translatable"], "use": plan[i]["use"],
              "rep": n == 0, "edited": (_edits.get(i) or {}).get("by") or "",
              # Y11-C2(오너 2026-10-14): 건당 상한(갤러리 6)을 넘은 장 — 번역을 보내지 않는다(원본). 편집은 OCR 상자로 된다.
              "capped": i >= _gal_cap and plan[i]["source"] != "translated" and not _edits.get(i),
              # Y11-H: 텐센트가 거꾸로 번역해 원본으로 둔 장 — 「글자 고치기」 대상
              "fix_text": bool(_upside.get(i)) and plan[i]["source"] != "translated" and not _edits.get(i)} for n, i in enumerate(order)]
    # Y11: 등록에서 빠진 갤러리 사진(판촉 의심·위험 제외) — 「사진 편집」으로 판촉 글자를 지우면 다시 들어간다
    _risk_x = {int(e.get("idx", -1)) for e in (ex.get("images_ko") or []) if isinstance(e, dict) and e.get("risk_exclude")}
    left_out = [{"idx": i, "original": plan[i]["original"], "url": plan[i]["url"],
                 "user": str(plan[i]["original"]) in _user_x,
                 "reason": ("직접 뺐어요 — 등록에서만 빠져요(원본은 그대로)" if str(plan[i]["original"]) in _user_x else
                            "위험 항목으로 뺌" if i in _risk_x else "프로모션 의심 — " + ", ".join((plan[i].get("promo") or [])[:3]))}
                for i in sorted(plan) if i not in order or i in _risk_x]
    price, why = UploadDispatcher.sell_price_in(dict(product), "KRW", "coupang")
    rep = eff[0] if eff else ""
    # Y6-C B: 대표 사진 판정(내려받기 + OCR)은 요청 밖에서 — 아직이면 {state: pending}, 화면이 3초마다 /check로 묻는다.
    chk = cic.start_check(rep) if rep else {"state": "unknown", "why": "이미지 0장", "flags": []}
    from src.services import prop_text as _pt
    chk = cic.apply_exempt(chk, _pt.exempt(ex))                 # Y11-G 반례: 책·포스터·간판 상품이면 소품 규칙 끔
    ov = ex.get("rep_image_override") if isinstance(ex.get("rep_image_override"), dict) else {}
    hold = cic.hold(dict(product, images_effective=eff, rep_image_override=ov), "coupang", cached_only=True) if rep else None
    return {"ok": True, "name": product.get("coupang_name") or product.get("title") or "",
            "price": int(price) if price else None, "price_why": "" if price else (why or "판매가를 못 냈어요"),
            "rep": rep, "rep_original": strip[0]["original"] if strip else "", "strip": strip[:10], "left_out": left_out[:10], "check": chk,
            "hold": hold, "override": ov if ov and ov.get("url") == rep else None,
            # M5 후속: 이미지 번역이 왜 안 됐나(공급사 원문) — 카드 「나갈 사진」 옆 배지. 없으면 null.
            "imgko_fail": _imgko_failure(iid, ex),
            # Y11-C2: 실패가 없어도 「다시 번역」 자리 + 오늘 텐센트 호출 수(공급사 미연결이면 null — 누를 곳을 만들지 않는다)
            "imgko_status": _imgko_status(iid),
            # Y11-K: 이 상품 버튼(OCR 다시 판정·번역 다듬기) — 과금이라 공유 사용자(오너 서버 자격)만 보인다
            "diag_ok": _diag_buttons_ok(),
            # Y11-U: 옵션(SKU) 사진 — 쿠팡 옵션 썸네일로 나갈 사진(번역본/원본) · 판촉 글자면 「지우기 제안」
            "options": sku_option_rows(ex, iid)}


def sku_option_rows(extra: dict, item_id: str = "") -> list:
    """Y11-U(오너 2026-10-16 14:58) — 「옵션 사진」 줄 재료: SKU 사진마다 `{idx, url, original, source, status, reason, promo, labels}`.
    `labels` = 그 사진을 쓰는 SKU 옵션 값(한국어 — 못 옮긴 조각은 원문). 판촉 글자(正品保障·20年质保 등)는 빼지 않고 「지우기 제안」."""
    from src.services import image_translate_store as its
    from src.services import detail_image_plan as _dip
    try:
        from src.collectors.option_ko import spec_ko as _sk
    except Exception:                                            # noqa: BLE001
        _sk = None
    plan = its.effective_plan(extra, kind="sku", item_id=item_id)
    if not plan:
        return []
    by_img: dict = {}
    for k in extra.get("skus") or []:
        if not isinstance(k, dict):
            continue
        u = str(k.get("image") or k.get("img") or k.get("pic") or "")
        spec = [str(x) for x in (k.get("spec") or []) if str(x).strip()]
        try:
            lab = " / ".join(_sk(extra, spec)) if (_sk and spec) else " / ".join(spec)
        except Exception:                                        # noqa: BLE001
            lab = " / ".join(spec)
        if u and lab and lab not in by_img.setdefault(u, []):
            by_img[u].append(lab)
    ents = {int(e.get("idx", -1)): e for e in (extra.get(its.keys_of("sku")[1]) or []) if isinstance(e, dict)}
    rows = []
    for p in plan:
        e = ents.get(p["idx"]) or {}
        promo = list(p.get("promo") or [])
        if e.get("status") == "done":
            txt = _dip.entry_text(e)
            x = _dip.text_exclusion(txt)
            for h in ([x] if x else []) + _dip.badge_hits(txt):    # 판촉 + 보증·정품 배지 — 빼지 않고 「지우기 제안」
                if h not in promo:
                    promo.append(h)
        rows.append({"idx": p["idx"], "url": p["url"], "original": p["original"], "source": p["source"],
                     "status": p.get("status") or "", "reason": str(e.get("reason") or e.get("error_message") or "")[:120],
                     "promo": promo, "labels": by_img.get(p["original"], [])[:3]})
    return rows


def _item_sku(item) -> str:
    """Y11-K: 드로어 상단 상품번호(SKU) — 등록이 쓰는 것과 같은 규칙(주소에서 뽑음 · 셀러가 적어 둔 값이 이김)."""
    try:
        from src.collectors.product_key import vendor_sku
        ex = json.loads((item or {}).get("extra_json") or "{}") or {}
        return str(ex.get("sku") or vendor_sku(str((item or {}).get("url") or "")) or "")
    except Exception:                                            # noqa: BLE001
        return ""


def _diag_buttons_ok() -> bool:
    try:
        from . import market_pick as _mp
        return bool(_mp.session_is_shared())
    except Exception:                                            # noqa: BLE001
        return False


def _imgko_status(item_id: str = ""):
    try:
        from src.services import image_translate_tencent as _tc
        if not _tc.is_configured():
            return None
        from src.services import image_translate_auto as _ita
        return _ita.queue_line(item_id)                        # Y11-D: 상한·대기는 실패 배지가 아니라 이 줄이 말한다
    except Exception as exc:                                     # noqa: BLE001
        logger.warning("[이미지번역] 오늘 호출 수 읽기 실패: %s", exc)
        return None


def _imgko_failure(item_id: str, ex: dict):
    try:
        from src.services import image_translate_auto as _ita
        return _ita.item_failure(item_id, ex) or None
    except Exception as exc:                                     # noqa: BLE001 — 배지 재료를 못 읽어도 미리보기는 그린다
        logger.warning("[이미지번역] 실패 사유 판정 실패 item=%s: %s", item_id, exc)
        return None


@bp.get("/collect/<item_id>/coupang-exposure/check")
def collect_coupang_exposure_check(item_id):
    """Y6-C B: 미리보기의 대표 사진 판정만 — `{ok, rep, check, hold}`. 요청 안에서 재지 않는다(없으면 pending)."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if not item:
        return jsonify({"ok": False, "error": "상품을 찾지 못했어요."}), 404
    from src.services import coupang_image_check as cic
    rep = str(request.args.get("rep") or "")
    chk = cic.start_check(rep) if rep else {"state": "unknown", "why": "이미지 0장", "flags": []}
    try:
        from src.services import prop_text as _pt
        chk = cic.apply_exempt(chk, _pt.exempt(json.loads(item.get("extra_json") or "{}") or {}))   # Y11-G 반례
    except Exception:                                            # noqa: BLE001
        pass
    hold = None
    if chk.get("state") == "ok":
        try:
            from .product_builder import build_product
            ex = json.loads(item.get("extra_json") or "{}") or {}
            ov = ex.get("rep_image_override") if isinstance(ex.get("rep_image_override"), dict) else {}
            hold = cic.hold(dict(build_product(item, seller_id=_seller_id()), images_effective=[rep], rep_image_override=ov),
                            "coupang", cached_only=True)
        except Exception as exc:                                  # noqa: BLE001
            logger.warning("[쿠팡 노출] 보류 판정 실패 item=%s: %s", item_id, exc)
    return jsonify({"ok": True, "rep": rep, "check": chk, "hold": hold})


@bp.get("/collect/<item_id>/coupang-exposure")
def collect_coupang_exposure(item_id):
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if not item:
        return jsonify({"ok": False, "error": "상품을 찾지 못했어요."}), 404
    reverted = _image_edit_drop_legacy(item_id, item)            # Y11-B: 색 덩어리로 지운 편집본 → 번역본·원본으로
    if reverted:
        item = _get_owned_item(item_id) or item
    try:
        d = coupang_exposure_data(item)
        if reverted:
            d["edit_reverted"] = reverted
        return jsonify(d)
    except Exception as exc:                                     # noqa: BLE001
        # M5 후속(실사용 1호): 「불러오지 못했어요」만 나왔다 — 500 HTML이라 화면이 사유를 못 읽었다. 예외명·메시지를 그대로.
        logger.warning("[쿠팡 노출] item=%s 미리보기 실패: %s", item_id, exc)
        return jsonify({"ok": False, "error": _for_seller("미리보기를 만들지 못했어요. 잠시 뒤 다시 열어 주세요.",
                                                          f"미리보기를 만들지 못했어요 — {type(exc).__name__}: {str(exc)[:160]}")}), 200


@bp.post("/collect/<item_id>/image-translate/retry")
def collect_image_translate_retry(item_id):
    """「다시 번역」(Y11-C): `translate_plan(retry=True)`이 고른 장만 줄에 — 응답은 실제 접수·건너뜀(사유)·글자 없음 수. 차단기가 멈춰 있으면 공유 사용자만 재개."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if not item:
        return jsonify({"ok": False, "error": "상품을 찾지 못했어요."}), 404
    try:
        ex = json.loads(item.get("extra_json") or "{}") or {}
    except Exception:
        ex = {}
    from src.services import image_translate_auto as _ita
    from . import market_pick as _mp
    out = _ita.retry_item(str(item.get("seller_id") or _seller_id()), item_id, str(item.get("url") or ""), ex,
                          may_resume=_mp.session_is_shared())
    # Y11-C: 실제 접수 수만 말한다(예전 「26장을 다시 넣었어요」는 큐의 옛 실패 줄 수였다 — 실제 접수 4장)
    msg = f"{out['line']} · 오늘 텐센트 호출 {out['today']}/{out['cap']}장"
    try:
        from src.services import image_polish as _ip               # Y11-I: 다듬기(haiku) 하루 카운터
        msg += f" · 다듬기 {_ip.today_count()}/{_ip.daily_cap()}회"
    except Exception:                                            # noqa: BLE001
        pass
    if not out["accepted"] and not out.get("waiting"):
        msg = "다시 보낼 장이 없어요 — " + msg
    if out["paused"]:
        msg += f" · 번역 큐가 멈춰 있어요({out['pause_reason'][:80]}) — 관리자가 재개해야 돌아요"
    elif out["resumed"]:
        msg += " · 멈춰 있던 번역 큐를 다시 돌렸어요"
    return jsonify(dict(out, message=msg))


def _diag_owned(item_id):
    """Y11-K: 이 상품 버튼(OCR 다시 판정·번역 다듬기) — 과금 호출이라 공유 사용자(오너 서버 자격)만. `(item, 오류 응답)`."""
    if not _check_auth():
        return None, (jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401)
    item = _get_owned_item(item_id)
    if not item:
        return None, (jsonify({"ok": False, "error": "상품을 찾지 못했어요."}), 404)
    from . import market_pick as _mp
    if not _mp.session_is_shared():
        return None, (jsonify({"ok": False, "error": "이 버튼은 운영자 계정에서만 쓸 수 있어요."}), 403)
    return item, None


@bp.route("/collect/<item_id>/ocr-recheck", methods=["GET", "POST"])
def collect_ocr_recheck(item_id):
    """Y11-K(오너 2026-10-14): 「OCR 다시 판정(이 상품)」 — 「한자 0」으로 건너뛴 장을 4방식으로 다시 읽는다(장당 OCR 4회, 상한 20장).
    POST = 시작(상품을 먼저 찾고, 못 찾으면 시작 안 함) · GET = 결과줄. 데이터는 바꾸지 않는다(「다시 번역」이 새 규칙으로 접수)."""
    item, err = _diag_owned(item_id)
    if err:
        return err
    from src.services import ocr_compare_diag as D
    iid = str(item.get("id") or item_id)
    if request.method == "POST":
        r = D.start(iid)
        if not r.get("ok"):
            return jsonify({"ok": False, "error": r.get("why") or "시작하지 못했어요"}), 409
        return jsonify({"ok": True, "running": True, "line": "OCR 판정 중… (1~2분)"})
    res = D.last_item(iid)
    return jsonify({"ok": True, "running": bool(res.get("running")), "line": D.line(res), "detail": D.detail(res)})


@bp.route("/collect/<item_id>/image-polish", methods=["GET", "POST"])
def collect_image_polish(item_id):
    """Y11-K: 「번역 다듬기(이 상품)」 — 이미 번역된 장을 다듬는다(장마다 haiku 1회 + 사진 편집 1회). POST = 시작 · GET = 결과줄."""
    item, err = _diag_owned(item_id)
    if err:
        return err
    from src.services import image_polish as _ip
    iid = str(item.get("id") or item_id)
    if request.method == "POST":
        r = _ip.start_item(iid)
        if not r.get("ok"):
            return jsonify({"ok": False, "error": r.get("why") or "시작하지 못했어요"}), 409
        if not r.get("n"):                                       # Y12-A: 한 문장 · 사유는 접힘
            return jsonify({"ok": True, "running": False, "line": "다듬기 · 다듬을 번역본이 없어요", "detail": str(r.get("why") or "")})
        return jsonify({"ok": True, "running": True, "line": f"다듬기 중 · 0/{r['n']}장"})
    fresh = _get_owned_item(iid) or item
    try:
        ex = json.loads(fresh.get("extra_json") or "{}") or {}
    except Exception:
        ex = {}
    line = _ip.item_line(iid, ex)
    return jsonify({"ok": True, "running": line.startswith("다듬기 중"), "line": line, "detail": _ip.item_detail(iid, ex)})


@bp.get("/collect/<item_id>/detail-plan")
def collect_detail_plan(item_id):
    """Y11-L: 상세 사진 판정표 다시 읽기 — 상세 타일에서 사진 편집을 닫은 뒤 표를 새로 그린다(편집본·제외 해제 반영)."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if not item:
        return jsonify({"ok": False, "error": "상품을 찾지 못했어요."}), 404
    try:
        ex = json.loads(item.get("extra_json") or "{}") or {}
    except Exception:
        ex = {}
    from src.services import image_translate_store as _its
    return jsonify({"ok": True, "plan": _its.effective_plan(ex, kind="detail", item_id=str(item.get("id") or item_id))})


@bp.post("/collect/<item_id>/rep-image")
def collect_rep_image(item_id):
    """Y7: 「이 장을 대표로」 — 원본 주소로 적는다(`rep_image`). 원본 배열·번역본 idx·CDN 표는 건드리지 않는다."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if not item:
        return jsonify({"ok": False, "error": "상품을 찾지 못했어요."}), 404
    ex = json.loads(item.get("extra_json") or "{}") or {}
    originals = [u for u in (ex.get("images") or []) if u]
    try:
        idx = int((request.get_json(silent=True) or {}).get("idx"))
    except (TypeError, ValueError):
        idx = -1
    if not 0 <= idx < len(originals):
        return jsonify({"ok": False, "error": "그 장을 찾지 못했어요."}), 400
    if idx == 0:
        ex.pop("rep_image", None)
    else:
        ex["rep_image"] = originals[idx]
    from . import collect_history_store as _chs
    ok = bool(_chs.update(item_id, seller_ids=_seller_identities(), extra_json=json.dumps(ex, ensure_ascii=False)))
    if not ok:
        return jsonify({"ok": False, "error": "저장하지 못했어요."}), 502
    logger.info("[쿠팡 대표 사진] item=%s 대표 → %d번째", item_id, idx + 1)
    return jsonify(coupang_exposure_data(_get_owned_item(item_id) or item))


@bp.get("/admin/diag/stores")
def admin_diag_stores():
    """오너 11-25 ⑦ — **읽기 전용**: 스스 키마다 실제 스토어(채널)·상태별 상품 수·지정 상품번호가 어느 스토어에 있나. 관리자만.
    `?nos=13894618263,13894618371`. 쓰기·전송 0."""
    if not _is_admin_user():
        return jsonify({"ok": False, "error": "관리자만 볼 수 있어요."}), 403
    from src.services.admin_diag import store_audit, store_verdict
    nos = [n.strip() for n in str(request.args.get("nos") or "").split(",") if n.strip().isdigit()][:5]
    data = store_audit(nos)
    if not _wants_html():
        return jsonify({"ok": True, **data})
    return render_template("admin_diag.html", status_ko=_diag_status_ko(), mode="stores", d=data, verdict=store_verdict(data), nos=",".join(nos))


def _diag_status_ko() -> dict:
    from src.services.admin_diag import STATUS_KO
    return STATUS_KO


def _wants_html() -> bool:
    """오너 11-26 진단 3 — 관리자 진단은 폰 브라우저에선 사람이 읽는 표로, `?raw=1`·스크립트(Accept 없음)는 JSON 그대로."""
    if str(request.args.get("raw") or "") == "1":
        return False
    am = request.accept_mimetypes
    return bool(am) and am.accept_html and am.best_match(["text/html", "application/json"]) == "text/html"


@bp.route("/admin/taobao-reenrich", methods=["GET", "POST"])
def admin_taobao_reenrich():
    """오너 11-25 감독 2 — **보강이 한 번도 안 돈** 타오바오 공유 초안(사진 0 · `auto_enrich` 기록 없음 · 보강 시도 0)을 찾아
    자동 보강 줄에 세운다. 관리자만. GET·`dry_run`(기본) = 목록만 · POST `{"run": true}` = 줄에 세움(10분 틱이 3건씩 · 켜져 있을 때).
    마켓 전송 0 — 우리 수집 행만 채운다(오너 요청: 「그 23건 재보강」)."""
    if not _is_admin_user():
        return jsonify({"ok": False, "error": "관리자만 볼 수 있어요."}), 403
    from . import collect_history_store as _chs
    from src.collectors.share_text import is_taobao_family
    from src.services import taobao_auto as _ta
    days = max(1, min(int(request.args.get("days") or 90), 180))
    found = []
    # 오너 11-28 감독 6: 시험용 행(시험 계정 — cd7429ff id=123456789 등)은 목록·집계에서 뺀다(11-26엔 구분 표시로 보였다 · 행은 안 지움)
    from src.utils.test_accounts import is_test_account as _is_test0
    _all = [x for x in (_chs.list_items(days=days, lean=False) or []) if not _is_test0(x.get("seller_id"))]
    for it in _all:
        url = str(it.get("url") or "")
        if not is_taobao_family(url):
            continue
        try:
            ex = json.loads(it.get("extra_json") or "{}") or {}
        except Exception:
            continue
        if [u for u in (ex.get("images") or []) if u] or ex.get("auto_enrich") or int(ex.get("enrich_attempts") or 0):
            continue
        try:
            from src.collectors.share_text import extract_item_id as _xid
            _tid = str(ex.get("item_id_taobao") or ex.get("site_item_id") or _xid(url) or "")
        except Exception:                                    # noqa: BLE001
            _tid = str(ex.get("item_id_taobao") or ex.get("site_item_id") or "")
        found.append({"item_id": str(it.get("id")), "seller_id": str(it.get("seller_id") or ""), "url": url[:120],
                      "title": str(it.get("title") or "")[:60], "collected_at": str(it.get("collected_at") or ""),
                      "taobao_id": _tid})
    # 오너 11-26 진단 4: 같은 상품번호(중복)·시험 계정 행은 구분 — 다시 가져오기 대상에서 뺀다(목록엔 남긴다)
    from src.utils.test_accounts import is_test_account as _is_test
    from src.services import taobao_reenrich_batch as _tb
    seen_ids = {}
    for f in found:
        f["taobao_id"] = f.get("taobao_id") or ""
        f["test"] = bool(_is_test(f["seller_id"]))
        f["dup_of"] = seen_ids.get(f["taobao_id"], "") if f["taobao_id"] else ""
        if f["taobao_id"] and not f["dup_of"]:
            seen_ids[f["taobao_id"]] = f["item_id"]
        f["eligible"] = not f["test"] and not f["dup_of"]
    eligible = [f for f in found if f["eligible"]]
    est = _tb.estimate(len(eligible), _ta.effective_route() if _ta.enabled() else "")
    body = request.get_json(silent=True) or {}
    from src.services import durable_job as _DJ
    if str(request.args.get("progress") or "") == "1":
        return jsonify({"ok": True, **_DJ.status(_tb.KEY)})
    if request.method == "POST" and body.get("stop") is True:
        return jsonify({"ok": _tb.stop()})
    if request.method == "POST" and body.get("resume") is True:
        return jsonify(_DJ.resume(_tb.KEY, "taobao_reenrich"))
    if request.method == "POST" and body.get("now") is True:
        # 오너 탭(두 번 확인) — 화면이 본 건수와 서버가 지금 센 건수가 같아야 시작(그 사이 바뀌었으면 다시 보여 준다)
        if not _ta.enabled():
            return jsonify({"ok": False, "error": "서버 자동 수집이 꺼져 있어요 — 켜기는 env 변경(오너)."}), 400
        if int(body.get("confirm") or -1) != len(eligible):
            return jsonify({"ok": False, "error": f"건수가 바뀌었어요(지금 {len(eligible)}건) — 화면을 새로 고친 뒤 다시 눌러 주세요."}), 409
        out = _tb.start(eligible, by=str(session.get("email") or session.get("user_id") or ""), by_uid=str(session.get("user_id") or ""))
        return jsonify(out), (200 if out.get("ok") else 409)
    run = request.method == "POST" and body.get("run") is True
    queued = 0
    if run and _ta.enabled():
        for f in eligible:
            queued += int(_ta.enqueue(f["seller_id"], f["item_id"], why="reenrich"))
    data = {"enabled": _ta.enabled(), "route": _ta.effective_route(), "count": len(found), "eligible": len(eligible),
            "estimate": est, "queued": queued, "dry_run": not run, "rows": found[:100], "batch": _DJ.status(_tb.KEY),
            "note": ("" if _ta.enabled() else
                     "서버 자동 수집이 꺼져 있어요(TAOBAO_DETAIL_PROVIDER=onebound 또는 TAOBAO_MTOP_AUTO=1) — 켜기는 env 변경(오너)")}
    if request.method == "GET" and _wants_html():
        return render_template("admin_diag.html", status_ko=_diag_status_ko(), mode="reenrich", d=data,
                               verdict=f"다시 가져올 {len(eligible)}건 · 중복 {sum(1 for f in found if f['dup_of'])} · 시험 계정 {sum(1 for f in found if f['test'])}"
                                       + ("" if _ta.enabled() else " · 서버 자동 수집 꺼짐"))
    return jsonify({"ok": True, **data})


@bp.route("/admin/smartstore-relist", methods=["GET", "POST"])
def admin_smartstore_relist():
    """감독 12-09 아침 3 — 화면(GET)은 상태 칸을 **한 묶음으로** 읽는다.
    운영 실측(#1127 뒤): 2.0~3.0초 중 DB 1.5초 · 12~14번 — `screen_data` 밖에서 같은 칸을 2~3번씩 따로 읽었다(인증 필요 3 · 통관 보류 3 · 목록 2 · 뺀 줄 2).
    마지막 값을 보여 주는 식으로 바꾸지 않은 이유: 여기는 오너가 **누르는 화면**이라 묵은 숫자를 보이면 안 된다 — 읽는 횟수만 줄인다."""
    if request.method != "GET":
        return _admin_smartstore_relist()
    from src.db import image_translate_queue_pg as _stq
    keys: list = []
    try:
        from src.services import owner_today as _OT
        from src.seller_console import smartstore_routing as _R
        _store = str(request.values.get("store") or "chezgoga")
        if _store in _R.STORES and _is_admin_user():
            keys = _OT.state_keys(_store)
    except Exception as exc:                                       # noqa: BLE001 — 못 모으면 칸마다 한 번씩 읽는다(그래도 겹쳐 읽지는 않는다)
        logger.debug("[판매 재개] 상태 칸 이름 모으기 실패: %s", exc)
    with _stq.read_scope(prefetch=keys):
        return _admin_smartstore_relist()


def _admin_smartstore_relist():
    """오너 11-26 11:58 「셰고가 다시 켜라」 — 판매중지 전수 → 켤 것/뺄 것(사유) → 「N건 판매 재개」(오너 탭 · 두 번 확인).
    GET = 화면(`?raw=1` JSON · `?csv=1` 내려받기 · `?progress=1` 진행) · POST `{action: build|run|stop}`. 관리자만.
    목록 만들기는 읽기만(네이버 조회·사진 크기) · 실행은 `RUN_STORES`(셰고가)만 · 가격은 표시만."""
    if not _is_admin_user():
        return jsonify({"ok": False, "error": "관리자만 볼 수 있어요."}), 403
    from src.services import smartstore_relist as SR
    from src.seller_console import smartstore_routing as R
    store = str(request.values.get("store") or "chezgoga")
    if store not in R.STORES:
        return jsonify({"ok": False, "error": "그런 스토어가 없어요."}), 400
    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        act = str(body.get("action") or "")
        _uid = str(session.get("user_id") or "")
        if act == "build":
            # 오너 11-27 02:07 ②: 줄에 세우고 바로 시작 — 일꾼이 새로 떠도 10분 틱·부팅이 저장한 쪽부터 잇는다(처음부터 다시 안 함)
            out = SR.start_build(store, by_uid=_uid)
            return jsonify(out)
        if act in ("run", "probe"):
            # 오너 11-29 감독 2: 「probe」 = 권한 승인 뒤 1건만 시험(잠금이 풀리는 유일한 길 · 오너 탭)
            out = SR.start(store, int(body.get("confirm") or -1), by=str(session.get("email") or session.get("user_id") or ""), by_uid=_uid,
                           probe=(act == "probe"))
            return jsonify(out), (200 if out.get("ok") else 409)
        if act == "stop":
            return jsonify({"ok": SR.stop(store)})
        # 오너 11-30 감독 8: 판매중 상품 해외 출고지로 맞추기 · 되돌리기(목록 만들기는 읽기만 · 실행은 오너 탭 두 번)
        if act in ("ship_plan", "ship_probe", "ship_run", "ship_revert", "ship_stop"):
            from src.services import ss_ship_switch as SW
            if act == "ship_plan":
                out = SW.build_plan(store)
                return jsonify({k: v for k, v in out.items() if k not in ("targets", "keep")}), (200 if out.get("ok") else 409)
            if act == "ship_stop":
                return jsonify({"ok": SW.stop(store)})
            # 12-01 감독 1: 「1건만 보내 보기」(ship_probe) → 다시 읽어 6칸 대조 통과해야 「나머지」(ship_run)가 열린다
            out = SW.start(store, int(body.get("confirm") or -1), by=str(session.get("email") or session.get("user_id") or ""),
                           by_uid=_uid, revert=(act == "ship_revert"), probe=(act == "ship_probe"))
            return jsonify(out), (200 if out.get("ok") else 409)
        # 오너 12-01 감독 2: 카테고리 고칠 목록(읽기만) · 묶음 단위 보내기(1건 먼저 · 같은 사유 5건 멈춤) · 되돌리기 — 같은 대분류만
        if act in ("cat_plan", "cat_run", "cat_revert"):
            from src.services import ss_category_fix as CF
            if act == "cat_plan":
                out = CF.build_plan(store)
                return jsonify({k: v for k, v in out.items() if k in ("ok", "fix_n", "redo_n", "none_n", "scan_ok")}), 200
            out = CF.start(store, str(body.get("group") or ""), int(body.get("confirm") or -1),
                           by=str(session.get("email") or session.get("user_id") or ""), by_uid=_uid, revert=(act == "cat_revert"))
            return jsonify(out), (200 if out.get("ok") else 409)
        # 오너 12-02 감독 3: 다시 등록(지우지 않음) — 목록 만들기(읽기만) · 보내기(1건 먼저 · 5건 멈춤 · 옛 줄은 판매중지 + 대체됨)
        if act in ("rereg_plan", "rereg_go"):
            from src.services import ss_reregister as RR
            if act == "rereg_plan":
                out = RR.build_plan(store)
                return jsonify({k: v for k, v in out.items() if k in ("ok", "n", "candidates", "by_verdict", "error")}), 200
            out = RR.start(store, int(body.get("confirm") or -1), by=str(session.get("email") or session.get("user_id") or ""), by_uid=_uid)
            return jsonify(out), (200 if out.get("ok") else 409)
        # 오너 12-02 감독 2: 값 올려 켜기(마진만 걸린 줄 · 인상 ≤10% · 현재가 확인) — 가격+재개 한 묶음 · 1건 먼저 · 5건 멈춤 · 되돌리기
        if act in ("price_go", "price_revert"):
            from src.services import ss_price_relist as PR
            out = PR.start(store, int(body.get("confirm") or -1), by=str(session.get("email") or session.get("user_id") or ""),
                           by_uid=_uid, revert=(act == "price_revert"))
            return jsonify(out), (200 if out.get("ok") else 409)
        # 오너 12-03 오후 감독 4: 「오늘 누를 것」 한 번 누름 — 그 단계 일을 차례로(1건 먼저 → 다시 읽어 대조 → 나머지 · 멈추면 원문)
        if act in ("today_go", "today_stop"):
            from src.services import today_chain as TC
            if act == "today_stop":
                return jsonify(TC.stop(store))
            out = TC.start(store, str(body.get("key") or ""), int(body.get("confirm") or -1),
                           by=str(session.get("email") or session.get("user_id") or ""), by_uid=_uid)
            return jsonify(out), (200 if out.get("ok") else 409)
        # 오너 12-02 오후 감독 1·2: 판매중 마진 전수(읽기만) · 판매중 값 맞추기 · 품절 처리(재고 0) · 자리 비우기(판매중지) — 1건 먼저 · 되돌리기
        if act in ("sale_plan", "sale_go", "sale_revert"):
            from src.services import ss_sale_margin as SM
            if act == "sale_plan":
                out = SM.build_plan(store)
                return jsonify({k: v for k, v in out.items() if k != "rows"}), (200 if out.get("ok") else 409)
            out = SM.start(store, str(body.get("mode") or ""), int(body.get("confirm") or -1),
                           by=str(session.get("email") or session.get("user_id") or ""), by_uid=_uid, revert=(act == "sale_revert"))
            return jsonify(out), (200 if out.get("ok") else 409)
        # 오너 12-02 오후 감독 4: 대표 사진 직접 바꾸기(원본 그대로 네이버 이미지 서버 → 대표 사진 주소만) · 되돌리기
        if act in ("rep_go", "rep_revert"):
            from src.services import ss_rep_photo as RP
            out = RP.start(store, int(body.get("confirm") or -1), by=str(session.get("email") or session.get("user_id") or ""),
                           by_uid=_uid, revert=(act == "rep_revert"))
            return jsonify(out), (200 if out.get("ok") else 409)
        # 오너 11-27 11:51 ③①: 뺄 줄 골라 켤 목록으로(오너 확인) · 되돌리기 · 줄 하나 원가 넣기 — 목록만 고친다(마켓 전송 0)
        if act == "pick":
            out = SR.owner_pick(store, body.get("channel_nos") or [], by=str(session.get("email") or session.get("user_id") or ""))
            return jsonify(out), (200 if out.get("ok") else 409)
        if act == "unpick":
            out = SR.owner_unpick(store, body.get("channel_nos") or [])
            return jsonify(out), (200 if out.get("ok") else 409)
        # 오너 12-04 오후 감독 2: 목록에서 한 줄 빼기(사유: 품절 의심 · 원가 의심 · 그냥) · 되돌리기 — 켤 목록 · 값 올려 켜기 · 다시 등록
        if act in ("drop", "undrop"):
            lst, nos = str(body.get("list") or "relist"), body.get("channel_nos") or []
            by_ = str(session.get("email") or session.get("user_id") or "")
            if lst == "relist":
                out = SR.owner_drop(store, nos, str(body.get("why") or ""), by_) if act == "drop" else SR.owner_undrop(store, nos)
            elif lst == "price":
                from src.services import row_drop as _RD
                sc = _RD.scope("price", store)
                out = _RD.drop(sc, nos, str(body.get("why") or ""), by_) if act == "drop" else _RD.undrop(sc, nos)
            elif lst == "rereg":
                from src.services import ss_reregister as _RR
                out = _RR.drop(store, nos, str(body.get("why") or ""), by_) if act == "drop" else _RR.undrop(store, nos)
            else:
                out = {"ok": False, "error": "목록 이름이 틀렸어요."}
            return jsonify(out), (200 if out.get("ok") else 409)
        if act == "cost":
            out = SR.set_cost(store, str(body.get("channel_no") or ""), body.get("cost"), str(body.get("currency") or ""),
                              str(body.get("url") or ""))
            return jsonify(out), (200 if out.get("ok") else 400)
        if act in ("resume_build", "resume_run"):
            from src.services import durable_job as _DJ
            return jsonify(_DJ.resume((SR._BUILD_KEY if act == "resume_build" else SR._RUN_KEY).format(store),
                                      "relist_build" if act == "resume_build" else "relist_run"))
        return jsonify({"ok": False, "error": "알 수 없는 요청이에요."}), 400
    if str(request.args.get("progress") or "") == "1":
        from src.services import durable_job as _DJ
        from src.services import ss_ship_switch as _SW
        _sr = {k: v for k, v in _SW.run_state(store).items() if k not in ("targets", "prev_done")}
        return jsonify({"ok": True, **_DJ.status(SR._RUN_KEY.format(store)), "build": SR.build_state(store), "ship_run": _sr})
    p = SR.plan(store)
    if str(request.args.get("csv") or "") == "1":
        return Response(SR.csv_text(p), mimetype="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f"attachment; filename=relist_{store}_{str(p.get('at') or '')[:10]}.csv"})
    # 오너 12-03 감독 5: 맨 위 「오늘 누를 것」 — 화면 재료와 같은 것을 진단(`sstoday`)도 쓴다(읽기만 · 한 곳)
    from src.services import owner_today as _OT
    data = _OT.screen_data(store, p)
    if not _wants_html():
        return jsonify({"ok": True, **data, "rows": (p.get("rows") or [])[:2000]})
    rows = p.get("rows") or []
    _why = str(request.args.get("why") or "")
    _skips = [x for x in rows if x.get("action") != "on" and (not _why or _why in (x.get("exclude") or []))]
    return render_template("admin_relist.html", d=data, stores=[(s, R.store_label(s)) for s in R.STORES], reason_ko=SR.REASON_KO,
                           locked=SR.LOCKED, why=_why, skip_total=len(_skips),
                           on_rows=[x for x in rows if x.get("action") == "on"][:40],
                           skip_rows=_skips[:60],
                           drops={k: __import__("src.services.row_drop", fromlist=["listing"]).listing(f"{k}:{store}") for k in ("relist", "rereg")},
                           customs_hold=_customs_hold(store))


def _customs_hold(store: str) -> dict:
    """감독 12-04 밤 6: 관부가세 칸 거부로 멈춘 동안 세 버튼 위 한 줄(수리 판이 올라가면 저절로 사라짐). 읽기 실패면 안 띄움."""
    try:
        from src.services import ss_ship_switch as _SW
        return _SW.customs_hold(store)
    except Exception as exc:                                     # noqa: BLE001
        logger.warning("[판매 재개] 관부가세 멈춤 판정 실패: %s", exc)
        return {"hold": False}


@bp.app_template_filter("kst_in_text")
def _kst_in_text(value):
    """판매 재개 내역은 과거에 시각을 문장 안에 넣어 저장하기도 했다."""
    import re
    return re.sub(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}) UTC", lambda m: _kst_full(m[1]),
                  str(value or ""))


@bp.app_template_filter("cp_profit")
def _cp_profit(row):
    """손익분기 판매가에는 배송 등 고정 비용이 이미 포함된다. 표시용 추정치만 계산."""
    from decimal import Decimal, InvalidOperation
    from src.price import commission_pct
    fee, _ = commission_pct("coupang")
    try:
        base = Decimal(str(row.get("be")))
        if base.is_finite() and base > 0 and fee is not None and 0 <= fee < 100:
            def amount(key):
                return round((Decimal(str(row[key])) - base) * (1 - fee / 100))
            return f"{amount('sale'):,}원 → {amount('fit'):,}원"
    except (InvalidOperation, ValueError, OverflowError, KeyError):
        pass
    return "계산 자료 부족"


@bp.route("/admin/coupang-sale", methods=["GET", "POST"])
def admin_coupang_sale():
    """오너 12-03 감독 4 — 쿠팡 두 계정 판매중 값 맞추기(스마트스토어와 같은 틀 · 1건 먼저 · 5건 멈춤 · 되돌리기 · 오너 탭 두 번). 관리자만.
    목록은 오라클 원가 판정이 큐로 넘긴다(읽기만). GET `?raw=1` JSON · POST `{action: cp_go|cp_revert|cp_stop, acc, confirm}`."""
    if not _is_admin_user():
        return jsonify({"ok": False, "error": "관리자만 볼 수 있어요."}), 403
    from src.services import cp_sale_fix as CP
    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        act, acc = str(body.get("action") or ""), str(body.get("acc") or "")
        if act == "cp_stop":
            from src.services import durable_job as _DJ
            rec = _DJ.get(CP.RUN_KEY.format(acc))
            if rec.get("state") == "running":
                rec["stop"] = True
                _DJ.save(CP.RUN_KEY.format(acc), rec)
            return jsonify({"ok": True})
        # 오너 12-04 오후 감독 2: 목록에서 한 줄 빼기(사유) · 되돌리기 — 목록만(전송 0) · 다음 목록·자동에도 빠진 채
        if act == "cp_drop":
            out = CP.drop(acc, body.get("vids") or [], str(body.get("why") or ""), by=str(session.get("email") or session.get("user_id") or ""))
            return jsonify(out), (200 if out.get("ok") else 400)
        if act == "cp_undrop":
            out = CP.undrop(acc, body.get("vids") or [])
            return jsonify(out), (200 if out.get("ok") else 400)
        if act in ("cp_go", "cp_revert"):
            out = CP.start(acc, int(body.get("confirm") or -1), by=str(session.get("email") or session.get("user_id") or ""),
                           by_uid=str(session.get("user_id") or ""), revert=(act == "cp_revert"), band=str(body.get("band") or ""))
            return jsonify(out), (200 if out.get("ok") else 409)
        return jsonify({"ok": False, "error": "알 수 없는 요청이에요."}), 400
    data = {"accs": [CP.view(a) for a in CP.ACCOUNTS]}
    if not _wants_html():
        return jsonify({"ok": True, **data})
    return render_template("admin_coupang_sale.html", d=data)


@bp.get("/admin/diag/restarts")
def admin_diag_restarts():
    """오너 11-27 02:07 ② — **읽기 전용**: 일꾼이 왜 새로 떴나(`rss:restart` 최근 60줄 원문). exit = 우리 메모리 상한이 내림(사유·MB·상한) ·
    boot = 새 일꾼(직전 exit과 짝 → 걸린 초 / 짝 없으면 「배포·Render 재시작·강제 종료」) · quiet = 요청이 오래 안 끝남. 관리자만."""
    if not _is_admin_user():
        return jsonify({"ok": False, "error": "관리자만 볼 수 있어요."}), 403
    from src.utils import restart_log as _rl
    from datetime import timedelta as _td
    rows = list(reversed(_rl.rows() or []))
    for r in rows:
        try:
            r["at_kst"] = (datetime.fromisoformat(str(r.get("at"))) + _td(hours=9)).strftime("%m-%d %H:%M:%S")
        except Exception:                                        # noqa: BLE001
            r["at_kst"] = str(r.get("at") or "")
    boots = [r for r in rows if r.get("kind") == "boot"]
    verdict = ("최근 새 일꾼: " + (boots[0]["at_kst"] + " — " + str(boots[0].get("reason") or "")) if boots else "기록된 재시작 없음")
    if not _wants_html():
        return jsonify({"ok": True, "rows": rows, "verdict": verdict})
    return render_template("admin_diag.html", status_ko=_diag_status_ko(), mode="restarts", d={"rows": rows}, verdict=verdict)


@bp.get("/admin/diag/sources")
def admin_diag_sources():
    """오너 11-26 저녁 ② — **읽기 전용**: 최근 N일(기본 90) 수집 행을 소싱처별로 「쓸 만한 사진 비율 · 옵션 있는데 SKU 0 ·
    주소 짧은 링크」. `?days=90&measure=5`(소싱처마다 첫 사진 n장 실제로 재기 · 최대 10). 관리자만. 쓰기 0 · 마켓 호출 0."""
    if not _is_admin_user():
        return jsonify({"ok": False, "error": "관리자만 볼 수 있어요."}), 403
    from .collect_history_store import list_items as _li
    from src.services import source_audit as _sa
    days = max(1, min(365, request.args.get("days", 90, type=int) or 90))
    measure = max(0, min(10, request.args.get("measure", 0, type=int) or 0))
    rows = _li(days=days, extra_keys=_sa.KEYS) or []
    data = {"days": days, "measure": measure, **_sa.audit(rows, measure=measure)}
    verdict = _sa.verdict(data)
    if not _wants_html():
        return jsonify({"ok": True, **data, "verdict": verdict})
    return render_template("admin_diag.html", status_ko=_diag_status_ko(), mode="sources", d=data, verdict=verdict)


@bp.get("/admin/diag/prevalidate/<item_id>")
def admin_diag_prevalidate(item_id):
    """오너 11-26 오후 ② — **읽기 전용** 사전검증: 등록과 같은 몸통·같은 사전검증(실제 마켓 API 조회까지)을 돌리되 행에 쓰지 않는다.
    `?markets=coupang:gogane,coupang:woojoo`(기본 쿠팡 두 계정). 관리자만. 전송 0 · 저장 0(리드타임·리스크 자동 적용·대표 교체·일회성 줄 건너뜀)."""
    if not _is_admin_user():
        return jsonify({"ok": False, "error": "관리자만 볼 수 있어요."}), 403
    from flask import g as _g
    from .product_builder import build_product
    from .upload_dispatcher import UploadDispatcher
    item = _get_owned_item(str(item_id))
    if not item:
        return jsonify({"ok": False, "error": "그 상품을 못 찾았어요(내 상품만)."}), 404
    markets = [m.strip() for m in str(request.args.get("markets") or "coupang:gogane,coupang:woojoo").split(",") if m.strip()][:6]
    data, verdict = diag_prevalidate_data(item, markets)
    if not _wants_html():
        return jsonify({"ok": True, **data, "verdict": verdict})
    return render_template("admin_diag.html", status_ko=_diag_status_ko(), mode="prevalidate", d=data, verdict=verdict)


def diag_prevalidate_data(item: dict, markets: list) -> tuple:
    """읽기 전용 사전검증(등록과 같은 몸통 · 같은 판정 · 저장 0) — 관리자 화면과 운영 진단 스냅숏(`diag_export`)이 같이 쓴다.
    요청 문맥 안에서 불러야 한다(드라이 표시 `g.kgp_pv_dry`). `(data, verdict)`."""
    from flask import g as _g
    from .product_builder import build_product
    from .upload_dispatcher import UploadDispatcher
    item_id = str(item.get("id") or "")
    import time as _time
    _g.kgp_pv_dry = True
    t0 = _time.time()
    try:
        pd = build_product(item, seller_id=str(item.get("seller_id") or _seller_id()))
        pd, _rc = _pv_prepare({"item_id": str(item_id)}, pd)
        res = UploadDispatcher().prevalidate(pd, markets)
    finally:
        _g.kgp_pv_dry = False
    rows = []
    for r in getattr(res, "results", None) or (res if isinstance(res, list) else []):
        rows.append({"market": getattr(r, "market", ""), "ok": bool(getattr(r, "ok", False)), "hold": bool(getattr(r, "hold", False)),
                     "code": str(getattr(r, "error_code", "") or ""), "message": str(getattr(r, "message", "") or ""),
                     "hint": str(getattr(r, "hint", "") or ""), "fixes": list(getattr(r, "fixes", None) or [])[:8],
                     "details": [str(x)[:300] for x in (getattr(r, "details", None) or [])][:12],
                     "reach": getattr(r, "reach_ok", None)})
    data = {"item_id": str(item_id), "title": str(item.get("title") or ""), "url": str(item.get("url") or ""), "markets": markets,
            "secs": round(_time.time() - t0, 1), "rows": rows,
            "skus": len(pd.get("skus") or []), "options": [o.get("name") for o in (pd.get("options") or []) if isinstance(o, dict)],
            "images": len(pd.get("images") or [])}
    passed = sum(1 for r in rows if r["ok"] and not r["hold"])
    verdict = f"통과 {passed}/{len(rows)}" + "".join(f" · {r['market']} 보류: {r['code'] or r['message'][:40]}" for r in rows if not (r["ok"] and not r["hold"]))
    return data, verdict


@bp.get("/admin/diag/item/<market_no>")
def admin_diag_item(market_no):
    """오너 11-25 ② — **읽기 전용**: 마켓 상품번호로 수집 행 → url·raw_url·수집 경로·images[] 원문과 실제 픽셀 크기. 관리자만."""
    if not _is_admin_user():
        return jsonify({"ok": False, "error": "관리자만 볼 수 있어요."}), 403
    from src.services.admin_diag import item_audit, item_verdict
    data = item_audit(str(market_no)[:20])
    if not _wants_html():
        return jsonify({"ok": True, **data})
    return render_template("admin_diag.html", status_ko=_diag_status_ko(), mode="item", d=data, verdict=item_verdict(data))


@bp.get("/collect/<item_id>/rep-candidates")
def collect_rep_candidates(item_id):
    """오너 11-23 23:58 ④ — 쿠팡 대표 500px 보류를 그 자리에서: 갤러리 장마다 크기(머리만 읽음) + 가장 알맞은 장 하나.
    한 번에 다 못 재면(시간 예산 6초) `pending` 수를 돌려준다 — 화면이 다시 묻는다(잰 장은 프로세스 캐시). 바꾸는 건 유저(자동 변경 0)."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if not item:
        return jsonify({"ok": False, "error": "상품을 찾지 못했어요."}), 404
    import time as _time
    from src.services import coupang_image_check as _cic
    ex = json.loads(item.get("extra_json") or "{}") or {}
    originals = [u for u in (ex.get("images") or []) if u][:12]
    rep_idx = originals.index(ex["rep_image"]) if ex.get("rep_image") in originals else 0
    t0, out, pending = _time.time(), [], 0
    for i, u in enumerate(originals):
        if _time.time() - t0 > 6.0:
            pending += 1
            out.append({"idx": i, "url": u, "is_rep": i == rep_idx, "pending": True})
            continue
        sz = _cic.size_of(u)
        out.append({"idx": i, "url": u, "is_rep": i == rep_idx, **sz})
    best = _cic.best_rep([c for c in out if c.get("w")])
    return jsonify({"ok": True, "candidates": out, "best": best, "pending": pending, "min_side": _cic.MIN_LONG_SIDE})


@bp.get("/m/item/<item_id>/product")
def mobile_item_product(item_id):
    """오너 11-23 23:58 ①②: 폰 카드가 들고 있는 등록 몸통을 저장본으로 다시 받는다 — 수락·편집·대표 바꾸기 뒤 화면이 낡은 값을
    등록에 싣지 않게(등록은 화면 몸통을 「편집값」으로 얹는다). 카드 렌더와 같은 빌더."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if not item:
        return jsonify({"ok": False, "error": "상품을 찾지 못했어요."}), 404
    from .product_builder import build_product as _bp
    return jsonify({"ok": True, "product": _bp(item, seller_id=_seller_id())})


@bp.post("/collect/<item_id>/source-url")
def collect_source_url(item_id):
    """오너 11-23 23:58 ⑤ 「원본 주소 넣기」 — 쿠팡 상품코드(SKU)를 못 만든 항목에 원본 상품 주소를 적는다(행 주소는 그대로).
    등록과 같은 규칙(`vendor_sku`)으로 상품번호가 나오는 주소만 받는다 — 못 뽑으면 사람 말로 돌려준다."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if not item:
        return jsonify({"ok": False, "error": "상품을 찾지 못했어요."}), 404
    url = str((request.get_json(silent=True) or {}).get("url") or "").strip()
    from src.collectors.share_text import parse_share_text
    url = parse_share_text(url).get("url", "") or url             # 공유 글을 통째로 붙여 넣어도 링크만
    if not url.startswith(("http://", "https://")):
        return jsonify({"ok": False, "error": "주소가 아니에요 — 상품 상세 페이지 주소(https://…)를 넣어 주세요."}), 400
    from src.collectors.product_key import vendor_sku
    sku = vendor_sku(url)
    if not sku:
        return jsonify({"ok": False, "error": "이 주소에서 상품번호를 못 찾았어요 — 공유용 짧은 링크 말고 상품 상세 페이지 주소를 넣어 주세요."}), 400
    ex = json.loads(item.get("extra_json") or "{}") or {}
    ex["source_url_manual"] = url
    ex.pop("pv_ready", None)
    from . import collect_history_store as _chs
    ok = bool(_chs.update(item_id, seller_ids=_seller_identities(), extra_json=json.dumps(ex, ensure_ascii=False)))
    if not ok:
        return jsonify({"ok": False, "error": "저장하지 못했어요 — 다시 눌러 주세요."}), 502
    logger.info("[원본 주소] item=%s 넣음 sku=%s", item_id[:8], sku)
    return jsonify({"ok": True, "url": url, "sku": sku})


@bp.post("/collect/<item_id>/left-markets")
def collect_left_markets(item_id):
    """오너 11-25 15:56 ③ — 반쪽 등록: 고른 마켓 중 이번에 안 올라간 곳을 「남음」으로 적는다(`{markets: [...]}` · 빈 목록 = 지움).
    목록 칩 「쿠팡 남음」·필터 「남은 마켓」·카드 「이어서 올리기」의 재료. 등록하면 저절로 빠진다(`_persist_upload_status`)."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if not item:
        return jsonify({"ok": False, "error": "상품을 찾지 못했어요."}), 404
    body = request.get_json(silent=True) or {}
    ms = [str(m)[:40] for m in (body.get("markets") or []) if str(m).strip()][:12]
    from . import collect_history_store as _chs

    def _put(ex, _ms=ms):
        if _ms:
            ex["left_markets"] = _ms
        else:
            ex.pop("left_markets", None)
        return ex
    if not _chs.merge_extra(str(item_id), _put, seller_ids=_seller_identities()):
        return jsonify({"ok": False, "error": "저장하지 못했어요."}), 502
    from .listing_status import left_label
    return jsonify({"ok": True, "left": ms, "label": left_label(ms)})


def _stop_target(record):
    return [str(record.get(k) or "") for k in ("account", "product_id", "channel_product_no")]


@bp.post("/collect/<item_id>/take-down")
def collect_take_down(item_id):
    """오너 11-25 ①c 「이 마켓에서 내리기」 — 이미 나간 마켓을 판매중지(오너가 누르고 확인 한 번 뒤에만). `{market, confirm: true}`.
    결과는 마켓에서 **다시 읽어** 확인한 것만 「내렸어요」. 기록(`takedowns`)을 남긴다. 지우지 않는다."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if not item:
        return jsonify({"ok": False, "error": "상품을 찾지 못했어요."}), 404
    body = request.get_json(silent=True) or {}
    if body.get("confirm") is not True:
        return jsonify({"ok": False, "error": "확인이 필요해요."}), 400
    market = str(body.get("market") or "")
    ex = json.loads(item.get("extra_json") or "{}") or {}
    recs = [u for u in (ex.get("uploaded") or []) if isinstance(u, dict) and u.get("market") == market]
    if not recs:
        return jsonify({"ok": False, "error": "이 마켓에 등록한 기록이 없어요."}), 404
    if "target" in body and body["target"] != _stop_target(recs[-1]):
        return jsonify({"ok": False, "error": "등록 정보가 달라졌어요. 새로고침 후 다시 확인해 주세요."}), 409
    from src.services.market_takedown import take_down
    out = take_down(recs[-1])
    from . import collect_history_store as _chs
    ex.setdefault("takedowns", []).append({"market": market, "at": datetime.now(timezone.utc).isoformat(),
                                           "by": str(session.get("email") or _seller_id()), "ok": bool(out.get("ok")),
                                           "error": str(out.get("error") or "")[:200]})
    _chs.update(item_id, seller_ids=_seller_identities(), extra_json=json.dumps(ex, ensure_ascii=False))
    return jsonify(out), (200 if out.get("ok") else 502)


@bp.post("/collect/<item_id>/image-exclude")
def collect_image_exclude(item_id):
    """오너 11-25 ①d 「이 사진 빼기」 — 그 장을 **등록에서만** 뺀다(원본 주소 `images_excluded`에 적음 · 원본 배열·번역본 불변).
    `{idx, on}` — on=false면 「다시 넣기」. 마지막 한 장은 뺄 수 없다(사진 0장 상품이 된다). 대표 장을 빼면 대표 지정도 푼다."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if not item:
        return jsonify({"ok": False, "error": "상품을 찾지 못했어요."}), 404
    ex = json.loads(item.get("extra_json") or "{}") or {}
    originals = [u for u in (ex.get("images") or []) if u]
    body = request.get_json(silent=True) or {}
    try:
        idx = int(body.get("idx"))
    except (TypeError, ValueError):
        idx = -1
    if not 0 <= idx < len(originals):
        return jsonify({"ok": False, "error": "그 장을 찾지 못했어요."}), 400
    url = originals[idx]
    cur = [u for u in (ex.get("images_excluded") or []) if u in originals]
    if body.get("on", True):
        if url not in cur:
            if len([u for u in originals if u not in cur]) <= 1:
                return jsonify({"ok": False, "error": "마지막 한 장은 뺄 수 없어요 — 다른 사진을 먼저 넣어 주세요."}), 400
            cur.append(url)
        if ex.get("rep_image") == url:
            ex.pop("rep_image", None)
    else:
        cur = [u for u in cur if u != url]
    ex["images_excluded"] = cur
    ex.pop("pv_ready", None)
    from . import collect_history_store as _chs
    if not _chs.update(item_id, seller_ids=_seller_identities(), extra_json=json.dumps(ex, ensure_ascii=False)):
        return jsonify({"ok": False, "error": "저장하지 못했어요."}), 502
    logger.info("[사진 빼기] item=%s %d번 %s (뺀 장 %d)", item_id[:8], idx + 1, "뺌" if body.get("on", True) else "다시 넣음", len(cur))
    return jsonify(coupang_exposure_data(_get_owned_item(item_id) or item))


@bp.post("/collect/<item_id>/rep-image-override")
def collect_rep_image_override(item_id):
    """Y7: 대표 사진 보류(500px 미만·텍스트 있음)를 **그래도 등록**으로 푼다 — 그 장에만(대표를 바꾸면 다시 잰다)."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if not item:
        return jsonify({"ok": False, "error": "상품을 찾지 못했어요."}), 404
    d = coupang_exposure_data(item)
    if not d.get("rep"):
        return jsonify({"ok": False, "error": "대표 사진이 없어요."}), 400
    ex = json.loads(item.get("extra_json") or "{}") or {}
    rec = {"url": d["rep"], "at": datetime.now(timezone.utc).isoformat(), "by": str(session.get("email") or _seller_id()),
           "line": (d.get("hold") or {}).get("line", "")}
    ex["rep_image_override"] = rec
    from . import collect_history_store as _chs
    ok = bool(_chs.update(item_id, seller_ids=_seller_identities(), extra_json=json.dumps(ex, ensure_ascii=False)))
    logger.warning("[쿠팡 대표 사진] 그래도 등록 — item=%s by=%s · %s", item_id, rec["by"], rec["line"])
    return jsonify({"ok": ok, "override": rec, "error": "" if ok else "저장하지 못했어요."}), (200 if ok else 502)


@bp.get("/collect/<item_id>/auto-enrich")
def collect_auto_enrich_state(item_id):
    """Z3-P: 담았어요 카드가 뒤에서 도는 서버 자동 수집 결과를 확인 — `{state: running|done|manual|off, kind, line}`."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if not item:
        return jsonify({"ok": False, "error": "상품을 찾지 못했어요."}), 404
    try:
        ex = json.loads(item.get("extra_json") or "{}") or {}
    except Exception:
        ex = {}
    info = _m5_auto(ex, item_id, str(item.get("url") or "")) or {"state": "off", "line": ""}
    if info.get("state") == "done":                     # Y8: 담았어요 카드엔 플러그 짧은 줄도(M5는 자기 줄이 따로 있다)
        try:
            from src.collectors.voltage_plug import plug_notice_needed as _pnn
            from .notice_texts import PLUG_CN_SHORT as _pcs
            if _pnn(ex.get("skus")):
                info = dict(info, line=info["line"] + f" · {_pcs}", plug_note=_pcs)
        except Exception:
            pass
    return jsonify({"ok": True, **info})


@bp.post("/collect/<item_id>/ship-route")
def collect_ship_route(item_id):
    """Z5 후속: 이 상품의 중국발 발주 경로(direct=중국 현지 직접 발송 · forwarder=배대지 경유 · 빈 값=계정 설정)."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if not item:
        return jsonify({"ok": False, "error": "상품을 찾지 못했어요."}), 404
    from .shipping_ratio import ROUTES
    route = str((request.get_json(force=True, silent=True) or {}).get("route") or "")
    if route and route not in ROUTES:
        return jsonify({"ok": False, "error": "발주 경로는 「중국 현지 직접 발송」 또는 「배대지 경유」"}), 400
    try:
        ex = json.loads(item.get("extra_json") or "{}") or {}
    except Exception:
        ex = {}
    if route:
        ex["ship_route"] = route
    else:
        ex.pop("ship_route", None)
    from . import collect_history_store as _chs
    ok = bool(_chs.update(item_id, seller_ids=_seller_identities(), extra_json=json.dumps(ex, ensure_ascii=False)))
    return jsonify({"ok": ok, "route": route}), (200 if ok else 502)


def _save_extra_field(item_id: str, key: str, value) -> bool:
    item = _get_owned_item(item_id)
    if not item:
        return False
    try:
        ex = json.loads(item.get("extra_json") or "{}") or {}
    except Exception:
        ex = {}
    if value in (None, {}, ""):
        ex.pop(key, None)
    else:
        ex[key] = value
    from . import collect_history_store as _chs
    return bool(_chs.update(item_id, seller_ids=_seller_identities(), extra_json=json.dumps(ex, ensure_ascii=False)))


@bp.post("/collect/<item_id>/ship-mode")
def collect_ship_mode(item_id):
    """Z6: 이 상품의 배송 방식(해운 sea · 항공 air). 빈 값 = 셀러 설정의 기본 모드."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    from .shipping_engine import MODES
    mode = str((request.get_json(force=True, silent=True) or {}).get("mode") or "")
    if mode and mode not in MODES:
        return jsonify({"ok": False, "error": "배송 방식은 해운 또는 항공이에요."}), 400
    if not _get_owned_item(item_id):
        return jsonify({"ok": False, "error": "상품을 찾지 못했어요."}), 404
    ok = _save_extra_field(item_id, "ship_mode", mode)
    return jsonify({"ok": ok, "mode": mode}), (200 if ok else 502)


@bp.post("/collect/<item_id>/ship-input")
def collect_ship_input(item_id):
    """Z6: 무게(kg)·가로·세로·높이(cm) 직접 입력 — 퍼센티 계산기와 같은 네 칸. 빈 칸은 읽은 값을 쓴다."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    data = request.get_json(force=True, silent=True) or {}
    out = {}
    for k in ("weight_kg", "l", "w", "h"):
        raw = str(data.get(k) if data.get(k) is not None else "").strip()
        if not raw:
            continue
        try:
            v = float(raw)
        except ValueError:
            return jsonify({"ok": False, "error": f"숫자로 넣어 주세요({k})."}), 400
        if not (0 < v < 10000):
            return jsonify({"ok": False, "error": f"0보다 크고 10000보다 작은 값으로 넣어 주세요({k})."}), 400
        out[k] = v
    if not _get_owned_item(item_id):
        return jsonify({"ok": False, "error": "상품을 찾지 못했어요."}), 404
    ok = _save_extra_field(item_id, "ship_input", out)
    return jsonify({"ok": ok, "input": out}), (200 if ok else 502)


@bp.route("/collect/<item_id>/naver-category", methods=["GET", "POST"])
def collect_naver_category(item_id: str):
    """Y7-B(오너 2026-10-08): 「카테고리 지정 →」 — 네이버 **리프** 카테고리를 찾아 이 상품에 저장한다.

    목록은 네이버 `GET /v1/categories`(하루 1회 캐시) 그대로. 리프(`last=true`)만 고를 수 있다 — 상위 카테고리는
    네이버가 `leafCategoryId NotValid`로 거부하고, 등록 뒤엔 카테고리를 바꿀 수 없다.
    """
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.full_path))
    item = _get_owned_item(item_id)
    if not item:
        abort(404)
    from src.uploaders import naver_categories as NC
    ex = json.loads(item.get("extra_json") or "{}") or {}
    msg, err = "", ""
    title = str(ex.get("title_ko") or item.get("title") or "")
    if request.method == "POST":
        _body = request.get_json(silent=True) or {}
        cid = str(_body.get("category_id") or request.form.get("category_id") or "").strip()
        state = NC.leaf_state(cid)
        if state != "leaf":
            err = {"not_leaf": f"{cid}는 상위 카테고리예요 — 맨 아래 분류를 골라 주세요.",
                   "unknown_id": f"{cid}는 네이버 목록에 없어요.",
                   "unknown": "네이버 카테고리 목록을 받지 못했어요 — 스마트스토어 키 연결을 확인한 뒤 다시 해 주세요."}.get(state, "확인하지 못했어요.")
        else:
            ex["naver_category_id"] = cid
            ex["naver_category_name"] = NC.name_of(cid)
            from . import collect_history_store as _chs
            ok = bool(_chs.update(item_id, seller_ids=_seller_identities(), extra_json=json.dumps(ex, ensure_ascii=False)))
            msg = f"저장했어요 — {ex['naver_category_name']}" if ok else ""
            err = "" if ok else "저장하지 못했어요."
            if ok:
                # Y7-C: 오너가 고른 리프를 상품명 낱말에 기억 — 같은 류 다음 상품은 자동(공유 마켓 사용자는 한 벌).
                NC.learn("shared" if _shared_markets() else "s:" + _seller_id(), title, cid)
        if request.is_json:
            return jsonify({"ok": not err, "error": err, "id": cid if not err else "",
                            "name": ex.get("naver_category_name", "") if not err else ""}), (200 if not err else 400)
    q = str(request.args.get("q") or "").strip()
    tree = NC.tree()
    cur = str(ex.get("naver_category_id") or "")
    # Y7-C: 지정이 없을 때 보일 「자동으로 정한 것」은 등록과 같은 판정(내가 고른 기록 → 사전 → 쿠팡 예측 다리)
    try:
        _d = NC.describe({"title_ko": title, "title": title, "item_id": item_id,
                          "description_ko": str(ex.get("description_ko") or "")}) if not cur else {}
    except Exception as exc:                                    # noqa: BLE001 — 고르는 화면은 그대로 연다
        logger.warning("[네이버 카테고리] 지정 화면 자동 추천 실패: %s", exc)
        _d = {}
    return render_template(
        "naver_category_pick.html", item_id=item_id, title=title, q=q, results=NC.search(q) if q else [],
        tree_ok=bool(tree and tree.get("leaves")), cur=cur, cur_name=NC.name_of(cur) if cur else "",
        auto=_d.get("id", ""), auto_name=_d.get("name", ""), auto_label=_d.get("label", ""),
        candidates=_d.get("candidates") or [], coupang=_d.get("coupang", ""), msg=msg, err=err,
        words=[w for w in re.split(r"[\s,·/]+", title) if len(w) >= 2][:8])


@bp.route("/settings/shipping", methods=["GET", "POST"])
def settings_shipping():
    """Z6: 배송 설정 — 배대지·기본 모드·부피 제수·부가서비스 기본 체크·사업자(LCL)·요율표 버전.
    공유 마켓 사용자(오너·가족)는 한 벌, 그 밖은 셀러별(발주 경로와 같은 범위)."""
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.full_path))
    from . import shipping_engine as E
    shared = _shared_markets()
    msg = ""
    # 12-31 라운드3(19·27): 결과는 폼 위에(빨강/초록) — 거절·저장 실패 때는 **적은 값 그대로** 다시 그린다(저장된 값으로 덮지 않는다).
    msg_error, posted = False, None
    if request.method == "POST":
        _form = {
            "provider": request.form.get("provider"), "default_mode": request.form.get("default_mode"),
            "vol_divisor": request.form.get("vol_divisor"), "addons": request.form.getlist("addons"),
            "business": request.form.get("business") == "1", "lcl_threshold_cbm": request.form.get("lcl_threshold_cbm")}
        try:
            E.save_settings(_seller_id(), dict(_form), shared=shared)
            msg = "저장했어요 — 다음 카드부터 이 설정으로 배송비를 재요."
        except ValueError as exc:
            msg, msg_error, posted = str(exc), True, _form
        except Exception as exc:                                  # noqa: BLE001 — 저장소가 죽어도 500 화면으로 폼을 날리지 않는다
            logger.warning("배송 설정 저장 실패: %s", exc)
            msg, msg_error, posted = "저장하지 못했어요. 잠시 후 다시 저장을 눌러 주세요.", True, _form
    st = E.get_settings(_seller_id(), shared)
    _divisor = E.divisor(st)
    if posted:
        st = dict(st)
        if posted["provider"] in E.tables():
            st["provider"] = posted["provider"]
        if posted["default_mode"] in ("sea", "air"):
            st["default_mode"] = posted["default_mode"]
        st["vol_divisor"] = (posted["vol_divisor"] or "").strip()
        st["addons"] = list(posted["addons"])
        st["business"] = bool(posted["business"])
        if (posted["lcl_threshold_cbm"] or "").strip():
            st["lcl_threshold_cbm"] = posted["lcl_threshold_cbm"].strip()
    try:
        _adm = bool(_is_admin_user())
    except Exception:
        _adm = False
    return render_template("shipping_settings.html", st=st, tables=E.tables(), shared=shared, msg=msg, msg_error=msg_error,
                           is_admin=_adm, divisor=_divisor, env_divisor=os.getenv("SHIPPING_VOL_DIVISOR", "").strip())


@bp.route("/settings", methods=["GET", "POST"])
def settings_markets():
    """Z5 후속(오너 2026-10-06): 계정 설정 「기본 등록 마켓」 — 검수 카드·데스크톱의 처음 체크.
    계정 단위(공유 마켓이면 한 벌 · 자기 키 셀러는 셀러별) — Stage 6 전까지 사용자별 아님."""
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.full_path))
    from . import market_pick as _mp
    from . import market_credentials as mc
    from .upload_dispatcher import MARKET_LABELS
    shared = _shared_markets()
    sc = _mp.scope(_seller_id(), shared)
    conn = mc.connected_markets(_seller_id(), _M5_MARKETS)
    base = [{"code": m, "label": MARKET_LABELS.get(m, m), "connected": bool(conn.get(m)), "checked": False}
            for m in _M5_MARKETS]
    msg = ""
    msg_error, posted_codes = False, None
    if request.method == "POST":
        allowed = {m["code"] for m in _market_rows(base)[0]}
        codes = [c for c in request.form.getlist("codes") if c in allowed]
        from .i18n import tr
        try:
            _mp.save_default(sc, codes, by=str(session.get("email") or _seller_id()))
            msg = tr("저장했어요 — 다음 카드부터 이 마켓이 처음 체크돼요.") if codes else tr("설정을 비웠어요.")
        except Exception as exc:                                  # noqa: BLE001 — 12-31 라운드3(27): 500 화면 대신 같은 폼 + 빨간 줄
            logger.warning("기본 등록 마켓 저장 실패: %s", exc)
            msg, msg_error, posted_codes = tr("저장하지 못했어요. 잠시 후 다시 저장을 눌러 주세요."), True, codes
    rows, pick = _market_rows(base)
    names = {m["code"]: m["label"] for m in rows}
    from src.services import risk_gate as _rg
    try:
        _rc, _ra = _rg.allow_candidates(), sorted(_rg.allowlist())
        _ra_own = _rg.own_allowlist()
    except Exception:                                            # noqa: BLE001
        _rc, _ra, _ra_own = [], [], set()
    saved = _mp.get_default(sc)
    from .i18n import trl as _trl                               # 영어로 등록된 화면의 영어 모드에서만 옮긴다(그 밖엔 받은 값 그대로)
    label = "자동 선택" if not saved and pick["codes"] else pick["label"]
    return render_template("market_settings.html", rows=rows, msg=msg, msg_error=msg_error,
                           selected=posted_codes if posted_codes is not None else (saved or pick["codes"]),
                           pick_label=label, pick_codes=pick["codes"],
                           pick_names=[_trl(names.get(c, c)) for c in pick["codes"]], risk_candidates=_rc, risk_allow=_ra,
                           risk_allow_own=_ra_own)


@bp.route("/settings/naver-notice", methods=["GET", "POST"])
def settings_naver_notice():
    """Y7-H(오너 2026-10-09): 네이버 상품정보제공고시 구매대행 기본값 — 공유 마켓 사용자는 한 벌, 그 밖은 셀러별."""
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.full_path))
    from src.uploaders import naver_notice as NN
    shared = _shared_markets()
    msg = ""
    msg_error, posted = False, None
    if request.method == "POST":
        _form = {k: request.form.get(k) for k, _l, _d in NN.SETTING_FIELDS}
        try:
            NN.save_settings(_seller_id(), dict(_form), shared=shared)
            msg = "저장했어요 — 다음 등록부터 이 값으로 고시 칸을 채워요."
        except ValueError as exc:
            msg, msg_error, posted = str(exc), True, _form
        except Exception as exc:                                  # noqa: BLE001 — 12-31 라운드3(27)
            logger.warning("네이버 고시 기본값 저장 실패: %s", exc)
            msg, msg_error, posted = "저장하지 못했어요. 잠시 후 다시 저장을 눌러 주세요.", True, _form
    st = NN.get_settings(_seller_id(), shared)
    if posted:
        st = dict(st, **{k: (v or "") for k, v in posted.items()})
    return render_template("naver_notice_settings.html", fields=NN.SETTING_FIELDS,
                           st=st, shared=shared, msg=msg, msg_error=msg_error)


@bp.route("/settings/ship-route", methods=["GET", "POST"])
def settings_ship_route():
    """Z5 후속: 계정 기본 발주 경로(중국발) — 상품에서 따로 고르지 않으면 이 값으로 배송비 요율을 고른다."""
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.full_path))
    from .shipping_ratio import ROUTES, account_route, save_account_route
    msg = ""
    if request.method == "POST":
        try:
            save_account_route(_seller_id(), str(request.form.get("route") or ""), shared=_shared_markets())
            msg = "저장했어요."
        except ValueError as exc:
            msg = str(exc)
    envs = {r: f"SHIPPING_RATE_KRW_PER_KG_CN_{r.upper()}" for r in ROUTES}
    set_envs = {r: bool(os.getenv(n, "").strip()) for r, n in envs.items()}
    shared = _shared_markets()
    return render_template("ship_route_settings.html", routes=ROUTES, current=account_route(_seller_id(), shared=shared),
                           envs=envs, set_envs=set_envs, msg=msg, shared=shared,
                           cn_generic=bool(os.getenv("SHIPPING_RATE_KRW_PER_KG_CN", "").strip()))


@bp.post("/collect/<item_id>/translate-now")
def collect_translate_now(item_id):
    """X2: 「번역하고 다시 검증」 — 이 상품 하나를 지금 옮긴다(규칙 → 번역기, 하루 상한 안). 결과 원문 그대로."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    if not _get_owned_item(item_id):
        return jsonify({"ok": False, "error": "상품을 찾지 못했어요."}), 404
    from src.services import option_translate_auto as _optauto
    r = _optauto.translate_now(_seller_id(), item_id)
    # Y2: 번역기가 실패해도 규칙으로 옮겨 저장한 게 있으면 화면이 다시 그린다(`saved`).
    return jsonify({"ok": r.get("status") in ("done", "queued"),
                    "saved": "옮겨 저장" in str(r.get("reason") or ""), **r})


@bp.post("/collect/prevalidate")
def collect_prevalidate():
    """마켓 업로드 사전검증 — **항상 즉시 202 + job_id**(Z9, 오너 2026-10-09).

    Request body: {"product": {...}, "markets": ["coupang", "shopify"], "item_id": "…"}
    Response 202: {"ok": true, "job_id": "…", "poll": "/seller/collect/prevalidate/job/<id>", "poll_sec": 3}

    마켓별 검증은 백그라운드에서 병렬(마켓당 12초), 화면은 `poll`을 묻고 도착하는 대로 그린다(전체 60초 상한).
    Z9 근거: 폰 마켓 등록 모달(편집 화면)은 #844 때도 동기 입구를 쳤다 — 01:21 KST 「사전검증이 25초 안에
    끝나지 않았어요」. 동기 25초 상한은 워커 스레드를 25초 쥐고(Z8: 1초 넘게 쥐지 않는다) 결과도 버렸다(잡은 42초 더 돌았다).
    그래서 동기 입구를 없앴다 — 데스크톱·폰 카드·폰 모달이 같은 잡을 쓴다. 옛 `async` 값은 무시한다.
    """
    data = request.get_json(force=True, silent=True) or {}
    product_data = data.get("product") or {}
    markets = data.get("markets") or []

    if not product_data:
        return jsonify({"ok": False, "error": "상품 데이터가 필요합니다."}), 400
    if not markets:
        return jsonify({"ok": False, "error": "검증할 마켓을 선택하세요."}), 400
    _acct_err = _account_codes_forbidden(markets)
    if _acct_err:
        return _acct_err

    dispatcher = _get_upload_dispatcher()
    if dispatcher is None:
        return jsonify({"ok": False, "error": "지금은 마켓에 등록할 수 없어요. 잠시 뒤 다시 시도해 주세요."}), 503
    # Y15(오너 2026-10-22): 요금제 월 사전검증 한도 — 누를 때 1회(마켓 수와 무관). 공유 사용자·유료 무제한은 안 센다.
    try:
        from .usage_meter import take_precheck
        take_precheck(_seller_id(), str(session.get("user_email") or ""))
    except _UsageLimitReached as exc:
        return jsonify(exc.payload()), 402
    return _pv_start_job(data, list(markets), dispatcher)


_PV_MARKET_TIMEOUT_SEC = float(os.getenv("PREVALIDATE_MARKET_TIMEOUT_SEC", "12") or 12)
_PV_JOB_DEADLINE_SEC = float(os.getenv("PREVALIDATE_JOB_DEADLINE_SEC", "60") or 60)
_PV_JOB_KEY = "prevalidate_job:"


def _pv_dry() -> bool:
    """오너 11-26 오후 ② — 관리자 읽기 전용 사전검증(`diag/prevalidate`)에서는 저장·줄 세우기를 하지 않는다."""
    try:
        from flask import g as _g
        return bool(getattr(_g, "kgp_pv_dry", False))
    except Exception:                                              # noqa: BLE001
        return False


def _pv_prepare(data: dict, product_data: dict):
    """등록이 보낼 이미지 배열·저장된 「그래도 등록」·번역을 얹은 검증 대상 — `(product_data, reach)`."""
    # S1(오너 2026-10-02): 등록이 보낼 **그 이미지 배열**로 재고, 마켓 관점 도달도 **여기서** 본다 —
    #   예전엔 사전검증 「통과」 뒤 등록에서야 「상세 1번째 — 우리 서버 주소」로 막혔다(R2와 같은 교훈).
    product_data, _wp, _rc = _outbound_images(dict(product_data), data.get("item_id"))
    product_data.setdefault("seller_id", _seller_id())
    # Y11-R(운영 실측 VRSUK): 등록은 화면 슬라이더 마진, 사전검증은 서버 기본 25% → 네이버 카드 3,226,440 vs 실제 전송 4,118,850.
    #   사전검증도 화면이 보낸 마진으로(등록 `collect_upload`와 같은 자리 · 같은 변환).
    if data.get("target_margin_pct") is not None:
        try:
            product_data["target_margin_pct"] = float(data["target_margin_pct"])
        except (TypeError, ValueError):
            pass
    if data.get("item_id"):
        # Z5: 「그래도 등록」은 저장된 기록이 정본 — 화면이 렌더 때 받은 상품엔 없을 수 있다(누른 직후 재검증)
        #   Z 후속2·Y7: 옵션 번역 실패 사유·대표 사진 「그래도 등록」도 같은 자리(저장된 기록이 정본)
        try:
            _sx = json.loads((_get_owned_item(str(data["item_id"])) or {}).get("extra_json") or "{}") or {}
            product_data.setdefault("item_id", str(data["item_id"]))
            # Y7-O: 옵션 값 끝 발송 소요(「（2-3周发货）」)가 아직 안 떼어진 기록이면 지금 한 번 떼고 저장 — 보내는 옵션·SKU도 그 값으로
            from src.collectors import option_leadtime as _olt
            if _olt.apply(_sx):
                from . import collect_history_store as _chs
                if not _pv_dry():
                    _chs.update(str(data["item_id"]), seller_ids=_seller_identities(), extra_json=json.dumps(_sx, ensure_ascii=False))
                product_data["options"], product_data["skus"] = _sx.get("options") or [], _sx.get("skus") or []
            _lts = [o.get("lead_time") for o in (_sx.get("options") or []) if isinstance(o, dict) and o.get("lead_time")]
            if _lts:
                product_data["option_lead_time"] = _lts
            for _k in ("ship_ratio_override", "ship_mode", "ship_input", "option_translate_diag", "rep_image_override", "option_split", "options_src",
                       "voltage_split", "voltage_override", "naver_category_id", "coupang_category_id", "lead_time_override", "option_leadtime",
                       "naver_split_ok"):
                if _sx.get(_k):
                    product_data[_k] = _sx[_k]
            # Y8: 저장된 AI 수정(옵션 값·카테고리·상품명·원산지·쿠팡 필수옵션) — 화면이 들고 있는 값보다 저장본이 정본
            from src.services import ai_fix as _aif
            _aif.overlay(product_data, _sx)
            if "detail" in _aif.blocked(_sx):
                product_data["ai_detail_blocked"] = True                 # 상세 초안 「되돌리기」 — 다시 만들지 않는다
            # Y9: 상표·IP 검사 재료 — 등록에 나갈 사진의 글자(텐센트 OCR 원문·번역문). 제외된 장은 안 나가므로 뺀다.
            product_data["image_ocr_text"] = _ocr_text_of(_sx)
            product_data["photo_text"] = product_data["image_ocr_text"]          # Y13-C 3: 배송 치수 재료(등록과 같은 글자)
            # Y13-A 7: 나가는 번역본에 판촉 글자가 남았으면 「나가기 전 경고」(주의 칩 · 보류 아님)
            from src.services.image_polish import promo_left_caution as _plc
            product_data["promo_photo_caution"] = _plc(_sx)
            # Y13-D 1: 원래 대표(1번째)가 판촉 글자로 자동으로 빠졌는데 오너가 아직 안 정함 — 주의 칩(보류 아님)
            from .attention import rep_auto_line as _ral
            product_data["rep_auto_caution"] = _ral(_sx)
            # Y9: 상세 사진 번역 진행(사전검증 카드 「상세 사진 번역 중 n/28」)
            product_data["detail_translate_progress"] = _detail_translate_progress(str(data["item_id"]), _sx)
            # 순찰 106-B: 「등록 품질」 — 옵션 한자·근 · 상품명 음차 · 상세 약관 · 의류 대형화물(주의 · 보류 아님)
            try:
                from . import listing_quality as _lq
                product_data["_quality"] = _lq.card(_lq.checks(_sx, product_data))
            except Exception as exc:                                  # noqa: BLE001
                logger.warning("[사전검증] 등록 품질 검사 실패: %s", exc)
            # Y10: 리스크 게이트 — 기억된 「빼고 등록」은 바로 적용(저장) → 저장된 「빼고 등록」을 몸통에도 → 전 위치 검사
            product_data["_risk"] = _risk_scan_for(str(data["item_id"]), _sx, product_data)
            # 순찰 123(오너 2026-10-26): 쿠팡 대표 사진에 글자 → 글자 없는 갤러리 장을 자동으로 대표로(사람에게 6번 묻지 않는다)
            try:
                from src.services.coupang_image_check import auto_rep_pick as _arp
                _arp_res = _arp(_sx, images_effective=product_data.get("images") or product_data.get("images_effective"), by=_seller_id())
                if _arp_res.get("changed"):
                    if not _pv_dry():
                        collect_history_store.update(str(data["item_id"]), seller_ids=_seller_identities(),
                                                     extra_json=json.dumps(_sx, ensure_ascii=False))
                    from src.services import image_translate_store as _its2
                    _eff2 = _its2.effective_images(_sx, item_id=str(data["item_id"]), originals=list(_sx.get("images") or []))
                    if _eff2:
                        product_data["images"] = _eff2                  # 등록과 같은 함수 — 대표(2번째 이후 글자 없는 장)가 맨 앞
                        product_data["images_effective"] = _eff2
                        product_data["thumbnail"] = _eff2[0]
                    product_data["rep_auto_pick"] = _sx.get("rep_auto_pick")
            except Exception as exc:                                  # noqa: BLE001
                logger.warning("[사전검증] 대표 사진 자동 교체 실패(원래 대표로 잰다): %s", exc)
            # 순찰 148 H-rep: 「대표 사진 바꾸기 필요」(후보 전부 글자)인데 자동 정리를 아직 안 해 봤으면 일회성 줄로 넣는다
            #   (OCR·그리기는 잡 스레드에서 — 사전검증은 기다리지 않는다). 해 봤으면 다시 넣지 않는다(결과는 보류 사유에)
            try:
                from src.services.rep_auto_clean import needs_attempt as _rep_needs_attempt
                if (_rep_needs_attempt(_sx) or ("rep_need_change" in _sx and "rep_auto_clean" in _sx and False)) and not _pv_dry():
                    from src.services import oneshot_ops as _oo_rc
                    _oo_rc.enqueue({"op": "rep_clean", "item_id": str(data["item_id"]),
                                    "reason": "사전검증 — 대표 후보 전부 글자(자동 정리)"})
            except Exception as exc:                                  # noqa: BLE001
                logger.warning("[사전검증] 대표 자동 정리 줄 넣기 실패(보류는 그대로): %s", exc)
            from src.services import risk_gate as _rgk
            product_data["kc_notice_kinds"] = _rgk.notice_kinds(product_data["_risk"])    # Y10-B 본문 맨 위 KC 고지
            # Y7-N: 저장된 상세설명이 가게 UI 글자면 편집 화면은 칸을 비워 보낸다 — 카드 사유 한 줄의 재료는 저장본
            from src.uploaders.detail_ui_junk import desc_is_junk as _dj
            if _dj(_sx):
                product_data["desc_ui_dropped"] = True
            # Y8 전압·플러그: 분리됐으면 SKU 판매 판정(sale_excluded·plug_notice)은 저장본이 정본
            if (_sx.get("voltage_split") or {}).get("state") == "split" and isinstance(_sx.get("skus"), list):
                product_data["skus"] = _sx["skus"]
        except Exception:
            pass
    if data.get("refresh_from_store") and data.get("item_id"):
        product_data = _merge_stored_translation(product_data, str(data["item_id"]))
    # 오너 11-25 ②: 나갈 사진이 **전부** 긴 변 500px 미만이면 전 마켓 보류(흐린 사진으로 스스에 올라갔다). 크기만 잰다(머리만 · 예산 8초).
    try:
        import time as _t
        from src.services import coupang_image_check as _cic
        _imgs = [u for u in (product_data.get("images_effective") or product_data.get("images") or []) if u][:8]
        _t0, _sizes = _t.time(), []
        for _u in _imgs:
            if _t.time() - _t0 > 8.0:
                break
            _sz = _cic.size_of(_u)
            if _sz.get("long_side"):
                _sizes.append(int(_sz["long_side"]))
        if _imgs and len(_sizes) == len(_imgs) and max(_sizes) < _cic.MIN_LONG_SIDE:
            product_data["_imgs_all_small"] = {"max": max(_sizes), "n": len(_sizes)}
    except Exception as exc:                                     # noqa: BLE001 — 못 재면 막지 않는다
        logger.warning("[사전검증] 사진 크기 재기 실패: %s", exc)
    # 오너 11-25 ④: 판매수수료율을 모르는 마켓은 사전검증에서 보류 — 등록 `_price_gate`와 같은 판정(셀러 판매가가 있으면 통과).
    try:
        _sell_krw = float(product_data.get("sell_price_krw") or 0)
    except (TypeError, ValueError):
        _sell_krw = 0.0
    if _sell_krw <= 0:
        from src.price import commission_pct as _cpct
        _unk = {}
        for _m in (data.get("markets") or []):
            _rate, _why = _cpct(str(_m).split(":")[0])
            if _rate is None:
                _unk[str(_m)] = _why
        if _unk:
            product_data["_commission_probe"] = _unk
    # 오너 11-23 23:58 ⑤: 쿠팡 SKU를 등록과 같은 빌더로 미리 재 둔다(전송 0) — 못 뽑으면 사전검증이 「원본 주소 넣기」로 보류.
    if data.get("item_id") and any(str(m).startswith("coupang") for m in (data.get("markets") or [])):
        try:
            from .upload_dispatcher import build_dispatch_payload as _bdp, draft_url as _du
            _probe_item = _get_owned_item(str(data["item_id"]))
            _probe_pd = _bdp(dict(product_data), _probe_item)
            _sku_ok = bool(str(_probe_pd.get("sku") or "").strip())
            _resolve = {}
            # 오너 11-25 15:56: 짧은 링크(`a.co`·`a.aliexpress.com`·`e.tb.cn`)라 SKU가 비면 **그 자리에서 펴서** 다시 잰다 —
            #   유저에게 묻지 않는다. 편 정본 주소는 `source_url_resolved`(원래 주소는 행 `url` 그대로 = raw).
            if not _sku_ok and _probe_item:
                from src.collectors.link_diag import resolve_share_link, short_link_market
                _row_url = str(_probe_item.get("url") or "").strip()
                if short_link_market(_row_url):
                    _resolve = resolve_share_link(_row_url)
                    if _resolve.get("ok") and _resolve.get("canonical_url"):
                        from . import collect_history_store as _chs
                        _canon = _resolve["canonical_url"]

                        def _put(ex, _c=_canon, _r=_row_url):
                            ex["source_url_resolved"] = _c
                            ex.setdefault("raw_url", _r)
                            return ex
                        _chs.merge_extra(str(data["item_id"]), _put, seller_ids=_seller_identities())
                        _probe_item = _get_owned_item(str(data["item_id"])) or _probe_item
                        _probe_pd = _bdp(dict(product_data), _probe_item)
                        _sku_ok = bool(str(_probe_pd.get("sku") or "").strip())
            product_data["_sku_probe"] = {"ok": _sku_ok, "chosen": _du(_probe_pd),
                                          "short": bool(_resolve), "resolve_reason": _resolve.get("reason", ""),
                                          "market": _resolve.get("market", "")}
        except Exception as exc:                                 # noqa: BLE001 — 못 재면 보류하지 않는다(등록 쪽 판정이 그대로 남는다)
            logger.warning("[사전검증] 쿠팡 SKU 미리 재기 실패: %s", exc)
    return product_data, _rc


def _risk_pending_images(item_id: str) -> int:
    """Y10 — 사진 속 글자를 아직 읽는 중인 장(이미지 번역 큐 대기·진행). 못 세면 0(게이트가 멈춰 서지 않게)."""
    try:
        from src.db import image_translate_queue_pg as _q
        c = _q.counts(item_id) or {}
        return int(c.get("queued") or 0) + int(c.get("running") or 0)
    except Exception:                                            # noqa: BLE001
        return 0


def _risk_pending_eta_sec(n: int) -> int:
    """V42-1(오너 2026-10-28 「언제 되는지 알려야」) — 남은 장 × 최근 장당 실측 시간(한 줄로 도는 워커). 실측이 없으면 장당 20초."""
    if n <= 0:
        return 0
    try:
        from src.db import image_translate_queue_pg as _q
        per = float(_q.recent_seconds_per_page() or 0) or 20.0
    except Exception:                                            # noqa: BLE001
        per = 20.0
    return int(round(n * max(2.0, min(per, 90.0))))


def _risk_scan_for(item_id: str, extra: dict, product_data: dict) -> dict:
    """Y10 — 사전검증·등록 공용: 기억된 「빼고 등록」 자동 적용(저장) · 몸통에 저장된 결정 반영 · 검사 결과."""
    from src.services import risk_gate as _rg
    try:
        _healed = _rg.heal_prop_excludes(extra)
        if _healed:
            logger.info("[리스크] 소품뿐인 사진 제외 풀기 item=%s: %s", item_id, ", ".join(_healed))
        _retexted = _rg.heal_retext_excludes(extra)               # Y14: 글자 고치기가 상자를 못 찾아 사진째 뺀 장 — 다시 고치기
        if _retexted:
            logger.info("[리스크] 호환 표기 사진 글자 고치기 다시 item=%s: %s", item_id, ", ".join(_retexted))
            _healed = list(_healed) + _retexted
        if (_rg.auto_apply(extra, by=_seller_id()) or _healed) and not _pv_dry():
            from . import collect_history_store as _chs
            _chs.update(item_id, seller_ids=_seller_identities(), extra_json=json.dumps(extra, ensure_ascii=False))
    except Exception as exc:                                     # noqa: BLE001
        logger.warning("[리스크] 기억된 빼기 적용 실패 item=%s: %s", item_id, exc)
    _rg.enforce(product_data, extra)
    view = dict(extra)
    for k in ("title_ko", "coupang_name", "description", "description_ko", "keywords", "tags", "options", "detail_specs", "brand"):
        if product_data.get(k):
            view[k] = product_data[k]
    _pend = _risk_pending_images(item_id)
    return _rg.scan(view, pending_images=_pend, owner=_seller_identities(), pending_eta_sec=_risk_pending_eta_sec(_pend))


def _ocr_text_of(extra: dict) -> str:
    """Y9 — 갤러리·상세 사진의 글자. Y13-C: 본체는 `detail_image_plan.photo_text`(등록 `build_product`와 같은 함수)."""
    from src.services.detail_image_plan import photo_text
    return photo_text(extra)


def _detail_translate_progress(item_id: str, extra: dict) -> dict:
    """Y9 — 상세 사진 번역이 끝났나 `{total, done, pending}`. 대기·진행 중인 장(큐)이 있으면 pending>0."""
    total = len([u for u in (extra.get("detail_images") or []) if u])
    if not total:
        return {}
    try:
        from src.db import image_translate_queue_pg as _q
        c = _q.counts(item_id) or {}
    except Exception:                                            # noqa: BLE001 — 못 세면 카드에 안 띄운다
        return {}
    pending = int(c.get("queued") or 0) + int(c.get("running") or 0)          # 이 상품의 대기·진행 장(갤러리 포함)
    from src.services import detail_image_plan as _dip
    cut = {i for i, u in enumerate([u for u in (extra.get("detail_images") or []) if u])
           if _dip.url_exclusion(_dip.fix_url(u))}                                  # 주소로 뺀 장(보내지 않음) = 끝난 장
    done = len(cut) + sum(1 for e in (extra.get("detail_images_ko") or []) if isinstance(e, dict)
                          and int(e.get("idx", -1)) not in cut
                          and e.get("status") in ("done", "skipped", "excluded", "failed") and e.get("vendor") != "d3")
    return {"total": total, "done": min(done, total), "pending": pending}


def _pv_dict(r, rc=None) -> dict:
    """결과 한 줄(화면 모양). 이미지가 마켓에서 안 열리면 통과한 마켓도 그 사유로 멈춘다."""
    from .upload_dispatcher import MARKET_LABELS
    if rc is not None and not rc["ok"] and r.ok:
        from src.services import image_reachability as _reach
        from .upload_dispatcher import PrevalidationResult
        r = PrevalidationResult(market=r.market, ok=False, error_code="image_unreachable",
                                message=_reach.message(rc).split(" (")[0],
                                hint="마켓 서버가 이 주소로 이미지를 받으러 와도 열리지 않습니다 — 그 장을 빼거나 다른 장으로 바꿔 주세요.",
                                details=[_reach.describe(b) for b in rc["bad"][:8]],
                                cautions=list(getattr(r, "cautions", None) or []))
    out = {
        "market": r.market,
        "market_label": MARKET_LABELS.get(r.market, r.market),
        "ok": r.ok,
        "error_code": r.error_code,
        "message": r.message,
        "hint": r.hint,
        # F35-2: 도달 여부·소요 ms. None = 안 잰 마켓(화면이 「측정 안 함」이라 말한다).
        "reach_ok": r.reach_ok,
        "reach_ms": r.reach_ms,
        "reach_detail": r.reach_detail,
        # F48-d — 전송 전에 잡은 사유 한 줄씩(쿠팡 배송·구매옵션·필수서류)
        "details": list(getattr(r, "details", None) or []),
        # M1-1 — 고치러 갈 화면(마켓 연결 › 그 마켓). env 이름은 싣지 않는다.
        "action_url": getattr(r, "action_url", "") or "",
        "action_label": getattr(r, "action_label", "") or "",          # Y7-F
        # R2 — 재료가 덜 와서 멈춘 것(보강·번역하면 풀린다). 화면은 「막힘」 대신 「보류」.
        "hold": bool(getattr(r, "hold", False)),
        "fixes": list(getattr(r, "fixes", None) or []),
        # Y7-C — 스마트스토어 카테고리(자동이면 「카테고리 자동: … (바꾸기)」, 못 정했으면 후보 칩)
        "category": dict(getattr(r, "category", None) or {}),
        # Z9 — 쿠팡 대표 사진 글자 판정 대기 중(보류 아님) — 잡이 결과가 오면 이 줄을 다시 그린다
        "rep_pending": bool(getattr(r, "rep_pending", False)),
        # Y7-M — 「주의」 칩(보류 아님 · 등록 버튼 막지 않음)
        "cautions": list(getattr(r, "cautions", None) or []),
        # Y11-P — 네이버 가격대별 분할 제안(오너 확인 한 줄 · 누르기 전엔 나누지 않는다)
        "naver_split": list(getattr(r, "naver_split", None) or []),
        # 오너 11-26 저녁 ③ — 쿠팡 보류를 카드 안에서 채울 입력칸
        "cp_fields": list(getattr(r, "cp_fields", None) or []),
    }
    if r.error_code == "meta_unavailable":
        # Z9 — 쿠팡 메타를 못 받았다: 화면은 「검증 못 함 — 다시 시도」(통과도 막힘도 아님)
        out["transport"] = "meta_unavailable"
    # Y7-O 4(오너 2026-10-12 그분 폰): 전각 괄호「（」「）」가 □로 보였다 — 카드 **표시 글자만** 반각(저장값은 원문).
    from src.collectors.option_leadtime import display as _hw
    for _k in ("message", "hint"):
        if isinstance(out.get(_k), str):
            out[_k] = _hw(out[_k])
    for _k in ("details", "cautions"):
        out[_k] = [_hw(x) if isinstance(x, str) else x for x in out[_k]]
    return out


def _pv_auto_translate(product_data: dict, data: dict, results) -> tuple:
    """X2: 「번역」 보류는 보류 전에 번역부터 — `(auto, product_data)`. 번역 안 했으면 auto=None."""
    if not (data.get("item_id") and any(r.hold and "translate" in (getattr(r, "fixes", None) or []) for r in results)):
        return None, product_data
    from src.services import option_translate_auto as _optauto
    _auto = _optauto.translate_now(_seller_id(), str(data["item_id"]))
    if _auto.get("status") in ("done", "queued"):
        product_data = _merge_stored_translation(product_data, str(data["item_id"]))
    # Z 후속2: 방금 번역이 남긴 「값마다 왜 못 옮겼나」로 다시 잰다(앞에서 실은 건 번역 전 기록)
    try:
        _dx = (json.loads((_get_owned_item(str(data["item_id"])) or {}).get("extra_json") or "{}") or {}).get("option_translate_diag")
        if _dx:
            product_data["option_translate_diag"] = _dx
    except Exception:
        pass
    return _auto, product_data


_PV_AUTO_DETAIL_IMAGES = 5


def _pv_prewarm_naver_detail(product_data: dict, markets: list) -> bool:
    """Y7-G — 네이버 상세 이미지를 **마켓별 12초 창 밖에서** 먼저 CDN에 올려 둔다(결과는 캐시). 마켓 검증은 캐시를 읽는다.

    스토어마다 그 스토어 키로(등록과 같은 업로더). 실패해도 막지 않는다 — 마켓 검증이 같은 함수로 다시 잰다.
    """
    from .upload_dispatcher import _for_market, naver_detail_verdict
    from src.uploaders.naver_uploader import _release
    _release()                                                    # Y13-A: 올리기 전에 놓은 힙부터 돌려준다(시작 바닥을 낮춘다)
    did = False
    for m in markets:
        try:
            base, ctx = _for_market(m)
            if base != "smartstore":
                continue
            with ctx:
                v = naver_detail_verdict(dict(product_data))
            did = True
            logger.info("[사전검증] 네이버 상세 이미지 market=%s 올림 %d · 캐시 %d · 뺌 %d", m, v.get("kept", 0) - v.get("cached", 0),
                        v.get("cached", 0), len(v.get("dropped") or []))
        except Exception as exc:                                 # noqa: BLE001
            logger.warning("[사전검증] 네이버 상세 이미지 미리 올리기 실패 market=%s: %s", m, exc)
    return did


def _pv_needs_auto_text(product_data: dict, markets: list) -> bool:
    """Y7-J(오너 2026-10-10) — 네이버로 나가는데 **셀러 글이 없고**(꾸미기 블록도 없음) 저장된 초안이 없거나 옛 형식이면 True.

    예전엔 「본문이 비면」(사진도 글도 없으면)만 초안을 만들었다 — 이제 본문엔 갤러리 사진이 늘 실리므로 그 조건은
    거의 안 걸린다. 글이 없으면 사진만 나간다. 그래서 「글이 없으면」으로 본다.
    """
    if not any(str(m).split(":")[0] == "smartstore" for m in (markets or [])) or product_data.get("ai_detail_blocked"):
        return False
    from src.uploaders import naver_detail as _nd
    from .upload_dispatcher import render_detail_blocks_html
    from .ai.translator import DRAFT_VERSION
    if render_detail_blocks_html(product_data.get("detail_blocks"), "smartstore") or _nd._text_of(product_data):
        return False
    a = _nd.auto_of(product_data)
    return not a or int(a.get("v") or 1) < DRAFT_VERSION or _pv_stub_rebuild(a)


#: Y13-F F4 — 기본 문장(stub) 초안을 다시 만들기 전 기다릴 시간(AI가 실제로 시도했다가 실패한 경우만 · 호출 폭주 방지).
_PV_STUB_RETRY_HOURS = 6


def _pv_stub_rebuild(a: dict) -> bool:
    """Y13-F F4(오너 2026-10-19 BLACKHOLES 셰고가·고코스모스 「AI 초안 대신 기본 문장 — OpenAI 크레딧 없음」):
    저장된 초안이 **기본 문장**(provider stub)인데 지금은 AI(Anthropic 우선 · OpenAI 다음)가 준비돼 있으면 다시 만든다.

    실측: 그 초안은 10-10(Y8 Anthropic 우선 전) OpenAI 단독 시절에 만들어졌고, 형식 버전은 최신이라 다시 만들지 않았다.
    Anthropic을 이미 시도했다가 실패한 기본 문장이면 `_PV_STUB_RETRY_HOURS`가 지난 뒤에만(사전검증마다 호출하지 않는다)."""
    if str(a.get("provider") or "stub") != "stub":
        return False
    try:
        from src.ai import llm as _llm
        from src.utils.env import env_present
        anth = bool(_llm.anthropic_ready())
        if not (anth or env_present("OPENAI_API_KEY")):
            return False
    except Exception:                                            # noqa: BLE001
        return False
    if anth and not str(a.get("draft_code_anthropic") or "").strip() and a.get("draft_status") != "anthropic_error":
        return True                                              # Anthropic 시도 없이 만든 기본 문장(Y8 전) — 지금은 Anthropic이 있다
    try:
        at = datetime.fromisoformat(str(a.get("at") or "").replace("Z", "+00:00"))
    except ValueError:
        return True
    return (datetime.now(timezone.utc) - at).total_seconds() >= _PV_STUB_RETRY_HOURS * 3600


def _pv_claim_refill_needed(product_data: dict) -> bool:
    """오너 10-27 ②: 표시광고 문구를 빼면 상세가 반 아래로 줄고 채울 AI 초안이 아직 없다 — 사전검증이 초안부터 만든다
    (등록은 그 초안으로 채운다 · `upload_dispatcher.strip_claims`)."""
    if product_data.get("ai_detail_blocked"):
        return False
    try:
        from .upload_dispatcher import strip_claims
        probe = strip_claims({"description": product_data.get("description") or "", "detail_auto": product_data.get("detail_auto")})
        return bool(probe.get("desc_refill_needed"))
    except Exception:                                            # noqa: BLE001
        return False


def _pv_auto_detail(product_data: dict, data: dict, results, *, force: bool = False) -> tuple:
    """Y7-G(오너 2026-10-09): 네이버 「상세 본문 비어 있음」 보류는 보류 전에 **상세 초안부터** — `(info, product_data)`.

    상품명·옵션·스펙으로 AI 상세 초안(편집 화면 기능과 같은 함수) + 대표·갤러리 사진 앞 5장 → 수집 기록 `detail_auto`에
    저장 → 등록·다음 사전검증도 같은 초안을 쓴다(셀러가 상세 설명을 쓰면 그쪽이 이긴다). 초안이 비면 None — 지금처럼 보류.
    Y7-J: `force` — 셀러 글이 없거나 초안이 옛 형식이면 마켓 검증 **전에** 만든다(`_pv_needs_auto_text`).
    저장: `v`(형식 버전) · `draft_error` · `ai_call`(실제 호출 — 모델·프롬프트·응답 앞부분·오류).
    """
    if not data.get("item_id") or product_data.get("ai_detail_blocked"):
        return None, product_data
    if not (force or any(r.hold and "detail_blank" in (getattr(r, "fixes", None) or []) for r in results)):
        return None, product_data
    iid = str(data["item_id"])
    item = _get_owned_item(iid)
    if not item:
        return None, product_data
    try:
        ex = json.loads(item.get("extra_json") or "{}") or {}
    except Exception:
        ex = {}
    title = str(product_data.get("title_ko") or product_data.get("title") or ex.get("title_ko") or item.get("title") or "").strip()
    if not title:
        return {"status": "failed", "error": "제목 없음"}, product_data
    try:
        res = _ai_detail_draft(title, {**ex, "options": product_data.get("options") or ex.get("options") or []})
    except Exception as exc:                                     # noqa: BLE001 — 실패면 지금처럼 보류
        logger.warning("[사전검증] 상세 자동 생성 실패 item=%s: %s", iid[:8], exc)
        return {"status": "failed", "error": _for_seller("상세 설명을 자동으로 만들지 못했어요. 직접 적어 주세요.",
                                                         f"{type(exc).__name__}: {str(exc)[:120]}")}, product_data
    text = str((res or {}).get("text") or "").strip()
    imgs = [u for u in (product_data.get("images_effective") or product_data.get("images") or [])
            if isinstance(u, str) and u.strip()][:_PV_AUTO_DETAIL_IMAGES]
    if not text:
        logger.info("[사전검증] 상세 자동 생성 빈 결과 item=%s status=%s", iid[:8], (res or {}).get("draft_status"))
        return {"status": "failed", "error": (res or {}).get("draft_error") or "빈 초안"}, product_data
    from .ai.translator import DRAFT_VERSION
    da = {"text": text, "images": imgs, "provider": (res or {}).get("provider") or "stub",
          "draft_status": (res or {}).get("draft_status") or "", "draft_error": (res or {}).get("draft_error") or "",
          "draft_code": (res or {}).get("draft_code") or "",
          "draft_code_anthropic": (res or {}).get("draft_code_anthropic") or "",
          "ai_call": (res or {}).get("ai_call") or {}, "v": DRAFT_VERSION,
          "at": datetime.now(timezone.utc).isoformat()}
    # Y14(오너 2026-10-21 「AI 초안에 애플 재발 검사」): 이미 정한 「빼고 등록」(지우기·바꾸기)을 새 초안에도 건다 — 저장본부터 깨끗하게
    try:
        from src.services import risk_gate as _rg_d
        _box = {"detail_auto": dict(da)}
        _rg_d.enforce(_box, ex)
        if _box["detail_auto"].get("text") != da["text"]:
            logger.info("[사전검증] 상세 자동 초안에 정한 위험 낱말이 다시 나옴 — 같은 결정으로 고침 item=%s", iid[:8])
            da = {**da, "text": _box["detail_auto"]["text"], "risk_rechecked": True}
    except Exception as exc:                                     # noqa: BLE001 — 검사 실패가 초안을 막지 않는다(등록 enforce가 다시 건다)
        logger.warning("[사전검증] 초안 위험 낱말 다시 걸기 실패 item=%s: %s", iid[:8], exc)
    ex["detail_auto"] = da
    try:
        from . import collect_history_store as _chs
        _chs.update(iid, seller_ids=_seller_identities(), extra_json=json.dumps(ex, ensure_ascii=False))
    except Exception as exc:                                     # noqa: BLE001 — 저장 못 하면 등록이 초안을 못 본다
        logger.warning("[사전검증] 상세 자동 초안 저장 실패 item=%s: %s", iid[:8], exc)
        return {"status": "failed", "error": "초안 저장 실패"}, product_data
    logger.info("[사전검증] 상세 자동 생성 item=%s provider=%s status=%s 글자=%d 사진=%d 오류=%s", iid[:8], da["provider"],
                da["draft_status"], len(text), len(imgs), da["draft_error"][:200])
    return ({"status": "done", "provider": da["provider"], "draft_status": da["draft_status"], "draft_error": da["draft_error"]},
            {**product_data, "detail_auto": da})


#: 자동 수정 뒤 다시 잴 시간(마켓 12초)을 남긴다 — 이보다 적게 남았으면 이번엔 묻지 않는다(다음 사전검증에서).
_PV_AUTOFIX_RESERVE_SEC = 14.0


def _pv_autofix_public(rec: dict) -> dict:
    """잡 결과·카드에 싣는 모양 — 호출 원문(ai_call)은 빼고(기록엔 남는다)."""
    return {"status": rec.get("status") or "", "error": str(rec.get("error") or "")[:300], "why": rec.get("why") or "",
            "model": rec.get("model") or "", "undone": bool(rec.get("undone")),
            "changes": [{k: c.get(k) for k in ("label", "before", "after")} for c in (rec.get("changes") or [])],
            "reasons": [{k: r.get(k) for k in ("market", "kind", "line")} for r in (rec.get("reasons") or [])]}


def _pv_auto_fix(job_id: str, product_data: dict, data: dict, results, deadline_ts: float) -> tuple:
    """반려 사유 자동 수정 — `(카드 모양 | None, product_data, 다시 잴 마켓)`. 고칠 글자 사유가 없으면 None(아무 일 없음).

    고치는 칸·검증·저장 규칙은 `src.services.reject_autofix` 머리말. 저장은 수집 기록 `reject_autofix`(원래 값과 같이) —
    등록은 `_outbound_images`가 같은 기록을 싣는다(사전검증이 본 글자 = 등록이 보내는 글자).
    """
    import time as _time
    from src.services import reject_autofix as _raf
    if not data.get("item_id"):
        return None, product_data, []
    iid = str(data["item_id"])
    item = _get_owned_item(iid)
    if not item:
        return None, product_data, []
    try:
        ex = json.loads(item.get("extra_json") or "{}") or {}
    except Exception:
        ex = {}
    reasons = _raf.collect(product_data, results, ex)
    if not reasons:
        _saved = product_data.get("reject_autofix")
        if isinstance(_saved, dict) and _saved.get("status") == "done" and not _saved.get("undone"):
            # 지난 사전검증이 고친 글자가 실려 이번엔 사유가 안 났다 — 카드에 무엇을 고쳤는지 + 되돌리기를 계속 보인다
            return {**_pv_autofix_public(_saved), "status": "applied"}, product_data, []
        return None, product_data, []
    left = deadline_ts - _time.time() - _PV_AUTOFIX_RESERVE_SEC
    if left < 5:
        return ({"status": "skipped", "error": "시간이 모자라 이번엔 자동 수정을 하지 않았어요 — 사전검증을 한 번 더 눌러 주세요",
                 "changes": [], "reasons": reasons}, product_data, [])
    _pv_update(job_id, auto_fix={"status": "running", "reasons": reasons, "changes": []})   # 카드: 「사유를 고치는 중…」
    prev = ex.get("reject_autofix") if isinstance(ex.get("reject_autofix"), dict) else None
    rec = _raf.run(product_data, reasons, timeout=min(25.0, left), previous=prev)
    if rec.get("status") == "cached":
        rec = {**prev, "status": prev.get("status")}
        logger.info("[반려 자동 수정] item=%s 같은 재료로 이미 물었음 — 지난 결과(%s) 그대로", iid[:8], rec.get("status"))
    elif rec.get("status") in ("done", "nochange", "failed"):
        ex["reject_autofix"] = rec
        try:
            from . import collect_history_store as _chs
            _chs.update(iid, seller_ids=_seller_identities(), extra_json=json.dumps(ex, ensure_ascii=False))
        except Exception as exc:                                     # noqa: BLE001 — 저장 못 하면 등록이 고친 글자를 못 싣는다 → 쓰지 않는다
            logger.warning("[반려 자동 수정] 기록 저장 실패 item=%s: %s", iid[:8], exc)
            return ({"status": "failed", "error": "고친 기록을 저장하지 못해 쓰지 않았어요", "changes": [], "reasons": reasons},
                    product_data, [])
    logger.info("[반려 자동 수정] item=%s status=%s 칸=%d 오류=%s", iid[:8], rec.get("status"),
                len(rec.get("changes") or []), str(rec.get("error") or "")[:200])
    if rec.get("status") != "done" or rec.get("undone"):
        if rec.get("human"):                                         # 오너 브리프 12-16 · 5: 규칙·모델로 못 풀면 「사람 확인」 한 통(같은 재료로는 한 번만)
            try:
                _hc = _raf.human_card(rec, item_id=iid, title=str(product_data.get("title_ko") or product_data.get("title") or ""))
                logger.info("[반려 자동 수정] 사람 확인 카드 item=%s sent=%s %s", iid[:8], _hc.get("sent"), _hc.get("why"))
            except Exception as exc:                                 # noqa: BLE001 — 알림 실패가 사전검증을 깨지 않는다
                logger.warning("[반려 자동 수정] 사람 확인 카드 실패 item=%s: %s", iid[:8], exc)
        return _pv_autofix_public(rec), product_data, []
    fixed = _raf.apply(product_data, rec)
    if _raf.current_fields(fixed) == _raf.current_fields(product_data):
        # 화면 값이 원래 값과 달라(셀러가 그 칸을 고쳤다) 실을 칸이 없다 — 셀러 값 그대로 둔다
        return _pv_autofix_public(rec), product_data, []
    markets = list(dict.fromkeys(r["market"] for r in reasons if r.get("market")))
    return _pv_autofix_public(rec), fixed, markets


@bp.post("/collect/<item_id>/reject-autofix/undo")
def collect_reject_autofix_undo(item_id):
    """반려 사유 자동 수정 **되돌리기** — 기록은 지우지 않고 `undone` 표시(등록·사전검증이 더는 싣지 않는다 · 같은 재료로 다시 묻지 않는다)."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if item is None:
        return jsonify({"ok": False, "error": "항목을 찾을 수 없습니다."}), 404
    try:
        extra = json.loads(item.get("extra_json") or "{}") or {}
    except Exception:
        extra = {}
    rec = extra.get("reject_autofix")
    if not isinstance(rec, dict) or rec.get("status") != "done":
        return jsonify({"ok": False, "error": "되돌릴 자동 수정이 없어요."}), 404
    if not rec.get("undone"):
        rec["undone"] = True
        rec["undone_at"] = datetime.now(timezone.utc).isoformat()
        from .collect_history_store import update as _update
        _update(str(item_id), seller_ids=_seller_identities(), extra_json=json.dumps(extra, ensure_ascii=False))
        logger.info("[반려 자동 수정] 되돌림 item=%s 칸=%d", str(item_id)[:8], len(rec.get("changes") or []))
    return jsonify({"ok": True, "message": "자동 수정을 되돌렸어요 — 원래 글자로 다시 사전검증해 주세요."})


#: Y8 — AI 자동수정 구간은 잡 마감(60초)에 이만큼 더 준다(AI 호출 + 그 마켓 재검증). 폴링도 같은 값을 더해 기다린다.
_PV_AI_EXTRA_SEC = float(os.getenv("PREVALIDATE_AI_EXTRA_SEC", "60") or 60)


def _pv_ai_fix(job_id: str, product_data: dict, data: dict, results: list, dispatcher, rc, prior_calls: int = 0) -> tuple:
    """Y8(오너 2026-10-13) — 보류 사유 AI 자동수정: 고칠 수 있는 보류 → AI(Anthropic 우선) → 적용 → 그 마켓만 다시 사전검증.
    최대 2회전 · 상품당 6회. 잡 결과 `ai_fix`: {state, rounds:[{round, calls, usd, applied, log, markets}], calls, usd, summary}.
    반환 `(results, product_data)`."""
    import time as _time
    from src.services import ai_fix as _af
    from src.ai import llm as _llm
    iid = str(data.get("item_id") or "")
    if not iid:
        return results, product_data
    def _load():
        try:
            return json.loads((_get_owned_item(iid) or {}).get("extra_json") or "{}") or {}
        except Exception:
            return {}
    ex = _load()
    try:                                     # Y11-O: 고정 매핑표로 정한 네이버 카테고리 → 「AI가 고쳤어요 — 카테고리」 줄(AI 호출 없음)
        _rec = _af.record_coupang_rule(product_data, ex, results)
        if _af.record_fixed_category(product_data, ex, results) or _rec:
            from . import collect_history_store as _chs0
            _chs0.update(iid, seller_ids=_seller_identities(), extra_json=json.dumps(ex, ensure_ascii=False))
    except Exception as exc:                                         # noqa: BLE001
        logger.warning("[AI 자동수정] 고정 매핑표 기록 실패 item=%s: %s", iid[:8], exc)
    enabled = os.getenv("PREVALIDATE_AI_FIX", "1") != "0" and _llm.any_ready()
    if not enabled or not _af.plan(product_data, ex, results):
        sm = _af.summary(ex)
        if sm:
            _pv_update(job_id, ai_fix={"state": "done", "rounds": [], "calls": 0, "usd": 0.0, "summary": sm})
        return results, product_data
    t0 = _time.monotonic()
    _pv_update(job_id, ai_fix={"state": "running", "rounds": [], "calls": 0, "usd": 0.0}, ai_extend=_PV_AI_EXTRA_SEC)
    # 같은 잡에서 #886 반려 사유 자동 수정이 이미 한 번 불렀으면 상품당 6회에 센다
    rounds, calls, usd = [], int(prior_calls or 0), 0.0
    from . import collect_history_store as _chs
    for rnd in range(1, _af.MAX_ROUNDS + 1):
        if rnd > 1 and not _af.plan(product_data, ex, results):        # 다시 잰 결과에 고칠 게 남지 않았다
            break
        out = _af.run_round(product_data, ex, results, calls_left=_af.MAX_CALLS - calls)
        calls += out["calls"]
        usd += out["usd"]
        try:
            _chs.update(iid, seller_ids=_seller_identities(), extra_json=json.dumps(ex, ensure_ascii=False))
        except Exception as exc:                                      # noqa: BLE001 — 저장 못 하면 등록이 그 값을 못 본다
            logger.warning("[AI 자동수정] 저장 실패 item=%s: %s", iid[:8], exc)
            out["log"].append("저장 실패 — 적용 취소")
            out["applied"], out["markets"] = [], []
        row = {"round": rnd, "calls": out["calls"], "usd": round(out["usd"], 5), "applied": out["applied"],
               "log": out["log"], "markets": out["markets"], "providers": out["providers"]}
        rounds.append(row)
        logger.info("[AI 자동수정] job=%s item=%s round=%d calls=%d usd=%.5f applied=%s log=%s", job_id[:8], iid[:8], rnd,
                    out["calls"], out["usd"], out["applied"], out["log"])
        _pv_update(job_id, ai_fix={"state": "running", "rounds": rounds, "calls": calls, "usd": round(usd, 5)})
        if not out["applied"]:
            break
        held = [m for m in out["markets"] if any(r.market == m and not r.ok for r in results)]
        if held:
            new = _pv_run_markets(job_id, product_data, held, dispatcher, rc, _time.time() + _PV_MARKET_TIMEOUT_SEC + 1)
            got = {r.market for r in new}
            results = [r for r in results if r.market not in got] + new
            row["after"] = {r.market: ("ok" if r.ok else (r.error_code or "hold")) for r in new}
        if calls >= _af.MAX_CALLS:
            break
    _pv_update(job_id, ai_fix={"state": "done", "rounds": rounds, "calls": calls, "usd": round(usd, 5),
                               "summary": _af.summary(ex)},
               stages={"ai_fix": int((_time.monotonic() - t0) * 1000)})
    return results, product_data


def _pv_transport_fail(market: str, kind: str, why: str) -> dict:
    """전송 실패(시간 초과·예외) — 검증을 **못 한** 것이지 막힌 게 아니다. 화면은 「검증 못 함 — 다시 시도」."""
    from .upload_dispatcher import MARKET_LABELS
    return {"market": market, "market_label": MARKET_LABELS.get(market, market), "ok": False, "hold": False,
            "transport": kind, "error_code": f"prevalidate_{kind}", "message": why, "hint": "", "details": [],
            "fixes": [], "action_url": "", "reach_ok": None, "reach_ms": None, "reach_detail": ""}


def _pv_store():
    from src.db import image_translate_queue_pg as st
    return st


_PV_LOCK = __import__("threading").Lock()


def _pv_update(job_id: str, **kw) -> dict:
    # Z8: 이 잠금 안에서 DB를 두 번 오간다 — 5초 넘게 못 잡으면 잠금 없이 그대로 쓴다(pv_lock_timeout, 막지 않음).
    from src.utils.locks import try_lock
    with try_lock(_PV_LOCK, code="pv_lock_timeout", what="사전검증 잡 결과 저장"):
        st = _pv_store()
        cur = st.state_get(_PV_JOB_KEY + job_id) or {}
        res = dict(cur.get("results") or {})
        res.update(kw.pop("results", {}) or {})
        stg = dict(cur.get("stages") or {})
        stg.update(kw.pop("stages", {}) or {})
        cur.update(kw)
        cur["results"] = res
        cur["stages"] = stg
        st.state_set(_PV_JOB_KEY + job_id, cur)
        return cur


def _pv_start_job(data: dict, markets: list, dispatcher):
    import contextvars as _cv
    import threading as _th
    import uuid as _uuid
    # Z10-C 문지기(인스턴스 합계 420MB)는 잡 안에서 본다 — Y11-O(오너 2026-10-15): 503 「잠시 후 다시 눌러」 대신
    #   사진 그리기가 끝나고 5초 뒤에 재고, 그래도 차 있으면 30초 뒤 한 번 더 스스로 시도한다(`_pv_wait_memory`).
    job_id = _uuid.uuid4().hex
    now = datetime.now(timezone.utc)
    # P0-운영(오너 2026-10-23): 누가 돌리나(`인스턴스:pid`)·어느 일회성 줄이 띄웠나 — 프로세스가 도중에 죽으면 다음 부팅의
    #   `restart_recovery`가 이 잡을 「검증 못 함 — 서버 재시작」으로 닫고, 일회성 줄이 띄운 잡이면 그 줄을 한 번 다시 넣는다.
    from src.services.oneshot_ops import current_row as _oneshot_row
    from src.utils.instance import holder as _holder
    _origin = _oneshot_row()
    _pv_store().state_set(_PV_JOB_KEY + job_id, {
        "state": "running", "owner": _seller_id(), "markets": markets, "results": {}, "auto_translate": None,
        "started_at": now.isoformat(), "started_ts": now.timestamp(),
        "market_timeout": _PV_MARKET_TIMEOUT_SEC, "deadline": _PV_JOB_DEADLINE_SEC, "holder": _holder(),
        "oneshot": {k: v for k, v in (_origin or {}).items() if not str(k).startswith("_")} or None})
    # 요청 컨텍스트(세션 — Z6 오너 자격 판정)를 그대로 잡 스레드로 넘긴다(Flask 3은 contextvars).
    _th.Thread(target=_cv.copy_context().run, args=(_pv_job, job_id, data, markets, dispatcher), daemon=True).start()
    return jsonify({"ok": True, "job_id": job_id, "markets": markets,
                    "poll": f"/seller/collect/prevalidate/job/{job_id}", "poll_sec": 3}), 202


def _pv_run_markets(job_id: str, product_data: dict, markets: list, dispatcher, rc, deadline_ts: float) -> list:
    """마켓마다 따로·동시에. 마켓당 12초(전체 마감 안에서). 도착하는 대로 저장 — 화면이 순서대로 그린다."""
    import concurrent.futures as _cf
    import contextvars as _cv
    import copy as _copy
    import time as _time
    from src.utils import stall_guard as _sg
    from src.utils import prevalidate_memory as _pvm
    _probe = _pvm.begin()
    done_results = []

    def _one(m, pd):
        # Z9: 마켓별 스레드도 스톨 감시(10초) — 어느 마켓·어느 줄에서 멈췄는지 스택이 남게
        _sg.begin(f"pv_market:{m}:{job_id[:8]}")
        t0 = _time.monotonic()
        _sample = _probe.start(m) if _probe is not None else None
        _status = "error"
        try:
            rs = dispatcher.prevalidate(pd, [m])
            _status = "returned"
            return rs, int((_time.monotonic() - t0) * 1000)
        finally:
            if _probe is not None:
                _probe.finish(_sample, _status)
            _sg.end()

    ex = _cf.ThreadPoolExecutor(max_workers=max(1, len(markets)))
    futs = {ex.submit(_cv.copy_context().run, _one, m, _copy.deepcopy(product_data)): m for m in markets}
    wait_for = max(0.1, min(_PV_MARKET_TIMEOUT_SEC, deadline_ts - _time.time()))
    try:
        for fut in _cf.as_completed(futs, timeout=wait_for):
            m = futs[fut]
            try:
                rs, ms = fut.result()
                r = (rs or [])[0]
                r.market = m
                done_results.append(r)
                row = _pv_dict(r, rc)
                row["ms"] = ms
                _pv_update(job_id, results={m: row}, stages={f"market:{m}": ms})
                logger.info("[PV] job=%s market=%s ms=%d code=%s", job_id[:8], m, ms, r.error_code or "ok")
            except Exception as exc:                             # noqa: BLE001 — 그 마켓만
                logger.warning("[사전검증 잡] %s %s 예외: %s", job_id[:8], m, exc)
                _pv_update(job_id, results={m: _pv_transport_fail(m, "error", _for_seller(_PV_FAIL_SELLER, f"검증 못 함 — {type(exc).__name__}: {str(exc)[:120]}"))})
    except _cf.TimeoutError:
        pass
    orphans = 0
    for fut, m in futs.items():
        if not fut.done():
            # Y14(운영 10-21 08:01 우주대행 12초 초과): 시간이 넘은 마켓 스레드는 잡이 끝난 뒤에도 돈다(취소 못 함) — 상품 몸통 사본을
            #   쥔 채로. 잡 끝 반환은 그보다 먼저라 그 힙은 돌려줄 기회가 없었다 → 그 스레드가 끝나는 순간 한 번 더 반환한다.
            orphans += 1
            fut.add_done_callback(lambda _f, _m=m: _pv_orphan_done(job_id, _m))
            _pv_update(job_id, results={m: _pv_transport_fail(
                m, "timeout", f"검증 못 함 — {int(_PV_MARKET_TIMEOUT_SEC)}초 안에 답이 없었어요")})
    ex.shutdown(wait=False, cancel_futures=True)
    if orphans:
        _pv_update(job_id, stages={"orphans": orphans})
    _pvm.record(_probe, job_id)
    return done_results


def _th_count() -> int:
    import threading as _threading
    return _threading.active_count()


def _pv_orphan_done(job_id: str, market: str) -> None:
    """시간이 넘어 잡보다 늦게 끝난 마켓 스레드 — 끝나는 자리에서 반환(gc+malloc_trim) · 한 줄."""
    from src.utils import rss as _rss
    try:
        before, after = _rss.release("pv_orphan")
        logger.info("[PV] job=%s market=%s 늦게 끝난 마켓 스레드 — 반환 %s→%sMB", job_id[:8], market, before, after)
    except Exception:                                            # noqa: BLE001
        pass


def _pv_rep_check_followup(job_id: str, product_data: dict, results: list, rc, deadline_ts: float, dispatcher) -> None:
    """Z9 — 대표 사진 글자 판정을 기다리지 않고 낸 쿠팡 줄을, 판정이 끝나면 **다시 재서** 갈아 끼운다(잡 마감 안에서).

    판정은 백그라운드(`coupang_image_check.start_check`) — 끝나면 캐시에 있어 다시 재는 데 OCR을 안 부른다.
    마감까지 안 끝나면 「대기 중」 줄 그대로 둔다(보류 아님 — 등록은 막지 않는다).
    """
    import time as _time
    from src.services import coupang_image_check as _cic
    pend = [r.market for r in results if getattr(r, "rep_pending", False)]
    if not pend:
        return
    reps = [_cic.rep_url(product_data, m) for m in pend]
    t0 = _time.monotonic()
    if _cic.wait_done(reps, until_ts=deadline_ts - 2):
        _pv_run_markets(job_id, product_data, pend, dispatcher, rc, deadline_ts)
    _pv_update(job_id, stages={"rep_check_wait": int((_time.monotonic() - t0) * 1000)})


def _pv_perf_now() -> dict:
    """잡 시작·끝에서 같은 g의 누적 계측을 떠서 **차이**를 잡 한 줄에 싣는다(요청 로그는 202로 이미 찍혔다)."""
    try:
        from src.utils.perf import perf_snapshot, perf_counts, perf_external_ms_by_host
        return {"seg": perf_snapshot(), "cnt": perf_counts(), "host": perf_external_ms_by_host()}
    except Exception:
        return {"seg": {}, "cnt": {}, "host": {}}


def _pv_perf_diff(a: dict, b: dict) -> dict:
    seg = {k: round(float(b["seg"].get(k, 0) or 0) - float(a["seg"].get(k, 0) or 0), 1)
           for k in ("db", "db_connect", "external") if b["seg"].get(k)}
    host = {}
    for h, (ms, n) in (b.get("host") or {}).items():
        ms0, n0 = (a.get("host") or {}).get(h) or (0.0, 0)
        if n - n0:
            host[h] = [round(ms - ms0, 1), n - n0]
    cnt = {k: int(b["cnt"].get(k, 0) or 0) - int(a["cnt"].get(k, 0) or 0)
           for k in ("db_query", "db_conn", "external_call") if b["cnt"].get(k)}
    return {"segments_ms": seg, "counts": cnt, "external_ms_by_host": host}


def _pv_record_ship(job_id, product_data, markets) -> None:
    """Y15(오너 야간 「아침 표 — 운임 비율」): 마켓마다 배송비 추정(상태·비율·운임·판매가)을 잡 기록 `ship`에 남긴다.
    보류가 없을 때도 비율이 남아 「35% 아래였나 · 계산을 못 했나」를 기록으로 가린다. 화면·판정은 그대로(기록만)."""
    try:
        from .shipping_ratio import estimate as _ship_est
        out = {}
        for m in markets or []:
            if str(m).split(":")[0] not in ("coupang", "smartstore", "elevenst"):
                continue
            # 판매가 분모는 수수료가 기준 마켓 이름(`coupang`·`smartstore`)으로 잡힌다 — 계정 마켓(`coupang:gogane`)을 그대로
            #   넘기면 「판매수수료율이 없습니다」로 0이 돼 보류 판정(44%)과 기록(「판매가를 못 내」)이 갈렸다(운영 10-21 15:50).
            e = _ship_est(product_data, str(product_data.get("seller_id") or ""), str(m).split(":")[0]) or {}
            out[m] = {k: e.get(k) for k in ("state", "ratio_pct", "ship_krw", "sell_krw", "line") if e.get(k) is not None}
        if out:
            _pv_update(job_id, ship=out)
    except Exception as exc:                                     # noqa: BLE001 — 기록 실패가 사전검증을 막지 않는다
        logger.debug("[사전검증] 운임 기록 실패: %s", exc)


def _pv_registered_rows(item_id, markets) -> dict:
    """M8-7 — 이번 사전검증 대상 중 **이미 등록 기록이 있는 마켓**의 카드 줄 `{market: row}`. 마켓에 묻지 않는다(DB만).
    `ok=False`라 업로드 버튼(통과 마켓만)에서 빠진다. 다시 올리려면 마켓 상태 팝업에서 기록을 뺀다."""
    if not item_id or not markets:
        return {}
    try:
        hits = _already_registered(_get_owned_item(str(item_id)), markets)
    except Exception as exc:                                     # noqa: BLE001 — 판정 못 하면 평소대로 잰다(Y7-K 업로드 가드가 남아 있다)
        logger.warning("[사전검증] 등록 기록 확인 실패: %s", exc)
        return {}
    from .upload_dispatcher import MARKET_LABELS
    out = {}
    for h in hits:
        m = h["market"]
        if m in out:                                             # 같은 마켓 2건이면 첫 줄만(번호는 팝업에서 전부)
            continue
        if m not in markets:
            # Y14(10-21 SPORTLINK 실측): 계정 없는 예전 「coupang」 기록 — 어느 계정 것인지 몰라 고른 마켓 줄로 못 바꾼다.
            #   카드에 안 고른 「coupang」 줄이 따로 생기던 것 막음. 업로드 입구 중복 확인(409)이 그대로 잡는다.
            continue
        out[m] = {"market": m, "market_label": MARKET_LABELS.get(m, m), "ok": False, "hold": False,
                  "error_code": "already_registered", "registered_no": h["shown_no"],
                  "message": f"이미 등록됨 {h['shown_no']} · 다시 등록하려면 기록을 빼세요",
                  "hint": "", "details": [], "fixes": ["registered"], "cautions": [], "category": {},
                  "action_url": "", "action_label": "", "reach_ok": None, "reach_ms": None, "reach_detail": "",
                  "rep_pending": False, "ms": 0}
    return out


#: Z10(오너 2026-10-10 22:29~22:35 KST OOM — 네이버 사전검증 1건 +261MB, PC·폰 동시 사전검증 중 512MB 초과 2회):
#:   사전검증 잡은 **프로세스당 동시 1개**(`PREVALIDATE_JOB_CONCURRENCY`). 나머지는 줄을 서고 카드에 「앞 작업이 끝나면 시작」.
_PV_SEM_LOCK = threading.Lock()
_PV_SEM = {"sem": None, "n": 0}


def _pv_semaphore():
    n = max(1, int(os.getenv("PREVALIDATE_JOB_CONCURRENCY", "1") or 1))
    with _PV_SEM_LOCK:
        if _PV_SEM["sem"] is None or _PV_SEM["n"] != n:
            _PV_SEM["sem"], _PV_SEM["n"] = threading.BoundedSemaphore(n), n
        return _PV_SEM["sem"]


_PV_QUEUE_WAIT_SEC = float(os.getenv("PREVALIDATE_QUEUE_WAIT_SEC", "90") or 90)
_PV_RENDER_WAIT_SEC = float(os.getenv("PREVALIDATE_RENDER_WAIT_SEC", "120") or 120)
_PV_MEM_RETRY_SEC = float(os.getenv("PREVALIDATE_MEM_RETRY_SEC", "30") or 30)


def _pv_wait_memory(job_id: str, markets: list) -> tuple:
    """Y11-O(오너 2026-10-15) — 사전검증 시작 전 메모리 문지기. `(시작해도 되나, 인스턴스 MB, 상한 MB)`.

    1) 사진 그리기 워커가 그리는 중(또는 끝난 지 5초 안)이면 끝나고 5초 뒤까지 기다린다(화면: 「사진 그리기가 끝나면 자동으로 시작해요」).
    2) 그다음 인스턴스 합계를 잰다(「지금 RSS」가 아니라 「그리기 끝나고 5초 뒤 RSS」). 상한 이상이면 gc·malloc_trim 후
       30초 기다려 **한 번 더** 잰다(화면: 「메모리 여유가 생기면 30초 뒤 자동으로 다시 시도해요」). 그래도 차 있으면 False.
    기다린 값은 잡 기록 `mem_wait`와 운영 DB `rss:recent`에 남긴다."""
    import gc as _gc
    import time as _time
    from src.utils import render_worker as _rw
    from src.utils import rss as _rss
    info = {"render_wait_sec": 0.0, "render_timeout": False, "first_mb": None, "retry": False, "second_mb": None}
    if _rw.busy():
        _pv_update(job_id, queued=True, queue_note="사진 그리기가 끝나면 자동으로 시작해요(메모리 보호)")
        _rss.log("pv_wait_render", markets=",".join(markets))
        info["render_wait_sec"], info["render_timeout"] = _rw.wait_idle(_PV_RENDER_WAIT_SEC)
    ok, cur, lim = _rss.start_ok()
    info["first_mb"], info["limit_mb"] = cur, lim
    if not ok:
        info["retry"] = True
        _pv_update(job_id, queued=True,
                   queue_note=f"메모리 여유가 생기면 {int(_PV_MEM_RETRY_SEC)}초 뒤 자동으로 다시 시도해요(지금 {cur}MB · 상한 {lim}MB)")
        _rss.log("pv_mem_retry_wait", instance_mb=cur, limit_mb=lim)
        _gc.collect()
        _rw.trim()
        _time.sleep(_PV_MEM_RETRY_SEC)
        if _rw.busy():
            info["render_wait_sec"] += _rw.wait_idle(_PV_RENDER_WAIT_SEC)[0]
        ok, cur, lim = _rss.start_ok()
        info["second_mb"] = cur
    if info["render_wait_sec"] or info["retry"]:
        # 기다린 시간은 이 잡의 60초 마감에 넣지 않는다
        _pv_update(job_id, queued=False, queue_note="", started_ts=_time.time(),
                   started_at=datetime.now(timezone.utc).isoformat(), mem_wait=info)
        _rw.record("pv_start", job=job_id[:8], ok=ok, **info)
    return ok, cur, lim


def _pv_job(job_id: str, data: dict, markets: list, dispatcher) -> None:
    """Z10 — 줄 서기(프로세스당 1개) · 잡 id를 RSS 로그에 · 메모리 상한 넘으면 그 잡만 멈춤 · 끝나면 gc.
    Z10-C: 상한은 **인스턴스 합계**(시작 420 · 중단 460MB — `rss.start_ok`/`rss.guard`)."""
    import gc as _gc
    import time as _time
    from src.utils import rss as _rss
    tok = _rss.JOB.set(job_id)
    sem = _pv_semaphore()
    try:
        if not sem.acquire(blocking=False):
            _pv_update(job_id, queued=True, queue_note="앞 사전검증이 끝나면 시작해요(메모리 보호 — 한 번에 하나씩)")
            _rss.log("pv_queued", markets=",".join(markets))
            if not sem.acquire(timeout=_PV_QUEUE_WAIT_SEC):
                _pv_update(job_id, state="done", queued=False, results={
                    m: _pv_transport_fail(m, "busy", f"검증 못 함 — 앞 사전검증이 {int(_PV_QUEUE_WAIT_SEC)}초 넘게 걸려 시작하지 못했어요(다시 눌러 주세요)")
                    for m in markets})
                return
            # 기다린 시간은 이 잡의 60초 마감에 넣지 않는다
            _pv_update(job_id, queued=False, queue_note="", started_ts=_time.time(),
                       started_at=datetime.now(timezone.utc).isoformat())
        # Z10-C 문지기 + Y11-O: 사진 그리기 중이면 끝나고 5초 뒤까지 기다렸다 재고, 차 있으면 30초 뒤 한 번 더(스스로).
        _ok_mem, _cur_mb, _lim_mb = _pv_wait_memory(job_id, markets)
        if not _ok_mem:
            _rss.log("pv_refused_memory", instance_mb=_cur_mb, limit_mb=_lim_mb)
            _pv_update(job_id, state="done", queued=False, queue_note="", results={
                m: _pv_transport_fail(m, "memory", f"검증 못 함 — 메모리 여유가 없어요(인스턴스 {_cur_mb}MB · 상한 {_lim_mb}MB, "
                                                   "30초 뒤 다시 재도 같았어요) — 사진 번역·다듬기가 끝난 뒤 다시 눌러 주세요")
                for m in markets})
            sem.release()                                                # 잡은 시작하지 않았다 — 자리를 바로 돌려준다
            return
        from src.db import pg as _pg
        _rel = None
        _mp0 = None
        try:
            # Z9 후속 계약: 잡 전체(본문 + 끝 기록)가 DB 연결 1개 — 끝 기록(rss)도 같은 범위 안에서(중첩 job_conn은 바깥 것을 쓴다)
            with _pg.job_conn():
                r0, _p0 = _rss.log("pv_job_start", markets=",".join(markets))
                # Y15(오너 순찰 32 「측정만」): 잡 앞·뒤 gc 객체 type별 증가 · 모듈 수준 캐시 크기 — 바닥 상승의 주인을 가린다
                from src.utils import memprobe as _memp
                _mp0 = _memp.before()
                # Z10-B: 200ms 샘플러 — 단계 경계 사이 순간 피크(이 구간, 프로세스 전체)와 그 순간 스레드별 프레임
                from src.utils import rss_sampler as _smp
                with _smp.watch("pv_job", job=job_id) as _w:
                    try:
                        _pv_job_body(job_id, data, markets, dispatcher)
                    finally:
                        _gc.collect()
                r1, p1 = _rss.log("pv_job_end", markets=",".join(markets))
                # Y14(운영 10-21 08:00~08:10): 잡 4개가 **차례로** 돌았는데(세마포어 1) 잡마다 프로세스 바닥이 170→204→266→313MB로
                #   올라 유휴 442MB에서 안 내려왔다. 반환(gc+malloc_trim)을 잡 몸통 끝이 아니라 **여기** — 몸통이 어떻게 끝나든 —
                #   에서 하고, 전·후 MB와 살아 있는 스레드 수를 같이 남긴다(다음엔 「반환이 안 먹었나 / 남은 스레드가 쥐었나」를 가린다).
                _rel = _rss.release("prevalidate")
                if r0 >= 0 and r1 >= 0:
                    _pv_update(job_id, rss={"start_mb": r0, "end_mb": r1, "delta_mb": r1 - r0, "peak_mb": _w["peak"],
                                            "peak_at_ms": _w["peak_at"], "hwm_mb": p1,
                                            "instance_base_mb": _w.get("inst_base"), "instance_peak_mb": _w.get("inst_peak")})
                from src.utils import render_worker as _rw                    # Y11-O: 로그를 못 볼 때 보고용(운영 DB rss:recent)
                _rw.record("pv_job", job=job_id[:8], markets=",".join(markets), base_mb=_w.get("base"), peak_mb=_w["peak"],
                           inst_base_mb=_w.get("inst_base"), inst_peak_mb=_w.get("inst_peak"), over=bool(_w.get("over")),
                           rel_before_mb=_rel[0], rel_after_mb=_rel[1], threads=_th_count(),
                           orphans=int(((_pv_store().state_get(_PV_JOB_KEY + job_id) or {}).get("stages") or {}).get("orphans") or 0))
        finally:
            if _rel is None:
                _rss.release("prevalidate:fail")                     # 몸통·끝 기록이 예외로 끝나도 반환은 한다
            sem.release()
        # Y15 측정(순찰 32): 잡 앞·뒤 gc type 증가 · 모듈 캐시 — 세마포어를 **놓은 뒤**(다음 잡이 측정 시간만큼 기다리지 않게) 따로 한 줄
        try:
            from src.utils import memprobe as _memp
            _mpo = _memp.after(_mp0) if _mp0 is not None else {}
            if _mpo:
                from src.utils import render_worker as _rw2
                _rw2.record("pv_mem", job=job_id[:8], **_mpo)
        except Exception as exc:                                         # noqa: BLE001 — 측정 실패는 잡과 무관
            logger.debug("[사전검증] 메모리 측정 실패: %s", exc)
    finally:
        _rss.JOB.reset(tok)


def _pv_job_body(job_id: str, data: dict, markets: list, dispatcher) -> None:
    """Z9 후속(오너 2026-10-09 13:31 KST 실측 — 잡 한 번에 연결 19회·합 385ms): 잡 전체가 DB 연결 1개를 함께 쓴다.

    마켓별 스레드도 물려받는다(차례로). 요청 풀과는 섞지 않는다 — `pg.job_conn` 주석.
    """
    from src.db import pg as _pg
    from src.utils import rss as _rss
    with _pg.job_conn():
        import time as _time
        from . import market_credentials as mc
        from src.utils import stall_guard as _sg
        t_job = _time.monotonic()
        p0 = _pv_perf_now()                                          # 잡 연결을 여는 첫 읽기보다 먼저 — db_connect가 잡 줄에 실리게
        st0 = (_pv_store().state_get(_PV_JOB_KEY + job_id) or {})
        deadline_ts = float(st0.get("started_ts") or _time.time()) + _PV_JOB_DEADLINE_SEC
        _sg.begin(f"pv_job:{job_id[:8]}")                            # Z9: 잡 스레드도 10초 스톨 감시
        try:
            t0 = _time.monotonic()
            _pv_auto_image_edit(job_id, data)                          # Y11-E: 자동 지우기 없음 — 색 덩어리 옛 편집본만 빼기(이미지 배열을 만들기 전에)
            product_data, rc = _pv_prepare(data, dict(data.get("product") or {}))
            # Y11-P(오너 2026-10-15): 마켓에 나갈 글자(상세 — 탭 라벨·남의 글 빼기 + 남은 한자 번역)는 등록과 **같은 함수**로 먼저.
            #   예전엔 쿠팡 사전검증이 화면이 보낸 원문 상세를 그대로 재서 「원문 남은 칸」으로 멈췄다(등록 빌더는 한자 줄을 뺐다).
            try:
                from .upload_dispatcher import apply_outbound_text as _aot
                with _rss.span("outbound_text"):
                    product_data = _aot(product_data)
                # Y11-Q: 상세에 옮길 원문이 있었고 이미 쿠팡에 등록된 상품이면 등록본 상세도 갱신(백그라운드 · 같은 상세는 1회) —
                #   번역이 아직 실패면 보내지 않고 「번역 대기」 큐(크론이 번역된 뒤 보낸다)
                if (data.get("item_id") and (int(product_data.get("detail_auto_translated") or 0)
                                             or int(product_data.get("detail_translate_failed") or 0))):
                    _kick_coupang_detail_refresh(str(data["item_id"]))
            except Exception as exc:                                  # noqa: BLE001 — 정리 실패는 원래 값으로 잰다
                logger.warning("[사전검증] 나갈 글자 정리 실패(원래 값): %s", exc)
            _pv_update(job_id, stages={"prepare": int((_time.monotonic() - t0) * 1000)})
            # Y10: 리스크 게이트 — 카드 「위험 n건」. 결정 안 된 보류·차단이 있으면 AI(상세 초안·반려 자동 수정·Y8)는
            #   **유저가 고른 뒤에** 돈다(오너: 게이트가 먼저, AI는 「빼고 등록」 뒤에만 상품명·본문을 다시 쓴다).
            from src.services import risk_gate as _rgate
            _risk = product_data.get("_risk") if isinstance(product_data.get("_risk"), dict) else None
            _risk_open = bool(_risk and _rgate.holds(_risk))
            if _risk and (_risk.get("hits") or _risk.get("waiting") or _risk.get("skip")):
                _pv_update(job_id, risk=dict(_rgate.card(_risk), ai_waits=_risk_open))
            if product_data.get("_quality"):                            # 순찰 106-B 「등록 품질」(주의)
                _pv_update(job_id, quality=product_data["_quality"])
            # 순찰 106-C: 등록 전 AI 검수(상품당 1회 · 마켓 검증과 나란히 돈다 · 끝나기 전에 합친다)
            _air = _pv_ai_review_start(job_id, product_data, str(data["item_id"])) if data.get("item_id") else None
            # Y9: 상세 사진 번역이 아직이면 카드에 「상세 사진 번역 중 n/28」(보류 아님 — 끝나면 번역본으로 나간다)
            _dtp = product_data.get("detail_translate_progress") or {}
            if _dtp.get("pending"):
                _pv_update(job_id, detail_translate=_dtp)
            # M8-7(오너 2026-10-10): 이미 등록 기록이 있는 마켓은 **재지 않고** 「이미 등록됨 {번호}」 — 업로드 버튼에서 빠진다
            #   (통과가 아니다). Y7-K 업로드 가드(409 needs_dup_confirm)는 그대로 — 2중.
            reg = _pv_registered_rows(data.get("item_id"), markets)
            if reg:
                _pv_update(job_id, results=reg)
                markets = [m for m in markets if m not in reg]
            # Y15 P0-1(오너 2026-10-23): 이 잡이 오너 서버 자격을 볼 수 있었나 — 갈래 이름만(값 없음). 잡 스레드 안에서 잰다.
            _shr = {"session": mc.fallback_reason(), "owner": mc.seller_shared_reason(_seller_id()) or "not_shared"}
            with mc.seller_market_env(_seller_id(), markets):
                _shr["isolated"] = mc.isolation_active()
                _pv_update(job_id, shared_reason=_shr)
                # Y7-J: 네이버로 나가는데 셀러 글이 없으면(초안이 없거나 옛 형식) 마켓 검증 **전에** 초안부터 — 본문 = 사진 위 · 글 아래
                if data.get("item_id") and not _risk_open and (_pv_needs_auto_text(product_data, markets)
                                                               or _pv_claim_refill_needed(product_data)):
                    t0 = _time.monotonic()
                    _pv_update(job_id, auto_detail={"status": "running"})
                    with _rss.span("ai_draft"):
                        _ad0, product_data = _pv_auto_detail(product_data, data, [], force=True)
                    if _ad0 is not None:
                        _pv_update(job_id, auto_detail=_ad0, stages={"auto_detail": int((_time.monotonic() - t0) * 1000)})
                t0 = _time.monotonic()
                _rss.guard("naver_detail_prewarm")
                with _rss.span("naver_detail_prewarm"):
                    _warm = _pv_prewarm_naver_detail(product_data, markets)
                if _warm:
                    _pv_update(job_id, stages={"naver_detail_cdn": int((_time.monotonic() - t0) * 1000)})
                # Y15(운영 10-22 — 잡 4개가 「12초 안에 답이 없었어요」): 준비(상세 초안 6~13초 · 네이버 상세 CDN 18~58초)가
                #   잡 마감(60초)을 다 쓰면 마켓 창이 0.1초로 줄어 4곳 모두 「검증 못 함」이었다(쿠팡은 CDN과 무관한데도).
                #   미리 올리기는 마켓 창 **밖** 일이다(Y7-G) — 마켓 창 12초는 늘 지킨다.
                deadline_ts = max(deadline_ts, _time.time() + _PV_MARKET_TIMEOUT_SEC + 1)
                results = _pv_run_markets(job_id, product_data, markets, dispatcher, rc, deadline_ts)
                _pv_record_ship(job_id, product_data, markets)
                t0 = _time.monotonic()
                _auto, product_data = _pv_auto_translate(product_data, data, results)
                if _auto is not None:
                    _pv_update(job_id, auto_translate=_auto, stages={"auto_translate": int((_time.monotonic() - t0) * 1000)})
                    held = [r.market for r in results if r.hold and "translate" in (getattr(r, "fixes", None) or [])]
                    if held and _time.time() < deadline_ts - 1 and _auto.get("status") in ("done", "queued", "failed"):
                        # 다음 단계(상세 초안·반려 자동 수정)가 **다시 잰 판정**을 보게 results 를 갈아 끼운다
                        results = [r for r in results if r.market not in held] + \
                            _pv_run_markets(job_id, product_data, held, dispatcher, rc, deadline_ts)
                # Y7-G: 네이버 「상세 본문 비어 있음」 보류 → 상세 초안 자동 생성 → 그 마켓만 다시 잰다
                t0 = _time.monotonic()
                if data.get("item_id") and any(r.hold and "detail_blank" in (getattr(r, "fixes", None) or []) for r in results):
                    _pv_update(job_id, auto_detail={"status": "running"})       # 카드: 「상세 초안을 만드는 중…」
                _ad, product_data = (None, product_data) if _risk_open else _pv_auto_detail(product_data, data, results)
                if _ad is not None:
                    _pv_update(job_id, auto_detail=_ad, stages={"auto_detail": int((_time.monotonic() - t0) * 1000)})
                    held = [r.market for r in results if r.hold and "detail_blank" in (getattr(r, "fixes", None) or [])]
                    if held and _ad.get("status") == "done" and _time.time() < deadline_ts - 1:
                        results = [r for r in results if r.market not in held] + \
                            _pv_run_markets(job_id, product_data, held, dispatcher, rc, deadline_ts)
                # 반려 사유 자동 수정(오너 2026-10-13): 글자로 풀 보류(표시광고 문구·상품명 원문·지난 반려 사유) → Claude → 그 마켓만 다시 잰다
                t0 = _time.monotonic()
                _af, product_data, _af_markets = (None, product_data, []) if _risk_open else \
                    _pv_auto_fix(job_id, product_data, data, results, deadline_ts)
                if _af is not None:
                    _pv_update(job_id, auto_fix=_af, stages={"auto_fix": int((_time.monotonic() - t0) * 1000)})
                    if _af_markets and _time.time() < deadline_ts - 1:
                        results = [r for r in results if r.market not in _af_markets] + \
                            _pv_run_markets(job_id, product_data, _af_markets, dispatcher, rc, deadline_ts)
                # Y8: 남은 보류 중 AI가 고칠 수 있는 것 → AI → 적용 → 그 마켓만 다시(최대 2회전·6회)
                if not _risk_open:
                    with _rss.span("ai_fix"):
                        results, product_data = _pv_ai_fix(job_id, product_data, data, results, dispatcher, rc,
                                                           prior_calls=int(bool(_af and _af.get("status") in ("done", "nochange", "failed"))))
                _pv_rep_check_followup(job_id, product_data, results, rc, deadline_ts, dispatcher)
        except _rss.MemoryCapExceeded as exc:
            # Z10: 메모리 상한 — **이 잡만** 멈춘다(워커·다른 요청은 산다). 카드에 원문과 다음 행동.
            logger.warning("[사전검증 잡] %s 메모리 상한: %s", job_id[:8], exc)
            cur = _pv_store().state_get(_PV_JOB_KEY + job_id) or {}
            n_img = len(product_data.get("detail_images") or []) if isinstance(locals().get("product_data"), dict) else 0
            missing = {m: _pv_transport_fail(m, "memory_cap", f"검증 못 함 — {exc} · 상세 사진 {n_img}장 중 몇 장을 빼고 다시 눌러 주세요")
                       for m in markets if m not in (cur.get("results") or {})}
            _pv_update(job_id, results=missing, error=str(exc)[:200])
        except Exception as exc:                                     # noqa: BLE001 — 잡은 죽지 않는다
            logger.warning("[사전검증 잡] %s 실패: %s", job_id[:8], exc)
            cur = _pv_store().state_get(_PV_JOB_KEY + job_id) or {}
            missing = {m: _pv_transport_fail(m, "error", _for_seller(_PV_FAIL_SELLER, f"검증 못 함 — {type(exc).__name__}"))
                       for m in markets if m not in (cur.get("results") or {})}
            _pv_update(job_id, results=missing, error=_for_seller(
                "사전검증을 끝내지 못했어요. 잠시 뒤 다시 확인해 주세요.", f"{type(exc).__name__}: {str(exc)[:160]}"))
        finally:
            _sg.end()
        _pv_ai_review_finish(job_id, locals().get("_air"), deadline_ts)
        elapsed = int((_time.monotonic() - t_job) * 1000)
        perf = _pv_perf_diff(p0, _pv_perf_now())
        cur = _pv_update(job_id, state="done", finished_at=datetime.now(timezone.utc).isoformat(),
                         elapsed_ms=elapsed, perf=perf)
        _pv_mark_ready(data, markets, cur, job_id)
        _push_prevalidate_hold(cur, data.get("item_id"))
        # Z9: 잡 한 줄 — 요청 로그(slow_request)는 202로 이미 찍혀 이 시간이 어디에도 안 남는다.
        logger.info("[PV] job=%s done elapsed_ms=%d markets=%s stages=%s perf=%s", job_id[:8], elapsed, markets,
                    json.dumps(cur.get("stages") or {}, ensure_ascii=False), json.dumps(perf, ensure_ascii=False))
        # 반환(`rss.release`)은 바깥 `_pv_job`이 한다 — 몸통이 예외로 끝나도 거치게(Y14 10-21)


def push_hold_text(results: dict) -> tuple:
    """사전검증 결과 → 「보류」 알림 `(제목, 본문)`. 보류(hold)인 마켓이 없으면 ("", "") — 통과·검증 못 함은 알리지 않는다."""
    held = [r for r in (results or {}).values() if isinstance(r, dict) and r.get("hold")]
    if not held:
        return "", ""
    first = str(held[0].get("message") or "").strip()
    names = " · ".join(str(r.get("market_label") or r.get("market") or "마켓") for r in held)
    return "사전검증에서 멈췄어요", (f"{names} — {first}" if first else f"{names} — 눌러서 고칠 곳 보기")[:160]


def _push_prevalidate_hold(cur: dict, item_id) -> None:
    """앱 v1.1 — 사전검증 잡이 **보류**로 끝나면 폰에 알린다(키·기기 없으면 조용히). 판정은 바꾸지 않는다."""
    try:
        title, text = push_hold_text((cur or {}).get("results") or {})
        if not title:
            return
        from src.notifications.apns import notify
        iid = str(item_id or "")
        notify(str((cur or {}).get("owner") or ""), title, text,
               f"/seller/m/item/{iid}" if iid else "/seller/collect/history")
    except Exception as exc:                                      # noqa: BLE001
        logger.warning("[apns] 사전검증 알림 준비 실패: %s", exc)


def _pv_ai_review_start(job_id: str, product_data: dict, item_id: str):
    """순찰 106-C — 저장된 검수가 있으면 카드에 바로(다시 안 부른다), 없으면 따로 도는 스레드 `(thread, box)`. 실패해도 잡은 그대로."""
    import contextvars as _cv
    import threading as _th
    from src.services import ai_review as _ar
    try:
        ex = json.loads((_get_owned_item(item_id) or {}).get("extra_json") or "{}") or {}
    except Exception:                                            # noqa: BLE001
        return None
    have = _ar.cached(ex)
    if have:
        _pv_update(job_id, ai_review=_ar.card(dict(have, cached=True), ex))
        return None
    if not _ar.enabled():
        return None
    box: dict = {}
    pd = dict(product_data)
    sids = _seller_identities()

    def _run():
        try:
            rv = _ar.run(pd, ex)
        except Exception as exc:                                 # noqa: BLE001 — 검수 실패는 등록을 막지 않는다
            rv = {"status": "failed", "lines": [], "why": f"{type(exc).__name__}"}
        box["r"] = rv
        box["ex"] = ex
        if rv.get("status") != "done":
            return
        try:
            from . import collect_history_store as _chs
            _chs.merge_extra(item_id, lambda f: f.__setitem__(_ar.KEY, rv), seller_ids=sids)
        except Exception as exc:                                 # noqa: BLE001
            logger.warning("[AI 검수] 저장 실패 item=%s: %s", item_id[:8], exc)
        try:                                                     # 가족(FAMILY_EMAILS) 상품이면 오너 텔레그램 한 번(처음 검수 때만)
            from .market_pick import session_identity
            from .market_credentials import seller_shared_reason
            if seller_shared_reason(session_identity()) == "FAMILY_EMAILS":
                from src.notifications.telegram import send_telegram
                send_telegram(_ar.telegram_text(pd.get("title_ko") or pd.get("title") or "", item_id, rv), urgency="info")
        except Exception as exc:                                 # noqa: BLE001
            logger.warning("[AI 검수] 텔레그램 실패 item=%s: %s", item_id[:8], exc)

    t = _th.Thread(target=_cv.copy_context().run, args=(_run,), daemon=True, name="pv-ai-review")
    t.start()
    return t, box


def _pv_ai_review_finish(job_id: str, handle, deadline_ts: float) -> None:
    """잡을 닫기 전에 검수 스레드를 잠깐 기다린다(최대 15초 · 마감 넘기지 않게). 아직이면 「검수 중 — 다음 사전검증에서」."""
    import time as _time
    if not handle:
        return
    from src.services import ai_review as _ar
    t, box = handle
    try:
        t.join(timeout=max(0.0, min(15.0, deadline_ts + 10 - _time.time())))
        r = box.get("r") or {"status": "running", "lines": [], "why": "AI 검수가 아직이에요 — 다음 사전검증 때 보여요"}
        _pv_update(job_id, ai_review=_ar.card(r, box.get("ex")))
    except Exception as exc:                                     # noqa: BLE001
        logger.warning("[AI 검수] 카드 실패 job=%s: %s", job_id[:8], exc)


def _pv_mark_ready(data: dict, markets: list, cur: dict, job_id: str) -> None:
    """Y13-C 4(오너 2026-10-18 「BLACKHOLES 통과면 드로어에 등록 준비 완료 — 오너는 등록 버튼만」): 사전검증이 끝나면 상품 기록에
    `pv_ready` = {ok(고른 마켓 **전부** 통과), markets, at, job}. 하나라도 보류·실패면 ok=False(지난 「준비 완료」를 지운다).
    편집 저장(`collect_preview_save`)이 지운다. 이 칸만 덧대 저장(`merge_extra`)."""
    iid = str((data or {}).get("item_id") or "")
    if not iid or not markets:
        return
    res = (cur or {}).get("results") or {}
    ok = all(isinstance(res.get(m), dict) and res[m].get("ok") for m in markets)
    rec = {"ok": bool(ok), "markets": list(markets), "at": datetime.now(timezone.utc).isoformat(), "job": job_id,
           "held": [m for m in markets if not (isinstance(res.get(m), dict) and res[m].get("ok"))]}

    def _put(fresh):
        # Y13-D 1(오너 2026-10-18 피샹리): 원래 대표가 자동으로 빠졌는데 오너가 아직 안 정했으면 「준비 완료」가 아니다 —
        #   마켓은 다 통과(ok)해도 `pending`에 그 줄. 「사진 편집」·「넘김」으로 정하면 드로어가 바로 「준비 완료」(pv_ready_view가 다시 잰다)
        from .attention import rep_auto_line
        line = rep_auto_line(fresh)
        fresh["pv_ready"] = dict(rec, pending=[line] if line else [])
    try:
        from . import collect_history_store as _chs
        _chs.merge_extra(iid, _put, seller_ids=_seller_identities())
    except Exception as exc:                                     # noqa: BLE001 — 표시용 칸 — 잡 결과는 그대로
        logger.warning("[사전검증 잡] %s 등록 준비 표시 저장 실패: %s", job_id[:8], exc)


def pv_ready_view(extra: dict) -> dict:
    """드로어 한 줄 — 「등록 준비 완료 · 쿠팡 2 · 스마트스토어 2 통과(10-18 17:20)」. 준비 아님이면 {}."""
    r = (extra or {}).get("pv_ready") if isinstance((extra or {}).get("pv_ready"), dict) else {}
    if not r.get("ok"):
        return {}
    from collections import Counter
    c = Counter(str(m).split(":")[0] for m in r.get("markets") or [])
    names = {"coupang": "쿠팡", "smartstore": "스마트스토어", "elevenst": "11번가", "shopify": "쇼피파이", "woocommerce": "WooCommerce"}
    parts = [f"{names.get(k, k)} {n}" if n > 1 else names.get(k, k) for k, n in c.items()]
    # Y13-D 1: 오너가 정할 것(자동으로 빠진 원래 대표)이 남았으면 「준비 완료」 대신 「등록 전 확인」 — 지금 extra로 다시 잰다
    try:
        from .attention import rep_auto_line
        pending = [rep_auto_line(extra)] if rep_auto_line(extra) else []
    except Exception:                                            # noqa: BLE001 — 못 재면 기록된 값
        pending = [p for p in r.get("pending") or [] if p]
    return {"line": " · ".join(parts), "at": r.get("at") or "", "n": len(r.get("markets") or []), "pending": pending}


@bp.get("/collect/prevalidate/job/<job_id>")
def collect_prevalidate_job(job_id: str):
    """비동기 사전검증 결과 — 마켓별로 도착한 것부터. 전체 마감이 지났는데 끝나지 않았으면 남은 마켓은 「검증 못 함」."""
    import time as _time
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    cur = _pv_store().state_get(_PV_JOB_KEY + str(job_id)[:64]) or {}
    if not cur or str(cur.get("owner") or "") != _seller_id():
        return jsonify({"ok": False, "error": "검증 작업을 찾지 못했어요 — 사전검증을 다시 눌러 주세요."}), 404
    markets = list(cur.get("markets") or [])
    # Z10: 줄 서 있는 잡은 마감을 세지 않는다(시작하면 started_ts를 다시 적는다) — 줄 대기 상한은 잡 쪽(_PV_QUEUE_WAIT_SEC)
    if cur.get("state") == "running" and not cur.get("queued") and \
            _time.time() > float(cur.get("started_ts") or 0) + _PV_JOB_DEADLINE_SEC + float(cur.get("ai_extend") or 0) + 5:
        miss = {m: _pv_transport_fail(m, "timeout", f"검증 못 함 — {int(_PV_JOB_DEADLINE_SEC)}초 안에 끝나지 않았어요")
                for m in markets if m not in (cur.get("results") or {})}
        cur = _pv_update(str(job_id), results=miss, state="done")
    res = cur.get("results") or {}
    rows = [res[m] for m in markets if m in res]
    return jsonify({"ok": True, "state": cur.get("state"), "results": rows,
                    "pending": [m for m in markets if m not in res],
                    "auto_translate": cur.get("auto_translate"), "auto_detail": cur.get("auto_detail"),
                    "auto_fix": cur.get("auto_fix"),                                          # 반려 사유 자동 수정
                    "ai_fix": cur.get("ai_fix"),                                                      # Y8
                    "risk": cur.get("risk"),                                                          # Y10 위험 블록
                    "quality": cur.get("quality"),                                                    # 순찰 106-B 등록 품질
                    "ai_review": cur.get("ai_review"),                                                # 순찰 106-C AI 검수(접힌 줄)
                    "image_edit": cur.get("image_edit"),                                              # Y11 자동 판촉 지우기
                    "detail_translate": cur.get("detail_translate"),                                  # Y9
                    "queued": bool(cur.get("queued")), "queue_note": cur.get("queue_note") or "",   # Z10: 줄 서는 중
                    "rss": cur.get("rss") or {},
                    "error": cur.get("error") or ""})


@bp.post("/collect/<item_id>/quality-fix")
def collect_quality_fix(item_id: str):
    """순찰 106-B 「등록 품질」 「자동 수정」 — 규칙으로 고칠 것은 규칙, 옵션 값 한자는 Y8 AI 경로(같은 검사·되돌리기).
    고친 값은 수집 기록에 저장 → 화면이 저장본으로 사전검증을 다시 돈다. 의류 대형화물(무게·크기)은 사람이 고친다."""
    item, ex = _image_edit_item(item_id)
    if item is None:
        return ex
    from . import collect_history_store as _chs
    from . import listing_quality as _lq
    from .product_builder import build_product
    pd = build_product(item, seller_id=_seller_id())
    from src.services import ai_fix as _aif
    _aif.overlay(pd, ex)
    res = _lq.apply_fixes(ex, pd, ai=bool((request.get_json(silent=True) or {}).get("ai", True)))
    if res["changed"] and not _chs.update(item_id, seller_ids=_seller_identities(),
                                          extra_json=json.dumps(ex, ensure_ascii=False)):
        return jsonify({"ok": False, "error": "고친 값을 저장하지 못했어요 — 다시 눌러 주세요."}), 500
    logger.info("[등록 품질] 자동 수정 item=%s 고침 %d · 남음 %d", item_id[:8], len(res["applied"]), len(res["left"]))
    return jsonify({"ok": True, **res, "fields": {"title_ko": ex.get("title_ko")} if res["changed"] else {},
                    "quality": _lq.card(_lq.checks(ex, pd))})


@bp.post("/collect/<item_id>/ai-review-act")
def collect_ai_review_act(item_id: str):
    """V42-1(오너 2026-10-28 20:08) — AI 검수 항목에 「수락」(상품명이면 바로 고쳐 저장) · 「기각」(기록만). 되돌릴 수 있다(편집 칸)."""
    item, ex = _image_edit_item(item_id)
    if item is None:
        return ex
    from . import collect_history_store as _chs
    from src.services import ai_review as _ar
    body = request.get_json(silent=True) or {}
    res = _ar.decide(ex, body.get("idx", -1), str(body.get("action") or ""), by=_seller_id())
    if not res["ok"]:
        return jsonify({"ok": False, "error": res["why"]}), 400
    if not _chs.update(item_id, seller_ids=_seller_identities(), extra_json=json.dumps(ex, ensure_ascii=False)):
        return jsonify({"ok": False, "error": "저장하지 못했어요 — 다시 눌러 주세요."}), 500
    logger.info("[AI 검수] %s item=%s idx=%s changed=%s", body.get("action"), item_id[:8], body.get("idx"), list(res["changed"]))
    return jsonify({"ok": True, "action": body.get("action"), "fields": res["changed"], "ai_review": _ar.card(ex.get(_ar.KEY), ex)})


def _image_edit_item(item_id: str):
    """Y11 공용 — `(item, extra)` 또는 `(None, 오류 응답)`."""
    from .i18n import tr
    if not _check_auth():
        return None, (jsonify({"ok": False, "error": tr("로그인이 필요합니다.")}), 401)
    item = _get_owned_item(item_id)
    if item is None:
        return None, (jsonify({"ok": False, "error": tr("항목을 찾을 수 없습니다.")}), 404)
    try:
        return item, json.loads(item.get("extra_json") or "{}") or {}
    except Exception:
        return item, {}


def _image_edit_save(item_id: str, ex: dict, resend: bool = True) -> bool:
    """`resend=False` = 나가는 사진은 그대로인 저장(상자·OCR 기록만) — 마켓 갱신 줄을 안 건다(Y12-D: 편집기를 열기만 해도
    쿠팡·네이버로 다시 보내던 길을 막는다)."""
    from . import collect_history_store
    ok = bool(collect_history_store.update(item_id, seller_ids=_seller_identities(), extra_json=json.dumps(ex, ensure_ascii=False)))
    if ok and resend:
        # Y11-V: 사진 편집·버전 고르기로 나갈 사진이 바뀌었다 — 네이버 등록본 본문 다시 보내기 줄(크론 · 판매중일 때만 · 같은 본문 1회)
        from src.services import naver_detail_refresh as _ndr
        _ndr.enqueue_item(item_id, ex, _seller_id())
        from src.services import coupang_detail_refresh as _cdr       # Y11-W: 쿠팡 등록본도(같은 사진이 나간다)
        _cdr.enqueue_item(item_id, ex, _seller_id(), reason="사진 편집")
    return ok


def _image_edit_drop_legacy(item_id: str, item: dict) -> list:
    """Y11-B(오너 2026-10-14 실측): Y11 첫판의 색 덩어리 검출이 의자 등받이·좌판을 「판촉 배지」로 잡아 지웠다.
    그 상자(`c#`)로 만든 편집본은 되돌린다(번역본·원본으로) — 되돌린 장 `[{kind, idx}]`. 실패해도 화면은 그린다."""
    try:
        ex = json.loads(item.get("extra_json") or "{}") or {}
        from src.services import image_edit as _ie
        out = _ie.drop_legacy_edits(ex)
        if out and not _image_edit_save(item_id, ex):
            return []
        return [{"kind": r["kind"], "idx": r["idx"]} for r in out]
    except Exception as exc:                                     # noqa: BLE001
        logger.warning("[사진 편집] 색 덩어리 편집 되돌리기 실패 item=%s: %s", item_id, exc)
        return []


@bp.route("/collect/<item_id>/rep-protection/<int:idx>", methods=["GET", "POST"])
def collect_rep_protection(item_id: str, idx: int):
    """Administrator review. GET never invokes the mutating image-edit plan."""
    if not session.get("user_id") or not _is_admin_user():
        return jsonify(ok=False, error="관리자 로그인이 필요합니다"), 403
    item, ex = _image_edit_item(item_id)
    if item is None:
        return ex
    from src.services import rep_protection_review as review, image_edit as ie
    if not ie._entry(ex, "gallery", idx):
        return jsonify(ok=False, error="사진의 번역·편집 기록이 없어 아직 검토할 수 없어요"), 409
    reviewer = str(session["user_id"])
    try:
        if request.method == "GET":
            response = jsonify(review.snapshot(ex, idx, item_id=item_id, reviewer=reviewer))
        else:
            replacement = review.accept(ex, idx, request.get_json(silent=True), item_id=item_id, reviewer=reviewer)
            from . import collect_history_store as store
            if not store.save_rep_protection(item_id, ex, replacement, seller_ids=_seller_identities()):
                return jsonify(ok=False, error="상품이 바뀌었거나 저장소에 연결되지 않았어요 — 다시 열어 주세요"), 409
            response = jsonify(ok=True, message="상품 보호 영역을 저장했어요. 사진 변경·마켓 전송은 하지 않았어요.")
        response.headers["Cache-Control"] = "no-store"
        return response
    except ValueError as exc:
        return jsonify(ok=False, error=str(exc)), 409


@bp.route("/collect/<item_id>/image-edit/<kind>/<int:idx>", methods=["GET", "POST"])
def collect_image_edit(item_id: str, kind: str, idx: int):
    """Y11 사진 편집 — GET: 상자 목록(판촉·로고·일반·상표 위험 · 제품 영역 · 비용) · POST `{ops:[{id, action: erase|text, text?}]}`: 편집본.

    상자가 저장돼 있지 않은 옛 장은 GET 때 텐센트 OCR로 한 번 읽어 저장한다. 지우기·글자 고치기는 Cloudinary가 원본을 직접 받아 간다."""
    if kind not in ("gallery", "detail", "sku"):
        return jsonify({"ok": False, "error": "알 수 없는 사진 종류예요."}), 400
    item, ex = _image_edit_item(item_id)
    if item is None:
        return ex
    from src.services import image_edit as _ie
    if _ie.drop_legacy_edits(ex):
        _image_edit_save(item_id, ex)                            # Y11-B: 색 덩어리 편집본은 열자마자 되돌린다
    if request.method == "GET":
        before = json.dumps(_ie._entry(ex, kind, idx) or {}, sort_keys=True, ensure_ascii=False)
        cur_before = _ie.current_key(_ie._entry(ex, kind, idx))
        _ie.refresh_pending(ex, kind, idx)                       # Y11-G: 만드는 중이던 편집본이 다 됐으면 칩을 켠다
        p = _ie.plan(ex, kind, idx)
        if json.dumps(_ie._entry(ex, kind, idx) or {}, sort_keys=True, ensure_ascii=False) != before:
            # OCR로 새로 읽은 상자 · 틀을 바로잡은 상자 — 다음엔 다시 안 부른다. 마켓엔 나가는 버전이 바뀐 때만 다시 보낸다
            _image_edit_save(item_id, ex, resend=_ie.current_key(_ie._entry(ex, kind, idx)) != cur_before)
        return jsonify(dict(p, ok=True, kind=kind, idx=idx, orig=_ie._original(ex, kind, idx)))
    body = request.get_json(force=True, silent=True) or {}
    ops = [o for o in (body.get("ops") or []) if isinstance(o, dict)][:40]
    r = _ie.apply(ex, kind, idx, ops, by="user")
    if not r.get("ok"):
        return jsonify(r), 409
    p = _ie.plan(ex, kind, idx)                                   # Y11-E: 새 편집본의 상자(그 그림을 OCR) — 저장 전에 읽어 같이 남긴다
    if not _image_edit_save(item_id, ex):
        return jsonify({"ok": False, "error": "저장하지 못했습니다."}), 500
    return jsonify(dict(r, plan=p))


@bp.post("/collect/<item_id>/image-edit/<kind>/<int:idx>/revert")
def collect_image_edit_revert(item_id: str, kind: str, idx: int):
    """Y11 「되돌리기」 — 편집 전 장(번역본·원본)으로. 편집 비용은 이미 쓴 것이라 그대로 기록에 남는다."""
    if kind not in ("gallery", "detail", "sku"):
        return jsonify({"ok": False, "error": "알 수 없는 사진 종류예요."}), 400
    item, ex = _image_edit_item(item_id)
    if item is None:
        return ex
    from src.services import image_edit as _ie
    r = _ie.revert(ex, kind, idx)
    if not r.get("ok"):
        return jsonify(r), 409
    if not _image_edit_save(item_id, ex):
        return jsonify({"ok": False, "error": "저장하지 못했습니다."}), 500
    return jsonify(dict(r, ok=True))


@bp.post("/collect/<item_id>/image-edit/<kind>/<int:idx>/select")
def collect_image_edit_select(item_id: str, kind: str, idx: int):
    """Y11-E 버전 고르기 — `{key: original|translated|edit:n}`. 「원본으로」 = `original`(수집 원본을 연다 · 나가는 사진도 원본).
    수집 원본은 읽기만 한다 — 고르면 번역본·편집본을 안 쓸 뿐, 원본 주소는 그대로다."""
    if kind not in ("gallery", "detail", "sku"):
        return jsonify({"ok": False, "error": "알 수 없는 사진 종류예요."}), 400
    item, ex = _image_edit_item(item_id)
    if item is None:
        return ex
    from src.services import image_edit as _ie
    key = str((request.get_json(force=True, silent=True) or {}).get("key") or "")
    r = _ie.select(ex, kind, idx, key)
    if not r.get("ok"):
        return jsonify(r), 409
    if not _image_edit_save(item_id, ex):
        return jsonify({"ok": False, "error": "저장하지 못했습니다."}), 500
    return jsonify(dict(r, ok=True))


@bp.post("/collect/<item_id>/erase-suggest/skip")
def collect_erase_suggest_skip(item_id: str):
    """Y12-B(오너 2026-10-17) 지우기 제안 「넘김」 — `{kind, idx}` = 그 사진 하나 · `{all: true}` = 「전부 넘김」(남은 사진 전부).

    넘김은 **기록만** 남긴다(`erase_skip`) — 원본·번역본·편집본 픽셀도, 나가는 사진도 그대로다(그래서 마켓 갱신 줄도 안 건다).
    처리되면(지움이든 넘김이든) 「손댈 것」에서 빠지고, 드로어엔 「넘긴 제안 n」으로 접혀 남는다."""
    item, ex = _image_edit_item(item_id)
    if item is None:
        return ex
    from .attention import erase_photos, skip_erase
    body = request.get_json(force=True, silent=True) or {}
    if body.get("all"):
        todo = [(p["kind"], p["idx"]) for p in erase_photos(ex) if p["state"] == "pending"]
    else:
        kind = str(body.get("kind") or "")
        if kind not in ("gallery", "detail", "sku"):
            return jsonify({"ok": False, "error": "알 수 없는 사진 종류예요."}), 400
        try:
            todo = [(kind, int(body.get("idx")))]
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "사진 번호가 없어요."}), 400
    done = [t for t in todo if skip_erase(ex, t[0], t[1])]
    if not done:
        return jsonify({"ok": False, "error": "넘길 지우기 제안이 없어요."}), 409
    from . import collect_history_store
    if not collect_history_store.update(item_id, seller_ids=_seller_identities(), extra_json=json.dumps(ex, ensure_ascii=False)):
        return jsonify({"ok": False, "error": "저장하지 못했습니다."}), 500
    left = sum(1 for p in erase_photos(ex) if p["state"] == "pending")
    total = sum(1 for p in erase_photos(ex) if p["state"] == "skipped")
    logger.info("[지우기 제안] 넘김 item=%s %s장 · 남은 제안 %s장", item_id, len(done), left)
    return jsonify({"ok": True, "skipped": len(done), "left": left, "skipped_total": total,
                    "message": f"{len(done)}장 넘겼어요" + (f" — 남은 제안 {left}장" if left else " — 남은 제안 없음")})


@bp.post("/collect/<item_id>/discard")
def collect_item_discard(item_id: str):
    """Y12-D(오너 2026-10-18) 「버리기」 — 수집 실패 상품을 목록·대시보드에서 숨긴다(`extra.discarded` 기록만 · DB 삭제 아님).
    `{restore: true}` = 「되살리기」(기록을 지운다). 버리면 손댈 것에서 빠진다(저장 때 요약을 다시 잰다)."""
    item, ex = _image_edit_item(item_id)
    if item is None:
        return ex
    from .i18n import tr
    restore = bool((request.get_json(force=True, silent=True) or {}).get("restore"))
    if restore and not isinstance(ex.get("discarded"), dict):
        return jsonify({"ok": False, "error": tr("버린 상품이 아니에요.")}), 409
    if not restore and isinstance(ex.get("discarded"), dict):
        return jsonify({"ok": False, "error": tr("이미 버린 상품이에요.")}), 409
    if restore:
        ex.pop("discarded", None)
    else:
        ex["discarded"] = {"at": datetime.now(timezone.utc).isoformat(), "by": _seller_id()}
    from . import collect_history_store
    if not collect_history_store.update(item_id, seller_ids=_seller_identities(), extra_json=json.dumps(ex, ensure_ascii=False)):
        return jsonify({"ok": False, "error": tr("저장하지 못했습니다.")}), 500
    logger.info("[수집 상품] %s item=%s", "되살림" if restore else "버림", item_id)
    return jsonify({"ok": True, "discarded": not restore,
                    "message": tr("목록으로 되살렸어요") if restore else tr("버렸어요 — 「버린 상품 보기」에서 되살릴 수 있어요")})


@bp.post("/collect/<item_id>/image-edit/<kind>/<int:idx>/translate")
def collect_image_edit_translate(item_id: str, kind: str, idx: int):
    """Y11-B 「번역하고 글자 상자 받기」 — 순서는 번역이 먼저다. 이 한 장만 텐센트 이미지 번역에 다시 보내고(요청 밖에서),
    번역 결과의 줄 상자(`TransDetails[].BoundingBox`)로 편집한다. OCR이 미개통이어도 이 길은 된다. 번역 1장 요금이 든다."""
    if kind not in ("gallery", "detail", "sku"):
        return jsonify({"ok": False, "error": "알 수 없는 사진 종류예요."}), 400
    item, ex = _image_edit_item(item_id)
    if item is None:
        return ex
    from src.services import image_translate_tencent as tc
    if not tc.is_configured():
        return jsonify({"ok": False, "error": "이미지 번역이 연결돼 있지 않아요."}), 503
    if kind == "gallery":
        from src.services import image_translate_job as job
        out = job.accept(item_id, _seller_id(), [idx], seller_ids=_seller_identities())
        if not out.get("ok"):
            return jsonify(out), 409 if out.get("already_running") else 400
        return jsonify({"ok": True, "queued": True, "message": "번역하는 중이에요 — 끝나면 글자 상자가 보여요"}), 202
    from src.services import image_translate_auto as _ita
    from src.services import image_translate_store as _its
    # Y11-V(오너 2026-10-16 19:12): 상세·옵션(sku) 같은 길 — **그 종류의** 번역본을 본다. 예전엔 sku도 상세 같은 번호를 봐서
    #   「아직 번역하지 않았어요」와 「이미 번역됨」(상세 0번 얘기)이 한 화면에 같이 떴다.
    ko_key = _its.keys_of(kind)[1]
    if _its.has_boxes(next((e for e in (ex.get(ko_key) or [])
                            if isinstance(e, dict) and int(e.get("idx", -1)) == idx), None)):
        return jsonify({"ok": False, "protected": True, "error": _its.PROTECTED_REASON}), 409   # Y11-F
    q = _ita._q()
    n = q.requeue_pages(item_id, [(kind, idx)]) or q.enqueue(_seller_id(), item_id, [(kind, idx)])
    if not n:
        return jsonify({"ok": False, "error": "이미 번역 줄에 있어요 — 잠시 뒤 다시 열어 주세요."}), 409
    _ita.kick()
    return jsonify({"ok": True, "queued": True, "message": "번역하는 중이에요 — 끝나면 글자 상자가 보여요"}), 202


def _pv_auto_image_edit(job_id: str, data: dict) -> None:
    """Y11-E(오너 2026-10-14): **자동 픽셀 변경 없음** — 자동 지우기는 없앴다(자동은 번역뿐, 별도 버전).
    여기서는 Y11 첫판의 색 덩어리(`c#`) 편집본만 등록 전에 버전 목록에서 빼고 그 바탕으로 돌린다."""
    if not data.get("item_id"):
        return
    from src.services import image_edit as _ie
    item_id = str(data["item_id"])
    item, ex = _image_edit_item(item_id)
    if item is None:
        return
    if _ie.drop_legacy_edits(ex):
        _image_edit_save(item_id, ex)


@bp.post("/collect/<item_id>/risk-decision")
def collect_risk_decision(item_id: str):
    """Y10 위험 블록 버튼 — `{key, action: strip|allow|skip|reset, reason?}` → 저장 · 갱신된 위험 카드.

    strip = 「빼고 등록」(그 낱말을 상품명·검색어·옵션·본문·참수에서 지우고 걸린 사진은 등록에서 뺀다) ·
    allow = 「그래도 등록」(기록 · 차단 등급엔 없음) · skip = 「등록 안 함」(목록·카드에 「등록 보류: 사유」 칩) · reset = 결정 지우기.
    화면은 받은 뒤 사전검증을 다시 돌린다(빼고 난 상품으로 다시 잰다).
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if item is None:
        return jsonify({"ok": False, "error": "항목을 찾을 수 없습니다."}), 404
    body = request.get_json(force=True, silent=True) or {}
    action = str(body.get("action") or "")
    if action not in ("strip", "allow", "skip", "reset"):
        return jsonify({"ok": False, "error": "알 수 없는 선택이에요."}), 400
    try:
        ex = json.loads(item.get("extra_json") or "{}") or {}
    except Exception:
        ex = {}
    from src.services import risk_gate as _rg
    r = _rg.decide(ex, str(body.get("key") or "")[:80], action, by=_seller_id(), reason=str(body.get("reason") or "")[:60])
    if not r.get("ok"):
        return jsonify({"ok": False, "error": r.get("error") or "저장하지 못했어요."}), 409
    from . import collect_history_store
    upd = {"extra_json": json.dumps(ex, ensure_ascii=False)}
    if action == "strip" and ex.get("title_ko"):
        upd["title"] = ex["title_ko"]
    if not collect_history_store.update(item_id, seller_ids=_seller_identities(), **upd):
        return jsonify({"ok": False, "error": "저장하지 못했습니다."}), 500
    return jsonify({"ok": True, "action": action, "risk": _rg.card(_rg.scan(ex, pending_images=_risk_pending_images(item_id), owner=_seller_identities())),
                    # Y11-O: 뺄 글자·사진이 없으면(소품뿐인 사진 등) 「변경 없음」 — 아무것도 안 뺐다고 정직하게
                    "image_line": ((_rg.strip_image_line(ex, r.get("hit")) if r.get("changed", True)
                                    else "변경 없음 — 뺄 글자나 사진이 없어요") if action == "strip" else ""),
                    "changed": bool(r.get("changed", True)),
                    # 데스크톱 편집 칸을 뺀 값으로(안 그러면 다음 「저장」이 옛 상품명을 다시 쓴다)
                    "fields": {k: ex.get(k) for k in ("title_ko", "description_ko", "keywords") if action == "strip" and k in ex}})


@bp.post("/settings/risk-allow")
def settings_risk_allow():
    """Y10 학습 — 「그래도 등록」 2번 쌓인 낱말을 허용 목록으로 확정(또는 빼기). `{label, on}`."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    body = request.get_json(force=True, silent=True) or {}
    label = str(body.get("label") or "").strip()[:40]
    if not label:
        from .i18n import tr
        return jsonify({"ok": False, "error": tr("허용할 이름이 없어요.")}), 400
    from src.services import risk_gate as _rg
    return jsonify({"ok": True, "allow": _rg.confirm_allow(label, bool(body.get("on", True))),
                    "candidates": _rg.allow_candidates()})


@bp.post("/collect/<item_id>/ai-fix/revert")
def collect_ai_fix_revert(item_id: str):
    """Y8 — 카드 「되돌리기」: AI가 고친 그 항목을 원래 값으로 돌리고 다시 AI가 고치지 않게 막는다(→ 다음 사전검증에서 다시 보류)."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if item is None:
        return jsonify({"ok": False, "error": "항목을 찾을 수 없습니다."}), 404
    key = str((request.get_json(force=True, silent=True) or {}).get("key") or "")[:200]
    try:
        ex = json.loads(item.get("extra_json") or "{}") or {}
    except Exception:
        ex = {}
    from src.services import ai_fix as _af
    if not _af.revert(ex, key):
        return jsonify({"ok": False, "error": "되돌릴 AI 수정을 찾지 못했어요 — 이미 되돌렸을 수 있어요."}), 404
    from . import collect_history_store as _chs
    ok = _chs.update(item_id, seller_ids=_seller_identities(), extra_json=json.dumps(ex, ensure_ascii=False))
    if ok is False:
        return jsonify({"ok": False, "error": "저장하지 못했어요 — 다시 눌러 주세요."}), 502
    logger.info("[AI 자동수정] 되돌리기 item=%s key=%s", item_id[:8], key[:60])
    return jsonify({"ok": True, "key": key, "summary": _af.summary(ex)})


@bp.post("/collect/localize")
def collect_localize():
    """수집 상품/카탈로그 상품을 타깃 locale로 현지화한다."""
    data = request.get_json(force=True, silent=True) or {}
    products = data.get("products")
    if products is None:
        product = data.get("product") or {}
        products = [product] if product else []
    if not isinstance(products, list) or not products:
        return jsonify({"ok": False, "error": "현지화할 상품이 필요합니다."}), 400

    target_locales = data.get("target_locales") or data.get("locales") or []
    if isinstance(target_locales, str):
        target_locales = [x.strip() for x in target_locales.split(",") if x.strip()]
    if not target_locales:
        return jsonify({"ok": False, "error": "타깃 언어(locale)를 선택하세요."}), 400

    from .localization_service import LocalizationService

    service = LocalizationService()
    if not service.is_configured():
        return jsonify(
            {
                "ok": True,
                "configured": False,
                "message": _for_seller("지금은 번역할 수 없어 원문 그대로 두었어요. 문의해 주세요.",
                                       "번역 API가 설정되지 않아 원문을 유지했습니다. /admin/diagnostics에서 API 키를 설정하세요."),
                "total": len(products),
                "success": 0,
                "cache_hits": 0,
                "untranslated": len(products) * len(target_locales),
                "items": [],
            }
        )

    output_items = []
    translated_count = 0
    untranslated_count = 0
    cache_hits = 0

    for product in products:
        product_data = dict(product or {})
        source_lang = str(product_data.get("source_lang") or product_data.get("language") or "ko-KR")
        localized_map = product_data.get("localized") if isinstance(product_data.get("localized"), dict) else {}
        for locale in target_locales:
            result = service.localize_product(product_data, str(locale), source_lang=source_lang)
            localized_map[result.locale] = result.translated
            translated_count += result.translated_count
            cache_hits += result.cache_hits
            untranslated_count += int(result.untranslated)
        product_data["localized"] = localized_map
        product_data["localization_status"] = "localized" if localized_map else "not_localized"
        output_items.append(product_data)

    return jsonify(
        {
            "ok": True,
            "configured": True,
            "total": len(products),
            "success": len(output_items),
            "translated": translated_count,
            "cache_hits": cache_hits,
            "untranslated": untranslated_count,
            "items": output_items,
            "quality_notice": "기계번역 결과는 반드시 사람 검수 후 사용하세요.",
        }
    )


@bp.post("/collect/save")
def collect_save():
    """수집 결과를 Sheets catalog 워크시트에 저장 (Phase 128).

    Request body: 수집 결과 dict
    Response: {"ok": true, "saved": true}
    """
    payload = request.get_json(force=True, silent=True) or {}
    if not payload:
        return jsonify({"ok": False, "error": "저장할 데이터가 없습니다."}), 400

    try:
        from .market_status_sheets import MarketStatusSheetsAdapter
        from .market_status import MarketStatusItem
        from datetime import datetime

        adapter = MarketStatusSheetsAdapter()
        # F49-T(캡처에서 발견): 통화를 모르면 **모른다**. 예전엔 빈 통화를 KRW로 두고 가격을 그대로
        #   `price_krw`에 넣었다 — 위안 24가 「24원」이 되는 임의 환산이다(v42 1-1 「USD 기본값 금지」와 같은 병).
        payload_currency = str(payload.get("currency") or "").upper()
        payload_price = None
        if payload.get("price"):
            try:
                payload_price = float(payload["price"])
            except (TypeError, ValueError):
                return jsonify({"ok": False, "error": "가격은 숫자 형식이어야 합니다."}), 400
            if not payload_currency:
                # `MarketStatusItem`은 빈 통화를 KRW로 채운다(국내 마켓 행엔 맞는 규칙) — 그래서
                #   **여기서** 막는다. 모르는 통화의 가격을 원화로 저장하지 않는다.
                return jsonify({"ok": False, "user_message": True,
                                "error": "가격의 통화를 모릅니다 — 통화를 확인한 뒤 저장해 주세요."}), 400
        item = MarketStatusItem(
            marketplace=payload.get("marketplace", "collected"),
            product_id=payload.get("sku") or payload.get("asin") or f"col_{int(datetime.now().timestamp())}",
            state="suspended",                                  # 수집만 한 상품 — 마켓에서 팔리는 중이 아니다
            sku=payload.get("sku") or payload.get("asin"),
            title=payload.get("title"),
            description=payload.get("description"),
            keywords=payload.get("keywords") if isinstance(payload.get("keywords"), list) else [],
            options=payload.get("options") if isinstance(payload.get("options"), list) else [],
            localized=payload.get("localized") if isinstance(payload.get("localized"), dict) else {},
            localization_status=str(payload.get("localization_status") or "not_localized"),
            price=payload_price,
            currency=payload_currency,
            price_krw=int(payload_price) if payload_currency == "KRW" and payload_price is not None else None,
            last_synced_at=datetime.now(),
        )
        saved = adapter.upsert_item(item)
        return jsonify({"ok": True, "saved": saved})
    except Exception as exc:
        logger.warning("collect_save 오류: %s", exc)
        return jsonify({"ok": False, "error": "저장 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500


@bp.post("/collect/bulk")
def collect_bulk():
    """여러 소싱처 URL을 한 번에 수집해 수집 이력에 저장 (③ 일괄 수집).

    Request: {"urls": "url1\nurl2..." 또는 ["url1", "url2"]}
    Response: {"ok": true, "total": N, "success": M, "results": [{url, ok, title?, preview_url?, error?}]}
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401

    data = request.get_json(force=True, silent=True) or {}
    raw = data.get("urls")
    # C-F1: **줄이 아니라 항목으로 자른다.** 공유 텍스트는 2~3줄이 한 상품이다 —
    #   `splitlines()`로 자르면 한 상품이 "전체 2개 · 성공 0 · 실패 2"가 된다(오너 실측).
    from src.collectors.share_text import split_input_blocks
    if isinstance(raw, str):
        urls = split_input_blocks(raw)
    elif isinstance(raw, list):
        urls = [str(u).strip() for u in raw if str(u).strip()]
    else:
        urls = []
    # 중복 제거(순서 유지) + 상한
    seen = set()
    urls = [u for u in urls if not (u in seen or seen.add(u))][:1000]
    if not urls:
        return jsonify({"ok": False, "error": "수집할 URL을 한 줄에 하나씩 입력하세요."}), 400

    from . import collect_history_store

    results = []
    success = 0
    # C-F1: 판단은 **한 곳**(`collect_input`)에서만 한다 — 입구마다 제 나름대로 하면
    #   같은 공유 텍스트가 단건에선 초안이 되고 일괄에선 "실패"가 된다(오너 실측).
    from src.collectors.share_collect import collect_input
    from src.collectors import amazon_check as _amz
    amz = {"exists": 0, "not_found": 0, "unknown": 0}
    for block in urls:
        # Z4(오너 2026-10-04): 아마존 주소는 **있는 상품인지 먼저** — AI가 만든 링크는 404다. 404면 담지 않는다.
        if _amz.is_amazon(block) and _amz.asin(block):
            _chk = _amz.check(block.strip().split()[0])
            amz[_chk["state"]] += 1
            if _chk["state"] == "not_found":
                results.append({"url": block[:200], "ok": False, "not_found": True, "asin": _chk["asin"],
                                "error": "존재하지 않는 상품(아마존 404) — 담지 않았어요"})
                continue
        try:
            r = collect_input(block, seller_id=_seller_id(), source="bulk", translate=True)
        except Exception as exc:
            logger.warning("벌크 수집 실패 (%s): %s", block[:80], exc)
            results.append({"url": block[:200], "ok": False, "error": "수집 실패 (URL/소싱처 확인)"})
            continue
        if not r.get("ok"):
            results.append({"url": r.get("url") or block[:200], "ok": False,
                            "error": r.get("error") or "수집 실패 (URL/소싱처 확인)"})
            continue
        item_id = r.get("item_id")
        results.append({
            "url": r.get("url", ""), "ok": True,
            "title": r.get("title_ko") or r.get("title") or "(제목 없음)",
            "id": item_id, "preview_url": f"/seller/collect/preview/{item_id}",
            # C-F3: 초안은 **실패가 아니다.** 화면이 성공 카드로 그릴 수 있게 종류를 실어 보낸다.
            "kind": r.get("kind", "collected"),
            "uncollected": r.get("uncollected") or [],
            "price": r.get("price", ""), "currency": r.get("currency", ""),
            # F49-T — 타오바오 계열 초안이면 확장으로 여는 주소(서버 fetch 시도 0).
            "open_url": (extension_open_url(r.get("url") or "")
                         if r.get("kind") == "share_draft" and r.get("uncollected") else ""),
        })
        success += 1

    out = {"ok": True, "total": len(urls), "success": success, "results": results}
    if sum(amz.values()):
        out["amazon"] = amz                                   # 존재/404/확인 불가 개수(화면 요약 줄)
    return jsonify(out)


@bp.post("/collect/bulk-upload")
def collect_bulk_upload():
    """수집한 상품 여러 개를 여러 마켓에 한꺼번에 등록.

    Request: {"item_ids": [...], "markets": [...], "target_margin_pct"?: float, "async"?: true}
    Response: {"ok": true, "total": N, "succeeded": M, "partial", "skipped", "failed", "results": [{id, title, ok, state, lines, error?}]}
    화면은 `async: true` — 즉시 202 + 잡 id, 진행은 낱개 등록과 같은 `GET /collect/upload/job/<id>`(`items`에 끝난 상품부터).
    상품 하나하나는 낱개 등록과 **같은 몸통**을 지난다(`_bulk_upload_one`) — 여기서 마켓으로 직접 보내지 않는다.
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401

    scope = request.headers.get("X-Bulk-Scope")
    if scope is not None and scope != _bulk_resume_scope():
        return jsonify(ok=False, error="계정이 변경되어 등록하지 않았습니다. 화면을 새로고침해 주세요."), 403
    data = request.get_json(force=True, silent=True) or {}
    item_ids = data.get("item_ids") if isinstance(data.get("item_ids"), list) else []
    item_ids = list(dict.fromkeys(str(i) for i in item_ids if str(i).strip()))
    markets = data.get("markets") if isinstance(data.get("markets"), list) else []
    markets = [str(m).strip() for m in markets if str(m).strip()]
    if not item_ids:
        return jsonify({"ok": False, "error": "등록할 상품을 선택하세요."}), 400
    if not markets:
        return jsonify({"ok": False, "error": "등록할 마켓을 선택하세요."}), 400
    if len(item_ids) > BULK_UPLOAD_MAX:
        return jsonify({"ok": False, "error": f"한 번에 {BULK_UPLOAD_MAX}개까지 등록할 수 있어요. 나눠서 골라 주세요."}), 400
    forbidden = _account_codes_forbidden(markets)
    if forbidden:
        return forbidden
    if _get_upload_dispatcher() is None:
        return jsonify({"ok": False, "error": "지금은 마켓에 등록할 수 없어요. 잠시 뒤 다시 시도해 주세요."}), 503

    body = {"item_ids": item_ids, "markets": markets, "target_margin_pct": data.get("target_margin_pct")}
    if "request_id" in data and (not data.get("async") or data["request_id"] is None):
        return jsonify(ok=False, error="작업 번호가 있는 등록은 비동기 요청으로 보내 주세요."), 400
    if data.get("async"):
        selection = data.get("selection_ids")
        if selection is not None and (
            not data.get("request_id") or not isinstance(selection, list) or len(selection) > 1000
            or selection[:len(item_ids)] != item_ids
            or not all(isinstance(i, str) and i.strip() and len(i) <= 128 for i in selection)
            or len(set(selection)) != len(selection)
        ):
            return jsonify(ok=False, error="복구용 상품 목록을 확인해 주세요."), 400
        return _upload_start_job(body, request_id=data.get("request_id"), selection=selection)
    return _bulk_upload_run(body)


@bp.post("/collect/bulk-delete")
def collect_bulk_delete():
    """수집 이력의 여러 항목을 일괄 삭제 (셀러 격리).

    Request: {"item_ids": [...]}
    Response: {"ok": true, "deleted": N}
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401

    data = request.get_json(force=True, silent=True) or {}
    item_ids = data.get("item_ids") if isinstance(data.get("item_ids"), list) else []
    item_ids = [str(i) for i in item_ids if str(i).strip()][:1000]
    if not item_ids:
        return jsonify({"ok": False, "error": "삭제할 상품을 선택하세요."}), 400

    try:
        from . import collect_history_store
        # v32: 목록과 동일한 관용 스코프로 삭제 → 별칭 불일치로 삭제 0건(재진입 부활) 방지.
        ids_set = _seller_identities()
        # v45 P1: 단일 batchUpdate 삭제 + 실제 삭제된 id 목록을 응답(프론트가 그 행만 제거).
        deleted_ids = collect_history_store.delete_ids(item_ids, seller_ids=ids_set)
        # v41 STEP 1-0 write-then-verify: 삭제 후 재읽기로 실제 사라졌는지 검증(부활 0). 남아있으면 정직 실패.
        still = collect_history_store.existing_ids(item_ids, seller_ids=ids_set)
    except Exception as exc:
        logger.warning("일괄 삭제 오류: %s", exc)
        return jsonify({"ok": False, "error": "일괄 삭제 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500

    # 실제 삭제된 id 중 재읽기로도 사라짐이 검증된 것만 프론트에 통보 → 그 행만 DOM에서 제거.
    # (still = 삭제 시도했으나 여전히 잔존 = 미영속. 검증 통과분만 verified_gone.)
    verified_gone = [i for i in deleted_ids if i not in still]
    if still:
        logger.warning("일괄 삭제 미영속(재읽기서 %d건 잔존): %s", len(still), list(still)[:5])
        return jsonify({"ok": False, "deleted": len(verified_gone), "deleted_ids": verified_gone,
                        "error": f"{len(still)}건이 삭제되지 않았어요(서버 저장 실패). 새로고침 후 다시 시도해 주세요."}), 200
    return jsonify({"ok": True, "deleted": len(verified_gone), "deleted_ids": verified_gone})


# ── v47 STEP5: 엑셀 벌크 내보내기 / 가져오기 ─────────────────────────────────
def _excel_existing_ids() -> set:
    """내 수집목록의 모든 상품ID(가져오기 갱신 대상 판정용)."""
    try:
        from . import collect_history_store as ch
        rows = ch.list_items(seller_ids=_seller_identities(), days=3650, limit=None, lean=True)
        return {str(r.get("id")) for r in rows if r.get("id")}
    except Exception:
        return set()


@bp.post("/collect/export-xlsx")
def collect_export_xlsx():
    """선택(item_ids) 또는 전체(필터 무시, 최신 5000) 수집 상품을 xlsx로 내보낸다."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    data = request.get_json(force=True, silent=True) or {}
    item_ids = [str(i) for i in (data.get("item_ids") or []) if str(i).strip()]
    from . import collect_history_store as ch
    ids_set = _seller_identities()
    from .collect_excel import MAX_ROWS
    if item_ids:
        items = []
        for iid in item_ids[:MAX_ROWS]:
            it = ch.get(iid, seller_ids=ids_set)
            if it:
                items.append(it)
    else:
        items = ch.list_items(seller_ids=ids_set, days=3650, limit=MAX_ROWS)
    from .collect_excel import build_workbook
    try:
        xls = build_workbook(items)
    except Exception as exc:
        logger.warning("엑셀 내보내기 실패: %s", exc)
        return jsonify({"ok": False, "error": "엑셀 생성 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500
    resp = Response(xls, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    fname = quote_plus("고가브릿지_상품.xlsx").replace("+", "%20")
    resp.headers["Content-Disposition"] = "attachment; filename=goga_products.xlsx; filename*=UTF-8''" + fname
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.get("/collect/export-template")
def collect_export_template():
    """빈 템플릿(헤더 + 예시 1행) 다운로드."""
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.url))
    from .collect_excel import template_workbook
    xls = template_workbook()
    resp = Response(xls, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    fname = quote_plus("고가브릿지_템플릿.xlsx").replace("+", "%20")
    resp.headers["Content-Disposition"] = "attachment; filename=goga_template.xlsx; filename*=UTF-8''" + fname
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _excel_parse_and_validate():
    """업로드 파일 → (report, http_status). report={ok, new, update, errors, truncated, apply?}."""
    f = request.files.get("file")
    if not f:
        return {"ok": False, "error": "엑셀 파일을 선택하세요."}, 400
    raw = f.read()
    if not raw:
        return {"ok": False, "error": "빈 파일이에요."}, 400
    if len(raw) > 20 * 1024 * 1024:
        return {"ok": False, "error": "파일이 너무 커요(20MB 이하)."}, 400
    from .collect_excel import parse_workbook, validate_rows
    rows, perr, truncated = parse_workbook(raw)
    report = validate_rows(rows, _excel_existing_ids())
    report["errors"] = perr + report["errors"]
    report["truncated"] = truncated
    report["ok"] = True
    return report, 200


@bp.post("/collect/import-xlsx")
def collect_import_xlsx():
    """가져오기 1단계: 검증만(적용 안 함). 신규/갱신/오류 리포트 반환 → 사용자 확인 후 apply."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    try:
        report, code = _excel_parse_and_validate()
    except Exception as exc:
        logger.warning("엑셀 검증 실패: %s", exc)
        return jsonify({"ok": False, "error": "엑셀을 읽지 못했어요. 내려받은 양식 그대로인지 확인한 뒤 다시 올려 주세요."}), 400
    if not report.get("ok"):
        return jsonify(report), code
    # 미리보기(최대 30행 요약)만 반환 — 적용은 같은 파일 재전송(stateless).
    preview = [{"row": a["_row"], "mode": a["mode"], "id": a["id"],
                "title": a["fields"].get("title_ko") or a["fields"].get("title_en"),
                "price": a["fields"].get("price")} for a in report.get("apply", [])[:30]]
    return jsonify({"ok": True, "new": report["new"], "update": report["update"],
                    "errors": report["errors"][:100], "error_count": len(report["errors"]),
                    "truncated": report["truncated"], "preview": preview,
                    "apply_count": len(report.get("apply", []))})


@bp.post("/collect/import-apply")
def collect_import_apply():
    """가져오기 2단계: 같은 파일 재검증 후 실제 적용(신규=추가/갱신=업데이트). 오류는 행별(전체 롤백 아님)."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    try:
        report, code = _excel_parse_and_validate()
    except Exception as exc:
        logger.warning("엑셀 적용 파싱 실패: %s", exc)
        return jsonify({"ok": False, "error": "엑셀을 읽지 못했어요. 내려받은 양식 그대로인지 확인한 뒤 다시 올려 주세요."}), 400
    if not report.get("ok"):
        return jsonify(report), code
    from . import collect_history_store as ch
    import json as _json
    from src.collectors.collect_status import compute_collect_status
    ids_set = _seller_identities()
    seller_id_val = _seller_id()
    created, updated = 0, 0
    row_errors = list(report["errors"])

    def _extra_from(fields, base=None):
        ex = dict(base or {})
        ex.update({
            "title_ko": fields["title_ko"], "title_en": fields["title_en"],
            "title": fields["title_ko"] or fields["title_en"],
            "category_code": fields["category"],
            "price": fields["price"], "currency": "KRW",
            "options": fields["options"],
            "gallery_images": fields["gallery"], "images": fields["gallery"],
            "detail_images": fields["detail_images"],
            "keywords": fields["keywords"],
            "thumbnail": fields["thumbnail"] or (fields["gallery"][0] if fields["gallery"] else ""),
            "source": "excel_import",
        })
        try:
            ex["collect_status"] = compute_collect_status(ex, title_fallback=ex["title"])
        except Exception:
            pass
        return ex

    for a in report.get("apply", []):
        rnum, mode, fields = a["_row"], a["mode"], a["fields"]
        thumb = fields["thumbnail"] or (fields["gallery"][0] if fields["gallery"] else "")
        try:
            if mode == "update":
                base = {}
                cur = ch.get(a["id"], seller_ids=ids_set)
                if not cur:
                    row_errors.append({"row": rnum, "reason": "갱신 대상을 찾지 못했어요(삭제됐을 수 있어요)."})
                    continue
                try:
                    base = _json.loads(cur.get("extra_json") or "{}")
                except Exception:
                    base = {}
                ex = _extra_from(fields, base)
                ok = ch.update(a["id"], seller_ids=ids_set,
                               title=ex["title"], image_url=thumb,
                               price=fields["price"], currency="KRW",
                               extra_json=_json.dumps(ex, ensure_ascii=False))
                if ok:
                    updated += 1
                else:
                    row_errors.append({"row": rnum, "reason": "갱신 저장에 실패했어요."})
            else:
                ex = _extra_from(fields)
                ret = ch.append(return_durable=True, source="excel_import",
                                url=fields["url"], title=ex["title"], image=thumb,
                                price=fields["price"], currency="KRW", status="ok",
                                extra=ex, seller_id=seller_id_val)
                iid, durable = ret if isinstance(ret, tuple) and len(ret) == 2 else (ret, True)
                if iid and durable:
                    created += 1
                else:
                    row_errors.append({"row": rnum, "reason": "저장 영속화에 실패했어요(재시도 필요)."})
        except Exception as exc:
            logger.warning("엑셀 적용 행 오류 row=%s: %s", rnum, exc)
            row_errors.append({"row": rnum, "reason": f"적용 중 오류: {str(exc)[:80]}"})

    return jsonify({"ok": True, "created": created, "updated": updated,
                    "errors": row_errors[:200], "error_count": len(row_errors),
                    "truncated": report["truncated"]})


@bp.post("/collect/bulk-category")
def collect_bulk_category():
    """수집 이력 여러 항목에 카테고리를 일괄 지정 (셀러 격리).

    Request: {"item_ids": [...], "category_code": "BAG"}  또는  {"item_ids": [...], "auto": true}
      - auto=true 면 각 항목 제목/키워드로 category_classifier.classify 자동 분류.
    Response: {"ok": true, "updated": N, "results": [{id, ok, category_code}]}
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401

    data = request.get_json(force=True, silent=True) or {}
    item_ids = data.get("item_ids") if isinstance(data.get("item_ids"), list) else []
    item_ids = [str(i) for i in item_ids if str(i).strip()][:1000]
    category_code = str(data.get("category_code") or "").strip().upper()
    auto = bool(data.get("auto"))
    if not item_ids:
        return jsonify({"ok": False, "error": "상품을 선택하세요."}), 400
    if not auto and not category_code:
        return jsonify({"ok": False, "error": "카테고리를 선택하거나 자동 분류를 켜세요."}), 400

    import json as _json
    from . import collect_history_store
    from .category_classifier import classify as _classify
    sid = _seller_id()
    updated = 0
    results = []
    try:
        for item_id in item_ids:
            item = collect_history_store.get(item_id, seller_ids=_seller_identities())
            if not item:
                results.append({"id": item_id, "ok": False, "error": "항목 없음"})
                continue
            try:
                extra = _json.loads(item.get("extra_json") or "{}")
            except (TypeError, ValueError):
                extra = {}
            code = category_code
            if auto:
                title = item.get("title") or extra.get("title_ko") or ""
                kws = extra.get("keywords")
                kw = ",".join(kws) if isinstance(kws, list) else (kws or "")
                code = _classify(title, extra.get("description_ko") or extra.get("description") or "", kw).get("code", "GEN")
            extra["category_code"] = code
            ok = collect_history_store.update(
                item_id, seller_ids=_seller_identities(), extra_json=_json.dumps(extra, ensure_ascii=False)
            )
            if ok:
                updated += 1
            results.append({"id": item_id, "ok": bool(ok), "category_code": code})
    except Exception as exc:
        logger.warning("일괄 카테고리 오류: %s", exc)
        return jsonify({"ok": False, "error": "일괄 카테고리 지정 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500

    return jsonify({"ok": True, "updated": updated, "results": results})


def _background_translate_enabled() -> bool:
    """백그라운드 번역 활성 = feature flag + PG 가동. 둘 중 하나라도 없으면 기존 동기 경로(무회귀)."""
    if os.getenv("TRANSLATE_BACKGROUND", "0") != "1":
        return False
    try:
        from src.db import translation_jobs_pg as _jobs
        return _jobs.enabled()
    except Exception:
        return False


@bp.post("/collect/translate/enqueue")
def collect_translate_enqueue():
    """v88-B: 번역을 백그라운드 작업으로 등록(요청 경로 — 체인 미호출, 수십 ms).

    flag off / PG 미가동이면 background=False 반환 → 클라이언트는 기존 동기 /collect/bulk-translate 사용(무회귀).
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    data = request.get_json(force=True, silent=True) or {}
    item_ids = data.get("item_ids") if isinstance(data.get("item_ids"), list) else []
    item_ids = [str(i) for i in item_ids if str(i).strip()][:300]
    if not item_ids:
        return jsonify({"ok": False, "error": "상품을 선택하세요."}), 400
    if not _background_translate_enabled():
        # 정직: 백그라운드 미가동 → 동기 경로로 폴백하라고 신호(가짜 진행 0).
        return jsonify({"ok": True, "background": False, "reason": "백그라운드 비활성 — 동기 번역 사용"})
    from src.db import translation_jobs_pg as jobs
    sid = _seller_id()
    single = len(item_ids) == 1
    out = []
    for iid in item_ids:
        try:
            r = jobs.enqueue(sid, iid, priority=(10 if single else 0))   # 드로어 단건 우선순위↑
            out.append({"item_id": iid, "job_id": r.get("job_id"), "status": r.get("status")})
        except Exception as exc:
            logger.warning("번역 작업 등록 실패(%s): %s", iid, exc)
            out.append({"item_id": iid, "job_id": None, "status": "error"})
    return jsonify({"ok": True, "background": True, "jobs": out})


@bp.get("/collect/translate/status")
def collect_translate_status():
    """v88-B: 번역 작업 폴링 — job_ids(쉼표구분) → 상태·프로바이더·원인·필드상태. 셀러 격리."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    raw = request.args.get("job_ids", "") or ""
    ids = [s for s in (x.strip() for x in raw.split(",")) if s][:300]
    if not ids:
        return jsonify({"ok": True, "jobs": {}})
    try:
        from src.db import translation_jobs_pg as jobs
        if not jobs.enabled():
            return jsonify({"ok": True, "background": False, "jobs": {}})
        return jsonify({"ok": True, "background": True, "jobs": jobs.get_by_ids(ids, user_id=_seller_id())})
    except Exception as exc:
        logger.warning("번역 상태 조회 실패: %s", exc)
        return jsonify({"ok": False, "error": "상태 조회 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500


@bp.post("/collect/bulk-translate")
def collect_bulk_translate():
    """수집 이력 여러 항목의 제목/설명을 한국어로 일괄 번역 (셀러 격리).

    Request: {"item_ids": [...]}
    Response: {"ok": true, "updated": N, "translated": M, "total": T, "message"?: str}
    정직성: OPENAI/DEEPL 키 미설정(stub) 시 원문 유지 + 안내(가짜 번역 없음).
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401

    data = request.get_json(force=True, silent=True) or {}
    item_ids = data.get("item_ids") if isinstance(data.get("item_ids"), list) else []
    item_ids = [str(i) for i in item_ids if str(i).strip()][:300]
    if not item_ids:
        return jsonify({"ok": False, "error": "상품을 선택하세요."}), 400

    import json as _json
    from . import collect_history_store
    try:
        from .ai.translator import AITranslator
        translator = AITranslator()
    except Exception as exc:
        logger.warning("번역기 로드 실패: %s", exc)
        translator = None

    sid = _seller_id()
    # 번역 무료 사용량 미터(v3 P1-4): 무료 한도 내에서만 실제 번역, 초과 시 차단(구독/충전 안내).
    # 정직성: 무료 차감은 '실제 번역된 건'만(stub/키 없음은 차감·차단하지 않음).
    from . import translation_usage
    _limit = translation_usage.free_limit()
    _used_before = translation_usage.get_used(sid)
    _remaining = max(0, _limit - _used_before)
    # 무제한 = env 훅 또는 활성 유료 플랜(Plus/Pro). 유료 활성은 실제 결제 시에만(가짜 금지).
    _unlimited = os.getenv("TRANSLATION_UNLIMITED", "0") == "1"
    try:
        from . import usage_meter
        if usage_meter.translate_unlimited(sid):    # Y15: 유료 플랜 + 공유 사용자(관리자·가족)는 재지 않는다
            _unlimited = True
    except Exception:
        pass

    updated = 0
    translated = 0
    blocked = 0
    same = 0                  # 12-31 라운드3(15): 번역기가 답했는데 글이 그대로 = 이미 한국어(실패가 아니다)
    deferred = 0              # v87-W10: 요청 예산 초과로 이번엔 미처리(지연) — 다음 요청에 재시도
    fail_reason = ""          # v64 STEP6: 키가 있는데 호출 실패한 실제 원인(오귀인 방지)
    results = []
    # v87-W10 item2: **요청 경로 워커 보호** — 벌크가 여러 항목을 순차 번역하면 워커를 오래 점유한다.
    #   요청 전체 예산(기본 20초, 항목당 8초 캡과 별개)을 두고, 소진되면 남은 항목은 '지연'으로 정직 반환
    #   (원문 유지, 다음 [다시 번역]에 재시도). 워커를 무한정 잡지 않게 한다.
    import time as _t_bulk
    import re as _re_bulk
    _re_hangul = _re_bulk.compile("[가-힣]")
    try:
        _bulk_budget = float(os.getenv("TRANSLATE_BULK_BUDGET_SEC", "20") or "20")
    except (TypeError, ValueError):
        _bulk_budget = 20.0
    _bulk_deadline = _t_bulk.time() + max(4.0, _bulk_budget)
    try:
        for item_id in item_ids:
            if _t_bulk.time() >= _bulk_deadline:      # 예산 소진 → 남은 항목 지연(미처리) 정직 표기
                deferred += 1
                results.append({"id": item_id, "ok": False, "translated": False,
                                "reason": "서버 혼잡 — 잠시 후 다시(지연)", "deferred": True})
                continue
            item = collect_history_store.get(item_id, seller_ids=_seller_identities())
            if not item:
                results.append({"id": item_id, "ok": False, "error": "항목 없음"})
                continue
            try:
                extra = _json.loads(item.get("extra_json") or "{}")
            except (TypeError, ValueError):
                extra = {}
            # v87-W11 item①: 재번역 소스는 **원본 제목**(title_en/extra.title) — 표시본(이미 번역된
            #   "Rakugifu 포장…")을 다시 번역하면 strip_market_boilerplate가 romaji엔 무력해 상용구가
            #   잔존했다. 원본에서 시작하면 translate_product 진입 시 상용구 제거가 확실히 걸린다.
            title = (extra.get("title_en") or extra.get("title") or item.get("title") or "").strip()
            # v87-#617: 상세도 제목(W11 item①)과 동형 — 재번역 소스는 **원본**(description). 표시 번역본
            #   (description_ko)을 소스로 쓰면 드로어 개별 [한국어로 번역] 재클릭 시 한글→한글 재번역(상용구
            #   잔존·왜곡)이 된다. 원본이 없으면 빈값(아래서 기존 번역본 보존) — _ko는 소스에서 제외.
            desc = (extra.get("description") or "").strip()
            # 무료 한도 도달 시(실 번역기 있음) 이후 항목은 번역 차단 — 원문 유지.
            allow = _unlimited or (translated < _remaining)
            title_ko, desc_ko, provider = title, desc, "none"
            item_err = ""            # v66 STEP4: 항목별 실패 사유(실패 항목 사유 명시)
            out = {}                 # translate_product가 터져도 아래에서 읽을 수 있게
            if allow and translator is not None and (title or desc):
                try:
                    from src.collectors.ko_polish import attach_brand as _attach, polish_ko as _polish
                    from src.collectors.ko_polish import title_for_translator as _t4t
                    _src_title, _brand = _t4t(title, extra)          # J0: 브랜드 한자는 번역기에 안 보낸다
                    out = translator.translate_product({"title": _src_title or title, "description": desc})
                    title_ko = (out.get("title_ko") or "").strip() or title
                    title_ko = _polish(title_ko, src=title) or title_ko   # T1: 판촉 직역 제거 · Y6: 원문 보고 오역 사전·IP 삭제
                    if _brand and title_ko != title:
                        title_ko = _attach(title_ko, _brand)
                        extra["brand_romanized"] = {k: _brand[k] for k in ("han", "latin", "field")}
                    desc_ko = (out.get("description_ko") or "").strip() or desc
                    provider = out.get("provider", "stub")
                    if out.get("error"):
                        item_err = str(out.get("error"))
                        if not fail_reason:
                            fail_reason = item_err                # 키 있는데 실패한 원인 포착
                except Exception as exc:
                    from .ai.translator import classify_translate_error
                    item_err = classify_translate_error(exc)
                    if not fail_reason:
                        fail_reason = item_err
                    logger.warning("번역 실패(원문 유지): %s", exc)
            # 12-31 라운드3(15): 번역기 이름이 찍혔다고 번역된 게 아니다 — 연결이 끊겨 원문이 그대로 돌아와도
            #   예전엔 「한국어로 번역했습니다」였고 무료 횟수도 깎였다. **사유가 없고 글이 바뀐 것만** 번역으로 센다.
            answered = provider not in ("none", "stub", "")
            changed = bool((title_ko and title_ko != title) or (desc and desc_ko and desc_ko != desc))
            real = answered and not item_err and changed
            # 글이 그대로라고 다 한국어는 아니다 — 번역기가 영어 제목을 그대로 돌려줘도 그대로다.
            #   원문에 한글이 있을 때만 「이미 한국어」로 센다. 아니면 번역하지 못한 것이다.
            unchanged = bool(answered and not item_err and not changed
                             and _re_hangul.search(f"{title} {desc}"))     # 이미 한국어
            if unchanged:
                same += 1
            # 실 번역기가 있는데 무료 한도로 막힌 경우만 '차단'으로 집계(stub은 차단 아님).
            if (not allow) and translator is not None and (title or desc):
                blocked += 1
            extra["title_ko"] = title_ko
            # v87-#617: 원본 상세가 있을 때만 번역본 갱신 — 원본이 없으면(소스 빈값) 기존 description_ko를
            #   빈값으로 덮어쓰지 않는다(한글→한글 재번역 소스 배제로 desc가 빈값이 된 케이스 보호).
            if desc:
                extra["description_ko"] = desc_ko
            # v87-W8 item2: 상태 잔존 박멸 — 성공/실패가 화면에 공존하면 결함이다.
            #   재번역 성공이면 옛 실패 배너·목록 뱃지의 근거(translate_error)를 즉시 소거하고 translated=True.
            #   실패면 실패 사유를 갱신 저장(성공 뱃지 잔존 방지). 요청 자체가 있었으므로 translate_requested=True.
            extra["translate_requested"] = True
            # v87-W9 item4·5: 필드별 상태(제목·상세 분리) — '부분 성공'을 전체 실패로 뭉개지 않는다.
            _title_ok = bool(real and title_ko and title_ko != title)
            _desc_ok = bool(real and desc_ko and desc_ko != desc and len(str(desc_ko).strip()) >= 1)
            if real:
                extra["translated"] = True
                extra["translation_provider"] = provider
                extra["title_translated"] = _title_ok
                extra["desc_translated"] = _desc_ok
                if out.get("attempts") is not None:
                    extra["translation_attempts"] = out.get("attempts")
                if out.get("detected_lang"):
                    extra["translation_lang"] = out.get("detected_lang")   # v87-W9 item1: 감지 언어 기록
                extra.pop("translate_error", None)          # 성공 → 실패 근거 소거(잔존 금지)
                # v87-W9 item3: 옵션명·값 번역(원문 보존 병기) — 실제 번역 성공 시에만.
                if translator is not None and isinstance(extra.get("options"), list) and extra["options"]:
                    try:
                        _opt = translator.translate_options(extra["options"])
                        extra["options"] = _opt.get("options") or extra["options"]
                        extra["options_translated"] = bool(_opt.get("translated"))
                    except Exception as _oe:
                        logger.warning("옵션 번역 실패(원문 유지): %s", _oe)
            elif item_err:
                extra["translated"] = False
                extra["translate_error"] = item_err          # 실패 사유 갱신(옛 성공 상태 잔존 방지)
            elif unchanged:
                extra.pop("translate_error", None)           # 이미 한국어 — 옛 실패 표시를 남기지 않는다
            fields = {"extra_json": _json.dumps(extra, ensure_ascii=False)}
            # 실제 번역된 경우에만 표시 제목을 한국어로 갱신(가짜 번역으로 덮어쓰지 않음).
            if real and title_ko and title_ko != item.get("title"):
                fields["title"] = title_ko
            ok = collect_history_store.update(item_id, seller_ids=_seller_identities(), **fields)
            if ok:
                updated += 1
            if real:
                translated += 1
            # v66 STEP4: 항목별 실패 사유 명시(진행/실패 표시용) — 실 번역기 있는데 안 된 항목만 사유.
            _r_err = item_err if (not real and item_err) else ("무료 한도 소진" if (not allow and translator is not None and (title or desc)) else "")
            results.append({"id": item_id, "ok": bool(ok), "translated": real,
                            "reason": _r_err, "unchanged": unchanged,
                            "title_ok": _title_ok if real else False,   # v87-W9 item5: 필드별 상태
                            "desc_ok": _desc_ok if real else False,
                            "title": fields.get("title", item.get("title"))})
    except Exception as exc:
        logger.warning("일괄 번역 오류: %s", exc)
        return jsonify({"ok": False, "error": "일괄 번역 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500

    # 실제 번역된 건수만큼만 무료 사용량 차감(정직).
    if translated > 0 and not _unlimited:
        try:
            translation_usage.increment(sid, translated)
        except Exception as exc:
            logger.warning("번역 사용량 증가 실패: %s", exc)
    new_remaining = _limit if _unlimited else max(0, _limit - (_used_before + translated))

    message = None
    if translated == 0 and blocked == 0:
        # v64 STEP6: 키가 있는데 실패했으면 '키 미설정'으로 오귀인하지 않고 실제 원인 표기(무음 금지).
        try:
            from .ai.translator import AITranslator as _AT
            _has_key = _AT()._select_provider() != "stub"
        except Exception:
            _has_key = False
        if fail_reason and _has_key:
            message = f"번역에 실패했어요 — {fail_reason}"
        elif _has_key:
            message = "번역 결과가 비어 원문을 유지했어요(잠시 후 재시도)."
        else:
            message = "번역기(OPENAI_API_KEY 또는 DEEPL_API_KEY)가 설정되지 않아 원문을 유지했습니다."
    elif blocked > 0:
        message = (f"무료 번역 {_limit}회를 모두 사용했습니다. {blocked}개는 번역하지 못했어요 — "
                   "구독하거나 충전하면 계속 번역할 수 있습니다(결제 미설정 시 운영자 문의).")
    if deferred > 0 and translated == 0 and blocked == 0:
        message = f"서버가 잠시 혼잡해 {deferred}개를 처리하지 못했어요 — 잠시 후 다시 눌러 주세요."
    # 12-31 라운드3(15): 판매자에게 보일 한 문장(`notice`). 번역기 이름·설정 이름·연결 사유(`message`·`fail_reason`)는
    #   관리자 화면에서만 뒤에 붙는다 — 판매자는 고칠 수 없는 말이다.
    notice = ""
    if translated == 0 and blocked == 0:
        if deferred > 0:
            notice = "지금은 번역하지 못했어요. 잠시 후 다시 눌러 주세요."
        elif same > 0 and not fail_reason:
            notice = "이미 한국어예요."
        else:
            notice = "번역하지 못했어요. 잠시 후 다시 눌러 주세요."
    elif blocked > 0:
        # 무료 횟수를 다 쓴 것은 다시 눌러도 풀리지 않는다 — 「잠시 후 다시」가 아니라 실제 사유를 말한다.
        notice = (f"무료 번역 {_limit}회를 모두 썼어요. {blocked}개는 번역하지 못했어요 — "
                  "구독하거나 충전하면 계속 번역할 수 있어요.")
    try:
        _adm = bool(_is_admin_user())
    except Exception:
        _adm = False
    return jsonify({"ok": True, "updated": updated, "translated": translated,
                    "notice": notice, "already_korean": same, "admin_detail": _adm,
                    "total": len(item_ids), "blocked": blocked,
                    "deferred": deferred,                # v87-W10: 요청 예산 초과로 지연(미처리)된 항목 수
                    "free_limit": _limit, "free_used": _used_before + translated,
                    "free_remaining": new_remaining, "unlimited": _unlimited,
                    "fail_reason": fail_reason,          # v64 STEP6: 실패 원인(무음 금지)
                    "message": message, "results": results})


@bp.post("/collect/groups/create")
def collect_group_create():
    """상품 그룹 생성 (셀러 격리). Request: {"name": "..."}"""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    data = request.get_json(force=True, silent=True) or {}
    name = str(data.get("name") or "").strip()
    if not name:
        return jsonify({"ok": False, "error": "그룹 이름을 입력하세요."}), 400
    try:
        from . import collect_groups
        g = collect_groups.create_group(_seller_id(), name)
    except Exception as exc:
        logger.warning("그룹 생성 오류: %s", exc)
        return jsonify({"ok": False, "error": "그룹 생성 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500
    if not g:
        return jsonify({"ok": False, "error": "그룹 이름이 올바르지 않습니다."}), 400
    return jsonify({"ok": True, "group": g})


@bp.post("/collect/groups/delete")
def collect_group_delete():
    """상품 그룹 삭제 (셀러 격리). Request: {"id": "..."}"""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    data = request.get_json(force=True, silent=True) or {}
    gid = str(data.get("id") or "").strip()
    if not gid:
        return jsonify({"ok": False, "error": "그룹 id가 필요합니다."}), 400
    try:
        from . import collect_groups
        ok = collect_groups.delete_group(_seller_id(), gid)
    except Exception as exc:
        logger.warning("그룹 삭제 오류: %s", exc)
        return jsonify({"ok": False, "error": "그룹 삭제 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500
    return jsonify({"ok": bool(ok)})


@bp.post("/collect/bulk-group")
def collect_bulk_group():
    """선택 상품을 그룹에 일괄 배정 (셀러 격리). group_id="" 면 그룹 해제.

    Request: {"item_ids": [...], "group_id": "..."} (또는 "group_name" 신규 생성)
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    data = request.get_json(force=True, silent=True) or {}
    item_ids = data.get("item_ids") if isinstance(data.get("item_ids"), list) else []
    item_ids = [str(i) for i in item_ids if str(i).strip()][:1000]
    if not item_ids:
        return jsonify({"ok": False, "error": "상품을 선택하세요."}), 400
    group_id = str(data.get("group_id") or "").strip()
    group_name = str(data.get("group_name") or "").strip()

    import json as _json
    from . import collect_history_store
    sid = _seller_id()
    group_obj = None
    if group_name and not group_id:
        try:
            from . import collect_groups
            group_obj = collect_groups.create_group(sid, group_name)
            group_id = (group_obj or {}).get("id", "")
        except Exception as exc:
            logger.warning("그룹 생성(배정 중) 오류: %s", exc)

    updated = 0
    try:
        for item_id in item_ids:
            item = collect_history_store.get(item_id, seller_ids=_seller_identities())
            if not item:
                continue
            try:
                extra = _json.loads(item.get("extra_json") or "{}")
            except (TypeError, ValueError):
                extra = {}
            if group_id:
                extra["group_id"] = group_id
            else:
                extra.pop("group_id", None)  # 그룹 해제
            if collect_history_store.update(item_id, seller_ids=_seller_identities(),
                                            extra_json=_json.dumps(extra, ensure_ascii=False)):
                updated += 1
    except Exception as exc:
        logger.warning("일괄 그룹 배정 오류: %s", exc)
        return jsonify({"ok": False, "error": "그룹 배정 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500

    return jsonify({"ok": True, "updated": updated, "group": group_obj, "group_id": group_id})


@bp.get("/customs/pccc")
def pccc_page():
    """개인통관고유부호(PCCC) 입력·조회 페이지 (v3 P1-5)."""
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.url))
    from . import pccc_store
    q = request.args.get("q", "").strip()
    records = pccc_store.list_records(_seller_id(), q=q)
    return render_template("pccc.html", page="pccc", records=records, q=q)


@bp.post("/customs/pccc/add")
def pccc_add():
    """PCCC 추가. Request: {name, pccc, phone?, memo?}"""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    data = request.get_json(force=True, silent=True) or {}
    name = str(data.get("name") or "").strip()
    pccc = str(data.get("pccc") or "").strip()
    if not name or not pccc:
        return jsonify({"ok": False, "error": "이름과 통관고유부호를 입력하세요."}), 400
    from . import pccc_store
    valid = pccc_store.is_valid_pccc(pccc)
    try:
        rec = pccc_store.add(_seller_id(), name=name, pccc=pccc,
                             phone=str(data.get("phone") or ""), memo=str(data.get("memo") or ""))
    except Exception as exc:
        logger.warning("PCCC 추가 오류: %s", exc)
        return jsonify({"ok": False, "error": "저장 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500
    # 형식이 P+12자리가 아니면 저장은 하되 경고(정직).
    msg = None if valid else "형식이 'P+12자리 숫자'와 달라요. 한 번 더 확인하세요(저장은 됨)."
    return jsonify({"ok": True, "record": rec, "valid_format": valid, "message": msg})


@bp.post("/customs/pccc/delete")
def pccc_delete():
    """PCCC 삭제. Request: {id}"""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    data = request.get_json(force=True, silent=True) or {}
    rid = str(data.get("id") or "").strip()
    if not rid:
        return jsonify({"ok": False, "error": "id가 필요합니다."}), 400
    from . import pccc_store
    return jsonify({"ok": bool(pccc_store.delete(_seller_id(), rid))})


@bp.get("/listing/word-rules")
def word_rules_page():
    """금지어/치환 규칙 설정 페이지 (v3 P1-5)."""
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.url))
    from . import word_rules
    rules = word_rules.get_rules(_seller_id())
    return render_template("word_rules.html", page="word_rules", rules=rules)


@bp.post("/listing/word-rules/save")
def word_rules_save():
    """규칙 저장. Request: {"banned": "..." or [...], "subs": [{from,to}...]}"""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    data = request.get_json(force=True, silent=True) or {}
    try:
        from . import word_rules
        norm = word_rules.save_rules(_seller_id(), data.get("banned"), data.get("subs"))
    except Exception as exc:
        logger.warning("규칙 저장 오류: %s", exc)
        return jsonify({"ok": False, "error": "규칙을 저장하지 못했어요. 잠시 후 다시 눌러 주세요."}), 500
    return jsonify({"ok": True, "rules": norm})


@bp.post("/collect/bulk-clean")
def collect_bulk_clean():
    """선택 상품의 제목에 금지어/치환 규칙을 일괄 적용 (셀러 격리).

    Request: {"item_ids": [...]}
    Response: {"ok": true, "updated": N, "results": [{id, title, changed}]}
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    data = request.get_json(force=True, silent=True) or {}
    item_ids = data.get("item_ids") if isinstance(data.get("item_ids"), list) else []
    item_ids = [str(i) for i in item_ids if str(i).strip()][:1000]
    if not item_ids:
        return jsonify({"ok": False, "error": "상품을 선택하세요."}), 400

    import json as _json
    from . import collect_history_store, word_rules
    sid = _seller_id()
    rules = word_rules.get_rules(sid)
    if not rules.get("banned") and not rules.get("subs"):
        return jsonify({"ok": False, "error": "금지어·단어 바꾸기 규칙이 없어요. 먼저 규칙을 저장해 주세요.",
                        "no_rules": True}), 400

    updated = 0
    results = []
    try:
        for item_id in item_ids:
            item = collect_history_store.get(item_id, seller_ids=_seller_identities())
            if not item:
                continue
            title = item.get("title") or ""
            res = word_rules.apply_rules(title, sid, rules=rules)
            if not res["changed"]:
                results.append({"id": item_id, "title": title, "changed": False})
                continue
            # extra_json의 title_ko도 함께 정제(표시 일관성)
            try:
                extra = _json.loads(item.get("extra_json") or "{}")
            except (TypeError, ValueError):
                extra = {}
            extra["title_ko"] = res["text"]
            ok = collect_history_store.update(item_id, seller_ids=_seller_identities(), title=res["text"],
                                              extra_json=_json.dumps(extra, ensure_ascii=False))
            if ok:
                updated += 1
            results.append({"id": item_id, "title": res["text"], "changed": True,
                            "removed": res["removed"], "substituted": res["substituted"]})
    except Exception as exc:
        logger.warning("상품명 정제 오류: %s", exc)
        return jsonify({"ok": False, "error": "상품명 정제 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500

    return jsonify({"ok": True, "updated": updated, "results": results})


@bp.post("/media/process-image")
def media_process_image():
    """이미지 1장 정제(워터마크 제거·리사이즈·WebP·CDN 재호스팅) — image_pipeline 연결 (v3 P1-5).

    Request: {"image_url": "...", "channel"?: "..."}
    Response: {ok, processed_url, cdn_uploaded, watermark_removed, success, message}
    정직성: CDN(CLOUDINARY_*) 미설정/처리 미적용 시 원본 URL 유지 + 안내(가짜 호스팅 URL 금지).
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    data = request.get_json(force=True, silent=True) or {}
    image_url = str(data.get("image_url") or "").strip()
    if not image_url or not image_url.lower().startswith("http"):
        return jsonify({"ok": False, "error": "유효한 이미지 URL이 필요합니다."}), 400
    try:
        from src.media.image_pipeline import process_image
        from src.media.image_label import make_label, run_stamp
        # 0-b — 「이미지 정제」 결과도 이름표(CLEAN). 편집 화면이 보낸 상품·장 번호가 있으면 싣는다.
        _lab = make_label(run_stamp("clean"), str(data.get("item_id") or ""),
                          data.get("idx") if data.get("idx") is not None else "", "CLEAN",
                          folder="seller")
        res = process_image(image_url, channel=str(data.get("channel") or "default"), label=_lab)
        d = res.to_dict()
    except Exception as exc:
        logger.warning("이미지 처리 오류: %s", exc)
        return jsonify({"ok": False, "error": "이미지 처리 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500
    processed = d.get("processed_url") or image_url
    cdn = bool(d.get("cdn_uploaded"))
    parts = []
    if not cdn and processed == image_url:
        parts.append("이미지 처리 결과를 호스팅할 CDN(CLOUDINARY_*)이 설정되지 않았거나 처리가 적용되지 "
                     "않아 원본 URL을 유지했습니다.")
    # F43 — **워터마크를 「봤는데 없었다」와 「안 봤다」는 다르다.** 화면이 그걸 구분해 말한다.
    #   못 본 사유의 원문(모듈명 등)은 로그에만 남긴다 — 셀러 화면에 개발 표기 금지.
    if not d.get("watermark_checked"):
        parts.append("워터마크는 확인하지 않았습니다.")
        if d.get("watermark_reason"):
            logger.info("[이미지] 워터마크 미확인 사유: %s", d.get("watermark_reason"))
    return jsonify({
        "ok": True,
        "processed_url": processed,
        "cdn_uploaded": cdn,
        "watermark_removed": bool(d.get("watermark_removed")),
        "watermark_checked": bool(d.get("watermark_checked")),
        "success": bool(d.get("success", True)),
        "message": " ".join(parts) or None,
    })


@bp.post("/collect/bulk-price")
def collect_bulk_price():
    """수집 이력 여러 항목에 목표 마진율/원가 배수를 일괄 적용 (셀러 격리).

    Request: {"item_ids": [...], "target_margin_pct"?: float, "price_multiplier"?: float}
      - target_margin_pct: 각 항목 extra_json.target_margin_pct 에 저장(업로드 시 사용).
      - price_multiplier: 저장된 수집가(원가)에 배수 적용(예 1.1 = +10%). >0 필요.
    Response: {"ok": true, "updated": N, "results": [...]}
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401

    data = request.get_json(force=True, silent=True) or {}
    item_ids = data.get("item_ids") if isinstance(data.get("item_ids"), list) else []
    item_ids = [str(i) for i in item_ids if str(i).strip()][:1000]
    if not item_ids:
        return jsonify({"ok": False, "error": "상품을 선택하세요."}), 400

    margin = data.get("target_margin_pct")
    multiplier = data.get("price_multiplier")
    try:
        margin = None if margin in (None, "") else float(margin)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "마진율이 올바르지 않습니다."}), 400
    try:
        multiplier = None if multiplier in (None, "") else float(multiplier)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "가격 배수가 올바르지 않습니다."}), 400
    if margin is None and multiplier is None:
        return jsonify({"ok": False, "error": "목표 마진율 또는 가격 배수 중 하나는 입력하세요."}), 400
    if margin is not None and not (0 <= margin <= 90):
        return jsonify({"ok": False, "error": "마진율은 0~90% 범위여야 합니다."}), 400
    if multiplier is not None and not (multiplier > 0):
        return jsonify({"ok": False, "error": "가격 배수는 0보다 커야 합니다."}), 400

    import json as _json
    from . import collect_history_store
    sid = _seller_id()
    updated = 0
    results = []
    try:
        for item_id in item_ids:
            item = collect_history_store.get(item_id, seller_ids=_seller_identities())
            if not item:
                results.append({"id": item_id, "ok": False, "error": "항목 없음"})
                continue
            try:
                extra = _json.loads(item.get("extra_json") or "{}")
            except (TypeError, ValueError):
                extra = {}
            fields = {}
            if margin is not None:
                extra["target_margin_pct"] = margin
                fields["extra_json"] = _json.dumps(extra, ensure_ascii=False)
            new_price = None
            if multiplier is not None:
                try:
                    cur = float(str(item.get("price") or "").replace(",", "").strip())
                    new_price = round(cur * multiplier, 2)
                    fields["price"] = str(new_price)
                except (TypeError, ValueError):
                    # 가격이 숫자가 아니면 가격 변경은 건너뛰되 마진은 적용(정직).
                    pass
            if not fields:
                results.append({"id": item_id, "ok": False, "error": "적용할 변경 없음(가격 비숫자)"})
                continue
            ok = collect_history_store.update(item_id, seller_ids=_seller_identities(), **fields)
            if ok:
                updated += 1
            results.append({"id": item_id, "ok": bool(ok), "price": new_price})
    except Exception as exc:
        logger.warning("일괄 가격/마진 오류: %s", exc)
        return jsonify({"ok": False, "error": "일괄 가격/마진 적용 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500

    return jsonify({"ok": True, "updated": updated, "results": results})


# 일괄 상태변경 허용 값 (활성/보관)
_BULK_STATUS_ALLOWED = {"ok", "archived"}


@bp.post("/collect/bulk-status")
def collect_bulk_status():
    """수집 이력 여러 항목의 상태를 일괄 변경 (활성 ok / 보관 archived). 셀러 격리.

    Request: {"item_ids": [...], "status": "archived"}
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401

    data = request.get_json(force=True, silent=True) or {}
    item_ids = data.get("item_ids") if isinstance(data.get("item_ids"), list) else []
    item_ids = [str(i) for i in item_ids if str(i).strip()][:1000]
    status = str(data.get("status") or "").strip()
    if not item_ids:
        return jsonify({"ok": False, "error": "상품을 선택하세요."}), 400
    if status not in _BULK_STATUS_ALLOWED:
        return jsonify({"ok": False, "error": "상태값이 올바르지 않습니다."}), 400

    from . import collect_history_store
    sid = _seller_id()
    updated = 0
    try:
        for item_id in item_ids:
            if collect_history_store.update(item_id, seller_ids=_seller_identities(), status=status):
                updated += 1
    except Exception as exc:
        logger.warning("일괄 상태변경 오류: %s", exc)
        return jsonify({"ok": False, "error": "일괄 상태변경 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500

    return jsonify({"ok": True, "updated": updated, "status": status})


@bp.post("/collect/bulk-duplicate")
def collect_bulk_duplicate():
    """수집 이력 여러 항목을 복제 (셀러 격리). 새 항목으로 추가.

    Request: {"item_ids": [...]}
    Response: {"ok": true, "duplicated": N, "new_ids": [...]}
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401

    data = request.get_json(force=True, silent=True) or {}
    item_ids = data.get("item_ids") if isinstance(data.get("item_ids"), list) else []
    item_ids = [str(i) for i in item_ids if str(i).strip()][:200]
    if not item_ids:
        return jsonify({"ok": False, "error": "상품을 선택하세요."}), 400

    import json as _json
    from . import collect_history_store
    sid = _seller_id()
    new_ids = []
    try:
        for item_id in item_ids:
            item = collect_history_store.get(item_id, seller_ids=_seller_identities())
            if not item:
                continue
            try:
                extra = _json.loads(item.get("extra_json") or "{}")
            except (TypeError, ValueError):
                extra = {}
            new_id = collect_history_store.append(
                source=item.get("source") or "manual",
                url=item.get("url") or "",
                title=((item.get("title") or "") + " (복제)").strip(),
                image=item.get("image_url") or "",
                price=item.get("price") or "",
                currency=item.get("currency") or "",
                status="ok",
                extra=extra,
                seller_id=sid,
                meter=False,                                   # Y15: 내가 만든 복제본은 수집이 아니다(한도 안 셈)
            )
            new_ids.append(new_id)
    except Exception as exc:
        logger.warning("일괄 복제 오류: %s", exc)
        return jsonify({"ok": False, "error": "일괄 복제 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500

    return jsonify({"ok": True, "duplicated": len(new_ids), "new_ids": new_ids})


# 속도: 첫 로드는 이 개수만 렌더(첫50) + 무한스크롤로 추가. 이름순도 전체 5000 로드 폐기 —
# 나이아 점프는 서버 버킷 인덱스(fs_buckets)로 해당 섹션만 lazy-fetch(fmt=rows&offset=…).
_FASTSCROLL_MAX = 5000   # (하위호환 상수 — 더는 전체 로드에 쓰지 않음)
_FS_PAGE = 50            # 첫 화면·무한스크롤 청크 크기

# 초성 버킷(JS kgp-fastscroll.js와 동일 규칙) — 서버가 버킷별 count/offset/샘플을 계산해
# 나이아 레일에 넘기면, 5000행을 DOM에 그리지 않고도 스크럽 오버레이·점프가 실데이터로 동작한다.
_FS_CHO19 = ["ㄱ", "ㄱ", "ㄴ", "ㄷ", "ㄷ", "ㄹ", "ㅁ", "ㅂ", "ㅂ", "ㅅ", "ㅅ", "ㅇ",
             "ㅈ", "ㅈ", "ㅊ", "ㅋ", "ㅌ", "ㅍ", "ㅎ"]
_FS_COMPAT = {
    "ㄱ": "ㄱ", "ㄲ": "ㄱ", "ㄳ": "ㄱ", "ㄴ": "ㄴ", "ㄵ": "ㄴ", "ㄶ": "ㄴ", "ㄷ": "ㄷ", "ㄸ": "ㄷ",
    "ㄹ": "ㄹ", "ㄺ": "ㄹ", "ㄻ": "ㄹ", "ㄼ": "ㄹ", "ㄽ": "ㄹ", "ㄾ": "ㄹ", "ㄿ": "ㄹ", "ㅀ": "ㄹ",
    "ㅁ": "ㅁ", "ㅂ": "ㅂ", "ㅃ": "ㅂ", "ㅄ": "ㅂ", "ㅅ": "ㅅ", "ㅆ": "ㅅ", "ㅇ": "ㅇ",
    "ㅈ": "ㅈ", "ㅉ": "ㅈ", "ㅊ": "ㅊ", "ㅋ": "ㅋ", "ㅌ": "ㅌ", "ㅍ": "ㅍ", "ㅎ": "ㅎ",
}


def _fs_bucket_of(key: str) -> str:
    s = (key or "").strip()
    if not s:
        return "#"
    ch = s[0]
    o = ord(ch)
    if 0xAC00 <= o <= 0xD7A3:               # 완성형 한글 → 초성
        return _FS_CHO19[(o - 0xAC00) // 588]
    if ch in _FS_COMPAT:                     # 호환 자모
        return _FS_COMPAT[ch]
    if ("a" <= ch <= "z") or ("A" <= ch <= "Z"):
        return ch.upper()
    return "#"


def _fs_build_buckets(sorted_pairs):
    """정렬된 (title, img) 목록 → 버킷별 {count, offset, sample}(초성/A-Z/#).

    offset = 정렬 전체에서 그 버킷 첫 항목의 0-based 인덱스(무한스크롤 점프용).
    sample = 스크럽 오버레이용 실데이터(제목+이미지) 앞 12개(전체 렌더 없이 실데이터).
    """
    out: dict = {}
    for idx, (title, img) in enumerate(sorted_pairs):
        b = _fs_bucket_of(title)
        e = out.get(b)
        if e is None:
            out[b] = {"count": 1, "offset": idx, "sample": [{"title": title or "", "img": img or ""}]}
        else:
            e["count"] += 1
            if len(e["sample"]) < 12:
                e["sample"].append({"title": title or "", "img": img or ""})
    return out


def _my_listings(*, sheet: bool = True) -> list:
    """내 상품·마켓 현황·등록 이력의 등록 목록. 옛 시트는 오너 서버 자료라 로그인한 공개 가입자에게는 안 보인다."""
    from . import my_listings as ML
    shared = _shared_markets()
    return ML.load(_seller_identities(), shared=shared, sheet=sheet and (shared or _seller_id() == "default"))


def _query_url(path: str, params: dict, **over) -> str:
    """주소 뒤 조건 — 값이 있는 것만 인코딩해서 붙인다(템플릿에서 문자열을 이어 붙이지 않는다)."""
    from urllib.parse import urlencode
    q = {k: v for k, v in {**params, **over}.items() if v not in ("", None)}
    return path + ("?" + urlencode(q) if q else "")


@bp.get("/catalog")
def catalog():
    """내 상품 — 마켓에 올린 상품 한 개 = 한 줄(스토어마다 상태 칩). 원천은 실제 등록 기록(`my_listings`)."""
    if not _check_auth():
        return redirect(url_for("seller_console.index"))
    from . import my_listings as ML

    per_page = request.args.get("per_page", 50, type=int)
    if per_page not in (20, 50, 100):
        per_page = 50
    store = (request.args.get("store") or request.args.get("marketplace") or "").strip()
    state = ML.norm_state(request.args.get("state"))
    search = (request.args.get("search") or "").strip()
    sort = (request.args.get("sort") or "recent").strip()
    offset = max(0, request.args.get("offset", 0, type=int))
    shared = _shared_markets()

    rows, error_msg = [], ""
    try:
        from src.utils.perf import perf_block
        with perf_block("db"):
            rows = _my_listings()
    except Exception as exc:
        logger.warning("내 상품 읽기 실패: %s", exc)
        error_msg = "등록 기록을 읽지 못했어요. 잠시 뒤 새로고침해 주세요."

    country = (request.args.get("country") or "").strip().upper()
    scoped = ML.pick(rows, store=store, q=search)
    if country:
        scoped = [r for r in scoped if r["country"] == country]
    products = ML.products(ML.pick(scoped, state=state))
    if sort in ("last_synced_asc", "last_synced_desc"):
        products.sort(key=lambda p: p["checked_at"], reverse=sort == "last_synced_desc")
    elif sort == "price_desc":
        products.sort(key=lambda p: p["price_max"], reverse=True)
    elif sort == "price_asc":
        products.sort(key=lambda p: p["price_min"] or 10**15)
    elif sort == "title_asc":
        products.sort(key=lambda p: p["title"].lower())
    elif sort == "checked_asc":
        products.sort(key=lambda p: p["checked_at"])
    else:
        sort = "recent"

    total = len(products)
    items = products[offset:offset + per_page]
    has_more = (offset + len(items)) < total
    if (request.args.get("fmt") or "").strip() == "rows":         # 무한스크롤·색인 점프는 줄만
        return render_template("catalog_rows.html", items=items, offset=offset, has_more=has_more)

    filters = {"country": country, "store": store, "state": state, "search": search, "sort": sort, "per_page": per_page}
    tabs = ML.tabs(scoped)
    for t in tabs:
        t["n"] = len(ML.products(ML.pick(scoped, state=t["code"])))
        t["url"] = _query_url("/seller/catalog", filters, state=t["code"])
    return render_template(
        "catalog.html", page="catalog", items=items, total=total, has_more=has_more, error_msg=error_msg,
        filters=filters, tabs=tabs, country_options=sorted({r["country"] for r in rows if r.get("country")}),
        store_options=[{"code": x["store"], "name": x["name"]} for x in ML.stores(rows, shared=shared, seller_id=_seller_id())],
        registered_total=len({r["group"] for r in rows if r["origin"] != "sheet"}),
        last_checked=ML.last_checked(rows), sheet_count=sum(1 for r in rows if r["origin"] == "sheet"),
        rows_url=_query_url("/seller/catalog", filters),
        switch_url=_query_url("/seller/catalog", filters, sort="title_asc"),
        fs_buckets=_fs_build_buckets([(p["title"], p["thumb"]) for p in products]) if sort == "title_asc" else {},
        fastscroll=(sort == "title_asc"),
    )


@bp.get("/catalog/count")
def catalog_count():
    """등록된 상품 수(경량 폴링) — 화면이 열려 있는 동안 새로 등록된 상품이 생기면 「새로고침」 배너를 띄운다.
    옛 시트는 세지 않는다(15초마다 시트를 읽지 않는다)."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "auth"}), 401
    try:
        return jsonify({"ok": True, "total": len({r["group"] for r in _my_listings(sheet=False)})})
    except Exception as exc:
        logger.warning("[catalog-count] 조회 실패: %s", exc)
        return jsonify({"ok": False, "error": "server"}), 200


@bp.post("/catalog/<marketplace>/<product_id>/sync")
def catalog_sync_item(marketplace: str, product_id: str):
    """등록 한 건의 지금 상태를 **마켓에 물어** 저장한다. 못 물어보면 이유를 말하고 예전 값·확인 시각은 그대로 둔다."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    from . import my_listings as ML
    try:
        hit = [r for r in _my_listings(sheet=False) if r["product_id"] == str(product_id)
               and marketplace in (r["market"], r["store"], r["base"])]
        if not hit:
            return jsonify({"ok": False, "error": "등록 기록에서 이 상품을 찾지 못했어요."}), 404
        if len(hit) > 1:
            return jsonify({"ok": False, "error": "같은 등록번호가 여러 건이에요. 스토어를 확인해 주세요."}), 409
        if not hit[0]["can_check"]:
            return jsonify({"ok": False, "error": f"{hit[0]['store_name']}은(는) 상태 조회를 아직 연결하지 않았어요."}), 400
        res = ML.check_rows(hit[:1], _seller_identities(), shared=_shared_markets())[0]
        if not res["ok"]:
            return jsonify({**res, "error": "확인하지 못했어요 — " + res["reason"]})
        return jsonify(res)
    except Exception as exc:
        logger.warning("catalog_sync_item 오류 (%s/%s): %s", marketplace, product_id, exc)
        return jsonify({"ok": False, "error": "확인하지 못했어요 — 잠시 뒤 다시 눌러 주세요."}), 500


def _get_order_sync_service():
    """OrderSyncService 인스턴스 반환 (graceful import)."""
    try:
        from .orders.sync_service import OrderSyncService
        return OrderSyncService()
    except Exception as exc:
        logger.warning("OrderSyncService 로드 실패: %s", exc)
        return None


_ORDER_STATUS_TRANSITIONS: dict[str, set[str]] = {
    "new": {"paid", "canceled"},
    "paid": {"preparing", "canceled", "refund_requested"},
    "preparing": {"shipped", "canceled"},
    "shipped": {"delivered", "returned", "exchanged"},
    "delivered": {"returned", "exchanged"},
    "refund_requested": {"returned", "canceled"},
    "returned": set(),
    "exchanged": set(),
    "canceled": set(),
}


def _log_order_op(level: str, action: str, marketplace: str = "-", order_id: str = "-", reason: str = "", exc: Exception | None = None) -> None:
    """주문 운영 로그 표준화 헬퍼.

    Args:
        level: "warning" 또는 "error". "error" 외 값은 warning으로 처리된다.
        action: 수행한 동작 식별자(e.g. status_update, bulk_tracking_update).
        marketplace: 대상 마켓 코드.
        order_id: 대상 주문 ID.
        reason: 실패/경고 원인 코드 또는 메시지.
        exc: 예외 객체(선택). error 레벨 로그의 스택트레이스에 포함된다.
    """
    message = "order_operation action=%s marketplace=%s order_id=%s reason=%s"
    if level == "error":
        logger.error(message, action, marketplace, order_id, reason, exc_info=exc)
        return
    logger.warning(message, action, marketplace, order_id, reason)


_SOURCED_MARK = "[소싱완료]"


def _order_source_info(order: dict, find=None) -> dict:
    """v56 STEP2: 주문 → 카탈로그(sku) → 수집 원본(src_url) 역참조 + 소싱처 주문서용 복사 텍스트.

    끊긴 경우(수동 등록·sku 미매칭)는 source_url="" (템플릿이 '원본 미연결'+수동 연결 UI 표기).
    """
    items = order.get("items") or []
    from .net_profit import _default_find
    find = find or _default_find()
    matches = [find(order.get("marketplace"), it) for it in items]
    first = next((row for row in matches if row.get("url")), {})
    source_url, prod_title = first.get("url", ""), first.get("title", "")
    # 소싱처 주문서에 붙여넣을 정보(옵션·수량·수취인 메모) — 마스킹된 수취인만(개인정보 보호).
    lines = []
    for it in items:
        it = it or {}
        title = str(it.get("title") or "").strip()
        qty = it.get("qty") or 1
        opts = it.get("options") or {}
        opt_txt = ""
        if isinstance(opts, dict) and opts:
            opt_txt = " / ".join(f"{k}:{v}" for k, v in opts.items() if str(v).strip())
        elif isinstance(opts, str):
            opt_txt = opts.strip()
        seg = title or "(상품)"
        if opt_txt:
            seg += f" [{opt_txt}]"
        seg += f" x{qty}"
        lines.append(seg)
    recip = str(order.get("buyer_name_masked") or "").strip()
    copy_text = "\n".join(lines)
    if recip:
        copy_text += f"\n수취인: {recip}"
    return {
        "source_url": source_url,
        "product_title": prod_title,
        "copy_text": copy_text,
        "linked": bool(source_url),
        "sourced": _SOURCED_MARK in str(order.get("notes") or ""),
    }


_ORDER_STATUS_KO = {
    "new": "신규접수", "paid": "결제완료", "preparing": "상품준비중", "shipped": "배송중",
    "delivered": "배송완료", "canceled": "취소", "returned": "반품", "exchanged": "교환",
    "refund_requested": "환불요청", "split_hold": "분리배송 확인 필요", "account_hold": "주문 계정 확인 필요",
}


def _order_transition_error(current_status, next_status):
    current = _ORDER_STATUS_KO.get(current_status, "현재 상태")
    target = _ORDER_STATUS_KO.get(next_status, "선택한 상태")
    return f"‘{current}’에서 ‘{target}’ 상태로 바로 변경할 수 없습니다."


def _own_sync_seller(svc) -> str:
    """자기 키로 주문을 읽어 올 수 있는 셀러의 신원(공유 사용자·연동 전 셀러는 빈 값)."""
    return str(svc.own_seller) if getattr(svc, "can_sync_own", False) is True else ""


def _track_markets(svc) -> tuple:
    """지금 이 사람이 송장을 보낼 수 있는 마켓 — 화면의 송장 버튼과 보류 조회가 이 하나를 본다."""
    if not svc:
        return ()
    if getattr(svc, "can_sync", False):
        return ("coupang", "smartstore", "shopify")
    own = getattr(svc, "own_track_markets", ())
    return own if isinstance(own, tuple) else ()


def _order_sync_scope(can_sync, own):
    """Match the account and order pool shown in the tab. Authorization still comes from the session."""
    from .orders.accounts import tag
    if can_sync:
        return tag("order-sync-shared", _seller_id())
    return tag("order-sync", own) if own else ""


def _order_labels(can_sync, own=""):
    from .orders.accounts import LABELS, OWN_MARKETS
    from .orders.sync_service import last_sync_label, own_auto_status, own_sync_receipt, own_sync_progress, own_tracking_open
    failures, token = own_sync_receipt(own) if own else ([], None)
    active, wait = own_sync_progress(own) if own else (False, 0)
    woo = _woo_label()
    return {"order_status_ko": _ORDER_STATUS_KO,
            "order_market_ko": {"coupang": "쿠팡", "smartstore": "스마트스토어", "11st": "11번가",
                                "elevenst": "11번가", "shopify": "쇼피파이", "kohganemultishop": woo,
                                "woocommerce": woo, "woo": woo},
            "store_names": [name for names in LABELS.values() for name in names] if can_sync else [],
            "last_order_sync": last_sync_label() if can_sync else last_sync_label(own) if own else "",
            "sync_market_labels": OWN_MARKETS if own else {},
            "order_sync_scope": _order_sync_scope(can_sync, own),
            "sync_failures": failures, "sync_retry_token": token,
            "own_sync_wait": wait, "own_sync_active": active,
            "own_auto_status": own_auto_status(own) if own else "", "own_track_open": own_tracking_open()}


def _order_filters():
    hold = request.args.get("tracking_hold")
    return {key: value for key, value in {
        "tracking_hold": hold if hold in ("1", "ready") else None,
        "marketplace": request.args.getlist("marketplace"),
        "store": request.args.get("store"),
        "status": request.args.get("status"),
        "search": request.args.get("search"),
        "date_from": request.args.get("date_from"),
        "date_to": request.args.get("date_to"),
    }.items() if value}


def _filtered_orders(svc, filters):
    # 어댑터가 범위 내 전체를 한 번 읽고 정렬하므로 여기서 다시 페이지별로 읽지 않는다.
    import sys
    rows = svc.list_orders(filters=filters, limit=sys.maxsize, offset=0)
    if getattr(svc, "list_failed", False) is True:
        raise RuntimeError("주문 조회 실패")
    return rows


def _order_selection(svc, filters):
    """페이지와 CSV 모두 권한 범위 안에서 페이지 분할 전에 보류를 판정한다."""
    if not filters.get("tracking_hold"):
        return _filtered_orders(svc, filters), None
    if not _track_markets(svc):
        raise PermissionError
    from .orders.tracking_claim import order_tracking_snapshot, tracking_candidate
    rows = _filtered_orders(svc, {k: v for k, v in filters.items() if k != "tracking_hold"})
    eligible = [o for o in rows if tracking_candidate(o.marketplace, o.status) and not o.tracking_no]
    holds, recheck = order_tracking_snapshot(eligible, strict=True)
    selected = recheck if filters["tracking_hold"] == "ready" else holds
    return [o for o in eligible if (o.marketplace, o.order_id) in selected], (holds, recheck)


@bp.get("/orders")
def orders():
    """주문 관리 페이지 (Phase 129 — 실연동)."""
    if not _check_auth():
        return redirect(url_for("seller_console.index"))

    filters = _order_filters()
    limit = request.args.get("limit", 50, type=int)
    if limit not in (50, 100, 200):
        limit = 50
    offset = max(request.args.get("offset", 0, type=int), 0)
    total = 0
    from .orders.sheets_adapter import kst_today
    svc = _get_order_sync_service()
    order_list = []
    kpi = {"today_new": 0, "pending_ship": 0, "shipped": 0, "returned_exchanged": 0, "source": "none"}
    ops_health = {
        "service_available": bool(svc),
        "routes": [
            {"method": "GET", "path": "/seller/orders", "healthy": True},
            {"method": "POST", "path": "/seller/orders/<marketplace>/<order_id>/status", "healthy": bool(svc)},
            {"method": "POST", "path": "/seller/orders/<marketplace>/<order_id>/tracking", "healthy": bool(svc)},
            {"method": "POST", "path": "/seller/orders/bulk/tracking", "healthy": bool(svc)},
            {"method": "GET", "path": "/seller/orders/export.csv", "healthy": bool(svc)},
        ],
    }
    snapshot = None
    if not svc and filters.get("tracking_hold"):
        return Response("주문을 불러오지 못했습니다. 잠시 후 다시 시도하세요.", status=503)
    if svc:
        from .orders.tracking_claim import TrackingLookupError
        try:
            matches, snapshot = _order_selection(svc, filters)
        except PermissionError:
            return Response("송장 조회 권한이 없습니다.", status=403)
        except TrackingLookupError:
            return Response("송장 보류 상태를 조회하지 못했습니다. 잠시 후 새로고침하세요.", status=503)
        except Exception:
            return Response("주문을 불러오지 못했습니다. 잠시 후 다시 시도하세요.", status=503)
        total = len(matches)
        offset = min(offset, max(0, (total - 1) // limit * limit))
        order_list = matches[offset:offset + limit]
        kpi = svc.kpi_summary()

    # Z7: 오너 가게 동기화·송장 전송은 공유 사용자만(`can_sync`). 그 밖의 셀러는 자기 키로 자기 주문을 읽고(`own_sync`), 송장은 열어 둔 때만 자기 키로 보낸다(`track_markets`).
    own_sync = _own_sync_seller(svc)
    can_sync = bool(svc) and bool(getattr(svc, "can_sync", False))
    from .orders.courier_catalog import get_courier_catalog
    order_dicts = [o.to_dict() for o in order_list]
    track_markets = _track_markets(svc)
    if track_markets:
        from .orders.tracking_claim import apply_tracking_holds, order_tracking_snapshot
        apply_tracking_holds(order_dicts, *(snapshot or order_tracking_snapshot(order_list)))
    from .net_profit import _default_find
    find = _default_find() if order_dicts else None
    for _od, obj in zip(order_dicts, order_list):                       # v56 STEP2: 주문마다 소싱처 링크·복사텍스트·소싱완료 부착
        si_info = _order_source_info(_od, find)
        _od["auto_source_url"] = str(si_info.get("source_url") or "") if si_info.get("linked") else ""
        _od["source_info"] = si_info
        raw = getattr(obj, "raw", None)
        url = str(raw.get("source_url") or "") if isinstance(raw, dict) else ""
        _od["store_name"] = raw.get("store_name") if isinstance(raw, dict) and can_sync else ""
        _od["manual_url"] = url if url.startswith(("https://", "http://")) else ""
        if _od["manual_url"]:
            _od["source_info"].update(source_url=url, linked=True)
    return render_template(
        "orders.html",
        page="orders",
        orders=order_dicts, total=total, today=kst_today(),
        kpi=kpi,
        filters=filters,
        other_filters={k: v for k, v in filters.items() if k != "tracking_hold"},
        limit=limit,
        offset=offset,
        ops_health=ops_health,
        can_sync=can_sync, can_sync_own=bool(own_sync), track_markets=track_markets,
        courier_catalog=get_courier_catalog(include_dynamic=True),
        # F44-p: 택배사 판별 프로브는 **관리자만** 본다(셀러 화면에 진단 도구를 띄우지 않는다).
        is_admin=_is_admin_user(),
        detect_targets=[n for n, _k in _detect_targets()],
        **_order_labels(can_sync, own_sync),
    )


def _detect_targets():
    from src.seller_console.orders.courier_detect import TARGETS
    return TARGETS


@bp.post("/orders/coupang-pending")
def orders_coupang_pending():
    """공유 계정의 미발송 주문 조회 전용. 주문 저장·송장 전송 없음."""
    if not _check_auth():
        return jsonify(ok=False), 401
    svc = _get_order_sync_service()
    if not svc or not getattr(svc, "can_sync", False):
        return jsonify(ok=False), 403
    from .orders.pending_scan import scan
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(ok=False), 400
    try:
        response = jsonify(scan(data.get("index"), data.get("anchor")))
    except ValueError:
        return jsonify(ok=False), 400
    except Exception:
        return jsonify(ok=False), 503
    response.headers["Cache-Control"] = "no-store"
    return response


@bp.post("/orders/sync/failed")
def orders_retry_failed():
    return _run_orders_sync(retry=True)


@bp.get("/orders/sync/status")
def orders_sync_status():
    """현재 판매자의 주문 수집 상태만 조회한다. 마켓 호출이나 잠금 갱신은 없다."""
    if not _check_auth():
        return jsonify(ok=False), 401
    from .orders.accounts import tag
    from .orders.sync_service import own_sync_snapshot
    svc = _get_order_sync_service()
    if svc is None:
        return jsonify(ok=False), 503
    if not svc.own_seller:
        return jsonify(ok=False), 403
    scope = request.headers.get("X-Order-Sync-Scope")
    if scope is not None and scope != tag("order-sync", svc.own_seller):
        return jsonify(ok=False), 403
    snapshot = own_sync_snapshot(svc.own_seller, fresh=True, receipt=scope is not None)
    if snapshot["active"] is None:
        return jsonify(ok=False), 503
    response = jsonify(snapshot)
    response.cache_control.no_store = True
    return response


@bp.post("/orders/sync")
def orders_sync():
    return _run_orders_sync(retry=False)


def _run_orders_sync(*, retry):
    """주문 동기화 트리거 (Phase 129).

    Response: {"ok": true, "results": {...}}
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    svc = _get_order_sync_service()
    if svc is None:
        _log_order_op("warning", "orders_sync", reason="service_unavailable")
        return jsonify({"ok": False, "error": "OrderSyncService 준비 중입니다."}), 503
    shared = getattr(svc, "can_sync", True)
    own = "" if shared else _own_sync_seller(svc)
    expected = request.headers.get("X-Order-Sync-Scope")
    if expected is not None and (not expected or expected != _order_sync_scope(shared, own)):
        return jsonify(ok=False, error="주문 목록을 새로고침해 주세요."), 403
    if not shared and not own:
        from .orders.sync_service import SYNC_NOT_SHARED
        _log_order_op("warning", "orders_sync", reason="not_shared_user")
        return jsonify({"ok": False, "error": SYNC_NOT_SHARED}), 403

    try:
        from .orders.sync_service import own_sync_receipt, own_sync_progress
        if retry:
            if not own:
                return jsonify(ok=False, error="개인 판매자만 다시 조회할 수 있어요."), 403
            data = request.get_json(silent=True)
            token = data.get("retry_token") if isinstance(data, dict) else None
            if not isinstance(token, str) or not token or set(data) != {"retry_token"}:
                return jsonify(ok=False, error="주문 목록을 새로고침해 주세요."), 400
            results = svc.sync_all(retry_token=token)
        else:
            results = svc.sync_all()
        active, wait = own_sync_progress(own, fresh=True) if own else (False, 0)
        sync_meta = {"retry_after": wait} if wait else {}
        if "_scope" in results:
            scope = results["_scope"]
            code = scope.get("code", 403)
            error = scope["error"]
            if code == 429 and active:
                sync_meta["sync_active"] = True
            elif code == 429 and wait:
                error = f"방금 동기화를 요청했어요. {wait}초 뒤에 다시 시도하세요."
            response = jsonify({"ok": False, "results": {}, "error": error, **sync_meta})
            if code == 429 and wait:
                response.headers["Retry-After"] = str(wait)
            return response, code
        completed = bool(results) and all(
            isinstance(value, dict) and value.get("status") == "ok"
            for value in results.values()
        )
        if own:
            sync_meta["sync_failures"], sync_meta["sync_retry_token"] = own_sync_receipt(own)
        return jsonify({"ok": completed, "results": results, **sync_meta,
                        "error": "" if completed else "일부 또는 전체 마켓의 동기화가 완료되지 않았습니다."})
    except Exception as exc:
        _log_order_op("error", "orders_sync", reason="internal_error", exc=exc)
        return jsonify({"ok": False, "error": "동기화 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500


@bp.post("/orders/<marketplace>/<order_id>/status")
def order_update_status(marketplace: str, order_id: str):
    """주문 상태 전이 처리."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    svc = _get_order_sync_service()
    if svc is None:
        _log_order_op("warning", "status_update", marketplace=marketplace, order_id=order_id, reason="service_unavailable")
        return jsonify({"ok": False, "error": "서비스 준비 중입니다."}), 503

    data = request.get_json(force=True, silent=True) or {}
    next_status = str(data.get("next_status") or "").strip().lower()
    reason = str(data.get("reason") or "").strip()
    if not next_status:
        _log_order_op("warning", "status_update", marketplace=marketplace, order_id=order_id, reason="missing_next_status")
        return jsonify({"ok": False, "error": "변경할 상태를 선택하세요."}), 400

    try:
        order_list = svc.list_orders(filters={"marketplace": marketplace, "search": order_id}, limit=10, offset=0)
        order = next((o for o in order_list if str(o.order_id) == str(order_id)), None)
        if order is None:
            _log_order_op("warning", "status_update", marketplace=marketplace, order_id=order_id, reason="order_not_found")
            return jsonify({"ok": False, "error": "주문을 찾을 수 없습니다."}), 404

        current_status = order.status.value if hasattr(order.status, "value") else str(order.status)
        allowed_next = _ORDER_STATUS_TRANSITIONS.get(current_status, set())
        if next_status == current_status:
            return jsonify({"ok": True, "status": current_status, "unchanged": True})
        if next_status not in allowed_next:
            _log_order_op(
                "warning",
                "status_update",
                marketplace=marketplace,
                order_id=order_id,
                reason=f"invalid_transition:{current_status}->{next_status}",
            )
            return jsonify(
                {
                    "ok": False,
                    "error": _order_transition_error(current_status, next_status),
                    "allowed": sorted(allowed_next),
                }
            ), 400

        result = svc.update_status(order_id, marketplace, next_status, reason=reason)
        if not result.get("ok"):
            _log_order_op("warning", "status_update", marketplace=marketplace, order_id=order_id, reason=result.get("error") or "update_failed")
            return jsonify(result), 500
        return jsonify(result)
    except Exception as exc:
        _log_order_op("error", "status_update", marketplace=marketplace, order_id=order_id, reason="internal_error", exc=exc)
        return jsonify({"ok": False, "error": "상태 변경 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500


@bp.get("/orders/<marketplace>/<order_id>")
def order_detail(marketplace: str, order_id: str):
    """주문 상세 조회 (JSON).

    Response: {"ok": true, "order": {...}}
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    svc = _get_order_sync_service()
    if svc is None:
        return jsonify({"ok": False, "error": "서비스 준비 중입니다."}), 503

    try:
        orders_list = svc.list_orders(
            filters={"marketplace": marketplace, "search": order_id},
            limit=1,
        )
        matched = [o for o in orders_list if o.order_id == order_id]
        if not matched:
            return jsonify({"ok": False, "error": "주문을 찾을 수 없습니다."}), 404
        return jsonify({"ok": True, "order": matched[0].to_dict()})
    except Exception as exc:
        logger.warning("order_detail 오류: %s", exc)
        return jsonify({"ok": False, "error": "조회 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500


@bp.post("/orders/<marketplace>/<order_id>/tracking/recheck")
def order_tracking_recheck(marketplace, order_id):
    if not _check_auth():
        return jsonify(ok=False, error="로그인이 필요합니다."), 401
    if not isinstance(request.get_json(silent=True), dict):
        return jsonify(ok=False, error="잘못된 요청입니다."), 400
    svc = _get_order_sync_service()
    if not _track_markets(svc):
        return jsonify(ok=False, error="주문 조회 권한을 확인하세요."), 403
    from .orders.tracking_recheck import recheck, ReviewRequired
    try:
        return jsonify(ok=True, message=recheck(svc, marketplace, order_id))
    except ReviewRequired as exc:
        return jsonify(ok=False, error=str(exc)), 409
    except Exception:
        return jsonify(ok=False, error="조회가 완료되지 않았습니다. 보류를 유지합니다."), 503


@bp.post("/orders/<marketplace>/<order_id>/tracking")
def order_tracking(marketplace: str, order_id: str):
    """운송장 등록 (Phase 129).

    Request body: {"courier": "CJ대한통운", "tracking_no": "1234567890"}
    Response: {"ok": true}
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    data = request.get_json(force=True, silent=True) or {}
    courier = (data.get("courier") or "").strip()
    tracking_no = (data.get("tracking_no") or "").strip()

    if not courier or not tracking_no:
        _log_order_op("warning", "tracking_update", marketplace=marketplace, order_id=order_id, reason="missing_fields")
        return jsonify({"ok": False, "error": "택배사와 운송장 번호를 입력하세요."}), 400

    svc = _get_order_sync_service()
    if svc is None:
        _log_order_op("warning", "tracking_update", marketplace=marketplace, order_id=order_id, reason="service_unavailable")
        return jsonify({"ok": False, "error": "서비스 준비 중입니다."}), 503
    if hasattr(svc, "owns") and not svc.owns(order_id, marketplace):   # Z7: 범위 밖 = 없는 주문(오너 주문 존재도 알리지 않는다)
        _log_order_op("warning", "tracking_update", marketplace=marketplace, order_id=order_id, reason="order_not_found")
        return jsonify({"ok": False, "local_ok": False, "error": "주문을 찾을 수 없습니다."}), 404

    try:
        # F45: `ok`는 **마켓 반영 여부**다. 우리 DB 저장은 `local_ok`로 따로 나간다 —
        #   한 필드가 두 뜻을 가지면 「성공」이 무엇을 뜻하는지 아무도 모른다.
        res = svc.update_tracking(order_id, marketplace, courier, tracking_no)
        if not res.get("ok"):
            _log_order_op("warning", "tracking_update", marketplace=marketplace,
                          order_id=order_id, reason="market_not_updated")
        return jsonify({
            "ok": bool(res.get("ok")),
            "local_ok": bool(res.get("local_ok")),
            "tracking_unknown": bool(res.get("tracking_unknown")),
            "tracking_not_sent": bool(res.get("tracking_not_sent")),
            "market_supported": bool(res.get("market_supported", True)),
            "error": res.get("error", ""),
            "error_body": res.get("error_body", ""),
            "http_status": res.get("http_status"),
        })
    except Exception as exc:
        _log_order_op("error", "tracking_update", marketplace=marketplace, order_id=order_id, reason="internal_error", exc=exc)
        return jsonify({"ok": False, "error": "운송장 등록 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500


@bp.post("/orders/<marketplace>/<order_id>/cost")
def order_cost(marketplace, order_id):
    """현재 주문 전체의 도착원가와 구매 주소를 저장한다. 마켓에 전송하지 않는다."""
    from urllib.parse import urlsplit
    if not _check_auth():
        return jsonify(ok=False, error="로그인이 필요합니다."), 401
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(ok=False, error="입력값을 확인하세요."), 400
    cost = str(data.get("cost") or "").strip()
    url = str(data.get("url") or "").strip()
    try:
        parts = urlsplit(url)
        valid = url.startswith(("https://", "http://")) and parts.hostname and not parts.username
    except ValueError:
        valid = False
    if url and (not valid or len(url) > 2048):
        return jsonify(ok=False, error="구매 주소를 확인하세요."), 400
    if cost and (not cost.isascii() or not cost.isdigit() or len(cost) > 12 or int(cost) <= 0):
        return jsonify(ok=False, error="원가는 1원 이상 정수로 입력하세요."), 400
    if cost and int(cost) > ORDER_COST_MAX:          # 12-31 라운드3(26): 12자리까지 받아 39,000원 주문에 9,999억 원가가 저장됐다
        return jsonify(ok=False, error="원가가 너무 커요. 숫자를 확인해 주세요."), 400
    svc = _get_order_sync_service()
    if svc is None:
        return jsonify(ok=False, error="주문을 불러올 수 없습니다."), 503
    if not svc.sheets.update_cost(order_id, marketplace, cost, url, viewer=svc.viewer):
        return jsonify(ok=False, error="주문을 찾지 못했습니다."), 404
    return jsonify(ok=True)


@bp.post("/orders/<marketplace>/<order_id>/sourced")
def order_toggle_sourced(marketplace: str, order_id: str):
    """v56 STEP2: '소싱 주문 완료' 토글 — notes에 [소싱완료] 마커를 넣고/빼서 영속(상태값은 불변).

    무엇을 시켰고 뭘 안 시켰는지 추적용(수동). Response: {ok, sourced}.
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    svc = _get_order_sync_service()
    if svc is None:
        return jsonify({"ok": False, "error": "서비스 준비 중입니다."}), 503
    try:
        from .orders.sheets_adapter import _order_backend
        row = svc.sheets.find_row(order_id, marketplace, viewer=svc.viewer)
        if not row:
            return jsonify({"ok": False, "error": "주문을 찾을 수 없습니다."}), 404
        original = str(row.get("notes") or "")
        sourced = _SOURCED_MARK not in original
        if sourced:
            notes = _SOURCED_MARK + (" " + original if original else "")
        else:
            notes = original.replace(_SOURCED_MARK + " ", "").replace(_SOURCED_MARK, "")
        if not _order_backend().set_notes(order_id, marketplace, notes, expected=original,
                                          owner=row.get("user_id") or ""):
            return jsonify({"ok": False, "error": "주문이 변경됐어요. 새로고침 후 다시 확인하세요."}), 409
        return jsonify({"ok": True, "sourced": sourced})
    except Exception as exc:
        _log_order_op("error", "sourced_toggle", marketplace=marketplace, order_id=order_id, reason="internal_error", exc=exc)
        return jsonify({"ok": False, "error": "소싱 완료 표시 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500


@bp.post("/orders/bulk/tracking/preview")
def orders_tracking_preview():
    if not _check_auth():
        return jsonify(ok=False, error="로그인이 필요합니다."), 401
    svc = _get_order_sync_service()
    if not _track_markets(svc):
        return jsonify(ok=False, error="마켓에 연결된 계정에서 송장을 등록하세요."), 403
    data = request.get_json(silent=True)
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list) or not 1 <= len(items) <= 200:
        return jsonify(ok=False, error="주문을 1~200건 선택하세요."), 400
    from .orders.tracking_preview import checked_batch
    try:
        checked, _ = checked_batch(items, svc, _seller_id())
        return jsonify(ok=True, items=checked)
    except ValueError as exc:
        return jsonify(ok=False, error=str(exc)), 400
    except Exception:
        return jsonify(ok=False, error="주문을 확인하지 못했어요. 잠시 후 다시 시도하세요."), 503


@bp.post("/orders/bulk/tracking")
def orders_bulk_tracking():
    """일괄 운송장 등록 (Phase 129).

    Request body: {"items": [{"order_id": "...", "marketplace": "...", "courier": "...", "tracking_no": "..."}]}
    Response: {"ok": true, "results": [...]}
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    data = request.get_json(force=True, silent=True) or {}
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list) or len(items) > 200 or not all(isinstance(i, dict) for i in items):
        return jsonify(ok=False, error="주문을 1~200건 선택하세요."), 400
    if not items:
        _log_order_op("warning", "bulk_tracking_update", reason="empty_items")
        return jsonify({"ok": False, "error": "업데이트 항목이 없습니다."}), 400

    svc = _get_order_sync_service()
    if svc is None:
        _log_order_op("warning", "bulk_tracking_update", reason="service_unavailable")
        return jsonify({"ok": False, "error": "서비스 준비 중입니다."}), 503

    expected = {}
    # Revalidate the entire preview before the first market call.
    if any("preview_token" in item or "store" in item for item in items):
        from .orders.tracking_preview import checked_batch
        try:
            if not _track_markets(svc):
                raise ValueError
            checked, expected = checked_batch(items, svc, _seller_id())
            if checked != items:
                raise ValueError
        except ValueError:
            return jsonify(ok=False, tracking_not_sent=True,
                           error="주문 또는 송장 정보가 변경되어 한 건도 보내지 않았습니다. 다시 미리보기 하세요."), 409
        except Exception:
            return jsonify(ok=False, tracking_not_sent=True,
                           error="주문 확인에 실패해 한 건도 보내지 않았습니다. 다시 미리보기 하세요."), 503
    else:
        # Legacy clients receive per-row failures for missing fields.
        seen_orders, seen_numbers = set(), set()
        for item in items:
            oid, courier, number = (str(item.get(k) or "").strip() for k in ("order_id", "courier", "tracking_no"))
            if (oid and oid in seen_orders) or (courier and number and (courier, number) in seen_numbers):
                return jsonify(ok=False, tracking_not_sent=True, error="중복 주문 또는 송장이 있어 한 건도 보내지 않았습니다."), 400
            seen_orders.add(oid)
            seen_numbers.add((courier, number))

    results = []
    success_count = 0
    for item in items:
        order_id = str(item.get("order_id") or "").strip()
        marketplace = str(item.get("marketplace") or "").strip()
        courier = str(item.get("courier") or "").strip()
        tracking_no = str(item.get("tracking_no") or "").strip()
        if not order_id or not marketplace or not courier or not tracking_no:
            _log_order_op("warning", "bulk_tracking_update", marketplace=marketplace or "-", order_id=order_id or "-", reason="missing_item_fields")
            results.append(
                {
                    "order_id": order_id,
                    "marketplace": marketplace,
                    "ok": False,
                    "error": "주문번호/마켓/택배사/운송장 번호를 모두 입력하세요.",
                }
            )
            continue
        try:
            res = svc.update_tracking(
                order_id,
                marketplace,
                courier,
                tracking_no,
                **({"preview_order": expected[marketplace, order_id]} if expected else {}),
            )
            ok = bool(res.get("ok"))
            if ok:
                success_count += 1
            else:
                _log_order_op("warning", "bulk_tracking_update", marketplace=marketplace,
                              order_id=order_id, reason="market_not_updated")
            # F45: 실패면 **사유와 마켓 응답 원문**이 같이 간다(한 줄 「실패」로 끝내지 않는다).
            results.append({
                "order_id": order_id, "marketplace": marketplace, "ok": ok,
                "local_ok": bool(res.get("local_ok")),
                "tracking_unknown": bool(res.get("tracking_unknown")),
                "tracking_not_sent": bool(res.get("tracking_not_sent")),
                "market_supported": bool(res.get("market_supported", True)),
                "error": res.get("error", ""),
                "error_body": res.get("error_body", ""),
                "http_status": res.get("http_status"),
            })
        except Exception as exc:
            _log_order_op("error", "bulk_tracking_update", marketplace=marketplace, order_id=order_id, reason="internal_error", exc=exc)
            results.append({"order_id": order_id, "marketplace": marketplace, "ok": False, "error": "운송장 등록 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."})

    failed_count = len([x for x in results if not x.get("ok")])
    return jsonify({"ok": failed_count == 0, "success_count": success_count, "failed_count": failed_count, "results": results})


@bp.post("/orders/bulk/status")
def orders_bulk_status():
    """선택 주문 일괄 상태 변경."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    data = request.get_json(force=True, silent=True) or {}
    items = data.get("items") or []
    next_status = str(data.get("next_status") or "").strip().lower()
    reason = str(data.get("reason") or "").strip()

    if not items:
        _log_order_op("warning", "bulk_status_update", reason="empty_items")
        return jsonify({"ok": False, "error": "상태를 변경할 주문이 없습니다."}), 400
    if not next_status:
        _log_order_op("warning", "bulk_status_update", reason="missing_next_status")
        return jsonify({"ok": False, "error": "변경할 상태를 선택하세요."}), 400

    svc = _get_order_sync_service()
    if svc is None:
        _log_order_op("warning", "bulk_status_update", reason="service_unavailable")
        return jsonify({"ok": False, "error": "서비스 준비 중입니다."}), 503

    results = []
    success_count = 0
    for item in items:
        order_id = str(item.get("order_id") or "").strip()
        marketplace = str(item.get("marketplace") or "").strip()
        if not order_id or not marketplace:
            _log_order_op("warning", "bulk_status_update", marketplace=marketplace or "-", order_id=order_id or "-", reason="missing_item_fields")
            results.append({"order_id": order_id, "marketplace": marketplace, "ok": False, "error": "주문 식별자가 올바르지 않습니다."})
            continue

        try:
            order_list = svc.list_orders(filters={"marketplace": marketplace, "search": order_id}, limit=10, offset=0)
            order = next((o for o in order_list if str(o.order_id) == str(order_id)), None)
            if order is None:
                _log_order_op("warning", "bulk_status_update", marketplace=marketplace, order_id=order_id, reason="order_not_found")
                results.append({"order_id": order_id, "marketplace": marketplace, "ok": False, "error": "주문을 찾을 수 없습니다."})
                continue

            current_status = order.status.value if hasattr(order.status, "value") else str(order.status)
            allowed_next = _ORDER_STATUS_TRANSITIONS.get(current_status, set())
            if next_status == current_status:
                results.append({"order_id": order_id, "marketplace": marketplace, "ok": True, "status": current_status, "unchanged": True})
                success_count += 1
                continue
            if next_status not in allowed_next:
                _log_order_op(
                    "warning",
                    "bulk_status_update",
                    marketplace=marketplace,
                    order_id=order_id,
                    reason=f"invalid_transition:{current_status}->{next_status}",
                )
                results.append(
                    {
                        "order_id": order_id,
                        "marketplace": marketplace,
                        "ok": False,
                        "error": _order_transition_error(current_status, next_status),
                        "allowed": sorted(allowed_next),
                    }
                )
                continue

            result = svc.update_status(order_id, marketplace, next_status, reason=reason)
            if result.get("ok"):
                success_count += 1
                results.append(
                    {
                        "order_id": order_id,
                        "marketplace": marketplace,
                        "ok": True,
                        "status": result.get("status") or next_status,
                        "adapter": result.get("adapter"),
                        "unchanged": result.get("unchanged", False),
                    }
                )
            else:
                _log_order_op("warning", "bulk_status_update", marketplace=marketplace, order_id=order_id, reason=result.get("error") or "update_failed")
                results.append({"order_id": order_id, "marketplace": marketplace, "ok": False, "error": result.get("error") or "상태 변경 실패"})
        except Exception as exc:
            _log_order_op("error", "bulk_status_update", marketplace=marketplace, order_id=order_id, reason="internal_error", exc=exc)
            results.append({"order_id": order_id, "marketplace": marketplace, "ok": False, "error": "상태 변경 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."})

    failed_count = len([x for x in results if not x.get("ok")])
    return jsonify({"ok": failed_count == 0, "success_count": success_count, "failed_count": failed_count, "results": results})


@bp.get("/orders/export.csv")
def orders_export_csv():
    """주문 목록 CSV 내보내기 (Phase 129)."""
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.url))
    import csv
    import io
    from flask import Response

    svc = _get_order_sync_service()
    if svc is None:
        _log_order_op("warning", "orders_export_csv", reason="service_unavailable")
        return Response(
            "주문 서비스가 준비 중입니다. 잠시 후 다시 시도하세요.",
            status=503,
            mimetype="text/plain; charset=utf-8",
        )

    from .orders.tracking_claim import TrackingLookupError
    try:
        orders_list, _ = _order_selection(svc, _order_filters())
    except PermissionError:
        return Response("송장 조회 권한이 없습니다.", status=403)
    except TrackingLookupError:
        return Response("송장 보류 상태를 조회하지 못했습니다. 잠시 후 다시 시도하세요.", status=503)
    except Exception as exc:
        _log_order_op("error", "orders_export_csv", reason="internal_error", exc=exc)
        return Response(
            "주문 CSV 생성 중 오류가 발생했습니다. 잠시 후 다시 시도하세요.",
            status=500,
            mimetype="text/plain; charset=utf-8",
        )

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["주문번호", "마켓", "상태", "주문일시(한국)", "구매자", "결제액", "상품 종류", "택배사", "운송장번호", "메모"])
    from .orders.sheets_adapter import _parse_dt, _KST
    from .orders.monthly import safe_cell
    from .orders.models import SYNC_HOLDS
    for o in orders_list:
        hold = SYNC_HOLDS.get(o.status)
        writer.writerow([safe_cell(x) for x in (
            o.order_id, o.marketplace,
            hold or (o.status.value if hasattr(o.status, "value") else o.status),
            (_parse_dt(str(o.placed_at)) + _KST).isoformat() if o.placed_at else "",
            o.buyer_name_masked or "",
            "" if hold else str(o.total_krw),
            len(o.items),
            "" if hold else o.courier or "",
            "" if hold else o.tracking_no or "",
            o.notes or "",
        )])

    return Response(
        "\ufeff" + output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=orders.csv"},
    )


@bp.get("/api-status")
def api_status():
    """API 상태 페이지 (관리자 전용 — v17: 일반 유저에게 개발 안내 비노출)."""
    if not _check_auth():
        return redirect(url_for("seller_console.index"))
    if not _is_admin_user():
        return redirect(url_for("seller_console.index"))

    try:
        from src.utils.env_catalog import get_api_status as _get_api_status
        api_data = _get_api_status()
        # api_data 는 dict (categories, apis, summary, render_env_note)
        api_list = api_data.get("apis", [])
        summary = api_data.get("summary", {})
        categories = api_data.get("categories", [])
        render_env_note = api_data.get("render_env_note", "")
    except Exception as exc:
        logger.warning("API 상태 로드 실패: %s", exc)
        api_list = []
        summary = {}
        categories = []
        render_env_note = ""

    return render_template(
        "api_status.html",
        page="api_status",
        api_list=api_list,
        summary=summary,
        categories=categories,
        render_env_note=render_env_note,
    )


@bp.get("/api/status")
def api_status_alias():
    """API 상태 별칭 경로 (Phase 145)."""
    return redirect(url_for("seller_console.api_status"))


@bp.get("/api-status/json")
def api_status_json():
    """API 상태 JSON 응답 (관리자 전용 — v17)."""
    if not _check_auth() or not _is_admin_user():
        return jsonify({"ok": False, "error": "권한이 없습니다."}), 403
    try:
        from src.utils.env_catalog import get_api_status as _get_api_status
        data = _get_api_status()
        return jsonify({"ok": True, **data})
    except Exception as exc:
        logger.warning("API 상태 JSON 오류: %s", exc)
        # 내부 오류 메시지를 외부에 노출하지 않음
        return jsonify({"ok": False, "error": "API 상태 로드 중 오류가 발생했습니다."}), 500


@bp.get("/notifications")
def notifications():
    """알림 설정 페이지 (Phase 133)."""
    if not _check_auth():
        return redirect(url_for("seller_console.index"))

    from src.utils.env_catalog import is_active as _is_active
    from src.notifications.web_push import get_vapid_public_key, vapid_configured

    return render_template(
        "notifications.html", page="notifications", telegram_active=_is_active("telegram"), can_test_telegram=_is_admin_user(),
        push_key=get_vapid_public_key() if vapid_configured() else "",
    )


@bp.post("/notifications/test")
def notifications_test():
    """텔레그램 테스트 메시지 전송."""
    if not _check_auth():
        return jsonify(ok=False, error=_me_say("로그인이 필요합니다.")), 401
    if not _is_admin_user():
        return jsonify(ok=False, error=_me_say("관리자만 테스트 메시지를 보낼 수 있습니다.")), 403
    try:
        from src.notifications.telegram import send_telegram
        ok = send_telegram("고가브릿지 알림 테스트 메시지입니다.", urgency="info")
        if ok:
            return jsonify({"ok": True, "message": _me_say("텔레그램 메시지 전송 성공")})
        return jsonify({"ok": False, "message": _me_say("텔레그램 알림이 아직 연결되지 않았어요.")}), 200
    except Exception:
        logger.warning("텔레그램 테스트 오류")
        return jsonify({"ok": False, "error": _me_say("메시지 전송 중 오류가 발생했습니다.")}), 500


# ---------------------------------------------------------------------------
# 마이페이지 (Phase 133)
# ---------------------------------------------------------------------------

@bp.get("/me")
def my_page():
    """셀러 마이페이지 (Phase 133)."""
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.url))
    from flask import session as _session
    user_id = _session.get("user_id")
    user = None
    if user_id:
        try:
            from src.auth.user_store import get_store
            user = get_store().find_by_id(user_id)
        except Exception as exc:
            logger.warning("마이페이지 사용자 조회 실패: %s", exc)
    # 가입 기록(옛 시트)에 없는 로그인 — 이메일+비밀번호 계정은 PG에 산다. 읽기만 해서 이메일 인증 여부를 가져온다.
    #   못 읽거나 남의 행이면 None(모른다) — 화면은 모르는 것을 「미인증」이라고 쓰지 않는다.
    session_verified = None
    if user is None and user_id and _session.get("user_email"):
        try:
            from src.db import password_accounts_pg as _pa
            _row = _pa.get_by_email(_session.get("user_email")) or {}
            if str(_row.get("user_id") or "") == str(user_id):
                session_verified = bool(_row.get("email_verified"))
        except Exception as exc:
            logger.warning("마이페이지 비밀번호 계정 조회 실패: %s", exc)

    # v34 P0: 개인 전용 작업공간 — 내 플랜·토큰·연동 마켓·소싱처·수집 수(전부 본인 스코프, 가짜 0 금지)
    sid = _seller_id()
    plan, token_balance = "free", 0
    try:
        from . import billing_store
        _acc = billing_store.get_account(sid) or {}
        plan = _acc.get("plan", "free")
        token_balance = int(_acc.get("token_balance", 0) or 0)
    except Exception:
        pass
    markets_connected, markets_total = 0, 0
    try:
        from . import market_credentials as _mc
        markets_total = len(_mc.SUPPORTED_MARKETS)
        markets_connected = sum(1 for m in _mc.SUPPORTED_MARKETS if _mc.is_connected(sid, m))
    except Exception:
        pass
    sources_count = 0
    try:
        from .my_sources_store import list_sources as _list_my_sources
        sources_count = len(_my_source_rows(_list_my_sources))
    except Exception:
        pass
    # 수집 수 — 못 읽으면 None(모른다). 화면은 모르는 수를 0이라고 쓰지 않는다.
    collected_count = None
    try:
        from . import collect_history_store
        collected_count = int((collect_history_store.summary(seller_ids=_seller_identities()) or {}).get("total", 0))
    except Exception as exc:
        logger.warning("마이페이지 수집 수 조회 실패: %s", exc)
    from . import billing_store as _bs
    plan_meta = _bs.PLANS.get(plan, _bs.PLANS["free"])
    # 순찰 122b: 고급 기능 카드 — 왜 보이는지/숨겼는지 한 줄 + 토글(관리자·유료는 토글 대신 「항상 열림」)
    from . import advanced_gate as _ag
    _adv_admin = False
    try:
        _adv_admin = _is_admin_user()
    except Exception:
        _adv_admin = False
    _adv_pref = _ag.pref_on(sid)

    # 오너 지시 10-27 ①: 인증·허가 서류함(본인 것 · 관리자는 전 셀러 것도)
    from . import user_docs as _ud
    try:
        my_docs = []
        for _i in _seller_identities():
            my_docs += _ud.list_docs(_i)
        my_docs = list({d["id"]: d for d in my_docs}.values())
    except Exception as exc:                                     # noqa: BLE001
        logger.warning("마이페이지 서류함 조회 실패: %s", exc)
        my_docs = []
    all_docs = []
    if _adv_admin:
        try:
            all_docs = _ud.all_docs()
        except Exception as exc:                                 # noqa: BLE001
            logger.warning("마이페이지 전 셀러 서류 조회 실패: %s", exc)

    return render_template(
        "me.html",
        page="me",
        doc_kinds=_ud.KINDS,
        doc_min_date=_ud._today(),          # 12-31 라운드3(25): 지난 날짜는 달력에서부터 고를 수 없게
        my_docs=my_docs,
        all_docs=all_docs,
        advanced_summary=_ag.ADVANCED_SUMMARY,
        advanced_pref=_adv_pref,
        advanced_locked_open=bool(_adv_admin or _ag.is_paid(plan)),
        advanced_reason=_ag.visibility_reason(is_admin=_adv_admin, plan=plan, pref=_adv_pref),
        user=user,
        session_verified=session_verified,
        telegram_active=bool(os.getenv("TELEGRAM_BOT_TOKEN")),
        resend_active=bool(os.getenv("RESEND_API_KEY")),
        plan=plan,
        plan_meta=plan_meta,
        token_balance=token_balance,
        markets_connected=markets_connected,
        markets_total=markets_total,
        sources_count=sources_count,
        collected_count=collected_count,
    )



def _me_say(ko: str, /, **vars) -> str:
    """내 작업공간 · 요금제 · 계정 삭제 · 연결 키 · 알림 설정 화면이 받는 한 줄 — 영어로 등록된 그 화면이 부른 호출에서만 영어.

    문장만 옮긴다(언제 어떤 사유를 돌려주는지는 그대로). 한국어 모드 · 한국어 화면이 부른 호출은 적힌 한국어 그대로다."""
    from .i18n import tr
    return tr(ko, **vars)


def _me_msg(text):
    """아래층(저장소 · 서류함)이 한국어로 만든 사유를 내보낼 때 옮긴다 — 같은 조건에서만. 사전에 없는 문장은 한국어 그대로(KO 표)."""
    from .i18n import trmsg
    return trmsg(text)


def _delete_word(AD) -> str:
    """계정 삭제 확인 칸에 적는 낱말 — 영어 화면에서는 영어 낱말, 그 밖엔 예전 그대로."""
    from .i18n import screen_is_en
    return AD.CONFIRM_WORD_EN if screen_is_en() else AD.CONFIRM_WORD


@bp.post("/me/docs")
def my_docs_add():
    """오너 지시 10-27 ①: 인증·허가 서류 추가 — 번호는 셀러 본인이 넣는다."""
    if not _check_auth():
        return jsonify({"ok": False, "error": _me_say("로그인이 필요해요")}), 401
    from . import user_docs as _ud
    data = request.get_json(silent=True) or {}
    try:
        doc = _ud.add_doc(_seller_id(), kind=data.get("kind"), number=data.get("number"), issuer=data.get("issuer") or "",
                          valid_until=data.get("valid_until") or "", note=data.get("note") or "")
    except ValueError as exc:
        return jsonify({"ok": False, "error": _me_msg(str(exc))}), 400
    return jsonify({"ok": True, "doc": doc})


@bp.post("/me/docs/<doc_id>/delete")
def my_docs_delete(doc_id: str):
    """소프트 삭제 — 본인 서류만."""
    if not _check_auth():
        return jsonify({"ok": False, "error": _me_say("로그인이 필요해요")}), 401
    from . import user_docs as _ud
    ok = any(_ud.delete_doc(i, doc_id) for i in _seller_identities())
    return jsonify({"ok": ok, "error": "" if ok else _me_say("지울 서류를 찾지 못했어요")}), (200 if ok else 404)


@bp.post("/me/advanced")
def my_page_advanced_toggle():
    """순찰 122b: 「고급 기능 켜기」 토글 저장(본인 설정, 서버 저장, 되돌릴 수 있음). `{ok, on}` / 실패 `{ok:false,error}`."""
    if not _check_auth():
        return jsonify({"ok": False, "error": _me_say("로그인이 필요해요")}), 401
    from . import advanced_gate as _ag
    body = request.get_json(silent=True) or {}
    on = bool(body.get("on"))
    if not _ag.set_pref(_seller_id(), on):
        return jsonify({"ok": False, "error": _me_say("설정을 저장하지 못했어요")}), 500
    return jsonify({"ok": True, "on": on})

@bp.post("/me/deactivate")
def deactivate_account():
    """계정 비활성화 (soft delete, Phase 133)."""
    from flask import session as _session
    user_id = _session.get("user_id")
    if not user_id:
        return jsonify({"ok": False, "error": _me_say("로그인이 필요합니다.")}), 401
    try:
        from src.auth.user_store import get_store
        store = get_store()
        user = store.find_by_id(user_id)
        if user:
            user.active = False
            store.update(user)
        _session.clear()
        return jsonify({"ok": True, "message": _me_say("계정이 비활성화되었습니다.")})
    except Exception as exc:
        logger.warning("계정 비활성화 오류: %s", exc)
        return jsonify({"ok": False, "error": _me_say("계정 비활성화 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요.")}), 500


# ── 오너 11-26 감독 3a: 앱 안 「계정 삭제」 — 요청은 유저가, 실제 삭제는 오너가 관리자 화면에서 누를 때만 ──────────────
@bp.get("/me/delete")
def account_delete_page():
    if not _check_auth():
        return redirect(url_for("auth.login", next="/seller/me/delete"))
    from src.services import account_delete as AD
    uid = str(session.get("user_id") or "")
    return render_template("me_delete.html", pending=AD.pending_for(uid) if uid else None,
                           scope_delete=AD.SCOPE_DELETE, scope_keep=AD.SCOPE_KEEP, confirm_word=_delete_word(AD),
                           email=str(session.get("user_email") or session.get("email") or ""))


@bp.post("/me/delete")
def account_delete_request():
    from src.services import account_delete as AD
    uid = str(session.get("user_id") or "")
    if not uid:
        return jsonify({"ok": False, "error": _me_say("로그인이 필요합니다.")}), 401
    data = request.get_json(force=True, silent=True) or {}
    _word = str(data.get("confirm") or "").strip()
    if _word != AD.CONFIRM_WORD and _word.upper() != AD.CONFIRM_WORD_EN:      # 영어 화면은 영어 낱말을 적는다
        return jsonify({"ok": False, "error": _me_say("확인 칸에 「{word}」를 적어 주세요.", word=_delete_word(AD))}), 400
    try:
        rec = AD.request(uid, str(session.get("user_email") or session.get("email") or ""), str(data.get("reason") or ""))
    except Exception as exc:                                     # noqa: BLE001 — 거짓 접수 금지
        logger.warning("[계정 삭제] 요청 저장 실패: %s", exc)
        return jsonify({"ok": False, "error": _me_say("요청을 저장하지 못했어요 — 잠시 뒤 다시 눌러 주세요.")}), 502
    session.clear()
    return jsonify({"ok": True, "id": rec["id"], "message": _me_say("삭제 요청을 받았어요. 7일 안에 지우고, 그 전에 다시 로그인하면 요청을 거둘 수 있어요.")})


@bp.post("/me/delete/cancel")
def account_delete_cancel():
    from src.services import account_delete as AD
    uid = str(session.get("user_id") or "")
    if not uid:
        return jsonify({"ok": False, "error": _me_say("로그인이 필요합니다.")}), 401
    return jsonify({"ok": bool(AD.cancel(uid))})


@bp.get("/admin/account-deletes")
def admin_account_deletes():
    if not _is_admin_user():
        return jsonify({"ok": False, "error": "관리자만 볼 수 있어요."}), 403
    from src.services import account_delete as AD
    return render_template("admin_account_deletes.html", rows=list(reversed(AD.rows())))


@bp.post("/admin/account-deletes/<req_id>/execute")
def admin_account_delete_execute(req_id):
    """오너 탭으로만 — 두 번째 확인으로 요청 번호를 그대로 받는다."""
    if not _is_admin_user():
        return jsonify({"ok": False, "error": "관리자만 실행할 수 있어요."}), 403
    data = request.get_json(force=True, silent=True) or {}
    if str(data.get("confirm") or "") != req_id:
        return jsonify({"ok": False, "error": "확인 값이 요청 번호와 달라요."}), 400
    from src.services import account_delete as AD
    out = AD.execute(req_id, by=str(session.get("user_email") or session.get("email") or session.get("user_id") or ""))
    return jsonify(out), (200 if out.get("ok") else (400 if "error" in out else 207))


@bp.get("/pricing")
def pricing():
    """마진 계산기 페이지."""
    if not _check_auth():
        return redirect(url_for("seller_console.index"))

    all_marketplaces = [
        {"id": "coupang", "label": "쿠팡"},
        {"id": "smartstore", "label": "스마트스토어"},
        {"id": "11st", "label": "11번가"},
        {"id": "kohganemultishop", "label": _woo_label()},
        {"id": "shopify", "label": "쇼피파이"},
    ]
    from src.price import target_margin_pct
    return render_template(
        "pricing_console.html",
        page="pricing",
        all_marketplaces=all_marketplaces,
        default_currencies=["KRW", "USD", "JPY", "EUR", "CNY"],
        default_target_margin=target_margin_pct(),
    )


@bp.get("/margin")
def margin_alias():
    """마진 계산기 별칭 경로 (Phase 145)."""
    return redirect(url_for("seller_console.pricing"))


@bp.post("/pricing/calc")
def pricing_calc():
    """단일 마켓 마진 계산 (JSON).

    Request body: 계산 파라미터
    Response: {"ok": true, "result": {...}}
    """
    return _pricing_response(compare=False)


@bp.post("/pricing/compare")
def pricing_compare():
    """여러 마켓 동시 비교 (JSON)."""
    return _pricing_response(compare=True)


def _pricing_response(*, compare):
    """단일·비교·공개 계산이 같은 비용과 목표 마진을 사용한다."""
    import os
    from src.price import PricingError, commission_pct
    from .margin_calculator import CostInput, MarginCalculator, MarketInput, default_target_margin
    data = request.get_json(force=True, silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"ok": False, "error": "입력한 값을 읽지 못했어요. 화면을 새로고침한 뒤 다시 계산해 주세요."}), 400

    def number(key, default):
        value = Decimal(str(data.get(key, default)))
        if not value.is_finite() or value < 0:
            raise ValueError
        return value

    try:
        qty = number("qty", 1)
        buy = number("buy_price", 0)
        if not buy or not qty or qty != int(qty):
            raise ValueError
        target = number("target_margin_pct", default_target_margin())
        if target >= 100:
            raise ValueError
        fx = data.get("fx_override") or data.get("fx_rate")
        cost = CostInput(
            buy_price=buy, buy_currency=str(data.get("currency", "USD")).upper(), qty=int(qty),
            forwarder_fee=number("forwarder_fee", None) if "forwarder_fee" in data else None,
            international_shipping=number("international_shipping", None) if "international_shipping" in data else None,
            domestic_shipping=number("domestic_shipping", data.get("shipping_fee"))
            if "domestic_shipping" in data or "shipping_fee" in data else None,
            customs_rate=number("customs_rate", Decimal(os.getenv("CUSTOMS_RATE_DEFAULT", "0.20")) * 100) / 100,
            customs_threshold_krw=number("customs_threshold_krw", os.getenv("CUSTOMS_THRESHOLD_KRW", "150000")),
            fx_override=Decimal(str(fx)) if fx is not None else None,
        )
        sell = number("sell_price", None) if data.get("sell_price") not in (None, "") else None
        if sell == 0:
            raise ValueError
        calc = MarginCalculator()
        if compare:
            markets = data.get("marketplaces") or ["coupang", "smartstore", "11st", "kohganemultishop"]
            if not isinstance(markets, list) or not all(isinstance(m, str) for m in markets):
                raise ValueError
            # 12-30 2차 감독(19): 수수료를 모르는 마켓에 화면에서 직접 적어 본 수수료율(%) — 0 초과 100 미만 숫자만 받는다.
            # 계산해 보기용이라 저장하지도 마켓에 보내지도 않고, 마켓에서 확인된 수수료는 덮어쓰지 않는다.
            manual = {}
            typed = data.get("commissions")
            for mp, value in (typed.items() if isinstance(typed, dict) else ()):
                if mp not in markets or isinstance(value, bool) or commission_pct(mp)[0] is not None:
                    continue
                try:
                    pct = Decimal(str(value).strip())
                except (ArithmeticError, ValueError):
                    continue
                if pct.is_finite() and 0 < pct < 100:
                    manual[mp] = pct
            results = calc.compare_marketplaces(cost, markets, sell_price=sell, target_margin_pct=target,
                                                commissions=manual or None)

            # 12-31 걸어보기 4: 장부·정산이 「추정」으로 쓰는 마켓 기본 수수료율과 **같은 값**을 알려 준다(계산기가 스스로 쓰지는 않는다 —
            #   셀러가 「추정 …%로 계산해 보기」를 눌렀을 때만 직접 적은 값처럼 들어온다).
            def _default_fee(mp):
                if commission_pct(mp)[0] is not None:
                    return None
                try:
                    from .net_profit import _fee
                    pct, estimated = _fee(mp)
                    if not estimated or not (0 < pct < 100):
                        return None
                    text = format(pct.normalize(), "f")
                    return text if "." in text else text + ".0"
                except Exception:
                    return None

            return jsonify({"ok": True, "results": [{**_result_to_dict(r), "fee_manual": r.marketplace in manual,
                                                     "default_fee_pct": _default_fee(r.marketplace)} for r in results],
                            "target_margin_pct": str(target)})
        mp = str(data.get("marketplace", "coupang"))
        rate = number("market_fee_rate", 0) if "market_fee_rate" in data else commission_pct(mp)[0]
        market = MarketInput(marketplace=mp, commission_rate=rate or Decimal("0"),
                             fee_known=rate is not None, pg_fee_rate=number("pg_fee_rate", 0),
                             target_margin_pct=target)
        return jsonify({"ok": True, "result": _result_to_dict(calc.calculate(cost, market, sell_price=sell))})
    except (TypeError, ValueError, ArithmeticError, PricingError):
        return jsonify({"ok": False, "error": "매입가·통화·환율과 비용 입력값을 확인해 주세요."}), 400


@bp.post("/pricing/apply")
def pricing_apply():
    """계산기에는 원가와 마켓 계정을 대조할 수 있는 상품 연결이 없다."""
    return jsonify(ok=False, error="계산기에서는 판매가를 바꿀 수 없어요. 해당 마켓의 값 맞추기에서 상품과 현재가를 확인해 주세요."), 409


@bp.get("/market-status")
def market_status():
    """마켓 상품 현황 페이지 (기존 URL 유지 — /seller/markets로 리다이렉트)."""
    return redirect(url_for("seller_console.markets_overview"))


@bp.get("/markets")
def markets_overview():
    """마켓 현황 — 스토어별 판매중·승인대기·반려·품절 건수 + 등록 목록(한 건 = 한 줄). 원천은 실제 등록 기록."""
    if not _check_auth():
        return redirect(url_for("seller_console.index"))
    from . import my_listings as ML

    store = (request.args.get("store") or "").strip()
    state = ML.norm_state(request.args.get("state"))
    search = (request.args.get("search") or "").strip()
    page_num = max(1, request.args.get("page", 1, type=int))
    shared = _shared_markets()
    rows, error_msg = [], ""
    try:
        rows = _my_listings()
    except Exception as exc:
        logger.warning("마켓 현황 읽기 실패: %s", exc)
        from .i18n import tr
        error_msg = tr("등록 기록을 읽지 못했어요. 잠시 뒤 새로고침해 주세요.")

    country = (request.args.get("country") or "").strip().upper()
    scoped = ML.pick(rows, store=store, q=search)
    if country:
        scoped = [r for r in scoped if r["country"] == country]
    picked = ML.pick(scoped, state=state)
    pages = max(1, -(-len(picked) // 50))
    page_num = min(page_num, pages)
    filters = {"country": country, "store": store, "state": state, "search": search}
    tabs = ML.tabs(scoped)
    for t in tabs:
        t["url"] = _query_url("/seller/markets", filters, state=t["code"]) + "#list"
    stores = ML.stores(rows, shared=shared, seller_id=_seller_id())
    for x in stores:
        x["urls"] = {k: _query_url("/seller/markets", {"store": x["store"], "state": k}) + "#list" for k in ("", *ML.BUCKET_NAMES)}
    from .market_integration_diagnostics import MARKET_GUIDES
    hubs = []
    for code in ("coupang", "smartstore", "11st", "woocommerce", "shopify", "amazon", "ebay", "shopee"):
        meta = _marketplace_meta(code)
        matching = [x for x in stores if x["base"] == {"11st": "elevenst"}.get(code, code)]
        hubs.append(dict(marketplace=code, label=meta["label"], country=meta["country"],
                         currency=meta["currency"], integration_supported=code in MARKET_GUIDES,
                         status_label="준비 중", last_synced_at=ML.last_checked([r for r in rows if r["base"] == code]),
                         total=sum(x["total"] for x in matching), active=sum(x["n"]["sale"] for x in matching)))
    return render_template(
        "markets.html", market_hub_cards=hubs, country_filters=sorted({x["country"] for x in hubs if x["country"]}), page="market_status", stores=stores, items=picked[(page_num - 1) * 50:page_num * 50],
        hand_markets=_hand_market_cards(),
        tabs=tabs, filters=filters, total=len(picked), error_msg=error_msg, last_checked=ML.last_checked(rows),
        sheet_count=sum(1 for r in rows if r["origin"] == "sheet"), page_num=page_num, pages=pages,
        prev_url=_query_url("/seller/markets", filters, page=page_num - 1) + "#list" if page_num > 1 else "",
        next_url=_query_url("/seller/markets", filters, page=page_num + 1) + "#list" if page_num < pages else "",
    )


@bp.get("/markets/status")
def markets_status():
    """JSON: 스토어별 건수 — 마켓 현황 화면과 같은 자료."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    from . import my_listings as ML
    try:
        rows = _my_listings(sheet=False)
        summaries = [{"marketplace": x["store"], "label": x["name"], "active": x["n"]["sale"], "out_of_stock": x["n"]["soldout"],
                      "error": x["n"]["rejected"], "pending": x["n"]["wait"], "suspended": x["n"]["stopped"],
                      "unchecked": x["n"]["unchecked"], "total": x["total"], "last_synced_at": x["checked_at"] or None}
                     for x in ML.stores(rows, shared=_shared_markets(), seller_id=_seller_id())]
        return jsonify({"summaries": summaries, "fetched_at": datetime.now(timezone.utc).isoformat(), "source": "registrations"})
    except Exception as exc:
        logger.warning("markets_status API 오류: %s", exc)
        return jsonify({"error": "마켓 상태 조회 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500


@bp.post("/markets/sync")
def markets_sync():
    """등록된 상품의 지금 상태를 마켓에 묻는다 — 오래 확인 안 한 것부터 몇 건씩(화면이 남은 건수가 0이 될 때까지 이어 부른다).

    요청: `{marketplace: 스토어 코드|"all", since: 시작 시각(ISO), skip: [실패한 줄 키]}`
    응답: `{ok, checked, changed, failed: [{title, store_name, reason}], remaining, results: {스토어: 확인 수}}`
    하나도 확인하지 못했고 실패가 있으면 `ok`는 거짓이다."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    from . import my_listings as ML
    data = request.get_json(force=True, silent=True) or {}
    store = str(data.get("marketplace") or "all").strip()
    since = str(data.get("since") or datetime.now(timezone.utc).isoformat())
    skip = {str(k) for k in data.get("skip") or []}
    try:
        todo = [r for r in ML.pick(_my_listings(sheet=False), store="" if store == "all" else store)
                if r["can_check"] and r["key"] not in skip and (r["checked_at"] or "") < since]
        todo.sort(key=lambda r: r["checked_at"] or "")
        batch = todo[:ML.CHECK_BATCH]
        res = ML.check_rows(batch, _seller_identities(), shared=_shared_markets())
        results: dict = {} if store == "all" else {store: 0}
        for r, x in zip(batch, res):
            k = r["store"] if store == "all" else store
            results[k] = results.get(k, 0) + (1 if x["ok"] else 0)
        from .i18n import screen_is_en
        if screen_is_en():                                       # 영어 화면이 부른 호출만 — 사람용 칸을 사전으로 옮긴다(값은 그대로)
            res = [_sync_row_en(r, x) for r, x in zip(batch, res)]
        bad = [x for x in res if not x["ok"]]
        done = len(res) - len(bad)
        return jsonify({"ok": bool(done or not bad), "since": since, "checked": done, "changed": sum(1 for x in res if x.get("changed")),
                        "failed": bad, "remaining": len(todo) - len(batch), "results": results, "rows": res})
    except Exception as exc:
        logger.warning("markets_sync API 오류: %s", exc)
        from .i18n import tr
        return jsonify({"ok": False, "error": tr("마켓 상태를 확인하지 못했어요. 잠시 뒤 다시 눌러 주세요.")}), 500


def _sync_row_en(row: dict, out: dict) -> dict:
    """상태 확인 결과 한 줄의 사람용 칸(스토어·상태 낱말·사유·확인 문장)을 영어로 — 영어로 등록된 화면이 불렀을 때만 쓴다.

    한국어 문장은 만든 자리(`my_listings.check_rows`)에 그대로 두고, 여기서 보여 줄 때만 사전으로 옮긴다."""
    from .i18n import tr, trl, won
    x = dict(out)
    for k in ("word", "reason", "store_name"):
        if x.get(k):
            x[k] = trl(x[k])
    if x.get("ok") and x.get("message"):
        who, word = trl(row.get("store_name") or ""), x.get("word") or ""
        x["message"] = (tr("{who} · {word} · {price}으로 확인했어요", who=who, word=word, price=won(x["price"])) if x.get("price")
                        else tr("{who} · {word}으로 확인했어요", who=who, word=word))
    return x


@bp.post("/markets/shopify/check-connection")
def markets_shopify_check_connection():
    """JSON: Shopify 연결 자가진단."""
    if not _check_auth():
        return jsonify({"ok": False, "status": "unauthorized", "message": "로그인이 필요합니다."}), 401

    try:
        from src.markets.adapters.shopify import ShopifyAdapter
        from . import market_credentials as mc

        with mc.temp_env(mc.all_credential_env(_seller_id())):
            result = ShopifyAdapter().check_connection()
        return jsonify(result), 200
    except Exception as exc:
        logger.warning("markets_shopify_check_connection API 오류: %s", exc)
        return jsonify(
            {
                "ok": False,
                "status": "internal_error",
                "message": "쇼피파이 연결 확인 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요.",
            }
        ), 500


#: 진단 안내 문구에 박혀 있는 오너 자체몰 주소 — 다른 셀러에게는 「내 쇼핑몰」로 읽혀야 한다.
_OWNER_SHOP_HOST = "kohganemultishop.org"


def _without_owner_shop(payload):
    """공유 사용자가 아니면 진단 결과 문구의 오너 자체몰 주소를 「내 쇼핑몰」로 바꾼다(공유 사용자·서버는 그대로)."""
    if not _owner_store_denied():
        return payload
    try:
        return json.loads(json.dumps(payload, ensure_ascii=False).replace(_OWNER_SHOP_HOST, "내 쇼핑몰"))
    except (TypeError, ValueError):                              # 못 바꾸면 보내지 않는다(닫는 쪽)
        return [] if isinstance(payload, list) else {}


def _seller_diagnostic(result):
    """일반 판매자에게는 진단 결과의 기술 원문(설정 이름·단계별 원문·문서 경로)을 빼고 쉬운 한 줄만 보낸다. 관리자는 그대로."""
    if not _plain_seller_view():
        return result
    from .i18n import tr
    from .market_integration_diagnostics import seller_safe_result
    return seller_safe_result(result, say=tr)


@bp.get("/markets/integration-diagnostics")
def markets_integration_diagnostics():
    """JSON: 마켓 실연동 smoke 진단."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401

    try:
        from .market_integration_diagnostics import normalize_market_diagnostic_result, run_all_market_diagnostics
        from . import market_credentials as mc

        with mc.temp_env(mc.all_credential_env(_seller_id())):
            results = [normalize_market_diagnostic_result(item) for item in run_all_market_diagnostics()]
        results = [_seller_diagnostic(item) for item in results]
        return jsonify({"ok": True, "results": _without_owner_shop(results)}), 200
    except Exception as exc:
        logger.warning("markets_integration_diagnostics API 오류: %s", exc)
        from .i18n import tr
        return jsonify({"ok": False, "error": tr("마켓 연결 진단 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요.")}), 500


@bp.post("/markets/integration-diagnostics")
def markets_integration_diagnostics_refresh():
    """JSON: 단일 마켓 smoke 진단 재실행."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401

    data = request.get_json(force=True, silent=True) or {}
    market = str(data.get("market") or "").strip().lower()
    if not market:
        from .i18n import tr
        return jsonify({"ok": False, "error": tr("market 값이 필요합니다.")}), 400

    try:
        from .market_integration_diagnostics import normalize_market_diagnostic_result, run_market_diagnostic
        from . import market_credentials as mc

        with mc.temp_env(mc.all_credential_env(_seller_id())):
            result = normalize_market_diagnostic_result(run_market_diagnostic(market))
        return jsonify({"ok": True, "result": _without_owner_shop(_seller_diagnostic(result))}), 200
    except KeyError:
        from .i18n import tr
        return jsonify({"ok": False, "error": tr("지원하지 않는 마켓입니다.")}), 404
    except Exception as exc:
        logger.warning("markets_integration_diagnostics_refresh API 오류 (%s): %s", market, exc)
        from .i18n import tr
        return jsonify({"ok": False, "error": tr("마켓 연결 진단 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요.")}), 500


# ---------------------------------------------------------------------------
# 셀프서비스 마켓 연결 (SaaS 대비) — 셀러가 직접 키 입력/테스트/저장
# ---------------------------------------------------------------------------

def _seller_id() -> str:
    """현재 셀러 식별자. 단일 테넌트(오너)/요청 컨텍스트 밖에서는 'default'."""
    if _bearer_uid():
        return _bearer_uid()
    try:
        return str(session.get("user_id") or session.get("user_email") or "default")
    except Exception:
        return "default"


def _seller_identities() -> set:
    """현재 사용자의 식별자 집합(user_id + email + 기본키) — 수집 저장 seller_id와
    이력 필터 seller_id가 별칭(user_id vs email)으로 어긋날 때도 본인 항목을 보이게
    하는 관용 매칭용(v9 P0). 모두 '본인' 값이라 타 셀러 누출 없음.
    """
    if _bearer_uid():
        return {_bearer_uid()}                     # 토큰 신원 한 사람 — 세션 값과 섞지 않는다
    ids = set()
    try:
        for v in (session.get("user_id"), session.get("user_email")):
            if v:
                ids.add(str(v))
    except Exception:
        pass
    ids.add(_seller_id())
    return ids


def extension_open_url(url: str) -> str:
    """F49-T — **확장으로 열** 주소. 타오바오 계열만, 진입 마커(`kgpsrc=app`)를 붙인다(v17 P0 —
    유저가 호스트를 꺼 놨어도 앱이 띄운 탭엔 수집기가 뜬다). 그 밖은 빈 문자열."""
    from src.collectors.share_text import is_taobao_family
    u = str(url or "").strip()
    if not u.startswith(("http://", "https://")) or not is_taobao_family(u):
        return ""
    return u + ("&" if "?" in u else "?") + "kgpsrc=app"


def _get_owned_item(item_id: str) -> "dict | None":
    """수집 항목 단건 — 목록과 동일한 관용 식별자 스코프로 조회(v30 단일소스).

    목록(list_items)은 seller_ids 집합으로 보여주는데 상세/저장이 exact seller_id로
    조회하면 별칭(user_id vs email) 불일치 시 목록엔 보이는데 클릭하면 404가 났다(v30 회귀).
    같은 스코프(seller_ids)로 통일해 재발을 막는다.
    """
    try:
        from .collect_history_store import get as history_get
        return history_get(item_id, seller_ids=_seller_identities())
    except Exception as exc:
        logger.warning("수집 항목 조회 실패(id=%s): %s", item_id, exc)
        return None


def _diag_market_key(market: str) -> str:
    """자격증명 마켓 키 → 진단 서브시스템 키 (11번가만 상이)."""
    return "11st" if market == "elevenst" else market


def _connect_market_key(market: str) -> str:
    """진단/URL 키 → 자격증명 저장 키 (11st → elevenst)."""
    m = (market or "").strip().lower()
    return "elevenst" if m == "11st" else m


@bp.get("/markets/connect")
def markets_connect():
    """셀프서비스 마켓 연결 관리 화면 (전체)."""
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.url))
    from . import market_credentials as mc
    from .market_guide import guide_map

    seller = _seller_id()
    statuses = mc.all_status(seller)
    chips = [{"market": s["market"], "label": s["label"], "connected": s["connected"]} for s in statuses]
    return render_template(
        "markets_connect.html", page="markets",
        hand_markets=_hand_market_cards(),
        market_statuses=statuses, market_chips=chips, single_market=None, guide_entry=None,
        guide_map=guide_map(not _owner_store_denied()), coupang_accounts=_coupang_account_cards(seller), naver_as_rows=_naver_as_rows(),
        **_connect_ip_ctx(),
    )


def _naver_as_rows() -> list:
    """Y7-L — 연동 화면 스마트스토어 「A/S 전화번호」 줄. 공유 사용자 = 스토어별(셰고가·고코스모스), 그 밖 = 내 스토어 하나.
    값: 설정 → 서버 환경변수(공유 사용자만 — Z6 폴백 규칙). env 이름은 화면에 쓰지 않는다."""
    try:
        from src.uploaders import naver_as as _nas
        from src.uploaders.naver_uploader import NaverSmartStoreUploader
        from . import market_credentials as mc
        shared = _shared_markets()
        allow_env = mc.env_fallback_allowed()

        def _env(acct):
            if not allow_env:
                return ""
            return NaverSmartStoreUploader(account=acct or None)._acct_env("NAVER_AS_PHONE")
        return _nas.rows(shared, _env, seller_id=_seller_id())
    except Exception as exc:                                       # noqa: BLE001 — 칸이 없으면 화면만 덜 그린다
        logger.warning("[마켓 연결] A/S 전화 줄 실패: %s", exc)
        return []


@bp.post("/markets/naver-as")
def markets_naver_as_save():
    """Y7-L — 스마트스토어 A/S 전화번호 저장(셀러 설정 · 공유 사용자는 한 벌). 빈 칸은 그 스토어 설정 지움(서버 기본값으로)."""
    from .i18n import tr
    if not _check_auth():
        return jsonify({"ok": False, "error": tr("로그인이 필요합니다.")}), 401
    from src.uploaders import naver_as as _nas
    data = request.get_json(force=True, silent=True) or {}
    shared = _shared_markets()
    allowed = {a for a, _l in _nas.STORES} if shared else {_nas.DEFAULT}
    values = {str(k): str(v or "") for k, v in (data.get("values") or {}).items() if str(k) in allowed}
    if not values:
        return jsonify({"ok": False, "error": tr("저장할 스토어가 없어요.")}), 400
    # 줄의 이름·출처 낱말은 화면이 그대로 그린다 — 부른 화면의 언어로 내보낸다(한국어 화면은 받은 값 그대로)
    from .i18n import trl
    source = {"설정": tr("설정", _ctx="as phone source"), "없음": tr("없음", _ctx="as phone source"),
              "서버 기본값": tr("기본 번호")}

    def _rows(raw):
        return [dict(r, label=trl(r.get("label")), source=source.get(r.get("source"), tr(r.get("source") or "")))
                for r in raw]
    # 저장하기 **전에** 무엇이 바뀌는지 정한다 — 바뀌는 게 없으면 저장하지 않고, 저장했다고도 말하지 않는다.
    before = {str(r.get("account")): r.get("source") for r in _naver_as_rows()}
    filled = [k for k, val in values.items() if val.strip()]
    blank = [k for k in values if k not in filled]
    cleared = [k for k in blank if before.get(k) == "설정"]
    if not filled and not cleared:
        has_default = any(before.get(k) == "서버 기본값" for k in blank)
        return jsonify({"ok": False, "rows": _rows(_naver_as_rows()),
                        "error": tr("바뀐 것이 없어요. 비워 둔 칸에는 기본 번호가 들어가요.") if has_default
                        else tr("번호가 비어 있어요. 번호를 넣고 저장해 주세요.")})
    try:
        _nas.save(values, seller_id=_seller_id(), shared=shared)
    except ValueError as exc:
        return jsonify({"ok": False, "error": tr(str(exc))}), 400
    logger.info("[마켓 연결] A/S 전화 저장 seller=%s 스토어=%s 지움=%s", _seller_id()[:12], sorted(filled), sorted(cleared))
    after = _naver_as_rows()
    if filled and cleared:
        message = tr("A/S 전화번호를 저장했어요. 비운 칸의 번호는 지웠어요.")
    elif filled:
        message = tr("A/S 전화번호를 저장했어요.")
    elif any(r.get("source") == "서버 기본값" for r in after if str(r.get("account")) in cleared):
        message = tr("A/S 전화번호를 지웠어요. 이제 기본 번호가 들어가요.")
    else:
        message = tr("A/S 전화번호를 지웠어요.")
    return jsonify({"ok": True, "rows": _rows(after), "message": message})


def _coupang_account_cards(seller: str) -> list:
    """X0(오너 2026-10-04): 마켓 연결 › 쿠팡 — **계정별 카드**(고가네 A01381223 · 우주대행 A01504840).

    서버에 계정 접두 자격이 있는 오너 서버에서만(다른 셀러는 「쿠팡」 한 장 그대로). 칸 값은 등록이 읽는 순서 그대로:
    저장된 계정 프로필(DB) → 서버 환경변수(계정 접두, 고가네는 무접두 폴백). 키 값은 안 싣는다(출처만).
    """
    try:
        from .market_cred_view import coupang_account_choices
        if not coupang_account_choices():
            return []
        from . import market_credentials as mc
        from .coupang_shipping_lookup import _uploader
        from src.pipeline.coupang_replicate import COUPANG_ACCOUNTS, coupang_key_source
    except Exception as exc:
        logger.warning("[마켓 연결] 쿠팡 계정 카드 준비 실패: %s", exc)
        return []
    labels = {f["env"]: f["label"] for f in mc.MARKET_CRED_FIELDS["coupang"]}
    cards = []
    for acct, meta in COUPANG_ACCOUNTS.items():
        src = coupang_key_source(acct)
        saved = mc.account_profile(seller, acct)
        try:
            up = _uploader(acct)
        except Exception:
            up = None
        pfx = mc.COUPANG_ACCOUNT_PREFIX[acct]
        fields = []
        for env in mc.COUPANG_SHIPPING_ENVS:
            if env in saved:
                val, where = saved[env], "저장값"
            else:
                val = (up._ship_env(env) if up is not None else "") or ""
                where = (f"서버 환경변수 {pfx}_{env[len('COUPANG_'):]}" if os.getenv(f"{pfx}_{env[len('COUPANG_'):]}", "").strip()
                         else ("서버 환경변수 " + env if val else ""))
            fields.append({"env": env, "label": labels.get(env, env), "value": val, "source": where})
        cards.append({"account": acct, "label": meta["label"], "vendor_id": src.get("vendor_id") or meta["vendor_id"],
                      "key_source": src["key_source"], "key_env": src["key_env"], "ready": src["ready"],
                      "note": src.get("note") or "", "fields": fields,
                      "overseas_env": f"{pfx}_OVERSEAS_OUTBOUND_SHIPPING_PLACE_CODE"})
    return cards


def _connect_ip_ctx() -> dict:
    """markets_connect.html이 IP 안내에 쓰는 컨텍스트 — **한 군데서만 만든다.**

    전체 화면과 단일 마켓 화면이 같은 템플릿을 렌더한다. 여기서 각자 채우면 한쪽만 고쳐져
    화면마다 다른 IP를 안내하게 된다(S1에서 잡은 것과 같은 결함 유형).
    """
    return {
        "server_ip": _server_outbound_ip(),
        # S2 — Render 아웃바운드 IP는 복수. 하나만 등록하면 다른 IP로 나갈 때 다시 막힌다.
        "server_ips": _server_outbound_ips(),
        "server_ips_complete": bool((os.getenv("SERVER_OUTBOUND_IP") or "").strip()),
        "allowlist_ips": _allowlist_ips(),
    }


def _allowlist_ips() -> dict:
    """마켓별 **허용 목록에 등록할 IP** — 발신 경로에서 파생한다(하드코딩 0).

    ★ S2-b 확정(오너 2026-09-02): 게이트 마켓(쿠팡·스마트스토어)은 릴레이 고정 IP **하나**만
      등록해야 한다. 여기에 Render 아웃바운드를 적는 게 재발 지뢰였다 — 공유 대역이라 값이 바뀐다.
      게이트가 아닌 마켓(11번가·우커머스·쇼피파이)은 실제로 Render에서 직발하므로 그쪽이 맞다.
    """
    from src import market_relay as mr

    render_ips = _server_outbound_ips()
    render_complete = bool((os.getenv("SERVER_OUTBOUND_IP") or "").strip())
    out = {}
    for market in ("coupang", "smartstore", "elevenst", "woocommerce", "shopify"):
        if mr.ip_gated(market):
            try:
                relay_ip = mr.relay_outbound_ip(market)
            except mr.RelayRequired:
                relay_ip = ""
            out[market] = {
                "ips": [relay_ip] if relay_ip else [],
                "source": "relay",
                "complete": bool(relay_ip),
            }
        else:
            out[market] = {"ips": render_ips, "source": "render", "complete": render_complete}
    return out


# 서버 아웃바운드 IP 캐시(쿠팡/네이버 허용 IP 등록용 — 화면에 복사 제공)
_SERVER_IP_CACHE = {"ip": None, "tried": False}


def _server_outbound_ips() -> list:
    """서버 아웃바운드 IP **목록**(S2).

    Render는 리전당 아웃바운드 IP가 **여러 개**다. 실행 중 조회로 얻는 건 그중 **지금 나간 하나**뿐이라,
    그것만 등록하면 다른 IP로 나가는 순간 다시 막힌다(11번가 -997·쿠팡 IP 거부의 재발 경로).
    그래서 `SERVER_OUTBOUND_IP`에 쉼표로 여러 개를 넣을 수 있게 하고, 화면은 **전부** 보여준다.
    env가 비면 실행 중 조회 1개로 폴백하되, 그게 전부가 아닐 수 있다고 화면이 말한다.
    """
    raw = (os.getenv("SERVER_OUTBOUND_IP") or "").strip() or _outbound_ip_setting()
    if raw:
        return [ip for ip in (x.strip() for x in raw.replace(";", ",").split(",")) if ip]
    probed = _server_outbound_ip()
    return [probed] if probed else []


def _server_outbound_ip() -> str:
    """서버 아웃바운드 IP 1개(실행 중 조회). 목록은 `_server_outbound_ips()`를 쓴다."""
    env_ip = (os.getenv("SERVER_OUTBOUND_IP") or "").strip() or _outbound_ip_setting()
    if env_ip:
        return env_ip.replace(";", ",").split(",")[0].strip()
    if _SERVER_IP_CACHE["ip"] is not None:
        return _SERVER_IP_CACHE["ip"]
    if _SERVER_IP_CACHE["tried"] or _outbound_ip_lookup_off():
        return ""
    _SERVER_IP_CACHE["tried"] = True
    try:
        ip = str(_probe_outbound_ip() or "")
    except Exception:
        ip = ""
    _SERVER_IP_CACHE["ip"] = ip
    return ip


def _outbound_ip_setting() -> str:
    """앱 설정 `SERVER_OUTBOUND_IP` — 환경 값이 비었을 때 본다(요청 밖이면 빈 값)."""
    try:
        from flask import current_app, has_app_context
        return str(current_app.config.get("SERVER_OUTBOUND_IP") or "").strip() if has_app_context() else ""
    except Exception:
        return ""


def _outbound_ip_lookup_off() -> bool:
    """바깥 조회를 하지 않는 자리인가 — 시험이 소켓 없이 화면을 그리게 하는 스위치.

    환경 `SERVER_OUTBOUND_IP_LOOKUP=off`(0·false·no), 앱 설정 `SERVER_OUTBOUND_IP_LOOKUP=False`, 앱 설정 `TESTING`.
    운영은 셋 다 없으니 예전 그대로 한 번 물어 기억한다.
    """
    if (os.getenv("SERVER_OUTBOUND_IP_LOOKUP") or "").strip().lower() in ("0", "off", "false", "no"):
        return True
    try:
        from flask import current_app, has_app_context
        if not has_app_context():
            return False
        cfg = current_app.config
        return cfg.get("SERVER_OUTBOUND_IP_LOOKUP") is False or bool(cfg.get("TESTING"))
    except Exception:
        return False


def _probe_outbound_ip() -> str:
    """바깥 조회 서비스에 물어 지금 나가는 IP 하나를 받는다 — 소켓을 여는 **유일한** 자리(시험은 이 함수만 갈아 끼운다)."""
    import urllib.request
    for svc in ("https://api.ipify.org", "https://checkip.amazonaws.com"):
        try:
            with urllib.request.urlopen(svc, timeout=3) as r:
                cand = (r.read().decode("utf-8") or "").strip()
                if cand and len(cand) <= 45:
                    return cand
        except Exception:
            continue
    return ""


@bp.get("/markets/connect/<market>")
def markets_connect_one(market):
    """마켓별 단독 연결 페이지 (키 발급 안내 + 입력칸)."""
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.url))
    from . import market_credentials as mc
    from .market_guide import get_guide, guide_map

    market = _connect_market_key(market)
    if _hand_entry(market) is not None:                # 자동 등록이 안 되는 마켓 — 키 칸 없는 제 화면
        return _render_hand_market(market)
    if market not in mc.MARKET_CRED_FIELDS:
        return redirect(url_for("seller_console.markets_connect"))

    seller = _seller_id()
    chips = [{"market": s["market"], "label": s["label"], "connected": s["connected"]} for s in mc.all_status(seller)]
    guide_entry = next((g for g in get_guide(not _owner_store_denied()) if g.get("key") == market), None)
    return render_template(
        "markets_connect.html", page="markets",
        market_statuses=[mc.status(seller, market)], market_chips=chips,
        single_market=market, guide_entry=guide_entry,
        guide_map=guide_map(not _owner_store_denied()), coupang_accounts=(_coupang_account_cards(seller) if market == "coupang" else []),
        naver_as_rows=(_naver_as_rows() if market == "smartstore" else []),
        **_connect_ip_ctx(),
    )


# ── 자동 등록이 안 되는 마켓(등록부 `review` · `manual`) ────────────────────────────────────────────
#   「연결됨」이 아니다. 키 칸이 없다(등록부가 비밀 아닌 칸을 적었을 때만 그 칸). 등록 요청은 「준비됨 · 아직 등록 안 됨」으로
#   끝나고, 셀러가 마켓에 직접 올린 뒤 상품번호를 적으면 「직접 등록」이 된다.
def _hand_entry(market):
    from .upload_dispatcher import hand_market
    return hand_market(str(market or "").strip().lower())


def _hand_state_line(entry) -> str:
    from .i18n import tr
    from src.markets import registry as _reg
    if entry.state_line:                                         # 그 마켓이 제 문장을 적었으면 그 문장(아는 만큼만 말한다)
        return tr(entry.state_line)
    return (tr("마켓의 자동 등록 허락을 기다리는 중이에요.") if entry.state == _reg.STATE_REVIEW
            else tr("이 마켓은 자동 등록 길이 없어요."))


def _hand_market_cards() -> list:
    """마켓 현황 · 마켓 연결에 보일 「자동 등록 불가」 카드. 등록부에 그런 마켓이 없으면 빈 목록(화면에 아무것도 안 그린다)."""
    from src.markets import registry as _reg
    out = []
    for m in _reg.hand_only():
        if _hand_entry(m.id) is None:
            continue
        out.append({"market": m.id, "label": m.label, "state_line": _hand_state_line(m), "why": m.why,
                    "url": f"/seller/markets/connect/{m.id}"})
    return out


def _hand_fee_known(market: str) -> bool:
    from src.price import commission_pct
    try:
        return commission_pct(market)[0] is not None
    except Exception:                                            # noqa: BLE001 — 모르면 모른다고 보인다
        return False


def _render_hand_market(market: str, note=None, status: int = 200):
    from . import collect_history_store as store
    from . import market_credentials as mc
    from . import my_listings as ML
    from .i18n import tr
    entry = _hand_entry(market)
    ids = _seller_identities()
    rows, error_msg, items = {"prepared": [], "listed": []}, "", []
    try:
        rows = ML.hand_rows(ids, entry.id)
        taken = {r["item_id"] for r in rows["prepared"]} | {r["item_id"] for r in rows["listed"]}
        for it in store.list_items(seller_ids=ids, days=90, limit=50, lean=True, discarded=False):
            if str(it.get("id")) not in taken:
                items.append({"id": str(it.get("id")), "title": str(it.get("title") or "").strip() or tr("(제목 없음)")})
    except Exception as exc:                                     # noqa: BLE001 — 빈 목록으로 숨기지 않는다
        logger.warning("[직접 올리는 마켓] 목록 읽기 실패 %s: %s", market, type(exc).__name__)
        error_msg = tr("목록을 읽지 못했어요. 잠시 뒤 새로고침해 주세요.")
    saved = {}
    if entry.public_fields:
        try:
            saved = mc.hand_fields(_seller_id(), entry.id)
        except Exception as exc:                                 # noqa: BLE001
            logger.warning("[직접 올리는 마켓] 저장값 읽기 실패 %s: %s", market, type(exc).__name__)
    manual_url = entry.manual_url if str(entry.manual_url).startswith("https://") else ""
    return render_template(
        "markets_hand.html", page="markets", hm=entry, state_line=_hand_state_line(entry), manual_url=manual_url,
        fee_known=_hand_fee_known(entry.id), rows=rows, items=items, error_msg=error_msg, note=note,
        fields=[{"name": n, "label": lbl, "value": saved.get(n, "")} for n, lbl in entry.public_fields],
        sheet_url=_hand_sheet_url(entry.id), sheet_why=_hand_sheet_why(entry.id),
        product_no_max=ML.PRODUCT_NO_MAX), status


def _hand_sheet_module(market: str):
    """그 마켓의 등록 시트를 만드는 모듈 — 없으면 None(시트 버튼을 그리지 않는다)."""
    from src.markets import esm_sheet, talkstore_sheet
    return next((mod for mod in (esm_sheet, talkstore_sheet) if market in mod.MARKETS), None)


def _hand_sheet_why(market: str) -> str:
    """마켓 화면의 「등록 시트 보기」 아래에 붙는 설명 — 그 마켓 시트가 무엇을 점검하는지(시트 모듈이 적어 둔 문장)."""
    from .i18n import tr
    mod = _hand_sheet_module(market)
    return tr(mod.SHEET_WHY) if mod is not None else ""


def _hand_sheet_url(market: str) -> str:
    return f"/seller/markets/hand/{market}/sheet" if _hand_sheet_module(market) is not None else ""


def _hand_sheet_product(item: dict) -> dict:
    """등록 요청과 **같은 빌더**로 만든 몸통(저장된 값 그대로 · 마켓에도 밖에도 아무것도 보내지 않는다)."""
    from .product_builder import build_product
    from .upload_dispatcher import build_dispatch_payload
    return build_dispatch_payload(build_product(item, seller_id=_seller_id()), item)


def _hand_hold_note(code: str, details=None, raw: str = "") -> dict:
    """준비가 보류된 까닭 → 화면에 보일 한 줄(사전을 지난다). 디스패처의 한국어 문장을 그대로 내보내지 않는다 —
    코드가 낯설 때만 원문을 `detail`(한국어 섬)으로 붙인다."""
    from .i18n import tr
    lines = {
        "commission_unknown": tr("이 마켓의 판매수수료율을 몰라 준비하지 않았어요. 손해가 날 수 있는 값으로 올리게 두지 않아요."),
        "fee_unknown": tr("이 마켓의 판매수수료율을 몰라 준비하지 않았어요. 손해가 날 수 있는 값으로 올리게 두지 않아요."),
        "cost_unknown": tr("매입 원가를 알 수 없어 준비하지 않았어요. 원가의 통화와 실제 매입가를 확인해 주세요."),
        "loss_price": tr("이 판매가로는 손해라서 준비하지 않았어요. 매입가 · 배송비와 가격 정책을 확인해 주세요."),
        "below_min": tr("가격 정책의 최소 마진에 못 미쳐 준비하지 않았어요. 매입가 · 배송비와 가격 정책을 확인해 주세요."),
        "policy_unknown": tr("가격 정책을 읽지 못해 준비하지 않았어요. 가격 정책을 확인한 뒤 다시 준비해 주세요."),
        "bad_price": tr("판매가를 계산하지 못해 준비하지 않았어요. 원가와 통화를 확인해 주세요."),
        "child_product": tr("어린이제품으로 표시된 상품이라 준비하지 않았어요. 표시가 풀리기 전에는 준비할 수 없어요."),
        "ad_claim_risk": tr("표시광고 위험 문구가 있어 준비하지 않았어요. 아래 문구를 고친 뒤 다시 준비해 주세요."),
        "option_cost_missing": tr("옵션 가운데 원가가 없는 것이 있어 준비하지 않았어요. 옵션마다 원가를 확인해 주세요."),
        "option_price_unknown": tr("판매가를 내지 못한 옵션이 있어 준비하지 않았어요. 그 옵션의 원가와 통화를 확인해 주세요."),
        "options_changed": tr("준비한 뒤 상품의 옵션이 바뀌었어요. 다시 준비해 주세요."),
    }
    names = [str(d) for d in (details or []) if str(d).strip()][:5]
    if code in lines:
        detail = ""
        if names:
            head = tr("걸린 문구") if code in ("ad_claim_risk", "child_product") else tr("해당 옵션")
            detail = head + ": " + " · ".join(names)
        return {"tone": "warning", "line": lines[code], "detail": detail}
    return {"tone": "warning", "line": tr("준비하지 못했어요."), "detail": str(raw or "")[:300]}


def _hand_recheck(item: dict, entry, row: dict):
    """준비해 둔 판매가를 **지금** 수수료율 · 환율 · 원가로 다시 잰다 → `(보류 코드, 걸린 옵션들)`. 지나면 `("", [])`.
    다시 재지 못하면(계산 오류) 지난 것으로 치지 않는다 — `recheck_failed`."""
    from .upload_dispatcher import UploadDispatcher
    try:
        hold = UploadDispatcher.recheck_prepared(_hand_sheet_product(item), entry.id, row.get("price"), row.get("options"))
    except Exception as exc:                                     # noqa: BLE001
        logger.warning("[직접 올리는 마켓] 판매가 다시 확인 실패 %s: %s", entry.id, type(exc).__name__)
        return "recheck_failed", []
    if hold is None:
        return "", []
    return str(hold.error_code or "recheck_failed"), list(hold.details or [])


@bp.get("/markets/hand/<market>/sheet")
def markets_hand_sheet(market):
    """등록 시트 — 셀러가 마켓 판매자 화면에 직접 넣을 값과 점검 결과. 읽기 전용이고, 마켓에 아무것도 보내지 않는다.
    판매가는 「준비하기」(판매가 관문)를 지난 값만 보인다. 준비해 둔 값은 열 때마다 지금 요율·환율·원가로 다시 잰다 —
    지나지 못하면 값을 보이지 않고 「다시 준비」라고 말한다. 수수료율을 모르면 시트는 보류라고 말한다."""
    if _no_seller_identity():
        return redirect(url_for("auth.login", next=f"/seller/markets/connect/{market}"))
    entry = _hand_entry(market)
    if entry is None:
        return redirect(url_for("seller_console.markets_connect"))
    mod = _hand_sheet_module(entry.id)
    if mod is None:
        return redirect(f"/seller/markets/connect/{entry.id}")
    from . import my_listings as ML
    from .i18n import tr
    item_id = str(request.args.get("item_id") or "").strip()
    item = _get_owned_item(item_id) if item_id else None
    if not item:
        return _render_hand_market(entry.id, {"tone": "warning", "line": tr("등록 시트를 볼 상품을 골라 주세요.")}, 404)
    prepared = listed = None
    try:
        rows = ML.hand_rows(_seller_identities(), entry.id)
        prepared = next((r for r in rows["prepared"] if r["item_id"] == item_id), None)
        listed = next((r for r in rows["listed"] if r["item_id"] == item_id), None)
        product = _hand_sheet_product(item)
    except Exception as exc:                                     # noqa: BLE001 — 반쯤 그린 시트를 보이지 않는다
        logger.warning("[등록 시트] 만들기 실패 %s: %s", market, type(exc).__name__)
        return _render_hand_market(entry.id, {"tone": "warning", "line": tr("등록 시트를 만들지 못했어요. 잠시 뒤 다시 시도해 주세요.")}, 500)
    fee_known = _hand_fee_known(entry.id)
    # 수수료율을 모르는 동안에는 예전에 준비한 판매가도 보이지 않는다(지금은 손해인지 알 수 없는 값이다).
    kept = (prepared or listed or {}) if fee_known else {}
    stale_code = _hand_recheck(item, entry, kept)[0] if kept else ""
    sheet = mod.build(product, entry.id, price_krw=kept.get("price") or None, fee_known=fee_known,
                      options=kept.get("options"), stale=bool(stale_code),
                      prepared_at=kept.get("prepared_kst") or (kept.get("at_kst") if kept is prepared else "") or "")
    for row in sheet["rows"]:
        row["label_t"] = tr(row["label"])
        row["notes_t"] = [tr(n["text"], **n["params"]) for n in row["notes"]]
        row["warning_t"] = tr(row["warning"]) if row.get("warning") else ""
        if row["check"] is not None:
            row["check"]["word_t"] = tr(row["check"]["word"])
            row["check"]["line"] = tr(row["check"]["text"], **row["check"]["params"])
    words = {"banner": tr(sheet["banner"]), "values_title": tr(mod.VALUES_TITLE), "open_label": tr(mod.OPEN_LABEL),
             "rules": [tr(line) for line in mod.RULES], "by_hand": tr(mod.BY_HAND_NOTE)}
    return render_template(
        "markets_hand_sheet.html", page="markets", hm=entry, sheet=sheet, words=words, item_id=item_id,
        item_title=str(product.get("title_ko") or product.get("title") or "").strip() or tr("(제목 없음)"),
        prepared=prepared, listed=listed, back_url=f"/seller/markets/connect/{entry.id}")


def _hand_post_entry(market):
    """폼 제출 공통 — 로그인 신원과 마켓을 확인한다. (응답, None) 또는 (None, 마켓 줄)."""
    if _no_seller_identity():
        return redirect(url_for("auth.login", next=f"/seller/markets/connect/{market}")), None
    entry = _hand_entry(market)
    if entry is None:
        return redirect(url_for("seller_console.markets_connect")), None
    return None, entry


@bp.post("/markets/hand/<market>/prepare")
def markets_hand_prepare(market):
    """상품 하나를 이 마켓용으로 준비한다 — 낱개 등록과 같은 몸통(같은 검사)을 지나고, 마켓에는 아무것도 보내지 않는다.
    이미 준비한 상품을 다시 보내면 판매가와 시각을 새로 잰다(「다시 준비하기」)."""
    resp, entry = _hand_post_entry(market)
    if resp is not None:
        return resp
    from . import my_listings as ML
    from .i18n import tr
    from .upload_dispatcher import PREPARED_CODE
    item_id = str(request.form.get("item_id") or "").strip()
    item = _get_owned_item(item_id) if item_id else None
    if not item:
        return _render_hand_market(entry.id, {"tone": "warning", "line": tr("준비할 상품을 골라 주세요.")}, 400)
    try:
        extra = json.loads(item.get("extra_json") or "{}") or {}
    except (TypeError, ValueError):
        extra = {}
    if any(isinstance(u, dict) and u.get("market") == entry.id for u in extra.get(ML.HAND_LISTED_KEY) or []):
        return _render_hand_market(entry.id, {"tone": "warning", "line": tr(
            "이 상품은 이 마켓에 이미 직접 등록한 기록이 있어요. 번호가 틀렸으면 아래 「직접 등록한 상품」에서 고치거나 기록을 빼 주세요.")}, 409)
    price = extra.get("price") or item.get("price")
    saved = extra.get("target_margin_pct")
    body, _code = _resp_parts(_collect_upload_run({
        "item_id": item_id, "product": {"item_id": item_id, **({"price": price} if price else {})},
        "markets": [entry.id], **({"target_margin_pct": saved} if saved not in (None, "") else {})}))
    res = next(iter(((body.get("result") or {}).get("results") or [])), {}) if body.get("ok") else {}
    if res.get("prepared") and res.get("error_code") == PREPARED_CODE and not res.get("success"):
        note = {"tone": "info", "line": tr("준비했어요. 아직 마켓에 등록된 것은 아니에요 — 마켓에 직접 올린 뒤 아래에서 상품번호를 적어 주세요.")}
        return _render_hand_market(entry.id, note)
    if body.get("enrich_required"):
        note = {"tone": "warning", "line": tr("가격이 없는 상품이라 준비할 수 없어요. 먼저 가격을 채워 주세요."), "detail": ""}
    elif body.get("risk"):
        note = {"tone": "warning", "line": tr("위험 항목을 먼저 정해야 준비할 수 있어요. 상품 화면에서 위험 검사 결과를 확인해 주세요."), "detail": ""}
    else:
        note = _hand_hold_note(str(res.get("error_code") or ""), res.get("details"), str(res.get("message") or body.get("error") or ""))
    return _render_hand_market(entry.id, note, 409)


@bp.post("/markets/hand/<market>/listed")
def markets_hand_listed(market):
    """「직접 올렸어요」 — 셀러가 마켓에 직접 올린 상품의 번호를 적는다. 마켓에 묻지 않고, 적은 그대로 「직접 등록」으로 남긴다.
    적기 전에 준비해 둔 판매가를 지금 요율·환율·원가로 다시 잰다 — 지나지 못하면 적지 않고 「다시 준비」라고 말한다."""
    resp, entry = _hand_post_entry(market)
    if resp is not None:
        return resp
    from . import my_listings as ML
    from .i18n import tr
    item_id = str(request.form.get("item_id") or "").strip()
    item = _get_owned_item(item_id) if item_id else None
    why = "not_prepared"
    if item:
        try:
            row = next((r for r in ML.hand_rows(_seller_identities(), entry.id)["prepared"] if r["item_id"] == item_id), None)
            if row is not None and not ML.clean_product_no(request.form.get("product_no")):
                why = "bad_no"
            elif row is not None:
                stale, _names = _hand_recheck(item, entry, row)
                if stale:
                    return _render_hand_market(entry.id, {"tone": "warning", "line": tr(
                        "준비해 둔 판매가가 지금 수수료율 · 환율 · 원가로는 손해 검사를 지나지 못해 적지 않았어요. 「다시 준비하기」를 누른 뒤, "
                        "마켓에 올린 값이 새 판매가보다 낮지 않은지 확인하고 적어 주세요.")}, 409)
                why = ML.mark_listed_by_hand(item_id, entry.id, request.form.get("product_no"), _seller_identities())
        except Exception as exc:                                 # noqa: BLE001
            logger.warning("[직접 등록] 저장 실패 %s: %s", market, type(exc).__name__)
            why = "save_failed"
    if not why:
        return _render_hand_market(entry.id, {"tone": "success", "line": tr("직접 등록으로 적었어요. 마켓에서 확인한 값은 아니에요.")})
    line = {"bad_no": tr("마켓 상품번호는 글자·숫자와 - _ . 만, {max}자까지 적어 주세요.", max=ML.PRODUCT_NO_MAX),
            "not_prepared": tr("준비된 상품에서만 적을 수 있어요. 먼저 준비해 주세요.")}.get(
                why, tr("저장하지 못했어요. 잠시 뒤 다시 시도해 주세요."))
    return _render_hand_market(entry.id, {"tone": "warning", "line": line}, 400 if why != "save_failed" else 500)


@bp.post("/markets/hand/<market>/number")
def markets_hand_number(market):
    """「직접 등록」 줄의 상품번호를 고친다(잘못 적은 번호). 마켓에 묻지 않는다 — 여전히 셀러가 적은 값이다."""
    resp, entry = _hand_post_entry(market)
    if resp is not None:
        return resp
    from . import my_listings as ML
    from .i18n import tr
    item_id = str(request.form.get("item_id") or "").strip()
    why = "not_listed"
    if item_id and _get_owned_item(item_id):
        try:
            why = ML.change_hand_no(item_id, entry.id, request.form.get("product_no"), _seller_identities())
        except Exception as exc:                                 # noqa: BLE001
            logger.warning("[직접 등록] 번호 고치기 실패 %s: %s", market, type(exc).__name__)
            why = "save_failed"
    if not why:
        return _render_hand_market(entry.id, {"tone": "success", "line": tr("상품번호를 고쳤어요. 마켓에서 확인한 값은 아니에요.")})
    line = {"bad_no": tr("마켓 상품번호는 글자·숫자와 - _ . 만, {max}자까지 적어 주세요.", max=ML.PRODUCT_NO_MAX),
            "not_listed": tr("직접 등록한 기록이 없는 상품이에요.")}.get(why, tr("저장하지 못했어요. 잠시 뒤 다시 시도해 주세요."))
    return _render_hand_market(entry.id, {"tone": "warning", "line": line}, 400 if why != "save_failed" else 500)


@bp.post("/markets/hand/<market>/remove")
def markets_hand_remove(market):
    """준비 줄이나 「직접 등록」 줄을 뺀다. 우리 기록만 지운다 — 마켓에 올린 상품은 그대로다(마켓에 아무것도 보내지 않는다)."""
    resp, entry = _hand_post_entry(market)
    if resp is not None:
        return resp
    from . import my_listings as ML
    from .i18n import tr
    item_id = str(request.form.get("item_id") or "").strip()
    kind = str(request.form.get("kind") or "").strip()
    why = "not_found"
    if item_id and _get_owned_item(item_id):
        try:
            why = ML.remove_hand_row(item_id, entry.id, kind, _seller_identities())
        except Exception as exc:                                 # noqa: BLE001
            logger.warning("[직접 등록] 기록 빼기 실패 %s: %s", market, type(exc).__name__)
            why = "save_failed"
    if not why:
        line = (tr("직접 등록 기록을 뺐어요. 마켓에 올린 상품은 그대로예요 — 마켓에서 내리려면 마켓 판매자 화면에서 직접 내려 주세요.")
                if kind == "listed" else tr("준비해 둔 것을 뺐어요."))
        return _render_hand_market(entry.id, {"tone": "success", "line": line})
    line = tr("뺄 기록을 찾지 못했어요.") if why == "not_found" else tr("저장하지 못했어요. 잠시 뒤 다시 시도해 주세요.")
    return _render_hand_market(entry.id, {"tone": "warning", "line": line}, 400 if why != "save_failed" else 500)


@bp.post("/markets/hand/<market>/fields")
def markets_hand_fields(market):
    """등록부가 적은 **비밀 아닌** 칸만 저장한다(판매자 ID 등). 저장해도 「연결됨」이 아니다."""
    resp, entry = _hand_post_entry(market)
    if resp is not None:
        return resp
    from . import market_credentials as mc
    from .i18n import tr
    if not entry.public_fields:
        return _render_hand_market(entry.id, {"tone": "warning", "line": tr("이 마켓에는 넣을 칸이 없어요.")}, 400)
    try:
        mc.save_hand_fields(_seller_id(), entry.id, {n: request.form.get(n, "") for n, _l in entry.public_fields})
    except ValueError as exc:
        return _render_hand_market(entry.id, {"tone": "warning", "line": str(exc)}, 400)
    except Exception as exc:                                     # noqa: BLE001
        logger.warning("[직접 올리는 마켓] 칸 저장 실패 %s: %s", market, type(exc).__name__)
        return _render_hand_market(entry.id, {"tone": "warning", "line": tr("저장하지 못했어요. 잠시 뒤 다시 시도해 주세요.")}, 500)
    return _render_hand_market(entry.id, {"tone": "success", "line": tr("저장했어요. 자동 등록이 열린 것은 아니에요.")})


@bp.get("/markets/guide")
def markets_guide():
    """마켓 API 키 발급 가이드 (그림 포함, 인앱)."""
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.url))
    from .market_guide import get_guide

    # 허용 IP 안내는 연결 화면과 **같은 소스**로만 만든다(_connect_ip_ctx).
    # 여기서 따로 만들면 화면마다 다른 IP를 안내하게 된다 — S2-b가 잡은 결함 유형 그대로다.
    return render_template("markets_guide.html", page="markets", guide=get_guide(not _owner_store_denied()),
                           **_connect_ip_ctx())


def _mobile_recent() -> list:
    """앱 첫 화면 「최근 수집」 8장 — 쓰는 칸만(오너 11-23)."""
    recent = []
    try:
        from .collect_history_store import list_items
        from .i18n import tr
        # 오너 11-23: 최근 8장만 · 쓰는 칸만(전엔 14일치 extra_json째) · 썸네일은 목록과 같은 순서(저장본 우선)
        items = list_items(days=14, seller_ids=_seller_identities(), limit=8, lean=True)[:8]
        for it in items:
            try:
                ex = json.loads(it.get("extra_json") or "{}")
            except Exception:
                ex = {}
            thumb, alts = thumb_candidates(it.get("image_url"), ex)
            recent.append({"id": it.get("id"), "title": it.get("title") or tr("(제목 없음)"),
                           "price": it.get("price"), "currency": it.get("currency"),
                           "thumb": thumb, "thumb_alts": alts, "domain": it.get("domain")})
    except Exception as exc:
        logger.debug("모바일 최근 수집 조회 실패: %s", exc)
    return recent


def _mobile_orders(kpi: dict) -> tuple:
    """앱 「주문」 칸 — 요약 4수 + 최근 10건. `(kpi, orders, can_sync, own_sync, track_markets)`."""
    orders = []
    own_sync = ""
    can_sync = True
    track_markets = ()
    try:
        from .orders.sync_service import OrderSyncService
        svc = OrderSyncService()
        can_sync = svc.can_sync
        own_sync = _own_sync_seller(svc)
        track_markets = _track_markets(svc)
        k = svc.kpi_summary() or {}
        for key in kpi:
            kpi[key] = int(k.get(key, 0) or 0)
        # 템플릿은 dict(.get)로 읽는다 — UnifiedOrder 그대로 넘기면 주문이 1건만 있어도 500이었다(Z7에서 발견).
        recent_orders = (svc.list_orders(limit=10) or [])[:10]
        for o in recent_orders:
            d = o.to_dict()
            d["store_name"] = (o.raw or {}).get("store_name") if can_sync and isinstance(getattr(o, "raw", None), dict) else ""
            d["product_name"] = next((it.get("title") for it in d.get("items") or [] if it.get("title")), "")
            orders.append(d)
        if track_markets:
            from .orders.tracking_claim import apply_tracking_holds, order_tracking_snapshot
            apply_tracking_holds(orders, *order_tracking_snapshot(recent_orders))
    except Exception as exc:
        orders = []
        logger.debug("모바일 주문 조회 실패: %s", exc)
    return kpi, orders, can_sync, own_sync, track_markets


@bp.get("/m")
def mobile_home():
    """모바일 앱 셸 — '간단 수집 + 주문처리'에 집중(PWA, v3 P1-6).

    하단 탭(수집/주문/더보기) + 고가브릿지 토큰 + BETA. 풀기능은 데스크톱 안내.
    """
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.url))
    # 감독 12-09 아침 2: **보이는 칸에 필요한 것만** 읽는다. 전에는 어느 탭이든 최근 수집 + 주문 요약 + 주문 10건을 다 읽었다
    #   (「더보기」를 눌러도 주문을 통째로 읽었다). 수집·더보기 칸은 한 응답에 같이 실어 보내 서로 넘길 때 서버를 다시 부르지 않는다.
    from src.utils.perf import perf_block as _pb
    pane = request.args.get("tab") if request.args.get("tab") in ("orders", "more") else "collect"
    recent = []
    if pane != "orders":
        with _pb("m_recent"):
            recent = _mobile_recent()
    kpi = {"today_new": 0, "pending_ship": 0, "shipped": 0, "returned_exchanged": 0}
    orders = []
    can_sync = True
    if pane == "orders":
        with _pb("m_orders"):
            kpi, orders, can_sync, own_sync, track_markets = _mobile_orders(kpi)
    context = {}
    if pane == "orders":
        from .orders.courier_catalog import get_courier_catalog
        context = _order_labels(can_sync, own_sync)
        context["can_sync_own"] = bool(own_sync)
        context["track_markets"] = track_markets
        context["courier_catalog"] = get_courier_catalog(include_dynamic=False) if track_markets and orders else []
    return render_template("mobile_home.html", recent=recent, kpi=kpi, orders=orders, can_sync=can_sync, **context)


def _billing_redirect(**params):
    from . import i18n as _i18n
    ql = _i18n.query_lang(request)
    if ql and "lang" not in params:
        params["lang"] = ql
    return redirect(url_for("seller_console.billing_page", **params))


@bp.get("/billing")
def billing_page():
    """요금제·충전 — 쉽고 간편(v6). 무료/Plus/Pro 카드 + 토큰 잔액."""
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.url))
    from . import billing_store, translation_usage
    sid = _seller_id()
    notice = (request.args.get("notice") or "").strip()
    error = (request.args.get("error") or "").strip()
    flash_error = str(session.pop("_billing_flash_error", "") or "").strip()
    flash_terminal_oid = str(session.pop("_billing_flash_terminal_oid", "") or "").strip()
    if not error and flash_error:
        error = flash_error
    delay_oid = (request.args.get("order_id") or "").strip()
    delay_errors = (billing_store.DELAY_NOTICE_ERROR, billing_store.CONFIRM_CHECK_DELAY_ERROR)
    terminal_err_msg = "결제 상태를 완료로 확인하지 못했어요."
    _billing_redir = _billing_redirect
    commit_failed = False

    try:
        rec_outcome = billing_store.recover_unapplied_plan_outcome(sid)
        recovered = None if rec_outcome.get("restored_baseline") else rec_outcome.get("plan")
        restored_base = rec_outcome.get("plan") if rec_outcome.get("restored_baseline") else None

        def _restored_base_notice() -> str:
            if notice:
                return notice
            if restored_base:
                lbl = billing_store.PLANS.get(restored_base, {}).get("label", restored_base)
                return f"현재 {lbl} 요금제가 적용 중이에요."
            return ""

        if error in delay_errors and delay_oid:
            term = billing_store.get_terminated_payment(delay_oid, seller_id=sid)
            if term:
                session["_billing_flash_error"] = terminal_err_msg
                session["_billing_flash_terminal_oid"] = delay_oid
                keep_notice = _restored_base_notice()
                return _billing_redir(notice=keep_notice) if keep_notice else _billing_redir()
            rec = billing_store.get_confirmed_payment(delay_oid, seller_id=sid)
            if rec and rec.get("seller_id") == sid and rec.get("applied") and rec.get("live") is not False:
                cur_plan = str(billing_store.get_account(sid).get("plan") or "free")
                rec_plan = str(rec.get("plan") or "free")
                if rec.get("superseded") or cur_plan != rec_plan or cur_plan == "free":
                    label = billing_store.PLANS.get(cur_plan, {}).get("label", cur_plan)
                    return _billing_redir(notice=notice or f"현재 {label} 요금제가 적용 중이에요.")
                label = billing_store.PLANS.get(rec_plan, {}).get("label", rec_plan)
                return _billing_redir(notice=notice or f"{label} 요금제 결제가 완료되었습니다.")
        elif recovered and not flash_terminal_oid:
            label = billing_store.PLANS.get(recovered, {}).get("label", recovered)
            msg = notice or f"{label} 요금제 결제가 완료되었습니다."
            if error in delay_errors:
                return _billing_redir(notice=msg)
            notice = msg
        elif restored_base:
            label = billing_store.PLANS.get(restored_base, {}).get("label", restored_base)
            msg = notice or f"현재 {label} 요금제가 적용 중이에요."
            if error in delay_errors:
                return _billing_redir(notice=msg)
            notice = msg
        elif error in delay_errors:
            pending_rec = billing_store.has_pending_recovery(sid)
            outcome_tag = billing_store.latest_ledger_outcome(sid)
            cur_acc = billing_store.get_account(sid)
            if not pending_rec and outcome_tag == "terminated":
                session["_billing_flash_error"] = terminal_err_msg
                session["_billing_flash_terminal_oid"] = delay_oid or "_terminal"
                keep_notice = _restored_base_notice()
                return _billing_redir(notice=keep_notice) if keep_notice else _billing_redir()
            if not pending_rec and outcome_tag == "applied":
                cur_plan = str(cur_acc.get("plan") or "free")
                label = billing_store.PLANS.get(cur_plan, {}).get("label", cur_plan)
                if cur_plan == "free":
                    return _billing_redir(notice=notice or f"현재 {label} 요금제가 적용 중이에요.")
                return _billing_redir(notice=notice or f"{label} 요금제 결제가 완료되었습니다.")
    except billing_store.BillingTerminationPersistError:
        acc = billing_store.get_account(sid)
        pay_ready, pay_test_mode = billing_store.toss_mode()
        toss_client_key = (os.getenv("TOSS_CLIENT_KEY") or "").strip() if pay_ready else ""
        try:
            from . import usage_meter
            usage = usage_meter.summary(sid, str(session.get("user_email") or ""))
        except Exception:
            usage = {"plan": acc.get("plan", "free"), "exempt": False, "rows": []}
        return render_template("billing.html", account=acc, plans=billing_store.PLANS, usage=usage,
                               pay_ready=False,
                               pay_test_mode=pay_test_mode,
                               toss_client_key="",
                               notice="",
                               error="결제 상태를 저장하지 못했어요. 잠시 후 다시 시도해주세요.",
                               free_remaining=translation_usage.remaining(sid),
                               free_limit=translation_usage.free_limit()), 503
    except billing_store.BillingCommitError:
        commit_failed = True
        if not error:
            error = "결제 정보를 불러오지 못했어요. 잠시 후 다시 시도해 주세요."
    acc = billing_store.get_account(sid)
    pay_ready, pay_test_mode = billing_store.toss_mode()
    toss_client_key = (os.getenv("TOSS_CLIENT_KEY") or "").strip() if pay_ready else ""
    # Y15: 이번 달 쓴 양 — 표는 billing_store.PLANS 그대로, 숫자는 실제 센 값(못 세면 「—」)
    try:
        from . import usage_meter
        usage = usage_meter.summary(sid, str(session.get("user_email") or ""))
    except Exception as exc:
        logger.warning("요금제 사용량 집계 실패: %s", exc)
        usage = {"plan": acc.get("plan", "free"), "exempt": False, "rows": []}
    eff_pay_ready = False if commit_failed else pay_ready
    eff_toss_key = "" if commit_failed else toss_client_key
    rendered = render_template("billing.html", account=acc, plans=billing_store.PLANS, usage=usage,
                               pay_ready=eff_pay_ready,
                               pay_test_mode=pay_test_mode,
                               toss_client_key=eff_toss_key,
                               notice=notice,
                               error=error,
                               free_remaining=translation_usage.remaining(sid),
                               free_limit=translation_usage.free_limit())
    return (rendered, 503) if commit_failed else rendered


@bp.get("/usage")
def usage_limits_page():
    """요금제와 사용 한도 — 지금 요금제와 쓴 양만 보인다(결제 없음). 앱의 요금제 메뉴가 여는 화면."""
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.url))
    from src.public_site import site_info
    from . import billing_store, usage_meter
    sid = _seller_id()
    usage = usage_meter.summary(sid, str(session.get("user_email") or ""))
    return render_template("usage_limits.html", usage=usage, pay_ready=site_info.pay_ready(),
                           plan_label=billing_store.PLANS[usage["plan"]]["label"])


@bp.post("/billing/select")
def billing_select():
    """플랜 선택. free=즉시 적용. 유료=결제 연동 시에만 활성(가짜 활성 금지)."""
    if not _check_auth():
        return jsonify({"ok": False, "error": _me_say("로그인이 필요합니다.")}), 401
    data = request.get_json(force=True, silent=True) or {}
    plan = str(data.get("plan") or "").strip()
    from . import billing_store
    if plan not in billing_store.PLANS:
        return jsonify({"ok": False, "error": _me_say("알 수 없는 요금제입니다.")}), 400
    if billing_store._persistence_unavailable_in_prod():
        return jsonify({"ok": False, "error": _me_say("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.")}), 503
    if plan == "free":
        try:
            acc = billing_store.set_plan(_seller_id(), "free")
        except billing_store.BillingCommitError as exc:
            return jsonify({"ok": False, "error": _me_msg(str(exc))}), 503
        if (
            billing_store._durable_state_required() or billing_store._persistence_unavailable_in_prod()
        ) and not (acc or {}).get("durable"):
            return jsonify({"ok": False, "error": _me_say("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.")}), 503
        return jsonify({"ok": True, "plan": "free", "message": _me_say("무료 요금제로 전환했습니다.")})
    # 유료: 결제 연동 필요 — 미설정이면 정직 안내(활성 안 함)
    pay_ready, _pay_test_mode = billing_store.toss_mode()
    if not pay_ready:
        return jsonify({"ok": False, "pay_unconfigured": True,
                        "error": _me_say("결제 준비 중입니다 — 곧 열립니다.")}), 200
    # 결제 설정됨 — 실제 결제 요청 정보 생성(활성 반영은 성공 콜백 승인 후에만).
    sid = _seller_id()
    amount = int(billing_store.PLANS[plan]["price_krw"] or 0)
    order_id = f"BILL-{uuid.uuid4().hex[:20]}"
    order_name = f"{billing_store.PLANS[plan]['label']} 월 구독"
    try:
        billing_store.create_pending_payment(
            seller_id=sid,
            plan=plan,
            order_id=order_id,
            amount=amount,
        )
    except billing_store.BillingCommitError:
        return jsonify({"ok": False, "error": _me_say("결제를 시작하지 못했어요. 잠시 후 다시 시도해주세요.")}), 503
    return jsonify({
        "ok": True,
        "checkout": True,
        "plan": plan,
        "message": _me_say("결제창을 여는 중입니다."),
        "checkout_payload": {
            "client_key": (os.getenv("TOSS_CLIENT_KEY") or "").strip(),
            "amount": amount,
            "order_id": order_id,
            "order_name": order_name,
            "success_url": url_for("seller_console.billing_success", _external=True),
            "fail_url": url_for("seller_console.billing_fail", _external=True),
            "customer_name": (session.get("user_name") or session.get("user_email") or "고객"),
        },
    })


@bp.get("/billing/success")
def billing_success():
    """토스 결제 성공 콜백 — 승인 확인 후 플랜 반영(가짜 활성 금지)."""
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.url))
    payment_key = (request.args.get("paymentKey") or "").strip()
    order_id = (request.args.get("orderId") or "").strip()
    amount_raw = (request.args.get("amount") or "0").strip()
    try:
        amount = int(amount_raw)
    except (TypeError, ValueError):
        amount = 0

    from . import billing_store, translation_usage
    sid = _seller_id()
    delay_msg = billing_store.DELAY_NOTICE_ERROR
    check_delay_msg = billing_store.CONFIRM_CHECK_DELAY_ERROR
    env_err_msg = "결제 환경이 변경되어 승인 상태를 확인하지 못했어요. 잠시 후 다시 확인해주세요."
    terminal_err_msg = "결제 상태를 완료로 확인하지 못했어요."

    def _redirect_terminal():
        session["_billing_flash_error"] = terminal_err_msg
        session["_billing_flash_terminal_oid"] = order_id or "_terminal"
        return _billing_redirect()

    def _redirect_applied_notice(outcome: dict, target_plan: str):
        active_plan = str(outcome.get("plan") or target_plan or "free")
        label = billing_store.PLANS.get(active_plan, {}).get("label", active_plan)
        if outcome.get("superseded") or active_plan == "free" or active_plan != str(target_plan or ""):
            return _billing_redirect(notice=f"현재 {label} 요금제가 적용 중이에요.")
        return _billing_redirect(notice=f"{label} 요금제 결제가 완료되었습니다.")

    def _render_billing_503(err_msg: str):
        acc = billing_store.get_account(sid)
        pr, ptm = billing_store.toss_mode()
        tck = (os.getenv("TOSS_CLIENT_KEY") or "").strip() if pr else ""
        try:
            from . import usage_meter
            usage = usage_meter.summary(sid, str(session.get("user_email") or ""))
        except Exception:
            usage = {"plan": acc.get("plan", "free"), "exempt": False, "rows": []}
        return render_template("billing.html", account=acc, plans=billing_store.PLANS, usage=usage,
                               pay_ready=False, pay_test_mode=ptm, toss_client_key="",
                               notice="", error=err_msg,
                               free_remaining=translation_usage.remaining(sid),
                               free_limit=translation_usage.free_limit()), 503

    pay_ready, pay_test_mode = billing_store.toss_mode()
    current_live = bool(pay_ready and not pay_test_mode)
    try:
        term = billing_store.get_terminated_payment(order_id, seller_id=sid)
        confirmed = billing_store.get_confirmed_payment(order_id, seller_id=sid)
        test_claimed = billing_store.get_test_claimed_payment(order_id, seller_id=sid)
        existing_intent = billing_store.get_confirming_payment(order_id, seller_id=sid)
    except billing_store.BillingCommitError:
        return _render_billing_503("결제 승인 확인을 시작하지 못했어요. 잠시 후 다시 시도해주세요.")
    if term:
        return _redirect_terminal()
    if confirmed:
        if confirmed.get("seller_id") != sid or int(confirmed.get("amount") or 0) != amount or (
            confirmed.get("payment_key") and confirmed.get("payment_key") != payment_key
        ):
            return _billing_redirect(error="결제 확인 정보를 찾지 못했어요. 다시 시도해주세요.")
        if pay_ready and bool(confirmed.get("live", True)) != current_live:
            return _billing_redirect(error=env_err_msg)
        try:
            outcome = billing_store.apply_confirmed_payment(order_id, seller_id=sid)
        except billing_store.BillingTerminatedError:
            return _redirect_terminal()
        except billing_store.BillingCommitError:
            return _billing_redirect(error=delay_msg, order_id=order_id)
        return _redirect_applied_notice(outcome, str(confirmed.get("plan") or "free"))
    if test_claimed:
        if test_claimed.get("seller_id") != sid or int(test_claimed.get("amount") or 0) != amount or (
            test_claimed.get("payment_key") and test_claimed.get("payment_key") != payment_key
        ):
            return _billing_redirect(error="결제 확인 정보를 찾지 못했어요. 다시 시도해주세요.")
        if pay_ready and bool(test_claimed.get("live", False)) != current_live:
            return _billing_redirect(error=env_err_msg)
        if test_claimed.get("done") is True:
            return _billing_redirect(notice="테스트 결제가 승인됐어요 — 테스트 키라 요금제는 바꾸지 않았어요.")
        if test_claimed.get("sandbox_rejected") is True:
            return _billing_redirect(error="결제 승인 확인에 실패했어요. 잠시 후 다시 확인해주세요.")
    if existing_intent and pay_ready and bool(existing_intent.get("live", True)) != current_live:
        return _billing_redirect(error=env_err_msg)

    try:
        pending = billing_store.get_pending_payment_strict(order_id, seller_id=sid)
    except billing_store.BillingCommitError:
        return _render_billing_503("결제 승인 확인을 시작하지 못했어요. 잠시 후 다시 시도해주세요.")
    if not pending or pending.get("seller_id") != sid:
        return _billing_redirect(error="결제 확인 정보를 찾지 못했어요. 다시 시도해주세요.")
    if int(pending.get("amount") or 0) != amount:
        return _billing_redirect(error="결제 금액이 일치하지 않아 확인에 실패했어요.")
    if not payment_key:
        return _billing_redirect(error="결제 확인 키가 없어 결제를 완료하지 못했어요.")
    if not pay_ready:
        return _billing_redirect(error="결제 승인 확인에 실패했어요. 잠시 후 다시 확인해주세요.")
    if "live" in pending and bool(pending.get("live")) != current_live:
        return _billing_redirect(error=env_err_msg)

    from src.payments.toss import confirm_payment, lookup_payment
    plan = str(pending.get("plan") or "free")
    if pay_test_mode:
        # Y15 G: 테스트 키 결제는 돈이 안 나간다 — 요금제를 바꾸면 가짜 활성이다. 호출권은 환경 고정으로 예약해 중복 /confirm을 막는다.
        try:
            _test_intent, test_claim_state = billing_store.claim_confirm_payment(
                seller_id=sid,
                plan=plan,
                order_id=order_id,
                amount=amount,
                payment_key=payment_key,
                live=False,
            )
        except billing_store.BillingCommitError:
            return _render_billing_503("결제 승인 확인을 시작하지 못했어요. 잠시 후 다시 시도해주세요.")
        if test_claim_state == "terminated":
            return _redirect_terminal()
        if test_claim_state == "env_mismatch":
            return _billing_redirect(error=env_err_msg)
        if test_claim_state == "mismatch":
            return _billing_redirect(error="결제 확인 정보를 찾지 못했어요. 다시 시도해주세요.")
        if test_claim_state == "already_confirmed":
            return _billing_redirect(notice="테스트 결제가 승인됐어요 — 테스트 키라 요금제는 바꾸지 않았어요.")
        if test_claim_state == "already_confirming":
            looked = lookup_payment(order_id=order_id, payment_key=payment_key, expected_amount=amount) or {}
            if looked.get("ok") and str(looked.get("status") or "").upper() == "DONE" and not looked.get("sandbox"):
                result = looked
            elif looked.get("terminal_failure") is True:
                try:
                    billing_store.mark_payment_terminated(
                        seller_id=sid, order_id=order_id, status=str(looked.get("status") or "CANCELED")
                    )
                except billing_store.BillingCommitError:
                    return _render_billing_503("결제 상태를 저장하지 못했어요. 잠시 후 다시 시도해주세요.")
                return _redirect_terminal()
            else:
                return _billing_redirect(error="결제 승인 확인에 실패했어요. 잠시 후 다시 확인해주세요.")
        else:
            result = confirm_payment(payment_key=payment_key, order_id=order_id, amount=amount) or {}
        if result.get("sandbox") is True:
            try:
                billing_store.finish_test_confirm_payment(
                    seller_id=sid, order_id=order_id, completed=False,
                    amount=amount, payment_key=payment_key, plan=plan,
                )
            except billing_store.BillingTerminatedError:
                return _redirect_terminal()
            except billing_store.BillingCommitError:
                return _render_billing_503("결제 상태를 저장하지 못했어요. 잠시 후 다시 시도해주세요.")
            return _billing_redirect(error="결제 승인 확인에 실패했어요. 잠시 후 다시 확인해주세요.")
        if not result.get("ok") or str(result.get("status") or "").upper() != "DONE":
            if result.get("terminal_failure") is True:
                try:
                    billing_store.mark_payment_terminated(
                        seller_id=sid, order_id=order_id, status=str(result.get("status") or "CANCELED")
                    )
                except billing_store.BillingCommitError:
                    return _render_billing_503("결제 상태를 저장하지 못했어요. 잠시 후 다시 시도해주세요.")
                return _redirect_terminal()
            return _billing_redirect(error="결제 승인 확인에 실패했어요. 잠시 후 다시 확인해주세요.")
        if "payment_key" in result and str(result.get("payment_key") or "").strip() != payment_key:
            return _billing_redirect(error="결제 확인 정보를 찾지 못했어요. 다시 시도해주세요.")
        if "order_id" in result and str(result.get("order_id") or "") != order_id:
            return _billing_redirect(error="결제 확인 정보를 찾지 못했어요. 다시 시도해주세요.")
        if "amount" in result:
            raw_amount = result.get("amount")
            if raw_amount is None or isinstance(raw_amount, bool) or isinstance(raw_amount, float):
                confirmed_amount = -1
            elif isinstance(raw_amount, int):
                confirmed_amount = raw_amount
            elif isinstance(raw_amount, str) and raw_amount.strip().isdigit():
                confirmed_amount = int(raw_amount.strip())
            else:
                confirmed_amount = -1
            if confirmed_amount != amount:
                return _billing_redirect(error="결제 금액이 일치하지 않아 확인에 실패했어요.")
        try:
            billing_store.finish_test_confirm_payment(
                seller_id=sid, order_id=order_id, completed=True,
                amount=amount, payment_key=payment_key, plan=plan,
            )
        except billing_store.BillingTerminatedError:
            return _redirect_terminal()
        except billing_store.BillingCommitError:
            return _render_billing_503("결제 상태를 저장하지 못했어요. 잠시 후 다시 시도해주세요.")
        return _billing_redirect(notice="테스트 결제가 승인됐어요 — 테스트 키라 요금제는 바꾸지 않았어요.")

    try:
        claimed_intent, claim_state = billing_store.claim_confirm_payment(
            seller_id=sid,
            plan=plan,
            order_id=order_id,
            amount=amount,
            payment_key=payment_key,
            live=True,
        )
    except billing_store.BillingCommitError:
        return _render_billing_503("결제 승인 확인을 시작하지 못했어요. 잠시 후 다시 시도해주세요.")
    if claim_state == "terminated":
        return _redirect_terminal()
    if claim_state == "env_mismatch":
        return _billing_redirect(error=env_err_msg)
    if claim_state == "mismatch":
        return _billing_redirect(error="결제 확인 정보를 찾지 못했어요. 다시 시도해주세요.")
    if claim_state == "already_confirmed":
        try:
            outcome = billing_store.apply_confirmed_payment(order_id, seller_id=sid)
        except billing_store.BillingTerminatedError:
            return _redirect_terminal()
        except billing_store.BillingCommitError:
            return _billing_redirect(error=delay_msg, order_id=order_id)
        return _redirect_applied_notice(outcome, plan)
    if claim_state == "already_confirming":
        looked = lookup_payment(order_id=order_id, payment_key=payment_key, expected_amount=amount) or {}
        if looked.get("ok") and str(looked.get("status") or "").upper() == "DONE" and not looked.get("sandbox"):
            result = looked
        elif looked.get("terminal_failure") is True:
            try:
                billing_store.mark_payment_terminated(
                    seller_id=sid, order_id=order_id, status=str(looked.get("status") or "CANCELED")
                )
            except billing_store.BillingCommitError:
                return _render_billing_503("결제 상태를 저장하지 못했어요. 잠시 후 다시 시도해주세요.")
            return _redirect_terminal()
        else:
            return _billing_redirect(error=check_delay_msg, order_id=order_id)
    else:
        result = confirm_payment(payment_key=payment_key, order_id=order_id, amount=amount) or {}

    if result.get("sandbox") is True:
        try:
            billing_store.clear_confirming_payment(seller_id=sid, order_id=order_id)
            billing_store.pop_pending_payment(order_id, seller_id=sid)
        except billing_store.BillingCommitError:
            return _render_billing_503("결제 상태를 저장하지 못했어요. 잠시 후 다시 시도해주세요.")
        return _billing_redirect(error="결제 승인 확인에 실패했어요. 잠시 후 다시 확인해주세요.")
    if not result.get("ok") or str(result.get("status") or "").upper() != "DONE":
        if result.get("terminal_failure") is True:
            try:
                billing_store.mark_payment_terminated(
                    seller_id=sid, order_id=order_id, status=str(result.get("status") or "CANCELED")
                )
            except billing_store.BillingCommitError:
                return _render_billing_503("결제 상태를 저장하지 못했어요. 잠시 후 다시 시도해주세요.")
            return _redirect_terminal()
        return _billing_redirect(error=check_delay_msg, order_id=order_id)
    if "payment_key" in result and str(result.get("payment_key") or "").strip() != payment_key:
        logger.warning("Toss 승인 키 불일치(seller=%s, order=%s)", sid, order_id)
        return _billing_redirect(error="결제 확인 정보를 찾지 못했어요. 다시 시도해주세요.")
    if "order_id" in result and str(result.get("order_id") or "") != order_id:
        logger.warning("Toss 승인 주문번호 불일치(seller=%s, expected=%s, got=%s)", sid, order_id, result.get("order_id"))
        return _billing_redirect(error="결제 확인 정보를 찾지 못했어요. 다시 시도해주세요.")
    if "amount" in result:
        raw_amount = result.get("amount")
        if raw_amount is None or isinstance(raw_amount, bool) or isinstance(raw_amount, float):
            confirmed_amount = -1
        elif isinstance(raw_amount, int):
            confirmed_amount = raw_amount
        elif isinstance(raw_amount, str) and raw_amount.strip().isdigit():
            confirmed_amount = int(raw_amount.strip())
        else:
            confirmed_amount = -1
        if confirmed_amount != amount:
            logger.warning("Toss 승인 금액 불일치(seller=%s, order=%s, expected=%s, got=%s)",
                           sid, order_id, amount, raw_amount)
            return _billing_redirect(error="결제 금액이 일치하지 않아 확인에 실패했어요.")

    try:
        billing_store.record_confirmed_payment(
            seller_id=sid,
            plan=plan,
            order_id=order_id,
            amount=amount,
            payment_key=payment_key,
            strict=billing_store._payment_persistence_required(),
            live=True,
            reserved_seq=int((claimed_intent or {}).get("seq") or 0),
        )
        outcome = billing_store.apply_confirmed_payment(order_id, seller_id=sid)
    except billing_store.BillingTerminatedError:
        return _redirect_terminal()
    except billing_store.BillingCommitError:
        logger.error("Toss 승인 후 원장/플랜 반영 지연(seller=%s, order=%s, plan=%s, amount=%s)",
                     sid, order_id, plan, amount)
        return _billing_redirect(error=delay_msg, order_id=order_id)
    return _redirect_applied_notice(outcome, plan)


@bp.get("/billing/fail")
def billing_fail():
    """토스 결제 실패 콜백 — 정직 안내."""
    code = (request.args.get("code") or "").strip()
    message = (request.args.get("message") or "").strip()
    reason = message or "결제가 완료되지 않았어요."
    if code:
        reason = f"{reason} (사유: {code})"
    return _billing_redirect(error=reason)


@bp.get("/about")
def about_page():
    """소개 — '고가브릿지란?' (애플 톤, v5). 로그인 없이도 볼 수 있음."""
    return render_template("about.html")


@bp.get("/start")
def onboarding_wizard():
    """For Beginners 키노트형 온보딩 위저드 (v5).

    풀스크린 + 좌측 스텝퍼 + 화면당 1~2버튼. 각 단계는 실제 동작(구글 로그인/마켓 연결/
    확장 설치/첫 수집)으로 이어진다. 로그인 없이도 진입 가능(구글 로그인 단계가 첫 관문).
    """
    logged_in = bool(session.get("user_id"))
    # 마켓 연결 여부(로그인 시) — 단계 완료 자동 판정
    markets_connected = 0
    if logged_in:
        try:
            from . import market_credentials as mc
            sid = _seller_id()
            markets_connected = sum(1 for m in ("shopify", "coupang", "smartstore", "elevenst", "woocommerce")
                                    if mc.is_connected(sid, m))
        except Exception:
            markets_connected = 0
    return render_template("onboarding_wizard.html",
                           logged_in=logged_in, markets_connected=markets_connected)


@bp.get("/guide/business")
def guide_business():
    """사업자등록 · 통신판매업 신고 · 구매대행 유의 클릭-스루 가이드 (Phase 243, 브리프 §4.3).

    공식 사이트 딥링크 + 단계 설명 + 체크리스트 + 면책(법·세무는 변동되며 최종은
    관할 세무서/전문가 확인 — 단정 금지).
    """
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.url))
    return render_template("guide_business.html", page="guide_business")


@bp.get("/guide/sources")
def guide_sources():
    """v70 STEP4: 기본 지원 소싱처 레지스트리 문서 — 확장 KGP_DEFAULT_SOURCES와 일치(가드 강제).

    각 사이트의 목록/호버/상세 버튼 보장 계약을 표로. 미지원 사이트는 확장 소싱처 관리에서 직접 추가(정직).
    """
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.url))
    from src.collectors.sourcing_registry import registry_rows, snapshot_needed
    return render_template("guide_sources.html", page="guide_sources",
                           sites=registry_rows(), snapshot_needed=snapshot_needed())


@bp.post("/markets/connect/<market>")
def markets_connect_save(market):
    """셀러 마켓 자격증명 저장 (JSON)."""
    from .i18n import tr, trmsg
    if not _check_auth():
        return jsonify({"ok": False, "error": tr("로그인이 필요합니다.")}), 401
    from . import market_credentials as mc

    market = (market or "").strip().lower()
    if market not in mc.MARKET_CRED_FIELDS:
        return jsonify({"ok": False, "error": tr("지원하지 않는 마켓입니다.")}), 404

    data = request.get_json(force=True, silent=True) or {}
    values = data.get("values")
    if not isinstance(values, dict):
        return jsonify({"ok": False, "error": tr("입력한 연결 정보를 읽지 못했어요. 화면을 새로고침한 뒤 다시 저장해 주세요.")}), 400

    try:
        if market in mc.STORE_IDS:
            mc.save(_seller_id(), market, values, expected_client_id=_expected_store_id(data),
                    replace_store=data.get("replace_store") is True)
        else:
            mc.save(_seller_id(), market, values)
        return jsonify({"ok": True, "status": mc.status(_seller_id(), market)})
    except ValueError as exc:
        # F34-1: **거부는 거부라고 말한다.** 보낸 값이 이 마켓에 없는 칸뿐이면 예전엔
        #   아무것도 안 쓰고 200 「저장했어요」였다 — 셀러는 저장된 줄 알았다.
        logger.warning("마켓 자격증명 저장 거부 (%s): %s", market, exc)
        return jsonify({"ok": False, "user_message": True,
                        "error": trmsg(_scrub_infra(str(exc)))}), 400
    except Exception as exc:
        # F30-3: 예전엔 「저장 중 오류가 발생했습니다」 한 줄이었고, 화면은 그마저
        #   「인터넷 연결이 불안정했어요」로 덮었다 — **우리 저장소가 죽은 것**과
        #   **인터넷이 끊긴 것**을 셀러가 가릴 수 없었다. 사유 종류를 그대로 싣는다
        #   (접속 문자열·자격 값은 절대 나가지 않는다 — 예외 **타입과 메시지**만).
        logger.warning("마켓 자격증명 저장 오류 (%s): %s", market, exc)
        # 사유 문장은 저장소(`market_credentials`)가 한국어로 만든다 — 화면에 낼 때 옮긴다(예외 이름은 그대로 둔다).
        head = f"{type(exc).__name__}: "
        why = _scrub_infra(f"{head}{exc}")
        why = head + trmsg(why[len(head):]) if why.startswith(head) else trmsg(why)
        # 12-31 라운드3(22): 「우리 저장이 실패했다」는 구분은 지키되(인터넷 탓이 아니다) 판매자에게 예외 이름·설정 이름은 싣지 않는다.
        #   사유 원문은 위 로그에 남고, 관리자에게만 문장 뒤에 붙는다.
        said = tr("연결 정보를 저장하지 못했어요 — 저희 쪽 문제예요. 잠시 후 다시 저장해 주세요. 계속되면 문의해 주세요.")
        try:
            _adm = bool(_is_admin_user())
        except Exception:
            _adm = False
        return jsonify({"ok": False, "user_message": True,
                        "error": said + (f" ({why})" if _adm else "")}), 500


@bp.post("/markets/connect/<market>/test")
def markets_connect_test(market):
    """셀러 자격증명(저장값 + 입력 중 값)으로 라이브 연결 테스트."""
    from .i18n import tr
    if not _check_auth():
        return jsonify({"ok": False, "error": tr("로그인이 필요합니다.")}), 401
    from . import market_credentials as mc
    from .market_integration_diagnostics import normalize_market_diagnostic_result, run_market_diagnostic

    market = (market or "").strip().lower()
    if market not in mc.MARKET_CRED_FIELDS:
        return jsonify({"ok": False, "error": tr("지원하지 않는 마켓입니다.")}), 404

    data = request.get_json(force=True, silent=True) or {}
    pending = data.get("values") if isinstance(data.get("values"), dict) else {}
    allowed = {f["env"] for f in mc.MARKET_CRED_FIELDS[market]}
    extra = {k: str(v).strip() for k, v in pending.items() if k in allowed and str(v).strip()}

    try:
        sid = _seller_id()
        markets = market
        if market in mc.STORE_IDS and not mc.seller_is_shared(sid):
            stored = mc.get(sid, market)
            old_id = stored.get(mc.STORE_IDS[market], "")
            if _expected_store_id(data) != old_id:
                return jsonify({"ok": False, "error": tr("연결된 가게가 바뀌었어요. 새로고침한 뒤 다시 확인해 주세요.")}), 409
            if old_id and extra.get(mc.STORE_IDS[market], old_id) != old_id:
                try:
                    extra = mc.replacement_keys(market, extra)
                except ValueError as exc:
                    return jsonify({"ok": False, "error": str(exc)}), 400
            else:
                extra = {**stored, **extra}
            markets = []  # Use the checked snapshot without reloading a different store.
        with mc.seller_market_env(sid, markets, extra=extra):
            result = normalize_market_diagnostic_result(run_market_diagnostic(_diag_market_key(market)))
        return jsonify({"ok": True, "result": _seller_diagnostic(result)})
    except KeyError:
        return jsonify({"ok": False, "error": tr("지원하지 않는 마켓입니다.")}), 404
    except Exception as exc:
        logger.warning("마켓 연결 테스트 오류 (%s): %s", market, exc)
        return jsonify({"ok": False, "error": tr("연결을 확인하지 못했어요. 잠시 뒤 다시 눌러 주세요.")}), 500


def _expected_store_id(body):
    """An old form without a store ID can only act on an unconfigured seller."""
    from . import market_credentials as mc
    if mc.seller_is_shared(_seller_id()):
        return None
    value = body.get("expected_client_id") if isinstance(body, dict) else None
    return value if isinstance(value, str) else ""


@bp.post("/markets/connect/<market>/disconnect")
def markets_connect_disconnect(market):
    """셀러 마켓 자격증명 삭제(연결 해제)."""
    from .i18n import tr
    if not _check_auth():
        return jsonify({"ok": False, "error": tr("로그인이 필요합니다.")}), 401
    from . import market_credentials as mc

    market = (market or "").strip().lower()
    if market not in mc.MARKET_CRED_FIELDS:
        return jsonify({"ok": False, "error": tr("지원하지 않는 마켓입니다.")}), 404

    body = request.get_json(silent=True) or {}
    expected = _expected_store_id(body) if market in mc.STORE_IDS else None
    try:
        if expected is not None:
            removed = mc.delete(_seller_id(), market, expected_client_id=expected)
        else:
            removed = mc.delete(_seller_id(), market)
    except mc.StoreChanged as exc:
        return jsonify({"ok": False, "error": str(exc)}), 409
    except Exception as exc:
        logger.warning("마켓 연결 해제 실패 (%s): %s", market, type(exc).__name__)
        return jsonify({"ok": False, "user_message": True,
                        "error": tr("연결 해제를 확인하지 못했어요. 새로고침한 뒤 연결 상태를 확인해 주세요.")}), 503
    # Private sellers already paused imports in the credential transaction.
    if removed and market in mc.STORE_IDS and expected is None:
        try:
            from .orders.sync_service import stop_auto
            stop_auto(_seller_id())
        except Exception as exc:
            logger.warning("자동 동기화 멈춤 실패: %s", type(exc).__name__)
    return jsonify({"ok": True, "removed": removed, "status": mc.status(_seller_id(), market)})


# ---------------------------------------------------------------------------
# Phase 134: AI 카피라이터 엔드포인트
# ---------------------------------------------------------------------------

@bp.post("/collect/ai-copy")
def collect_ai_copy():
    """AI 카피 생성 (Phase 134).

    Request body: {
        "title": str,
        "description": str,
        "brand": str,
        "marketplace": str,
        "source_lang": str,
        "variants": int,
        "price_krw": int,
    }
    Response: {"ok": true, "results": [...]}
    """
    data = request.get_json(force=True, silent=True) or {}
    title = (data.get("title") or "").strip()
    if not title:
        return jsonify({"ok": False, "error": "상품명이 필요합니다."}), 400

    from src.ai.budget import BudgetExceededError
    try:
        from src.ai.copywriter import AICopywriter, CopyRequest

        req = CopyRequest(
            title=title,
            description=data.get("description", ""),
            brand=data.get("brand"),
            marketplace=data.get("marketplace"),
            source_lang=data.get("source_lang", "en"),
            price_krw=int(data["price_krw"]) if data.get("price_krw") else None,
            variants=max(1, min(int(data.get("variants", 1)), 5)),
        )
        writer = AICopywriter()
        results = writer.generate(req)
        return jsonify({"ok": True, "results": [r.to_dict() for r in results]})
    except BudgetExceededError as exc:
        # v87-W7a: '서버' 월 예산임을 명시 — OpenAI 결제와 무관(오너가 지갑 뒤지지 않게).
        return jsonify({"ok": False,
                        "error": _for_seller(
                            "이번 달 AI 사용 한도를 다 썼어요. 다음 달 초부터 다시 쓸 수 있어요.",
                            "서버 월 예산(AI_MONTHLY_BUDGET_USD) 상한에 도달했습니다 — OpenAI 잔액 아님. 상한을 올리거나 내달 초까지 대기하세요."),
                        "budget": exc.summary}), 402
    except Exception as exc:
        logger.warning("AI 카피 생성 오류: %s", exc)
        return jsonify({"ok": False, "error": "AI 카피 생성 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500


@bp.get("/ai-budget")
def ai_budget():
    """AI 예산 현황 JSON (Phase 134)."""
    try:
        from src.ai.budget import BudgetGuard
        guard = BudgetGuard()
        return jsonify({"ok": True, "budget": guard.summary()})
    except Exception as exc:
        logger.warning("AI 예산 조회 오류: %s", exc)
        return jsonify({"ok": False, "error": "예산 조회 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500


# ---------------------------------------------------------------------------
# Phase 134: 다채널 메시징 엔드포인트
# ---------------------------------------------------------------------------

@bp.get("/messaging")
def messaging():
    """다채널 메시징 페이지 (Phase 134)."""
    if not _check_auth():
        return redirect(url_for("seller_console.index"))
    _g = _owner_pool_gate()                                  # Z9: 오너 채널 상태·발송 로그(구매자 대상)
    if _g is not None:
        return _g

    try:
        from src.messaging.router import MessageRouter
        router = MessageRouter()
        channels_status = router.channels_status()
        log = router._log.recent(50)
    except Exception as exc:
        logger.warning("메시징 상태 로드 실패: %s", exc)
        channels_status = []
        log = []

    events = [
        "order_received", "payment_confirmed", "order_shipped",
        "order_delivered", "refund_requested", "refund_completed",
        "out_of_stock", "cs_auto_reply",
    ]
    locales = ["ko", "ja", "en", "zh-CN"]

    return render_template(
        "messaging.html",
        page="messaging",
        channels_status=channels_status,
        log=log,
        events=events,
        locales=locales,
    )


@bp.get("/cs/messaging")
def cs_messaging_alias():
    """CS 메시징 별칭 경로 (Phase 145)."""
    return redirect(url_for("seller_console.messaging"))


@bp.get("/cs/inbox")
def cs_inbox():
    if not _check_auth():
        return redirect(url_for("seller_console.index"))
    if not _cs_role_allowed():
        abort(403)
    from src.cs_bot.faq_store import FAQStore
    from src.cs_bot.channels import CHANNEL_LABELS, market_screen, account_label
    from src.cs_bot.inbox_store import STATUS_LABELS
    from src.cs_bot.scheduler import market_poll_status
    from src.cs_bot.inbox_store import InboxStore
    from src.cs_bot.replier import suggest_reply_details

    store = InboxStore()
    faq_store = FAQStore()
    status = (request.args.get("status") or "").strip()
    channel = (request.args.get("channel") or "").strip()
    query = (request.args.get("q") or "").strip().lower()
    selected_id = (request.args.get("msg") or "").strip()

    messages = store.list_messages(status=status or None, channel=channel or None, limit=200)
    selected = store.get(selected_id) if selected_id else None
    stats = store.stats_24h()
    if query:
        messages = [
            m
            for m in messages
            if query in (m.body or "").lower() or query in (m.customer_name or "").lower() or query in (m.order_no or "").lower()
        ]

    if not selected_id:
        selected = messages[0] if messages else None
    if selected and not selected.done and not selected.suggested_reply:
        suggested, _, matched_faq = suggest_reply_details(selected, faq_store)
        selected.suggested_reply = suggested
        selected.matched_faq_id = matched_faq.faq_id if matched_faq else ""

    identity = _infer_customer_identity(selected) if selected else {}
    matched_channels = _find_cross_channel_messages(messages, identity)

    return render_template(
        "cs_inbox.html",
        page="cs_bot", channel_labels=CHANNEL_LABELS, status_labels=STATUS_LABELS,
        market_poll=market_poll_status(),
        market_link=market_screen(selected.channel) if selected else {},
        account_label=account_label,
        messages=messages,
        selected=selected,
        identity=identity,
        matched_channels=matched_channels,
        stats=stats,
        filters={"status": status, "channel": channel, "q": query},
    )


@bp.get("/cs/autoreply")
def cs_autoreply_alias():
    """CS 자동응답 별칭 경로 (Phase 145)."""
    return redirect(url_for("seller_console.cs_inbox"))


@bp.route("/cs/faq", methods=["GET", "POST"])
def cs_faq():
    if not _check_auth():
        return redirect(url_for("seller_console.index"))
    if not _cs_role_allowed():
        abort(403)
    from src.cs_bot.faq_store import FAQEntry, FAQStore

    store = FAQStore()
    if request.method == "POST":
        action = (request.form.get("action") or "create").strip()
        if action == "delete":
            faq_id = (request.form.get("faq_id") or "").strip()
            if faq_id:
                store.delete(faq_id)
        else:
            faq_id = (request.form.get("faq_id") or f"faq_{uuid.uuid4().hex[:10]}").strip()
            language = (request.form.get("language") or request.form.get("locale") or "ko").strip()
            if language == "zh-CN":
                language = "zh"
            if language not in _CS_FAQ_SUPPORTED_LOCALES:
                language = "ko"
            keywords = (request.form.get("keywords") or request.form.get("keyword") or "").strip()
            question = (request.form.get("question") or keywords or "").strip()
            answer_template = (request.form.get("answer_template") or request.form.get("answer") or "").strip()
            category = (request.form.get("category") or "general").strip()
            entry = FAQEntry(
                faq_id=faq_id,
                category=category or "general",
                language=language,
                question=question,
                keywords=[x.strip() for x in keywords.split(",") if x.strip()],
                answer_template=answer_template,
                priority=int(request.form.get("priority") or 0),
                enabled=request.form.get("enabled", "1") in {"1", "true", "on", "yes"},
            )
            if action == "update":
                store.update(entry)
            elif question and answer_template:
                store.create(entry)

    preview_text = (request.args.get("preview") or "").strip()
    preview = store.search_by_keywords(preview_text, language=(request.args.get("language") or "ko")) if preview_text else []
    faq_items = store.list_all(enabled_only=False)
    return render_template(
        "cs_faq.html",
        page="cs_bot",
        faq_items=faq_items,
        worksheet="cs_faq",
        locales=sorted(_CS_FAQ_SUPPORTED_LOCALES),
        preview_text=preview_text,
        preview=preview[:5],
    )


def _cs_respond_back(message_id: str = "") -> str:
    """답변을 처리한 뒤 돌아갈 곳 — 휴대폰 화면에서 보냈으면 휴대폰 화면, 아니면 큰 화면 문의함.

    받은 주소로 보내지 않는다. 숨은 칸 `return_to=mobile` 이나 같은 사이트의 휴대폰 화면에서 왔다는
    표시만 보고 **정해진 두 곳 중 하나**를 고른다(바깥 주소로 튕기는 길이 없다).
    """
    mobile = url_for("seller_console.cs_mobile")
    want = (request.form.get("return_to") or "").strip().lower()
    if not want:
        try:
            ref = urlparse(request.referrer or "")
            if ref.path.rstrip("/") == mobile.rstrip("/") and ref.netloc in ("", request.host):
                want = "mobile"
        except ValueError:
            want = ""
    if want == "mobile":
        return mobile
    if message_id:
        return url_for("seller_console.cs_inbox", msg=message_id)
    return url_for("seller_console.cs_inbox")


@bp.post("/cs/inbox/respond")
def cs_inbox_respond():
    if not _check_auth():
        return redirect(url_for("seller_console.index"))
    if not _cs_role_allowed():
        abort(403)
    from src.cs_bot.inbox_store import InboxStore
    from flask import flash
    message_id = (request.form.get("message_id") or "").strip()
    action = (request.form.get("action") or "").strip()
    store = InboxStore()
    from src.cs_bot.inbox_store import claim_message
    if not message_id:
        return redirect(_cs_respond_back())
    acquired = None
    try:
        with claim_message(message_id, sending=False) as acquired:
            if not acquired:
                flash("이미 처리 중이거나 발송 기록을 확인해야 하는 문의예요. 해당 채널을 확인해 주세요.", "warning")
                return redirect(_cs_respond_back(message_id))
            return _respond_claimed(store, message_id, action, acquired)
    except (InboxStorageError, OSError):
        logger.exception("문의 처리 기록 실패")
        if acquired and acquired.attempted:
            flash("발송 결과를 저장하지 못했습니다. 다시 보내지 말고 해당 채널에서 답변을 확인하세요.", "warning")
        else:
            flash("문의를 불러오지 못했어요. 답변은 보내지 않았으니 잠시 뒤 다시 시도해 주세요.", "warning")
        return redirect(_cs_respond_back(message_id))


def _respond_claimed(store, message_id, action, claim):
    from flask import flash
    from src.cs_bot.channels import deliver
    from src.cs_bot.quality_logger import log_reply_quality

    row = store.get(message_id)
    if not row:
        flash("문의를 찾지 못했어요.", "warning")
        return redirect(_cs_respond_back())
    back = _cs_respond_back(message_id)
    if row.done:
        flash("이미 처리한 문의라 다시 보내지 않았어요.", "warning")
        return redirect(back)
    market = row.channel in {"coupang_qa", "naver_qa"}
    if action == "send" and row.status == "market_check":
        flash("마켓에서 답변 여부를 확인해 주세요. 중복 발송을 막기 위해 보내지 않았어요.", "warning")
        return redirect(back)
    if action == "recheck" and market and row.status == "market_check":
        from src.cs_bot.channels import ADAPTERS
        from src.cs_bot.inbox_store import make_message_id
        confirmed = False
        if row.account and row.raw_id and message_id == make_message_id(row.channel, row.account, row.raw_id):
            try:
                confirmed = ADAPTERS[row.channel]().is_pending(row.account, row.raw_id, row.body, row.received_at)
            except Exception:
                logger.warning("마켓 문의 재조회 실패", exc_info=True)
        row.final_reply = request.form.get("final_reply", row.final_reply).replace("[번역 검수 필요]", "").strip()
        if confirmed:
            row.status = "in_progress" if row.final_reply else "open"
            flash("미답변 문의를 확인했습니다. 답변 내용을 검토한 뒤 보내세요.", "success")
        else:
            flash("같은 미답변 문의를 확인하지 못했습니다. 판매자센터에서 확인하세요.", "warning")
        store.upsert(row)
        return redirect(back)
    if action == "elsewhere" and market:
        row.status = "elsewhere"
        store.upsert(row)
        return redirect(back)
    if action not in {"hold", "resolve", "send"}:
        flash("문의가 들어온 채널로만 답변할 수 있어요.", "warning")
        return redirect(back)
    # 번역 실패 표시(「[번역 검수 필요]」)는 판매자에게 보이는 안내다 — 손님에게 가는 글에는 넣지 않는다.
    reply = (request.form.get("final_reply") or "").replace("[번역 검수 필요]", "").strip()
    if action == "send":
        if not reply:
            flash("답변을 입력해 주세요.", "warning")
            return redirect(back)
        try:
            if market:
                sent, reason = deliver(row, reply, on_attempt=claim.mark_attempted)
            else:
                claim.mark_attempted()
                sent, reason = deliver(row, reply)
        except Exception:
            sent, reason = False, "발송 결과를 확인하지 못했어요. 다시 보내기 전에 해당 채널을 확인해 주세요."
        row.status = "sent" if sent else ("market_check" if market else "in_progress")
        if sent:
            row.responded_at = datetime.now(timezone.utc).isoformat()
        else:
            flash(reason, "warning")
    else:
        if action == "resolve":
            row.status = "closed"
        elif row.status != "market_check":
            row.status = "in_progress"
    row.final_reply = reply
    store.upsert(row)
    if row.status == "sent":
        accepted = bool(row.suggested_reply and _text_similarity(reply, row.suggested_reply) >= 0.95)
        try:
            log_reply_quality(row, row.suggested_reply, reply, accepted)
        except Exception:
            logger.warning("답변 품질 기록 실패", exc_info=True)
    return redirect(back)


@bp.route("/cs/quality", methods=["GET", "POST"])
def cs_quality():
    if not _check_auth():
        return redirect(url_for("seller_console.index"))
    if not _cs_role_allowed():
        abort(403)
    from src.cs_bot.faq_store import FAQStore
    from src.cs_bot.quality_logger import get_low_quality_records
    from src.cs_bot.inbox_store import InboxStore

    faq_store = FAQStore()
    if request.method == "POST":
        action = (request.form.get("action") or "").strip()
        faq_id = (request.form.get("faq_id") or "").strip()
        if action == "promote" and faq_id:
            final_reply = (request.form.get("last_final") or "").strip()
            target = faq_store.get(faq_id)
            if target and final_reply:
                target.answer_template = final_reply
                faq_store.update(target)

    low_quality = get_low_quality_records(threshold=_cs_quality_threshold(request.args.get("threshold")))
    rows = InboxStore().list_messages(limit=5000)
    response_minutes: list[float] = []
    for row in rows:
        if not row.received_at or not row.responded_at:
            continue
        try:
            recv = datetime.fromisoformat(row.received_at.replace("Z", "+00:00"))
            resp = datetime.fromisoformat(row.responded_at.replace("Z", "+00:00"))
            if resp >= recv:
                response_minutes.append((resp - recv).total_seconds() / 60)
        except Exception:
            continue
    return render_template(
        "cs_quality.html",
        page="cs_bot",
        low_quality=low_quality,
        avg_response=round(sum(response_minutes) / len(response_minutes), 1) if response_minutes else 0.0,
        p95_response=round(_p95(response_minutes), 1),
    )


def _cs_quality_threshold(raw, default: float = 0.5) -> float:
    """주소에 실려 온 기준값 — 숫자가 아니거나 0~1 밖이면 기본값(화면을 죽이지 않는다)."""
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    return value if 0.0 <= value <= 1.0 else default


def _text_similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, (a or "").strip(), (b or "").strip()).ratio()


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(int(len(ordered) * 0.95), len(ordered) - 1)
    return float(ordered[idx])


@bp.get("/cs/sla")
def cs_sla():
    if not _check_auth():
        return redirect(url_for("seller_console.index"))
    if not _cs_role_allowed():
        abort(403)
    from src.cs_bot.inbox_store import InboxStore
    from src.cs_bot.sla import classify_sla

    store = InboxStore()
    rows = store.list_messages(limit=5000)
    summary = classify_sla(rows)
    by_channel: dict[str, int] = {}
    by_category: dict[str, int] = {}
    for row in rows:
        by_channel[row.channel] = by_channel.get(row.channel, 0) + 1
        by_category[row.category or "general"] = by_category.get(row.category or "general", 0) + 1
    return render_template(
        "cs_sla.html",
        page="cs_bot",
        summary=summary,
        by_channel=by_channel,
        by_category=by_category,
    )


@bp.get("/cs/mobile")
def cs_mobile():
    """운영자 모바일 PWA."""
    if not _check_auth():
        return redirect(url_for("seller_console.index"))
    if not _cs_role_allowed():
        abort(403)
    from src.cs_bot.inbox_store import InboxStore
    store = InboxStore()
    # 미응답 우선 정렬
    messages = store.list_messages(status="open", limit=50)
    stats = store.stats_24h()
    return render_template(
        "cs_mobile.html",
        page="cs_bot",
        messages=messages,
        stats=stats,
    )


@bp.get("/cs/stats")
def cs_stats():
    """CS 통계 대시보드."""
    if not _check_auth():
        return redirect(url_for("seller_console.index"))
    if not _cs_role_allowed():
        abort(403)
    from src.cs_bot.inbox_store import InboxStore, SENT_STATUSES
    store = InboxStore()
    rows = store.list_messages(limit=5000)
    # 채널별 통계
    by_channel: dict[str, dict] = {}
    by_category: dict[str, dict] = {}
    by_language: dict[str, int] = {}
    response_times: list[float] = []
    ai_suggested = 0
    ai_used = 0

    for row in rows:
        # 채널
        ch = row.channel or "unknown"
        by_channel.setdefault(ch, {"total": 0, "resolved": 0})
        by_channel[ch]["total"] += 1
        if row.done:
            by_channel[ch]["resolved"] += 1
        # 카테고리
        cat = row.category or "general"
        by_category.setdefault(cat, {"total": 0, "resolved": 0})
        by_category[cat]["total"] += 1
        if row.done:
            by_category[cat]["resolved"] += 1
        # 언어
        lang = row.language or "ko"
        by_language[lang] = by_language.get(lang, 0) + 1
        # 응답 시간
        if row.received_at and row.responded_at:
            try:
                recv = datetime.fromisoformat(row.received_at.replace("Z", "+00:00"))
                resp = datetime.fromisoformat(row.responded_at.replace("Z", "+00:00"))
                if resp >= recv:
                    response_times.append((resp - recv).total_seconds() / 60)
            except Exception:
                pass
        # AI 제안 채택률
        if row.suggested_reply:
            ai_suggested += 1
            # 실제로 보낸 답변만 센다 — 임시 저장(보류)이나 보내지 않고 닫은 문의에도 추천 답변이 그대로 적혀 있다.
            if row.final_reply and row.status in SENT_STATUSES:
                # 간단한 유사도: 같거나 포함이면 채택
                if row.final_reply.strip() == row.suggested_reply.strip() or row.suggested_reply.strip() in row.final_reply:
                    ai_used += 1

    avg_response = round(sum(response_times) / len(response_times), 1) if response_times else 0.0
    ai_adoption_rate = round(ai_used / ai_suggested * 100, 1) if ai_suggested else 0.0

    stats_summary = store.stats_24h()
    return render_template(
        "cs_stats.html",
        page="cs_bot",
        by_channel=by_channel,
        by_category=by_category,
        by_language=by_language,
        avg_response=avg_response,
        ai_adoption_rate=ai_adoption_rate,
        ai_suggested=ai_suggested,
        stats=stats_summary,
        total_messages=len(rows),
    )


@bp.post("/messaging/test")
def messaging_test():
    """테스트 메시지 발송 (Phase 134).

    Request body: {"channel": str, "locale": str, "event": str}
    Response: {"ok": true, "result": {...}}
    """
    from .i18n import tr
    _g = _owner_pool_gate(json_resp=True)                    # Z9: 오너 채널로 실제 발송 — 인증조차 없었다
    if _g is not None:
        return _g
    data = request.get_json(force=True, silent=True) or {}
    channel = (data.get("channel") or "").strip()
    locale = (data.get("locale") or "ko").strip()
    event = (data.get("event") or "order_received").strip()

    try:
        from src.messaging.router import MessageRouter
        router = MessageRouter()
        result = router.test_send(channel, locale, event, {})
        # Sanitize result: only expose safe fields to external response
        safe_result = {
            "sent": result.get("sent", False),
            "channel": result.get("channel", ""),
            "fallback": result.get("fallback"),
        }
        if not safe_result["sent"]:
            # 기록 줄이 안 남는 실패(쓸 채널이 하나도 없음 등)도 화면이 사유를 말하게 문장으로 싣는다 — 원문은 로그에만.
            from src.messaging.labels import send_error_label
            cause = str(result.get("error") or "").strip()
            logger.warning("테스트 메시지 미발송: channel=%s event=%s 사유=%s", channel or "-", event, cause or "-")
            safe_result["reason"] = send_error_label("not_configured" if cause in ("", "None") else cause)
        return jsonify({"ok": True, "result": safe_result})
    except Exception as exc:
        logger.warning("테스트 메시지 오류: %s", exc)
        return jsonify({"ok": False, "error": tr("테스트 메시지를 보내지 못했어요. 채널 연결을 확인한 뒤 다시 보내 주세요.")}), 500


@bp.get("/messaging/log")
def messaging_log():
    """메시지 발송 로그 JSON (Phase 134)."""
    from .i18n import tr
    _g = _owner_pool_gate(json_resp=True)                    # Z9: 인증 없이 발송 로그가 나갔다
    if _g is not None:
        return _g
    n = request.args.get("n", 50, type=int)
    try:
        from src.messaging.router import MessageLog
        log = MessageLog()
        rows = log.recent(n)
        return jsonify({"ok": True, "log": rows})
    except Exception as exc:
        logger.warning("메시지 로그 조회 오류: %s", exc)
        return jsonify({"ok": False, "error": tr("최근 보낸 기록을 불러오지 못했어요. 잠시 뒤 화면을 새로고침해 주세요.")}), 500


@bp.get("/changelog")
def changelog():
    """v81 STEP7: 변경 이력 — 배치 버전별 3줄 요약(자동 누적, 사용자 언어)."""
    from .changelog import get_changelog
    return render_template("changelog.html", page="changelog", entries=get_changelog())


@bp.get("/health")
def health():
    """셀러 콘솔 헬스체크 — 살아 있는지와 배포 판만. 연결 개수는 관리자에게만 보인다."""
    from src.utils.build_info import get_build_sha
    body = {"ok": True, "service": "seller_console", "phase": 128, "build": get_build_sha(), "auth_enabled": _AUTH_ENABLED}
    if not _is_admin_user():
        return jsonify(body)
    try:
        from src.utils.env_catalog import get_api_status
        _api_data = get_api_status()
        api_statuses = _api_data.get("apis", []) if isinstance(_api_data, dict) else _api_data
        active_count = sum(1 for a in api_statuses if a["status"] == "active")
        missing_count = sum(1 for a in api_statuses if a["status"] == "missing")
    except Exception:
        api_statuses = []
        active_count = 0
        missing_count = 0

    body["api_keys"] = {"active": active_count, "missing": missing_count, "total": len(api_statuses)}
    return jsonify(body)


# ---------------------------------------------------------------------------
# 헬퍼: 마켓 레이블
# ---------------------------------------------------------------------------

_MARKETPLACE_LABELS = {
    "coupang": "쿠팡",
    "smartstore": "스마트스토어",
    "11st": "11번가",
    "elevenst": "11번가",
    "kohganemultishop": "코가네멀티샵",
    "woocommerce": "WooCommerce",
    "shopify": "쇼피파이",
    "amazon": "Amazon",
    "ebay": "eBay",
    "shopee": "Shopee",
}


def _marketplace_label(marketplace: str) -> str:
    if marketplace == "kohganemultishop":                        # 오너 12-04 저녁: 오너 자사몰 이름은 공유 사용자에게만
        return _woo_label()
    try:
        from src.markets.adapters.base import get_marketplace_meta

        meta = get_marketplace_meta(marketplace)
        if meta.get("label"):
            return str(meta["label"])
    except Exception:
        pass
    return _MARKETPLACE_LABELS.get(marketplace, marketplace)


def _marketplace_meta(marketplace: str) -> dict:
    try:
        from src.markets.adapters.base import get_marketplace_meta

        return get_marketplace_meta(marketplace)
    except Exception:
        return {
            "market": marketplace,
            "label": _marketplace_label(marketplace),
            "country": "KR",
            "currency": "KRW",
            "locale": "ko-KR",
            "region": "동아시아",
            "is_ready": True,
        }


def _market_configured_for_seller(marketplace: str) -> bool:
    """연결 여부 — **판정은 `mc.is_connected` 하나만 한다**(S1).

    예전엔 여기서 `_market_is_configured`(마켓별 하드코딩 if)로 따로 판정했다. 그래서
    `/seller/markets`와 `/markets/connect`가 **같은 마켓을 다르게 판정**했다(실측: 11번가 키가
    있어도 코드가 `11st`냐 `elevenst`냐에 따라 True/False가 갈렸다). 판정기를 하나로 모은다.
    `mc.canonical_market`이 별칭(11st→elevenst)을 흡수하므로 호출부는 어느 코드로 불러도 된다.
    """
    from . import market_credentials as mc
    return mc.is_connected(_seller_id(), marketplace)


def _market_required_env_hint(marketplace: str) -> str:
    market = (marketplace or "").strip().lower()
    hints = {
        "shopify": "필요 env: SHOPIFY_CLIENT_ID, SHOPIFY_CLIENT_SECRET, SHOPIFY_AUTO_TOKEN(atk_), SHOPIFY_API_VERSION, SHOPIFY_SHOP",
        "coupang": "필요 env: COUPANG_VENDOR_ID, COUPANG_ACCESS_KEY, COUPANG_SECRET_KEY",
        "smartstore": "필요 env: NAVER_COMMERCE_CLIENT_ID, NAVER_COMMERCE_CLIENT_SECRET",
        "11st": "필요 env: ELEVENST_API_KEY",
        "amazon": "필요 env: AMAZON_SP_CLIENT_ID, AMAZON_SP_CLIENT_SECRET, AMAZON_SP_REFRESH_TOKEN, AMAZON_SP_SELLER_ID",
        "ebay": "필요 env: EBAY_CLIENT_ID, EBAY_CLIENT_SECRET, EBAY_REFRESH_TOKEN",
        "shopee": "필요 env: SHOPEE_PARTNER_ID, SHOPEE_PARTNER_KEY, SHOPEE_SHOP_ID",
    }
    return hints.get(market, "")


def _market_price_display(item, target_currency: str) -> tuple[str, str]:
    """마켓 기준 가격 표시 문자열을 생성한다.

    Returns:
        (formatted_price, conversion_note)
    """
    from .market_status import convert_amount, format_currency_amount

    if item.price is None and item.price_krw is not None:
        if target_currency == "KRW":
            return format_currency_amount(float(item.price_krw), "KRW"), ""
        converted, ok = convert_amount(float(item.price_krw), "KRW", target_currency)
        if ok and converted is not None:
            return format_currency_amount(converted, target_currency), "KRW 환산"
        return f"{format_currency_amount(float(item.price_krw), 'KRW')} (미환산)", "환율 미가용"

    if item.price is None:
        return "—", ""

    converted, ok = convert_amount(float(item.price), item.currency, target_currency)
    if ok and converted is not None:
        note = "" if item.currency == target_currency else f"{item.currency}→{target_currency} 환산"
        return format_currency_amount(converted, target_currency), note
    return f"{format_currency_amount(float(item.price), item.currency)} (미환산)", "환율 미가용"


def _select_localized_field(item, target_locale: str, field_name: str) -> tuple[str, bool]:
    """상품의 locale별 번역본을 우선 사용하고, 없으면 원문 폴백한다."""
    localized_map = item.localized if isinstance(getattr(item, "localized", None), dict) else {}
    locale = (target_locale or "ko-KR").strip()
    language = locale.split("-")[0].lower() if locale else "ko"

    candidate = localized_map.get(locale)
    if isinstance(candidate, dict):
        value = str(candidate.get(field_name) or "").strip()
        if value:
            return value, False

    for key, row in localized_map.items():
        if not isinstance(row, dict):
            continue
        if str(key).split("-")[0].lower() != language:
            continue
        value = str(row.get(field_name) or "").strip()
        if value:
            return value, False

    original = str(getattr(item, field_name, "") or "").strip()
    return original, bool(localized_map)


# ---------------------------------------------------------------------------
# 헬퍼: MarginResult → dict 직렬화
# ---------------------------------------------------------------------------

def _result_to_dict(result) -> Dict[str, Any]:
    """MarginResult 인스턴스를 JSON 직렬화 가능한 dict로 변환."""
    try:
        from .margin_calculator import MarginCalculator
        labels = MarginCalculator.MARKETPLACE_LABELS
    except Exception:
        labels = {
            "coupang": "쿠팡", "smartstore": "스마트스토어", "11st": "11번가",
            "kohganemultishop": "코가네멀티샵", "shopify": "쇼피파이",
        }
    return {
        "marketplace": result.marketplace,
        "marketplace_label": (_woo_label() if result.marketplace == "kohganemultishop"
                              else labels.get(result.marketplace, result.marketplace)),
        "cost_in_krw": int(result.cost_in_krw),
        "customs_in_krw": int(result.customs_in_krw),
        "total_landed_cost": int(result.total_landed_cost),
        "fee_known": result.fee_known,
        "commission_pct": float(result.commission_pct) if result.fee_known else None,
        "target_margin_pct": float(result.target_margin_pct),
        "recommended_price": int(result.recommended_price),
        "given_price": int(result.given_price) if result.given_price is not None else None,
        "actual_margin_krw": int(result.actual_margin_krw),
        "actual_margin_pct": float(result.actual_margin_pct),
        "breakeven_price": int(result.breakeven_price),
        "fx_used": result.fx_used,
        "warnings": result.warnings,
        # 하위 호환 필드 (기존 UI가 참조)
        "buy_price_krw": int(result.cost_in_krw),
        "customs_amount_krw": int(result.customs_in_krw),
        "cost_krw": int(result.total_landed_cost),
        "sell_price_krw": int(result.given_price if result.given_price is not None else result.recommended_price),
        "breakeven_krw": int(result.breakeven_price),
    }


# ---------------------------------------------------------------------------
# 공개 API — /api/v1/pricing/calculate
# ---------------------------------------------------------------------------

# 공개 API Blueprint 없이 직접 메인 앱에 붙이기 위해 lazy registration 패턴
def _register_api_routes(app):
    """메인 Flask 앱에 공개 마진 계산 API 라우트 등록."""

    @app.route("/api/v1/pricing/calculate", methods=["POST"])
    def api_pricing_calculate():
        """공개 마진 계산 API.

        Request body: 계산 파라미터 (pricing/calc 와 동일)
        Response: {"ok": true, "result": {...}}
        """
        return _pricing_response(compare=False)


# ---------------------------------------------------------------------------
# Phase 135: Personal Access Token 관리
# ---------------------------------------------------------------------------

@bp.get("/me/tokens")
def personal_tokens():
    """Personal Access Token 관리 페이지 (Phase 135)."""
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.url))
    user_id = _current_user_id()

    tokens = []
    try:
        from src.auth.personal_tokens import list_tokens
        # v39 C: 별칭(user_id↔email)으로 발급된 토큰도 본인 목록에 보이게(표시·삭제 스코프 일치 → 부활 방지).
        tokens = list_tokens(user_id, user_ids=_seller_identities())
    except Exception as exc:
        logger.warning("토큰 목록 조회 실패: %s", exc)

    # C-F17-A5: 「발급 계정」 칸이 `user_id`(UUID)를 그대로 찍고 있었다. 게다가 화면은
    #   `tok.user_id != session_account`(UUID vs 이메일)로 비교해 **모든 토큰에 「다른 계정」**을
    #   달았다 — 이 목록은 `_seller_identities()`로 이미 본인 것만 담기므로 그 뱃지는 뜰 수가 없다.
    #   즉 가짜 신호였다. 실명으로 바꾸고, 못 찾으면 그 칸을 비운다(UUID 승격 금지).
    from src.auth.account_label import account_label as _al
    for _t in tokens:
        _t["account"] = _al(_t.get("user_id"))

    # v38 #6: 활성 토큰만 메인 목록에, 폐기(삭제)된 토큰은 '발급/폐기 이력'으로 분리(목록 어지럽힘 방지).
    active_tokens = [t for t in tokens if not t.get("revoked")]
    revoked_tokens = [t for t in tokens if t.get("revoked")]

    return render_template(
        "personal_tokens.html",
        page="me",
        tokens=active_tokens,
        active_tokens=active_tokens,
        revoked_tokens=revoked_tokens,
        valid_scopes=["collect.write", "catalog.read", "markets.write"],
    )


@bp.get("/api/tokens")
def api_tokens_alias():
    """API 토큰 별칭 경로 (Phase 145)."""
    return redirect(url_for("seller_console.personal_tokens"))


@bp.post("/me/tokens/generate")
def personal_tokens_generate():
    """새 Personal Access Token 발급 (Phase 135).

    Request body: {"scopes": ["collect.write", ...], "expires_days": 365}
    Response: {"ok": true, "raw_token": "tok_...", "expires_at": "..."}
    주의: raw_token은 1회만 반환됨.
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": _me_say("로그인이 필요합니다.")}), 401
    user_id = _current_user_id()

    data = request.get_json(force=True, silent=True) or {}
    scopes = data.get("scopes") or ["collect.write"]
    expires_days = int(data.get("expires_days", 365))

    try:
        from src.auth import personal_tokens as _pt
        result = _pt.generate_token(user_id=user_id, scopes=scopes, expires_days=expires_days)
        return jsonify({"ok": True, **result})
    except _pt.TokenStoreCommitError as exc:
        logger.warning("토큰 발급 저장 실패: %s", exc)
        return jsonify({"ok": False, "error": _me_msg(str(exc))}), 503
    except Exception as exc:
        logger.warning("토큰 발급 실패: %s", exc)
        return jsonify({"ok": False, "error": _me_say("연결 키 발급 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요.")}), 500


@bp.post("/me/tokens/revoke")
def personal_tokens_revoke():
    """Personal Access Token 회수 (Phase 135).

    Request body: {"token_hash": "..."}
    Response: {"ok": true}
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": _me_say("로그인이 필요합니다.")}), 401
    user_id = _current_user_id()

    data = request.get_json(force=True, silent=True) or {}
    token_hash = (data.get("token_hash") or "").strip()
    if not token_hash:
        return jsonify({"ok": False, "error": _me_say("어느 연결 키인지 알 수 없어요. 화면을 새로고침한 뒤 다시 눌러 주세요.")}), 400

    try:
        from src.auth.personal_tokens import revoke_token
        # v39 C: 별칭으로 발급된 토큰도 삭제되게 관용 식별자 매칭(삭제 0건 → 부활 방지). 실제 커밋 시에만 ok.
        ok = revoke_token(token_hash=token_hash, user_id=user_id, user_ids=_seller_identities())
        if not ok:
            return jsonify({"ok": False, "error": _me_say("삭제할 연결 키를 찾지 못했어요(이미 삭제됐거나 권한 없음). 새로고침 후 확인해 주세요.")}), 200
        return jsonify({"ok": ok})
    except Exception as exc:
        logger.warning("토큰 회수 실패: %s", exc)
        return jsonify({"ok": False, "error": _me_say("연결 키 회수 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요.")}), 500


@bp.post("/me/tokens/revoke-bulk")
def personal_tokens_revoke_bulk():
    """토큰 다중선택 삭제 — 체크박스로 고른 여러 토큰을 한 번에 폐기.

    Request body: {"token_hashes": ["...", ...]}
    각 토큰은 revoke_token(PG면 소프트삭제=durable)으로 폐기. 실제 폐기된 것만 revoked에 담아
    정직 집계(부활 0). 본인 스코프(관용 식별자) 밖 토큰은 무시.
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": _me_say("로그인이 필요합니다.")}), 401
    user_id = _current_user_id()
    data = request.get_json(force=True, silent=True) or {}
    hashes = data.get("token_hashes") or []
    if not isinstance(hashes, list) or not hashes:
        return jsonify({"ok": False, "error": _me_say("삭제할 연결 키를 선택해 주세요.")}), 400

    try:
        from src.auth.personal_tokens import revoke_token
        ids = _seller_identities()
        revoked, missed = [], []
        for th in hashes:
            th = (th or "").strip()
            if not th:
                continue
            if revoke_token(token_hash=th, user_id=user_id, user_ids=ids):
                revoked.append(th)
            else:
                missed.append(th)   # 이미 삭제됐거나 본인 것 아님(정직)
        return jsonify({"ok": len(revoked) > 0, "revoked": revoked, "revoked_count": len(revoked), "missed_count": len(missed)})
    except Exception as exc:
        logger.warning("토큰 다중 회수 실패: %s", exc)
        return jsonify({"ok": False, "error": _me_say("연결 키 삭제 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요.")}), 500


# ---------------------------------------------------------------------------
# Phase 135: 북마클릿
# ---------------------------------------------------------------------------

@bp.get("/bookmarklet")
def bookmarklet():
    """북마클릿 설치 페이지 (Phase 135)."""
    from flask import session as _session
    server_url = os.getenv("APP_BASE_URL", "https://kohganepercentiii.com")

    # 사용자 토큰 힌트
    user_id = _session.get("user_id", "dev")

    return render_template(
        "bookmarklet.html",
        page="bookmarklet",
        server_url=server_url,
        user_id=user_id,
    )


_BM_CORE_VER = "bm-v81"   # v81 STEP1: 간이 폴백 정직화(6s·캐시·mode=core) — 코어 버전 스탬프 갱신
_BM_RUN_VER = "run-v62"   # run.js 채택 시 (bm-vN+run-vM)


def _bookmarklet_js(server: str, token: str, translate: bool) -> str:
    """북마클릿 javascript: 코드(로더 구조 — v56 STEP1, 침묵 사망 원천 제거).

    2계층: **인라인 코어(±1.5KB, 검증된 구버전 로직)** 가 토스트 K()를 최우선 정의하고 즉시 '수집 중…'을
    띄운 뒤 og메타+기본 이미지+outerHTML을 전송한다(이것만으로 구버전 수준 수집 보장). 그 전에 **로더**가
    S+'/seller/bookmarklet/run.js?v=…' 를 script로 주입 시도 → 성공하면 확장 추출(window.__kgpRun)이 코어의
    데이터를 대체하고, 실패(CSP·타임아웃)면 코어가 그대로 진행. **어느 경로든 토스트·수집은 반드시 발생.**
    토큰(T)은 코어 closure에만 — run.js URL에 노출 안 함(run.js는 추출 로직만, 전송은 코어가 T로 수행).
    전 구간 try/catch + 최후 보루 alert(토스트 생성조차 실패 시 침묵 금지).
    """
    tr = "true" if translate else "false"
    return (
        "javascript:(function(){"
        "try{"
        "var S='" + server + "',T='" + token + "',TR=" + tr + ",BMV='" + _BM_CORE_VER + "';"
        # ── 토스트 K() 최우선 정의(생성 실패 시 alert 폴백) ──
        "function K(m,ok){try{var t=document.getElementById('kgpbm');if(!t){t=document.createElement('div');t.id='kgpbm';t.style.cssText='position:fixed;right:20px;bottom:84px;z-index:2147483647;display:flex;align-items:center;gap:8px;max-width:300px;padding:10px 14px;border-radius:10px;font:13px/1.4 -apple-system,BlinkMacSystemFont,sans-serif;color:#fff;box-shadow:0 6px 20px rgba(0,0,0,.3)';var ic=document.createElement('img');ic.src=S+'/seller/static/favicon-32.png?v=183';ic.alt='';ic.style.cssText='width:20px;height:20px;border-radius:5px;flex:none;background:#fff';t.appendChild(ic);var tx=document.createElement('span');tx.id='kgpbmx';tx.style.whiteSpace='pre-wrap';t.appendChild(tx);document.body.appendChild(t);}t.style.background=ok?'#16a34a':'#dc2626';var x=document.getElementById('kgpbmx');if(x)x.textContent=m;t.style.opacity='1';clearTimeout(t._h);t._h=setTimeout(function(){t.style.opacity='0'},4500);}catch(e){try{alert('[고가수집기] '+m)}catch(_){}}}"
        "K('수집 중… ('+BMV+')',true);"   # ← 즉시 표시 + 버전 스탬프(v58 STEP3, 죽은 버전 혼동 차단)
        # ── 코어 추출(검증된 구버전: og메타 + 기본 이미지 + outerHTML) ──
        "function M(p){try{var e=document.querySelector('meta[property=\"'+p+'\"],meta[name=\"'+p+'\"]');return e?(e.content||''):''}catch(e){return ''}}"
        "function core(){var imgs=[];var og=M('og:image');if(og)imgs.push(og);"
        "try{[].forEach.call(document.images||[],function(im){if(im&&im.src&&(im.naturalWidth||0)>=300&&!/(logo|sprite|icon|avatar|placeholder|loading|blank|pixel|banner)/i.test(im.src))imgs.push(im.src)})}catch(e){}"
        "return{url:location.href,title:(M('og:title')||document.title||'').slice(0,300),price:M('product:price:amount')||'',currency:M('product:price:currency')||'',description:M('og:description')||M('description')||'',images:imgs.slice(0,30),html:(document.documentElement?document.documentElement.outerHTML:'').slice(0,900000),ext_version:BMV,translate:TR};}"
        # ── 전송(토큰 T는 여기서만) ──
        "function send(data){try{data=data||core();data.translate=TR;}catch(e){data=core();}"
        "try{console.log('[고가수집기] 전송요약',{price:data.price,currency:data.currency,images:(data.images||[]).length,src:data.ext_version})}catch(e){}"
        "var _S=0,_H=false;"
        # v72 STEP1: credentials:'include'로 세션 쿠키 동반(토큰 사망 시 콘솔 세션 폴백), X-KGP:1은 세션 CSRF 방어 헤더.
        "fetch(S+'/api/v1/collect/extension',{method:'POST',credentials:'include',headers:{'Content-Type':'application/json','X-KGP':'1','Authorization':'Bearer '+T},body:JSON.stringify(data)})"
        ".then(function(r){_S=r.status;return r.text().then(function(x){_H=/^\\s*<(!doctype|html)/i.test(x);try{return JSON.parse(x)}catch(e){return{}}})})"
        ".then(function(d){if(d&&d.ok&&d.partial)K('부분 수집 — 셀러 콘솔에서 확인·보완하세요',false);"
        "else if(d&&d.ok)K((data&&data.mode==='core')?'간이 수집 완료 — 제목·이미지만. 셀러 콘솔에서 [다시 수집] 권장':'수집 완료 · 셀러 콘솔 ‘수집한 상품’에서 확인',true);"
        # v72 STEP1/v72b STEP2: 토큰 무효 + 세션 없음 → 로그인/토큰 재발급 안내 + [재발급 열기] 링크(30초 복구).
        "else if(d&&d.login_required){K('로그인 후 연결 키를 재발급해 주세요',false);try{var lt=document.getElementById('kgpbmx');if(lt){var a=document.createElement('a');a.href=S+(d.reissue_url||d.login_url||'/seller/bookmarklet');a.rel='noopener';a.textContent=' [연결 키 재발급 열기]';a.style.cssText='color:#fff;text-decoration:underline;font-weight:700';lt.appendChild(a);}}catch(e){}}"
        "else if(_H)K('로그인 확인이 필요할 수 있어요 (HTTP '+_S+')',false);"
        "else K('수집 실패 (HTTP '+_S+'): '+((d&&d.error)||'잠시 후 다시'),false);})"
        ".catch(function(){K('이 사이트는 보안 설정으로 직접 수집이 막혀요. 고가수집기를 쓰세요.',false);});}"
        # ── 로더(v81 STEP1): run.js 캐시 즉시 eval(다음 클릭 즉시) → 없으면 script 주입(6s 여유) → 실패/타임아웃=
        #   간이(코어) 폴백. 코어 폴백은 침묵 금지(토스트 '간이 수집') + data.mode='core'(서버 '간이' 배지). ──
        "var done=false;function go(data,isCore){if(done)return;done=true;if(isCore){try{data=data||core()}catch(e){data=core()}try{data.mode='core'}catch(e){}K('간이 수집(제목·이미지만) — 네트워크 지연으로 확장 수집기 미로드',false);}send(data);}"
        "function useRun(rv){try{window.__kgpRun(function(d){try{if(d){d.ext_version=BMV+'+'+rv+'-'+(d.ext_version||'run');K('수집 중… ('+d.ext_version+')',true);}}catch(e){}go(d);});}catch(e){go(core(),true);}}"
        # 백그라운드: run.js 텍스트를 localStorage에 캐시(다음 클릭 즉시용) — best-effort(CSP 차단 시 무시).
        "function cacheRun(){try{fetch(S+'/seller/bookmarklet/run.js?v='+Date.now(),{credentials:'omit'}).then(function(r){return r.text()}).then(function(t){if(t&&t.length>500){try{localStorage.setItem('kgp_runjs',t)}catch(e){}}}).catch(function(){})}catch(e){}}"
        # 1) 캐시된 run.js 즉시 eval → __kgpRun 정의되면 즉시 사용(네트워크 대기 0) + 백그라운드 갱신.
        "var fromCache=false;try{var rc=localStorage.getItem('kgp_runjs');if(rc){(0,eval)(rc);if(typeof window.__kgpRun==='function')fromCache=true;}}catch(e){}"
        "if(fromCache){useRun('cache');cacheRun();}"
        # 2) 캐시 없음 → script 주입(6s 타임아웃) + 로드 성공 시 캐시. 실패/타임아웃 → 간이 폴백.
        "else{try{var sc=document.createElement('script');sc.src=S+'/seller/bookmarklet/run.js?v='+Date.now();"
        "sc.onload=function(){try{if(typeof window.__kgpRun==='function'){cacheRun();useRun('run');}else{go(core(),true);}}catch(e){go(core(),true);}};"
        "sc.onerror=function(){go(core(),true);};"
        "(document.head||document.documentElement).appendChild(sc);"
        "setTimeout(function(){go(core(),true);},6000);"   # v81 STEP1: 2.5s→6s (run.js 로드 여유, '되다안되다' 종결)
        "}catch(e){go(core(),true);}}"
        "}catch(e){try{alert('[고가수집기] 수집기 실행 오류: '+(e&&e.message||e))}catch(_){}}"
        "})();"
    )


_BM_EXTRACTOR_CACHE = None


def _shared_extractor_js() -> str:
    """v62 STEP1: 확장·북마클릿 공유 추출기 소스(extensions/chrome-collector/kgp-extractor.js) 1회 로드.
    경로별 추출기 중복 구현 제거 — 이 단일 파일이 window.kgpExtractProduct를 정의."""
    global _BM_EXTRACTOR_CACHE
    if _BM_EXTRACTOR_CACHE is None:
        p = os.path.join(os.path.dirname(__file__), "..", "..",
                         "extensions", "chrome-collector", "kgp-extractor.js")
        try:
            with open(p, encoding="utf-8") as f:
                _BM_EXTRACTOR_CACHE = f.read()
        except Exception as exc:
            logger.warning("공유 추출기 로드 실패(run.js): %s", exc)
            _BM_EXTRACTOR_CACHE = ""
    return _BM_EXTRACTOR_CACHE


def _bookmarklet_run_js() -> str:
    """/seller/bookmarklet/run.js — 로더가 주입하는 추출기. window.__kgpRun(cb) 정의.

    v62 STEP1(추출기 단일화): 확장 콘텐츠 스크립트와 **동일한 kgp-extractor.js**를 번들해
    window.kgpExtractProduct를 정의하고, 얇은 __kgpRun 래퍼가 그 결과에 html·버전만 얹어 cb에 넘긴다.
    → 북마클릿·확장 추출 품질 편차 소멸(단일 소스). 전송·토큰은 코어가 담당(여기엔 URL·토큰 노출 0).
    """
    core = _shared_extractor_js()
    wrapper = (
        "(function(){window.__kgpRun=function(cb){try{"
        "var r=(typeof window.kgpExtractProduct==='function')?(window.kgpExtractProduct()||{}):{};"
        "try{r.html=(document.documentElement?document.documentElement.outerHTML:'').slice(0,900000);}catch(e){}"
        "r.ext_version='" + _BM_RUN_VER + "';"
        "cb(r);"
        "}catch(e){try{cb(null)}catch(_){}}};})();"
    )
    return core + "\n" + wrapper


def _percent_encode_js(js: str) -> str:
    """v59 STEP1: javascript: 페이로드를 **퍼센트 인코딩** — HTML 특수문자(%, &, <, >, ", ', +)와
    모든 비ASCII(한글 토스트 포함)를 %XX(UTF-8)로. 결과 HREF에 HTML 특수문자 0개 → NETSCAPE 파일
    가져오기의 엔티티 이스케이프·디코드 의존이 소멸(Uncaught SyntaxError: Unexpected token '&' 근절).

    %를 인코딩 대상에 포함(반복문이 문자 단위라 원본 %도 %25로 — 이중 인코딩 아님). 브라우저는 javascript:
    URL 실행 시 퍼센트 디코드하므로, 디코드하면 원본 JS와 **바이트 동일**(계약 테스트로 고정).
    """
    enc = set("%&<>\"'+")
    out = []
    for ch in js:
        if ch in enc or ord(ch) > 127:
            out.extend("%%%02X" % b for b in ch.encode("utf-8"))
        else:
            out.append(ch)
    return "".join(out)


def _bookmarklet_file_href(server: str, token: str, translate: bool) -> str:
    """v59 STEP1: NETSCAPE 파일 HREF용 — 동일 페이로드 소스(_bookmarklet_js)에서 javascript: 본문만
    퍼센트 인코딩. `javascript:` 접두어는 리터럴 유지, 그 뒤 본문은 HTML 특수문자 0개."""
    js = _bookmarklet_js(server, token, translate)
    prefix = "javascript:"
    body = js[len(prefix):] if js.startswith(prefix) else js
    return prefix + _percent_encode_js(body)


_BRIDGE_ICON_DATA_URI = None


def _bridge_icon_data_uri() -> str:
    """북마크 ICON 속성용 브릿지 마크(favicon-32 v182) data:image/png;base64 — 1회 캐시.

    v54 STEP1: 북마크바 아이콘용으로 32px 사용(브리프 지정). v8/v182 마스터에서 파생된 현행 파비콘.
    """
    global _BRIDGE_ICON_DATA_URI
    if _BRIDGE_ICON_DATA_URI is None:
        import base64
        p = os.path.join(os.path.dirname(__file__), "static", "favicon-32.png")
        with open(p, "rb") as f:
            _BRIDGE_ICON_DATA_URI = "data:image/png;base64," + base64.b64encode(f.read()).decode("ascii")
    return _BRIDGE_ICON_DATA_URI


def _netscape_bookmark(href: str, icon_data_uri: str, label: str = "고가수집") -> str:
    """크롬 '북마크 가져오기'가 읽는 NETSCAPE-Bookmark-file-1 HTML. ICON 속성에 브릿지 마크.

    v54 STEP1: 북마클릿을 **PERSONAL_TOOLBAR_FOLDER="true"** 폴더(= 북마크바) 하위에 배치 → 크롬이
    가져오기 시 이 폴더 내용을 **북마크바로 직행 병합**(별도 '가져온 북마크' 폴더로 빠지지 않게). ICON은
    브릿지 마크(v182 favicon-32) — javascript: 북마클릿의 파비콘은 가져오기 파일 ICON 속성만이 유일 기록 경로.

    v56 STEP1: **앵커 텍스트 빈 문자열**(오너 요청 — 북마크바에 파비콘만 표시). ICON(v182 favicon-32)이
    아이콘을 담당. 안내 문구에 '아이콘만 보이는 게 정상' 명시.

    v59 STEP1: HREF는 이미 퍼센트 인코딩(HTML 특수문자 0개)이라 escape는 실질 no-op이지만, 방어적으로
    유지(엔티티 잔존 0 — 디코드 의존 소멸). 계약 테스트가 HREF에 '&' 0개를 고정한다.
    """
    import html as _html
    href_esc = _html.escape(href, quote=True)
    return (
        "<!DOCTYPE NETSCAPE-Bookmark-file-1>\n"
        "<META HTTP-EQUIV=\"Content-Type\" CONTENT=\"text/html; charset=UTF-8\">\n"
        "<TITLE>Bookmarks</TITLE>\n"
        "<H1>Bookmarks</H1>\n"
        "<DL><p>\n"
        "    <DT><H3 PERSONAL_TOOLBAR_FOLDER=\"true\">Bookmarks bar</H3>\n"
        "    <DL><p>\n"
        f"        <DT><A HREF=\"{href_esc}\" ICON=\"{icon_data_uri}\"></A>\n"
        "    </DL><p>\n"
        "</DL><p>\n"
    )


def _bookmarklet_token(user_id: str) -> str:
    """v81 STEP2 토큰 위생 — 안정 토큰 재사용. 세션에 캐시된 raw 토큰이 아직 활성이면 **동일 토큰 재임베드**
    (신규 남발 0, 파일 재다운로드 시 목록 증가 0). 없거나 만료/회수면 새로 1개 발급 + 세션 캐시.
    세션 raw는 사용자 자기 쿠키(다운로드하는 파일과 동일 신뢰) — 저장소엔 해시만(원문 저장 0 유지)."""
    from src.auth import personal_tokens as _pt
    cached = session.get("bm_token_raw")
    ch = session.get("bm_token_hash")
    if cached and ch:
        try:
            if _pt.token_active(user_id, ch):
                return cached   # 재사용(신규 발급 안 함)
        except Exception:
            pass
    result = _pt.generate_token(user_id=user_id, scopes=["collect.write"], expires_days=365)
    raw = result.get("raw_token")
    if raw:
        session["bm_token_raw"] = raw
        session["bm_token_hash"] = result.get("token_hash")
    return raw


@bp.post("/bookmarklet/file")
def bookmarklet_file():
    """'내 북마클릿 파일 받기' — 토큰 발급(Supabase) 후 크롬 가져오기용 북마크 HTML을 내려준다.

    토큰 저장(Supabase 1단계)이 선행 — 저장 실패면 파일도 만들지 않고 정직한 실패(JSON).
    성공 시 Content-Disposition: attachment; filename="고가수집기.html".
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    user_id = _current_user_id()
    translate = (request.form.get("translate") or request.args.get("translate") or "1") != "0"

    try:
        raw = _bookmarklet_token(user_id)   # v81 STEP2: 안정 토큰 재사용(신규 남발 0)
        if not raw:
            raise RuntimeError("토큰이 비어 있습니다.")
    except Exception as exc:
        # 토큰 저장 실패 → 파일 생성 실패(정직). 원인 1줄 로깅.
        logger.warning("북마클릿 파일 토큰 발급 실패: %s", exc)
        return jsonify({"ok": False, "error": "연결 키를 저장하지 못해 파일을 만들지 못했어요. 잠시 후 다시 시도해 주세요."}), 503

    server = request.host_url.rstrip("/")
    # v59 STEP1: 퍼센트 인코딩 HREF(HTML 특수문자 0개) → 가져오기 엔티티 SyntaxError 근절.
    href = _bookmarklet_file_href(server, raw, translate)
    html_body = _netscape_bookmark(href, _bridge_icon_data_uri())
    resp = Response(html_body, mimetype="text/html; charset=utf-8")
    fname = quote_plus("고가수집기.html").replace("+", "%20")
    resp.headers["Content-Disposition"] = (
        "attachment; filename=gogasujipgi.html; filename*=UTF-8''" + fname
    )
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.post("/bookmarklet/code")
def bookmarklet_code():
    """v47 STEP3: '북마클릿 코드 복사' — 토큰 발급(Supabase) 후 javascript: 코드를 텍스트로 반환.

    진단: 크롬 '북마크 가져오기'(파일)는 최신 크롬에서 javascript: HREF를 보안상 드롭하거나 '가져온
    항목' 폴더에 묻히는 등 실기기 실패 사례가 있다. 또 **주소창에 javascript: 를 붙여넣으면 크롬이
    접두어를 지운다**(anti-XSS). 유일하게 안전한 경로 = **북마크 편집 대화상자의 URL 칸에 붙여넣기**.
    → 이 라우트가 코드를 주고, 클라가 클립보드에 복사 → 사용자가 '북마크 추가 → 편집 → URL칸 붙여넣기'.
    토큰 저장 실패면 코드도 안 준다(정직 503, 가짜 성공 0).
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    user_id = _current_user_id()
    translate = (request.form.get("translate") or request.args.get("translate") or "1") != "0"
    try:
        raw = _bookmarklet_token(user_id)   # v81 STEP2: 안정 토큰 재사용(신규 남발 0)
        if not raw:
            raise RuntimeError("토큰이 비어 있습니다.")
    except Exception as exc:
        logger.warning("북마클릿 코드 토큰 발급 실패: %s", exc)
        return jsonify({"ok": False, "error": "연결 키를 저장하지 못해 코드를 만들지 못했어요. 잠시 후 다시 시도해 주세요."}), 503
    server = request.host_url.rstrip("/")
    code = _bookmarklet_js(server, raw, translate)
    return jsonify({"ok": True, "code": code})


#: 화면 없이 다른 화면으로 넘기기만 하는 주소(뷰 안에서 redirect) — 메뉴의 KO 표는 넘겨진 화면의 말을 따른다.
_REDIRECT_ONLY = {"seller_console.manual_collect_alias": "seller_console.collect"}


def _endpoint_of_path(path: str):
    """주소 → 그 화면의 엔드포인트 이름(없거나 다른 데로 넘기는 주소면 넘겨진 곳을 한 번 따라간다)."""
    from urllib.parse import urlsplit
    from flask import current_app
    from werkzeug.routing import RequestRedirect
    adapter = current_app.url_map.bind("localhost")
    for _ in range(2):
        try:
            endpoint = adapter.match(path, method="GET")[0]
            return _REDIRECT_ONLY.get(endpoint, endpoint)
        except RequestRedirect as exc:
            path = urlsplit(exc.new_url).path
        except Exception:
            return None
    return None


@bp.before_request
def _i18n_full_load_for_language_change():
    """영어 모드에서는 본문만 갈아 끼우는 화면 전환을 받지 않는다 — 새 문서로 다시 열게 한다.

    영어 화면에서는 브라우저가 전환을 아예 안 쓴다(`_base.html`). 그런데 한국어로 열어 둔 화면에서 언어 쿠키만 영어로 바뀌면
    (다른 탭) 옛 문서가 영어 본문을 끼워 넣는다 — `<html lang>`도 사전도 안 바뀐 채로. 전환 요청(`X-KGP-Nav`)에 화면 대신
    빈 응답(204, HTML 아님)을 주면 브라우저는 제 폴백대로 그 주소를 통째로 다시 연다. 한국어 모드는 손대지 않는다."""
    if request.method != "GET" or request.headers.get("X-KGP-Nav") != "1":
        return None
    from .i18n import request_lang
    if request_lang(request) != "en":
        return None
    return Response("", status=204, mimetype="text/plain", headers={"Cache-Control": "no-store"})


@bp.get("/i18n/en.js")
def i18n_en_js():
    """브라우저 영어 사전 — `window.KGP_I18N`. 영어로 등록된 화면이 영어 모드일 때만 `<head>`에서 부른다.

    비밀이 없는 화면 문구뿐이라 로그인 없이 준다(공개 화면도 같은 사전을 쓴다. 오너 도구 이름은 싣지 않는다).
    `?v=<배포 커밋>`으로 부르면 1년 캐시, 아니면 5분. 누가 불러도 같은 글이라 쿠키로 가르지 않는다(ETag로 재확인)."""
    import hashlib
    from .i18n import js_dictionary
    body = "window.KGP_I18N=" + json.dumps(js_dictionary(), ensure_ascii=False, separators=(",", ":")) + ";\n"
    resp = Response(body, mimetype="application/javascript; charset=utf-8")
    resp.headers["Cache-Control"] = ("public, max-age=31536000, immutable" if request.args.get("v")
                                     else "public, max-age=300")
    resp.set_etag(hashlib.sha256(body.encode("utf-8")).hexdigest()[:32])
    session.accessed = False            # 세션과 무관한 응답 — `Vary: Cookie`가 붙으면 쿠키가 바뀔 때마다 다시 받는다
    return resp.make_conditional(request)


@bp.get("/bookmarklet/run.js")
def bookmarklet_run_js():
    """v56 STEP1: 북마클릿 로더가 주입하는 확장 추출기(토큰 없음·인증 불요·CORS 허용).

    window.__kgpRun(cb) 정의. 추출 개선을 이 파일 재배포만으로 반영(재설치 불요). 토큰·전송은 코어가 담당.
    """
    resp = Response(_bookmarklet_run_js(), mimetype="application/javascript; charset=utf-8")
    resp.headers["Access-Control-Allow-Origin"] = "*"        # 임의 쇼핑몰에서 script로 로드
    resp.headers["Cache-Control"] = "public, max-age=300"    # 5분(개선 배포 빠른 반영)
    return resp


@bp.get("/bookmarklet/testpage")
def bookmarklet_testpage():
    """v56 STEP1: 북마클릿 설치 자가 테스트용 데모 상품 페이지(ld+json + 갤러리).

    새 탭으로 열고 여기서 북마클릿을 누르면 → 토스트가 뜨는지 감시해 **초록 판정**을 표시(침묵 사망 판별).
    """
    return render_template("bookmarklet_testpage.html")


def _chrome_extension_dir() -> str:
    return os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "extensions", "chrome-collector"))


def _chrome_extension_version() -> str:
    """확장 최신 버전 — **zip을 만드는 그 코드**에 묻는다(F26).

    예전엔 여기서 manifest를 따로 읽었다. 값은 같았지만 **읽는 코드가 두 벌**이었다 —
    두 벌이면 언젠가 갈리고, 갈리면 배너가 「낮아요」를 영원히 띄우거나(콘솔이 더 높게 읽음)
    갱신이 있는데도 조용하다(콘솔이 더 낮게 읽음). 사람은 그 이유를 알 길이 없다.
    """
    try:
        from pathlib import Path as _P
        from src.build_extension import read_version
        return read_version(_P(_chrome_extension_dir()))
    except Exception:
        return ""


_FAV_CACHE: Dict[str, bytes] = {}
_FAV_CACHE_MAX = 300
_FAV_DOMAIN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")
_FAV_FALLBACK: Dict[str, bytes] = {}


def _fav_fallback_svg() -> bytes:
    """아이콘이 **없는** 소싱처에 대신 주는 그림(가게 모양 선 그림). 화면이 404를 내지 않는다.
    선 색은 여기 적어 두지 않고 app.css 의 글씨 보조색(--text-muted)을 읽어 쓴다 — 토큰이 바뀌면 같이 바뀐다.
    <img>로 열리는 그림은 화면의 CSS 변수를 못 읽어서, 값을 그림 안에 넣어 준다. 못 읽으면 currentColor."""
    svg = _FAV_FALLBACK.get("svg")
    if svg is None:
        color = "currentColor"
        try:
            from pathlib import Path as _P
            css = (_P(__file__).resolve().parents[1] / "static" / "app.css").read_text(encoding="utf-8")
            m = re.search(r"--text-muted:\s*(#[0-9A-Fa-f]{3,8})\s*;", css)
            if m:
                color = m.group(1)
        except Exception as exc:                                 # noqa: BLE001 — 색 하나라 화면을 막지 않는다
            logger.debug("[아이콘] 보조색 못 읽음: %s", exc)
        svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32" fill="none" stroke="%s" stroke-width="2" '
               'stroke-linecap="round" stroke-linejoin="round"><path d="M6 14v12h20V14"/><path d="M4 8h24l-2 6H6z"/>'
               '<path d="M13 26v-7h6v7"/></svg>' % color).encode("utf-8")
        _FAV_FALLBACK["svg"] = svg
    return svg


# 같은 가게인데 그 주소로는 아이콘이 없는 곳 — 아이콘만 다른 주소에서 찾는다(칩이 여는 주소는 그대로).
_FAV_LOOKUP_ALIAS = {"qoo10.com": "qoo10.jp"}


@bp.get("/fav/<domain>.png")
def site_favicon(domain):
    """순찰 95(오너 2026-10-25): 소싱처 칩 아이콘 — 브라우저가 구글(google.com/s2)에 직접 가지 않게 **우리 서버가 받아 전달**.
    중국에서는 구글 출처가 막혀 칩 아이콘이 빈칸이었다. 도메인 모양만 받고, 받은 그림은 프로세스 안에 둔다(최대 300개).
    도메인 모양이 아니면 404. 그 가게에 아이콘이 **없다**는 답이면 우리 쪽 기본 그림(가게 모양)을 준다 — 화면에 404 요청이 남지 않는다.
    「아이콘 없음」 답은 기억해 두고(매번 다시 묻지 않는다), 연결 실패는 기억하지 않는다(다음에 다시 받아 본다).
    연결 실패(구글에 못 닿음)는 그림 없이 204 — 칩은 예전처럼 이름만 보인다. 열한 칩이 모두 같은 가게 그림이 되면 아이콘이 아무것도 알려 주지 않는다."""
    dom = str(domain or "").strip().lower()
    if not _FAV_DOMAIN_RE.match(dom):
        abort(404)
    body = _FAV_CACHE.get(dom)
    if body is None:
        try:
            import requests
            r = requests.get("https://www.google.com/s2/favicons",
                             params={"domain": _FAV_LOOKUP_ALIAS.get(dom, dom), "sz": 32}, timeout=4)
        except Exception as exc:                                 # noqa: BLE001 — 아이콘 하나라 화면을 막지 않는다
            logger.debug("[아이콘] %s 못 받음: %s", dom, exc)
            return Response(status=204, headers={"Cache-Control": "no-store"})
        ok = r.status_code == 200 and r.content and len(r.content) <= 64 * 1024
        body = r.content if ok else b""
        if ok or r.status_code == 404:                           # 빈 값 = 「아이콘 없음」(404)으로 기억. 그 밖의 실패는 다음에 다시 받는다
            if len(_FAV_CACHE) >= _FAV_CACHE_MAX:
                _FAV_CACHE.clear()
            _FAV_CACHE[dom] = body
    if not body:
        return Response(_fav_fallback_svg(), mimetype="image/svg+xml", headers={"Cache-Control": "public, max-age=86400"})
    return Response(body, mimetype="image/png", headers={"Cache-Control": "public, max-age=604800"})


@bp.get("/extension")
def extension_install():
    """크롬 확장 설치 가이드 + 다운로드 (Phase 226)."""
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.url))
    return render_template("extension_install.html", page="collect", version=_chrome_extension_version())


@bp.get("/extension/download")
def extension_download():
    """크롬 확장(고가네 수집)을 ZIP으로 즉석 패키징해 내려준다 — 설치용."""
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.url))
    ext_dir = _chrome_extension_dir()
    if not os.path.isdir(ext_dir):
        abort(404)
    # v83.1 STEP2: 패키징은 src/build_extension.py 단일 소스 — 파일 목록 drift 봉인 + ZIP에 빌드 각인
    #   (build-info.json: commit·built_at)을 넣어 진단 파일이 '어느 빌드인지'를 커밋 단위로 말하게 한다.
    #   파일명은 기존과 동일(gogasujipgi-v{version}.zip).
    from src.build_extension import build_zip_bytes

    data, fname, _info = build_zip_bytes(repo_root=os.path.dirname(os.path.dirname(ext_dir)))
    return Response(
        data,
        mimetype="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


# ---------------------------------------------------------------------------
# Phase 135: Discovery 봇
# ---------------------------------------------------------------------------

def _get_discovery_scout():
    owner = _own_store_owner()
    if owner:
        from . import own_discovery
        return own_discovery.OwnDiscoveryScout(owner)
    from src.discovery.scout import DiscoveryScout
    return DiscoveryScout()


@bp.get("/discovery")
def discovery():
    """소싱처 발굴 후보 목록 (Phase 135)."""
    if not _check_auth():
        return redirect(url_for("seller_console.index"))

    status = request.args.get("status", "pending")
    if status not in ("pending", "approved", "rejected"):
        status = ""                                              # 「전체」 — 예전엔 빈 값이 pending으로 떨어져 전체 탭이 대기 중만 보였다
    counts = {"pending": 0, "approved": 0, "rejected": 0}
    from .scan_guard import remaining
    scout = None
    ready, failed, rows = False, False, []
    try:
        scout = _get_discovery_scout()
        rows = scout.get_candidates(status=None)
        ready, failed = bool(scout.storage_ready), bool(scout.load_failed)
    except Exception as exc:
        logger.warning("Discovery 후보 조회 실패: %s", exc)
        failed = True
    for r in rows:
        r["status"] = r.get("status") if r.get("status") in counts else "pending"
        counts[r["status"]] += 1

    return render_template(
        "discovery.html", scan_wait=remaining(scout),
        page="discovery",
        candidates=[r for r in rows if not status or r["status"] == status],
        status_filter=status, counts=counts, total=len(rows),
        storage_ready=ready, load_failed=failed,
    )


def _scan_result(scanner, **fields):
    from .scan_guard import remaining
    seconds = remaining(scanner)
    if seconds:
        fields["retry_after"] = seconds
    return jsonify(fields)


def _scan_cooldown_response(exc):
    return jsonify(ok=False, error=str(exc), retry_after=exc.seconds), 429, {"Retry-After": str(exc.seconds)}


@bp.post("/discovery/run")
def discovery_run():
    """「지금 찾아보기」 — 로그인한 콘솔에서만(예전엔 아무나 부를 수 있는 /cron/discovery 를 화면이 직접 불렀다)."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요해요."}), 401
    from .scan_guard import ScanCooldown
    own_owner = _own_store_owner()
    scout = None
    try:
        scout = _get_discovery_scout()
        if not scout.storage_ready:
            return _scan_result(scout, ok=False, error="찾은 곳을 저장할 시트가 연결되지 않았어요. 연결한 뒤 다시 눌러 주세요."), 409
        found = scout.run_once()
        if getattr(scout, "search_failed", False):
            return _scan_result(scout, ok=False, error="검색 사이트가 응답하지 않아 찾지 못했어요. 잠시 뒤 다시 눌러 주세요."), 502
        if not found and getattr(scout, "limit_reached", False):
            return _scan_result(scout, ok=False, error="후보 목록이 가득 차 새로 저장하지 못했어요. 확인할 곳을 승인하거나 거부해 정리한 뒤 다시 눌러 주세요."), 409
        return _scan_result(scout, ok=True, discovered=len(found))
    except ScanCooldown as exc:
        return _scan_cooldown_response(exc)
    except Exception as exc:
        logger.warning("소싱처 발굴 실행 실패: %s", exc)
        if own_owner:
            return _scan_result(scout, ok=False, error="발굴 목록 저장소에 연결하지 못했어요. 잠시 뒤 다시 시도해 주세요."), 503
        return _scan_result(scout, ok=False, error="찾는 중 오류가 났어요. 잠시 뒤 다시 눌러 주세요."), 500


@bp.post("/discovery/approve")
def discovery_approve():
    """Discovery 후보 도메인 승인 (Phase 135).

    Request body: {"domain": "example.com"}
    Response: {"ok": true}
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요해요."}), 401
    data = request.get_json(force=True, silent=True) or {}
    domain = (data.get("domain") or "").strip().lower()
    if not domain:
        return jsonify({"ok": False, "error": "어느 소싱처인지 알 수 없어요."}), 400

    own_owner = _own_store_owner()
    try:
        ok = _get_discovery_scout().approve(domain)
        return jsonify({"ok": True}) if ok else (jsonify({"ok": False, "error": "승인을 저장하지 못했어요. 새로고침한 뒤 다시 눌러 주세요."}), 409)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        logger.warning("Discovery 승인 실패: %s", exc)
        if own_owner:
            return jsonify({"ok": False, "error": "발굴 목록 저장소에 연결하지 못했어요. 잠시 뒤 다시 시도해 주세요."}), 503
        return jsonify({"ok": False, "error": "승인 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500


@bp.post("/discovery/reject")
def discovery_reject():
    """Discovery 후보 도메인 거부 (Phase 135).

    Request body: {"domain": "example.com"}
    Response: {"ok": true}
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요해요."}), 401
    data = request.get_json(force=True, silent=True) or {}
    domain = (data.get("domain") or "").strip().lower()
    if not domain:
        return jsonify({"ok": False, "error": "어느 소싱처인지 알 수 없어요."}), 400

    own_owner = _own_store_owner()
    try:
        ok = _get_discovery_scout().reject(domain)
        return jsonify({"ok": True}) if ok else (jsonify({"ok": False, "error": "거부를 저장하지 못했어요. 새로고침한 뒤 다시 눌러 주세요."}), 409)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        logger.warning("Discovery 거부 실패: %s", exc)
        if own_owner:
            return jsonify({"ok": False, "error": "발굴 목록 저장소에 연결하지 못했어요. 잠시 뒤 다시 시도해 주세요."}), 503
        return jsonify({"ok": False, "error": "거부 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500


@bp.get("/discovery/keywords")
def discovery_keywords():
    """Discovery 키워드 관리 페이지 (Phase 135)."""
    if not _check_auth():
        return redirect(url_for("seller_console.index"))

    own_owner = _own_store_owner()
    load_failed = False
    try:
        scout = _get_discovery_scout()
        if own_owner:
            own = scout.own_keywords()
        else:
            from src.discovery.scout import _get_keywords_from_sheets
            own = _get_keywords_from_sheets()
        keywords = own or scout.get_keywords()
    except Exception as exc:
        logger.warning("키워드 목록 조회 실패: %s", exc)
        keywords, own, load_failed = [], [], bool(own_owner)

    return render_template(
        "discovery_keywords.html",
        page="discovery",
        keywords=keywords, is_default=(not own and not load_failed),
        load_failed=load_failed,
    )


@bp.post("/discovery/keywords/add")
def discovery_keywords_add():
    """키워드 추가 (Phase 135).

    Request body: {"keyword": "yoga wear brand"}
    Response: {"ok": true}
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요해요."}), 401
    data = request.get_json(force=True, silent=True) or {}
    keyword = (data.get("keyword") or "").strip()
    if not keyword:
        return jsonify({"ok": False, "error": "키워드를 적어 주세요."}), 400

    own_owner = _own_store_owner()
    from . import own_discovery
    try:
        ok = _get_discovery_scout().add_keyword(keyword)
        return jsonify({"ok": True}) if ok else (jsonify({"ok": False, "error": "키워드를 저장하지 못했어요. 저장할 시트 연결을 확인해 주세요."}), 409)
    except (own_discovery.LimitReached, ValueError) as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        logger.warning("키워드 추가 실패: %s", exc)
        if own_owner:
            return jsonify({"ok": False, "error": "발굴 목록 저장소에 연결하지 못했어요. 잠시 뒤 다시 시도해 주세요."}), 503
        return jsonify({"ok": False, "error": "키워드 추가 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500


@bp.post("/discovery/keywords/remove")
def discovery_keywords_remove():
    """키워드 삭제 (Phase 135).

    Request body: {"keyword": "yoga wear brand"}
    Response: {"ok": true}
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요해요."}), 401
    data = request.get_json(force=True, silent=True) or {}
    keyword = (data.get("keyword") or "").strip()
    if not keyword:
        return jsonify({"ok": False, "error": "어느 키워드인지 알 수 없어요."}), 400

    own_owner = _own_store_owner()
    try:
        ok = _get_discovery_scout().remove_keyword(keyword)
        return jsonify({"ok": True}) if ok else (jsonify({"ok": False, "error": "키워드를 지우지 못했어요. 기본 키워드는 지울 수 없어요."}), 409)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        logger.warning("키워드 삭제 실패: %s", exc)
        if own_owner:
            return jsonify({"ok": False, "error": "발굴 목록 저장소에 연결하지 못했어요. 잠시 뒤 다시 시도해 주세요."}), 503
        return jsonify({"ok": False, "error": "키워드 삭제 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500


# ---------------------------------------------------------------------------
# Phase 135.2: /seller/collect/history + /seller/collect/preview/<id>
# ---------------------------------------------------------------------------

def _discard_state(item, extra) -> dict:
    """Y12-D 드로어 「버리기」·「되살리기」 — `{discarded, at, can_discard}`. 버릴 수 있는 건 수집 실패·수집기 안 돎 상품."""
    try:
        from .attention import collect_fail, kst, refetch_stale, summarize
        ex = extra if isinstance(extra, dict) else {}
        d = ex.get("discarded") if isinstance(ex.get("discarded"), dict) else None
        if d:
            return {"discarded": True, "at": kst(d.get("at")), "can_discard": False}
        cf = collect_fail(ex, str(item.get("title") or ""))
        stale = bool(cf and cf["phase"] == "waiting" and refetch_stale(summarize(ex, str(item.get("title") or ""),
                                                                             str(item.get("collected_at") or ""))))
        return {"discarded": False, "at": "", "can_discard": bool(cf and (cf["phase"] == "exhausted" or stale))}
    except Exception as exc:                                     # noqa: BLE001
        logger.warning("[드로어] 버리기 상태 실패: %s", exc)
        return {"discarded": False, "at": "", "can_discard": False}


def _erase_photos_view(extra) -> list:
    """Y12-B — 드로어 「지우기 제안」 줄: 남은 제안(사진별 「사진 편집」·「넘김」) + 넘긴 제안(접힘). 썸네일 = 나가는 사진(없으면 수집 원본)."""
    try:
        from .attention import erase_photos
        from src.services.image_translate_store import originals_of
        out = []
        for p in erase_photos(extra if isinstance(extra, dict) else {}):
            if p["state"] == "erased":
                continue
            src = originals_of(extra, p["kind"])
            p["thumb"] = p["url"] or (src[p["idx"]] if 0 <= p["idx"] < len(src) else "")
            out.append(p)
        return out
    except Exception as exc:                                     # noqa: BLE001 — 제안 줄 실패가 드로어를 막지 않는다
        logger.warning("[드로어] 지우기 제안 줄 실패: %s", exc)
        return []


def _row_flags(item: dict, extra: Optional[dict] = None) -> list:
    """Y12-A — 목록 줄에서 뺀 표시(수집 상태·번역·간이·식별자·비상품·이미지 부족·보강·등록 보류)를 드로어 맨 위 한 줄로.
    드로어는 `item`에서 extra_json을 떼어 넘기므로 파싱해 둔 `extra`를 따로 받는다(없으면 빈 extra로 「수집 실패」가 된다)."""
    try:
        it = dict(item)
        if extra is not None:
            it["extra_json"] = json.dumps(extra, ensure_ascii=False)
        _shape_collect_items([it], "ko")
    except Exception as exc:                                     # noqa: BLE001
        logger.warning("[드로어] 표시 줄 계산 실패: %s", exc)
        return []
    out = []
    eb = it.get("enrich_badge") if isinstance(it.get("enrich_badge"), dict) else None
    cs = it.get("collect_status") or {}
    if eb:
        # C-F14·F20: 부분 초안엔 완전 수집 잣대를 대지 않는다 — 「보강 대기」·「막힘 · 서버 사유」·「보강 완료」(배지 규칙 한 곳)
        out.append("보강 완료" if eb.get("kind") == "done" else str(eb.get("label") or ""))
    elif isinstance(cs, dict) and cs.get("status") == "부분":
        out.append("부분 수집 · " + "·".join(cs.get("missing_short") or cs.get("missing") or []))
    elif isinstance(cs, dict) and cs.get("status") == "실패":
        out.append("수집 실패")
    if it.get("translate_error"):
        out.append("번역 실패")
    elif it.get("translate_requested") is False:                 # W6 세 상태: 실패 · 원문(번역 안 함) · (번역됨 = 표시 없음)
        out.append("원문(번역 안 함)")
    if it.get("is_core"):
        mode = str(it.get("collect_mode") or "")
        out.append("간이 수집 · " + ("공유 글 — 제목·링크만" if mode == "share" else
                                    "목록 타일 — 제목·이미지만" if mode == "simple" else "제목·이미지만"))
    if not it.get("vendor_sku"):                                 # F39: 무엇을 기대했는지도 같이
        exp = str(it.get("vendor_sku_expected") or "")
        out.append("식별자 없음" + (f" · {exp}" if exp else ""))
    if (it.get("hygiene") or {}).get("is_candidate"):
        out.append("비상품 의심")
    if it.get("image_short"):
        out.append("이미지 부족 · " + str(it["image_short"]))
    if not eb and it.get("enrich_status") == "pending":
        out.append("보강 중")
    elif not eb and it.get("enrich_status") == "done":
        out.append("보강 완료")
    sb = it.get("sourcing_badge") if isinstance(it.get("sourcing_badge"), dict) else None
    if sb and sb.get("label"):                                   # F24 소싱 원칙 판정(봇이 담을 때 잰 값)
        out.append("소싱 판정 · " + str(sb["label"]))
    if it.get("risk_skip"):
        out.append("등록 보류 · " + str(it["risk_skip"]))
    try:                                                         # Y12-B: 자동 재수집 예정이면 그 사실도(오너가 누를 일 없음)
        from .attention import collect_fail, refetch_days, summarize
        _ex = extra if isinstance(extra, dict) else {}
        cf = collect_fail(_ex, str(item.get("title") or ""))
        if cf and cf["phase"] == "waiting":                      # Y12-D: 「n일째」(마지막으로 움직인 날부터)
            n = refetch_days(summarize(_ex, str(item.get("title") or ""), str(item.get("collected_at") or "")))
            if _plain_seller_view():
                # 12-30 감독(사용성 42): 「보강 대기 · 재수집 대기 · … · 시도 0/3 · 2일째」는 내부 말이다 — 판매자에겐 한 문장.
                #   시도 횟수·일수는 관리자에게만 보인다.
                out[:] = [f for f in out if not f.startswith("보강 대기")]
                out.append("아직 다 가져오지 못했어요. " + ("하루 한도가 풀리면 자동으로 이어서 가져와요" if "한도" in cf["why"]
                                                    else "PC 고가수집기를 켜 두면 이어서 가져와요"))
            else:
                out.append(cf["text"] + " · " + cf["why"] + (f" · {n}일째" if n else ""))
    except Exception as exc:                                     # noqa: BLE001
        logger.debug("[드로어] 재수집 대기 판정 실패: %s", exc)
    return out


def _cdn_thumb(url: str, px: int = 128) -> str:
    """우리 Cloudinary 저장본이면 목록용 작은 판(c_fill·자동 포맷·자동 화질) 주소 — 아니면 그대로."""
    u = str(url or "").strip()
    if "res.cloudinary.com/" in u and "/image/upload/" in u and "/image/upload/c_" not in u:
        return u.replace("/image/upload/", f"/image/upload/c_fill,w_{px},h_{px},q_auto,f_auto/", 1)
    return u


def thumb_candidates(image_url, ex) -> tuple:
    """목록·폰 카드 썸네일 `(대표, [대신 띄울 것…])` — 오너 11-23 「목록 썸네일 빈 상자」.

    순서: ① 우리 저장본(Cloudinary, 작은 판) ② 수집 대표(원본 CDN) ③ 갤러리 첫 장. 원본 CDN(알리·라쿠텐 등)은
    핫링크·지역 차단으로 빈 그림(오류 없이 1×1)을 줄 때가 있어, 받을 수 있는 우리 사본을 먼저 쓴다. 없는 장은 지어내지 않는다.
    """
    ex = ex if isinstance(ex, dict) else {}
    stored = [str(u).strip() for u in (ex.get("images_stored") if isinstance(ex.get("images_stored"), list) else []) if str(u or "").strip()]
    imgs = [str(u).strip() for u in (ex.get("images") if isinstance(ex.get("images"), list) else []) if str(u or "").strip()]
    rep_orig = str(image_url or "").strip() if " " not in str(image_url or "") else ""
    if not rep_orig and imgs:
        rep_orig = imgs[0]
    gallery_alt = next((u for u in imgs if u != rep_orig and " " not in u), "")   # Y12-D: 갤러리 대신 장은 1장(목록 다이어트)
    if stored:
        rep = _cdn_thumb(stored[0])
        alts = [u for u in (rep_orig, gallery_alt) if u and u != rep]
    else:
        rep, alts = rep_orig, ([gallery_alt] if gallery_alt else [])
    return (rep, alts) if rep else ("", [])


def _shape_collect_items(items, current_lang):
    """수집이력 행 파셜(collect_history_rows.html)이 기대하는 필드로 item dict를 in-place 가공.
    목록 렌더(collect_history)와 실시간 증분(collect_history_since)이 동일 모양을 쓰게 단일소스.
    """
    try:
        _shared_slots = _shared_markets()                        # 고·우·셰·코 자리는 공유 사용자만(12-04 저녁 1a)
    except Exception:                                            # noqa: BLE001
        _shared_slots = False
    for it in items:
        try:
            ex = json.loads(it.get("extra_json") or "{}")
        except Exception:
            ex = {}
        rep, _alts = thumb_candidates(it.get("image_url"), ex)   # 오너 11-23: 저장본 → 원본 대표 → 갤러리 첫 장
        it["thumbs"] = [rep] if rep else []           # 목록=대표 1장
        it["thumb_alts"] = _alts                      # Y12-D: 대표를 못 받으면 대신 띄울 것(최대 2)
        _tko = (str(ex.get("title_ko") or "").strip()) or (str(it.get("title") or "").strip())
        _ten = str(ex.get("title_en") or ex.get("title") or it.get("title") or "").strip()
        _translated = bool(_tko) and bool(_ten) and _tko != _ten
        if current_lang == "en":
            it["title_display"] = _ten or _tko or "(제목 없음)"
            it["title_is_original"] = not bool(_ten)
        else:  # ko
            it["title_display"] = (_tko if _translated else (_ten or _tko)) or "(제목 없음)"
            it["title_is_original"] = not _translated
        # Y12-C(오너 2026-10-18): 목록 제목도 중괄호 규칙(`unbrace_title` — 마켓 상품명과 같은 판단) — 「VRSUK{비즈니스…}」 금지
        from src.collectors.ko_polish import unbrace_title as _ub_title
        it["title_display"] = _ub_title(it["title_display"]).strip() or it["title_display"]
        # v87-W6: 번역 상태(레코드 단위) — 번역함/원문(안 함)/실패 3분. 실패는 사유 + 재시도 유도.
        from src.seller_console.ai.translator import translated_flag as _tflag
        it["translated"] = _tflag(ex)          # R0: papago·azure 번역이 「안 됨」으로 저장된 옛 행도 바르게
        it["translate_error"] = str(ex.get("translate_error") or "").strip()
        # translate_requested가 명시 저장 안 된 옛 레코드는 True로 간주(기본값이 번역함).
        it["translate_requested"] = ex.get("translate_requested", True) is not False
        up = ex.get("uploaded")
        it["uploaded_markets"] = [str(u.get("market_label") or u.get("market"))
                                  for u in up if isinstance(u, dict) and (u.get("market_label") or u.get("market"))] if isinstance(up, list) else []
        # M7: 마켓별 소형 칩(등록된 마켓만) — 색은 마지막으로 알려진 상태(uploaded[].review). 목록은 마켓에 묻지 않는다.
        from .listing_status import chips as _mk_chips, badge_slots as _mk_slots
        it["market_chips"] = _mk_chips(ex)              # Y7-K: 마켓당 칩 하나 + 중복 배지
        it["market_slots"] = _mk_slots(ex, fixed=_shared_slots)   # Y12-C: 고·우·셰·코 고정 자리 — 공유 사용자만(12-04 저녁 1a)
        # 오너 11-25 15:56 ③: 반려 배지 · 반쪽 등록 「쿠팡 남음」
        from .listing_status import rejected as _rej, left_markets as _lm, left_label as _ll
        it["rejected_n"] = len(_rej(ex))
        it["left_label"] = _ll(_lm(ex))
        it["can_refetch"] = _server_refetch_kind(str(it.get("url") or ""))   # 오너 11-27 ①: 줄 ⋯ 「다시 가져오기」
        # Y12-A: 한 줄 = 썸네일 · 상품명 · 뱃지 4 · 마지막 동작(「10-17 14:10 쿠팡 상세 보냄」 KST)
        from .attention import last_action as _last_action, items as _attn_items
        it["last_action"] = _last_action(ex, it.get("collected_at") or "")
        it["attn"] = _attn_items(ex, it.get("title") or "")
        # U2: 마지막으로 물어본 쿠팡 검토 상태(승인·검토중·반려) — 목록 배지. 안 물어봤으면 비움(지어내지 않음).
        it["uploaded_review"] = [{"label": str(u.get("market_label") or u.get("market")),
                                  "state": (u.get("review") or {}).get("state") or "",
                                  "text": (u.get("review") or {}).get("label") or ""}
                                 for u in up if isinstance(u, dict) and (u.get("review") or {}).get("state")] if isinstance(up, list) else []
        # F39: **등록에 필요한 식별자가 있나**를 목록에서 말한다. 없으면 등록이 막히는데,
        #   예전엔 업로더가 처음 알려 줬다(너무 늦다 — 카나리 8차 동형).
        #   옛 레코드는 `vendor_sku`가 아예 없으니 **그때 계산해서** 판정한다(스테일 금지).
        _vs = str(ex.get("vendor_sku") or "").strip()
        if not _vs and "vendor_sku" not in ex:
            try:
                from src.collectors.product_key import vendor_sku as _vsku
                _vs = _vsku(it.get("url") or "")
            except Exception:
                _vs = ""
        it["vendor_sku"] = _vs
        if not _vs:
            try:
                from src.collectors.product_key import sku_expectation
                it["vendor_sku_expected"] = (str(ex.get("vendor_sku_expected") or "").strip()
                                             or sku_expectation(it.get("url") or ""))
            except Exception:
                it["vendor_sku_expected"] = ""
        # v87-W11 item②: 저장된 collect_status를 신뢰하지 말고 **조회 시 항상 재계산** — 판정 로직이
        #   개선돼도 옛 레코드의 스테일 값(예: 단일 상품 4/5)을 화면이 그대로 믿던 구조를 봉인.
        try:
            from src.collectors.collect_status import compute_collect_status as _ccs
            cs = _ccs(ex, title_fallback=it.get("title") or "")
        except Exception:
            cs = ex.get("collect_status") if isinstance(ex.get("collect_status"), dict) else None
        it["collect_status"] = cs
        # C-F14: **부분 초안엔 완전 수집 잣대를 대지 않는다.** 실측(오너 2026-09-12): 제목·상품번호·
        #   가격이 다 담긴 초안 셋이 목록에 「실패 · 추출 실패」로 떴다 — 이미지가 없다는 이유로.
        #   초안은 **아직 반쪽인 게 정상**이고, 「실패」는 초안 자체가 없을 때 쓰는 말이다.
        #   배지는 `enrich_badge` 한 곳에서만 만든다(화면마다 다르게 읽던 게 이 사달의 뿌리다).
        try:
            from src.collectors.collect_status import enrich_axes as _eax
            from src.collectors.collect_status import enrich_badge as _ebadge
            it["enrich_badge"] = _ebadge(ex)
            _ax = _eax(ex)
            it["gate_ready"] = _ax["gate_ready"]
        except Exception:
            it["enrich_badge"] = None
        # F49-T 5부: 이미지 완료 기준 미달(갤러리 < 원본 · 상세 0) — 사유와 함께 배지.
        _ic = ex.get("image_check") if isinstance(ex.get("image_check"), dict) else None
        it["image_short"] = (_ic.get("reason") or "이미지 부족") if (_ic and not _ic.get("ok")) else ""
        # Y10: 「등록 안 함」 — 목록 칩 「등록 보류: 사유」
        it["risk_skip"] = str((ex.get("risk_skip") or {}).get("reason") or "") if isinstance(ex.get("risk_skip"), dict) else ""
        # F24: 소싱 판정 뱃지 — 봇이 담을 때 원칙으로 재서 적어 둔 값. 판정이 없으면 뱃지도 없다
        #   (없는 뱃지를 만들지 않는다 — 「판정 없음」이라는 뱃지가 제일 쓸모없다).
        try:
            from src.sourcing.verdict import badge as _sbadge
            it["sourcing_badge"] = _sbadge(ex.get("sourcing_verdict"))
        except Exception:
            it["sourcing_badge"] = None
        # v87-W4: 목록에 리뷰 수·평점 노출(수신·저장 트랙). review_count 우선, 없으면 reviews 길이.
        _rc_raw = str(ex.get("review_count") or "").strip()
        _revs_n = len(ex.get("reviews") or []) if isinstance(ex.get("reviews"), list) else 0
        it["review_count"] = _rc_raw or (str(_revs_n) if _revs_n else "")
        it["rating"] = str(ex.get("rating") or "").strip()
        # v65 STEP4: 보강(2단 수집) 상태 — 완료(enriched)/대기(벌크로 수집됐으나 아직 상세 미보강).
        #   단건(상세페이지 클릭)은 이미 풀데이터라 보강 불필요('' → 배지 없음). 정직: 실제 저장값 기준.
        _enriched = bool(ex.get("enriched"))
        _src = str(it.get("source") or "")
        _pending = (not _enriched) and _src in ("bulk", "bulk_collect") and bool(cs) and cs.get("status") != "성공"
        it["enrich_status"] = "done" if _enriched else ("pending" if _pending else "")
        # v81 STEP1: 북마클릿 간이(코어) 폴백 / v86-F: 목록 타일 간이('simple') — 둘 다 '간이' 뱃지.
        #   판정은 extension_api의 SIMPLE_COLLECT_MODES 한 곳에서만 정의한다(뱃지 조건이 두 벌 되면 또 어긋난다).
        from src.api.extension_api import SIMPLE_COLLECT_MODES
        _mode = str(ex.get("mode") or "").lower()
        it["is_core"] = _mode in SIMPLE_COLLECT_MODES
        it["collect_mode"] = _mode
        # v87-W1: 비상품 정리 후보 판별(점수+사유) — 표기용. 삭제/거부 아님(후보 제시만).
        try:
            from .collect_hygiene import classify_row as _classify_hygiene
            it["hygiene"] = _classify_hygiene(it)
        except Exception:
            it["hygiene"] = {"is_candidate": False, "score": 0, "reasons": []}
    return items


@bp.route("/collect/link-diag", methods=["GET", "POST"])
def collect_link_diag_page():
    """C-F9-3: 「링크 진단」 — 서버가 이 링크를 어디까지 펴는지 **서버 자신이 재서** 보여 준다.

    F7-2(「Render 싱가포르에서 302 체인을 재라」)가 오너 Shell을 기다리며 열려 있었다.
    측정을 사람 손에 맡기면 매번 사람 손이 필요하다 — 앱 안에 재는 자리를 두면 한 번 누르고 끝난다.

    폰에서도 쓰게 **세션 인증**으로 둔다(토큰 경로는 `/api/v1/collect/link-diag`).
    결과는 **저장하지 않는다** — 최종 URL엔 기기 UUID·세션 서명이 실려 온다(실측).
    """
    if not _check_auth():
        return redirect(url_for("seller_console.index"))
    if not _is_admin_user():                                     # 메뉴에서만 가렸었다 — 주소를 직접 쳐도 관리자만
        abort(403)

    asked, result = "", None
    if request.method == "POST":
        raw = (request.form.get("url") or "").strip()
        if raw:
            from src.collectors.share_text import parse_share_text
            asked = parse_share_text(raw).get("url", "") or raw
            from src.collectors.link_diag import diagnose_link, share_diag
            sd = share_diag(asked)
            # 오너 11-25 15:56 ④: 아마존·알리는 타오바오 진단(본문 펴기)이 아니라 **펴기 → 페이지 → 수집기** 세 칸을 잰다
            if sd.get("market") in ("amazon", "aliexpress"):
                return render_template("collect_link_diag.html", asked=asked, result=None, share=sd)
            result = diagnose_link(asked)
    return render_template("collect_link_diag.html", asked=asked, result=result, share=None)


_PHOTO_FIX_CACHE: dict = {}


def _photo_fix_bundle(ids: set) -> dict:
    """오너 11-26 저녁 ①: 목록 맨 위 「사진 고칠 상품 N건」 — 등록 기록 + 쓸 만한 사진 판정만(마켓에 묻지 않는다).
    필요한 extra 칸만 끈다(1쿼리) · 셀러별 2분 캐시(목록을 열 때마다 다시 세지 않는다)."""
    import time as _time
    key = tuple(sorted(str(x) for x in ids if x))
    hit = _PHOTO_FIX_CACHE.get(key)
    if hit and _time.time() - hit[0] < 120:
        return hit[1]
    out = {"n": 0, "ready": 0, "small": 0, "ids": []}
    try:
        from .collect_history_store import list_items as _li
        from src.services import photo_fix as _pf
        rows = _li(days=365, seller_ids=set(ids), extra_keys=_pf.KEYS) or []

        def _exo(it):
            try:
                return json.loads(str(it.get("extra_json") or "{}")) or {}
            except Exception:
                return {}
        out = _pf.bundle(rows, _exo)
    except Exception as exc:                                     # noqa: BLE001 — 묶음은 못 세도 목록은 그린다
        logger.warning("[사진 고칠 상품] 세기 실패: %s", exc)
    _PHOTO_FIX_CACHE[key] = (_time.time(), out)
    return out


@bp.get("/collect/photo-fix-bundle")
def collect_photo_fix_bundle():
    """오너 11-26 저녁 ①: 목록 맨 위 「사진 고칠 상품 N건」 건수(읽기만 · 셀러별 2분 캐시) — 목록 첫 화면 쿼리에 얹지 않으려고 따로."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    b = _photo_fix_bundle(_seller_identities())
    return jsonify({"ok": True, "n": b.get("n", 0), "ready": b.get("ready", 0), "small": b.get("small", 0)})


@bp.get("/collect/history")
def collect_history():
    """수집 이력 페이지 (Phase 135.2)."""
    if not _check_auth():
        return redirect(url_for("seller_console.index"))

    # v45(6): UI 언어 토글 — 목록 제목을 해당 언어만 표시(원문 폴백 시 '원문' 뱃지).
    try:
        from .i18n import request_lang as _req_lang
        _current_lang = _req_lang(request)
    except Exception:
        _current_lang = "ko"

    domain = request.args.get("domain", "").strip()
    source = request.args.get("source", "").strip()
    q = request.args.get("q", "").strip()
    # 검색과 전체 기간은 서비스 시작 전까지 포함한다. 비정상 기간은 기본값으로.
    #   할 일 필터(손댈 것 · 반려 · 남은 마켓)도 기간을 따로 고르지 않았으면 전체 — 한 달 지난 반려가 조용히 빠지지 않게.
    todo = any(request.args.get(k, "").strip() == "1" for k in ("attn", "rej", "left"))
    period = request.args.get("days") or ("all" if todo else "30")
    if q or period == "all":
        period, days = "all", 36500
    else:
        days = request.args.get("days", 30, type=int)
        period = days = days if 0 < days <= 36500 else 30
    status_f = request.args.get("status", "").strip()          # ""=전체 / ok / archived
    group_f = request.args.get("group", "").strip()            # 그룹 id 필터
    hygiene_f = request.args.get("hygiene", "").strip()        # v87-W1: "cleanup"=비상품 정리 후보만
    reg_f = request.args.get("reg", "").strip()                # M7: "none"=미등록만 · "done"=등록됨만
    if reg_f not in ("none", "done"):
        reg_f = ""
    sort = (request.args.get("sort") or "action").strip()        # Y12-A: 기본 = 마지막 동작 최신순
    attn_f = request.args.get("attn", "").strip() == "1"           # Y12-A: 「손댈 것만」
    # Y12-D 5(오너 15:32): 대시보드 「마켓별 현황」 칸 → 그 칸의 상품만(자리 `mk` = coupang:gogane… · 칸 `mst` = sale|wait|rejected)
    from .home_bundles import MARKET_ROWS as _MKR, MY_MARKETS as _MYM
    mk_f = request.args.get("mk", "").strip()
    mk_f = mk_f if mk_f in ({r[0] for r in _MKR} if _shared_markets() else {m for m, _k in _MYM}) else ""
    mst_f = request.args.get("mst", "").strip()
    mst_f = mst_f if (mk_f and mst_f in ("sale", "wait", "rejected")) else ""
    disc_f = request.args.get("discarded", "").strip() == "1"      # Y12-D: 버린 상품만(기본은 숨김 — 드로어에서 되살리기)
    rej_f = request.args.get("rej", "").strip() == "1"             # 오너 11-25 15:56 ③: 쿠팡 등 실제 반려만
    left_f = request.args.get("left", "").strip() == "1"           # 오너 11-25 15:56 ③: 반쪽 등록(남은 마켓)만
    photo_f = request.args.get("photo", "").strip() == "1"         # 오너 11-26 저녁 ①: 사진 고칠 상품만(스스에 흐린 사진으로 올라간 것)
    per_page = request.args.get("per_page", 50, type=int)
    if per_page not in (20, 50, 100):
        per_page = 50
    page = max(1, request.args.get("page", 1, type=int))
    # 속도: 무한스크롤·나이아 점프 공통 창.
    fmt = (request.args.get("fmt") or "").strip()
    offset = max(0, request.args.get("offset", 0, type=int))

    row_ids = None
    if fmt == "rows" and "ids" in request.args:
        row_ids = set(filter(None, request.args["ids"].split(",")))
        if not row_ids or len(row_ids) > 100:
            return "", 400
        offset = 0
        per_page = len(row_ids)
    filtered = any((domain, source, q, status_f, group_f, hygiene_f, reg_f, mk_f, attn_f,
                    disc_f, rej_f, left_f, photo_f, period != 30))
    # 속도: 기본 뷰(최신순·필터 없음)는 목록을 SQL LIMIT/OFFSET로 그 페이지만 가져온다
    #   (전체 스캔 회피 — 상품 많아도 첫 페이지 비용 고정). 필터/타 정렬은 기존 전체 로드 경로.
    _sql_page = (sort in ("newest", "action") and not q and not status_f and not group_f and not domain and not source
                 and not hygiene_f and not reg_f and not mk_f and not rej_f and not left_f and not photo_f)
    _order = "action" if sort == "action" else "created"

    items = []
    summ = {"total": 0, "today": 0, "domains": 0, "by_source": {"extension": 0, "bookmarklet": 0, "manual": 0, "bulk": 0}}
    domains = []
    try:
        from .collect_history_store import list_items, history_overview
        from src.utils.perf import perf_block
        _sid = _seller_id()
        _ids = _seller_identities()
        # v49 STEP2: DB 시간은 pg 레이어(query/tx)가 쿼리별로 계측한다(뷰 레벨 perf_block("db") 제거 —
        #   같은 쿼리를 이중 계상하던 것 해소). 목록은 lean=True(대형 컬럼 제외), 그룹 필터일 때만 full.
        _use_lean = not group_f
        selection = {"exclude_archived": status_f != "archived", "item_ids": row_ids}
        if _sql_page:
            items = list_items(days=days, seller_ids=_ids, limit=per_page, offset=offset, lean=True,
                               order=_order, attn_only=attn_f, discarded=disc_f, **selection)
        else:
            items = list_items(domain=domain, source=source, days=days, seller_ids=_ids, lean=_use_lean,
                               order=_order, attn_only=attn_f, discarded=disc_f, **selection)
        # 속도: 무한스크롤 조각(fmt=rows)은 행만 렌더 → 요약·도메인 조회 생략(1쿼리).
        if fmt != "rows":
            summ, domains = history_overview(days=days, seller_ids=_ids)
        logger.info("[collect-history] seller_id=%s identities=%s total=%s sql_page=%s fmt=%s", _sid, sorted(_ids), summ.get("total"), _sql_page, fmt or "-")
    except Exception as exc:
        logger.warning("수집 이력 조회 실패: %s", exc)
        if fmt == "rows":
            return "", 503

    if _sql_page:
        # SQL이 이미 최신순·해당 페이지만 반환 — 파이썬 필터/정렬/슬라이스 생략.
        total_filtered = int(items[0].get("_total", summ.get("total", len(items)))) if items else 0
        fastscroll = False
        all_rows = items
        has_more = (offset + len(items)) < total_filtered
        total_pages = max(1, (total_filtered + per_page - 1) // per_page)
        page = min(page, total_pages)
    else:
        # 상태 필터(활성/보관)
        if status_f in ("ok", "archived"):
            items = [it for it in items if (it.get("status") or "") == status_f]

        # 그룹 필터 (extra_json.group_id)
        if group_f:
            def _grp(it):
                try:
                    return (json.loads(it.get("extra_json") or "{}") or {}).get("group_id") or ""
                except Exception:
                    return ""
            items = [it for it in items if _grp(it) == group_f]

        # v87-W1: 비상품 정리 후보 필터 — 판별기가 후보로 잡은 '활성' 행만. 이미 보관한 건 정리
        #   완료로 보고 후보에서 제외(보관하면 후보 목록에서 자연히 빠진다). (삭제 아님)
        if hygiene_f == "cleanup":
            try:
                from .collect_hygiene import is_cleanup_candidate as _is_cand
                items = [it for it in items
                         if (it.get("status") or "ok") != "archived" and _is_cand(it)]
            except Exception as _he:
                logger.warning("정리 후보 판별 실패: %s", _he)

        # M7: 등록 여부 필터 — 등록 기록(uploaded[])이 있으면 등록됨(마켓에 묻지 않는다)
        if reg_f:
            from .listing_status import records as _mk_records

            def _registered(it):
                try:
                    return bool(_mk_records(json.loads(it.get("extra_json") or "{}") or {}))
                except Exception:
                    return False
            items = [it for it in items if _registered(it) == (reg_f == "done")]

        if mk_f:
            from .home_bundles import in_market_cell as _in_cell
            items = [it for it in items if _in_cell(it, mk_f, mst_f)]

        # 오너 11-25 15:56 ③: 「반려」 · 「남은 마켓」 — 등록 기록·마지막 상태만 본다(마켓에 묻지 않는다)
        if rej_f or left_f:
            from .listing_status import rejected as _rej, left_markets as _lm

            def _ex_of(it):
                try:
                    return json.loads(it.get("extra_json") or "{}") or {}
                except Exception:
                    return {}
            if rej_f:
                items = [it for it in items if _rej(_ex_of(it))]
            if left_f:
                items = [it for it in items if _lm(_ex_of(it))]
        if photo_f:
            _pfi = set(_photo_fix_bundle(_seller_identities()).get("ids") or [])
            items = [it for it in items if str(it.get("id")) in _pfi]

        # 검색(제목/도메인/URL 부분일치)
        if q:
            ql = q.lower()
            items = [it for it in items
                     if ql in (it.get("title") or "").lower()
                     or ql in (it.get("domain") or "").lower()
                     or ql in (it.get("url") or "").lower()]

        # 정렬
        def _price_num(it):
            try:
                return float(str(it.get("price") or "").replace(",", "").strip())
            except (TypeError, ValueError):
                return -1.0
        if sort == "oldest":
            items.sort(key=lambda r: r.get("collected_at", ""))
        elif sort == "price_high":
            items.sort(key=_price_num, reverse=True)
        elif sort == "price_low":
            items.sort(key=_price_num)
        elif sort == "title":
            items.sort(key=lambda r: (r.get("title") or "").lower())
        elif sort == "action":  # Y12-A 기본: 마지막 동작 최신순
            items.sort(key=lambda r: str(r.get("last_action_at") or "") or r.get("collected_at", ""), reverse=True)
        else:  # newest
            items.sort(key=lambda r: r.get("collected_at", ""), reverse=True)

        # 첫 offset~per_page개만(전체 로드 후 슬라이스). 이름순은 나이아 점프용 all_rows 필요.
        total_filtered = len(items)
        fastscroll = (sort == "title")
        all_rows = items                                  # 정렬된 전체(버킷 인덱스용)
        items = all_rows[offset:offset + per_page]
        has_more = (offset + len(items)) < total_filtered
        total_pages = max(1, (total_filtered + per_page - 1) // per_page)
        page = 1 if fastscroll else min(page, total_pages)

    # 속도 ② 페이로드 다이어트: 행 파셜 필드 가공은 단일소스 헬퍼(_shape_collect_items)로
    #   (목록·실시간 증분 collect_history_since가 동일 모양 공유). 무거운 extra_json은 클라로 안 보냄(HTML만).
    _shape_collect_items(items, _current_lang)

    if fmt == "rows":
        with perf_block("render"):
            return render_template("collect_history_rows.html", items=items)

    from .category_classifier import CATEGORY_OPTIONS
    # 번역 무료 사용량(v3 P1-4) — UI에 '무료 N/한도 남음' 표시
    try:
        from . import translation_usage
        _sid2 = _seller_id()
        #   감독 12-09 아침: 표시용은 기억한 값 — 목록을 열 때마다 시트를 두 번 읽지 않는다(한도를 막는 자리는 원본 그대로).
        translation_free = translation_usage.view(_sid2)
    except Exception:
        translation_free = {"limit": 20, "used": 0, "remaining": 20}
    logger.info("[collect-history] sort=%s total=%s offset=%s rendered=%s", sort, total_filtered, offset, len(items))
    from src.utils.perf import perf_block

    # 이미 인코딩된 주소를 다시 HTML 이스케이프하지 않고 JS에 JSON으로 전달한다.
    args = {k: val for k, val in request.args.items()
            if k in ("q", "domain", "source", "status", "group", "sort", "days", "per_page", "attn",
                     "rej", "left", "photo", "reg", "mk", "mst", "discarded", "hygiene") and val}

    def history_url(**changes):
        return url_for(request.endpoint, **{k: val for k, val in {**args, **changes}.items() if val})

    # 상품 그룹(v3 P1-5)
    try:
        from . import collect_groups
        groups = collect_groups.list_groups_view(_seller_id())      # 감독 12-09 아침: 표시용은 기억한 값(만들기·지우기가 지움)
    except Exception:
        groups = []

    # 이름순이면 나이아 버킷 인덱스(전체 렌더 없이 실데이터 샘플+offset). 이미지=대표(image_url).
    fs_buckets = {}
    if fastscroll:
        fs_buckets = _fs_build_buckets([((r.get("title") or ""), (r.get("image_url") or "")) for r in all_rows])

    from src.price import target_margin_pct
    with perf_block("render"):
      return render_template(
        "collect_history.html",
        bulk_resume_scope=_bulk_resume_scope(),
        default_margin_pct=target_margin_pct(),
        page="collect_history",
        items=items,
        summary=summ,
        domains=domains,
        has_more=has_more,
        fs_buckets=fs_buckets,
        rows_url=history_url(fmt="rows"), switch_url=history_url(sort="title"),
        filter_args=args, filtered=filtered, latest_created=summ.get("latest_created", ""),
        filters={"domain": domain, "source": source, "days": period, "poll_days": days,
                 "q": q, "status": status_f, "group": group_f, "sort": sort, "per_page": per_page,
                 "hygiene": hygiene_f, "reg": reg_f, "attn": attn_f, "discarded": disc_f, "mk": mk_f, "mst": mst_f,
                 "rej": rej_f, "left": left_f, "photo": photo_f},
        # 목록 첫 화면 쿼리 예산(≤3)을 지킨다 — 묶음 건수는 화면이 따로 묻는다(`/collect/photo-fix-bundle`). 묶음만 보기일 때만 서버가 센다.
        photo_fix=(_photo_fix_bundle(_seller_identities()) if photo_f else {"n": 0}),
        mk_label=(" · ".join(x for x in (next((f"{r[1]} {r[2]}" for r in _MKR if r[0] == mk_f), ""),
                                          {"sale": "판매중", "wait": "승인대기", "rejected": "반려"}.get(mst_f, "")) if x)
                  if mk_f else ""),
        hygiene_mode=(hygiene_f == "cleanup"),
        # M7: 「미등록만 · 등록됨만」 — 다른 필터는 그대로 두고 reg만 바꾼 주소(페이지는 1로)
        reg_urls={k: history_url(reg=k) for k in ("", "none", "done")},
        # 켤 때는 보던 기간을 떼고 전체에서 찾는다(켠 뒤에 기간을 고르면 그 기간)
        toggle_urls={k: history_url(**({k: ""} if args.get(k) == "1" else {k: "1", "days": ""})) for k in ("attn", "rej", "left")},
        cleanup_count=(total_filtered if hygiene_f == "cleanup" else None),
        pagination={"page": page, "per_page": per_page, "total": total_filtered,
                    "total_pages": total_pages},
        category_options=CATEGORY_OPTIONS,
        translation_free=translation_free,
        groups=groups,
        fastscroll=fastscroll,
        expected_ext_version=_chrome_extension_version(),   # v72b STEP4: 신선도 배너(설치 버전 대조)
    )


@bp.get("/collect/history/upload-markets")
def collect_history_upload_markets():
    """일괄 등록 창에서만 계정을 조회한다. 목록 첫 화면의 쿼리 예산은 3회다."""
    if not _check_auth():
        return jsonify(ok=False), 401
    from .upload_dispatcher import MARKET_LABELS, SUPPORTED_MARKETS
    from .upload_dispatcher import smartstore_approved as _ss_ok
    upload_markets = [
        {"code": m, "label": MARKET_LABELS.get(m, m), "pending": m == "smartstore" and not _ss_ok()}
        for m in SUPPORTED_MARKETS
    ]
    # 편집기와 같은 판매자별 계정·가족 묶음 규칙을 사용한다.
    from . import market_credentials as mc
    try:
        connected = mc.connected_markets(_seller_id(), SUPPORTED_MARKETS)
    except Exception as exc:
        logger.warning("일괄 등록 마켓 확인 실패: %s", type(exc).__name__)
        return jsonify(ok=False), 503
    for market in upload_markets:
        market["connected"] = bool(connected.get(market["code"]))
    upload_markets, _ = _market_rows(upload_markets)
    for market in upload_markets:
        if market.get("pending") or not market.get("connected"):
            market["pending"] = True
            market["pending_note"] = ("승인 상태를 확인해 주세요" if market.get("connected")
                                      else "마켓 연결을 확인해 주세요")
    return jsonify(ok=True, html=render_template("collect_upload_markets.html", upload_markets=upload_markets))


@bp.get("/collect-history")
def collect_history_alias():
    """수집 이력 별칭 경로 (Phase 145)."""
    return redirect(url_for("seller_console.collect_history"))


@bp.get("/collect/history/count")
def collect_history_count():
    """수집 이력 총건수(경량 폴링용) — v41 STEP 1-0b.

    수집이력 화면이 열려 있으면 이 값을 폴링/탭포커스로 재조회해, 서버에 실제로
    영속 저장된 건수가 늘었을 때만 자동 새로고침을 트리거한다(가짜 실시간 금지).
    정직 데이터: 실제 저장 스코프(user_id+email 관용집합)로 재읽기한 값만 반환.
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "auth"}), 401
    try:
        days = int(request.args.get("days", "30"))
    except (TypeError, ValueError):
        days = 30
    total = 0
    try:
        from .collect_history_store import summary
        summ = summary(days=days, seller_ids=_seller_identities())
        total = int(summ.get("total") or 0)
    except Exception as exc:
        logger.warning("[collect-history-count] 조회 실패: %s", exc)
        return jsonify({"ok": False, "error": "server"}), 200
    return jsonify({"ok": True, "total": total})


@bp.get("/collect/field-loss")
def collect_field_loss():
    """v63 STEP2: 필드 손실 지도 + 어댑터 품질 게이트(diagnostics).

    수집한 상품의 저장 collect_status를 도메인(테무·아마존·요시다…)별로 집계해
    [필드×tier×결과] 매트릭스와 충족률을 반환한다. 디폴트 마켓 충족률 90% 미만이면
    해당 어댑터를 '미완'으로 표기(가짜 '완료' 서술 금지). 본인 스코프만.
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "auth"}), 401
    try:
        days = int(request.args.get("days", "90"))
    except (TypeError, ValueError):
        days = 90
    try:
        from .collect_history_store import list_items
        from src.collectors.field_loss_matrix import build_field_loss_matrix, adapter_quality_gate
        items = list_items(days=days, seller_ids=_seller_identities(), limit=None)
        matrix = build_field_loss_matrix(items)
        gate = adapter_quality_gate(items)
    except Exception as exc:
        logger.warning("[collect-field-loss] 집계 실패: %s", exc)
        return jsonify({"ok": False, "error": "server"}), 200
    return jsonify({"ok": True, "matrix": matrix, "adapter_gate": gate})


@bp.get("/collect/history/since")
def collect_history_since():
    """v57 STEP2: 수집 → 목록 실시간 증분 반영(전체 리렌더 금지).

    `after` ISO 커서 이후에 **실제 영속 저장된** 새 상품만 서버에서 행 파셜로 렌더해 반환한다.
    클라이언트(수집이력·카탈로그 화면)는 15초 폴링/탭복귀 시 이 endpoint를 호출해, 새 행을
    목록 맨 위에 끼워넣고 '새 상품 N건 수집됨' 토스트만 띄운다(기존 행 재렌더 0).

    정직 데이터: 저장 스코프(user_id+email 관용집합) 재읽기 + collected_at > after 필터.
    가짜 실시간 금지 — 서버 커밋된 값만. server_max(=최신 collected_at)를 다음 커서로 돌려준다.
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "auth"}), 401
    after = (request.args.get("after") or "").strip()
    try:
        days = int(request.args.get("days", "30"))
    except (TypeError, ValueError):
        days = 30
    try:
        from .i18n import request_lang as _req_lang
        _current_lang = _req_lang(request)
    except Exception:
        _current_lang = "ko"
    try:
        from .collect_history_store import list_items, latest_created
        # 오너 긴급 2026-11-12(Supabase 전송량 402): 폴링마다 최신 60행을 extra_json(평균 15KB)째 끌던 것이 전송량 1위였다 →
        #   먼저 최신 수집 시각 한 칸만 묻고, 커서 뒤에 새 것이 있을 때만 그 행들을 목록용 축약 칸(lean)으로 읽는다.
        server_max = latest_created(days=days, seller_ids=_seller_identities())
        recent = []
        if after and server_max and server_max > after:
            recent = list_items(days=days, seller_ids=_seller_identities(), limit=20, offset=0, lean=True,
                                created_after=after, discarded=False, exclude_archived=True)
    except Exception as exc:
        logger.warning("[collect-history-since] 조회 실패: %s", exc)
        return jsonify({"ok": False, "error": "server"}), 200
    recent.sort(key=lambda r: r.get("collected_at", ""), reverse=True)
    if not after:
        # 커서 미지정(첫 호출) — 기준선만 알려주고 신규 0(초기 화면과 중복 삽입 방지).
        return jsonify({"ok": True, "count": 0, "server_max": server_max, "html": ""})
    fresh = [r for r in recent if (r.get("collected_at", "") or "") > after]
    if not fresh:
        return jsonify({"ok": True, "count": 0, "server_max": server_max, "html": ""})
    fresh = fresh[:20]                                  # 한 번에 최대 20행 삽입(폭주 방지)
    _shape_collect_items(fresh, _current_lang)
    html = render_template("collect_history_rows.html", items=fresh)
    return jsonify({"ok": True, "count": len(fresh), "server_max": server_max, "html": html})


@bp.post("/collect/margin-preview")
def collect_margin_preview():
    """편집기 계산 전용. 입력하지 않은 원가·운임·수수료를 추정하지 않는다."""
    from decimal import Decimal, InvalidOperation
    from src.price import net_margin_pct

    if not _check_auth():
        return jsonify(ok=False, error="로그인이 필요합니다."), 401
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or any(data.get(k) in (None, "") for k in ("fee", "ship")):
        return jsonify(ok=False, error="수수료·배송비를 알 수 없어요. 두 값을 입력해 주세요."), 400
    try:
        cost, sell, fee, ship = (Decimal(str(data[k])) for k in ("cost", "sell", "fee", "ship"))
        if not all(n.is_finite() and 0 <= n <= 10**15 for n in (cost, sell, fee, ship)):
            raise ValueError
        if cost <= 0 or sell <= 0 or fee > 100:
            raise ValueError
    except (InvalidOperation, KeyError, ValueError):
        return jsonify(ok=False, error="원가와 판매가는 양수로, 수수료는 0~100%로 입력해 주세요."), 400
    rate = net_margin_pct(sell, cost, None, domestic_shipping=ship, commission=fee)
    return jsonify(ok=True, rate=float(round(rate, 1)), profit=round(sell * rate / 100))


@bp.get("/collect/preview/<item_id>")
def collect_preview_by_id(item_id: str):
    """수집된 상품 미리보기 (Phase 135.2)."""
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.url))
    # v30: 목록과 동일한 관용 스코프로 조회 → 별칭 불일치 404 회귀 방지.
    item = _get_owned_item(item_id)
    if not item:
        # v39 F: 404 페이지(신뢰 깨짐) 금지 → 드로어/페이지 안에서 '수집 실패' 빈 상태(200, 정직).
        logger.info("[collect-preview] 항목 없음 → 수집 실패 빈 상태: id=%s seller=%s", item_id, _seller_id())
        return render_template("collect_preview_missing.html", page="collect_history",
                               item_id=item_id, drawer=bool(request.args.get("drawer")))

    extra = {}
    try:
        extra = json.loads(item.get("extra_json") or "{}")
    except Exception:
        pass
    # Y1: 「보강 필요」 배너는 **지금 실제로 비어 있는 칸**만(예전 저장값이 다 찬 칸까지 계속 말했다 — 오너 51건 중 5건).
    try:
        from src.collectors.collect_status import still_uncollected as _stu
        if extra.get("uncollected"):
            extra["uncollected"] = _stu(extra)
    except Exception:
        pass

    # v39 D: 과거 수집분에 남아있을 수 있는 플레이스홀더 토큰을 편집 프리필 직전에 제거(렌더 안전망).
    try:
        from src.collectors.universal_scraper import strip_placeholder_tokens as _strip_ph
        if item.get("title"):
            item = dict(item); item["title"] = _strip_ph(item["title"])
        for _k in ("title", "title_ko", "title_en", "description", "description_ko"):
            if extra.get(_k):
                extra[_k] = _strip_ph(extra[_k])
    except Exception:
        pass

    # 원화 환산용 환율 주입 (편집 페이지 환율 계산기). 실패해도 편집은 동작.
    fx_rates: dict = {"KRW": 1.0}
    fx_is_mock = True
    fx_updated = ""
    try:
        from .data_aggregator import get_fx_rates
        fxd = get_fx_rates() or {}
        for code in ("USD", "JPY", "CNY", "EUR"):
            if isinstance(fxd.get(code), (int, float)):
                fx_rates[code] = float(fxd[code])
        fx_is_mock = bool(fxd.get("is_mock", True))
        fx_updated = str(fxd.get("updated_at") or "")
    except Exception as exc:
        logger.debug("FX 환율 주입 실패: %s", exc)

    # 마켓 연결 상태(셀러별) — 편집 화면에서 어떤 마켓이 연결됐는지 한눈에.
    # v51 STEP2: 마켓마다 is_connected(=_load_all 쿼리)를 5회 부르던 것 → connected_markets로 1회 왕복.
    market_connected: dict = {}
    try:
        from . import market_credentials as mc
        market_connected = mc.connected_markets(_seller_id(), ("shopify", "coupang", "smartstore", "elevenst", "woocommerce"))
    except Exception as exc:
        logger.debug("마켓 연결 상태 조회 실패: %s", exc)

    # 카테고리 자동 분류(현재값 없으면 제목/키워드로 제안) + 카테고리별 추천 키워드
    from .category_classifier import CATEGORY_OPTIONS, classify as _classify, suggest_keywords as _suggest_kw
    cur_cat = (extra.get("category_code") or extra.get("category") or "").strip()
    _title_for_cat = item.get("title") or extra.get("title_ko") or ""
    cat_suggestion = _classify(
        _title_for_cat,
        extra.get("description_ko") or extra.get("description") or "",
        ",".join(extra.get("keywords") or []) if isinstance(extra.get("keywords"), list) else (extra.get("keywords") or ""),
    )
    # 이미 카테고리가 정해져 있으면 그 카테고리 기준 추천 키워드를 제공
    if cur_cat:
        cat_suggestion = {**cat_suggestion, "suggested_keywords": _suggest_kw(cur_cat, _title_for_cat)}

    # v47 STEP2 / v87-W11 item②: 드로어도 **조회 시 항상 재계산**(저장 스테일 신뢰 봉인).
    try:
        from src.collectors.collect_status import compute_collect_status as _ccs
        collect_status = _ccs(extra, title_fallback=item.get("title") or "")
    except Exception:
        collect_status = extra.get("collect_status") if isinstance(extra.get("collect_status"), dict) else None

    # C-F20-2: 부분 초안에는 **완전 수집 잣대를 대지 않는다**(F14 교훈이 서랍엔 안 왔다).
    #   초안이면 「보강 대기 / 막힘 / 완료」로 말하고, 일반 수집만 기존 판정을 쓴다.
    try:
        from src.collectors.collect_status import enrich_axes as _eax20, humanize_block_reason
        enrich = _eax20(extra)
        # F22: 다듬은 사유를 **원본 자리에도** 되쓴다. 서랍은 `extra`를 통째로 페이지에 실어
        #   보내므로(편집 폼 프리필), 여기서 안 바꾸면 다듬기 전 문장이 문서에 같이 실린다 —
        #   화면엔 안 보여도 셀러가 보는 페이지 안에 「HTTP 502」가 남아 있는 건 같다.
        if extra.get("enrich_blocked_reason"):
            extra["enrich_blocked_reason"] = humanize_block_reason(extra["enrich_blocked_reason"])
        # 그리고 **행의 원문 컬럼은 아예 안 싣는다.** `extra`로 이미 같은 내용을 보내면서
        #   `extra_json` 문자열까지 같이 보내면, 다듬기 전 문장이 그 문자열에 그대로 남는다.
        #   (읽는 JS도 없다 — `_EXTRA`만 쓴다.) 두 번 보낼 이유가 없다.
        item = {k: v for k, v in dict(item).items() if k != "extra_json"}
    except Exception:
        enrich = {"is_draft": False, "enrich_state": "", "reason": "", "gate_ready": False, "images": 0}

    # D2: 썸네일 탭이 **등록에 나갈 목록 그대로**를 보여 주려면 장마다 원본/번역을 알아야 한다.
    #   그 판단을 화면이 다시 하지 않게 서버가 계산해 내려보낸다(계산하는 자리는 하나다).
    try:
        from src.services import image_translate_store as _its
        imgko_plan = _its.effective_plan(extra, item_id=item_id)
        imgko_detail_plan = _its.effective_plan(extra, kind="detail", item_id=item_id)
        imgko_storage = _its.storage_backend()
    except Exception:
        imgko_plan, imgko_detail_plan, imgko_storage = [], [], ""

    # F49-T 2부-c: 드로어 각 필드 옆에 **출처**(ICE·페이지 데이터·화면 읽기·직접 수정…)를 적는다.
    field_src = {}
    try:
        from src.collectors.source_merge import FIELD_KEYS as _FK, label as _slabel
        _fs0 = extra.get("field_sources") if isinstance(extra.get("field_sources"), dict) else {}
        _man0 = extra.get("manual_fields") if isinstance(extra.get("manual_fields"), dict) else {}
        for _f, _keys in _FK.items():
            if _f in _man0:
                field_src[_f] = {"label": "직접 수정", "src": "manual"}
            elif extra.get(_keys[0]) not in (None, "", [], {}):
                field_src[_f] = {"label": _slabel(_fs0.get(_f)), "src": str(_fs0.get(_f) or "")}
    except Exception:
        field_src = {}

    try:
        from src.seller_console.ai.translator import translated_flag as _tflag
        if isinstance(extra, dict) and not extra.get("translated") and _tflag(extra):
            extra = dict(extra, translated=True)      # R0: 표시만 보정(저장값은 안 건드림)
    except Exception:
        pass
    try:                                            # S2: 마켓 전송 미리보기 = 등록이 보내는 그 함수
        from src.collectors import ko_polish as _kp_s2
        _d_src = str((extra or {}).get("description_ko") or (extra or {}).get("description") or "")
        # Y13-B: 등록과 같은 정리 — 가게 UI 줄 · 옵션 요약 줄의 브랜드 조각·라틴 값(`apply_outbound_text`와 같은 두 함수)
        from src.uploaders.detail_ui_junk import drop_shop_ui_lines as _dsu_p
        from .upload_dispatcher import fix_option_summary_lines as _fos_p
        _d_src = _fos_p(_dsu_p(_d_src)["text"], _kp_s2.brand_tokens(extra or {}))
        market_desc_preview = market_description(_d_src)
        market_desc_dropped = _kp_s2.drop_detail_lines(_d_src)[1]
    except Exception:
        market_desc_preview, market_desc_dropped = "", []
    # Z5 후속(오너 2026-10-06): 데스크톱도 폰 카드와 같은 마켓 줄·기본 체크(`_market_rows`)
    _desk_rows, _desk_pick = _market_rows(
        [{"code": m, "label": m, "connected": bool((market_connected or {}).get(m)), "checked": False}
         for m in ("shopify", "coupang", "smartstore", "elevenst", "woocommerce")],
        extra if isinstance(extra, dict) else None)
    _desk_reg = _mark_registered(_desk_rows, extra if isinstance(extra, dict) else {})
    # Y6-C(오너 2026-10-07): 옵션칸·SKU 조합표는 등록과 같은 한 사슬(option_ko)의 한국어로 — 원문은 「원문 보기」로만
    try:
        from src.collectors import option_ko as _okv
        _ex_d = extra if isinstance(extra, dict) else {}
        opt_view = _okv.options_view(_ex_d)
        # Y13-A: SKU 조합표도 **나가는 값**으로 — 브랜드 조각(「【BLACKHOLES】」)을 뺀 스펙(등록·사전검증과 같은 함수)
        from .upload_dispatcher import drop_brand_option_slots as _dbs
        _ex_o = _dbs(_ex_d)
        sku_brand_removed = list(_ex_o.get("option_brand_removed") or [])
        sku_ko = [_okv.spec_ko(_ex_o, list(k.get("spec") or [])) for k in (_ex_o.get("skus") or []) if isinstance(k, dict)]
    except Exception as exc:
        logger.warning("[옵션 한국어] 화면 재료 실패: %s", exc)
        opt_view, sku_ko, sku_brand_removed = [], [], []
    # Z6: 마진 계산기 배송비 = 배송비 엔진(카드·사전검증과 같은 결과)
    try:
        from .product_builder import build_product as _bp_ship
        from .shipping_ratio import estimate as _ship_est
        _it_ship = dict(item, extra_json=json.dumps(extra if isinstance(extra, dict) else {}, ensure_ascii=False))
        ship_est = _ship_est(_bp_ship(_it_ship, seller_id=_seller_id()), _seller_id())
    except Exception as exc:
        logger.warning("[마진 계산기] 배송비 엔진 실패: %s", exc)
        ship_est = {}
    # Y11-S(오너 2026-10-16 07:46): 원제목은 **원문 그대로** — 예전(Y6-C A3)엔 상표 게이트가 원문 가운데 「확인 필요」를 끼워 넣어
    #   「VRSUK{商务系列}简约「확인 필요」躺椅…」(伊姆斯·Eames 자리)가 됐다. 걸린 상표 이름은 옆 배지로 따로(`gated_names`).
    _ex_t = extra if isinstance(extra, dict) else {}
    orig_title_shown = str(_ex_t.get("title_en") or _ex_t.get("title") or item.get("title") or "")
    # Y11-S: 편집 칸(한국어 제목)도 나가는 값과 같은 규칙 — 중괄호 묶음 정리(번역 제목만 · 수집 원문은 손대지 않는다).
    #   저장된 값은 셀러가 「저장」할 때만 바뀐다.
    try:
        from src.collectors.ko_polish import unbrace_title as _ub
        if isinstance(extra, dict) and isinstance(extra.get("title_ko"), str) and "{" in extra["title_ko"]:
            extra = dict(extra, title_ko=_ub(extra["title_ko"]))
    except Exception:                                            # noqa: BLE001 — 칸 하나
        pass
    try:
        from src.collectors.ko_polish import gated_names as _gn
        orig_title_marks = _gn(orig_title_shown)
    except Exception:                                            # noqa: BLE001 — 배지 한 줄
        orig_title_marks = []
    # Y7-G: 사전검증이 만든 상세 자동 초안으로 나가는 중이면(셀러 상세가 마켓 규칙에 다 걸러짐) 「확인(바꾸기)」 자리에서 그 초안을 보여 준다
    try:
        from .upload_dispatcher import detail_auto_note as _dan
        _ex_a = extra if isinstance(extra, dict) else {}
        detail_auto_active = bool(_dan({**_ex_a, "item_id": item_id}))
    except Exception:
        detail_auto_active = False
    # Y7-N: 저장된 상세설명이 가게 UI 글자면 칸에 채우지 않고 사유 한 줄(값은 DB에 그대로 — 원문 보관)
    try:
        from src.uploaders.detail_ui_junk import note as _ui_note
        desc_ui_note = _ui_note(extra if isinstance(extra, dict) else {})
    except Exception:
        desc_ui_note = ""
    try:
        from src.uploaders.option_model_hint import suggestions as _model_hints
        option_name_hints = _model_hints(extra if isinstance(extra, dict) else {})
    except Exception:
        option_name_hints = []
    from src.utils.perf import perf_block as _pb
    with _pb("render"):
      return render_template(
        "collect_preview.html", market_desc_preview=market_desc_preview, market_desc_dropped=market_desc_dropped,
        detail_auto_active=detail_auto_active, desc_ui_note=desc_ui_note, option_name_hints=option_name_hints,
        pv_ready=pv_ready_view(extra if isinstance(extra, dict) else {}),
        market_records=_market_records(extra), item_flags=_row_flags(item, extra), erase_photos=_erase_photos_view(extra),
        discard_state=_discard_state(item, extra),
        default_margin_pct=__import__("src.price", fromlist=["target_margin_pct"]).target_margin_pct(extra if isinstance(extra, dict) else {}),
        opt_view=opt_view, sku_ko=sku_ko, sku_brand_removed=sku_brand_removed, orig_title_shown=orig_title_shown, orig_title_marks=orig_title_marks, ship_est=ship_est,
        field_src=field_src,
        item_sku=_item_sku(item),
        page="collect_history",
        item=item,
        extra=extra,
        imgko_plan=imgko_plan,
        imgko_detail_plan=imgko_detail_plan,
        imgko_storage=imgko_storage,
        collect_status=collect_status,
        enrich=enrich,
        fx_rates=fx_rates,
        fx_is_mock=fx_is_mock,
        fx_updated=fx_updated,
        market_connected=market_connected,
        coupang_accounts=_desk_rows,
        market_show=[m["code"] for m in _desk_rows],
        # M7: 이미 등록된 마켓은 처음 체크에서 뺀다(타일엔 「이미 등록됨」 경고 · 체크하면 확인 한 번)
        market_checked=[c for c in _desk_pick["codes"] if c not in _desk_reg], registered_markets=_desk_reg,
        market_pick_label=_desk_pick["label"],
        category_options=CATEGORY_OPTIONS,
        current_category=cur_cat,
        category_suggestion=cat_suggestion,
    )


@bp.post("/collect/classify")
def collect_classify():
    """상품명/설명으로 카테고리 자동 분류 (Phase 224).

    Request: {"title": "...", "description": "...", "keywords": "..."}
    Response: {"ok": true, "code": "BAG", "label": "가방/지갑", "confidence": 0.8, "matched": [...]}
    """
    data = request.get_json(force=True, silent=True) or {}
    from .category_classifier import classify
    res = classify(
        str(data.get("title") or ""),
        str(data.get("description") or ""),
        str(data.get("keywords") or ""),
    )
    return jsonify({"ok": True, **res})


def _ai_detail_draft(title: str, extra: dict, data: dict = None) -> dict:
    """AI 상세 초안 — 편집 화면 「AI 상세 초안 생성」과 사전검증 자동 생성(Y7-G)이 **같은 함수**.

    반환 `{text, provider, draft_status, draft_error, ai_call}`. 키 없음·호출 실패면 확인된 정보만 문장으로(가짜 상세 0).
    Y7-J(오너 2026-10-10): 옵션은 **한국어 사슬**(`option_ko.options_view` — 쿠팡·네이버·카드와 같은 축 이름·값)로 한 번만 넘긴다.
    예전엔 원문 옵션을 스펙에도 붙이고 옵션으로도 넘겨 「■ 옵션·상세」가 두 번, 축 이름은 쿠팡 메타 이름으로 찍혔다.
    """
    data = data or {}
    category = (data.get("category") or extra.get("category_code") or "").strip()
    specs = extra.get("detail_specs") or []
    opts = []
    try:
        from src.collectors.option_ko import options_view, split_name_overrides
        _hn, _cp = split_name_overrides(extra)
        for a in options_view({**extra, "option_name_overrides": _hn, "coupang_option_names": _cp}):
            vals = [v["ko"] or v["src"] for v in a["values"] if (v["ko"] or v["src"])]
            if a["name_ko"] and vals:
                opts.append({"name": a["name_ko"], "values": vals})
    except Exception as exc:                                     # noqa: BLE001 — 옵션 없이도 초안은 만든다
        logger.warning("[AI 초안] 옵션 한국어 사슬 실패(옵션 없이): %s", exc)
    from .ai.translator import AITranslator
    return AITranslator().generate_description({
        "title": title, "category": category, "keywords": [],
        "specs": specs, "brand": extra.get("brand") or "",
        "options": opts,
        # 원문 상세(한국어 번역본 우선) — 초안 쪽에서 가게 통계 줄·UI 쓰레기·상표 줄을 뺀다(`draft_source_lines`).
        "description": extra.get("description_ko") or extra.get("description") or "",
    })


@bp.post("/collect/preview/<item_id>/ai-description")
def collect_ai_description(item_id: str):
    """v39-E2 #3: 상세설명이 없거나 빈약할 때 AI 상세 '초안' 생성(자동 확정 금지 — 사용자 편집/승인).

    Request: {"title": "...", "category": "...", "keywords": "...", optional specs}
    Response: {"ok": true, "text": "...", "provider": "openai"|"stub", "is_draft": true}
    키 미설정/dry-run/실패 = provider "stub"(가짜 상세 생성 0, 확인된 정보만 구조화).
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if not item:
        return jsonify({"ok": False, "error": "항목을 찾을 수 없습니다."}), 200

    extra = {}
    try:
        extra = json.loads(item.get("extra_json") or "{}")
    except Exception:
        pass

    data = request.get_json(force=True, silent=True) or {}
    title = (data.get("title") or item.get("title") or extra.get("title_ko") or "").strip()
    if not title:
        # Y5(오너 2026-10-04): 제목이 비면 초안 재료가 없다 — AI를 부르지 않고 무엇이 먼저인지 말한다.
        return jsonify({"ok": False, "skipped": True, "error": "제목 없음 — 보강 먼저(AI 상세 초안 건너뜀)"}), 200
    try:
        res = _ai_detail_draft(title, extra, data)
    except Exception as exc:
        logger.warning("AI 상세 생성 오류: %s", exc)
        return jsonify({"ok": False, "error": "AI 상세 생성 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500

    # v87-W7a: 실패 사유 3분 — draft_status(openai/no_openai_key/openai_error) + draft_error(사유).
    #   UI가 '키 미설정'과 '키 있으나 호출 실패(401·모델·타임아웃)'를 구분 안내(오귀인 박멸).
    return jsonify({"ok": True, "text": res.get("text", ""),
                    "provider": res.get("provider", "stub"), "is_draft": True,
                    "draft_status": res.get("draft_status", ""), "draft_error": res.get("draft_error", "")})


def _restore_option_src(opt: dict, name: str, vals: list, extra: dict) -> dict:
    """Y6-C: 칸엔 한국어가 보이지만 저장은 **원문**으로(주문 때 타오바오 대조용). 한국어를 고친 값만 직접 수정
    (`option_value_overrides`·`option_name_overrides`)으로 남긴다 — 등록·화면이 같은 사슬(option_ko)로 그 값을 쓴다.
    원문 짝이 없거나(새 옵션) 값 개수가 바뀌었으면 입력 그대로 저장(구조를 바꾼 것)."""
    src_name = str(opt.get("src_name") or "").strip()
    src_vals = [str(v).strip() for v in (opt.get("src_values") or []) if str(v).strip()]
    if not src_name or len(src_vals) != len(vals):
        return {"name": name, "values": vals}
    from src.collectors import option_ko as _ok
    prev = next((o for o in (extra.get("options") or []) if isinstance(o, dict) and str(o.get("name") or "") == src_name), {})
    kept = {k: prev[k] for k in ("name_ko", "values_ko") if k in prev}
    ov = dict(extra.get("option_value_overrides") or {}) if isinstance(extra.get("option_value_overrides"), dict) else {}
    nov = dict(extra.get("option_name_overrides") or {}) if isinstance(extra.get("option_name_overrides"), dict) else {}
    view = next((a for a in _ok.options_view({**extra, "option_value_overrides": {}}) if a["name"] == src_name), None)
    auto = {v["src"]: (v["ko"] or v["src"]) for v in (view or {}).get("values", [])}
    for s_, typed in zip(src_vals, vals):
        if typed != auto.get(s_, s_):
            ov[s_] = typed                                # 한국어를 직접 고침 → 그 값이 이긴다
        else:
            ov.pop(s_, None)
    auto_name = _ok.axis_ko(prev or {"name": src_name}, {})
    if name != auto_name:
        nov[src_name] = name
    else:
        nov.pop(src_name, None)
    extra["option_value_overrides"] = ov
    extra["option_name_overrides"] = nov
    return {"name": src_name, "values": src_vals, **kept}


PREVIEW_TITLE_MAX = 255
PREVIEW_CURRENCIES = tuple(dict.fromkeys(MANUAL_CURRENCIES + ("GBP",)))


ORDER_COST_MAX = 100_000_000        # 주문 한 건 도착원가 상한(원)
PREVIEW_PRICE_MAX = 10_000_000      # 드로어 가격 상한(달러·유로·파운드·위안 — 상품의 통화 기준)
PREVIEW_PRICE_MAX_SMALL_UNIT = 1_000_000_000    # 원·엔은 한 단위가 작다 — 천만 원짜리 상품도 저장돼야 한다


def _preview_edit_problem(title, price, currency, item, extra):
    """드로어 저장값이 잘못됐으면 (칸, 판매자 문장), 괜찮으면 None. 수집 때 값 그대로면 통과시킨다."""
    def _had(*names):
        return {str(v).strip() for v in ([item.get(n) for n in names] + [extra.get(n) for n in names]) if v not in (None, "")}
    if len(title) > PREVIEW_TITLE_MAX and title not in _had("title", "title_ko"):
        return ("title", f"제목은 {PREVIEW_TITLE_MAX}자 안으로 줄여 주세요.")
    if price and price not in _had("price", "price_original"):
        try:
            _num = float(price.replace(",", ""))
        except ValueError:
            _num = 0.0
        if not (_num > 0) or _num == float("inf"):
            return ("price", "가격은 0보다 큰 숫자로 적어 주세요.")
        _cap = PREVIEW_PRICE_MAX_SMALL_UNIT if str(currency or "").upper() in ("KRW", "JPY") else PREVIEW_PRICE_MAX
        if _num > _cap:                              # 12-31 라운드3(26): 스무 자리 숫자도 그대로 저장됐다
            return ("price", "가격이 너무 커요. 숫자를 확인해 주세요.")
    if currency and currency not in PREVIEW_CURRENCIES and currency not in _had("currency"):
        return ("currency", f"통화는 {'·'.join(PREVIEW_CURRENCIES)} 중에서 골라 주세요.")
    return None


@bp.post("/collect/preview/<item_id>/save")
def collect_preview_save(item_id: str):
    """수집 항목 중간 편집 저장 (Phase 201).

    수집→확인·수정→업로드 흐름에서 제목·가격·통화·상세설명·이미지·옵션을
    셀러가 편집한 뒤 저장한다. extra_json에 상세 필드를 머지해 보관한다.

    Request body: {title, price, currency, description, images:[...], options:[{name,values}]}
    Response: {"ok": true, "product": {...}}
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401

    data = request.get_json(force=True, silent=True) or {}
    from . import collect_history_store

    item = _get_owned_item(item_id)        # v30: 목록과 동일 스코프
    if not item:
        return jsonify({"ok": False, "error": "항목을 찾을 수 없습니다."}), 404

    try:
        extra = json.loads(item.get("extra_json") or "{}")
        if not isinstance(extra, dict):
            extra = {}
    except Exception:
        extra = {}

    title = (data.get("title") or "").strip()
    price = (str(data.get("price")) if data.get("price") is not None else "").strip()
    currency = (data.get("currency") or item.get("currency") or "").strip()
    description = data.get("description")
    images = data.get("images")
    options = data.get("options")

    # 12-30 감독(사용성 29): 음수 가격·없는 통화·끝없는 제목이 「저장했습니다」로 끝났다.
    #   새로 넣은 값만 본다 — 수집 때 들어온 그대로인 값은 막지 않는다(빈 가격은 「가격 확인 필요」로 남는다).
    _bad = _preview_edit_problem(title, price, currency, item, extra)
    if _bad:
        return jsonify({"ok": False, "error": _bad[1], "field": _bad[0]}), 400

    # 이미지 정규화 (빈 항목 제거, 순서 유지)
    if isinstance(images, list):
        images = [str(u).strip() for u in images if str(u).strip()]
    else:
        images = None

    # 옵션 정규화 [{name, values:[...]}]
    if isinstance(options, list):
        norm_opts = []
        for opt in options:
            if not isinstance(opt, dict):
                continue
            name = (opt.get("name") or "").strip()
            if not name:
                continue
            vals = opt.get("values")
            if isinstance(vals, str):
                vals = [v.strip() for v in vals.split(",") if v.strip()]
            elif isinstance(vals, list):
                vals = [str(v).strip() for v in vals if str(v).strip()]
            else:
                vals = []
            norm_opts.append(_restore_option_src(opt, name, vals, extra))
        options = norm_opts
    else:
        options = None

    # F49-T 2부-c: **값이 실제로 바뀐** 필드만 「직접 수정」으로 적는다 — 이후 재수집·보강이 그 필드는
    #   덮지 않는다(소스 우선순위 병합의 유일한 예외). 폼은 통째로 오므로 비교해서 가린다.
    try:
        from src.collectors.source_merge import mark_manual_edits as _mark_manual
        _mark_manual(extra, {"title": title or None,
                             "price": price or None,
                             "options": options,
                             "description": description,
                             "images": images})
    except Exception:
        pass

    # extra_json 머지 (수정된 값으로 갱신, 미수정 항목은 보존)
    if title:
        extra["title"] = title
        extra["title_ko"] = title
    if description is not None:
        extra["description"] = description
        extra["description_ko"] = description
    if images is not None:
        extra["images"] = images
    # Shopify 캐너리 사전 점검: 드로어 「영문 상품명」 칸(해외 마켓 제목). 비우면 손으로 넣은 값만 걷는다.
    if "title_en_input" in data:
        _ten = str(data.get("title_en_input") or "").strip()[:255]
        if _ten:
            extra["title_en"] = _ten
            extra["title_en_manual"] = True
        elif extra.pop("title_en_manual", None):
            extra.pop("title_en", None)
    # F53: 쿠팡 상품명 — 오너가 고쳤거나(manual) AI 다듬기를 받아들인(llm) 값만 저장한다.
    #   자동 규칙안은 저장하지 않는다(규칙이 나아지면 다음에 새로 만든다 — 굳은 옛 안을 보내지 않게).
    if "coupang_name" in data:
        _cn = str(data.get("coupang_name") or "").strip()[:100]
        _cs = str(data.get("coupang_name_source") or "")
        if _cn and _cs in ("manual", "llm"):
            extra["coupang_name"], extra["coupang_name_source"] = _cn, _cs
        else:
            extra.pop("coupang_name", None)
            extra.pop("coupang_name_source", None)
    # v39-E2 #2: 갤러리(대표)·상세설명 이미지 버킷 보존(분리 저장).
    _gi = data.get("gallery_images")
    if isinstance(_gi, list):
        extra["gallery_images"] = [str(u).strip() for u in _gi if str(u).strip()]
    _di = data.get("detail_images")
    if isinstance(_di, list):
        extra["detail_images"] = [str(u).strip() for u in _di if str(u).strip()]
    # v57 STEP3: 상세 '더보기' 접힘 잔존 여부(정직 표기 — 드로어 상세페이지 탭 안내).
    if "detail_fold" in data:
        extra["detail_fold"] = bool(data.get("detail_fold"))
    # v40-C: 마켓별 상세페이지 블록(공통 + 마켓 오버라이드) 보존.
    _db = data.get("detail_blocks")
    _blank_blocks = 0
    if isinstance(_db, dict):
        clean = {}
        for mkey, blocks in _db.items():
            if not isinstance(blocks, list):
                continue
            norm = []
            for b in blocks:
                if isinstance(b, dict) and b.get("type") in ("text", "image", "highlight", "divider"):
                    content = str(b.get("content") or "")[:5000]
                    if b["type"] != "divider" and not content.strip():
                        _blank_blocks += 1         # Y11-D: 빈 블록(이미지 주소·글 없음)은 저장하지 않는다
                        continue
                    norm.append({"type": b["type"], "content": content})
            # Y11-D(오너 10-14 캡처): 쿠팡 탭에 빈 이미지 블록 하나만 있으면 「쿠팡 전용 꾸미기」로 잡혀 공통 블록이 가려졌다
            #   → 비어 버린 마켓 칸은 없앤다(그 마켓은 공통을 쓴다). 공통은 빈 목록이어도 둔다.
            if norm or str(mkey) == "common":
                clean[str(mkey)[:20]] = norm
        extra["detail_blocks"] = clean
    if options is not None:
        extra["options"] = options
    if price:
        extra["price"] = price
        extra["price_original"] = price
    if currency:
        extra["currency"] = currency

    # 키워드/태그 정규화 (배열 또는 쉼표 문자열 허용)
    keywords = data.get("keywords")
    if keywords is None:
        keywords = data.get("tags")
    if isinstance(keywords, str):
        keywords = [k.strip() for k in keywords.split(",") if k.strip()]
    if isinstance(keywords, list):
        keywords = [str(k).strip() for k in keywords if str(k).strip()]
        extra["keywords"] = keywords
        extra["tags"] = keywords

    # F48-c — 오너가 정한 쿠팡 값(필수 옵션 입력 · 고른 옵션 값). **넣은 것만** 저장한다.
    if isinstance(data.get("coupang_attributes"), list):
        extra["coupang_attributes"] = [
            {"attributeTypeName": str(a.get("attributeTypeName") or "").strip()[:40],
             "attributeValueName": str(a.get("attributeValueName") or "").strip()[:60]}
            for a in data["coupang_attributes"]
            if isinstance(a, dict) and str(a.get("attributeTypeName") or "").strip()
            and str(a.get("attributeValueName") or "").strip()]
    if isinstance(data.get("coupang_option_pick"), dict):
        extra["coupang_option_pick"] = {str(k)[:40]: str(v)[:60]
                                        for k, v in data["coupang_option_pick"].items() if str(v or "").strip()}

    # 카테고리(자동 분류 결과 또는 셀러 선택) 저장 — 각 마켓 업로더가 매핑
    category_code = (data.get("category_code") or data.get("category") or "").strip()
    if category_code:
        extra["category_code"] = category_code
        extra["category"] = category_code
    extra["edited"] = True
    extra.pop("pv_ready", None)                       # Y13-C 4: 고친 뒤엔 「등록 준비 완료」가 낡았다 — 사전검증을 다시

    ok = collect_history_store.update(
        item_id,
        # v30: 저장 항목의 실제 seller_id로 쓰기 가드 일치(별칭 불일치로 저장 실패 방지)
        seller_id=item.get("seller_id") or _seller_id(),
        title=title or item.get("title") or "",
        price=price or item.get("price") or "",
        currency=currency or item.get("currency") or "",
        image_url=(images[0] if images else item.get("image_url") or ""),
        extra_json=json.dumps(extra, ensure_ascii=False),
    )
    if not ok:
        return jsonify({"ok": False, "error": "저장에 실패했습니다."}), 500

    return jsonify({"ok": True, "product": extra,
                    "notice": f"빈 블록 {_blank_blocks}개 무시" if _blank_blocks else ""})


# ---------------------------------------------------------------------------
# Phase 136: 자동 가격 조정 룰 관리 + 이력 + cron
# ---------------------------------------------------------------------------

def _get_pricing_rule_store():
    owner = _own_pricing_rules_owner()
    if owner:
        from . import own_pricing_rules
        return own_pricing_rules.OwnPricingRuleStore(owner)
    try:
        from src.pricing.rule import PricingRuleStore
        return PricingRuleStore()
    except Exception as exc:
        logger.warning("PricingRuleStore 로드 실패: %s", exc)
        return None


def _get_competitor_monitor():
    owner = _own_store_owner()
    if owner:
        from . import own_competitors
        return own_competitors.OwnCompetitorMonitor(owner)
    try:
        from src.pricing.competitor_monitor import CompetitorMonitor
        return CompetitorMonitor()
    except Exception as exc:
        logger.warning("CompetitorMonitor 로드 실패: %s", exc)
        return None


def _get_fx_impact_analyzer():
    try:
        from src.pricing.fx_impact import FXImpactAnalyzer
        return FXImpactAnalyzer()
    except Exception as exc:
        logger.warning("FXImpactAnalyzer 로드 실패: %s", exc)
        return None


@bp.get("/pricing/rules")
def pricing_rules():
    """가격 정책 룰 관리 페이지 (Phase 136)."""
    if not _check_auth():
        return redirect(url_for("seller_console.index"))

    store = _get_pricing_rule_store()
    rules = []
    broken_rules = []
    load_error = ""
    if store:
        try:
            rules = [r.to_dict() for r in store.list_all()]
            broken_rules = [dict(b) for b in store.broken()] if hasattr(store, "broken") else []
        except Exception as exc:
            logger.warning("룰 목록 로드 실패: %s", exc)
            broken_rules = []
            load_error = "가격 규칙을 불러오지 못했어요. 잠시 뒤 새로고침해 주세요."
    else:
        load_error = "가격 규칙 저장소를 준비하지 못했어요."

    dry_run_active = True

    return render_template(
        "pricing_rules.html",
        page="pricing_rules",
        rules=rules,
        broken_rules=broken_rules,
        load_error=load_error,
        dry_run_active=dry_run_active,
    )


@bp.post("/pricing/rules")
def pricing_rules_create():
    """가격 룰 신규 생성 (Phase 136).

    Request body: 룰 파라미터 (JSON)
    Response: {"ok": true, "rule": {...}}
    """
    if not session.get("user_id"):
        return jsonify({"ok": False, "error": "로그인이 필요합니다.", "login_url": "/auth/login"}), 401
    if session.get("user_role") not in ("seller", "admin"):
        return jsonify({"ok": False, "error": "권한이 없습니다."}), 403

    own_owner = _own_pricing_rules_owner()
    data = request.get_json(force=True, silent=True) or {}
    if own_owner and isinstance(data, dict):
        data = dict(data)
        data.pop("rule_id", None)
    if not data.get("name"):
        return jsonify({"ok": False, "error": "규칙 이름을 적어 주세요."}), 400

    store = _get_pricing_rule_store()
    if store is None:
        return jsonify({"ok": False, "error": "가격 규칙을 지금 쓸 수 없어요. 잠시 뒤 다시 해 주세요."}), 503

    from . import own_pricing_rules as _opr
    try:
        from src.pricing.rule import PricingRule, check_rule
        rule = PricingRule.from_dict(data)
        why = _opr.check_own_rule(rule) if own_owner else check_rule(rule)
        if why:
            return jsonify(ok=False, error=why), 400
        rule.dry_run = True
        rule = store.create(rule)
        return jsonify({"ok": True, "rule": rule.to_dict()}), 201
    except _opr.LimitReached as exc:
        return jsonify(ok=False, error=str(exc)), 400
    except (ValueError, ArithmeticError, TypeError):
        return jsonify(ok=False, error="조건과 숫자를 확인해 주세요."), 400
    except Exception as exc:
        logger.warning("룰 생성 실패: %s", exc)
        if own_owner:
            return jsonify({"ok": False, "error": "가격 규칙 저장소에 연결하지 못했어요. 잠시 뒤 다시 시도해 주세요."}), 503
        return jsonify({"ok": False, "error": "규칙을 저장하지 못했어요. 잠시 후 다시 시도해 주세요."}), 500


@bp.post("/pricing/rules/<rule_id>/edit")
def pricing_rules_edit(rule_id: str):
    """가격 룰 수정 (Phase 136)."""
    own_owner = _own_pricing_rules_owner()
    data = request.get_json(force=True, silent=True) or {}
    store = _get_pricing_rule_store()
    if store is None:
        return jsonify({"ok": False, "error": "가격 규칙을 지금 쓸 수 없어요. 잠시 뒤 다시 해 주세요."}), 503

    try:
        rule = store.get(rule_id)
    except Exception as exc:
        logger.warning("룰 조회 실패: %s", exc)
        return jsonify({"ok": False, "error": "가격 규칙 저장소에 연결하지 못했어요. 잠시 뒤 다시 시도해 주세요."}), 503
    if not rule:
        return jsonify({"ok": False, "error": "규칙을 찾지 못했어요."}), 404

    try:
        from src.pricing.rule import PricingRule, check_rule
        from . import own_pricing_rules as _opr
        data["rule_id"] = rule_id
        updated_rule = PricingRule.from_dict({**rule.to_dict(), **data})
        why = _opr.check_own_rule(updated_rule) if own_owner else check_rule(updated_rule)
        if why:
            return jsonify(ok=False, error=why), 400
        updated_rule.dry_run = True
        ok = store.update(updated_rule)
        if not ok:
            return jsonify({"ok": False, "error": "규칙을 찾지 못했어요."}), 404
        return jsonify({"ok": True, "rule": updated_rule.to_dict()})
    except (ValueError, ArithmeticError, TypeError):
        return jsonify(ok=False, error="조건과 숫자를 확인해 주세요."), 400
    except Exception as exc:
        logger.warning("룰 수정 실패: %s", exc)
        if own_owner:
            return jsonify({"ok": False, "error": "가격 규칙 저장소에 연결하지 못했어요. 잠시 뒤 다시 시도해 주세요."}), 503
        return jsonify(ok=False, error="규칙을 고치지 못했어요. 잠시 후 다시 시도해 주세요."), 500


@bp.post("/pricing/rules/<rule_id>/delete")
def pricing_rules_delete(rule_id: str):
    """가격 룰 삭제 (Phase 136)."""
    store = _get_pricing_rule_store()
    if store is None:
        return jsonify({"ok": False, "error": "가격 규칙을 지금 쓸 수 없어요. 잠시 뒤 다시 해 주세요."}), 503

    try:
        ok = store.delete(rule_id)
    except Exception as exc:
        logger.warning("룰 삭제 실패: %s", exc)
        return jsonify({"ok": False, "error": "가격 규칙 저장소에 연결하지 못했어요. 잠시 뒤 다시 시도해 주세요."}), 503
    if not ok:
        return jsonify({"ok": False, "error": "규칙을 찾지 못했어요."}), 404
    return jsonify({"ok": True})


@bp.post("/pricing/rules/<rule_id>/toggle")
def pricing_rules_toggle(rule_id: str):
    """가격 룰 활성/비활성 토글 (Phase 136)."""
    store = _get_pricing_rule_store()
    if store is None:
        return jsonify({"ok": False, "error": "가격 규칙을 지금 쓸 수 없어요. 잠시 뒤 다시 해 주세요."}), 503

    try:
        new_state = store.toggle(rule_id)
    except (ValueError, ArithmeticError, TypeError):
        return jsonify({"ok": False, "error": "저장된 규칙 값을 읽을 수 없어요. 삭제하고 다시 만들어 주세요."}), 400
    except Exception as exc:
        logger.warning("룰 토글 실패: %s", exc)
        return jsonify({"ok": False, "error": "가격 규칙 저장소에 연결하지 못했어요. 잠시 뒤 다시 시도해 주세요."}), 503
    if new_state is None:
        return jsonify({"ok": False, "error": "규칙을 찾지 못했어요."}), 404
    return jsonify({"ok": True, "enabled": new_state})


@bp.post("/pricing/rules/reorder")
def pricing_rules_reorder():
    """룰 우선순위 재정렬 (Phase 136).

    Request body: {"ordered_ids": ["rule_id_1", "rule_id_2", ...]}
    """
    data = request.get_json(force=True, silent=True) or {}
    ordered_ids = data.get("ordered_ids") or []
    if not ordered_ids:
        return jsonify({"ok": False, "error": "순서를 저장하지 못했어요."}), 400

    store = _get_pricing_rule_store()
    if store is None:
        return jsonify({"ok": False, "error": "가격 규칙을 지금 쓸 수 없어요. 잠시 뒤 다시 해 주세요."}), 503

    try:
        store.reorder(ordered_ids)
        return jsonify({"ok": True})
    except Exception as exc:
        logger.warning("룰 재정렬 실패: %s", exc)
        return jsonify({"ok": False, "error": "가격 규칙 저장소에 연결하지 못했어요. 잠시 뒤 다시 시도해 주세요."}), 503


@bp.post("/pricing/simulate")
def pricing_simulate():
    if not _check_auth():
        return jsonify(ok=False, error="로그인이 필요해요."), 401
    own_owner = _own_pricing_rules_owner()
    try:
        from src.pricing.engine import PricingEngine, preview_result
        if own_owner:
            from . import own_competitors, own_pricing_rules as _opr
            engine = PricingEngine(
                store=_opr.OwnPricingRuleStore(own_owner),
                rows=lambda: _opr.catalog_rows_for_seller(_seller_identities()),
                allow_competitors=True,
                competitor_monitor=own_competitors.OwnCompetitorMonitor(own_owner),
                allow_owner_sheets=False,
            )
        else:
            engine = PricingEngine()
        out = preview_result(engine.evaluate(dry_run=True))
        # 12-31 걸어보기 3: 미리보기는 마켓에 올린 상품만 잰다 — 수집만 한 상품이 몇 개 빠졌는지 같이 알려 준다.
        if own_owner and isinstance(out, dict) and isinstance(out.get("results"), dict):
            try:
                out["results"]["unlisted_collected"] = _opr.unlisted_count_for_seller(_seller_identities())
            except Exception:
                logger.debug("미등록 수집 상품 수 세기 실패", exc_info=True)
        return jsonify(out)
    except Exception:
        logger.exception("규칙 미리보기 실패")
        return jsonify(ok=False, error="규칙을 계산하지 못했어요."), 500


@bp.post("/pricing/run-now")
def pricing_run_now():
    data = request.get_json(silent=True) or {}
    if data.get("dry_run", True) is not True:
        return jsonify(ok=False, error="여기서는 미리보기만 가능해요. 마켓별 값 맞추기를 이용해 주세요."), 409
    return pricing_simulate()


@bp.get("/pricing/competitors")
def pricing_competitors():
    """경쟁사 모니터링 대상 관리 + 가격 추이 페이지 (Phase 140)."""
    if not _check_auth():
        return redirect(url_for("seller_console.index"))

    from .scan_guard import remaining
    monitor = _get_competitor_monitor()
    targets = []
    trend_map: Dict[str, list] = {}
    load_error = ""
    if monitor:
        try:
            targets = [t.to_dict() for t in monitor.list_targets()]
            for t in targets:
                trend_map[t["competitor_id"]] = monitor.get_price_trend(t["competitor_id"], points=20)
        except Exception as exc:
            logger.warning("경쟁사 목록 로드 실패: %s", exc)
            load_error = "경쟁사 목록을 불러오지 못했어요. 잠시 뒤 새로고침해 주세요."
    else:
        load_error = "경쟁사 모니터를 준비하지 못했어요."

    seller_skus: list[dict] = []
    if _own_store_owner() and not load_error:
        try:
            from . import own_pricing_rules as _opr
            seen_sku: set[str] = set()
            for r in _opr.catalog_rows_for_seller(_seller_identities()):
                sku = str(r.get("sku") or "").strip()
                if sku and sku not in seen_sku:
                    seen_sku.add(sku)
                    seller_skus.append({"sku": sku, "title": str(r.get("title") or sku)})
        except Exception:
            seller_skus = []

    return render_template(
        "pricing_competitors.html", scan_wait=remaining(monitor),
        page="pricing_competitors",
        targets=targets,
        trend_map=trend_map,
        load_error=load_error,
        seller_skus=seller_skus,
    )


@bp.post("/pricing/competitors")
def pricing_competitors_create():
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    own_owner = _own_store_owner()
    payload = request.get_json(force=True, silent=True) or {}
    monitor = _get_competitor_monitor()
    if monitor is None:
        return jsonify({"ok": False, "error": "지금은 경쟁사 가격을 볼 수 없어요. 잠시 뒤 다시 시도해 주세요."}), 503
    if not payload.get("url"):
        return jsonify({"ok": False, "error": "경쟁사 상품 주소를 적어 주세요."}), 400
    # 12-31 라운드3(18): 같은 주소를 두 번 넣으면 같은 카드가 두 장 생겼다(두 번 누름 포함).
    _norm_url = lambda u: str(u or "").strip().rstrip("/").lower()          # noqa: E731
    try:
        _dupe = any(_norm_url(t.to_dict().get("url")) == _norm_url(payload.get("url")) for t in monitor.list_targets())
    except Exception:                                                        # 목록을 못 읽으면 아래 저장이 사유를 말한다
        _dupe = False
    if _dupe:
        return jsonify({"ok": False, "error": "이미 추가한 주소예요."}), 400
    from . import own_competitors
    try:
        target = monitor.create_target(payload)
        return jsonify({"ok": True, "target": target.to_dict()}), 201
    except (own_competitors.LimitReached, ValueError) as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        logger.warning("경쟁사 추가 실패: %s", exc)
        if own_owner:
            return jsonify({"ok": False, "error": "경쟁 가격 저장소에 연결하지 못했어요. 잠시 뒤 다시 시도해 주세요."}), 503
        return jsonify({"ok": False, "error": "저장하지 못했어요. 잠시 후 다시 눌러 주세요."}), 500


@bp.post("/pricing/competitors/<competitor_id>/edit")
def pricing_competitors_edit(competitor_id: str):
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    own_owner = _own_store_owner()
    payload = request.get_json(force=True, silent=True) or {}
    monitor = _get_competitor_monitor()
    if monitor is None:
        return jsonify({"ok": False, "error": "지금은 경쟁사 가격을 볼 수 없어요. 잠시 뒤 다시 시도해 주세요."}), 503
    from . import own_competitors
    try:
        target = monitor.update_target(competitor_id, payload)
    except (own_competitors.LimitReached, ValueError) as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        logger.warning("경쟁사 수정 실패: %s", exc)
        if own_owner:
            return jsonify({"ok": False, "error": "경쟁 가격 저장소에 연결하지 못했어요. 잠시 뒤 다시 시도해 주세요."}), 503
        return jsonify({"ok": False, "error": "경쟁사 수정 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500
    if not target:
        return jsonify({"ok": False, "error": "대상을 찾을 수 없습니다."}), 404
    return jsonify({"ok": True, "target": target.to_dict()})


@bp.post("/pricing/competitors/<competitor_id>/delete")
def pricing_competitors_delete(competitor_id: str):
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    own_owner = _own_store_owner()
    monitor = _get_competitor_monitor()
    if monitor is None:
        return jsonify({"ok": False, "error": "지금은 경쟁사 가격을 볼 수 없어요. 잠시 뒤 다시 시도해 주세요."}), 503
    try:
        ok = monitor.delete_target(competitor_id)
    except Exception as exc:
        logger.warning("경쟁사 삭제 실패: %s", exc)
        if own_owner:
            return jsonify({"ok": False, "error": "경쟁 가격 저장소에 연결하지 못했어요. 잠시 뒤 다시 시도해 주세요."}), 503
        return jsonify({"ok": False, "error": "경쟁사 삭제 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500
    if not ok:
        return jsonify({"ok": False, "error": "대상을 찾을 수 없습니다."}), 404
    return jsonify({"ok": True})


@bp.post("/pricing/competitors/monitor-now")
def pricing_competitors_monitor_now():
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    from .scan_guard import ScanCooldown
    own_owner = _own_store_owner()
    monitor = _get_competitor_monitor()
    if monitor is None:
        return _scan_result(monitor, ok=False, error="지금은 경쟁사 가격을 볼 수 없어요. 잠시 뒤 다시 시도해 주세요."), 503
    payload = request.get_json(force=True, silent=True) or {}
    competitor_id = payload.get("competitor_id")
    try:
        result = monitor.monitor_now(competitor_id=competitor_id)
        return _scan_result(monitor, ok=True, result=result)
    except ScanCooldown as exc:
        return _scan_cooldown_response(exc)
    except Exception as exc:
        logger.warning("경쟁사 모니터링 실패: %s", exc)
        if own_owner:
            return _scan_result(monitor, ok=False, error="경쟁 가격 저장소에 연결하지 못했어요. 잠시 뒤 다시 시도해 주세요."), 503
        return _scan_result(monitor, ok=False, error="모니터링 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."), 500


@bp.get("/pricing/fx-impact")
def pricing_fx_impact():
    """환율 영향 페이지 (Phase 140)."""
    if not _check_auth():
        return redirect(url_for("seller_console.index"))

    own_owner = _own_store_owner()
    data = {"alerts": [], "impacted": [], "threshold_pct": 0}
    load_error = ""
    if own_owner:
        try:
            from . import own_fx_impact, own_pricing_rules as _opr
            rows = _opr.catalog_rows_for_seller(_seller_identities())
            data = own_fx_impact.analyze_for_rows(rows)
        except Exception as exc:
            logger.warning("셀러 FX 영향 분석 실패: %s", exc)
            load_error = "환율 영향 정보를 불러오지 못했어요. 잠시 뒤 새로고침해 주세요."
    else:
        analyzer = _get_fx_impact_analyzer()
        if analyzer:
            try:
                data = analyzer.detect_and_notify()
            except Exception as exc:
                logger.warning("FX 영향 분석 실패: %s", exc)
                load_error = "환율 영향 정보를 불러오지 못했어요. 잠시 뒤 새로고침해 주세요."

    return render_template(
        "pricing_fx_impact.html",
        page="pricing_fx_impact",
        fx_data=data,
        load_error=load_error,
    )


@bp.post("/pricing/fx-impact/reprice")
def pricing_fx_impact_reprice():
    if not _check_auth():
        return jsonify(ok=False, error="로그인이 필요해요."), 401
    if request.args.get("dry_run", "1") != "1":
        return jsonify(ok=False, error="환율 영향은 미리보기만 가능해요."), 409
    own_owner = _own_store_owner()
    if own_owner:
        try:
            from src.pricing.engine import PricingEngine, preview_result
            from . import own_competitors, own_fx_impact, own_pricing_rules as _opr
            rows = _opr.catalog_rows_for_seller(_seller_identities())
            impacted = own_fx_impact.analyze_for_rows(rows)["impacted"]
            sku_filter = {str(x.get("sku") or "") for x in impacted if x.get("sku")}
            engine = PricingEngine(
                store=_opr.OwnPricingRuleStore(own_owner),
                rows=lambda: rows,
                allow_competitors=True,
                competitor_monitor=own_competitors.OwnCompetitorMonitor(own_owner),
                allow_owner_sheets=False,
            )
            results = engine.evaluate(dry_run=True, product_filter=sku_filter)
            return jsonify(**preview_result(results), impacted=impacted)
        except Exception as exc:
            logger.warning("셀러 FX 미리보기 오류: %s", exc)
            return jsonify({"ok": False, "error": "환율 영향 저장소에 연결하지 못했어요. 잠시 뒤 다시 시도해 주세요."}), 503
    analyzer = _get_fx_impact_analyzer()
    if analyzer is None:
        return jsonify({"ok": False, "error": "지금은 환율 영향을 계산할 수 없어요. 잠시 뒤 다시 시도해 주세요."}), 503
    impacted = analyzer.impacted_products()
    sku_filter = {str(x.get("sku") or "") for x in impacted if x.get("sku")}
    try:
        from src.pricing.engine import PricingEngine, preview_result
        results = PricingEngine().evaluate(dry_run=True, product_filter=sku_filter)
        return jsonify(**preview_result(results), impacted=impacted)
    except Exception as exc:
        logger.warning("FX 일괄 재가격 오류: %s", exc)
        return jsonify({"ok": False, "error": "일괄 재가격 실행 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500


@bp.get("/pricing/history")
def pricing_history():
    """가격 변동 이력 페이지 (Phase 136)."""
    if not _check_auth():
        return redirect(url_for("seller_console.index"))

    sku = request.args.get("sku", "").strip()
    date_from = request.args.get("date_from", "").strip()
    date_to = request.args.get("date_to", "").strip()

    items = []
    try:
        from src.pricing.history_store import PriceHistoryStore
        store = PriceHistoryStore()
        items = store.list_history(
            sku=sku or None,
            date_from=date_from or None,
            date_to=date_to or None,
        )
    except Exception as exc:
        logger.warning("가격 이력 조회 실패: %s", exc)

    return render_template(
        "pricing_history.html",
        page="pricing_rules",
        items=items,
        filters={"sku": sku, "date_from": date_from, "date_to": date_to},
    )


@bp.post("/pricing/history/<history_id>/rollback")
def pricing_history_rollback(history_id: str):
    if not _check_auth():
        return jsonify(ok=False, error="로그인이 필요해요."), 401
    """가격 롤백 (Phase 136) — 이전 가격으로 복원.

    Response: {"ok": true, "new_history": {...}}
    """
    from flask import session as _session
    applied_by = _session.get("user_email") or _session.get("user_id") or "manual"

    try:
        from src.pricing.history_store import PriceHistoryStore
        store = PriceHistoryStore()
        new_item = store.rollback(history_id, applied_by=applied_by)
        if not new_item:
            return jsonify({"ok": False, "error": "이력을 찾을 수 없습니다."}), 404
        return jsonify(new_item), 409
    except Exception as exc:
        logger.warning("가격 롤백 오류: %s", exc)
        return jsonify({"ok": False, "error": "롤백 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500


# ---------------------------------------------------------------------------
# Phase 142 — 자동 리오더 + 할인 캠페인 라우트
# ---------------------------------------------------------------------------

def _unavailable_action(message):
    return jsonify(ok=False, error=message), 410


@bp.get("/inventory/reorder")
def inventory_reorder():
    return redirect("/seller/catalog")


@bp.post("/inventory/reorder/approve")
def inventory_reorder_approve():
    return _unavailable_action("재고 발주는 아직 연결되지 않았어요. 공급처에서 직접 발주하세요.")


@bp.get("/marketing/campaigns")
def marketing_campaigns():
    """할인 캠페인 관리 페이지 (Phase 142)."""
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.url))

    own_owner = _own_store_owner()
    try:
        from src.marketing.discount_campaign import DiscountCampaignEngine
        if own_owner:
            from . import own_pricing_rules as _opr
            engine = DiscountCampaignEngine(rows=_opr.catalog_rows_for_seller(_seller_identities()))
        else:
            engine = DiscountCampaignEngine()
        recommendations = engine.get_recommendations()
        enabled = os.getenv("DISCOUNT_CAMPAIGN_ENABLED", "0") == "1"
        max_pct = int(os.getenv("DISCOUNT_CAMPAIGN_MAX_PCT", "20"))
        margin_floor = int(os.getenv("DISCOUNT_CAMPAIGN_MARGIN_FLOOR_PCT", "10"))
    except Exception as exc:
        logger.warning("discount_campaign 로드 실패: %s", exc)
        from markupsafe import Markup
        return _render_seller_page(
            "할인 캠페인",
            Markup("<div class='pc-status pc-status-danger mb-3' role='alert' data-role='campaigns-load-error'>추천을 불러오지 못했어요. 잠시 뒤 새로고침해 주세요.</div>"),
            page="marketing_campaigns",
        )

    def _campaign_rows(items: list) -> str:
        from markupsafe import escape
        markets = {"coupang": "쿠팡", "smartstore": "스마트스토어"}
        rows = ""
        for c in items:
            margin_class = "text-success" if c.get("margin_pct_after", 0) >= margin_floor else "text-danger"
            rows += (
                f"<tr>"
                f"<td>{escape(c['sku'])}</td>"
                f"<td>{escape(c['title'])}</td>"
                f"<td>{escape(markets.get(c['market'], '확인 전'))}</td>"
                f"<td class='text-end'>{c['original_price_krw']:,}원</td>"
                f"<td class='text-center text-teal fw-bold'>{c['discount_pct']:.0f}%</td>"
                f"<td class='text-end fw-bold'>{c['discounted_price_krw']:,}원</td>"
                f"<td class='text-center {margin_class}'>{c['margin_pct_after']:.1f}%</td>"
                "<td><span class='pc-badge pc-badge-muted'>미리보기</span></td>"
                "</tr>"
            )
        return rows

    from markupsafe import Markup
    body = Markup(
        "<div class='d-flex flex-wrap gap-3 justify-content-between align-items-end mb-3'>"
        "<div>"
        "<div class='console-kpi-label mb-1'>가격 · 프로모션</div>"
        "<h1 class='h4 pc-serif mb-1'>할인가 미리보기</h1>"
        "<p class='text-muted small mb-0'>판매가는 바뀌지 않아요. 할인 뒤 배송비와 수수료를 뺀 마진을 먼저 확인해 보세요.</p>"
        "</div>"
        "</div>"
        "<hr class='pc-hairline mb-4'>"
        "<div class='pc-kpi-grid mb-4'>"
        f"<div class='pc-kpi-tile'><div class='pc-kpi-tile-k'>최대 할인율</div><div class='pc-kpi-tile-v'>{max_pct}%</div></div>"
        f"<div class='pc-kpi-tile'><div class='pc-kpi-tile-k'>최소 마진 기준</div><div class='pc-kpi-tile-v'>{margin_floor}%</div></div>"
        f"<div class='pc-kpi-tile'><div class='pc-kpi-tile-k'>미리보기 대상</div><div class='pc-kpi-tile-v'>{len(recommendations)}건</div></div>"
        "</div>"
        + (
            "<div class='pc-status pc-status-warning mb-3'>할인 추천은 아직 준비 중이에요. 열리면 이 화면에 추천 목록이 나타나요.</div>"
            if not enabled and not recommendations else (
                "<div class='op-card'>"
                + f"<div class='op-card-head'>추천 할인 목록 ({len(recommendations)}건)</div>"
                + (
                    "<div class='op-card-body'><div class='op-empty'><span>추천할 수 있는 상품이 없어요. 재고와 도착원가, 마켓별 수수료를 먼저 확인해 주세요.</span></div></div>"
                    if not recommendations else
                    f"<div class='op-card-body p-0'><div class='table-responsive'><table class='table table-hover table-sm mb-0 pc-swiss-table'>"
                    f"<thead><tr><th>상품 번호</th><th>상품명</th><th>마켓</th><th class='text-end'>기존 판매가</th><th class='text-center'>할인율</th><th class='text-end'>할인가</th><th class='text-center'>할인 후 마진</th><th>상태</th></tr></thead>"
                    f"<tbody>{_campaign_rows(recommendations)}</tbody></table></div></div>"
                )
                + "</div>"
            )
        )
    )

    return _render_seller_page("할인가 미리보기", body, page="marketing_campaigns")


@bp.post("/marketing/campaigns/approve")
def marketing_campaigns_approve():
    """캠페인 승인 (Phase 142)."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인 필요"}), 401

    own_owner = _own_store_owner()
    data = request.json or {}
    sku = data.get("sku", "")
    market = data.get("market", "")
    if not sku or not market:
        return jsonify({"ok": False, "error": "sku와 market을 제공하세요"}), 400

    try:
        from src.marketing.discount_campaign import DiscountCampaignEngine
        if own_owner:
            from . import own_pricing_rules as _opr
            engine = DiscountCampaignEngine(rows=_opr.catalog_rows_for_seller(_seller_identities()))
        else:
            engine = DiscountCampaignEngine()
        result = engine.approve_campaign(sku, market)
        return jsonify(result)
    except Exception as exc:
        logger.warning("campaign_approve 오류: %s", exc)
        if own_owner:
            return jsonify({"ok": False, "error": "할인가 미리보기 저장소에 연결하지 못했어요. 잠시 뒤 다시 시도해 주세요."}), 503
        return jsonify({"ok": False, "error": "처리 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500


# ---------------------------------------------------------------------------
# Phase 143: 소싱 파이프라인 — Watch CRUD + 후보 큐
# ---------------------------------------------------------------------------

@bp.get("/keywords")
def keyword_trends():
    """키워드/검색어 트렌드 대시보드 (Phase 160)."""
    if not _check_auth():
        return redirect(url_for("seller_console.index"))

    keywords = _parse_keywords(request.args.get("q"))
    context = _keyword_context(keywords)
    return render_template(
        "keywords.html",
        page="keywords",
        **context,
    )


@bp.get("/sourcing")
def sourcing_hub():
    """AI 소싱 허브 (Phase 160)."""
    if not _check_auth():
        return redirect(url_for("seller_console.index"))

    keyword = (request.args.get("keyword") or request.args.get("q") or "").strip()
    keyword_terms = _parse_keywords(keyword)
    keyword_context = _keyword_context(keyword_terms, include_shopping=False)

    discovery_candidates = []
    discovery_error = queue_error = False
    try:
        if not _owner_store_denied() or not _no_seller_identity():
            scout = _get_discovery_scout()
            discovery_candidates = scout.get_candidates(status=None)
            discovery_error = bool(getattr(scout, "load_failed", False))
    except Exception as exc:
        discovery_error = True
        logger.warning("발굴 후보 조회 실패: %s", type(exc).__name__)

    queue_candidates = []
    try:
        from src.sourcing.pipeline import get_candidate_queue
        queue_candidates = _owner_store_rows(lambda: get_candidate_queue().list_all(status=None))
    except Exception as exc:
        queue_error = True
        logger.warning("후보 큐 조회 실패: %s", type(exc).__name__)

    recommendations = _build_sourcing_recommendations(
        keyword=keyword,
        keyword_context=keyword_context,
        discovery_candidates=discovery_candidates,
        queue_candidates=queue_candidates,
    )

    # 소싱처 등록소 — 알파벳순 정렬 (Phase 162)
    registry_sources = []
    registry_error = False
    try:
        from src.seller_console.my_sources_store import list_sources
        registry_sources = _my_source_rows(list_sources)
        # v75 STEP2: 자가진단 결과(diag_json) 파싱해 카드에 부착(필드별 ○/× 표시용).
        for _s in registry_sources:
            _dj = (_s.get("diag_json") or "").strip()
            if _dj:
                try:
                    _s["diag"] = json.loads(_dj)
                except Exception:
                    _s["diag"] = None
    except Exception as exc:
        registry_error = True                                    # 못 읽은 것을 「0개」로 보이지 않는다
        logger.warning("소싱처 목록 조회 실패: %s", type(exc).__name__)

    # v12: 국내 베스트셀러(네이버 쇼핑 실데이터) + 소싱처 검색 딥링크 + 분석(실데이터/없으면 '데이터 없음')
    domestic_products: list[dict[str, Any]] = []
    domestic_enabled = False
    domestic_total: int | None = None
    try:
        from src.sourcing import naver_shopping
        domestic_enabled = naver_shopping.is_configured()
        if keyword and domestic_enabled:
            _res = naver_shopping.search_domestic(keyword, limit=12)
            domestic_products = _res.get("items") or []
            domestic_total = _res.get("total")
    except Exception as exc:
        logger.debug("국내 베스트셀러 조회 스킵: %s", exc)
    analysis = _build_sourcing_analysis(domestic_products, keyword_context, keyword,
                                        domestic_total=domestic_total)

    return render_template(
        "sourcing.html",
        page="sourcing",
        keyword=keyword,

        keyword_context=keyword_context,
        recommendations=recommendations,
        my_sources=registry_sources,
        registry_sources=registry_sources,
        discovery_error=discovery_error,
        queue_error=queue_error,
        registry_error=registry_error,
        domestic_products=domestic_products,
        domestic_enabled=domestic_enabled,
        sourcing_search_links=_sourcing_search_links(keyword),
        amazon_search_countries=_AMAZON_SEARCH_COUNTRIES,
        analysis=analysis,
        collect_url=(request.args.get("url") or "").strip(),
        notice=(request.args.get("notice") or "").strip(),
        admin_ok=_is_admin_user(),
    )


def _smartstore_account_dispatch(product_data, account):
    """P5 스마트스토어 실등록 — 계정(chezgoga/gocosmos)별 라우팅. 정직 실패.

    쿠팡 dispatch와 **같은 형태**(어댑터 4지점만 다르다). 이미지는 정규화 후 전달하고,
    SKU는 URL 식별자(#663)를 그대로 쓴다 — 마켓이 달라도 상품 식별은 같은 축이다.
    """
    from src.collectors.image_norm import normalize_image_urls
    from src.collectors.product_key import vendor_sku
    from src.uploaders.naver_uploader import NaverSmartStoreUploader

    from .upload_dispatcher import draft_url

    up = NaverSmartStoreUploader(account=account)
    if not (up.client_id and up.client_secret):
        return {"success": False,
                "error": "네이버 커머스 자격 미설정(NAVER_COMMERCE_CLIENT_ID/SECRET) — 등록 불가"}
    if not (up.ship_address_id and up.return_address_id):
        return {"success": False, "held": True,
                "error": (f"{account} 출고지/반품지 주소 ID 미설정 — 등록 중단. "
                          f"NAVER_{account.upper()}_SHIP_ADDRESS_ID / _RETURN_ADDRESS_ID 를 설정하세요.")}
    product = {
        "title": product_data.get("title_ko") or "상품",
        "price": int(product_data.get("sell_price_krw") or 0),
        "category_id": product_data.get("category_code") or "",   # 미상이면 업로더가 정본 기본 리프
        "sku": (product_data.get("sku")
                or vendor_sku(draft_url(product_data))),
        "description_html": (product_data.get("description_html")
                             or product_data.get("title_ko") or ""),
        "images": normalize_image_urls(product_data.get("images") or []),
        "brand": product_data.get("brand") or "",
    }
    return up.upload_product(product)


def _record_registration(entry: dict, marketplace: str = "coupang"):
    """등록 성공분 → 마켓 등록 대장(P4 반려감시 소스). PG 미가동이면 인메모리 폴백(정직 표기)."""
    from src.db import market_registrations_pg as REG
    return REG.record(entry.get("product_id"), marketplace=marketplace,
                      account=entry.get("account") or "", vendor_sku=entry.get("vendor_sku") or "",
                      title=entry.get("title") or "", source_url=entry.get("source_url") or "",
                      market_url=entry.get("market_url") or "",
                      owner_seller_id=_seller_id())     # 순찰 42: 반려감시가 주인 키로 조회한다


def _lookup_registration(sku: str, account: str, marketplace: str = "coupang"):
    """이미 등록된 건 조회(중복 등록 방지). 반려건이면 재제출 경로로 안내된다.

    **마켓별로 본다** — 같은 상품을 쿠팡과 스마트스토어에 각각 등록하는 것은 중복이 아니다.
    """
    from src.db import market_registrations_pg as REG
    return REG.find_by_vendor_sku(sku, marketplace=marketplace, account=account)


def _register_pipe_fx_map() -> dict:
    """통화→원화 환율 맵. 검수표와 **실등록이 같은 환율**을 쓰게 하는 단일 소스.

    카나리 8차 근원: 등록 라우트가 환율을 안 넘겨 원가 환산이 통째로 실패 → 판매가 0으로 전송됐다.
    통화별 실환율만 쓴다(EUR 상품에 USD 환율 = 임의 환산 → 금지). 조회 실패 시 빈 맵(환산 불가 정직).
    """
    try:
        from .data_aggregator import get_fx_rates
        fxd = get_fx_rates() or {}
    except Exception as exc:
        logger.debug("register-pipe fx 조회 스킵: %s", exc)
        return {}
    out = {}
    for cur, v in fxd.items():
        if not isinstance(cur, str) or not cur.isalpha():
            continue                                   # updated_at/is_mock/source 등 메타 제외
        raw = v.get("krw") if isinstance(v, dict) else v
        try:
            rate = float(raw)
        except (TypeError, ValueError):
            continue
        if rate > 0:
            out[cur.upper()] = rate
    return out


@bp.route("/sourcing/register-pipe", methods=["GET", "POST"])
def sourcing_register_pipe():
    """등록 파이프 P1: 소싱 URL 투입 → 수집·검증 → 검수표(등록 없음).

    서버 기존 자산 재사용 — 수집(`_collect_real_draft`)·번역(수집 내장)·blacklist 151·가격(÷0.618)·
    제목 정제. 파일럿 검수표와 동형. **등록은 이 화면에서 하지 않는다**(P3 카나리 게이트 예정).
    """
    if not _check_auth():
        return redirect(url_for("seller_console.index"))
    if not _viewer_shared():
        abort(403)                            # 순찰 43(오너 결정): 오너 도구 — 공유 사용자(오너·가족)만. 한국어 안내(Z9)

    review = None
    urls_text = ""
    if request.method == "POST":
        urls_text = (request.form.get("urls") or "").strip()
        raw_urls = [ln.strip() for ln in urls_text.splitlines() if ln.strip()]
        review = build_review_for_urls(raw_urls)

    # F24-1: 검수한 행들이 **모두 같은** 사업체를 가리킬 때만 미리 고른다.
    #   섞여 있으면 고르지 않는다 — 절반만 맞는 기본값은 틀린 기본값보다 찾기 어렵다.
    bizs = {r.get("default_business") for r in (review.get("review_pass") or [])
            if r.get("default_business")} if review else set()
    preferred_business = bizs.pop() if len(bizs) == 1 else ""
    # 사업체 → 마켓별 계정. 화면이 고른 마켓에 맞는 계정을 고르게 한다(축을 섞지 않는다).
    from src.pipeline.ops_snapshot import BUSINESSES
    business_accounts = {b["business"]: dict(b["accounts"]) for b in BUSINESSES}
    return render_template("register_pipe.html", page="sourcing", review=review,
                           urls_text=urls_text, preferred_business=preferred_business,
                           business_accounts=business_accounts, vendor_shown=_viewer_shared())


def _viewer_shared() -> bool:
    """순찰 42: 지금 보는 사람이 공유 사용자(오너·가족·서버 자신)인가 — 오너 쿠팡 판매자 번호 같은 계정 식별자는
    이 사람에게만 보인다. 판정은 마켓 키 격리와 같은 함수. 깨지면 False(닫는다)."""
    try:
        from .market_credentials import seller_is_shared
        return bool(seller_is_shared(_seller_id()))
    except Exception:                                            # noqa: BLE001
        return False


def build_review_for_urls(urls, *, cap: int = 50, rules: "dict | None" = None) -> dict:
    """소싱 URL 목록 → 검수표. **콘솔 화면과 모바일 API(M1-2)의 단일 배선**.

    환율·금지어·채널을 붙이는 이 조립을 두 곳에 쓰면 한쪽만 갱신된다 — 그래서 여기 한 곳뿐이다.
    수집은 기존 `_collect_real_draft`, 판정은 기존 `build_source_review`(둘 다 재구현 0).

    F24: 마진·배송비 상한은 **소싱 원칙 저장소**에서 온다(콘솔과 봇이 같은 표를 읽는다).
    안 주면 옛 상수가 그대로 선다 — 무회귀.
    """
    from src.pipeline.coupang_replicate import DEFAULT_MARGIN_RATE, load_blacklist85
    from src.pipeline.register_pipe import build_source_review

    if rules is None:
        from src.sourcing import rules as sourcing_rules
        rules = sourcing_rules.get(_seller_id())

    # 환율(원가 KRW 환산) — 통화별 실환율. 없으면 외화 원가는 '환산 불가' 정직 표기(가짜 환산 0).
    fx_map = _register_pipe_fx_map()
    bl = load_blacklist85()
    review = build_source_review(
        urls, collect_fn=_collect_real_draft,
        channel="woocommerce_multishop", blacklist=bl.get("terms"),
        fx_rates=fx_map, cap=cap,
        margin_rate=rules.get("target_margin_pct") or DEFAULT_MARGIN_RATE,
        ship_cost_max_pct=rules.get("ship_cost_max_pct"))
    review["fx_usd_krw"] = fx_map.get("USD")
    review["fx_rates"] = fx_map
    review["blacklist_count"] = bl.get("count", 0)
    return review


def _coupang_account_dispatch(product_data, account):
    """P3 쿠팡 실등록 dispatch — 계정별 자격(`_account_creds`)로 `CoupangUploader` 라우팅. 정직 실패."""
    from src.pipeline.coupang_replicate import _account_creds
    from src.uploaders.coupang_uploader import CoupangUploader
    from src.collectors.product_key import vendor_sku

    from .upload_dispatcher import draft_url
    ak, sk, vid = _account_creds(account)
    if not (ak and sk):
        from src.pipeline.coupang_replicate import account_cred_problem
        why = account_cred_problem(account)      # Z1: 서명 전에 막은 사유(섞인 쌍 등)면 그대로
        return {"success": False, "error": (f"{account} 쿠팡 키 사용 안 함 — {why}" if why
                                            else f"{account} 쿠팡 자격 미설정(env) — 등록 불가")}
    # P2: 계정별 출고지/반품지 env(COUPANG_GOGANE_*/COUPANG_WOOJOO_*) 라우팅 + 구매대행 통관(pccNeeded·고시).
    up = CoupangUploader(access_key=ak, secret_key=sk, vendor_id=vid,
                         account=account, overseas_purchased=True)
    cat = str(product_data.get("category_code") or "")
    product = {
        "title": product_data.get("title_ko") or "상품",
        "price": int(product_data.get("sell_price_krw") or 0),
        "original_price": int(product_data.get("sell_price_krw") or 0),
        # 정본: 카테고리는 쿠팡 예측이 1차. 매핑은 예측 실패 시 폴백일 뿐, 임의 기본값(76001)은 주지 않는다
        #   — 예측·매핑 둘 다 없으면 업로더가 등록을 중단한다(추측 전송 금지).
        "category_id": (up.CATEGORY_MAP.get(cat, "") if cat else ""),
        # 카나리 8차: URL 꼬리 40자(쿼리 파편) → **상품 식별자**(아마존 ASIN 등). 못 뽑으면 빈값 →
        #   업로더가 'SKU 추출 실패'로 등록 중단(쓰레기 값으로 카나리 태우지 않는다).
        "sku": (product_data.get("sku") or vendor_sku(draft_url(product_data))),
        # F39: 업로더가 **무엇을 찾으려 했는지**를 말하려면 원 주소가 있어야 한다
        #   (호스트별 기대값 — 타오바오 상품에 「아마존 ASIN 등」이라고 하지 않게).
        "url": draft_url(product_data),
        # 키 정정: 페이로드 contents는 `description_html`을 읽는다(구 `description`은 무시돼 상세 소실).
        "description_html": product_data.get("description_html") or product_data.get("title_ko") or "",
        "images": product_data.get("images") or [],
        "stock": 99,
        # 고시정보 실값(P3 카나리 반려 대응) — 제조자=브랜드 · 원산지=수집값(없으면 uploader가 등록 보류).
        "brand": product_data.get("brand") or "",
        "origin": product_data.get("origin") or "",
    }
    return up.upload_product(product)


# 멀티샵 등록 상태 — **draft**(파일럿과 동일 안전판·되돌림성). 오너가 env로 publish 전환.
WC_REGISTER_STATUS = (os.getenv("WC_REGISTER_STATUS", "draft").strip().lower()
                      if os.getenv("WC_REGISTER_STATUS", "").strip().lower()
                         in ("draft", "pending", "private", "publish") else "draft")


def _woocommerce_dispatch(product_data, account):
    """P5 멀티샵(WooCommerce) 실등록 dispatch — **기존 `UploadDispatcher` 재사용**(신규 구현 0).

    페이로드 모양은 v88-C 파일럿 `register_pilot_rows`와 **동일**하게 맞춘다(무재고 구매대행 모델:
    manage_stock=False · instock · simple). 등록 상태는 **draft**(파일럿과 같은 안전판 — 되돌림성).
    파일럿과 다른 점 하나: **sku를 실어 보낸다** — WC `upsert_product`가 SKU로 기존 상품을 찾아
    중복 POST 대신 갱신하고, 다음 실행의 중복 판정 근거가 된다(파일럿은 sku가 비어 그게 안 됐다).
    """
    dispatcher = _get_upload_dispatcher()
    if dispatcher is None:
        return {"success": False, "error": "업로드 디스패처 로드 실패 — 등록 불가"}
    # F40-b: 세 번째 경로도 **같은 빌더**를 지난다. 여긴 행이 없어(상위에서 이미 만든 값)
    #   빌더가 그대로 돌려주지만, **경로가 빌더를 지난다는 사실**이 계약의 모집단이다 —
    #   나중에 이 경로에 행이 붙으면 그때 자동으로 채워진다.
    from .upload_dispatcher import build_dispatch_payload, draft_url
    product_data = build_dispatch_payload(product_data, product_data.get("_row"))
    sku = str(product_data.get("sku") or "").strip()
    pd = {
        "title_ko": product_data.get("title_ko"),
        "sell_price_krw": int(product_data.get("sell_price_krw") or 0),
        "images": product_data.get("images") or [],
        "description_html": product_data.get("description_html") or "",
        "url": draft_url(product_data),
        "sku": sku,
        "brand": product_data.get("brand") or "",
        "category_code": product_data.get("category_code") or "",
        # 파일럿과 동형 안전판: draft 등록(공개 아님) · 무재고 구매대행.
        "status": WC_REGISTER_STATUS,
        "manage_stock": False,
        "stock_status": "instock",
        "product_type": "simple",
        # 비노출 메타 — 다음 실행·백필이 출처를 알 수 있게(파일럿 `_kgp_pilot_sid`와 같은 계열).
        "pilot_meta": [{"key": "_kgp_source_sku", "value": sku},
                       {"key": "_kgp_source_url", "value": draft_url(product_data)}],
    }
    try:
        dr = dispatcher.dispatch(pd, ["woocommerce"])
    except Exception as exc:
        return {"success": False, "error": f"멀티샵 등록 실패: {exc}"}
    wr = next((r for r in (getattr(dr, "results", None) or [])
               if getattr(r, "market", "") == "woocommerce"), None)
    if wr is None:
        return {"success": False, "error": "멀티샵 결과 없음(디스패처가 결과를 반환하지 않았습니다)"}
    if not getattr(wr, "success", False):
        return {"success": False, "error": (getattr(wr, "message", "") or "멀티샵 등록 실패"),
                "hint": getattr(wr, "hint", "") or ""}
    return {"success": True, "product_id": str(getattr(wr, "external_id", "") or sku),
            "url": getattr(wr, "external_url", "") or "", "sku": sku,
            "status": WC_REGISTER_STATUS}


def _woocommerce_lookup(sku, account):
    """멀티샵 중복 판정 — **대장 우선, 없으면 WC 실조회**(SKU).

    파일럿(v88-C) 47건은 **SKU 없이** 등록돼(실측: `to_collected` sku='') SKU 조회로는 안 잡힌다.
    그쪽 식별자는 `_kgp_pilot_sid`(쿠팡 sid)뿐이라 ASIN과 이어지지 않는다 — 백필 전까지 감지 불가.
    거짓 매칭(제목 유사도 등)으로 정상 등록을 막느니 **못 잡는다고 말한다**(정직).
    """
    known = _lookup_registration(sku, account, marketplace="woocommerce")
    if known and known.get("product_id"):
        return known
    if not str(sku or "").strip():
        return None
    try:
        from src.vendors import woocommerce_client as WC
        found = WC._find_by_sku(sku)
    except Exception as exc:                       # 조회 실패는 등록을 막지 않는다(가용성 우선·정직)
        logger.info("멀티샵 중복 조회 실패(등록은 계속): %s", exc)
        return None
    if not found:
        return None
    return {"product_id": str(found.get("id") or ""), "status": str(found.get("status") or ""),
            "source": "woocommerce", "sku": sku}


@bp.post("/sourcing/register-pipe/register")
def sourcing_register_pipe_register():
    """등록 파이프 P3: 검수 통과분 → **쿠팡 카나리 실등록**(승인 게이트·계정 라우팅·롤백 금지).

    기본 카나리 1건 — 육안 확인 후 `batch_ok=1&n=N`로 속행. 라이브 등록은 Render 전용(쿠팡 자격·릴레이).
    자격 미설정/미승인이면 정직 차단(가짜 성공 0). 비가역 방어 = 승인 게이트 + 카나리.
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    if not _viewer_shared():                  # 순찰 43: 오너 도구 — 공유 사용자(오너·가족)만
        return jsonify({"ok": False, "error": "이 계정에서는 볼 수 없는 화면이에요."}), 403
    from src.pipeline.register_pipe import register_source_rows

    from src.pipeline.register_adapters import get_adapter

    urls_text = (request.form.get("urls") or "").strip()
    raw_urls = [ln.strip() for ln in urls_text.splitlines() if ln.strip()]
    # P5: 마켓 선택(어댑터 인터페이스 첫 실증). 미지정이면 쿠팡(기존 동작 — 무회귀).
    market = (request.form.get("market") or "coupang").strip().lower()
    adapter = get_adapter(market)
    if adapter is None:
        return jsonify({"ok": False, "error": f"지원하지 않는 마켓입니다: {market}"}), 400
    _DEFAULT_ACCT = {"smartstore": "chezgoga", "woocommerce": "multishop"}
    _default_acct = _DEFAULT_ACCT.get(market, "gogane")
    account = (request.form.get("account") or _default_acct).strip().lower()
    batch_ok = (request.form.get("batch_ok") or "") in ("1", "true", "yes")
    try:
        n = int(request.form.get("n", 1))
    except (TypeError, ValueError):
        n = 1
    if not raw_urls:
        return jsonify({"ok": False, "error": "등록할 소싱 URL이 없습니다."}), 400

    # 검수표와 **같은 조립**을 쓴다 — 환율이 한쪽에만 붙으면 원가 환산이 실패해 판매가 0이
    #   전송된다(카나리 8차 근원). 그래서 배선을 두 벌 두지 않고 헬퍼 하나로 모았다.
    retry_checks = None
    if request.form.get("confirm_duplicate") == "1":
        retry_checks = request.form.get("registration_checks", type=json.loads)
        if (not isinstance(retry_checks, dict) or len(retry_checks) != 1
                or len(raw_urls) != 1 or batch_ok or market not in ("coupang", "smartstore")):
            return jsonify(ok=False, error="확인한 상품 한 건만 다시 등록해 주세요."), 400
    review = build_review_for_urls(raw_urls)
    passes = review.get("review_pass") or []
    if not passes:
        return jsonify({"ok": False, "error": "검수 통과 상품이 없습니다(취급제외/수집실패).",
                        "excluded": len(review.get("excluded") or []), "failed": len(review.get("failed") or [])}), 400

    result = register_source_rows(
        passes, dispatch_fn=lambda pd, acct: adapter.register(pd, acct),
        market=market, registration_checks=retry_checks,
        enrich_fn=lambda r: (_collect_real_draft(r.get("url")) or {}),
        account=account, n=n, batch_ok=batch_ok,
        # 대장·중복 방지는 **마켓별로** 판정한다(같은 상품을 쿠팡·스스에 각각 등록하는 건 정상).
        record_fn=lambda e: _record_registration(e, marketplace=market),
        # 멀티샵은 대장에 더해 **WC 실조회**까지(파일럿·수동 등록분 감지). 그 외는 대장 판정.
        lookup_fn=(_woocommerce_lookup if market == "woocommerce"
                   else (lambda sku, acct: _lookup_registration(sku, acct, marketplace=market))))
    result["market"] = market
    result["market_ko"] = adapter.market_ko
    status = 200 if result.get("ok") else 403
    return jsonify(result), status


def _reject_watch_queue(account: str, limit: int = 50, owners=None) -> dict:
    """P4 크론이 **지금 물고 있는** 감시 대상(등록 대장 status=submitted/unknown). 읽기 전용.

    ★ 왜 화면에 필요한가: 여태 이 목록은 **POST로 빈 폼을 제출해야만** 읽혔고, 그것도 쿠팡
      자격이 있어야 라이브 조회의 입력으로만 쓰였다. 자격이 없으면 오류 문구만 떠서
      **크론이 뭘 감시 중인지 볼 방법이 아예 없었다** — 감시가 블랙박스였다.
      대장을 읽는 건 쿠팡 API를 안 부른다(자격 무관·비용 0).
    """
    try:
        from src.db import market_registrations_pg as REG
        rows = REG.watch_queue(account=account, limit=int(limit), owners=owners) or []
        return {"connected": True, "note": "", "rows": rows}
    except Exception as exc:
        logger.warning("등록 대장 조회 실패: %s", exc)
        # 0건과 '못 읽음'을 구분한다 — 빈 목록을 찍으면 "감시 대상 없음"으로 오독된다.
        return {"connected": False, "note": "등록 대장을 읽지 못했습니다", "rows": []}


@bp.route("/sourcing/reject-watch", methods=["GET", "POST"])
def sourcing_reject_watch():
    """등록 파이프 P4: 반려감시 — 반려 상품 sid의 `/histories` comment로 3유형 자동 분류·처방·알림.

    **조회·분류·알림까지**(실행 없음). 처방 실행은 오너 승인 게이트(admin `/reject-watch/apply`) 뒤·비가역.
    반려 사유는 comment(상태 문구 아님 — 오독 지뢰). 라이브 조회는 Render 전용(쿠팡 자격). 자격 미설정=정직 안내.
    """
    if not _check_auth():
        return redirect(url_for("seller_console.index"))

    import os as _os
    from src.pipeline import reject_watch as RW
    from src.pipeline.coupang_replicate import _account_creds
    from src.uploaders.coupang_uploader import CoupangUploader

    scan = None
    account = (request.values.get("account") or "gogane").strip().lower()
    if account not in ("gogane", "woojoo") or not _viewer_shared():
        account = "gogane"                    # 순찰 42: 일반 셀러 = 자기 쿠팡 키 하나(오너 두 번째 계정은 없다)
    sids_text = ""
    from src.db import market_registrations_pg as _REG
    # 순찰 42: 내 줄만(공유 사용자 = 전부). 남의 등록 제목이 보이면 안 된다.
    watch = _reject_watch_queue(account, owners=_REG.owner_scope(_seller_identities()))
    approved = str(_os.getenv("REJECT_WATCH_APPROVED", "0")).lower() in ("1", "true", "yes")
    if request.method == "POST":
        sids_text = (request.form.get("sids") or "").strip()
        sids = [s.strip() for s in sids_text.replace(",", "\n").split() if s.strip()]
        from .market_credentials import job_market_env
        with job_market_env(_seller_id()):     # 순찰 42: 내 키로만 조회(공유 사용자 = 지금 그대로)
            ak, sk, vid = _account_creds(account)
            titles = {}
            if not sids:
                # 입력이 없으면 **등록 대장**에서 감시 대상을 채운다(위 화면에 뜬 그 목록과 같은 소스).
                sids = [q["sid"] for q in watch["rows"]]
                titles = {q["sid"]: q.get("title") or "" for q in watch["rows"]}
            if not sids:
                scan = {"error": ("감시 대상이 없습니다 — 등록 대장에 미확정 건이 없습니다. "
                                  "특정 상품을 보려면 sid를 직접 입력하세요(한 줄에 하나).")}
            elif not (ak and sk):
                scan = {"error": f"{account} 쿠팡 자격 미설정 — 라이브 조회 불가(Render 전용). 자격 설정 후 조회하세요."}
            else:
                up = CoupangUploader(access_key=ak, secret_key=sk, vendor_id=vid, account=account)
                items = [{"sid": s, "title": titles.get(s, ""), "account": account} for s in sids]
                scan = RW.scan_rejections(items, history_fn=lambda sid, acct: up.get_status_histories(sid))
                # 화면에는 그림 글자 없이(알림 글은 그대로 두고 화면용 한 줄만 바꾼다).
                scan = {**scan, "alert": RW.screen_alert(scan.get("alert"))}

    return render_template("reject_watch.html", page="sourcing", scan=scan, account=account,
                           sids_text=sids_text, approved=approved, kinds=RW.REJECTION_KINDS,
                           watch=watch, vendor_shown=_viewer_shared())


@bp.post("/sourcing/my-sources")
def sourcing_my_sources():
    """My Sources 추가/삭제/사용시각 갱신 (Phase 160)."""
    if not _check_auth():
        return redirect(url_for("seller_console.index"))

    action = (request.form.get("action") or "add").strip().lower()
    keyword = (request.form.get("keyword") or "").strip()
    domain = (request.form.get("domain") or request.form.get("url") or "").strip()
    notice = ""
    own = _own_sources_owner()
    try:
        from src.seller_console.my_sources_store import add_source, remove_source, touch_source
        if own:
            from . import own_sources
            touch_source = lambda _v: False                      # noqa: E731 — 셀러 목록에는 사용 시각이 없다
            remove_source = functools.partial(own_sources.remove, own)
            add_source = functools.partial(own_sources.add, own)
        if action == "remove":
            ok = remove_source(domain)
            notice = "소싱처를 삭제했습니다." if ok else "삭제할 소싱처를 찾지 못했습니다."
        elif action == "touch":
            ok = touch_source(domain)
            notice = "최근 사용 시각을 갱신했습니다." if ok else "소싱처를 찾지 못했습니다."
        else:
            item = add_source(
                domain,
                label=(request.form.get("label") or "").strip(),
                note=(request.form.get("note") or "").strip(),
            )
            if not own:                                          # 발굴 후보 시트는 오너 것이다
                _register_discovery_candidate_from_collection(item.get("domain", ""), keyword_hint=keyword)
            status = item.get("openness_status", "partial")
            if status == "restricted":
                notice = "소싱처로 저장했습니다. 다만 접근을 막아 둔 쇼핑몰이라 자동 수집이 어려울 수 있습니다."
            elif status == "partial":
                notice = "소싱처로 저장했습니다. 일부 정보만 자동으로 가져올 수 있습니다."
            else:
                notice = "소싱처로 저장했습니다. 상품 정보를 자동으로 가져올 수 있습니다."
    except ValueError as exc:
        notice = str(exc)
    except Exception as exc:
        logger.warning("My Sources 처리 실패: %s", exc)
        notice = "소싱처를 처리하는 중 오류가 발생했습니다. 잠시 후 다시 시도해 주세요."

    return redirect(
        url_for(
            "seller_console.sourcing_hub",
            keyword=keyword or None,
            notice=notice or None,
        )
    )


@bp.post("/sourcing/registry/add")
def sourcing_registry_add():
    """소싱처 등록소 — JSON API 등록 엔드포인트 (Phase 162).

    개방성 검증 후 소싱처로 등록, Discovery 후보 자동 연계.
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인 필요"}), 401

    data = request.get_json(force=True, silent=True) or {}
    value = (data.get("url") or data.get("domain") or "").strip()
    label = (data.get("label") or "").strip()
    note = (data.get("note") or "").strip()
    keyword = (data.get("keyword") or "").strip()

    if not value:
        return jsonify({"ok": False, "error": "URL 또는 도메인을 입력해 주세요."}), 400

    own = _own_sources_owner()
    try:
        if own:
            from . import own_sources
            entry = own_sources.add(own, value, label=label, note=note)
            return jsonify({"ok": True, **{k: entry[k] for k in ("domain", "label", "openness_status", "adapter_name",
                                                                "probe_detail", "is_large_platform")}})
        from src.seller_console.my_sources_store import add_source, probe_collectability, normalize_domain
        domain = normalize_domain(value)
        if not domain:
            return jsonify({"ok": False, "error": "도메인 형식이 올바르지 않습니다."}), 400

        # 개방성 프로빙
        probe = probe_collectability(value)
        entry = add_source(
            value,
            label=label,
            note=note,
            openness_status=probe["status"],
            adapter_name=probe["adapter_name"],
        )

        # Discovery 후보 자동 등록
        _register_discovery_candidate_from_collection(domain, keyword_hint=keyword)

        return jsonify({
            "ok": True,
            "domain": entry["domain"],
            "label": entry["label"],
            "openness_status": entry["openness_status"],
            "adapter_name": entry["adapter_name"],
            "probe_detail": probe.get("detail", ""),
            "is_large_platform": probe.get("is_large_platform", False),
        })
    except ValueError as exc:
        logger.debug("소싱처 등록 입력 오류: %s", exc)
        return jsonify({"ok": False, "error": str(exc) if own else "올바른 도메인 또는 URL을 입력해주세요."}), 400
    except Exception as exc:
        logger.warning("소싱처 등록 실패: %s", exc)
        return jsonify({"ok": False, "error": "소싱처 등록 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500


@bp.post("/sourcing/registry/<path:domain>/recollect")
def sourcing_registry_recollect(domain: str):
    """등록된 소싱처 재수집 트리거 (Phase 162)."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인 필요"}), 401

    from src.seller_console.my_sources_store import normalize_domain, update_last_collect
    clean_domain = normalize_domain(domain)
    if not clean_domain:
        return jsonify({"ok": False, "error": "올바르지 않은 도메인"}), 400

    try:
        from src.seller_console.collectors.dispatcher import collect
        url = f"https://{clean_domain}"
        result = collect(url)
        summary = result.title or ("수집 성공" if result.success else "수집 실패")
        if result.warnings:
            summary += f" (경고: {result.warnings[0]})"
        update_last_collect(clean_domain, summary[:200])
        return jsonify({
            "ok": True,
            "domain": clean_domain,
            "success": result.success,
            "title": result.title or "",
            "source": result.source or "",
            "summary": summary,
        })
    except Exception as exc:
        logger.warning("소싱처 재수집 실패 (%s): %s", domain, exc)
        update_last_collect(clean_domain, f"오류: {str(exc)[:100]}")
        return jsonify({"ok": False, "error": "재수집 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500


def _parse_history_extra(item: dict) -> dict:
    """수집 이력 항목의 extra_json을 dict로 파싱(실패 시 빈 dict)."""
    raw = item.get("extra_json") or item.get("extra") or ""
    if isinstance(raw, dict):
        return raw
    try:
        import json as _json
        parsed = _json.loads(raw) if raw else {}
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _check_source_change(item: dict) -> dict:
    """수집 상품 1건의 소싱처를 재확인해 가격/재고/옵션 변화를 판정한다.

    실 스크래핑(UniversalScraper)으로 현재 상태를 가져와 수집 당시 값과 비교.
    추출 불가(봇 차단/네트워크)면 가짜 변화 대신 '확인 불가'로 정직하게 처리한다.
    """
    url = (item.get("url") or "").strip()
    extra = _parse_history_extra(item)

    def _to_float(v):
        try:
            return float(str(v).replace(",", "").strip())
        except (TypeError, ValueError):
            return None

    base_price = _to_float(item.get("price")) or _to_float(extra.get("price_original")) or _to_float(extra.get("price"))
    base_options = extra.get("options") or {}

    result = {
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "current_price": None,
        "currency": item.get("currency") or extra.get("currency") or "",
        "in_stock": None,
        "change": "unknown",
        "summary": "확인 불가",
        "method": "",
    }
    if not url.startswith(("http://", "https://")):
        result["summary"] = "URL 없음 — 확인 불가"
        return result

    try:
        from src.collectors.universal_scraper import UniversalScraper
        sp = UniversalScraper().fetch(url)
    except Exception as exc:
        logger.warning("소싱처 변화 확인 실패(%s): %s", url[:80], exc)
        sp = None

    if sp is None or (getattr(sp, "price", None) is None and getattr(sp, "in_stock", None) is None):
        # 추출 불가 — 거짓 변화 금지(정직)
        result["summary"] = "확인 불가 (쇼핑몰이 자동 확인을 막았거나 연결이 끊겼어요)"
        return result

    cur_price = _to_float(getattr(sp, "price", None))
    in_stock = getattr(sp, "in_stock", None)
    cur_options = getattr(sp, "options", None) or {}
    result["current_price"] = cur_price
    result["in_stock"] = in_stock
    result["method"] = getattr(sp, "extraction_method", "") or ""
    if getattr(sp, "currency", None):
        result["currency"] = sp.currency

    changes = []
    if in_stock is False:
        changes.append("품절")
        result["change"] = "out_of_stock"
    if base_price is not None and cur_price is not None and abs(cur_price - base_price) >= 0.01:
        arrow = "▲" if cur_price > base_price else "▼"
        pct = ((cur_price - base_price) / base_price * 100) if base_price else 0
        changes.append(f"가격 {arrow} {base_price:g}→{cur_price:g} ({pct:+.0f}%)")
        if result["change"] != "out_of_stock":
            result["change"] = "price"
    # 옵션/사이즈 변경 감지(값 집합 비교)
    def _opt_values(opts):
        vals = set()
        if isinstance(opts, dict):
            for v in opts.values():
                if isinstance(v, (list, tuple)):
                    vals.update(str(x).strip() for x in v if str(x).strip())
        return vals
    base_set, cur_set = _opt_values(base_options), _opt_values(cur_options)
    if base_set and cur_set and base_set != cur_set:
        removed = base_set - cur_set
        if removed:
            changes.append("옵션/사이즈 일부 소진/변경")
            if result["change"] == "unknown":
                result["change"] = "options"

    if changes:
        result["summary"] = " · ".join(changes)
        if result["change"] == "unknown":
            result["change"] = "changed"
    else:
        result["change"] = "none"
        result["summary"] = "변화 없음"
    return result


def _persist_monitor_result(item_id: str, seller_id: str, item: dict, mon: dict) -> None:
    """변화 확인 결과를 수집 이력 extra_json에 저장(다음 방문 시 마지막 상태 표시)."""
    try:
        from . import collect_history_store
        import json as _json
        extra = _parse_history_extra(item)
        extra["monitor"] = mon
        collect_history_store.update(item_id, seller_id=seller_id, extra_json=_json.dumps(extra, ensure_ascii=False))
    except Exception as exc:
        logger.warning("모니터 결과 저장 실패(%s): %s", item_id, exc)


@bp.get("/sourcing/monitor")
def sourcing_monitor():
    """수집한 상품의 소싱처 변화(품절/가격/옵션) 모니터링 페이지."""
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.url))
    from . import collect_history_store
    items = collect_history_store.list_items(days=90, seller_id=_seller_id())
    rows = []
    for it in items:
        extra = _parse_history_extra(it)
        mon = extra.get("monitor") or {}
        # 기존 판매중지 경로와 같은 기준으로 마켓별 마지막 등록만 표시한다.
        uploads = {u["market"]: u for u in extra.get("uploaded") or []
                   if isinstance(u, dict) and isinstance(u.get("market"), str)}
        targets = []
        for market, record in uploads.items():
            base, _, account = market.partition(":")
            if base not in ("coupang", "smartstore"):
                continue
            number = (record.get("channel_product_no") if base == "smartstore" else None) or record.get("product_id")
            if not str(number or "").strip().isdigit():
                continue
            store = {"gogane": "고가네", "woojoo": "우주대행", "chezgoga": "셰고가",
                     "gocosmos": "고코스모스"}.get(account or record.get("account") or "", "")
            label = "쿠팡" if base == "coupang" else "스마트스토어"
            targets.append({"market": market, "label": f"{label} {store} · {number}", "target": _stop_target(record)})
        rows.append({
            "targets": targets,
            "id": it.get("id"),
            "title": it.get("title") or extra.get("title_ko") or extra.get("title") or "(제목 없음)",
            "url": it.get("url") or "",
            "domain": it.get("domain") or "",
            "image": it.get("image_url") or (extra.get("images") or [""])[0] if extra.get("images") else it.get("image_url") or "",
            "price": it.get("price") or extra.get("price_original") or "",
            "currency": it.get("currency") or extra.get("currency") or "",
            "monitor": mon,
        })
    return render_template("sourcing_monitor.html", rows=rows, total=len(rows))


@bp.post("/sourcing/monitor/check")
def sourcing_monitor_check():
    """수집 상품의 소싱처 변화 확인 (단건 또는 다건).

    Request: {"item_id": "..."} 또는 {"item_ids": [...]}
    Response: {"ok": true, "results": [{id, summary, change, current_price, in_stock, checked_at}]}
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    data = request.get_json(force=True, silent=True) or {}
    ids = data.get("item_ids")
    if not ids:
        single = data.get("item_id")
        ids = [single] if single else []
    ids = [str(i) for i in ids if i][:30]
    if not ids:
        return jsonify({"ok": False, "error": "확인할 항목이 없습니다."}), 400

    from . import collect_history_store
    sid = _seller_id()
    results = []
    for item_id in ids:
        item = collect_history_store.get(item_id, seller_ids=_seller_identities())
        if not item:
            results.append({"id": item_id, "ok": False, "summary": "항목을 찾을 수 없습니다."})
            continue
        mon = _check_source_change(item)
        _persist_monitor_result(item_id, sid, item, mon)
        results.append({"id": item_id, "ok": True, **mon, "checked_kst": _kst_filter(mon.get("checked_at"))})
    return jsonify({"ok": True, "results": results})


def _require_real_admin():
    """**진짜 관리자만.** 다른 사람의 UUID·건수·저장소 상태가 보이는 화면에 쓴다.

    F29 실측: `_sourcing_require_admin`은 이름과 달리 **로그인만** 확인한다(셀러 작업 화면용).
    F27에서 내가 그 가드로 `/admin/image-storage`를 막았고, 그래서 **로그인한 아무 셀러나**
    관리자 화면을 볼 수 있었다 — 이름을 믿고 고른 것이 구멍이었다.

    > 가드는 **이름이 아니라 하는 일**로 고른다.
    """
    if not session.get("user_id") and _AUTH_ENABLED:
        return redirect(url_for("auth.login", next=request.url))
    if not _is_admin_user():
        # F30-0: **왜 막혔는지** 보여 준다. 예전엔 한 줄뿐이라, 오너가 자기 화면에서
        #   막혔을 때 「어느 계정으로 들어와 있는지」를 알 길이 없었다(로그인이 갈린 게
        #   원인인데 화면은 그 말을 안 했다). user_id는 **앞 8자만** — 전체는 식별자다.
        _uid = str(session.get("user_id") or "")
        _mail = str(session.get("user_email") or "").strip()
        return (("관리자만 볼 수 있는 화면입니다. "
                 f"지금 로그인: {_mail or '(이메일 없음)'} · "
                 f"계정 {(_uid[:8] + '…') if _uid else '(없음)'}"), 403)
    return None


def _sourcing_require_admin():
    """소싱/등록/이미지 페이지 접근 가드.

    멀티유저 SaaS — 로그인한 셀러면 누구나 접근 가능(소싱 watches/후보 큐/등록 이력/
    이미지 큐는 셀러 작업 화면이라 관리자 전용이 아님). 과거엔 관리자 전용이라
    ADMIN_EMAILS 미설정 시 셀러가 403을 받아 좌측 메뉴가 '동작 안 함'으로 보였다.
    인증 강제(_AUTH_ENABLED)가 켜져 있을 때만 로그인을 요구하고, 그 외(테스트/오픈)는 통과.
    """
    if not _AUTH_ENABLED:
        return None
    if not session.get("user_id"):
        return redirect(url_for("auth.login", next=request.url))
    return None


@bp.get("/sourcing/watches")
def sourcing_watches():
    """소싱 검색 조건 목록 + 등록 페이지 (Phase 143)."""
    guard = _sourcing_require_admin()
    if guard is not None:
        return guard

    from src.sourcing.pipeline import get_watch_store
    store = get_watch_store()
    watches = store.list_all()
    from markupsafe import escape

    def _watch_rows(items):
        rows = ""
        for w in items:
            active_badge = (
                '<span class="badge bg-success">활성</span>'
                if w.active else
                '<span class="badge bg-secondary">비활성</span>'
            )
            last_checked = _kst_filter(w.last_checked_at) or "—"
            rows += (
                f"<tr>"
                f"<td><code>{w.watch_id}</code></td>"
                f"<td>{escape(w.platform)}</td>"
                f"<td>{escape(w.keyword)}</td>"
                f"<td>{escape(w.category or '-')}</td>"
                f"<td>{escape(w.currency)}</td>"
                f"<td>{int(w.min_price) if w.min_price else '-'} ~ {int(w.max_price) if w.max_price else '∞'}</td>"
                f"<td>{active_badge}</td>"
                f"<td>{last_checked}</td>"
                f"<td>"
                f"  <button class='btn btn-sm btn-outline-danger' onclick=\"deleteWatch('{w.watch_id}')\">삭제</button>"
                f"</td>"
                "</tr>"
            )
        return rows

    from markupsafe import Markup
    body = Markup(
        "<h4 class='mb-3'>소싱 검색 조건</h4>"
        "<p class='op-strip'>상품 검색은 아직 연결 전이에요. 지금은 검색 조건만 저장할 수 있어요.</p>"
        "<div class='row mb-4'>"
        "  <div class='col-md-6'>"
        "    <div class='card'>"
        "      <div class='card-header fw-bold'>검색 조건 저장</div>"
        "      <div class='card-body'>"
        "        <form id='watchForm'>"
        "          <div class='mb-2'>"
        "            <label class='form-label small'>플랫폼</label>"
        "            <select class='form-select form-select-sm' name='platform'>"
        "              <option value='rakuten'>라쿠텐</option>"
        "              <option value='amazon_jp'>아마존JP</option>"
        "              <option value='yahoo_shopping'>Yahoo Shopping</option>"
        "            </select>"
        "          </div>"
        "          <div class='mb-2'>"
        "            <label class='form-label small'>키워드 *</label>"
        "            <input type='text' class='form-control form-control-sm' name='keyword' placeholder='예: ユニクロ' required>"
        "          </div>"
        "          <div class='mb-2'>"
        "            <label class='form-label small'>카테고리</label>"
        "            <input type='text' class='form-control form-control-sm' name='category' placeholder='예: 패션'>"
        "          </div>"
        "          <div class='row mb-2'>"
        "            <div class='col'>"
        "              <label class='form-label small'>최소가 (JPY)</label>"
        "              <input type='number' class='form-control form-control-sm' name='min_price' value='0' min='0'>"
        "            </div>"
        "            <div class='col'>"
        "              <label class='form-label small'>최대가 (JPY, 0=제한없음)</label>"
        "              <input type='number' class='form-control form-control-sm' name='max_price' value='0' min='0'>"
        "            </div>"
        "          </div>"
        "          <button type='submit' class='btn btn-primary btn-sm'>검색 조건 저장</button>"
        "        </form>"
        "      </div>"
        "    </div>"
        "  </div>"
        "</div>"
        f"<h5>저장한 검색 조건 ({len(watches)}개)</h5>"
        + (
            "<div class='alert alert-info'>저장한 검색 조건가 없습니다.</div>"
            if not watches else
            "<div class='table-responsive'>"
            "<table class='table table-hover table-sm'>"
            "<thead><tr><th>ID</th><th>플랫폼</th><th>키워드</th><th>카테고리</th><th>통화</th><th>가격 범위</th><th>상태</th><th>마지막 체크</th><th>관리</th></tr></thead>"
            f"<tbody>{_watch_rows(watches)}</tbody></table></div>"
        )
        + "<div class='mt-3'><a href='/seller/sourcing/candidates' class='btn btn-outline-success btn-sm'>후보 목록 보기</a></div>"
        + """
<script>
function _watchToast(msg, type) {
  if (window.showGlobalToast) { showGlobalToast(msg, type || 'success'); return; }
  var el = document.getElementById('watchPageToast');
  var body = document.getElementById('watchPageToastMsg');
  if (!el || !body) return;
  body.textContent = msg;
  var map = {success:'bg-success',danger:'bg-danger',warning:'bg-warning text-dark'};
  el.className = 'toast text-white border-0 ' + (map[type] || 'bg-success');
  new bootstrap.Toast(el, {delay: 3500}).show();
}
document.getElementById('watchForm').addEventListener('submit', async function(e) {
    e.preventDefault();
    const fd = new FormData(e.target);
    const body = Object.fromEntries(fd.entries());
    body.min_price = parseFloat(body.min_price) || 0;
    body.max_price = parseFloat(body.max_price) || 0;
    const r = await fetch('/seller/sourcing/watches', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)});
    const d = await r.json();
    if(d.ok) { _watchToast('검색 조건 저장 완료: ' + d.watch_id, 'success'); setTimeout(() => location.reload(), 1200); }
    else { _watchToast('오류: ' + (d.error || '알 수 없음'), 'danger'); }
});
async function deleteWatch(wid) {
    if(!confirm('Watch를 삭제하시겠습니까?')) return;
    const r = await fetch('/seller/sourcing/watches/' + wid, {method:'DELETE'});
    const d = await r.json();
    if(d.ok) { location.reload(); }
    else { _watchToast('오류: ' + (d.error || '알 수 없음'), 'danger'); }
}
</script>
<div class='position-fixed bottom-0 end-0 p-3 pc-toast-stack' style='z-index:1100'>
  <div id='watchPageToast' class='toast' role='alert'>
    <div class='toast-header'><strong class='me-auto'>알림</strong>
    <button type='button' class='btn-close' data-bs-dismiss='toast'></button></div>
    <div class='toast-body' id='watchPageToastMsg'></div>
  </div>
</div>"""
    )

    return _render_seller_page("소싱 Watch", body, page="sourcing_watches")


@bp.post("/sourcing/watches")
def sourcing_watches_add():
    """검색 조건 저장 API (Phase 143)."""
    guard = _sourcing_require_admin()
    if guard is not None:
        return guard

    data = request.get_json(force=True, silent=True) or {}
    platform = (data.get("platform") or "").strip()
    keyword = (data.get("keyword") or "").strip()
    if not platform or not keyword:
        return jsonify({"ok": False, "error": "플랫폼과 키워드를 입력해 주세요."}), 400

    try:
        from src.sourcing.pipeline import get_watch_store
        store = get_watch_store()
        watch = store.add(
            platform=platform,
            keyword=keyword,
            category=data.get("category", ""),
            currency=data.get("currency", "JPY"),
            min_price=float(data.get("min_price", 0) or 0),
            max_price=float(data.get("max_price", 0) or 0),
        )
        return jsonify({"ok": True, "watch_id": watch.watch_id, "watch": watch.to_dict()})
    except ValueError as exc:
        logger.warning("sourcing_watches_add 입력 오류: %s", exc)
        return jsonify({"ok": False, "error": "입력값이 올바르지 않습니다"}), 400
    except Exception as exc:
        logger.warning("sourcing_watches_add 오류: %s", exc)
        return jsonify({"ok": False, "error": "처리 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500


@bp.delete("/sourcing/watches/<watch_id>")
def sourcing_watches_delete(watch_id: str):
    """Watch 삭제 API (Phase 143)."""
    guard = _sourcing_require_admin()
    if guard is not None:
        return guard

    from src.sourcing.pipeline import get_watch_store
    ok = get_watch_store().delete(watch_id)
    return jsonify({"ok": ok})


@bp.post("/sourcing/watches/<watch_id>/run")
def sourcing_watches_run(watch_id: str):
    """Watch 즉시 실행 — 발견 + 마진시뮬 + 큐 적재 (Phase 143)."""
    guard = _sourcing_require_admin()
    if guard is not None:
        return guard

    try:
        from src.sourcing.pipeline import run_watch_cycle
        result = run_watch_cycle(watch_id)
        if not result["connected"]:
            return jsonify(ok=False, error="상품 검색은 아직 연결 전이에요."), 503
        return jsonify({"ok": True, **result})
    except ValueError as exc:
        logger.debug("sourcing_watches_run ValueError: %s", exc)
        return jsonify({"ok": False, "error": "사용할 수 있는 검색 조건을 찾지 못했어요."}), 404
    except Exception as exc:
        logger.warning("sourcing_watches_run 오류: %s", exc)
        return jsonify({"ok": False, "error": "실행 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500


@bp.get("/sourcing/candidates")
def sourcing_candidates():
    """소싱 후보 큐 + 일괄 승인 페이지 (Phase 143)."""
    guard = _sourcing_require_admin()
    if guard is not None:
        return guard

    from src.sourcing.pipeline import get_candidate_queue
    queue = get_candidate_queue()
    status_filter = request.args.get("status", "pending")
    candidates = queue.list_all(status=status_filter)
    stats = queue.stats()
    from markupsafe import escape
    from src.listing.auto_publish import auto_publish_enabled
    can_publish = auto_publish_enabled()

    def _candidate_rows(items):
        rows = ""
        for c in items:
            margin_class = "text-success" if c.estimated_margin_pct >= 20 else ("text-warning" if c.estimated_margin_pct >= 15 else "text-danger")
            new_badge = '<span class="badge bg-info">신상품</span>' if c.is_new else ""
            disc_badge = f'<span class="badge bg-danger">{c.discount_pct:.0f}% 할인</span>' if c.is_discounted else ""
            status_colors = {"pending": "warning text-dark", "approved": "success", "rejected": "secondary", "listed": "primary"}
            status_color = status_colors.get(c.status, "secondary")
            rows += (
                f"<tr>"
                f"<td><small><code>{c.candidate_id}</code></small></td>"
                f"<td>{escape(c.platform)}</td>"
                f"<td>{escape(c.product_name[:30])} {new_badge}{disc_badge}</td>"
                f"<td class='text-end'>{escape(c.currency)} {c.source_price:,.0f}</td>"
                f"<td class='text-end'>₩{c.estimated_selling_price_krw:,.0f}</td>"
                f"<td class='text-center {margin_class} fw-bold'>{c.estimated_margin_pct:.1f}%</td>"
                f"<td><span class='badge bg-{status_color}'>{c.status}</span></td>"
                f"<td class='small'>{escape(_kst_filter(c.discovered_at))}</td>"
                f"<td>"
                + (
                    f"<button class='btn btn-sm btn-success me-1' onclick=\"approveCandidate('{c.candidate_id}')\">승인</button>"
                    f"<button class='btn btn-sm btn-outline-danger' onclick=\"rejectCandidate('{c.candidate_id}')\">거절</button>"
                    if c.status == "pending" else
                    f"<button class='btn btn-sm btn-outline-primary' onclick=\"publishCandidate('{c.candidate_id}')\">등록</button>"
                    if c.status == "approved" and can_publish else
                    "자동 등록은 아직 연결 전이에요." if c.status == "approved" else ""
                )
                + "</td>"
                "</tr>"
            )
        return rows

    from markupsafe import Markup
    stat_html = Markup(
        f"<div class='row mb-3'>"
        f"<div class='col'><div class='card text-center p-2'><div class='fs-4 fw-bold'>{stats['last_24h']}</div><small class='text-muted'>24h 후보</small></div></div>"
        f"<div class='col'><div class='card text-center p-2'><div class='fs-4 fw-bold text-warning'>{stats['pending']}</div><small class='text-muted'>승인 대기</small></div></div>"
        f"<div class='col'><div class='card text-center p-2'><div class='fs-4 fw-bold text-success'>{stats['approved']}</div><small class='text-muted'>승인됨</small></div></div>"
        f"<div class='col'><div class='card text-center p-2'><div class='fs-4 fw-bold text-primary'>{stats['listed']}</div><small class='text-muted'>등록됨</small></div></div>"
        f"<div class='col'><div class='card text-center p-2'><div class='fs-4 fw-bold'>{stats['avg_margin_pct']}%</div><small class='text-muted'>평균 마진</small></div></div>"
        f"</div>"
    )

    filter_tabs = Markup(
        "<div class='btn-group mb-3'>"
        + "".join(
            f"<a href='/seller/sourcing/candidates?status={s}' class='btn {'btn-primary' if status_filter == s else 'btn-outline-secondary'}'>{l}</a>"
            for s, l in [("pending", "대기"), ("approved", "승인"), ("rejected", "거절"), ("listed", "등록")]
        )
        + "</div>"
    )

    body = Markup(
        "<h4 class='mb-3'>소싱 후보</h4>"
    ) + (stat_html if stats.get("total") else "") + filter_tabs + Markup(
        (
            "<div class='op-strip'>상품 검색은 아직 연결 전이에요. 등록할 상품을 직접 수집해 주세요.</div>"
            if not candidates else
            "<div class='table-responsive'>"
            "<table class='table table-hover table-sm'>"
            "<thead><tr><th>ID</th><th>플랫폼</th><th>상품명</th><th class='text-end'>소싱가</th><th class='text-end'>예상판매가</th><th>마진</th><th>상태</th><th>발견</th><th>관리</th></tr></thead>"
            f"<tbody>{_candidate_rows(candidates)}</tbody></table></div>"
        )
        + "<div class='mt-3 d-flex gap-2'>"
        + "<a href='/seller/sourcing/watches' class='btn btn-outline-secondary'>검색 조건 목록</a>"
        + (
            f"<button class='btn btn-success btn-sm' onclick=\"bulkApprove()\">전체 승인 ({stats['pending']}건)</button>"
            if stats["pending"] > 0 else ""
        )
        + "</div>"
        + """
<script>
function _candidateToast(msg, type) {
  if (window.showGlobalToast) { showGlobalToast(msg, type || 'success'); return; }
  var el = document.getElementById('candidatePageToast');
  var body = document.getElementById('candidatePageToastMsg');
  if (!el || !body) return;
  body.textContent = msg;
  var map = {success:'bg-success',danger:'bg-danger',warning:'bg-warning text-dark'};
  el.className = 'toast text-white border-0 ' + (map[type] || 'bg-success');
  new bootstrap.Toast(el, {delay: 3500}).show();
}
async function approveCandidate(cid) {
    const r = await fetch('/seller/sourcing/candidates/' + cid + '/approve', {method:'POST'});
    const d = await r.json();
    if(d.ok) location.reload();
    else _candidateToast('오류: ' + (d.error || '알 수 없음'), 'danger');
}
function rejectCandidate(cid) {
    document.getElementById('candidateRejectId').value = cid;
    document.getElementById('candidateRejectReason').value = '';
    new bootstrap.Modal(document.getElementById('candidateRejectModal')).show();
    setTimeout(() => document.getElementById('candidateRejectReason')?.focus(), 120);
}
async function submitCandidateReject() {
    const cid = document.getElementById('candidateRejectId').value;
    const reason = document.getElementById('candidateRejectReason').value.trim();
    const r = await fetch('/seller/sourcing/candidates/' + cid + '/reject', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({reason})});
    const d = await r.json();
    if(d.ok) {
      bootstrap.Modal.getInstance(document.getElementById('candidateRejectModal'))?.hide();
      location.reload();
    }
    else _candidateToast('오류: ' + (d.error || '알 수 없음'), 'danger');
}
async function publishCandidate(cid) {
    if(!confirm('이 후보를 자동 등록하시겠습니까?')) return;
    const r = await fetch('/seller/sourcing/candidates/' + cid + '/publish', {method:'POST'});
    const d = await r.json();
    if(d.ok) { _candidateToast('등록 성공 ' + d.success_count + '곳, 실패 ' + d.fail_count + '곳', 'success'); setTimeout(() => location.reload(), 1200); }
    else { _candidateToast('등록 실패: ' + (d.error || '알 수 없음'), 'danger'); }
}
async function bulkApprove() {
    if(!confirm('모든 대기 후보를 승인하시겠습니까?')) return;
    const r = await fetch('/seller/sourcing/candidates/bulk-approve', {method:'POST'});
    const d = await r.json();
    if(!d.ok) { _candidateToast(d.error || '승인하지 못했어요.', 'danger'); return; }
    _candidateToast('승인 완료: ' + d.approved_count + '건', 'success');
    setTimeout(() => location.reload(), 1200);
}
</script>
<div class='position-fixed bottom-0 end-0 p-3 pc-toast-stack' style='z-index:1100'>
  <div id='candidatePageToast' class='toast' role='alert'>
    <div class='toast-header'><strong class='me-auto'>알림</strong>
    <button type='button' class='btn-close' data-bs-dismiss='toast'></button></div>
    <div class='toast-body' id='candidatePageToastMsg'></div>
  </div>
</div>
<div class='modal fade' id='candidateRejectModal' tabindex='-1' aria-hidden='true'>
  <div class='modal-dialog'>
    <div class='modal-content'>
      <div class='modal-header'>
        <h5 class='modal-title'>후보 거절</h5>
        <button type='button' class='btn-close' data-bs-dismiss='modal'></button>
      </div>
      <div class='modal-body'>
        <input type='hidden' id='candidateRejectId'>
        <label class='form-label' for='candidateRejectReason'>거절 사유 (선택)</label>
        <textarea id='candidateRejectReason' class='form-control' rows='3' placeholder='거절 사유를 입력하세요.'></textarea>
      </div>
      <div class='modal-footer'>
        <button type='button' class='btn btn-secondary' data-bs-dismiss='modal'>취소</button>
        <button type='button' class='btn btn-danger' onclick='submitCandidateReject()'>거절</button>
      </div>
    </div>
  </div>
</div>"""
    )

    return _render_seller_page("소싱 후보 큐", body, page="sourcing_candidates")


@bp.post("/sourcing/candidates/<candidate_id>/approve")
def sourcing_candidate_approve(candidate_id: str):
    """후보 승인 API (Phase 143)."""
    guard = _sourcing_require_admin()
    if guard is not None:
        return guard

    from src.sourcing.pipeline import get_candidate_queue
    c = get_candidate_queue().approve(candidate_id)
    if c is None:
        return jsonify({"ok": False, "error": "후보를 찾을 수 없습니다"}), 404
    return jsonify({"ok": True, "candidate": c.to_dict()})


@bp.post("/sourcing/candidates/<candidate_id>/reject")
def sourcing_candidate_reject(candidate_id: str):
    """후보 거절 API (Phase 143)."""
    guard = _sourcing_require_admin()
    if guard is not None:
        return guard

    data = request.get_json(force=True, silent=True) or {}
    reason = data.get("reason", "")
    from src.sourcing.pipeline import get_candidate_queue
    c = get_candidate_queue().reject(candidate_id, reason)
    if c is None:
        return jsonify({"ok": False, "error": "후보를 찾을 수 없습니다"}), 404
    return jsonify({"ok": True, "candidate": c.to_dict()})


@bp.post("/sourcing/candidates/bulk-approve")
def sourcing_candidates_bulk_approve():
    """대기 후보 일괄 승인 API (Phase 143)."""
    guard = _sourcing_require_admin()
    if guard is not None:
        return guard

    from src.sourcing.pipeline import get_candidate_queue
    queue = get_candidate_queue()
    pending = [c.candidate_id for c in queue.list_all(status="pending")]
    approved = queue.bulk_approve(pending)
    return jsonify({"ok": True, "approved_count": len(approved), "candidate_ids": [c.candidate_id for c in approved]})


@bp.post("/sourcing/candidates/<candidate_id>/publish")
def sourcing_candidate_publish(candidate_id: str):
    """승인된 후보 자동 등록 트리거 (Phase 143)."""
    guard = _sourcing_require_admin()
    if guard is not None:
        return guard

    from src.sourcing.pipeline import get_candidate_queue
    queue = get_candidate_queue()
    c = queue.get(candidate_id)
    if c is None:
        return jsonify({"ok": False, "error": "후보를 찾을 수 없습니다"}), 404
    if c.status not in ("approved", "pending"):
        return jsonify({"ok": False, "error": f"현재 상태 '{c.status}'에서는 등록할 수 없습니다"}), 400

    try:
        from src.listing.auto_publish import auto_publish
        result = auto_publish(c)
        if not result.get("auto_publish_enabled") or result.get("dry_run"):
            return jsonify({**result, "ok": False, "error": "자동 등록은 아직 연결 전이에요."}), 409
        if not result.get("success_count"):
            return jsonify({**result, "ok": False, "error": "등록된 마켓이 없어요. 등록 조건을 확인해 주세요."}), 422
        queue.mark_listed(candidate_id)
        return jsonify({**result, "ok": True})
    except Exception as exc:
        logger.warning("sourcing_candidate_publish 오류: %s", exc)
        return jsonify({"ok": False, "error": "등록 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500


# ---------------------------------------------------------------------------
# Phase 144: 등록 이력 (/seller/listing/history)
# ---------------------------------------------------------------------------

@bp.get("/listing/history")
def listing_history():
    """등록 이력 — 언제·어디에·무엇을 올렸고 결과가 어떤지(등록 기록 + 실패한 시도)."""
    guard = _sourcing_require_admin()
    if guard is not None:
        return guard
    from . import my_listings as ML

    store = (request.args.get("store") or "").strip()
    state = ML.norm_state(request.args.get("state"))
    search = (request.args.get("search") or "").strip()
    days = request.args.get("days", 30, type=int)
    days = days if days in (0, 7, 30, 90) else 30
    page_num = max(1, request.args.get("page", 1, type=int))
    shared = _shared_markets()
    rows, error_msg = [], ""
    try:
        rows = _my_listings(sheet=False) + ML.failures(_seller_identities(), shared=shared)
        rows.sort(key=lambda r: r["at"], reverse=True)
    except Exception as exc:
        logger.warning("등록 이력 읽기 실패: %s", exc)
        error_msg = "등록 기록을 읽지 못했어요. 잠시 뒤 새로고침해 주세요."

    scoped = ML.pick(rows, store=store, q=search, days=days)
    picked = ML.pick(scoped, state=state)
    pages = max(1, -(-len(picked) // 50))
    page_num = min(page_num, pages)
    filters = {"store": store, "state": state, "search": search, "days": days}
    tabs = ML.tabs(scoped) + [{"code": "failed", "name": "등록 실패", "n": sum(1 for r in scoped if r["bucket"] == "failed")}]
    for t in tabs:
        t["url"] = _query_url("/seller/listing/history", filters, state=t["code"])
    names = {r["store"]: r["store_name"] for r in rows}
    return render_template(
        "listing_history.html", page="listing_history", items=picked[(page_num - 1) * 50:page_num * 50], tabs=tabs,
        filters=filters, store_options=[{"code": k, "name": v} for k, v in sorted(names.items(), key=lambda x: x[1])],
        total=len(picked), any_rows=bool(rows), error_msg=error_msg, page_num=page_num, pages=pages,
        prev_url=_query_url("/seller/listing/history", filters, page=page_num - 1) if page_num > 1 else "",
        next_url=_query_url("/seller/listing/history", filters, page=page_num + 1) if page_num < pages else "",
    )


# ---------------------------------------------------------------------------
# Phase 144: 이미지 큐 (/seller/media/queue)
# ---------------------------------------------------------------------------

@bp.get("/media/queue")
def media_queue():
    """보강 대기·막힘 현황 (C-F13-2d).

    전엔 `queue_size: 0`이 **하드코딩**돼 있어 무엇을 하든 「대기 중 0건」이었다 —
    화면이 있는데 아무것도 말하지 않으면 그건 없는 것보다 나쁘다(믿고 안 보게 된다).
    이제 실제 보강 큐를 읽는다: 대기 · 막힘(사유) · 완료 · 서버 저장본 유무.
    """
    guard = _sourcing_require_admin()
    if guard is not None:
        return guard

    import json as _json
    from . import collect_history_store
    rows = []
    try:
        # 오너 긴급 11-14(전송량): 이 화면(enrich_axes + 표)이 읽는 칸만
        rows = collect_history_store.list_items(seller_ids=_seller_identities(), days=90, limit=500,
                                                extra_keys=_ENRICH_KEYS + ["title", "images_stored", "images_stored_note",
                                                                           "uncollected", "price_list", "price_final",
                                                                           "price_basis"])
    except Exception as exc:
        logger.warning("보강 현황 조회 실패: %s", exc)

    pending, blocked, done = [], [], []
    no_stored = 0
    for row in rows:
        try:
            ex = _json.loads(row.get("extra_json") or "{}") or {}
        except Exception:
            continue
        # C-F15-5: **원값을 믿지 않는다.** F14에서 목록·게이트·폴러 셋을 `enrich_axes`로 돌렸는데
        #   내가 F13에서 만든 이 화면을 빠뜨렸다 — 그래서 이미지 0장인 F11 잔재가 「완료」로 떴다
        #   (오너 실측: 폰 콘솔에서 완료 3 · 전부 이미지 0장). 같은 뿌리, **네 번째 화면**이다.
        from src.collectors.collect_status import enrich_axes as _eax
        _ax = _eax(ex)
        state = _ax["enrich_state"]
        if not state:
            continue
        entry = {
            "id": row.get("id"),
            "title": row.get("title") or ex.get("title") or "(제목 없음)",
            "url": row.get("url") or "",
            "gate_ready": _ax["gate_ready"],
            "images": _ax["images"],
            "images_stored": len(ex.get("images_stored") or []),
            "stored_note": ex.get("images_stored_note") or "",
            "attempts": int(ex.get("enrich_attempts") or 0),
            # F22: 상태코드는 셀러의 말이 아니다 — 사유는 한 자리(`humanize_block_reason`)를 거친다.
            "reason": _ax["reason"],
            "uncollected": ex.get("uncollected") or [],
            "price": ex.get("price") or "",
            "price_list": ex.get("price_list") or "",
            "price_final": ex.get("price_final") or "",
            "price_basis": ex.get("price_basis") or "",
        }
        if state == "blocked":
            blocked.append(entry)
        elif state == "pending":
            pending.append(entry)
        else:
            done.append(entry)
        if entry["images"] and not entry["images_stored"]:
            no_stored += 1

    from src.api.extension_api import ENRICH_MAX_ATTEMPTS
    return render_template(
        "media_queue.html", page="media_queue",
        pending=pending, blocked=blocked, done=done, no_stored=no_stored,
        max_attempts=ENRICH_MAX_ATTEMPTS,
        cdn_ready=bool(os.getenv("CLOUDINARY_CLOUD_NAME")),
    )


# ---------------------------------------------------------------------------
# Phase 144: 광고 캠페인 (/seller/ads/campaigns)
# ---------------------------------------------------------------------------

@bp.get("/ads/campaigns")
def ads_campaigns():
    return redirect("/seller/analytics")


@bp.post("/ads/recommend")
def ads_recommend():
    return _unavailable_action("자동 광고는 아직 연결되지 않았어요. 마켓에서 광고를 관리하세요.")


@bp.get("/ads/keywords")
def ads_keywords():
    return redirect("/seller/keywords")


@bp.get("/orders/auto")
def orders_auto():
    return redirect("/seller/orders")


@bp.post("/orders/auto/process")
def orders_auto_process():
    return _unavailable_action("자동 발주는 아직 연결되지 않았어요. 주문을 확인하고 공급처에서 직접 주문하세요.")


def _order_status_list(page, title, statuses):
    """주문 관리와 같은 계정 범위에서 읽고, 조회 실패와 빈 목록을 구분한다."""
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.path))

    svc = _get_order_sync_service()
    page_size = 50
    offset = max(0, request.args.get("offset", 0, type=int))
    try:
        rows = _filtered_orders(svc, {"status": ",".join(statuses)}) if svc else None
    except Exception:
        rows = None
    total = len(rows) if rows is not None else 0
    offset = min(offset // page_size, max(0, total - 1) // page_size) * page_size
    woo = _woo_label()
    order_market_labels = {
        "coupang": "쿠팡",
        "smartstore": "스마트스토어",
        "11st": "11번가",
        "elevenst": "11번가",
        "shopify": "쇼피파이",
        "kohganemultishop": woo,
        "woocommerce": woo,
    }
    from .orders.courier_shape import tracking_url
    return render_template(
        "order_status_list.html", page=page, title=title, statuses=statuses,
        orders=rows[offset:offset + page_size] if rows is not None else None,
        market_labels=order_market_labels, offset=offset, total=total, page_size=page_size,
        tracking_url=tracking_url,
    ), 503 if rows is None else 200


@bp.get("/shipping/tracking")
def shipping_tracking():
    return _order_status_list("shipping_tracking", "배송 중 주문", {"shipped": "배송 중"})


@bp.get("/returns/inbox")
def returns_inbox():
    return _order_status_list("returns_inbox", "반품·환불·교환", {
        "refund_requested": "환불 요청", "returned": "반품", "exchanged": "교환",
    })


@bp.post("/returns/bulk-approve")
def returns_bulk_approve():
    """반품/환불 일괄 승인 (선택된 요청 ID 목록).

    Request body: {"request_ids": ["RET-001", ...]}
    Response: {"ok": true, "approved_count": N, "results": [...]}
    """
    data = request.get_json(force=True, silent=True) or {}
    request_ids: list[str] = [str(x) for x in (data.get("request_ids") or []) if x]
    if not request_ids:
        return jsonify({"ok": False, "error": "승인할 요청 ID가 없습니다."}), 400

    results = []
    approved_count = 0
    try:
        from src.returns_automation.automation_manager import ReturnsAutomationManager
        mgr = ReturnsAutomationManager()
        for rid in request_ids:
            try:
                req_obj = mgr.approve(rid, notes="셀러 콘솔 일괄 승인")
                results.append({"request_id": rid, "ok": True, "status": req_obj.status.value if hasattr(req_obj.status, "value") else str(req_obj.status)})
                approved_count += 1
            except KeyError:
                results.append({"request_id": rid, "ok": False, "error": "요청을 찾을 수 없습니다."})
            except Exception as exc:
                logger.warning("returns_bulk_approve 항목 오류 %s: %s", rid, exc)
                results.append({"request_id": rid, "ok": False, "error": "처리 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."})
    except Exception as exc:
        logger.error("returns_bulk_approve 서비스 오류: %s", exc)
        return jsonify({"ok": False, "error": "서비스 준비 중입니다."}), 503

    return jsonify({"ok": True, "approved_count": approved_count, "results": results})


@bp.post("/returns/bulk-reject")
def returns_bulk_reject():
    """반품/환불 일괄 거부 (선택된 요청 ID 목록).

    Request body: {"request_ids": ["RET-001", ...], "notes": "사유"}
    Response: {"ok": true, "rejected_count": N, "results": [...]}
    """
    data = request.get_json(force=True, silent=True) or {}
    request_ids: list[str] = [str(x) for x in (data.get("request_ids") or []) if x]
    notes = str(data.get("notes") or "셀러 콘솔 일괄 거부")
    if not request_ids:
        return jsonify({"ok": False, "error": "거부할 요청 ID가 없습니다."}), 400

    results = []
    rejected_count = 0
    try:
        from src.returns_automation.automation_manager import ReturnsAutomationManager
        mgr = ReturnsAutomationManager()
        for rid in request_ids:
            try:
                req_obj = mgr.reject(rid, notes=notes)
                results.append({"request_id": rid, "ok": True, "status": req_obj.status.value if hasattr(req_obj.status, "value") else str(req_obj.status)})
                rejected_count += 1
            except KeyError:
                results.append({"request_id": rid, "ok": False, "error": "요청을 찾을 수 없습니다."})
            except Exception as exc:
                logger.warning("returns_bulk_reject 항목 오류 %s: %s", rid, exc)
                results.append({"request_id": rid, "ok": False, "error": "처리 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."})
    except Exception as exc:
        logger.error("returns_bulk_reject 서비스 오류: %s", exc)
        return jsonify({"ok": False, "error": "서비스 준비 중입니다."}), 503

    return jsonify({"ok": True, "rejected_count": rejected_count, "results": results})


@bp.post("/returns/<request_id>/partial-refund")
def returns_partial_refund(request_id: str):
    """반품 요청 개별 부분 환불 처리."""
    from decimal import Decimal, InvalidOperation

    data = request.get_json(force=True, silent=True) or {}
    raw_amount = data.get("amount_krw")
    reason = str(data.get("reason") or "").strip()
    try:
        amount = Decimal(str(raw_amount))
    except (InvalidOperation, TypeError, ValueError):
        return jsonify({"ok": False, "error": "올바른 환불 금액을 입력하세요."}), 400
    if amount <= 0:
        return jsonify({"ok": False, "error": "환불 금액은 0보다 커야 합니다."}), 400

    try:
        from src.returns_automation.automation_manager import ReturnsAutomationManager
        mgr = ReturnsAutomationManager()
    except Exception as exc:
        logger.error("returns_partial_refund 서비스 오류: %s", exc)
        return jsonify({"ok": False, "error": "서비스 준비 중입니다."}), 503

    req = mgr.get_request_object(request_id)
    if req is None:
        return jsonify({"ok": False, "error": "요청을 찾을 수 없습니다."}), 404

    try:
        result = mgr.process_partial_refund(request_id, amount, reason=reason)
        req = mgr.get_request_object(request_id) or req
        status_value = req.status.value if hasattr(req.status, "value") else str(req.status)
        return jsonify({"ok": True, "request_id": request_id, "refund_amount": str(amount), "status": status_value, "result": result})
    except Exception as exc:
        logger.warning("returns_partial_refund 처리 오류 %s: %s", request_id, exc)
        return jsonify({"ok": False, "error": "부분 환불 처리 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500


def _monthly_settlement(fmt):
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.url))
    from .orders.monthly import month_range, export
    from .net_profit import net_profit_summary, display_reason
    from .i18n import tr                       # 영어로 등록된 화면(/seller/settlement)의 영어 모드에서만 영어 — 내려받기 주소는 한국어 그대로
    try:
        month, filters = month_range(request.args.get("month"))
    except (ValueError, OverflowError):
        return Response(tr("정산 월을 연도와 월로 입력하세요."), status=400)
    try:
        orders = _filtered_orders(_get_order_sync_service(), filters)
        summary = net_profit_summary([o.to_dict() for o in orders])
    except Exception:
        logger.exception("장부 주문 조회 실패")
        return Response(tr("장부를 불러오지 못했습니다. 잠시 후 다시 시도하세요."), status=503)
    if fmt:
        data, mime = export(summary, fmt)
        return Response(data, mimetype=mime, headers={
            "Content-Disposition": f"attachment; filename=settlement-{month}.{fmt}"})
    return render_template("settlement.html", page="settlement", month=month, summary=summary, reason_text=display_reason)


@bp.get("/settlement")
def settlement_report():
    return _monthly_settlement(None)


@bp.get("/settlement/export.csv")
def settlement_export_csv():
    return _monthly_settlement("csv")


@bp.get("/settlement/export.xlsx")
def settlement_export_xlsx():
    return _monthly_settlement("xlsx")


# ---------------------------------------------------------------------------
# Phase 147 — 옴니채널 재고 동기화
# ---------------------------------------------------------------------------

@bp.get("/inventory/omni")
def inventory_omni():
    return redirect("/seller/catalog")


@bp.post("/inventory/omni/sync")
def inventory_omni_sync():
    return _unavailable_action("재고 동기화는 아직 연결되지 않았어요. 각 마켓에서 재고를 확인하세요.")


# ---------------------------------------------------------------------------
# Phase 147 — 푸시 알림 설정 (/me/notifications)
# ---------------------------------------------------------------------------

@bp.get("/me/notifications")
def me_notifications():
    return notifications()


@bp.post("/me/notifications/status")
def me_notifications_status():
    return _browser_subscription("status")


@bp.post("/me/notifications/subscribe")
def me_notifications_subscribe():
    return _browser_subscription("subscribe")


@bp.post("/me/notifications/unsubscribe")
def me_notifications_unsubscribe():
    return _browser_subscription("unsubscribe")


def _browser_subscription(action):
    """이 브라우저의 구독만 확인·저장·해제한다. 저장 실패를 성공으로 표시하지 않는다."""
    from src.notifications.web_push import PushSubscription, PushSubscriptionStore, vapid_configured

    if not _check_auth():
        return jsonify(ok=False, error=_me_say("로그인이 필요합니다.")), 401
    data = request.get_json(silent=True)
    sub = data.get("subscription", data) if isinstance(data, dict) else None
    endpoint = sub.get("endpoint") if isinstance(sub, dict) else None
    if not isinstance(endpoint, str) or not endpoint.startswith("https://"):
        return jsonify(ok=False, error=_me_say("이 브라우저의 구독 정보를 확인할 수 없어요.")), 400

    user_id = _seller_id()
    store = PushSubscriptionStore()

    def current():
        return next((s for s in store.list_all() if s.endpoint == endpoint), None)

    saved = current()
    if saved and saved.user_id != user_id:
        return jsonify(ok=False, error=_me_say("다른 계정에 연결된 브라우저예요. 해당 계정에서 먼저 꺼 주세요.")), 409
    if action == "status":
        return jsonify(ok=True, subscribed=saved is not None)
    if action == "unsubscribe":
        if saved:
            store.unsubscribe(endpoint)
        if current() is not None:
            return jsonify(ok=False, error=_me_say("구독 해제에 실패했어요. 잠시 후 다시 시도하세요.")), 503
        return jsonify(ok=True)

    keys = sub.get("keys")
    if not isinstance(keys, dict) or not all(isinstance(keys.get(k), str) and keys[k] for k in ("p256dh", "auth")):
        return jsonify(ok=False, error=_me_say("구독 정보가 부족해요. 브라우저에서 다시 켜 주세요.")), 400
    if not vapid_configured():
        return jsonify(ok=False, error=_me_say("브라우저 알림이 아직 연결되지 않았어요.")), 503
    store.subscribe(PushSubscription(user_id=user_id, endpoint=endpoint, p256dh=keys["p256dh"], auth=keys["auth"]))
    saved = current()
    if not saved or saved.user_id != user_id or saved.p256dh != keys["p256dh"] or saved.auth != keys["auth"]:
        return jsonify(ok=False, error=_me_say("구독을 저장하지 못했어요. 잠시 후 다시 시도하세요.")), 503
    return jsonify(ok=True)


@bp.post("/me/notifications/test")
def me_notifications_test():
    """전송할 수 없는 상태에서는 성공 응답을 보내지 않는다."""
    from src.notifications.web_push import PushSubscriptionStore, send_push, vapid_configured

    if not _check_auth():
        return jsonify(ok=False, error=_me_say("로그인이 필요합니다.")), 401
    if not vapid_configured():
        return jsonify(ok=False, error=_me_say("브라우저 알림이 아직 연결되지 않았어요.")), 503
    subs = PushSubscriptionStore().list_for_user(_seller_id())
    if not subs:
        return jsonify(ok=False, error=_me_say("구독 중인 기기가 없습니다."))
    sent = sum(send_push(s, title=_me_say("테스트 알림"), body=_me_say("고가브릿지 테스트 알림입니다.")) for s in subs)
    if not sent:
        return jsonify(ok=False, error=_me_say("알림을 보내지 못했어요. 브라우저 설정을 확인하세요.")), 503
    return jsonify(ok=True, message=_me_say("{total}대 중 {sent}대에 알림을 보냈어요.", total=len(subs), sent=sent))


# ---------------------------------------------------------------------------
# Phase 148 — B2B 도매 모드 (/seller/wholesale/*)
# ---------------------------------------------------------------------------

@bp.get("/wholesale/tiers")
def wholesale_tiers():
    return _owner_pool_gate() or redirect("/seller/catalog")


@bp.get("/wholesale/applications")
def wholesale_applications():
    return _owner_pool_gate() or redirect("/seller/catalog")


@bp.post("/wholesale/applications/<application_id>/approve")
@bp.post("/wholesale/applications/<application_id>/reject")
def wholesale_application_unavailable(application_id: str):
    return _owner_pool_gate(json_resp=True) or _unavailable_action("도매 신청 처리는 아직 연결되지 않았어요.")


@bp.get("/subscriptions")
def seller_subscriptions():
    return _owner_pool_gate() or redirect("/seller/billing")


@bp.get("/me/subscriptions")
def me_subscriptions():
    return redirect("/seller/billing")


@bp.post("/me/subscriptions/<subscription_id>/pause")
@bp.post("/me/subscriptions/<subscription_id>/resume")
@bp.post("/me/subscriptions/<subscription_id>/cancel")
@bp.post("/me/subscriptions/<subscription_id>/skip")
def me_subscription_unavailable(subscription_id: str):
    return _unavailable_action("상품 정기구독은 아직 연결되지 않았어요. 이용 요금은 요금제에서 확인하세요.")


# ---------------------------------------------------------------------------
# Phase 160 — 키워드 트렌드 대시보드
# ---------------------------------------------------------------------------

_PERIOD_LABELS = {
    "realtime": "실시간(시간별)",
    "day": "일별",
    "week": "주별",
    "month": "월별",
    "year": "년별",
}


@bp.post("/keywords/search")
def seller_keywords_search():
    """키워드 트렌드 검색 API (JSON) — Phase 160."""
    if not _check_auth():
        return jsonify(ok=False, error="로그인이 필요해요."), 401
    data = request.get_json(silent=True) or {}
    keywords = data.get("keywords", []) if isinstance(data, dict) else []
    if isinstance(keywords, str):
        keywords = _parse_keywords(keywords)
    if not isinstance(keywords, list) or not all(isinstance(k, str) for k in keywords):
        return jsonify(ok=False, error="검색어를 확인해 주세요."), 400
    period = "month"
    try:
        from src.ads.keyword_optimizer import get_keyword_trends
        metrics = get_keyword_trends(keywords, period)
        return jsonify({"ok": True, "metrics": metrics, "period": period})
    except Exception as exc:
        logger.warning("키워드 검색 API 오류: %s", exc)
        return jsonify({"ok": False, "error": "키워드 조회 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500


# ---------------------------------------------------------------------------
# Phase 160 — AI 소싱 허브 추가 API
# ---------------------------------------------------------------------------


@bp.post("/sourcing/recommend")
def seller_sourcing_recommend():
    """AI 소싱 후보 추천 API (JSON) — Phase 160."""
    data = request.get_json(force=True, silent=True) or {}
    keyword = (data.get("keyword") or "").strip()
    if not keyword:
        return jsonify({"ok": False, "error": "keyword가 필요합니다."}), 400
    try:
        keyword_context = _keyword_context([keyword], include_shopping=False)
        recs = _build_sourcing_recommendations(keyword=keyword, keyword_context=keyword_context)
        return jsonify({"ok": True, "recommendations": recs})
    except Exception as exc:
        logger.warning("소싱 추천 API 오류: %s", exc)
        return jsonify({"ok": False, "error": "소싱 추천 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500


@bp.post("/sourcing/collect")
def seller_sourcing_collect():
    """원클릭 범용 수집 API (JSON) — Phase 160.

    JSON body: {"url": "https://..."}
    신규 도메인 → Discovery candidates에 자동 등록.
    """
    data = request.get_json(force=True, silent=True) or {}
    url = (data.get("url") or "").strip()
    if not url:
        return jsonify({"ok": False, "error": "url이 필요합니다."}), 400

    try:
        from src.seller_console.collectors.dispatcher import collect
        result = collect(url)
    except Exception as exc:
        logger.warning("범용 수집 실패: %s", exc)
        return jsonify({"ok": False, "error": "수집 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500

    # 신규 도메인 → Discovery candidates 자동 등록
    try:
        from urllib.parse import urlparse
        domain = urlparse(url).netloc.lower()
        if domain.startswith("www."):
            domain = domain[4:]
        if domain:
            _get_discovery_scout().add_candidate(domain, source_keyword="manual_collect")
    except Exception as exc:
        logger.debug("Discovery 후보 자동 등록 실패(무시): %s", exc)

    if result and result.ok:
        return jsonify({
            "ok": True,
            "title": result.title or "",
            "price": str(result.price) if result.price else "",
            "image_url": result.image_url or "",
            "preview_url": f"/seller/collect/preview-result?url={url}",
        })
    else:
        msg = getattr(result, "error", "수집 결과를 가져오지 못했습니다.")
        return jsonify({"ok": False, "error": msg}), 400


@bp.get("/sourcing/collect")
def seller_sourcing_collect_get():
    """GET /seller/sourcing/collect?url=... — URL 수집 후 미리보기로 리다이렉트 (Phase 160)."""
    url = (request.args.get("url") or request.args.get("domain", "")).strip()
    if not url:
        return redirect("/seller/sourcing")
    if not url.startswith(("http://", "https://")):
        url = f"https://{url}"
    # Validate URL before redirecting to prevent open redirect via injected schemes
    from urllib.parse import urlparse, urlencode
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return redirect("/seller/sourcing")
    safe_url = urlencode({"url": url})
    return redirect(f"/seller/manual-collect?{safe_url}")


# ---------------------------------------------------------------------------
# Phase 160 — My Sources CRUD
# ---------------------------------------------------------------------------


@bp.post("/sourcing/my-sources/add")
def sourcing_my_sources_add():
    """My Sources 즐겨찾기 추가 (Phase 160)."""
    data = request.get_json(force=True, silent=True) or {}
    domain = (data.get("domain") or "").strip()
    label = (data.get("label") or "").strip()
    url_example = (data.get("url_example") or "").strip()
    if not domain:
        return jsonify({"ok": False, "error": "domain이 필요합니다."}), 400
    own = _own_sources_owner()
    try:
        if own:
            from . import own_sources
            mine = own_sources.add(own, domain, label=label)
            return jsonify({"ok": True, "domain": mine["domain"], "label": mine["label"]})
        from src.seller_console.my_sources_store import MySourcesStore
        entry = MySourcesStore().add(domain=domain, label=label, url_example=url_example)
        return jsonify({"ok": True, "domain": entry.domain, "label": entry.label})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        logger.warning("My Sources 추가 실패: %s", exc)
        return jsonify({"ok": False, "error": "즐겨찾기 추가 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500


@bp.post("/sourcing/my-sources/diagnose")
def sourcing_my_sources_diagnose():
    """v75 STEP2: 등록 소싱처 자가진단 — 상품 예시 URL 1곳을 서버가 읽어 필드별 ○/× 진단 후 카드에 저장.

    정직: 봇 차단/실패는 status=blocked로 표기(확장 진단 안내). 3핵심(제목·가격·이미지) 미달=partial(수동
    보완 필요) — 등록/수집은 차단하지 않는다. 확장 자가진단(v54) 결과를 직접 보낼 수도 있다(scraped 전달 시).
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    data = request.get_json(force=True, silent=True) or {}
    domain = (data.get("domain") or "").strip()
    example_url = (data.get("url") or data.get("example_url") or "").strip()
    try:
        from src.seller_console.my_sources_store import (
            diag_from_scraped, diagnose_source_fields, save_diagnosis, normalize_domain,
        )
        if isinstance(data.get("scraped"), dict):
            # 확장(브라우저 DOM) 자가진단 결과 직접 반영 — 봇 차단 사이트도 진단 가능.
            diag = diag_from_scraped(data["scraped"])
            diag["status"] = "ok" if diag["core3_ok"] else "partial"
            diag["url"] = example_url
        else:
            diag = diagnose_source_fields(example_url)
        dom = domain or normalize_domain(example_url)
        if dom and diag.get("fields"):
            save_diagnosis(dom, diag)
        return jsonify({"ok": True, "domain": dom, "diag": diag})
    except Exception as exc:
        logger.warning("My Sources 진단 실패: %s", exc)
        return jsonify({"ok": False, "error": "진단 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500


@bp.post("/sourcing/my-sources/remove")
def sourcing_my_sources_remove():
    """My Sources 즐겨찾기 삭제 (Phase 160)."""
    data = request.get_json(force=True, silent=True) or {}
    domain = (data.get("domain") or "").strip()
    if not domain:
        return jsonify({"ok": False, "error": "domain이 필요합니다."}), 400
    own = _own_sources_owner()
    try:
        if own:
            from . import own_sources
            return jsonify({"ok": own_sources.remove(own, domain)})
        from src.seller_console.my_sources_store import MySourcesStore
        ok = MySourcesStore().remove(domain)
        return jsonify({"ok": ok})
    except Exception as exc:
        logger.warning("My Sources 삭제 실패: %s", exc)
        return jsonify({"ok": False, "error": "즐겨찾기 삭제 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500


@bp.get("/sourcing/my-sources")
def sourcing_my_sources_list():
    """My Sources 진입(화면) + 목록 API(JSON, format=json) — Phase 160."""
    wants_json = (request.args.get("format") or "").strip().lower() == "json"
    if not wants_json:
        return redirect(
            url_for(
                "seller_console.sourcing_hub",
                notice="자사몰·소규모 브랜드몰 등 원하는 몰을 직접 등록하세요.",
                _anchor="registryDomainInput",
            )
        )
    own = _own_sources_owner()
    try:
        if own:
            from . import own_sources
            return jsonify({"ok": True, "sources": own_sources.rows(own)})
        from src.seller_console.my_sources_store import MySourcesStore
        entries = [e.to_dict() for e in MySourcesStore().list()]
        return jsonify({"ok": True, "sources": entries})
    except Exception as exc:
        logger.warning("My Sources 목록 조회 실패: %s", exc)
        return jsonify({"ok": False, "error": "즐겨찾기 목록 조회 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."}), 500


# ---------------------------------------------------------------------------
# D1: 이미지 내 텍스트 번역 — 관리자 벤치 + 수동 번역
# ---------------------------------------------------------------------------
# 원칙(D0): 원본 `images`는 **영구 보존**, 번역본은 `images_ko`에 **장별 상태**로.
#   등록 흐름은 **아직 손대지 않는다**(D2) — 지금은 "번역해 보고 눈으로 고르는" 단계다.

#: 벤치 픽스처 — 오너가 지목한 두 상품(타오바오 상품번호)과 장수.
BENCH_FIXTURES = (
    ("617129397971", 5, "SPORTLINK — 로고 + 큰 중문 + 빨간 주의문(어려운 쪽)"),
    ("946378497679", 5, "슬리퍼 — 텍스트 적음(쉬운 쪽)"),
)
BENCH_DETAIL_PAGES = 2      # 텍스트 밀도 높은 상세 이미지


def _bench_fixture_rows() -> list:
    """픽스처 12장을 모은다. **없으면 없다고 말한다**(빈 자리를 지어내지 않는다).

    서버 저장본(`images_stored`)이 있으면 그걸 쓰고, 없으면 원본 URL을 쓴다 —
    공급사는 URL로도 받는다(`Url` 파라미터).
    """
    from src.collectors.share_text import canonical_item_url
    out = []
    for item_no, want, note in BENCH_FIXTURES:
        row = None
        try:
            from . import collect_history_store
            row = collect_history_store.find_by_product_key(
                canonical_item_url(item_no), seller_ids=_seller_identities())
        except Exception as exc:
            logger.warning("[벤치] 픽스처 조회 실패(%s): %s", item_no, exc)
        if not row:
            out.append({"item_no": item_no, "note": note, "missing": "수집 이력에 없음",
                        "images": []})
            continue
        ex = {}
        try:
            ex = json.loads(row.get("extra_json") or "{}") or {}
        except Exception:
            ex = {}
        stored = [u for u in (ex.get("images_stored") or []) if u]
        originals = [u for u in (ex.get("images") or []) if u]
        pool = stored or originals
        details = [u for u in (ex.get("detail_images") or []) if u]
        picked = [{"url": u, "kind": "상품"} for u in pool[:want]]
        # 상세 이미지는 **텍스트가 빽빽한 쪽**을 보려고 넣는다. 없으면 없다고 적는다.
        for u in details[:BENCH_DETAIL_PAGES]:
            picked.append({"url": u, "kind": "상세"})
        out.append({
            "item_no": item_no, "note": note, "item_id": row.get("id"),
            "title": row.get("title") or "", "images": picked,
            "source": "서버 저장본" if stored else "원본 URL",
            "missing": "" if len(picked) >= want else f"이미지 {want}장 중 {len(pool)}장만 있음",
            "detail_missing": "" if details else "상세 이미지 없음",
        })
    return out


@bp.get("/admin/image-storage")
def image_storage_diag():
    """F27-4: **이미지 저장소 진단** — 오너가 Render 로그 없이 본다.

    실측(2026-09-16): 번역 탭이 깨진 아이콘만 보여 줬고, 왜 그런지는 서버 로그에만 있었다.
    **로그를 회수시키지 않는다** — 화면이 말해야 한다.

    보여 주는 것: 항목별 장마다 **바이트 유무 · CDN 주소 · 백필 사유 · 외부 HEAD 결과**.
    env는 **이름과 존재 여부만** — 값은 절대 내보내지 않는다.
    """
    guard = _require_real_admin()
    if guard is not None:
        return guard

    from src.services import image_cdn_backfill as bf
    from src.services import image_reachability as reach
    from src.services import image_translate_store as store
    from src.db import image_ko_blobs_pg as blobs
    from . import collect_history_store

    # 외부 확인은 **눌렀을 때만** 한다 — 화면을 열 때마다 나가면 그게 곧 왕복 비용이다.
    probe = (request.args.get("probe") or "") == "1"

    rows = []
    # F30-1: **돈은 나갔는데 저장을 못 한 장**을 따로 센다. 장당 과금이라 이 숫자가
    #   곧 손실이고, 「실패 N건」에 섞여 버리면 아무도 크기를 모른다.
    paid_lost = 0
    try:
        items = collect_history_store.list_items(seller_ids=_seller_identities(),
                                                 days=90, limit=200)
    except Exception as exc:
        logger.warning("[저장소 진단] 목록 조회 실패: %s", exc)
        items = []

    for it in items:
        try:
            ex = json.loads(it.get("extra_json") or "{}") or {}
        except Exception:
            continue
        for _k in ("images_ko", "detail_images_ko", "sku_images_ko"):
            for _e in (ex.get(_k) or []):
                # 공급사는 답했고(과금) 우리가 못 뒀다 — `NotStored`가 그 자리다.
                if isinstance(_e, dict) and _e.get("error_class") == "NotStored":
                    paid_lost += 1
        # F34-2b: 순회 대상은 **등록에 나가는 집합**이다. 예전엔 `images_ko`가 있는 항목만
        #   보고, 그 안에서도 번역본이 있는 장만 봤다 — 그래서 **번역된 적 없는 상세 원본**은
        #   진단 표에 행 자체가 없었다(오너 실측: 상세 행 0 · 남은 장 0 · 그런데 등록은 막힘).
        #   저장소를 순회하면 저장소에 없는 장은 영원히 안 보인다.
        live = blobs.status_for_item(it.get("id") or "") or {}
        pages = []
        for p in store.outbound_pages(ex, item_id=it.get("id") or ""):
            kind = p["kind"]
            blob = live.get((kind, p["idx"])) or {}
            # F34-2: 초안이 아직 우리 주소를 가리키는 장 — 진단은 「대기 0」인데
            #   등록에선 막히던 자리다. 세는 표가 갈렸다는 사실을 **화면이 말한다.**
            _entry = next((e for e in (ex.get(store.keys_of(kind)[1]) or [])
                           if isinstance(e, dict) and int(e.get("idx", -1)) == p["idx"]), {})
            _drifted = bool(str(_entry.get("url") or "").startswith(
                ("/seller/", "/admin/", "/api/")) and blob.get("cdn_url"))
            page = {
                "kind": kind, "idx": p["idx"],
                "drifted": _drifted,
                "url": p["url"],                     # **등록에 나갈 그 주소**
                "source": p["source"],
                "outward": p["outward"],             # 마켓이 가져갈 수 있나
                "origin_cdn": p.get("origin_cdn") or "",
                "in_store": bool(blob),              # False = 저장소에 행이 없다
                "bytes": int(blob.get("bytes") or 0),
                "cdn_url": str(blob.get("cdn_url") or "") or (p.get("origin_cdn") or ""),
                "cdn_at": str(blob.get("cdn_at") or ""),
                "cdn_error": str(blob.get("cdn_error") or ""),
                "gone": bool(p.get("gone")),
                "use": p["use"],
                "reach": None,
            }
            if probe and page["outward"] and page["url"]:
                page["reach"] = reach.check_one(page["url"])
            pages.append(page)
        if pages:
            rows.append({"id": it.get("id"), "title": it.get("title") or "",
                         "pages": pages,
                         # 「남은 장」의 분모도 같은 집합이다.
                         "blocked": sum(1 for p in pages if not p["outward"])})

    # env는 **이름과 존재 여부만**. 값은 진단에도 안 나온다.
    env_names = ("CLOUDINARY_CLOUD_NAME", "CLOUDINARY_API_KEY", "CLOUDINARY_API_SECRET")
    env_state = [{"name": n, "set": bool(os.getenv(n))} for n in env_names]

    return render_template(
        "image_storage_diag.html", page="media_queue",
        rows=rows, probed=probe,
        backend=store.storage_backend(),
        cdn_ready=bf.cdn_ready(),
        env_state=env_state,
        # F34-2b: 「남은 장」의 분모를 **등록에 나가는 집합**으로 바꾼다. 예전엔
        #   `pending_cdn`(= blob 표에서 cdn_url이 빈 행)이라, 번역된 적 없는 원본은
        #   분모에 없었다 — 그래서 0인데 등록은 막혔다.
        pending=sum(r["blocked"] for r in rows),
        pending_blobs=len(blobs.pending_cdn(limit=500)),
        # F30-2: **왜 저장이 안 됐는지**를 화면이 말한다 — 연결·표 존재·마지막 쓰기 오류 원문.
        #   「오너 캡처 1장이 답」이 되려면 이만큼은 있어야 한다.
        db=blobs.probe(),
        paid_lost=paid_lost,
    )


@bp.post("/admin/image-storage/backfill")
def image_storage_backfill_now():
    """진단 화면에서 백필을 **지금** 돌린다 — 배포를 기다리지 않게.

    F34-2b: 번역본(blob)뿐 아니라 **번역 안 된 원본**도 올린다.
    등록에 나가는 장은 **전부** 마켓이 가져갈 수 있는 주소여야 한다.
    """
    guard = _require_real_admin()
    if guard is not None:
        return guard
    from src.services import image_cdn_backfill as bf
    from . import collect_history_store

    out = bf.run()
    try:
        items = collect_history_store.list_items(seller_ids=_seller_identities(),
                                                 days=90, limit=200)
    except Exception as exc:
        logger.warning("[CDN 백필] 목록 조회 실패: %s", exc)
        items = []
    orig = bf.run_originals(items)
    out["originals"] = orig
    # 합계는 **둘을 더한 값**이다 — 한쪽만 세면 화면이 또 반쪽을 말한다.
    out["uploaded"] = int(out.get("uploaded") or 0) + int(orig.get("uploaded") or 0)
    out["failed"] = int(out.get("failed") or 0) + int(orig.get("failed") or 0)
    out["results"] = list(out.get("results") or []) + list(orig.get("results") or [])
    if not out.get("ok") and orig.get("ok"):
        out["ok"] = True
    # F34-2c 실측(오너 2026-09-20): 결과가 「상세 1번째 · 올림」 ×3이라 **어느 상품인지 알 수 없었다.**
    #   `item_id`는 실려 있었지만 사람이 읽는 이름이 아니다. 제목 앞 20자를 붙인다.
    _titles = {str(it.get("id") or ""): str(it.get("title") or "") for it in items}
    for _r in out.get("results") or []:
        _t = _titles.get(str(_r.get("item_id") or ""), "")
        _r["title"] = _t[:20]
    return jsonify(out)


@bp.get("/admin/image-translate-bench")
def image_translate_bench():
    """공급사 품질을 **눈으로** 재는 자리(관리자 전용).

    스키마 비교로는 「배경 복원이 자연스러운가」를 알 수 없다 — 그건 봐야 안다.
    """
    if not _check_auth():
        return redirect(url_for("auth.login", next=request.url))
    if not _is_admin_user():
        return redirect(url_for("seller_console.dashboard"))

    from src.services import image_translate_tencent as tc
    from src.db import image_translate_usage_pg as usage

    run_id = (request.args.get("run") or "").strip()
    run = {}
    try:
        run = usage.get_run(run_id) if run_id else {}
    except Exception as exc:
        logger.warning("[벤치] 실행 조회 실패: %s", exc)
    try:
        runs, totals = usage.list_runs(20), usage.daily_totals(14)
    except Exception as exc:
        logger.warning("[벤치] 목록·집계 실패: %s", exc)
        runs, totals = [], []

    # F33: 축 다섯(A~E)과, 이 실행의 **장×축 표**를 같이 넘긴다.
    from src.services import image_bench_axes as axesmod
    grid = _bench_grid(run)
    return render_template(
        "image_translate_bench.html", page="admin",
        vendor_status=tc.status(), fixtures=_bench_fixture_rows(),
        run=run, runs=runs, totals=totals,
        score_axes=BENCH_SCORE_AXES,
        f33_axes=axesmod.AXES, f33_human=axesmod.HUMAN_AXES,
        grid=grid,
    )


def _bench_axes_for(axesmod, auto: dict, cells: dict, prefix: str, idx: int,
                    missing: str) -> dict:
    """한 후보 줄의 축 칸 — 자동 축은 판정기 값, 사람 축은 `<prefix><idx>:<축>` 칸."""
    out = {}
    for key, _label, kind, _hint in axesmod.AXES:
        if kind == "auto":
            out[key] = (auto or {}).get(key) or {"score": None, "reason": missing}
        else:
            v = cells.get(f"{prefix}{idx}:{key}")
            out[key] = {"score": v, "reason": "" if v in (0, 1) else "사람이 아직 안 찍음"}
    return out


def _bench_grid(run: dict) -> dict:
    """한 실행의 **장×축 표**. 빈칸을 만들지 않는다 — 못 잰 칸엔 「측정 불가」와 사유가 있다."""
    from src.services import image_bench_axes as axesmod
    from src.services.image_translate_bench import pick_candidates
    results = (run or {}).get("results") or []
    cells = ((run or {}).get("scores") or {}).get("cells") or {}
    names = [n for n, _l in axesmod.CANDIDATES]
    pages = []
    for r in results:
        idx = int(r.get("idx") or 0)
        row = {"idx": idx, "kind": r.get("kind", ""), "original": r.get("original", ""),
               "url": r.get("url", ""), "status": r.get("status", ""),
               "ms": r.get("ms"), "lines": r.get("lines") or [],
               "box_hints": r.get("box_hints") or [],
               # D3-3b: 우리 3단계 렌더본(있으면). 없으면 빈 dict — 화면이 칸을 비운다.
               "d3": r.get("d3") or {},
               # D3-5 ①: gen_remove 렌더본(있으면).
               "d3g": r.get("d3g") or {}}
        row["axes"] = _bench_axes_for(axesmod, r.get("axes") or {}, cells, "", idx, "결과 없음")
        # ★ D3-4 ⑤ — D3 열도 **A·B·D는 자동**이다. D3-5 ②로 **F**도 자동으로 붙었다
        #   (지운 결과에서 잰다 — 텐센트 줄의 F는 측정 불가).
        row["d3_axes"] = _bench_axes_for(axesmod, row["d3"].get("axes"), cells, "d3:", idx,
                                         "D3 결과 없음")
        row["d3g_axes"] = _bench_axes_for(axesmod, row["d3g"].get("axes"), cells, "d3g:", idx,
                                          "gen_remove 결과 없음")
        # ★ D3-5 ③ — 장별 제안. **저장된 제안이 없으면 지금 다시 계산한다**(옛 실행도 표가 찬다).
        suggested = r.get("pick") or axesmod.pick_best(pick_candidates(r))
        override = cells.get(f"pick:{idx}")
        row["pick"] = {
            "suggested": suggested.get("pick", ""),
            "reason": suggested.get("reason", ""),
            "scores": suggested.get("scores") or {},
            "common": suggested.get("common") or [],
            # 사람이 뒤집었으면 **그게 등록본**이다. 제안은 제안이다.
            "override": override if override in names else "",
            "chosen": override if override in names else suggested.get("pick", ""),
        }
        pages.append(row)
    # 모드는 실행 행에 없으면 **결과 줄에서** 읽는다(저장 모양이 바뀌어도 표가 안 빈다).
    mode = (run or {}).get("mode")
    if mode is None and results:
        mode = results[0].get("mode")
    # D3-3b 장당 원가 — **잰 것만 센다.**
    #   텐센트는 장당 1콜(우리는 그 응답을 다시 쓸 뿐 두 번 부르지 않는다).
    #   LLM은 줄마다 1콜이고, **토큰은 못 잰다** — 번역 체인이 공급사 `usage`를 안 내준다.
    #   추정해서 적으면 그건 지어낸 숫자다.
    d3_pages = [p for p in pages if p.get("d3")]
    g_pages = [p for p in pages if p.get("d3g")]
    # D3-5 ① — Cloudinary 청구. **모르는 장이 하나라도 있으면 합계를 단정하지 않는다.**
    g_tx = [p["d3g"].get("cloud_tx") for p in g_pages]
    known_tx = [t for t in g_tx if isinstance(t, (int, float))]
    unknown_tx = len(g_tx) - len(known_tx)
    cost = {
        "pages": len(d3_pages),
        "tencent_calls": len(d3_pages),
        "llm_calls": sum(int((p["d3"].get("llm") or {}).get("calls") or 0) for p in d3_pages),
        "llm_chars": sum(int((p["d3"].get("llm") or {}).get("chars") or 0) for p in d3_pages),
        "llm_errors": sum(int((p["d3"].get("llm") or {}).get("errors") or 0) for p in d3_pages),
        "tokens": None,
        "tokens_note": "토큰 수는 번역 체인이 공급사 usage를 내주지 않아 재지 못했습니다",
        "gen_remove_pages": len(g_pages),
        "cloud_tx": sum(known_tx),
        "cloud_credits": round(sum(known_tx) / 1000, 4),
        "cloud_unknown": unknown_tx,
        "cloud_note": ("gen_remove 1회 = 50 tx + 파생본 1 tx(문서 「Effects with special counts」), "
                       "1 크레딧 = 1,000 tx(문서 「Credits」)"),
        "gen_remove_fallbacks": sum(1 for p in g_pages
                                    if p["d3g"].get("inpainter") and
                                    p["d3g"].get("inpainter") != "gen_remove"),
    }
    return {"mode": mode, "pages": pages,
            "summary": axesmod.summarize(pages),
            "has_d3": bool(d3_pages),
            "has_d3g": bool(g_pages),
            "candidates": axesmod.CANDIDATES,
            "d3_cost": cost,
            "filled": sum(1 for p in pages for k in p["axes"]
                          if p["axes"][k].get("score") in (0, 1)),
            "cells_total": len(pages) * len(axesmod.AXES)}


#: 채점 5축 — D0에서 정한 그대로(화면과 저장이 같은 목록을 쓴다).
BENCH_SCORE_AXES = (
    ("accuracy", "번역 정확도", "뜻이 맞나. 상품명·스펙 숫자가 살아 있나"),
    ("inpaint", "배경 복원", "글자 지운 자리가 자연스럽나(번짐·잔상·색 끊김)"),
    ("typography", "폰트/정렬", "한국어가 칸에 맞나. 줄바꿈·잘림·겹침"),
    ("logo", "로고·워터마크 보존", "브랜드 로고를 번역·삭제하지 않았나"),
    ("banned", "금칙어 발생", "번역문에 쿠팡 금칙어가 생겼나"),
)


@bp.post("/collect/payload-preview")
def collect_payload_preview():
    """F40-c 등록 페이로드 미리보기 — **관리자만 · 전송 0회**.

    같은 증상(`뽑힌 값: ''`)을 네 번 고쳤다. 매번 로그로 되짚는 동안 카나리가 멈춰 있었다.
    이 화면이 **좌표를 준다**: 주소 후보 전부(어디서 왔는지·상품번호가 나오는지),
    `draft_url`이 고른 값, `vendor_sku` 결과, 실패면 **등록이 낼 바로 그 문장**.

    ★ 등록이 쓰는 **그 함수**(`build_dispatch_payload`)를 부른다 — 미리보기와 실제가
    갈리면 미리보기는 거짓말이다(계약이 둘의 sku가 같은지 잰다).
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    if not _is_admin_user():
        return jsonify({"ok": False, "error": "관리자 전용입니다."}), 403
    data = request.get_json(silent=True) or {}
    product_data = data.get("product") or {}
    item = _get_owned_item(str(data.get("item_id") or "")) or None
    try:
        from .upload_dispatcher import payload_diagnosis
        return jsonify({"ok": True, **payload_diagnosis(product_data, item)})
    except Exception as exc:
        logger.warning("[등록] 페이로드 미리보기 실패: %s", exc)
        return jsonify({"ok": False, "error": "미리보기를 만들지 못했습니다."}), 500


@bp.post("/admin/courier-detect")
def admin_courier_detect():
    """F44-p·F44-b 택배사 판별 프로브 — **키는 서버에 있고, 오너는 송장번호만 넣는다.**

    오너 규칙(2026-09-21): **외부 키가 필요한 측정은 키가 있는 곳에서 돌린다.**
    CC 환경으로 키를 옮기지 않는다 — 측정을 이리로 옮긴다.

    응답에 **공급사 원문**이 실린다(F41 규율): 빈 후보가 「못 찾음」인지 「쿼터 소진」인지
    「키 오류」인지 구분하려면 원문이 있어야 한다.

    F44-b: 공급사가 17TRACK으로 바뀌었고 **판별이 쿼터를 쓴다** — 응답에 남은 칸과
    이번에 쓴 칸이 함께 실린다.
    """
    if not _check_auth() or not _is_admin_user():
        return jsonify({"ok": False, "error": "관리자 전용입니다."}), 403
    data = request.get_json(silent=True) or request.form or {}
    text = str(data.get("numbers") or "").strip()
    if not text:
        return jsonify({"ok": False, "error": "송장번호를 한 줄에 하나씩 넣어 주세요."}), 400

    from src.seller_console.orders import courier_detect as probe
    try:
        result = probe.probe(text)
    except Exception as exc:
        logger.warning("[택배사 판별] 실패: %s", exc)
        return jsonify({"ok": False, "error": "판별 중 오류가 발생했습니다."}), 500
    result["sentence"] = probe.verdict_sentence(result)
    # F44-b 오너 지시 — **남은 쿼터를 화면에 적는다.** 못 읽었으면 못 읽었다고 적는다.
    result["quota_sentence"] = probe.quota_sentence(result.get("quota"), result.get("spent"))
    return jsonify(result), (200 if result.get("ok") else 503)


def bench_run_id(mode: int, render_d3: bool = False, gen_remove: bool = False) -> str:
    """실행 이름표 — **모드와 D3 여부가 이름에 산다.**

    두 실행을 나중에 표에서 짝지어야 하는데, 이름이 같으면 무엇이 무엇인지 갈린다.
    (예: `bench-20260921-101500-m0-d3`, gen_remove까지면 `-d3g`)
    """
    tail = ("-d3g" if gen_remove else "-d3") if render_d3 else ""
    return datetime.now(timezone.utc).strftime(f"bench-%Y%m%d-%H%M%S-m{int(mode)}" + tail)


@bp.post("/admin/image-translate-bench/run")
def image_translate_bench_run():
    """픽스처 12장 — **접수만** 하고 202. 실제 실행은 요청 밖에서 돈다.

    F25 실측: 초당 1장이 계정 한도라 12장이면 15초가 넘는다. 응답 안에서 돌리면
    워커를 그만큼 잡는다(F22와 같은 자리). 화면이 `GET ?run=<id>`로 진행을 본다.

    **재시도는 초당 한도 1회뿐** — 장당 과금이라 조용한 재시도는 조용한 청구다.
    """
    if not _check_auth() or not _is_admin_user():
        return jsonify({"ok": False, "error": "관리자 전용입니다."}), 403

    from src.services import image_translate_tencent as tc
    if not tc.is_configured():
        return jsonify({"ok": False, "error": "공급사 미연결",
                        "status": tc.status()}), 503

    data = request.get_json(silent=True) or request.form or {}
    # F33: `mode`(0=pro / 1=lite)와 **대상 상품 하나**를 받는다. 같은 장을 두 번 돌려
    #   모드를 나란히 세우는 것이 이 트랙의 전부다 — 두 모드를 한 실행에 섞지 않는다
    #   (초당 1장 한도를 어기고, 표에서 무엇이 무엇인지도 갈리지 않는다).
    mode = 1 if str(data.get("mode") or "0").strip() == "1" else 0
    # D3-3b: 같은 텐센트 호출 한 번으로 **우리 3단계 렌더본**을 함께 만든다(장당 과금 불변).
    #   결과는 벤치 저장소(kind="d3")에만 둔다 — 등록·번역 경로는 쳐다보지 않는다.
    render_d3 = str(data.get("render") or "").strip() in ("1", "true", "on")
    # D3-5 ①: gen_remove는 **크레딧을 쓴다**(장당 51 tx) — 따로 켠다. D3 없이 켜면 무시.
    gen_remove = render_d3 and str(data.get("gen_remove") or "").strip() in ("1", "true", "on")
    only = str(data.get("item_no") or "").strip()
    rows = _bench_fixture_rows()
    if only:
        rows = [r for r in rows if str(r.get("item_no")) == only]
        if not rows:
            return jsonify({"ok": False, "error": f"픽스처에 없는 상품번호입니다: {only}"}), 404
    title = " ".join(str(r.get("title") or "") for r in rows).strip()

    run_id = bench_run_id(mode, render_d3, gen_remove)
    from src.services import image_translate_bench as bench
    if bench.is_running():
        return jsonify({"ok": False, "error": "이미 실행 중입니다. 끝나면 다시 눌러 주세요."}), 409
    total = bench.start(run_id, _seller_id(), rows, mode=mode, title=title,
                        render_d3=render_d3, gen_remove=gen_remove)
    return jsonify({"ok": True, "run_id": run_id, "total": total, "mode": mode,
                    "render_d3": render_d3, "gen_remove": gen_remove,
                    "item_no": only, "accepted": True}), 202


@bp.get("/admin/image-translate-bench/image/<item_id>/<int:idx>")
def image_translate_bench_d3_image(item_id: str, idx: int):
    """D3 렌더본 서빙 — **관리자 전용, 벤치 저장소(`kind="d3"`)만**.

    셀러 경로(`/collect/image-ko/...`)를 쓰지 않는다. 그쪽은 등록에 나가는 번역본의 자리이고,
    벤치 산출물이 거기 섞이면 **파이프라인에 연결된 것처럼 보인다.** 자리를 갈라 둔다.
    """
    if not _check_auth() or not _is_admin_user():
        return ("", 404)
    # D3-5: gen_remove 렌더본은 `kind="d3g"`. **벤치 저장소 둘만** 연다(등록 자리는 안 연다).
    kind = str(request.args.get("kind") or "d3")
    if kind not in ("d3", "d3g"):
        return ("", 404)
    from src.services.image_translate_store import read_translated
    raw = read_translated(item_id, idx, kind=kind)
    if not raw:
        return ("", 404)
    from flask import Response
    return Response(raw, mimetype="image/jpeg",
                    headers={"Cache-Control": "private, max-age=60"})


@bp.get("/admin/image-translate-bench/status")
def image_translate_bench_status():
    """벤치 진행 — 화면 폴링용. 끝났는지까지 말한다(무한 폴링 금지)."""
    if not _check_auth() or not _is_admin_user():
        return jsonify({"ok": False, "error": "관리자 전용입니다."}), 403
    from src.services import image_translate_bench as bench
    run_id = (request.args.get("run") or "").strip()
    return jsonify(bench.status(run_id))


@bp.post("/admin/image-translate-bench/score")
def image_translate_bench_score():
    """오너가 매긴 5축 점수 저장. **사람이 매긴 값**이라 파일이 아니라 DB에 둔다."""
    if not _check_auth() or not _is_admin_user():
        return jsonify({"ok": False, "error": "관리자 전용입니다."}), 403
    data = request.get_json(silent=True) or request.form or {}
    run_id = str(data.get("run_id") or "").strip()
    if not run_id:
        return jsonify({"ok": False, "error": "실행 이름표가 없습니다."}), 400
    scores = {k: data.get(k) for k, _l, _h in BENCH_SCORE_AXES if data.get(k) not in (None, "")}
    scores["note"] = str(data.get("note") or "")[:1000]
    # F33: **장별** 사람 축(C 박스 맞춤 · E 타이포 일치). 키는 `"<idx>:<축>"`.
    #   0/1만 받는다 — 빈 값은 「아직 안 찍음」이고, 그건 0과 다르다.
    #   D3-3b: `d3:<idx>:<축>`은 **우리 3단계 렌더본**의 칸이다. 공급사 렌더본 점수와
    #   같은 자리에 섞으면 무엇을 채점한 것인지 갈린다 — 접두어로 갈라 둔다.
    #   D3-4 ⑤: D3 칸도 **사람은 C·E만** 찍는다 — A·B·D는 우리 결과(`render_text`)를
    #   공급사와 **같은 판정기**로 자동 채점한다(두 열을 같은 자로 잰다).
    from src.services.image_bench_axes import HUMAN_AXES
    #   D3-5: `d3g:<idx>:<축>`은 **gen_remove 렌더본**의 칸, `pick:<idx>`는 **사람이 뒤집은 등록본**.
    from src.services.image_bench_axes import CANDIDATES
    pick_names = {n for n, _l in CANDIDATES}
    cells = {}
    for key, val in (data.get("cells") or {}).items():
        try:
            k = str(key)
            if k.startswith("pick:"):
                idx = int(k[5:])
                if idx >= 0 and str(val) in pick_names:
                    cells[f"pick:{idx}"] = str(val)
                continue
            prefix = "d3g:" if k.startswith("d3g:") else ("d3:" if k.startswith("d3:") else "")
            idx, axis = k[len(prefix):].split(":", 1)
            allowed = HUMAN_AXES
            if axis in allowed and int(idx) >= 0 and str(val) in ("0", "1"):
                cells[f"{prefix}{int(idx)}:{axis}"] = int(val)
        except Exception:
            continue
    if cells:
        scores["cells"] = cells
    from src.db import image_translate_usage_pg as usage
    if not usage.save_scores(run_id, scores):
        return jsonify({"ok": False, "error": "저장하지 못했습니다(실행을 찾을 수 없음)."}), 404
    return jsonify({"ok": True, "run_id": run_id, "scores": scores,
                    "cells_saved": len(cells)})


@bp.get("/collect/image-ko/<item_id>/<int:idx>")
def collect_image_ko(item_id: str, idx: int):
    """둔 번역 이미지 서빙. **본인 항목만**(스코프는 기존 헬퍼 그대로)."""
    if not _check_auth():
        return ("", 404)
    if _get_owned_item(item_id) is None:
        return ("", 404)          # 남의 항목 이미지는 없다고 답한다(존재 여부도 안 알린다)
    from src.services.image_translate_store import read_translated
    from src.services.image_translate_store import parse_kind as _pk
    kind = _pk(request.args.get("kind"))                        # Y11-U: 갤러리·상세·옵션(SKU) 사진
    raw = read_translated(item_id, idx, kind=kind)
    if not raw:
        return ("", 404)
    from flask import Response
    return Response(raw, mimetype="image/jpeg",
                    headers={"Cache-Control": "private, max-age=300"})


@bp.post("/collect/<item_id>/image-use")
def collect_image_use(item_id: str):
    """D2: 장별 「번역본 사용」 토글. `{flags: {idx: bool}, kind?}` → 갱신된 plan.

    **원본 `images`는 건드리지 않는다.** 바뀌는 것은 `images_ko[i].use` 하나뿐이고,
    등록에 나갈 배열은 그걸 읽어 그때 계산한다(`effective_images`).
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if item is None:
        return jsonify({"ok": False, "error": "항목을 찾을 수 없습니다."}), 404

    data = request.get_json(silent=True) or {}
    from src.services.image_translate_store import parse_kind as _pk
    kind = _pk(data.get("kind"))
    try:
        flags = {int(k): bool(v) for k, v in (data.get("flags") or {}).items()}
    except Exception:
        return jsonify({"ok": False, "error": "무엇을 바꿀지 알 수 없습니다."}), 400
    if not flags:
        return jsonify({"ok": False, "error": "바꿀 장이 없습니다."}), 400

    from src.services import image_translate_store as store
    extra = store.load_extra(item)
    ko_key = store.keys_of(kind)[1]
    extra[ko_key] = store.set_use_flags(extra, flags, kind=kind)
    try:
        from . import collect_history_store
        ok = collect_history_store.update(item_id, seller_ids=_seller_identities(),
                                          extra_json=json.dumps(extra, ensure_ascii=False))
    except Exception as exc:
        logger.warning("[이미지번역] 사용 토글 저장 실패: %s", exc)
        return jsonify({"ok": False, "error": "저장하지 못했습니다."}), 500
    if not ok:
        return jsonify({"ok": False, "error": "저장하지 못했습니다."}), 500

    return jsonify({"ok": True, "kind": kind,
                    "plan": store.effective_plan(extra, kind=kind),
                    "summary": store.effective_summary(extra)})


@bp.post("/collect/<item_id>/image-promo")
def collect_image_promo(item_id: str):
    """T3: 프로모션 의심 장 「그래도 넣기」 토글 — `{kind, idx, include}` → 갱신된 plan·요약."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if item is None:
        return jsonify({"ok": False, "error": "항목을 찾을 수 없습니다."}), 404
    data = request.get_json(silent=True) or {}
    from src.services.image_translate_store import parse_kind as _pk
    kind = _pk(data.get("kind"))
    try:
        idx = int(data.get("idx"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "몇 번째 장인지 알 수 없습니다."}), 400
    from src.services import image_translate_store as store
    extra = store.load_extra(item)
    ko_key = store.keys_of(kind)[1]
    extra[ko_key] = store.set_promo_include(extra, idx, bool(data.get("include")), kind=kind)
    from . import collect_history_store
    if not collect_history_store.update(item_id, seller_ids=_seller_identities(),
                                        extra_json=json.dumps(extra, ensure_ascii=False)):
        return jsonify({"ok": False, "error": "저장하지 못했습니다."}), 500
    queued = 0
    if kind == "detail" and data.get("include"):
        # Y9: 판촉·배너라 번역을 안 보냈던 상세 장 — 「그래도 넣기」면 이제 넣으니 번역 줄에(이미 번역된 장은 다시 안 보낸다)
        try:
            from src.services import image_translate_auto as _ita
            queued = _ita.enqueue_after_enrich(_seller_id(), item_id, str(item.get("url") or ""), extra)
        except Exception as exc:                                  # noqa: BLE001
            logger.warning("[Y9 그래도 넣기] 번역 접수 실패 item=%s: %s", item_id, exc)
    return jsonify({"ok": True, "kind": kind, "plan": store.effective_plan(extra, kind=kind),
                    "summary": store.effective_summary(extra), "queued": queued})


@bp.post("/collect/<item_id>/translate-images")
def collect_translate_images(item_id: str):
    """편집 서랍 「이미지 번역」 — **접수만** 하고 202. 실제 번역은 요청 밖에서 돈다.

    F25 실측: 공급사 한도가 **계정 단위 초당 1회**라 5장이면 6초가 넘는다.
    그걸 응답 안에서 돌리면 F22와 같은 자리(워커 점유 → 502)에 선다.
    화면은 `GET .../images-ko`를 폴링해 장별 상태를 갱신한다.

    **원본 `images`는 건드리지 않는다.** 등록 흐름도 아직 손대지 않는다(D2).
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    if _get_owned_item(item_id) is None:
        return jsonify({"ok": False, "error": "항목을 찾을 수 없습니다."}), 404

    from src.services import image_translate_tencent as tc
    if not tc.is_configured():
        return jsonify({"ok": False, "error": "공급사 미연결", "status": tc.status()}), 503

    data = request.get_json(silent=True) or {}
    from src.services import image_translate_job as job
    out = job.accept(item_id, _seller_id(), data.get("indices") or [],
                     seller_ids=_seller_identities())
    if not out.get("ok"):
        return jsonify(out), 409 if out.get("already_running") else 400
    return jsonify(out), 202


@bp.get("/collect/<item_id>/images-ko")
def collect_images_ko_status(item_id: str):
    """서랍 폴링 — 장별 상태. 끝났는지(`running`)까지 말한다(무한 폴링 금지)."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    if _get_owned_item(item_id) is None:
        return jsonify({"ok": False, "error": "항목을 찾을 수 없습니다."}), 404
    from src.services import image_translate_job as job
    return jsonify(job.status(item_id, _seller_identities()))


@bp.get("/collect/<item_id>/state")
def collect_item_state(item_id: str):
    """F49-T — 초안 한 건의 **지금 상태**(수집 화면이 「확장으로 열기」 뒤에 들여다본다).

    `{ok, enrich_state, filled, total, missing:[{label, reason}], images}` — 사유는 확장이 잰
    페이지 진단(`page_diag`)에서만 온다(없으면 「사유 미상」).
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    row = _get_owned_item(item_id)
    if not row:
        return jsonify({"ok": False, "error": "항목을 찾을 수 없습니다."}), 404
    import json as _json
    try:
        ex = _json.loads(row.get("extra_json") or "{}")
    except Exception:
        ex = {}
    from src.collectors.collect_status import compute_collect_status, enrich_axes
    st = compute_collect_status(ex, title_fallback=row.get("title") or "")
    ax = enrich_axes(ex)
    return jsonify({
        "ok": True, "item_id": item_id,
        "enrich_state": ax.get("enrich_state") or "", "reason": ax.get("reason") or "",
        "filled": st.get("filled"), "total": st.get("total"),
        "images": len(ex.get("images") or []),
        # F49-T 2부-c: 드로어 「원본에서 다시 수집」이 들여다본다 — 요청 뒤에 갱신됐는지·무엇이 바뀌었는지.
        "recollect_requested_at": ex.get("recollect_requested_at") or "",
        "recollected_at": ex.get("recollected_at") or "",
        # Y3: 폰에서 재보강 큐에 넣은 뒤 — 확장이 실제로 다시 보강했는지(`enrich_rerun_done_at`)를 본다.
        "enrich_rerun_waiting": bool(ex.get("enrich_rerun")),
        "enrich_rerun_done_at": ex.get("enrich_rerun_done_at") or "",
        "enrich_fail": (ex.get("enrich_fail") or {}).get("reason", ""),
        # Y1: 재수집 뒤 드로어 헤더·목록 행이 같은 값을 쓰게(목록과 같은 표시 규칙: 번역 제목 → 원문 → 행 제목).
        "title": str(ex.get("title_ko") or row.get("title") or ex.get("title") or ""),
        "last_merge": (list(ex.get("merge_log") or [])[-1:] or [None])[0],
        "missing": [{"label": f["label"], "reason": f.get("reason") or ""}
                    for f in st.get("fields") or [] if f.get("count", True) and not f.get("ok") and not f.get("na")],
    })


@bp.post("/collect/preview/<item_id>/option-value")
def collect_option_value_fix(item_id: str):
    """F51-b: 옵션 블록 「번역기 값 — 확인」 칸에서 오너가 고친 값.

    ① 이 상품에 **바로** 쓴다(`option_value_overrides[원문] = 값` — 해석 순서 0번).
    ② 용어집에는 **자동으로 넣지 않는다** — 후보(`glossary_candidates`)로만 쌓고, 목록은
       `/seller/listing/glossary-candidates`에서 본다. 용어집은 사람이 한 줄씩 넣는다.
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if item is None:
        return jsonify({"ok": False, "error": "항목을 찾을 수 없습니다."}), 404
    data = request.get_json(force=True, silent=True) or {}
    orig = str(data.get("orig") or "").strip()[:80]
    value = str(data.get("value") or "").strip()
    if not orig or not value:
        return jsonify({"ok": False, "error": "원문과 고칠 값이 둘 다 필요합니다."}), 400
    # U3: 오너가 넣은 값을 몰래 자르지 않는다(예전 [:28]) — 쿠팡 문서 한도(30자)를 넘으면 그 자리에서 말한다.
    from src.collectors.ko_polish import MAX_OPTION_VALUE as _MAXV
    if len(value) > _MAXV:
        return jsonify({"ok": False, "error": f"쿠팡 옵션 값은 {_MAXV}자까지예요(지금 {len(value)}자) — 조금 줄여 주세요."}), 400
    import datetime as _dt
    try:
        ex = json.loads(item.get("extra_json") or "{}")
    except Exception:
        ex = {}
    ov = dict(ex.get("option_value_overrides") or {})
    ov[orig] = value
    ex["option_value_overrides"] = ov
    cands = [c for c in (ex.get("glossary_candidates") or []) if isinstance(c, dict) and c.get("orig") != orig]
    cands.append({"orig": orig, "value": value, "at": _dt.datetime.now(_dt.timezone.utc).isoformat()})
    ex["glossary_candidates"] = cands[-50:]
    from . import collect_history_store
    ok = collect_history_store.update(item_id, seller_id=item.get("seller_id") or _seller_id(),
                                      extra_json=json.dumps(ex, ensure_ascii=False))
    if not ok:
        return jsonify({"ok": False, "error": "저장하지 못했어요 — 잠시 뒤 다시 넣어 주세요."}), 502
    return jsonify({"ok": True, "overrides": ov, "candidate": {"orig": orig, "value": value}})


@bp.get("/image-translate/auto")
def image_translate_auto_status():
    """D3-8 — 이미지 번역 자동 큐 상태(드로어·설정 화면): 오늘 N/상한 · 대기 · 일시정지 · 소싱처 토글."""
    if not _check_auth():
        return jsonify({"ok": False, "error": _me_say("로그인이 필요합니다.")}), 401
    from src.services import image_translate_auto as auto
    out = auto.status(str(request.args.get("item") or ""))
    out["settings"] = auto.settings(_seller_id())
    out["pause_reason"] = _me_msg(out.get("pause_reason") or "")   # 멈춘 사유 — 영어 화면이 부른 호출에서만 옮긴다
    return jsonify(out)


@bp.post("/image-translate/auto/resume")
def image_translate_auto_resume():
    """D3-8 — 실패 누적으로 멈춘 큐를 **오너가** 다시 켠다(실패 카운트는 이 시각부터 새로 센다)."""
    if not _check_auth():
        return jsonify({"ok": False, "error": _me_say("로그인이 필요합니다.")}), 401
    from src.services import image_translate_auto as auto
    auto.resume()
    return jsonify({"ok": True, **auto.status()})


@bp.post("/image-translate/auto/settings")
def image_translate_auto_settings():
    """D3-8 — 소싱처별 자동 번역 켜기/끄기(기본 켬)."""
    if not _check_auth():
        return jsonify({"ok": False, "error": _me_say("로그인이 필요합니다.")}), 401
    from src.services import image_translate_auto as auto
    data = request.get_json(force=True, silent=True) or {}
    return jsonify({"ok": True, "settings": auto.save_settings(_seller_id(), data)})


@bp.get("/collect/image-audit")
def collect_image_audit():
    """F49-T 5부 ① — 「전체 수집했는데 이미지 1장」을 **실데이터로 가른다**(원인 실측).

    내 중국 소싱처(타오바오·티몰·1688) 수집 항목을 네 경우로 센다(값은 저장된 그대로):
      A 목록 카드만 — 상세 보강이 한 번도 안 돌았다(`enriched` 없음)
      B 보강 막힘·재시도 소진 — `enrich_state=blocked` 또는 시도 ≥ 상한
      C 보강은 돌았는데 갤러리 ≤ 1 — 상세에서 갤러리를 못 잡았다(필드 출처 함께)
      D 정상 — 갤러리 ≥ 2

    F49-T 5부-b: 오너가 JSON을 손으로 읽지 않게 **화면**이 기본이다(요약 4칸 + 표 + 「상세 보강 다시 실행」).
    JSON은 `?format=json`으로 그대로 남긴다(볼트·스크립트가 읽는 자리).
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    try:
        days = max(1, min(int(request.args.get("days") or 30), 365))
    except Exception:
        days = 30
    got = _image_audit(days)
    if str(request.args.get("format") or "").lower() == "json":
        cases = got["cases"]
        return jsonify({"ok": True, "days": days,
                        "summary": {k: {"label": _IMAGE_AUDIT_LABEL[k], "count": len(v)} for k, v in cases.items()},
                        "images_source": got["images_source"],
                        "requeued": got["requeued"],
                        "samples": {k: v[:10] for k, v in cases.items()}})
    rows = [r for k in ("A", "C", "B", "D") for r in got["cases"][k]]
    from src.services import option_translate_auto as _optauto
    return render_template("image_audit.html", days=days, got=got, rows=rows,
                           geo=_image_geometry(days), optq=_optauto.status(), is_admin=_is_admin_user(),
                           labels=_IMAGE_AUDIT_LABEL, batch=_IMAGE_REQUEUE_DEFAULT,
                           rerunnable=sum(1 for k in ("A", "C") for r in got["cases"][k] if not r["rerun_waiting"]))


_IMAGE_AUDIT_LABEL = {"A": "목록에서만 담음 — 사진을 아직 못 가져왔어요", "B": "사진 가져오기가 막혔어요",
                      "C": "사진이 1장뿐이에요", "D": "정상(사진 2장 이상)"}
# 한 번에 되돌리는 건수. 확장은 동시 1탭 · 2~3초 간격이라 20건이면 1~2분이다 — 한꺼번에 34건을 걸면
#   그동안 타오바오에 같은 패턴 요청이 몰린다(봇 신호). 오너가 남은 건 다시 누르면 된다.
_IMAGE_REQUEUE_DEFAULT = 20
_IMAGE_REQUEUE_MAX = 50


def _image_audit(days: int) -> dict:
    """내 중국 소싱처 수집 항목을 A·B·C·D로 가른다(저장된 값 그대로 — 추정 없음).

    `requeued`는 **「다시 실행」으로 되돌린 행이 지금 어디 있나**다(진행률의 분모·분자 — 서버가 센다).
    """
    import re as _re
    from . import collect_history_store
    from src.collectors.collect_status import enrich_axes as _eax
    cases = {"A": [], "B": [], "C": [], "D": []}
    src_count: dict = {}
    requeued = {"total": 0, "A": 0, "B": 0, "C": 0, "D": 0, "waiting": 0, "still_short": 0}
    for row in collect_history_store.list_items(seller_ids=_seller_identities(), days=days, limit=2000) or []:
        url = str(row.get("url") or "")
        if not _re.search(r"(taobao|tmall|1688)\.com", url):
            continue
        try:
            ex = json.loads(row.get("extra_json") or "{}")
        except Exception:
            continue
        imgs = [u for u in (ex.get("images") or []) if u]
        fs = ex.get("field_sources") if isinstance(ex.get("field_sources"), dict) else {}
        src = str(fs.get("images") or "(기록 없음)")
        src_count[src] = src_count.get(src, 0) + 1
        ax = _eax(ex)
        att = int(ex.get("enrich_attempts") or 0)
        rec = {"item_id": row.get("id"), "title": str(row.get("title") or ex.get("title") or "")[:80],
               "url": url, "images_n": len(imgs), "images_source": src, "mode": ex.get("mode") or "",
               "enrich_state": ax.get("enrich_state") or "", "attempts": att,
               "reason": ax.get("reason") or "", "image_check": ex.get("image_check") or None,
               "requeued_at": str(ex.get("enrich_requeued_at") or ""),
               "rerun_waiting": bool(ex.get("enrich_rerun"))}
        if len(imgs) >= 2:
            case = "D"
        elif ax.get("enrich_state") == "blocked" or att >= 3:
            case = "B"
        elif not ex.get("enriched"):
            case = "A"
        else:
            case = "C"
        rec["case"] = case
        rec["why"] = _image_audit_why(case, rec, ex)
        cases[case].append(rec)
        if rec["requeued_at"]:
            requeued["total"] += 1
            requeued[case] += 1
            if rec["rerun_waiting"] and case != "D":
                requeued["waiting"] += 1
            elif case == "C":
                requeued["still_short"] += 1          # 다시 돌았는데도 갤러리 ≤ 1
    return {"cases": cases, "images_source": src_count, "requeued": requeued}


def _image_audit_why(case: str, rec: dict, ex: dict) -> str:
    """표의 「사유」 칸 — 저장된 값에서 **읽은 것만** 적는다."""
    if rec["rerun_waiting"]:
        return "보강 다시 실행 대기 — PC 고가수집기가 차례로 엽니다"
    ic = rec.get("image_check") or {}
    if case == "D":
        return ("이미지 부족 · " + ic["reason"]) if ic and not ic.get("ok") and ic.get("reason") else ""
    if case == "B":
        return rec["reason"] or f"{rec['attempts']}회 시도 후 멈춤"
    if case == "A":
        return ("목록 카드로만 담김 — 상세 보강 기록 없음" if not rec["attempts"]
                else f"보강 {rec['attempts']}회 시도 · 완료 기록 없음")
    return (ic.get("reason") if ic and ic.get("reason") else
            f"상세에서 갤러리를 {rec['images_n']}장만 읽음 (출처 {rec['images_source']})")


@bp.post("/collect/image-audit/requeue")
def collect_image_audit_requeue():
    """F49-T 5부-b 「상세 보강 다시 실행」 — A·C 행을 **보강 대기로 되돌린다**(한 번에 최대 N건).

    서버가 하는 일은 표시뿐이다: `enrich_state=pending` · 시도 0 · `enrich_rerun`. 실제로 상세를 여는 건
    확장이다(`/api/v1/collect/enrich/pending` 폴러 — 콘솔 탭이 열릴 때 + 5분마다). 저장이 **실제로 된 행만**
    되돌렸다고 센다(가짜 성공 금지).
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    data = request.get_json(force=True, silent=True) or {}
    try:
        limit = max(1, min(int(data.get("limit") or _IMAGE_REQUEUE_DEFAULT), _IMAGE_REQUEUE_MAX))
    except Exception:
        limit = _IMAGE_REQUEUE_DEFAULT
    want = {str(c).upper() for c in (data.get("cases") or ["A", "C"])} & {"A", "C"}
    if not want:
        return jsonify({"ok": False, "error": "되돌릴 수 있는 건 A(목록 카드만)·C(갤러리 ≤ 1)뿐이에요."}), 400
    only = {str(x) for x in (data.get("item_ids") or []) if x}
    try:
        days = max(1, min(int(data.get("days") or 30), 365))
    except Exception:
        days = 30
    from . import collect_history_store
    got = _image_audit(days)
    todo = [r for k in ("A", "C") if k in want for r in got["cases"][k]
            if not r["rerun_waiting"] and (not only or r["item_id"] in only)]
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    done, failed = [], []
    for r in todo[:limit]:
        item = collect_history_store.get(r["item_id"], seller_ids=_seller_identities())
        if not item:
            failed.append(r["item_id"])
            continue
        try:
            ex = json.loads(item.get("extra_json") or "{}")
        except Exception:
            ex = {}
        ex["enrich_state"] = "pending"
        ex["enrich_attempts"] = 0
        ex.pop("enrich_blocked_reason", None)
        ex["enrich_rerun"] = True
        ex["enrich_requeued_at"] = now
        ex["enrich_requeue_case"] = r["case"]
        ok = collect_history_store.update(r["item_id"], seller_id=item.get("seller_id") or _seller_id(),
                                          extra_json=json.dumps(ex, ensure_ascii=False))
        (done if ok else failed).append(r["item_id"])
    left = max(0, len(todo) - len(done) - len(failed))
    logger.info("[image-audit] 보강 다시 실행 seller=%s 되돌림 %s · 실패 %s · 남음 %s",
                _seller_id(), len(done), len(failed), left)
    ok = bool(done) or not todo
    msg = (f"{len(done)}건을 보강 대기로 되돌렸어요 — PC 고가수집기가 차례로 엽니다." if done else
           "되돌릴 항목이 없어요." if not todo else "저장하지 못했어요 — 잠시 뒤 다시 눌러 주세요.")
    return jsonify({"ok": ok, "requeued": done, "failed": failed, "left": left, "message": msg}), (200 if ok else 502)


def _image_geometry(days: int) -> dict:
    """J5(오너 2026-09-30-J) — 번역된 이미지의 **배너 모양** 기록(글자 면적비·위치 띠)을 표로.

    T3부터 새로 번역되는 장에 `text_area`·`band`가 적힌다. 50장이 쌓이면 판촉/일반을 가르는 임계값을 제안한다 —
    그 전엔 기준을 박지 않는다(21장 실측에서 줄 수로는 안 갈렸다).
    """
    import re as _re
    from . import collect_history_store
    from src.services import image_translate_store as its
    rows = []
    for row in collect_history_store.list_items(seller_ids=_seller_identities(), days=days, limit=2000) or []:
        if not _re.search(r"(taobao|tmall|1688)\.com", str(row.get("url") or "")):
            continue
        try:
            ex = json.loads(row.get("extra_json") or "{}")
        except Exception:
            continue
        for key, kind in (("images_ko", "갤러리"), ("detail_images_ko", "상세")):
            for e in ex.get(key) or []:
                if not isinstance(e, dict) or e.get("text_area") is None:
                    continue
                hits = its.promo_of(e)
                rows.append({"item_id": row.get("id"), "title": str(row.get("title") or "")[:40], "kind": kind,
                             "idx": int(e.get("idx", -1)), "text_area": e.get("text_area"), "band": e.get("band") or "",
                             "lines": int(e.get("lines") or 0) if isinstance(e.get("lines"), int) else 0,
                             "promo": hits, "excluded": its.promo_excluded(e)})
    return {"rows": rows, "n": len(rows), "need": 50}


@bp.get("/collect/translate-audit")
def collect_translate_audit():
    """J2(오너 2026-09-30-J) — 번역 정리 **실측 보고** 화면. 저장된 값 그대로 센다(고유 옵션 값 기준):
    규칙 해결 · 번역기 해결 · 외국어 잔존 + 번역기 결과 표본 20 + 상품명 전후 + 번역기 큐 상태.
    백필(규칙 즉시 + 남은 값 큐)은 관리자만 누른다 — 번역기 무료 한도를 쓰는 결정은 오너 몫.
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    from . import collect_history_store
    from src.services import option_translate_auto as optauto
    from src.services import preview_stats
    try:
        days = max(1, min(int(request.args.get("days") or 90), 365))
    except Exception:
        days = 90
    rows = collect_history_store.list_items(seller_ids=_seller_identities(), days=days, limit=2000) or []
    got = optauto.audit(rows)
    q = optauto.status()
    pv = preview_stats.window(24)
    if str(request.args.get("format") or "").lower() == "json":
        return jsonify({"ok": True, "days": days, "audit": got, "queue": q, "coupang_preview_24h": pv})
    return render_template("translate_audit.html", days=days, got=got, q=q, pv=pv, is_admin=_is_admin_user())


@bp.post("/collect/translate-audit/backfill")
def collect_translate_audit_backfill():
    """T4(오너 2026-10-02) — 백필 **2단계**.

    - `stage=1`(기본, 비용 0): 규칙표·재정리만 전 상품에 — 옵션 값(규칙 해결 + 이미 옮긴 값 재정리) · 상품명 재-polish.
      번역기를 부르지 않는다. 응답에 **전/후 숫자**(규칙/번역기/잔존)를 싣는다.
    - `stage=2`(오너 버튼): 남은 값만 번역기 큐로(체인 Papago 1순위 — R0). 하루 상한 안에서.

    **관리자만**(번역기 무료 한도·비용을 쓰는 결정은 오너). CC는 누르지 않는다.
    상품명은 번역본에 정리 규칙을 한 번 더 걸고 바뀌면 전 값을 `title_polish_before`에 남긴다(전후 표).
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    if not _is_admin_user():
        return jsonify({"ok": False, "error": "관리자만 실행할 수 있어요 — 번역기 무료 한도를 씁니다."}), 403
    from . import collect_history_store
    from src.collectors.ko_polish import polish_ko
    from src.services import option_translate_auto as optauto
    data = request.get_json(force=True, silent=True) or {}
    try:
        days = max(1, min(int(data.get("days") or 90), 365))
    except Exception:
        days = 90
    stage = 2 if str(data.get("stage") or "1") == "2" else 1
    rows = collect_history_store.list_items(seller_ids=_seller_identities(), days=days, limit=2000) or []
    before = optauto.audit(rows)["counts"]
    touched, queued, titles = 0, 0, 0
    for row in rows:
        try:
            ex = json.loads(row.get("extra_json") or "{}") or {}
        except Exception:
            continue
        src = str(ex.get("title_en") or ex.get("title") or "")
        has_opts = bool(ex.get("options"))
        if not (optauto.foreign(src) or has_opts):
            continue
        if stage == 1:
            st = optauto.rule_pass(ex)
            fields = {}
            ko = str(ex.get("title_ko") or "")
            if ko and ko != src:
                new = polish_ko(ko, src=src) or ko   # Y6: 원문 보고 오역 사전(小夜灯 → 무드등)·IP명 삭제
                if new != ko:
                    ex.setdefault("title_polish_before", ko)
                    ex["title_ko"] = new
                    fields["title"] = new
                    titles += 1
            if st["changed"] or fields:
                ok = collect_history_store.update(row.get("id"), seller_id=row.get("seller_id") or _seller_id(),
                                                  extra_json=json.dumps(ex, ensure_ascii=False), **fields)
                touched += 1 if ok else 0
        elif optauto.enqueue_if_pending(str(row.get("seller_id") or _seller_id()), str(row.get("id")), ex,
                                        kick_worker=False):
            queued += 1
    if queued:
        optauto.kick()
    after = optauto.audit(collect_history_store.list_items(seller_ids=_seller_identities(), days=days, limit=2000)
                          or [])["counts"]
    logger.info("[translate-audit] 백필 %s단계 seller=%s 규칙 반영 %s · 상품명 %s · 큐 %s · 전 %s → 후 %s",
                stage, _seller_id(), touched, titles, queued, before, after)
    if stage == 1:
        msg = (f"1단계(비용 0): 규칙으로 {touched}건 정리 · 상품명 {titles}건 다듬음 — "
               f"규칙 {before['rule']}→{after['rule']} · 번역기 {before['translator']}→{after['translator']} · "
               f"남음 {before['left']}→{after['left']}. 남은 값은 2단계 버튼으로 번역기에.")
    else:
        msg = (f"2단계: 번역기 큐 {queued}건 — 하루 상한 {optauto.daily_cap()}개 안에서 Papago부터 차례로 옮깁니다.")
    return jsonify({"ok": True, "stage": stage, "touched": touched, "titles": titles, "queued": queued,
                    "before": before, "after": after, "message": msg, **optauto.status()})


@bp.post("/collect/option-translate/resume")
def option_translate_resume():
    """J1 — 실패 20회로 멈춘 옵션·상품명 번역 큐를 **오너가** 다시 켠다."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    if not _is_admin_user():
        return jsonify({"ok": False, "error": "관리자만 재개할 수 있어요."}), 403
    from src.services import option_translate_auto as optauto
    optauto.resume()
    return jsonify(optauto.status())


def _coupang_name_input(item: dict, ex: dict) -> dict:
    """F53 — 쿠팡 상품명 재료(저장된 값 그대로): 번역 제목 · 원문 제목 · 브랜드 · 옵션 원문 · SKU."""
    from src.collectors.ko_polish import polish_ko as _polish   # T1: 옛 행의 「재고 있음」 같은 판촉 직역도 여기서 걷힌다
    _tk = str(ex.get("title_ko") or ex.get("title") or item.get("title") or "")
    _src = str(ex.get("title") or item.get("title") or "")
    return {"title_ko": _polish(_tk, src=_src) or _tk,
            "title_src": _src,                         # Y6: 쿠팡명도 원문 보고 오역 사전(小夜灯 → 무드등) 먼저
            "title_original": str(ex.get("title_original") or ex.get("title_en") or ""),
            # J0: 브랜드 필드가 비어도 제목 앞 병음 브랜드(LANXIAOJIE)가 판정됐으면 그걸 브랜드로 — 쿠팡명에서 빠지지 않게.
            "brand": str(ex.get("brand") or (ex.get("brand_romanized") or {}).get("latin") or ""),
            "options": ex.get("options") if isinstance(ex.get("options"), list) else [],
            "skus": ex.get("skus") if isinstance(ex.get("skus"), list) else []}


@bp.get("/collect/preview/<item_id>/coupang-name")
def collect_coupang_name(item_id: str):
    """F53 — 쿠팡 전용 상품명 규칙안(`?llm=1`이면 AI로 다듬기 — 규칙 검사를 통과한 결과만 채택).

    `pos`(front|back|omit)를 주면 그 위치로, 없으면 이 카테고리의 오너 설정. `check`를 주면 그 이름의 규칙 경고도.
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if item is None:
        return jsonify({"ok": False, "error": "항목을 찾을 수 없습니다."}), 404
    from src.uploaders import coupang_title as ct
    try:
        ex = json.loads(item.get("extra_json") or "{}")
    except Exception:
        ex = {}
    pos = str(request.args.get("pos") or "")
    if pos not in ct.BRAND_POS:
        pos = ct.brand_pos_for(_seller_id(), str(ex.get("category_code") or ""))
    src = _coupang_name_input(item, ex)
    res = ct.build_name(src, pos)
    if str(request.args.get("llm") or "") == "1" and res.get("name"):
        res = ct.llm_rewrite(src, res)
    out = {"ok": True, "name": res.get("name") or "", "source": res.get("source") if res.get("name") else "fallback",
           "parts": res.get("parts") or {}, "warnings": res.get("warnings") or [], "note": res.get("note") or "",
           "brand_pos": pos, "title_warnings": ct.check_name(src["title_ko"])}
    if res.get("note_admin"):                      # 12-31 라운드3(24): 실패 원문(번역기·HTTP·설정 이름)은 관리자에게만
        try:
            if _is_admin_user():
                out["note_admin"] = res.get("note_admin")
        except Exception:
            pass
    if request.args.get("check") is not None:
        out["check_warnings"] = ct.check_name(str(request.args.get("check") or ""))
    return jsonify(out)


@bp.post("/coupang/brand-pos")
def coupang_brand_pos_save():
    """F53 — 카테고리별 브랜드 위치(앞/뒤/빼기) 저장. 카테고리가 비면 기본값(`*`)."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    from src.uploaders import coupang_title as ct
    data = request.get_json(force=True, silent=True) or {}
    try:
        prefs = ct.save_brand_pos(_seller_id(), str(data.get("category") or "*"), str(data.get("pos") or ""))
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, "prefs": prefs})


@bp.post("/collect/preview/<item_id>/option-name")
def collect_option_name_pick(item_id: str):
    """F51-b-3: 메타에 없는 옵션 축 이름 — 오너가 **이 카테고리 메타 속성명** 중에서 고른 것.

    Y7-I: `coupang_option_names[원문 이름] = 메타 이름`(쿠팡 전용 — 네이버 그룹 이름·화면엔 안 나간다). 용어집엔 후보만.
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if item is None:
        return jsonify({"ok": False, "error": "항목을 찾을 수 없습니다."}), 404
    data = request.get_json(force=True, silent=True) or {}
    orig = str(data.get("orig") or "").strip()[:40]
    name = str(data.get("name") or "").strip()[:40]
    if not orig or not name:
        return jsonify({"ok": False, "error": "원래 이름과 고른 이름이 둘 다 필요합니다."}), 400
    import datetime as _dt
    try:
        ex = json.loads(item.get("extra_json") or "{}")
    except Exception:
        ex = {}
    # Y6-D(오너 2026-10-09): 덮어쓰기 표의 열쇠는 **원래 옵션 이름**만 — 메타 이름(이미 해석된 이름)을 열쇠로 받으면
    #   「패션의류/잡화 사이즈 → 색상」처럼 해석된 축을 다른 축으로 바꾸는 줄이 생긴다(10-09 01:21 KST 저장분).
    _src_names = {str(o.get("name") or "").strip() for o in (ex.get("options") or []) if isinstance(o, dict)}
    if orig not in _src_names:
        return jsonify({"ok": False, "error": f"「{orig}」은 이 상품의 원래 옵션 이름이 아니에요 — 화면을 새로 고친 뒤 다시 골라 주세요."}), 400
    # Y7-I: 쿠팡 메타 이름은 **쿠팡 전용 표**에 — 보이는 이름 표(`option_name_overrides`)에 넣으면 네이버 그룹 이름·화면까지 바뀐다
    ov = dict(ex.get("coupang_option_names") or {})
    ov[orig] = name
    ex["coupang_option_names"] = ov
    nov = dict(ex.get("option_name_overrides") or {})
    if nov.pop(orig, None) is not None:
        ex["option_name_overrides"] = nov
    cands = [c for c in (ex.get("glossary_candidates") or []) if isinstance(c, dict) and c.get("orig") != orig]
    cands.append({"orig": orig, "value": name, "kind": "name",
                  "at": _dt.datetime.now(_dt.timezone.utc).isoformat()})
    ex["glossary_candidates"] = cands[-50:]
    from . import collect_history_store
    ok = collect_history_store.update(item_id, seller_id=item.get("seller_id") or _seller_id(),
                                      extra_json=json.dumps(ex, ensure_ascii=False))
    if not ok:
        return jsonify({"ok": False, "error": "저장하지 못했어요 — 잠시 뒤 다시 골라 주세요."}), 502
    return jsonify({"ok": True, "overrides": ov})


@bp.get("/listing/glossary-candidates")
def glossary_candidates():
    """F51-b: 오너가 옵션 블록에서 고친 값 — **용어집 후보 목록**(자동 반영 없음, 읽기만)."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    from . import collect_history_store
    # 용어집 모듈은 등록 경로에서 `coupang_options` 한 곳만 연다(D3 계약) — 여기선 그 창구로 읽는다.
    from src.uploaders.coupang_options import color_ko as option_value_line, glossary_line_count
    out = []
    # 오너 긴급 11-14(전송량): 이 화면이 읽는 칸 하나만 — 1000행 extra_json째 끌지 않는다
    for row in collect_history_store.list_items(seller_ids=_seller_identities(), days=3650, limit=1000,
                                                extra_keys=["glossary_candidates"]) or []:
        try:
            ex = json.loads(row.get("extra_json") or "{}")
        except Exception:
            continue
        for c in ex.get("glossary_candidates") or []:
            if isinstance(c, dict) and c.get("orig"):
                out.append({"orig": c["orig"], "value": c.get("value") or "", "at": c.get("at") or "",
                            "item_id": row.get("id"), "in_glossary": bool(option_value_line(c["orig"]))})
    out.sort(key=lambda c: c["at"], reverse=True)
    return jsonify({"ok": True, "candidates": out, "glossary_lines": glossary_line_count()})


def _server_refetch_kind(url: str) -> str:
    """오너 11-27 02:07 ① — 서버가 바로 다시 읽을 수 있는 소싱처인가: `amazon`(서버가 화면을 읽음) · `taobao`(온바운드·mtop 자동 경로가
    켜졌을 때 — 줄에 세우고 10분 틱이 이어서 돈다) · ''(PC 확장을 기다려야 함 — 카드 위 버튼을 안 보인다)."""
    u = str(url or "")
    try:
        from src.collectors.amazon_pdp import is_amazon_page as _is_amz
        if _is_amz(None, u):
            return "amazon"
        host = (urlparse(u).hostname or "").lower()
        if ("taobao" in host or "tmall" in host or host.endswith("tb.cn")):
            from src.services import taobao_auto as _ta
            return "taobao" if _ta.enabled() else ""
    except Exception:                                            # noqa: BLE001
        return ""
    return ""


@bp.get("/collect/<item_id>/refetch-result")
def collect_refetch_result(item_id):
    """오너 11-26 저녁 ①: 카드가 「다시 가져오기」 뒤 끝났는지 묻는다(읽기만). `since`(ISO) 뒤에 끝난 기록이 있으면 done.
    옵션별 가격을 읽는 중이면 아직 done 아님(그 줄까지 같이 보이려고)."""
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if item is None:
        return jsonify({"ok": False, "error": "항목을 찾을 수 없습니다."}), 404
    try:
        ex = json.loads(item.get("extra_json") or "{}") or {}
    except Exception:
        ex = {}
    from src.services import photo_fix as _pf
    since = str(request.args.get("since") or "")
    if _server_refetch_kind(str(item.get("url") or "")) == "taobao":
        ae = ex.get("auto_enrich") if isinstance(ex.get("auto_enrich"), dict) else {}
        done = bool(ae.get("at")) and str(ae.get("at")) >= since and ae.get("state") not in ("pending", "running", "queued")
        _b = request.args.get("before", type=int)
        return jsonify({"ok": True, "done": done, "line": _pf.taobao_line(ex, _b) if done else "", "resend": []})
    rec = ex.get("amazon_refetch") if isinstance(ex.get("amazon_refetch"), dict) else {}
    sf = ex.get("sku_fill") if isinstance(ex.get("sku_fill"), dict) else {}
    done = bool(rec.get("at")) and str(rec.get("at")) >= since and sf.get("state") != "pending"
    return jsonify({"ok": True, "done": done, "line": _pf.refetch_line(ex) if rec.get("at") else "",
                    "resend": _pf.resend_targets(ex)})


@bp.post("/collect/<item_id>/recollect")
def collect_item_recollect(item_id: str):
    """F49-T 2부-c: 드로어 「원본에서 다시 수집」 — **서버는 원본을 열지 않는다**(티몰·타오바오 로그인 벽).

    이 항목에 「다시 수집 요청」 표시(15분)만 남기고 원본 주소를 돌려준다. 새 탭에서 고가수집기로 누르면
    수집 라우트가 그 표시를 보고 **재수집 규칙**(같은 출처 순위도 덮음 · 직접 수정한 필드는 유지)으로 병합한다.
    """
    from .i18n import tr
    if not _check_auth():
        return jsonify({"ok": False, "error": tr("로그인이 필요합니다.")}), 401
    item = _get_owned_item(item_id)
    if item is None:
        return jsonify({"ok": False, "error": tr("항목을 찾을 수 없습니다.")}), 404
    import json as _json
    import datetime as _dt
    try:
        ex = _json.loads(item.get("extra_json") or "{}")
    except Exception:
        ex = {}
    url = str(item.get("url") or ex.get("url") or "").strip()
    if not url.startswith("http"):
        return jsonify({"ok": False, "error": tr("원본 주소가 없어 다시 수집할 수 없어요.")}), 400
    # 수집 라우트의 `recollected_at`과 **같은 형식**(UTC isoformat) — 문자열 비교로 선후를 가린다.
    ex["recollect_requested_at"] = _dt.datetime.now(_dt.timezone.utc).isoformat()
    _data = request.get_json(silent=True) or {}
    _queue = str(_data.get("mode") or request.args.get("mode") or "") == "queue"
    from src.collectors.amazon_pdp import is_amazon_page as _is_amz
    if _queue and _is_amz(None, url):
        # 오너 11-26 진단 1: 아마존은 서버가 읽을 수 있다 — PC 확장을 기다리지 않고 지금 다시 읽는다(백그라운드 · 마켓 전송 0).
        from src.services import amazon_refetch as _ar
        from src.utils import bg_job as _bg
        _sids = _seller_identities()
        _started, _st = _bg.start(f"amazon-refetch:{item_id}", lambda: _ar.run(item_id, _sids))
        return jsonify({"ok": True, "item_id": item_id, "queued": False, "started": bool(_started), "server_refetch": True, "kind": "amazon",
                        "message": (tr("아마존 화면을 다시 읽고 있어요 — 30초쯤 뒤 새로 고침하면 사진·옵션이 바뀌어 있어요.") if _started
                                    else tr("이미 다시 읽는 중이에요 — 잠시 뒤 새로 고침해 주세요."))})
    if _queue and _server_refetch_kind(url) == "taobao":
        # 오너 11-27 02:07 ①: 타오바오도 자동 경로(온바운드·mtop)가 켜져 있으면 서버가 읽는다 — 줄에 세우고 바로 한 건,
        #   그 스레드가 죽어도 10분 틱(`taobao_auto.drain`)이 줄에서 이어 돈다. 마켓 전송 0.
        from src.services import taobao_auto as _ta
        _owner = str(item.get("seller_id") or _seller_id())
        _ok = _ta.kick(_owner, str(item_id))
        return jsonify({"ok": bool(_ok), "item_id": item_id, "queued": False, "server_refetch": bool(_ok), "kind": "taobao",
                        "message": (tr("타오바오 상세를 다시 읽고 있어요 — 끝나면 이 자리에 결과가 떠요.") if _ok
                                    else tr("타오바오 자동 경로가 꺼져 있어요 — PC 고가수집기로 다시 가져와 주세요.")),
                        **({} if _ok else {"error": tr("타오바오 자동 경로가 꺼져 있어요")})})
    if _queue:
        # Y3(오너 2026-10-04): 폰엔 확장이 없다 — 「새 탭에서 고가수집기를 눌러 주세요」는 할 수 없는 일이다.
        #   **재보강 큐**에 넣는다(R1 백그라운드 보강 = 확장 폴러 `/api/v1/collect/enrich/pending`이 집는 그 큐).
        ex["enrich_state"] = "pending"
        ex["enrich_attempts"] = 0
        ex["enrich_rerun"] = True
        ex["enrich_requeued_at"] = ex["recollect_requested_at"]
    from . import collect_history_store
    ok = collect_history_store.update(item_id, seller_id=item.get("seller_id") or _seller_id(),
                                      extra_json=_json.dumps(ex, ensure_ascii=False))
    if not ok:
        return jsonify({"ok": False, "error": tr("요청을 저장하지 못했어요 — 잠시 뒤 다시 눌러 주세요.")}), 502
    if _queue:
        pos = _enrich_queue_position(item_id)
        return jsonify({"ok": True, "item_id": item_id, "queued": True, "position": pos,
                        "requested_at": ex["recollect_requested_at"],
                        "message": (tr("PC 고가수집기가 켜지면 자동으로 다시 보강됩니다 (대기 {pos}번째)", pos=pos) if pos
                                    else tr("PC 고가수집기가 켜지면 자동으로 다시 보강됩니다"))})
    return jsonify({"ok": True, "item_id": item_id, "open_url": url,
                    "requested_at": ex["recollect_requested_at"],
                    "message": tr("새 탭에서 고가수집기 버튼을 누르면 이 항목이 갱신됩니다(15분 안).")})


#: enrich_axes(collect_status)가 읽는 extra 칸 — 목록을 그 칸만 끌 때(오너 긴급 11-14 전송량)
from .collect_history_store import ENRICH_AXES_KEYS as _ENRICH_KEYS  # noqa: E402


def _enrich_queue_position(item_id: str) -> int:
    """Y3: 확장 폴러(`/enrich/pending`)가 보는 **같은 순서**로 이 항목이 몇 번째인지(없으면 0)."""
    try:
        from .collect_history_store import list_items
        from src.collectors.collect_status import enrich_axes
        from src.api.extension_api import ENRICH_MAX_ATTEMPTS
        n = 0
        # 오너 긴급 11-14(전송량): enrich_axes가 읽는 칸만(이미지는 장수만)
        for row in list_items(seller_ids=_seller_identities(), days=90, limit=500, extra_keys=_ENRICH_KEYS):
            try:
                ex = json.loads(row.get("extra_json") or "{}") or {}
            except Exception:
                continue
            if enrich_axes(ex)["enrich_state"] != "pending" or int(ex.get("enrich_attempts") or 0) >= ENRICH_MAX_ATTEMPTS:
                continue
            n += 1
            if str(row.get("id")) == str(item_id):
                return n
    except Exception as exc:
        logger.warning("[재보강 큐] 순번 계산 실패: %s", exc)
    return 0


@bp.post("/collect/<item_id>/enrich-retry")
def collect_enrich_retry(item_id: str):
    """F22-3: 「막힘」을 **다시 줄 세운다** — 시도 횟수를 0으로 되돌려 폴러가 다시 집게.

    막힘은 세 번 시도하고 멈춘 상태다(같은 벽에 계속 머리를 박지 않으려고). 그런데 벽이
    우리 쪽 일시적 결함이었으면 — 이번 502처럼 — 사람이 손으로 다시 줄 세울 길이 있어야 한다.
    그게 없으면 고쳐 놓고도 **그 항목만 영원히 막힌 채**다.

    되돌리는 것은 **시도 횟수와 사유뿐**이다. 이미 담긴 값은 건드리지 않는다.
    """
    if not _check_auth():
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401
    item = _get_owned_item(item_id)
    if item is None:
        return jsonify({"ok": False, "error": "항목을 찾을 수 없습니다."}), 404
    try:
        extra = json.loads(item.get("extra_json") or "{}") or {}
    except Exception:
        extra = {}

    extra["enrich_attempts"] = 0
    extra.pop("enrich_blocked_reason", None)
    # `blocked`를 **먼저 지운다.** 보정기는 done↔pending만 바로잡지 blocked는 손대지 않는다
    #   (막힘은 관측된 사실이라 읽는 쪽이 마음대로 풀면 안 된다) — 푸는 건 사람이 누를 때뿐이다.
    extra.pop("enrich_state", None)
    # 그다음 **보정된 값**으로 되돌린다(원값을 그대로 쓰면 F11 잔재가 되살아난다 — C-F15-6).
    from src.collectors.collect_status import enrich_axes as _eax
    extra["enrich_state"] = _eax(extra)["enrich_state"] or "pending"

    try:
        from . import collect_history_store
        ok = collect_history_store.update(item_id, seller_ids=_seller_identities(),
                                          extra_json=json.dumps(extra, ensure_ascii=False))
    except Exception as exc:
        logger.warning("[보강 재시도] 저장 실패 item=%s: %s", item_id, exc)
        return jsonify({"ok": False, "error": "다시 줄 세우지 못했습니다."}), 500
    if not ok:
        return jsonify({"ok": False, "error": "다시 줄 세우지 못했습니다."}), 500

    logger.info("[보강 재시도] item=%s 시도 0으로 · 상태=%s", item_id, extra["enrich_state"])
    return jsonify({"ok": True, "item_id": item_id, "state": extra["enrich_state"],
                    "message": "다시 줄 세웠어요. PC에서 고가수집기가 열려 있으면 곧 채워집니다."})


@bp.get("/admin/identity-audit")
def identity_audit():
    """F29-2: **고아 UUID 감사** — 어느 UUID에 무엇이 붙어 있는지 화면에서 본다.

    실측(2026-09-16): 오너가 과거 입력한 쿠팡 자격이 등록 사전검증에서 「미입력」인데
    대시보드는 「자격 설정됨」이었다. 자격 행이 **정본이 아닌 UUID**에 남아 있었다.
    F19가 병합 대상을 셋으로 열거했고 `market_links`는 그 셋에 없었다.

    **옮기지 않는다** — 여기는 보는 자리다. 옮기는 것은 부팅 병합이 하고, 되돌림은
    배치 단위로 남는다. 「무엇이 어디 있나」를 Render Shell 없이 보여 주는 게 목적이다.
    """
    guard = _require_real_admin()
    if guard is not None:
        return guard

    from src.auth import identity
    report = identity.dry_run()
    return render_template("identity_audit.html", report=report,
                           tables=report.get("tables") or [])


@bp.post("/admin/identity-audit/restore")
def identity_audit_restore():
    """병합을 **되돌린다**(배치 단위). 되돌릴 수 없는 백업은 백업이 아니다."""
    guard = _require_real_admin()
    if guard is not None:
        return guard
    batch = str((request.get_json(silent=True) or {}).get("batch_id") or "").strip()
    if not batch:
        return jsonify({"ok": False, "reason": "되돌릴 배치를 지정해 주세요."}), 400
    from src.auth import identity
    out = identity.restore_batch(batch)
    ok = bool(out.get("restored")) and not out.get("failed")
    return jsonify({"ok": ok, **out}), (200 if ok else 409)


@bp.post("/markets/connect/coupang/invoice")
def coupang_invoice_upload_route():
    """F48-b — 쿠팡 구매대행 **인보이스영수증 파일**을 받아 서버가 Cloudinary에 올리고 저장한다.

    키·서명은 서버 env에만 있다(브라우저는 파일만 보낸다). 저장 자리는 쿠팡 자격의 한 칸뿐 —
    다른 마켓으로 샐 경로를 만들지 않는다(`coupang_invoice` 모듈 독스트링).
    """
    from .i18n import tr
    if not _check_auth():
        return jsonify({"ok": False, "error": tr("로그인이 필요합니다.")}), 401
    f = request.files.get("file")
    if f is None:
        return jsonify({"ok": False, "error": tr("파일을 골라 주세요."), "user_message": True}), 400
    from .coupang_invoice import save_invoice
    out = save_invoice(_seller_id(), f.read(), f.filename or "",
                       expected_client_id=_expected_store_id(request.form))
    if not out.get("ok"):
        body = {"ok": False, "error": out.get("error") or tr("올리지 못했습니다."), "user_message": True}
        if out.get("admin_detail") and _is_admin_user():         # 저장소가 준 사유 원문 — 관리자에게만 싣는다(판매자 답에는 칸이 없다)
            body["admin_detail"] = str(out["admin_detail"])[:300]
        return jsonify(body), 502
    return jsonify({"ok": True, "secure_url": out["secure_url"], "kind": out.get("kind", "")})


def _coupang_lookup_display(out: dict) -> dict:
    """불러오기 결과의 사유 문장을 **화면에 낼 때** 옮긴다 — 영어로 등록된 화면이 불렀을 때만. 그 밖엔 받은 값 그대로.

    쿠팡이 거부하면 업로더가 「쿠팡 인증 실패 — …」처럼 **우리 말로 감싼** 문장을 올려 보낸다(쿠팡 본문은 그 안에 원문 그대로).
    감싼 말은 옮기고, 본문은 건드리지 않는다. 옮기지 못한 한국어가 남으면 `trmsg`가 KO 표를 붙인다."""
    from .i18n import trmsg
    if isinstance(out, dict):
        if out.get("reason"):
            out["reason"] = trmsg(out["reason"])
        for key in ("return_centers", "outbound_places"):
            block = out.get(key)
            if isinstance(block, dict) and block.get("error"):
                block["error"] = trmsg(block["error"])
    return out


@bp.post("/markets/connect/coupang/<account>/lookup")
def coupang_account_lookup_route(account):
    """X0: 그 계정의 키로 출고지·반품지를 불러온다(우주대행 = COUPANG_WOOJOO_* · relay2 경유). 저장은 안 한다."""
    from .i18n import tr
    if not _check_auth():
        return jsonify({"ok": False, "error": tr("로그인이 필요합니다.")}), 401
    from . import market_credentials as mc
    from .coupang_shipping_lookup import fetch
    from .market_cred_view import coupang_account
    acct = str(account or "").strip().lower()
    if acct not in mc.COUPANG_ACCOUNT_PREFIX:
        return jsonify({"ok": False, "error": tr("모르는 쿠팡 계정: {acct}", acct=acct), "user_message": True}), 404
    try:
        with mc.seller_market_env(_seller_id(), [f"coupang:{acct}"]), coupang_account(acct):
            out = fetch(acct)
    except Exception as exc:
        logger.warning("[쿠팡 불러오기] %s 실패: %s", acct, exc)
        return jsonify({"ok": False, "error": tr("불러오지 못했습니다 — {why}", why=type(exc).__name__), "user_message": True}), 502
    out = _coupang_lookup_display(out)
    if not out.get("ok"):
        reason = (out.get("reason") or (out.get("return_centers") or {}).get("error")
                  or (out.get("outbound_places") or {}).get("error") or tr("불러오지 못했습니다."))
        return jsonify({"ok": False, "error": reason, "user_message": True, **out}), 409
    return jsonify({"ok": True, **out})


@bp.post("/markets/connect/coupang/<account>/profile")
def coupang_account_profile_route(account):
    """X0: 고른 출고지·반품지를 **그 계정** 배송 프로필로 저장(DB, 되읽어 확인). 등록은 DB 우선 → 없으면 env."""
    from .i18n import tr, trmsg
    if not _check_auth():
        return jsonify({"ok": False, "error": tr("로그인이 필요합니다.")}), 401
    from . import market_credentials as mc
    acct = str(account or "").strip().lower()
    if acct not in mc.COUPANG_ACCOUNT_PREFIX:
        return jsonify({"ok": False, "error": tr("모르는 쿠팡 계정: {acct}", acct=acct), "user_message": True}), 404
    data = request.get_json(silent=True) or {}
    try:
        saved = mc.save_account_profile(_seller_id(), acct, data.get("values") or {})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc), "user_message": True}), 400
    except Exception as exc:
        logger.warning("[쿠팡 계정 프로필] %s 저장 실패: %s", acct, exc)
        return jsonify({"ok": False, "error": tr("저장하지 못했습니다 — {why}", why=trmsg(str(exc))), "user_message": True}), 502
    return jsonify({"ok": True, "account": acct, "saved": saved})


@bp.post("/markets/connect/coupang/lookup")
def coupang_shipping_lookup_route():
    """F29-4: 쿠팡에서 **출고지·반품지를 불러온다**. 저장은 하지 않는다(고르는 것은 사람).

    경로는 오너 제공 공식 목록(2026-09-16), 서명·릴레이는 `CoupangUploader._api_request`가 정본.
    응답 JSON은 **그대로** 실어 보낸다 — 화면이 원문 키를 나열해 우리가 못 고른 칸을
    사람이 고르게 한다. 쿼리 파라미터는 미확인이라 붙이지 않는다(400이면 그 문장 그대로).
    """
    from .i18n import tr
    if not _check_auth():
        return jsonify({"ok": False, "error": tr("로그인이 필요합니다.")}), 401
    from . import market_credentials as mc
    from .coupang_shipping_lookup import fetch

    try:
        body = request.get_json(silent=True) or {}
        expected = _expected_store_id(body)
        with mc.seller_market_env(_seller_id(), "coupang"):
            out = fetch(expected_vendor_id=expected) if expected is not None else fetch()
    except Exception as exc:
        logger.warning("[쿠팡 불러오기] 실패: %s", exc)
        return jsonify({"ok": False, "error": tr("불러오지 못했습니다."),
                        "user_message": True}), 502
    out = _coupang_lookup_display(out)
    if not out.get("ok"):
        # 사유를 지어내지 않는다 — 자격 미설정이면 그 말, 쿠팡이 거부하면 **그 응답 원문**.
        reason = (out.get("reason")
                  or (out.get("return_centers") or {}).get("error")
                  or (out.get("outbound_places") or {}).get("error")
                  or tr("불러오지 못했습니다."))
        return jsonify({"ok": False, "error": reason, "user_message": True, **out}), 409
    return jsonify({"ok": True, **out})


@bp.post("/markets/connect/smartstore/lookup")
def smartstore_address_lookup_route():
    """셀러 자기 키로 스마트스토어 주소록을 읽어 온다(읽기만 · 고르고 저장하는 것은 사람)."""
    from .i18n import tr, trmsg
    if not _check_auth():
        return jsonify({"ok": False, "error": tr("로그인이 필요합니다.")}), 401
    from . import market_credentials as mc
    if mc.seller_is_shared(_seller_id()):                         # 서버 키를 쓰는 사람에겐 이 칸이 없다
        return jsonify({"ok": False, "error": tr("불러오지 못했습니다."), "user_message": True}), 404
    from .smartstore_address_lookup import fetch
    try:
        data = request.get_json(silent=True) or {}
        with mc.seller_market_env(_seller_id(), "smartstore"):
            out = fetch(expected_client_id=_expected_store_id(data))
    except Exception as exc:
        logger.warning("[스마트스토어 주소록] 불러오기 실패: %s", type(exc).__name__)
        return jsonify({"ok": False, "error": tr("불러오지 못했습니다."), "user_message": True}), 502
    if not out.get("ok"):
        return jsonify({"ok": False, "error": trmsg(out["reason"]), "user_message": True}), 409
    return jsonify(out)


# Read-only saved discovery progress; authorization is enforced by the route.
from .discovery_status import register as _register_discovery_status
_register_discovery_status(bp)

# 결제 카드 화면(/seller/po/<토큰>) — 오너 브리프 2026-12-16 21:14 · 3(짧은 결제 주소의 칸별 값 화면)
from . import po_link_views as _po_link_views  # noqa: E402,F401
