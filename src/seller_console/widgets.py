"""src/seller_console/widgets.py — 셀러 대시보드 위젯 데이터 빌더 (Phase 122+142).

각 위젯에 필요한 데이터를 data_aggregator에서 수집해 프론트엔드용 딕셔너리로 변환.
- 실제 데이터 있으면 status="real"
- 데이터 0건 → status="empty" (mock 숨김)
- store 오류 또는 DASHBOARD_SHOW_MOCK=1 시에만 → status="mock"
"""
from __future__ import annotations

import logging
import os
from typing import Any, Dict, List

from .data_aggregator import (
    get_auto_purchase_queue,
    get_collect_queue_status,
    get_fx_rates,
    get_market_product_status,
    get_returns_cs_status,
    get_sourcing_alerts,
    get_today_kpi,
)

logger = logging.getLogger(__name__)

_NOT_READY = {"status": "준비 중", "is_mock": True}

# DASHBOARD_SHOW_MOCK=1 시에만 mock 데이터를 is_mock=True로 반환.
# 기본값 0: 오류/빈 데이터 시 mock이 아닌 empty 상태 반환.
_SHOW_MOCK = os.getenv("DASHBOARD_SHOW_MOCK", "0") == "1"


def _safe_call(func, *args, **kwargs) -> Dict[str, Any]:
    """함수 호출 시 예외 발생 시 _NOT_READY 반환.

    DASHBOARD_SHOW_MOCK=0 (기본) 시: 오류 시 empty 상태 반환 (mock 숨김).
    DASHBOARD_SHOW_MOCK=1 시: 기존 mock fallback 유지.
    """
    try:
        result = func(*args, **kwargs)
        if not isinstance(result, dict):
            if _SHOW_MOCK:
                return _NOT_READY
            return {"status": "empty", "is_mock": False}
        # 빈 데이터인지 확인 (is_mock=True이고 SHOW_MOCK=0이면 숨김)
        if result.get("is_mock") and not _SHOW_MOCK:
            # mock 데이터를 empty 상태로 변환
            return {**result, "is_mock": False, "status": "empty"}
        return result
    except Exception as exc:
        logger.warning("위젯 데이터 로드 실패 (%s): %s", func.__name__, exc)
        return dict(_NOT_READY)


def build_kpi_widget(seller_id: Any = None, seller_ids: Any = None) -> Dict[str, Any]:
    """오늘 KPI 카드 위젯 데이터 (seller_id/식별자집합으로 '오늘 수집' 셀러 격리)."""
    data = _safe_call(get_today_kpi, seller_id, seller_ids)
    return {
        "title": "오늘 KPI",
        "type": "kpi",
        "data": data,
    }


def build_collect_queue_widget() -> Dict[str, Any]:
    """수집 큐 상태 위젯 데이터."""
    data = _safe_call(get_collect_queue_status)
    return {
        "title": "수집 큐",
        "type": "queue",
        "data": data,
    }


MARKET_STATUS_KEY = "market_status:all"
#: 어댑터가 「읽었는데 줄이 없다」고 남기는 사유(`market_status_sheets.fetch_all`)
EMPTY_SHEET = "시트 비어있음"


class _NotFromSheet(Exception):
    """시트에서 읽은 값이 아니다(폴백) — 기억하지 않고 이번 화면에만 쓴다."""

    def __init__(self, result):
        super().__init__("not from sheet")
        self.result = result


def market_status_view():
    """**보여 주기용** 마켓 상품 현황 — 대시보드가 열릴 때마다 `catalog` 시트를 통째로 읽지 않는다(감독 12-09 아침 1).

    운영 실측(#1127 배포 뒤 · 심사 계정): 대시보드 3.2초 중 구글 시트 4번이 2.0초 — 전부 이 위젯이었다.
    `MarketStatusService`의 5분 캐시는 **인스턴스 안**에 있는데 위젯이 화면마다 새 인스턴스를 만들어 한 번도 맞지 않았다.
    시트에서 읽은 값만 기억한다(5분 · 묵으면 뒤에서 갱신). 폴백(시트 없음·읽기 실패·빈 시트)은 기억하지 않는다.
    시트에 쓰는 길(`upsert_item`·`bulk_upsert`)이 기억을 지운다."""
    from .market_status_service import MarketStatusService
    svc = MarketStatusService()
    if not svc.sheets_adapter.sheet_id:
        return svc.get_all()
    from src.utils import swr

    def _load():
        one = MarketStatusService()
        r = one.get_all()
        if getattr(r, "source", "") != "sheets":
            #   「시트 비어있음」 = 읽기는 됐고 줄이 없다 — 이것도 **답**이다(기억한다). 운영 12-09: 이 답을 기억하지 않아 대시보드가 열 때마다 시트를 다시 읽었다.
            if getattr(one.sheets_adapter, "last_fallback_reason", "") == EMPTY_SHEET:
                return r
            raise _NotFromSheet(r)
        return r
    try:
        return swr.get(MARKET_STATUS_KEY, _load, ttl=300.0, fail_ttl=300.0, fail_behind=True)
    except _NotFromSheet as nf:
        return nf.result
    except swr.RecentFailure:
        return svc.sheets_adapter._mock_fallback(reason="방금 시트 읽기 실패 — 잠시 다시 부르지 않음")


def warm_market_status() -> bool:
    """서버가 뜰 때 뒤에서 한 번 — 마켓 상품 현황(catalog 시트)을 미리 읽어 둔다. 시트에서 읽었으면 True."""
    market_status_view()
    from src.utils import swr
    return swr.peek(MARKET_STATUS_KEY) is not None


def build_market_status_widget() -> Dict[str, Any]:
    """마켓별 상품 상태 위젯 데이터.

    MarketStatusService (Sheets 어댑터 우선)에서 데이터를 가져온다.
    서비스 로드 실패 시 data_aggregator mock으로 graceful 폴백.
    """
    try:
        data = market_status_view().to_legacy_dict()
    except Exception as exc:
        logger.warning("MarketStatusService 로드 실패 (mock 폴백): %s", exc)
        data = _safe_call(get_market_product_status)
    return {
        "title": "마켓 상품 현황",
        "type": "market_status",
        "data": data,
    }


def build_sourcing_alerts_widget() -> Dict[str, Any]:
    """소싱처 알림 위젯 데이터."""
    data = _safe_call(get_sourcing_alerts)
    return {
        "title": "소싱처 알림",
        "type": "alerts",
        "data": data,
    }


def build_returns_cs_widget() -> Dict[str, Any]:
    """반품/CS 대기 위젯 데이터."""
    data = _safe_call(get_returns_cs_status)
    return {
        "title": "반품/CS 대기",
        "type": "returns_cs",
        "data": data,
    }


def build_auto_purchase_widget() -> Dict[str, Any]:
    """자동 구매 큐 위젯 데이터."""
    data = _safe_call(get_auto_purchase_queue)
    return {
        "title": "자동 구매 큐",
        "type": "auto_purchase",
        "data": data,
    }


def build_fx_widget() -> Dict[str, Any]:
    """환율 위젯 데이터.

    실시간 환율 사용 가능 시 is_mock=False + source 표시.
    """
    data = _safe_call(get_fx_rates)
    # 실제 데이터인 경우에만 mock 라벨 제거
    is_live = not data.get("is_mock", True)
    return {
        "title": "환율",
        "type": "fx",
        "data": data,
        "live": is_live,
    }


def build_orders_kpi_widget() -> Dict[str, Any]:
    """주문 KPI 위젯 데이터."""
    try:
        from .orders.sync_service import OrderSyncService
        svc = OrderSyncService()
        data = svc.kpi_summary()
        # 위젯 공통 is_mock 플래그 추가
        data.setdefault("is_mock", data.get("source") != "sheets")
    except Exception as exc:
        logger.warning("orders KPI 위젯 로드 실패: %s", exc)
        data = dict(_NOT_READY)
    return {
        "title": "주문 현황",
        "type": "orders_kpi",
        "data": data,
    }


def build_all_widgets(seller_id: Any = None, seller_ids: Any = None) -> List[Dict[str, Any]]:
    """모든 대시보드 위젯 데이터 목록 반환 (seller_id/식별자집합으로 셀러 격리 KPI)."""
    return [
        build_kpi_widget(seller_id, seller_ids),
        build_collect_queue_widget(),
        build_market_status_widget(),
        build_sourcing_alerts_widget(),
        build_returns_cs_widget(),
        build_auto_purchase_widget(),
        build_fx_widget(),
        build_orders_kpi_widget(),
    ]
