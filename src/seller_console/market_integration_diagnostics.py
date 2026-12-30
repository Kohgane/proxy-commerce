from __future__ import annotations

import re

import os
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any


MARKET_GUIDES: dict[str, dict[str, Any]] = {
    "coupang": {
        "label": "Coupang",
        "docs_path": "docs/operations/COUPANG.md",
        "required_env": ["COUPANG_VENDOR_ID", "COUPANG_ACCESS_KEY", "COUPANG_SECRET_KEY"],
        "required_scopes": ["상품 조회", "상품 등록/수정", "주문 조회", "배송 처리"],
        "check_locations": ["/admin/diagnostics", "/seller/markets", "Coupang Wing 판매자센터"],
    },
    "smartstore": {
        "label": "Naver Smartstore",
        "docs_path": "docs/operations/NAVER_SMARTSTORE.md",
        "required_env": ["NAVER_COMMERCE_CLIENT_ID", "NAVER_COMMERCE_CLIENT_SECRET", "NAVER_COMMERCE_API_BASE"],
        "required_scopes": ["상품 조회", "상품 등록/수정", "주문 조회", "발송 처리"],
        "check_locations": ["/admin/diagnostics", "/seller/markets", "네이버 커머스API센터"],
    },
    "11st": {
        "label": "11st",
        "docs_path": "docs/operations/ELEVENST.md",
        "required_env": ["ELEVENST_API_KEY"],
        "required_scopes": ["상품 조회", "상품 등록/수정", "주문 조회", "배송 처리"],
        "check_locations": ["/admin/diagnostics", "/seller/markets", "11번가 seller office"],
    },
    "shopify": {
        "label": "쇼피파이",
        "docs_path": "docs/operations/SHOPIFY_MARKET.md",
        "required_env": ["SHOPIFY_CLIENT_ID", "SHOPIFY_CLIENT_SECRET", "SHOPIFY_AUTO_TOKEN", "SHOPIFY_API_VERSION", "SHOPIFY_SHOP"],
        "required_scopes": ["read_products", "write_products", "read_inventory", "write_inventory", "read_orders", "write_orders"],
        "check_locations": ["/admin/diagnostics", "/seller/markets", "쇼피파이 관리자 > Apps"],
    },
    "woocommerce": {
        "label": "WooCommerce",
        "docs_path": "docs/operations/WOOCOMMERCE_MARKET.md",
        "required_env": ["WC_URL", "WC_KEY", "WC_SECRET"],
        "required_scopes": ["Read", "Write"],
        "check_locations": ["/admin/diagnostics", "/seller/markets", "WordPress 관리자 > WooCommerce > REST API"],
    },
}

_STATUS_BADGES = {
    "connected": {"label": "connected", "class_name": "pc-market-badge pc-market-badge-connected", "icon": "✅", "title": "연결됨"},
    "token_missing": {"label": "token_missing", "class_name": "pc-market-badge pc-market-badge-token-missing", "icon": "🪪", "title": "연결 키 없음"},
    "token_expired": {"label": "token_expired", "class_name": "pc-market-badge pc-market-badge-token-expired", "icon": "⏰", "title": "연결 키 만료"},
    "scope_insufficient": {"label": "scope_insufficient", "class_name": "pc-market-badge pc-market-badge-scope-insufficient", "icon": "🔐", "title": "권한 부족"},
    "api_error": {"label": "api_error", "class_name": "pc-market-badge pc-market-badge-api-error", "icon": "⚠️", "title": "연결 오류"},
    # 12-31: 닿지 못함·허용 주소 — 모양은 「확인 실패」와 같고 이름만 다르다(화면이 사유를 골라 말한다).
    "unreachable": {"label": "unreachable", "class_name": "pc-market-badge pc-market-badge-api-error", "icon": "⚠️", "title": "연결 안 됨"},
    "address_blocked": {"label": "address_blocked", "class_name": "pc-market-badge pc-market-badge-api-error", "icon": "⚠️", "title": "허용 주소 확인"},
}


@contextmanager
def _temporary_env(**updates: str | None):
    original = {name: os.environ.get(name) for name in updates}
    try:
        for name, value in updates.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        yield
    finally:
        for name, value in original.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _step(ok: bool, market: str, step: str, *, error_code: str = "", hint: str = "", detail: str = "", raw: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "ok": bool(ok),
        "market": market,
        "step": step,
        "error_code": error_code,
        "hint": hint,
        "detail": detail,
        "raw": raw or {},
    }


# S2 — 11번가 `-997` = "등록된 API 정보 없음". 키 형식이 맞아도 **셀러오피스에서 OpenAPI
#   서비스를 신청·발급하지 않았거나 호출 IP가 허용 목록에 없으면** 이 코드가 온다.
#   여태 `api_error`로 뭉개져 화면엔 "API 연결 실패"만 떴다 — 무엇을 해야 하는지가 없었다.
#   ※ `\b-997\b`는 못 쓴다 — `\b`가 `-` 앞에 오면 **직전이 단어문자여야** 성립해서
#     "응답 코드 -997"(공백 뒤)은 안 잡힌다. 숫자 경계로 직접 막는다.
_ELEVENST_NOT_REGISTERED_RE = re.compile(r"resultCode[^0-9\-]{0,12}-?997|(?<![\d.])-997(?![\d.])")


# 12-31 걸어보기 10: 마켓에 **닿지 못한 것**(끊김·시간 초과·마켓 쪽 장애)은 키 문제가 아니다 — 「키가 만료됐어요」로 보내면
#   멀쩡한 키를 다시 발급받게 된다. 연결 오류 글에는 주소(…/oauth2/token)가 들어 있어 `token` 낱말만으로는 판단하지 않는다.
_UNREACHABLE_WORDS = ("timeout", "timed out", "max retries", "nameresolution", "name resolution", "getaddrinfo",
                      "connection", "connecterror", "sslerror", "network is unreachable", "릴레이")
_UNREACHABLE_HTTP_RE = re.compile(r"http (?:5\d\d|429)\b")
_ADDRESS_BLOCKED_WORDS = ("ip_not_allowed", "허용되지 않은 ip")
_AUTH_WORDS = ("unauthorized", "invalid_client", "invalid_token", "invalid token", "token expired",
               "expired token", "인증")


def _parse_error_code(detail: str, *, fallback: str = "api_error") -> str:
    normalized = (detail or "").lower()
    if _ELEVENST_NOT_REGISTERED_RE.search(detail or ""):
        return "openapi_not_registered"
    if any(word in normalized for word in _ADDRESS_BLOCKED_WORDS):
        return "address_blocked"
    if any(word in normalized for word in ("http 401", "invalid access token", "access token expired", "expired access token")):
        return "token_expired"
    if _UNREACHABLE_HTTP_RE.search(normalized) or any(word in normalized for word in _UNREACHABLE_WORDS):
        return "unreachable"
    if any(word in normalized for word in _AUTH_WORDS):
        return "token_expired"
    if "http 403" in normalized or "scope" in normalized or "권한" in normalized:
        return "scope_insufficient"
    return fallback


def _shopify_read_step() -> dict[str, Any]:
    from src.markets.adapters.shopify import ShopifyAdapter

    raw = ShopifyAdapter().check_connection()
    if raw.get("ok"):
        detail = " / ".join(filter(None, [
            str(raw.get("shop_name") or "").strip(),
            str(raw.get("shop_domain") or "").strip(),
            str(raw.get("plan_name") or "").strip(),
            (f"API {raw.get('api_version')}" if raw.get("api_version") else ""),   # v61 STEP2: 버전 표기
        ]))
        return _step(True, "shopify", "read_connection", hint="상점 연결을 확인했어요.", detail=detail or "쇼피파이 연결 확인 완료", raw=raw)

    http_status = int(raw.get("http_status") or 0)
    # v61 STEP2: 실패 지점 구분(미설정/401/403/429/5xx). api_error 뭉뚱그림 금지 — 셀러 친화 문장으로.
    error_code = "api_error"
    if raw.get("status") == "not_configured":
        error_code = "token_missing"
    elif http_status == 401:
        error_code = "token_expired"
    elif http_status == 403 or raw.get("status") == "scope_insufficient":
        error_code = "scope_insufficient"
    elif http_status in (429, 503, 504) or raw.get("status") == "unreachable":
        error_code = "unreachable"
    _field_labels = {
        "SHOPIFY_SHOP": "상점 도메인",
        "SHOPIFY_CLIENT_ID": "Client ID",
        "SHOPIFY_CLIENT_SECRET": "Client Secret",
        "SHOPIFY_AUTO_TOKEN": "접근 토큰",
    }
    _missing = [_field_labels.get(str(k), str(k).removeprefix("SHOPIFY_")) for k in (raw.get("missing_env") or [])]
    _http_label = (
        "인증 정보를 확인해 주세요" if http_status == 401
        else "권한이 부족해요" if http_status == 403
        else "상점 주소를 찾지 못했어요" if http_status == 404
        else "요청이 몰려 잠시 지연됐어요" if http_status == 429
        else "마켓 서버 응답이 지연되고 있어요" if http_status >= 500
        else ""
    )
    _detail_bits = [
        (f"비어 있는 항목: {', '.join(_missing)}" if _missing else ""),          # 값 미표시 — 쉬운 이름만
        _http_label,
        str(raw.get("reason") or raw.get("message") or "").strip(),
    ]
    return _step(False, "shopify", "read_connection", error_code=error_code,
                 hint="",
                 detail=" · ".join([b for b in _detail_bits if b]) or "쇼피파이 연결 실패", raw=raw)


def _adapter_health_step(market: str) -> dict[str, Any]:
    adapter_specs = {
        "coupang": ("src.seller_console.market_adapters.coupang_adapter", "CoupangAdapter"),
        "smartstore": ("src.seller_console.market_adapters.smartstore_adapter", "SmartStoreAdapter"),
        "11st": ("src.seller_console.market_adapters.eleven_adapter", "ElevenAdapter"),
        "woocommerce": ("src.seller_console.market_adapters.woocommerce_adapter", "WooCommerceAdapter"),
    }
    module_path, class_name = adapter_specs[market]

    import importlib

    module = importlib.import_module(module_path)
    adapter_cls = getattr(module, class_name)
    with _temporary_env(ADAPTER_DRY_RUN=None):
        raw = adapter_cls().health_check()

    status = str(raw.get("status") or "").strip().lower()
    detail = str(raw.get("detail") or "").strip()
    hint = str(raw.get("hint") or "").strip()
    if status == "ok":
        return _step(True, market, "read_connection", hint=hint or "실제 연결 확인 성공", detail=detail or "연결 성공", raw=raw)
    if status == "missing":
        return _step(False, market, "read_connection", error_code="token_missing", hint=hint or "필수 연결 정보를 먼저 입력해 주세요.", detail=detail, raw=raw)
    return _step(False, market, "read_connection", error_code=_parse_error_code(detail), hint=hint, detail=detail or status or "연결 실패", raw=raw)


def _build_write_probe(market: str) -> dict[str, Any]:
    base = {
        "name": "[연동 스모크] Dry Run Product",
        "title": "[연동 스모크] Dry Run Product",
        "description": "safe dry-run validation only",
        "salePrice": 10000,
        "regular_price": "10000",
        "price": "10000",
        "stock_quantity": 1,
        "sku": f"SMOKE-{market.upper()}",
    }
    if market == "coupang":
        return {"displayProductName": base["title"], "sellerProductName": base["title"], "salePrice": 10000}
    if market == "smartstore":
        return {"name": base["title"], "salePrice": 10000, "stockQuantity": 1}
    if market == "11st":
        return {"prdNm": base["title"], "selPrc": 10000, "prdStatCd": "01"}
    if market == "woocommerce":
        return {"name": base["title"], "type": "simple", "regular_price": "10000", "sku": base["sku"]}
    if market == "shopify":
        return {"title": base["title"], "body_html": base["description"], "variants": [{"sku": base["sku"], "price": "10000"}]}
    return base


def _write_dry_run_step(market: str) -> dict[str, Any]:
    adapter_specs = {
        "coupang": ("src.seller_console.market_adapters.coupang_adapter", "CoupangAdapter"),
        "smartstore": ("src.seller_console.market_adapters.smartstore_adapter", "SmartStoreAdapter"),
        "11st": ("src.seller_console.market_adapters.eleven_adapter", "ElevenAdapter"),
        "shopify": ("src.seller_console.market_adapters.shopify_adapter", "ShopifyAdapter"),
        "woocommerce": ("src.seller_console.market_adapters.woocommerce_adapter", "WooCommerceAdapter"),
    }
    module_path, class_name = adapter_specs[market]

    import importlib

    module = importlib.import_module(module_path)
    adapter_cls = getattr(module, class_name)
    with _temporary_env(ADAPTER_DRY_RUN="1"):
        raw = adapter_cls().upload_product(_build_write_probe(market))

    status = str(raw.get("status") or "").strip().lower()
    detail = str(raw.get("detail") or "").strip()
    if status in {"dry_run", "ok"}:
        return _step(True, market, "write_dry_run", hint="상품을 올리지 않고 등록 준비 상태만 안전하게 점검했어요.", detail=detail or status or "등록 준비 점검 완료", raw=raw)
    if status == "stub":
        return _step(False, market, "write_dry_run", error_code="token_missing", hint="연결 정보가 없어 등록 준비 상태를 점검하지 못했어요.", detail=detail or "연결 정보 미설정", raw=raw)
    return _step(False, market, "write_dry_run", error_code=_parse_error_code(detail), hint="등록 준비 점검에 실패했어요.", detail=detail or status or "등록 준비 점검 실패", raw=raw)


# 오류 코드 → **셀러가 실제로 할 일**. 상태만 빨갛게 칠하면 무엇을 해야 하는지 모른다.
ERROR_ACTIONS: dict[str, str] = {
    # ★ 순서가 곧 처방이다(오너 2026-09-02): **키 승인이 주범, IP는 부차.**
    #   승인 전이면 키가 있어도 -997이 온다 — IP부터 뒤지면 며칠을 버린다.
    "openapi_not_registered": (
        "11번가 셀러오피스에서 OpenAPI 이용 신청/키 발급 상태를 먼저 확인하세요 "
        "— 승인 전이면 키가 있어도 이 오류가 납니다. 승인 후에도 실패하면 허용 IP를 등록하세요."),
    "token_expired": "인증키가 만료됐거나 잘못됐습니다. 마켓에서 재발급해 다시 입력하세요.",
    "scope_insufficient": "발급된 키에 필요한 권한(스코프)이 없습니다. 마켓에서 권한을 추가하세요.",
    "token_missing": "연동 정보가 아직 없습니다. 이 화면에서 키를 입력해 주세요.",
}


def error_action(error_code: str, *, market: str = "") -> str:
    """조치 문구. 모르는 코드는 빈 문자열 — **지어내지 않는다**(가짜 안내 금지).

    IP를 안내해야 하는 문구는 **발신 경로에서 IP를 파생**해 덧붙인다(하드코딩 금지). 게이트
    마켓이면 릴레이 고정 IP, 아니면 서버 아웃바운드다 — 이 판정을 화면마다 다시 쓰면 갈라진다.
    """
    base = ERROR_ACTIONS.get(str(error_code or "").strip(), "")
    if not base or error_code != "openapi_not_registered":
        return base
    try:
        from src import market_relay as mr
        if mr.ip_gated(market or "elevenst"):
            ip = mr.relay_outbound_ip(market)
            return f"{base} 등록할 주소는 고정 중계 IP {ip}입니다." if ip else base
        return f"{base} 11번가는 중계를 거치지 않고 서버에서 바로 나가므로, 호스팅의 아웃바운드 IP를 전부 등록해야 합니다."
    except Exception:
        return base


def market_status_badge(status: str) -> dict[str, str]:
    return _STATUS_BADGES.get(status, _STATUS_BADGES["api_error"])


def normalize_market_diagnostic_result(result: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(result or {})
    raw_timestamp = normalized.get("last_checked_at") or normalized.get("checked_at") or ""
    checked_at = str(raw_timestamp).strip()
    if not checked_at:
        checked_at = datetime.now(timezone.utc).isoformat()
    normalized["checked_at"] = checked_at
    normalized["last_checked_at"] = checked_at
    if not normalized.get("ui") and normalized.get("status"):
        normalized["ui"] = build_market_ui_state(normalized)
    return normalized


def build_market_ui_state(result: dict[str, Any]) -> dict[str, Any]:
    badge = market_status_badge(str(result.get("status") or "api_error"))
    steps = result.get("steps") or []
    first_failure = next((step for step in steps if not step.get("ok")), None)
    status = str(result.get("status") or "api_error")
    cause_text = str(result.get("summary") or (first_failure or {}).get("detail") or (first_failure or {}).get("hint") or "상태를 확인하지 못했습니다.").strip()
    disabled_reason = ""
    action_text = "재시도 전에 운영 가이드를 확인하세요."
    recommended_action = "retry"
    if status == "connected":
        action_text = "추가 조치 없이 마지막 성공 시간과 판매자센터 결과를 함께 점검하세요."
        recommended_action = "connection"
    elif status == "token_missing":
        disabled_reason = "필수 연결 정보를 먼저 입력해 주세요."
        action_text = "마켓 연결 화면에서 필수 연결 정보를 입력한 뒤 연결 확인을 다시 실행하세요."
        recommended_action = "connection"
    elif status == "scope_insufficient":
        disabled_reason = "앱 권한을 보강한 뒤 다시 시도하세요."
        action_text = "판매자센터에서 상품 조회·등록 권한이 켜져 있는지 확인해 주세요."
        recommended_action = "scope"
    elif status == "token_expired":
        disabled_reason = "연결 키 재발급 후 다시 시도하세요."
        action_text = "연결 키를 재발급한 뒤 다시 확인을 눌러 점검하세요."
    elif status == "unreachable":
        action_text = "잠시 후 다시 확인을 눌러 보세요. 키는 그대로 두면 돼요."
    elif status == "address_blocked":
        action_text = "마켓 연결 화면의 주소를 판매자센터 허용 주소에 등록해 주세요."
    else:
        action_text = "다시 확인을 눌러 보고 계속 안 되면 마켓 연결 화면과 판매자센터를 함께 확인해 주세요."
    # 어댑터가 마켓별 정확한 조치 힌트를 제공하면 그것을 우선 노출(일반 상태 문구보다 정확).
    result_hint = str(result.get("hint") or "").strip()
    if result_hint:
        action_text = result_hint
    return {
        "badge_label": badge["label"],
        "badge_class": badge["class_name"],
        "badge_text": badge["title"],
        "summary": str(result.get("summary") or "").strip(),
        "hint": str(result.get("hint") or "").strip(),
        "cause_text": cause_text,
        "action_text": action_text,
        "recommended_action": recommended_action,
        "technical_detail": str((first_failure or {}).get("detail") or "").strip(),
        "disabled_reason": disabled_reason,
    }


# 12-31 사용성 3차(42): 판매자에게 가는 진단 결과에는 개발 낱말을 싣지 않는다. 쇼피파이 확인이 실패하면 응답의
#   summary·hint·steps 에 `client_credentials`·`atkn_`·`GraphQL`·`SHOPIFY_SHOP` 같은 안쪽 말이 그대로 실려 나갔다.
#   상태 코드는 그대로 두고(화면이 그것으로 제 문장을 고른다) 문장은 「무슨 일 + 다음에 할 일」 한 줄로 바꾼다.
#   자세한 원문(단계별 hint·detail·raw, 설정 이름, 문서 경로)은 관리자 응답에만 남는다.
SELLER_SENTENCES: dict[str, str] = {
    "connected": "키와 권한을 확인했어요.",
    "token_missing": "판매자센터에서 발급받은 키를 입력해 주세요.",
    "token_expired": "인증 기간이 끝났어요. 새 키를 입력해 주세요.",
    "scope_insufficient": "판매자센터에서 상품 조회와 등록 권한을 확인해 주세요.",
}
SELLER_FALLBACK_SENTENCE = "마켓에 연결하지 못했어요. 잠시 후 다시 확인해 주세요."


def seller_safe_result(result: dict[str, Any], say=None) -> dict[str, Any]:
    """판매자 화면으로 보낼 진단 결과 — 상태·시각은 그대로, 문장은 쉬운 한 줄, 기술 원문은 뺀다.

    `say` 는 문장을 화면 언어로 옮기는 함수(없으면 한국어 그대로)."""
    src = dict(result or {})
    status = str(src.get("status") or "api_error")
    sentence = SELLER_SENTENCES.get(status, SELLER_FALLBACK_SENTENCE)
    if say:
        sentence = say(sentence)
    out = {key: src[key] for key in ("ok", "market", "label", "status", "checked_at", "last_checked_at") if key in src}
    out["status"] = status
    out["summary"] = sentence
    out["hint"] = ""
    names = {"read_connection": "read", "write_dry_run": "write"}
    out["steps"] = [{"step": names.get(str(step.get("step") or ""), "check"), "ok": bool(step.get("ok")),
                     "error_code": str(step.get("error_code") or "")}
                    for step in (src.get("steps") or []) if isinstance(step, dict)]
    return out


def resolve_market_key(market: str) -> str:
    """진단 레지스트리 키로 정규화. **별칭을 여기 하나에서 흡수한다.**

    ★ 6-b 부검(2026-09-04): 레지스트리는 `11st`로 키를 잡는데 자격증명·화면은 `elevenst`를 쓴다.
      그래서 대시보드 신호줄이 11번가만 **영구 404 → '진단 실패'**였다 — S1에서 잡은 것과 같은
      '코드가 두 벌' 결함이다. 판정 함수는 `market_credentials.canonical_market` 하나만 쓴다.
    """
    key = (market or "").strip().lower()
    if key in MARKET_GUIDES:
        return key
    from .market_credentials import canonical_market
    canon = canonical_market(key)
    for k in MARKET_GUIDES:
        if canonical_market(k) == canon:
            return k
    raise KeyError(key)


def run_market_diagnostic(market: str) -> dict[str, Any]:
    market_key = resolve_market_key(market)

    meta = MARKET_GUIDES[market_key]
    read_step = _shopify_read_step() if market_key == "shopify" else _adapter_health_step(market_key)
    write_step = _write_dry_run_step(market_key)
    steps = [read_step, write_step]

    if not read_step["ok"]:
        status = read_step["error_code"] or "api_error"
        summary = read_step["detail"] or read_step["hint"] or "연결 확인 실패"
        hint = read_step["hint"]
    elif not write_step["ok"]:
        status = write_step["error_code"] or "api_error"
        summary = write_step["detail"] or write_step["hint"] or "등록 준비 점검 실패"
        hint = write_step["hint"]
    else:
        status = "connected"
        summary = "연결과 등록 준비 상태를 확인했어요."
        hint = "마켓 판매자센터에서도 연결 상태를 함께 확인할 수 있어요."

    result = {
        "ok": status == "connected",
        "market": market_key,
        "label": meta["label"],
        "status": status,
        "summary": summary,
        "hint": hint,
        "docs_path": meta["docs_path"],
        "required_env": list(meta["required_env"]),
        "required_scopes": list(meta["required_scopes"]),
        "check_locations": list(meta["check_locations"]),
        "steps": steps,
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }
    return normalize_market_diagnostic_result(result)


def run_all_market_diagnostics() -> list[dict[str, Any]]:
    return [normalize_market_diagnostic_result(run_market_diagnostic(market)) for market in MARKET_GUIDES]
