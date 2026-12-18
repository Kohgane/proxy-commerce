"""src/seller_console/data_aggregator.py — 셀러 대시보드 데이터 수집기 (Phase 122).

기존 모듈에서 데이터를 graceful import로 수집.
모듈 미존재 또는 오류 시 mock 데이터 반환.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# 환율 네트워크 차단 환경변수 (CD Staging 안정화)
_FX_DISABLE_NETWORK = os.getenv("FX_DISABLE_NETWORK", "0") == "1"


def _safe_import(module_path: str, attr: str = None) -> Optional[Any]:
    """모듈/속성을 안전하게 임포트. 실패 시 None 반환."""
    try:
        import importlib
        mod = importlib.import_module(module_path)
        if attr:
            return getattr(mod, attr, None)
        return mod
    except Exception:
        return None


# ---------------------------------------------------------------------------
# 오늘 KPI 데이터
# ---------------------------------------------------------------------------

def get_today_kpi(seller_id: Any = None, seller_ids: Any = None) -> Dict[str, Any]:
    """오늘 KPI 카드 데이터 반환 (주문수, GMV, 마진, 신규 수집).

    실데이터 우선: 오늘 수집 건수는 collect_history_store(실 저장소)에서 집계.
    GMV/마진/주문수는 seller_report 모듈이 있으면 사용, 없으면 0(가짜 값 금지).
    Phase 209: 하드코딩 목업 제거 — 데이터 없으면 정직하게 0.
    Phase 244(v3 P0-2): seller_id를 받아 '오늘 수집'을 해당 셀러로 격리 집계 →
    대시보드 카운트가 수집 이력 리스트(같은 seller_id 필터)와 항상 일치(가짜 카운트 박멸).
    """
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    data: Dict[str, Any] = {
        "date": today,
        "order_count": 0,
        "gmv_krw": 0,
        "margin_krw": 0,
        "margin_pct": 0.0,
        "new_products_collected": 0,
        "is_mock": True,
    }
    has_real = False

    # 오늘 수집 건수 — 실 저장소(collect_history_store)에서 셀러별 집계(이력 리스트와 동일 필터)
    try:
        from .collect_history_store import summary as collect_summary
        # 이력 리스트와 동일 필터 — 식별자 집합(user_id+email)이 있으면 그걸로(관용 매칭, v9).
        s = collect_summary(days=2, seller_id=seller_id, seller_ids=seller_ids)
        if isinstance(s, dict):
            data["new_products_collected"] = int(s.get("today", 0) or 0)
            has_real = True
    except Exception as exc:
        logger.debug("collect_history 오늘 수집 집계 실패: %s", exc)

    try:
        # Phase 114: seller_report 모듈에서 오늘 요약 조회 시도 (GMV/마진/주문수)
        seller_report_mod = _safe_import("src.seller_report")
        if seller_report_mod and hasattr(seller_report_mod, "get_daily_summary"):
            summary = seller_report_mod.get_daily_summary(today)
            if summary:
                data.update(summary)
                has_real = True
    except Exception as exc:
        logger.debug("seller_report 데이터 조회 실패: %s", exc)

    if has_real:
        data["is_mock"] = False
    return data


# ---------------------------------------------------------------------------
# 수집 큐 상태
# ---------------------------------------------------------------------------

def get_collect_queue_status() -> Dict[str, Any]:
    """수집 큐 상태 반환 (대기/번역중/검수중/업로드완료).

    Phase 17 (collectors) 모듈 재사용.
    """
    # Phase 209: 하드코딩 목업(3/1/2/8) 제거 — 실 큐 모듈 없으면 정직하게 0.
    data = {
        "pending": 0,
        "translating": 0,
        "reviewing": 0,
        "uploaded": 0,
        "total": 0,
        "is_mock": True,
    }

    try:
        collectors_mod = _safe_import("src.collectors")
        if collectors_mod and hasattr(collectors_mod, "get_queue_status"):
            status = collectors_mod.get_queue_status()
            if status:
                data.update(status)
                data["is_mock"] = False
    except Exception as exc:
        logger.debug("collectors 큐 상태 조회 실패: %s", exc)

    return data


# ---------------------------------------------------------------------------
# 마켓별 상품 상태
# ---------------------------------------------------------------------------

def get_market_product_status() -> Dict[str, Any]:
    """마켓별 상품 상태 반환 (쿠팡/스마트스토어/11번가 활성/품절/문제).

    Phase 71 (marketplace_sync), Phase 109 (channel_sync) 모듈 재사용.
    """
    mock_data = {
        "markets": [
            {
                "market": "coupang",
                "label": "쿠팡",
                "active": 45,
                "out_of_stock": 3,
                "error": 1,
                "total": 49,
            },
            {
                "market": "smartstore",
                "label": "스마트스토어",
                "active": 38,
                "out_of_stock": 5,
                "error": 0,
                "total": 43,
            },
            {
                "market": "elevenst",
                "label": "11번가",
                "active": 22,
                "out_of_stock": 2,
                "error": 2,
                "total": 26,
            },
        ],
        "is_mock": True,
    }

    try:
        channel_sync_mod = _safe_import("src.channel_sync")
        if channel_sync_mod and hasattr(channel_sync_mod, "get_market_status"):
            status = channel_sync_mod.get_market_status()
            if status:
                mock_data.update(status)
                mock_data["is_mock"] = False
    except Exception as exc:
        logger.debug("channel_sync 마켓 상태 조회 실패 (mock 사용): %s", exc)

    return mock_data


# ---------------------------------------------------------------------------
# 소싱처 알림
# ---------------------------------------------------------------------------

def get_sourcing_alerts() -> Dict[str, Any]:
    """소싱처 알림 반환 (가격 변동/재고 변동/신상).

    Phase 108 (source_monitor) 모듈 재사용.
    """
    # Phase 209: 가짜 [Mock] 알림 제거 — 실 source_monitor 알림 없으면 빈 목록(정직).
    data: Dict[str, Any] = {
        "alerts": [],
        "count": 0,
        "is_mock": True,
    }

    try:
        source_monitor_mod = _safe_import("src.source_monitor")
        if source_monitor_mod and hasattr(source_monitor_mod, "get_recent_alerts"):
            alerts = source_monitor_mod.get_recent_alerts(limit=5)
            if alerts:
                data["alerts"] = alerts
                data["count"] = len(alerts)
                data["is_mock"] = False
    except Exception as exc:
        logger.debug("source_monitor 알림 조회 실패: %s", exc)

    return data


# ---------------------------------------------------------------------------
# 반품/CS 대기
# ---------------------------------------------------------------------------

def get_returns_cs_status() -> Dict[str, Any]:
    """반품/CS 대기 현황 반환.

    Phase 118 (returns_automation) 모듈 재사용.
    """
    mock_data = {
        "pending_returns": 2,
        "pending_cs": 4,
        "escalated": 1,
        "is_mock": True,
    }

    try:
        returns_mod = _safe_import("src.returns_automation")
        if returns_mod and hasattr(returns_mod, "get_pending_summary"):
            summary = returns_mod.get_pending_summary()
            if summary:
                mock_data.update(summary)
                mock_data["is_mock"] = False
    except Exception as exc:
        logger.debug("returns_automation 상태 조회 실패 (mock 사용): %s", exc)

    return mock_data


# ---------------------------------------------------------------------------
# 자동 구매 큐
# ---------------------------------------------------------------------------

def get_auto_purchase_queue() -> Dict[str, Any]:
    """자동 구매 큐 반환.

    Phase 96/101 (auto_purchase) 모듈 재사용.
    """
    mock_data = {
        "waiting": 3,
        "processing": 1,
        "completed_today": 7,
        "failed": 0,
        "is_mock": True,
    }

    try:
        auto_purchase_mod = _safe_import("src.auto_purchase")
        if auto_purchase_mod and hasattr(auto_purchase_mod, "get_queue_summary"):
            summary = auto_purchase_mod.get_queue_summary()
            if summary:
                mock_data.update(summary)
                mock_data["is_mock"] = False
    except Exception as exc:
        logger.debug("auto_purchase 큐 조회 실패 (mock 사용): %s", exc)

    return mock_data


# ---------------------------------------------------------------------------
# 환율 데이터
# ---------------------------------------------------------------------------

_FX_CACHE: Dict[str, Any] = {"data": None, "ts": 0.0}
_FX_TTL = float(os.getenv("FX_CACHE_TTL_SEC", "600"))   # 기본 10분(환율은 자주 안 바뀜)


def get_fx_rates() -> Dict[str, Any]:
    """환율 데이터(프로세스 TTL 캐시) — 페이지마다 외부 환율 API를 다시 부르지 않는다(속도).

    오너: '세션당 반복 호출 캐시(환율)'. 드로어 등에서 매번 frankfurter/외부 호출이 수백 ms를
    잡아먹던 것을 10분 캐시로 제거. FX_DISABLE_NETWORK/env 폴백은 그대로.
    """
    import time as _t
    now = _t.time()
    c = _FX_CACHE.get("data")
    if c is not None and (now - _FX_CACHE.get("ts", 0.0)) < _FX_TTL:
        return c
    if c is not None:
        # 감독 12-09 아침 1: 묵은 값이 있으면 **그 값을 바로 돌려주고** 뒤에서 다시 받는다 —
        #   10분마다 한 사람이 환율 API를 기다리던 것(대시보드에서 수 초)을 없앤다. 값의 `updated_at`은 받은 때 그대로다.
        _fx_refresh_async()
        return c
    data = _compute_fx_rates()
    _FX_CACHE["data"] = data
    _FX_CACHE["ts"] = now
    return data


_FX_BUSY = {"on": False}


def _fx_refresh_async() -> None:
    if _FX_BUSY["on"]:
        return
    _FX_BUSY["on"] = True

    def _work():
        import time as _t
        try:
            data = _compute_fx_rates()
            _FX_CACHE["data"] = data
            _FX_CACHE["ts"] = _t.time()
        except Exception as exc:                                   # noqa: BLE001 — 실패하면 묵은 값을 그대로 둔다
            logger.warning("환율 뒤에서 받기 실패: %s", type(exc).__name__)
        finally:
            _FX_BUSY["on"] = False
    import threading
    threading.Thread(target=_work, name="fx-refresh", daemon=True).start()


def warm_fx_async() -> None:
    """서버가 뜰 때 한 번 — 첫 화면이 환율 API를 기다리지 않게 뒤에서 미리 받는다(값이 이미 있으면 아무것도 안 함)."""
    if _FX_CACHE.get("data") is None and not _FX_BUSY["on"]:
        _fx_refresh_async()


def _compute_fx_rates() -> Dict[str, Any]:
    """환율 실계산(캐시 미스 시). Phase 19 (fx) 모듈 재사용. FX_DISABLE_NETWORK 가드."""
    mock_data = {
        "USD": 1370.5,
        "JPY": 9.12,
        "CNY": 188.4,
        "EUR": 1485.0,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "is_mock": True,
        "source": "default",
    }

    if _FX_DISABLE_NETWORK:
        logger.debug("FX_DISABLE_NETWORK 활성화 — mock 환율 사용")
        return mock_data

    try:
        from src.fx.provider import FXProvider  # type: ignore
        provider = FXProvider()
        rates = provider.get_rates()
        # 일부 통화가 빠진 표에 예시 환율을 채워 실시간 값으로 표시하지 않는다.
        if rates and rates.get("provider") and all(k in rates for k in ("USDKRW", "JPYKRW", "EURKRW", "CNYKRW")):
            result = {}
            if "USDKRW" in rates:
                result["USD"] = float(rates["USDKRW"])
            if "JPYKRW" in rates:
                result["JPY"] = float(rates["JPYKRW"])
            if "EURKRW" in rates:
                result["EUR"] = float(rates["EURKRW"])
            if "CNYKRW" in rates:
                result["CNY"] = float(rates["CNYKRW"])
            result["updated_at"] = rates.get("fetched_at") or ""
            result["source"] = rates["provider"]
            result["is_mock"] = False
            # F51-b 6(09-27 실측): FXProvider는 API가 다 실패하면 `env` 폴백(설정값·고정값)을 **fetched_at=지금**으로
            #   돌려준다. 그걸 실시간이라 부르면 화면이 「실시간 · 방금」이라 거짓말을 한다 → 고정값으로 표기.
            if str(rates.get("provider") or "") == "env":
                result["is_mock"] = True
                result["updated_at"] = ""
            return result
    except Exception as exc:
        logger.debug("FXProvider 환율 조회 실패 (mock 사용): %s", exc)

    # 환경변수 폴백
    env_usd = os.getenv("FX_USDKRW")
    env_jpy = os.getenv("FX_JPYKRW")
    env_eur = os.getenv("FX_EURKRW")
    env_cny = os.getenv("FX_CNYKRW")
    if any([env_usd, env_jpy, env_eur, env_cny]):
        result = dict(mock_data)
        if env_usd:
            result["USD"] = float(env_usd)
        if env_jpy:
            result["JPY"] = float(env_jpy)
        if env_eur:
            result["EUR"] = float(env_eur)
        if env_cny:
            result["CNY"] = float(env_cny)
        result["source"] = "env"
        result["is_mock"] = False
        return result

    return mock_data


# ---------------------------------------------------------------------------
# 마진 계산
# ---------------------------------------------------------------------------

def calculate_margin(
    buy_price: float,
    currency: str,
    shipping_fee: float = 0.0,
    customs_rate: float = 0.0,
    market_fee_rate: float = 0.0,
    pg_fee_rate: float = 0.0,
    target_margin_pct: Optional[float] = None,
    fx_rates: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """마진 계산 — 식은 `src/price.py` 한 곳(도착원가 · 판매가 · 남는 비율)을 그대로 부른다.

    Args:
        buy_price: 매입가 (원래 통화)
        currency: 매입 통화 코드 (USD/JPY/CNY/EUR)
        shipping_fee: 배송비 (KRW)
        customs_rate: 관세율 (%)
        market_fee_rate: 마켓 수수료율 (%)
        pg_fee_rate: PG 수수료율 (%)
        target_margin_pct: 목표 마진율 (%). 안 주면 등록 창과 같은 기본값
        fx_rates: 환율 딕셔너리 (None이면 get_fx_rates() 사용)

    Returns:
        계산 결과 딕셔너리
    """
    if fx_rates is None:
        fx_rates = get_fx_rates()

    from decimal import Decimal
    from src.price import landed_cost_krw, net_margin_pct, policy_sell_price
    from src.price import target_margin_pct as _default_margin

    target_margin_pct = _default_margin() if target_margin_pct is None else target_margin_pct
    rate = 1.0 if currency == "KRW" else fx_rates.get(currency)
    if not rate:
        raise ValueError(f"지원하지 않는 통화: {currency}")   # 1:1 로 치면 외화 원가가 원화로 둔갑한다
    buy_price_krw = buy_price * rate
    landed = landed_cost_krw(buy_price_krw, "KRW", fx_rates={"JPYKRW": Decimal("1")}, forwarder_fee=0,
                             shipping_fee=shipping_fee, customs_rate=customs_rate / 100)
    cost_krw = float(landed)
    customs_amount = cost_krw - buy_price_krw - shipping_fee
    fee = Decimal(str(market_fee_rate)) + Decimal(str(pg_fee_rate))
    sell = policy_sell_price(landed, None, target_margin_pct, domestic_shipping=0, commission=fee)
    sell_price_krw = float(sell)
    net = net_margin_pct(sell, landed, None, domestic_shipping=0, commission=fee)
    actual_margin_pct = float(net or 0)
    actual_margin_krw = sell_price_krw * actual_margin_pct / 100
    breakeven_krw = float(policy_sell_price(landed, None, 0, domestic_shipping=0, commission=fee))

    return {
        "buy_price": buy_price,
        "currency": currency,
        "buy_price_krw": round(buy_price_krw),
        "customs_amount_krw": round(customs_amount),
        "shipping_fee_krw": round(shipping_fee),
        "cost_krw": round(cost_krw),
        "sell_price_krw": round(sell_price_krw),
        "actual_margin_krw": round(actual_margin_krw),
        "actual_margin_pct": round(actual_margin_pct, 2),
        "breakeven_krw": round(breakeven_krw),
        "target_margin_pct": target_margin_pct,
        "fx_rate_used": rate,
    }
