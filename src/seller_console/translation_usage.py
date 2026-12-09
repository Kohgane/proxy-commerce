"""src/seller_console/translation_usage.py — 셀러별 번역 무료 사용량 미터 (Phase 246, v3 P1-4).

무료 번역 한도(기본 20회)를 셀러별로 '실제 카운트'로 관리한다(가짜 차감/가짜 무료 금지).
- 무료 잔여 = max(0, FREE_LIMIT - free_used)
- 초과 시: 활성 구독이면 허용, 아니면 토큰 차감 또는 차단(결제 미설정 시 정직 안내).

저장: GOOGLE_SHEET_ID 있으면 `translation_usage` 워크시트(seller_id|free_used),
없으면 인메모리. (collect_history_store와 동일 패턴)
"""
from __future__ import annotations

import logging
import os
from typing import Optional

logger = logging.getLogger(__name__)

_SHEET_ID = os.getenv("GOOGLE_SHEET_ID")
_WS_NAME = "translation_usage"
_HEADERS = ["seller_id", "free_used"]

# 인메모리 폴백 (seller_id → free_used)
_in_memory: dict[str, int] = {}


def free_limit() -> int:
    # Y15: 기본값은 요금표 정본(billing_store.PLANS free translate) — env가 있으면 env가 이긴다(지금 그대로).
    try:
        from .billing_store import PLANS
        base = int((PLANS["free"].get("limits") or {}).get("translate") or 20)
    except Exception:
        base = 20
    try:
        return max(0, int(os.getenv("TRANSLATION_FREE_LIMIT", str(base)) or base))
    except (TypeError, ValueError):
        return base


def _get_worksheet():
    from src.utils.sheets import open_sheet
    ws = open_sheet(_SHEET_ID, _WS_NAME)
    try:
        first = ws.row_values(1)
        if not first or first[0] != "seller_id":
            ws.insert_row(_HEADERS, index=1)
    except Exception:
        pass
    return ws


def get_used(seller_id: Optional[str]) -> int:
    """셀러의 무료 번역 사용 횟수."""
    sid = str(seller_id or "")
    if _SHEET_ID:
        try:
            ws = _get_worksheet()
            for row in ws.get_all_records():
                if str(row.get("seller_id", "") or "") == sid:
                    try:
                        return max(0, int(row.get("free_used", 0) or 0))
                    except (TypeError, ValueError):
                        return 0
            return 0
        except Exception as exc:
            logger.warning("번역 사용량 조회 실패(인메모리 폴백): %s", exc)
    return max(0, int(_in_memory.get(sid, 0)))


def remaining(seller_id: Optional[str]) -> int:
    """무료 잔여 횟수."""
    return max(0, free_limit() - get_used(seller_id))


#: 시트 전체를 한 번 읽어 모든 셀러의 화면용 값을 기억하는 열쇠
VIEW_KEY = "translation_usage:all"


def _sheet_all() -> dict:
    """시트의 모든 줄 → `{seller_id: 사용 횟수}`. 실패는 올린다 — 실패를 0으로 기억하지 않게."""
    from src.utils.sheets import get_all_records_safe
    ws = _get_worksheet()
    out: dict = {}
    for row in get_all_records_safe(ws):
        sid = str(row.get("seller_id", "") or "")
        if not sid:
            continue
        try:
            out[sid] = max(0, int(row.get("free_used", 0) or 0))
        except (TypeError, ValueError):
            out[sid] = 0
    return out


def used_view(seller_id: Optional[str]) -> int:
    """**보여 주기용** 사용 횟수 — 목록 화면이 열릴 때마다 시트를 읽지 않는다(감독 12-09 아침: 목록 탭 6.4~7.4초 중 시트 12번이 5~6초).
    기억한 값(5분 · 묵으면 뒤에서 갱신 · 시트 한 번에 모든 셀러), 사용 횟수가 늘면(`increment`) 기억을 지운다.
    **한도를 막는 자리(번역 실행)는 `get_used`(원본)를 그대로 쓴다.**"""
    sid = str(seller_id or "")
    if not _SHEET_ID:
        return get_used(sid)                     # 시트가 없으면(테스트·개발) 기억하지 않는다
    try:
        from src.utils import swr
        return int((swr.get(VIEW_KEY, _sheet_all, ttl=300.0, fail_ttl=300.0, fail_behind=True) or {}).get(sid, 0))
    except Exception as exc:
        logger.warning("번역 사용량 조회 실패(인메모리 폴백): %s", exc)
    return max(0, int(_in_memory.get(sid, 0)))


def warm_view() -> bool:
    """서버가 뜰 때 뒤에서 한 번 — 화면용 값을 미리 읽어 둔다(시트가 없으면 아무것도 안 함)."""
    if not _SHEET_ID:
        return False
    from src.utils import swr
    swr.get(VIEW_KEY, _sheet_all, ttl=300.0, fail_ttl=300.0, fail_behind=True)
    return True


def view(seller_id: Optional[str]) -> dict:
    """목록 화면 표시용 `{limit, used, remaining}` — 시트는 많아야 한 번."""
    lim, used = free_limit(), used_view(seller_id)
    return {"limit": lim, "used": used, "remaining": max(0, lim - used)}


def increment(seller_id: Optional[str], n: int) -> int:
    """무료 사용 n회 증가 후 새 누계 반환 (n<=0이면 변화 없음)."""
    sid = str(seller_id or "")
    n = int(n or 0)
    if n <= 0:
        return get_used(sid)
    try:
        from src.utils import swr
        swr.drop(VIEW_KEY)                       # 횟수가 바뀌면 화면용 기억을 지운다
    except Exception:
        pass

    if _SHEET_ID:
        try:
            ws = _get_worksheet()
            values = ws.get_all_values()
            header = values[0] if values else _HEADERS
            col = {h: i for i, h in enumerate(header)}
            sid_i = col.get("seller_id", 0)
            used_i = col.get("free_used", 1)
            for r, row in enumerate(values[1:], start=2):
                if sid_i < len(row) and str(row[sid_i] or "") == sid:
                    cur = 0
                    try:
                        cur = int(row[used_i]) if used_i < len(row) and row[used_i] else 0
                    except (TypeError, ValueError):
                        cur = 0
                    new_total = cur + n
                    ws.update_cell(r, used_i + 1, str(new_total))
                    return new_total
            # 신규 셀러 행 추가
            new_total = n
            new_row = [""] * len(header)
            new_row[sid_i] = sid
            new_row[used_i] = str(new_total)
            ws.append_row(new_row)
            return new_total
        except Exception as exc:
            logger.warning("번역 사용량 증가 실패(인메모리 폴백): %s", exc)

    _in_memory[sid] = max(0, int(_in_memory.get(sid, 0))) + n
    return _in_memory[sid]
