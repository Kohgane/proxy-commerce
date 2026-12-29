"""src/ai_listing/routes.py — AI 상품등록 Blueprint (Phase 151.1).

라우트:
  GET  /seller/listing/ai-create           — AI 등록 UI 메인 페이지
  POST /api/ai-listing/analyze             — 이미지 분석 API
  POST /api/ai-listing/generate            — 제목/설명/태그 생성 API
  POST /api/ai-listing/publish             — 멀티마켓 동시 등록 API
  GET  /api/ai-listing/status/<listing_id> — 등록 상태 조회

환경변수:
  AI_LISTING_ENABLED            1 = 활성화
  AI_LISTING_MAX_DAILY_PER_USER 50 = 사용자별 일일 한도
"""
from __future__ import annotations

import logging
import os
import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any, Dict

from flask import Blueprint, jsonify, render_template, request, session

logger = logging.getLogger(__name__)

_ENABLED = os.getenv("AI_LISTING_ENABLED", "1") == "1"
_MAX_DAILY_PER_USER = int(os.getenv("AI_LISTING_MAX_DAILY_PER_USER", "50"))
_DEFAULT_MARKETS = [
    m.strip()
    for m in os.getenv("AI_LISTING_MARKETS_DEFAULT", "coupang,smartstore").split(",")
    if m.strip()
]
_DEFAULT_LANG = os.getenv("AI_LISTING_LANG_DEFAULT", "kr")
_URL_HEAD_CHECK_ENABLED = os.getenv("AI_LISTING_URL_HEAD_CHECK", "1") == "1"
_FORCE_REFRESH_ALLOWED = os.getenv("AI_LISTING_FORCE_REFRESH_ALLOWED", "1") == "1"
_PROMPT_VERSION = os.getenv("AI_LISTING_PROMPT_VERSION", "v2_explicit_fields")

bp = Blueprint("ai_listing", __name__, url_prefix="/seller/listing")


@bp.before_request
def _console_login_gate():
    """`/seller/listing/*`도 콘솔이다 — 셀러 콘솔과 **같은** 로그인 게이트(예외 표도 그쪽 하나)를 지난다."""
    from src.seller_console.views import console_login_gate
    return console_login_gate()

# 사용자별 일일 사용량 카운터 (인메모리)
_daily_usage: Dict[str, Dict[str, Any]] = {}
_analyze_events: list[Dict[str, Any]] = []


def _check_daily_limit(user_id: str) -> bool:
    """사용자별 일일 한도 체크. True = 통과, False = 초과."""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    key = f"{user_id}:{today}"
    entry = _daily_usage.get(key, {"count": 0, "date": today})
    if entry["count"] >= _MAX_DAILY_PER_USER:
        return False
    entry["count"] += 1
    _daily_usage[key] = entry
    return True


def _user_id() -> str:
    return str(session.get("user_id", "anonymous"))


def _truthy(val: Any) -> bool:
    return str(val).strip().lower() in {"1", "true", "yes", "on"}


def _is_force_refresh_requested(data: Dict[str, Any]) -> bool:
    if not _FORCE_REFRESH_ALLOWED:
        return False
    return _truthy(request.args.get("force_refresh")) or _truthy(data.get("force_refresh"))


def _build_confidence_badges(analysis: Dict[str, Any]) -> Dict[str, Dict[str, str]]:
    def _badge(value: Any, source: str = "") -> Dict[str, str]:
        has_value = bool(value)
        if not has_value:
            return {"level": "empty", "icon": "🔴", "label": "빈 값"}
        if source == "jsonld":
            return {"level": "jsonld", "icon": "🟢", "label": "JSON-LD"}
        if source in {"scraping", "og"}:
            return {"level": "scraped", "icon": "🟢", "label": "스크래핑 성공"}
        return {"level": "ai", "icon": "🟡", "label": "AI 추론"}

    return {
        "title": _badge(
            (analysis.get("json_ld_normalized") or {}).get("name") or analysis.get("_scraped_title"),
            str(analysis.get("_title_source") or ""),
        ),
        "category": _badge(analysis.get("category"), str(analysis.get("_category_source") or "")),
        "brand": _badge(analysis.get("brand"), str(analysis.get("_brand_source") or "")),
        "description": _badge(analysis.get("source_description"), str(analysis.get("_description_source") or "")),
        "keywords": _badge(analysis.get("keywords"), "ai"),
        "estimated_price_range": _badge(analysis.get("estimated_price_range"), str(analysis.get("_price_source") or "")),
        "variants": _badge(analysis.get("variants"), str(analysis.get("_variants_source") or "")),
    }


def _count_extracted_fields(analysis: Dict[str, Any]) -> int:
    fields = [
        analysis.get("category"),
        analysis.get("brand"),
        analysis.get("colors"),
        analysis.get("materials"),
        analysis.get("keywords"),
        analysis.get("estimated_price_range"),
        analysis.get("price_candidates"),
        analysis.get("size_options"),
        analysis.get("origin_country"),
        analysis.get("scraped_images"),
    ]
    return sum(1 for f in fields if bool(f))


def _record_analyze_event(analysis: Dict[str, Any], page_url: str, scraper_called: bool) -> None:
    _analyze_events.append({
        "at": datetime.now(timezone.utc),
        "scraper_called": scraper_called,
        "http_200": (analysis.get("_debug", {}) or {}).get("http_status") == 200,
        "json_ld": bool((analysis.get("_debug", {}) or {}).get("json_ld")),
        "og_tags": bool((analysis.get("_debug", {}) or {}).get("og_tags")),
        "cache_hit": bool(analysis.get("_analysis_cache_hit") or (analysis.get("_debug", {}) or {}).get("scraper_cache_hit")),
        "prompt_version": str(analysis.get("_prompt_version") or "unknown"),
        "extracted_fields": _count_extracted_fields(analysis),
        "price_extracted": bool(analysis.get("source_price_krw")),
        "variants_count": len(analysis.get("variants") or []),
        "fx_conversion_used": bool(analysis.get("fx_rate")),
        "page_url": bool(page_url),
    })
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    _analyze_events[:] = [e for e in _analyze_events if e.get("at") and e["at"] >= cutoff]


# ── 페이지 라우트 ────────────────────────────────────────────────────────────

@bp.get("/ai-create")
def ai_listing_create():
    """현재 셀러의 등록 가능한 스토어만 표시한다."""
    from src.ai_listing.analyzer import sample_only
    from src.ai_listing.multi_publisher import _MARKET_CODE_MAP
    from src.seller_console import market_credentials as mc

    seller_id = str(session.get("user_id") or session.get("user_email") or "")
    codes = ("coupang", "smartstore", "11st", "shopify", "woocommerce")
    mapped = {code: _MARKET_CODE_MAP[code] for code in codes}
    connected = mc.connected_markets(seller_id, mapped.values()) if seller_id else {}
    labels = {code: mc.MARKET_LABELS[key] for code, key in mapped.items() if connected.get(key)}
    default_weight_kg = float(os.getenv("PRICING_DEFAULT_WEIGHT_KG", "0.5"))
    return render_template(
        "ai_listing_create.html",
        enabled=_ENABLED,
        sample_only=sample_only(),
        max_daily=_MAX_DAILY_PER_USER,
        default_markets=_DEFAULT_MARKETS,
        all_markets=labels,
        default_lang=_DEFAULT_LANG,
        default_weight_kg=default_weight_kg,
        page="ai_listing_create",
    )


# ── API 라우트 ────────────────────────────────────────────────────────────────

ai_api_bp = Blueprint("ai_listing_api", __name__, url_prefix="/api/ai-listing")


@ai_api_bp.post("/analyze")
def api_analyze():
    """이미지 분석 API.

    Request JSON: {image_url, language, markets}
    Response: {ok, listing_id, analysis}
    """
    if not _ENABLED:
        return jsonify({"ok": False, "error": "지금은 AI 상품 설명 작성을 사용할 수 없어요."}), 403

    user_id = _user_id()
    if not _check_daily_limit(user_id):
        return jsonify({
            "ok": False,
            "error": f"일일 한도 초과 ({_MAX_DAILY_PER_USER}건/일)",
        }), 429

    data = request.get_json(force=True) or {}
    image_url = str(data.get("image_url") or "").strip()
    page_url = str(data.get("page_url") or "").strip()
    language = str(data.get("language") or _DEFAULT_LANG)
    force_refresh = _is_force_refresh_requested(data)

    if not image_url and not page_url:
        return jsonify({"ok": False, "error": "image_url 또는 page_url 필수"}), 400

    try:
        from src.ai_listing.analyzer import analyze_image
        from src.ai_listing.multi_publisher import listing_images
        from src.ai_listing.url_scraper import head_check_url, scrape_product_page

        if page_url and _URL_HEAD_CHECK_ENABLED:
            head = head_check_url(page_url)
            if not head.get("ok"):
                status = head.get("status")
                status_txt = f"HTTP {status}" if status is not None else "연결 실패"
                return jsonify({
                    "ok": False,
                    "error": f"이 URL에 접근할 수 없습니다 ({status_txt}). URL을 확인해주세요.",
                    "url_head_check": {
                        "ok": False,
                        "status": status,
                    },
                }), 400

        scrape_data = None
        if page_url:
            scrape_data = scrape_product_page(page_url, force_refresh=force_refresh)

        analysis = analyze_image(
            image_url=image_url,
            language=language,
            force_refresh=force_refresh,
            page_url=page_url,
            prompt_version=_PROMPT_VERSION,
            scrape_data=scrape_data,
        )
        if image_url:
            # 캐시 원본을 바꾸지 않고 직접 입력한 사진을 대표로 둔다.
            photos = [image_url, *(analysis.get("scraped_images") or [])]
            analysis = {**analysis, "images": list(dict.fromkeys(photos))}
        confidence_badges = _build_confidence_badges(analysis)
        analysis_cache_hit = bool(analysis.get("_analysis_cache_hit"))
        scraper_cache_hit = bool((analysis.get("_debug", {}) or {}).get("scraper_cache_hit"))
        debug_panel = {
            **(analysis.get("_debug", {}) or {}),
            "prompt_version": analysis.get("_prompt_version", _PROMPT_VERSION),
            "cache": {
                "analysis": "hit" if analysis_cache_hit else "miss",
                "scraper": "hit" if scraper_cache_hit else "miss",
            },
            # Phase 151.1: 캐시 상태 뱃지 (UI 표시용)
            "cache_badge": {
                "label": "🟡 캐시 결과" if analysis_cache_hit else "🟢 새로 분석됨",
                "level": "hit" if analysis_cache_hit else "miss",
            },
        }
        _record_analyze_event(
            analysis=analysis,
            page_url=page_url,
            scraper_called=bool(page_url),
        )
        listing_id = str(uuid.uuid4())
        return jsonify({
            "ok": True,
            "listing_id": listing_id,
            "analysis": analysis,
            "photos": listing_images(analysis),
            "confidence_badges": confidence_badges,
            "debug_panel": debug_panel,
        })
    except Exception as exc:
        logger.warning("AI 분석 오류: %s", exc)
        return jsonify({"ok": False, "error": "AI 분석 중 오류가 발생했습니다."}), 500


@ai_api_bp.post("/generate")
def api_generate():
    """제목/설명/태그/가격 생성 API.

    Request JSON: {listing_id, analysis, markets, language, price_mode}
    Response: {ok, markets: {market: {title, description, tags, category_code, suggested_price_krw}}}
    """
    if not _ENABLED:
        return jsonify({"ok": False, "error": "지금은 AI 상품 설명 작성을 사용할 수 없어요."}), 403

    data = request.get_json(force=True) or {}
    analysis = data.get("analysis") or {}
    markets = data.get("markets") or _DEFAULT_MARKETS
    language = str(data.get("language") or _DEFAULT_LANG)
    price_mode = str(data.get("price_mode") or "auto")

    try:
        from src.ai_listing.generator import (
            build_listing_content,
            generate_title,
            generate_description,
            generate_tags,
        )
        from src.ai_listing.category_mapper import get_category_code
        from src.ai_listing.price_suggester import suggest_price

        result: Dict[str, Any] = {}
        for market in markets:
            listing = build_listing_content(analysis, market, language)
            result[market] = {
                "title": generate_title(analysis, market, language),
                "description": generate_description(analysis, market, language),
                "description_original": listing.get("description_original", ""),
                "description_kr": listing.get("description_kr", ""),
                "description_translation_status": listing.get("description_translation_status", ""),
                "tags": generate_tags(analysis, language),
                "category_text": listing.get("category_text", ""),
                "brand": listing.get("brand", ""),
                "colors": listing.get("colors", []),
                "sizes": listing.get("sizes", []),
                "variants": listing.get("variants", []),
                "material": listing.get("material", ""),
                "variant_count": len(listing.get("variants", [])),
                "category_code": get_category_code(listing.get("category_text", "") or analysis.get("category", ""), market),
                **suggest_price(analysis, market, mode=price_mode),
            }

        return jsonify({"ok": True, "markets": result})
    except Exception as exc:
        logger.warning("AI 생성 오류: %s", exc)
        return jsonify({"ok": False, "error": "콘텐츠 생성 중 오류가 발생했습니다."}), 500


@ai_api_bp.post("/publish")
def api_publish():
    """멀티마켓 동시 등록 API.

    Request JSON: {listing_id, markets, market_data, analysis, language}
    Response: {ok, results}
    """
    if not _ENABLED:
        return jsonify({"ok": False, "error": "지금은 AI 상품 설명 작성을 사용할 수 없어요."}), 403

    # Z6(2026-10-06): 이 경로는 인증도 셀러 자격 주입도 없이 서버 환경변수(= 오너 상점 키)로 바로
    #   등록했다 — 로그인 안 한 사람도 오너 쇼피파이·WC·쿠팡에 올릴 수 있었다. 로그인 필수 +
    #   셀러 자격 컨텍스트(공개 가입자는 자기 저장값만, `seller_market_env`).
    from flask import session
    seller_id = str(session.get("user_id") or session.get("user_email") or "")
    if not seller_id:
        return jsonify({"ok": False, "error": "로그인이 필요합니다."}), 401

    data = request.get_json(force=True) or {}
    listing_id = str(data.get("listing_id") or "").strip()
    if not listing_id:
        # Older clients may omit the draft ID. Retrying the same analysis must reuse its key.
        import hashlib
        import json
        identity = json.dumps(data.get("analysis") or {}, sort_keys=True)
        listing_id = hashlib.sha256(identity.encode()).hexdigest()[:32]
    markets = data.get("markets") or _DEFAULT_MARKETS
    market_data = data.get("market_data") or {}
    retry_checks = None
    if data.get("confirm_duplicate") is True:
        retry_checks = data.get("registration_checks")
        if (not isinstance(markets, list) or len(markets) != 1 or markets[0] not in ("coupang", "smartstore")
                or not isinstance(retry_checks, dict) or list(retry_checks) != markets):
            return jsonify(ok=False, error="확인한 마켓 한 곳만 다시 등록해 주세요."), 400
    analysis = data.get("analysis") or {}
    language = str(data.get("language") or _DEFAULT_LANG)

    try:
        from src.ai_listing.multi_publisher import _MARKET_CODE_MAP, publish_to_markets, validate_listing_images
        from src.seller_console import market_credentials as mc

        try:
            validate_listing_images(analysis)
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        product_data = {
            "listing_id": listing_id,
            "_seller_id": seller_id,
            "_registration_checks": retry_checks,
            "analysis": analysis,
            "language": language,
            "market_data": market_data,
        }
        with mc.seller_market_env(seller_id, [_MARKET_CODE_MAP.get(m) or m for m in markets]):
            result = publish_to_markets(
                ai_listing_id=listing_id,
                product_data=product_data,
                markets=markets,
            )
        return jsonify({"ok": True, "results": result.to_dict()})
    except Exception as exc:
        logger.warning("AI 등록 오류: %s", exc)
        return jsonify({"ok": False, "error": "마켓 등록 중 오류가 발생했습니다."}), 500


@ai_api_bp.get("/status/<listing_id>")
def api_status(listing_id: str):
    """등록 상태 조회."""
    return jsonify({
        "ok": True,
        "listing_id": listing_id,
        "status": "done",
        "message": "mock status",
    })


def ai_listing_stats() -> Dict[str, Any]:
    """AI 등록 24h 통계."""
    from src.ai_listing.analyzer import cache_stats
    from src.ai_listing.multi_publisher import publisher_stats
    from src.ai_listing.url_scraper import scraper_cache_stats

    cache = cache_stats()
    scraper_cache = scraper_cache_stats()
    pub = publisher_stats()
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    events = [e for e in _analyze_events if e.get("at") and e["at"] >= cutoff]
    attempts = len(events)
    scraper_called = sum(1 for e in events if e.get("scraper_called"))
    scraper_http_200 = sum(1 for e in events if e.get("http_200"))
    json_ld_found = sum(1 for e in events if e.get("json_ld"))
    og_found = sum(1 for e in events if e.get("og_tags"))
    cache_hits = sum(1 for e in events if e.get("cache_hit"))
    price_extracted = sum(1 for e in events if e.get("price_extracted"))
    fx_conversion_used = sum(1 for e in events if e.get("fx_conversion_used"))
    avg_variants = (
        round(sum(int(e.get("variants_count", 0)) for e in events) / attempts, 2)
        if attempts else 0.0
    )
    avg_fields = (
        round(sum(int(e.get("extracted_fields", 0)) for e in events) / attempts, 2)
        if attempts else 0.0
    )
    prompt_counts = Counter(str(e.get("prompt_version", "unknown")) for e in events)
    v1_pct = round((prompt_counts.get("v1", 0) / attempts) * 100, 1) if attempts else 0.0
    v2_pct = round((prompt_counts.get("v2_explicit_fields", 0) / attempts) * 100, 1) if attempts else 0.0

    def _pct(num: int, den: int) -> float:
        return round((num / den) * 100, 1) if den else 0.0

    return {
        "enabled": _ENABLED,
        "vision_provider": os.getenv("AI_LISTING_VISION_PROVIDER", "mock"),
        "vision_model": os.getenv("AI_LISTING_VISION_MODEL", "gpt-4o-mini"),
        "max_daily_per_user": _MAX_DAILY_PER_USER,
        "default_markets": _DEFAULT_MARKETS,
        "cache_active": cache.get("active", 0),
        "cache_ttl_hours": cache.get("ttl_hours", 24),
        "attempts_24h": attempts,
        "scraper_call_rate_pct": _pct(scraper_called, attempts),
        "scraper_http_200_rate_pct": _pct(scraper_http_200, scraper_called),
        "json_ld_extraction_rate_pct": _pct(json_ld_found, scraper_called),
        "og_extraction_rate_pct": _pct(og_found, scraper_called),
        "avg_extracted_fields_10": avg_fields,
        "cache_hit_rate_pct": _pct(cache_hits, attempts),
        "jsonld_priority_enabled": os.getenv("AI_LISTING_JSONLD_PRIORITY", "1") == "1",
        "price_auto_extract_success_rate_pct": _pct(price_extracted, scraper_called),
        "avg_variants_detected": avg_variants,
        "fx_conversion_used_count": fx_conversion_used,
        "prompt_distribution": dict(prompt_counts),
        "prompt_v1_pct": v1_pct,
        "prompt_v2_pct": v2_pct,
        "scraper_cache_active": scraper_cache.get("active", 0),
        **pub,
    }
