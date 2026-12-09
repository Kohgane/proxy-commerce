"""src/seller_console/billing_store.py — 셀러 요금제/토큰 잔액 (Phase 258, v6 쉽고 간편 결제).

셀러별 plan(free/plus/pro) + token_balance를 저장한다. 유료 활성은 실제 결제 확인 시에만
(가짜 활성 금지 — 결제 미설정 시 free 유지 + 정직 안내).

저장: GOOGLE_SHEET_ID 있으면 `billing` 워크시트, 없으면 인메모리.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import Optional

logger = logging.getLogger(__name__)

_SHEET_ID = os.getenv("GOOGLE_SHEET_ID")
_WS_NAME = "billing"
_HEADERS = ["seller_id", "plan", "token_balance"]

_in_memory: dict[str, dict] = {}
_pending_payments: dict[str, dict] = {}

# Y15(오너 2026-10-22): **요금표의 정본은 여기 하나다.** 화면(billing.html)·한도 집행(usage_meter)이 이 표를 읽는다.
#   `limits` 값 None = 무제한. collect·precheck는 달마다(KST 1일 0시에 풀림), translate는 지금처럼 누적 무료 횟수.
#   `tenancy/subscription_plan.py`(FREE/BASIC/PRO/ENTERPRISE)는 옛 테넌시 API 전용 legacy — 셀러 화면은 쓰지 않는다.
#   공유 사용자(관리자·FAMILY_EMAILS — 오너 서버 자격)는 한도를 적용하지 않는다(usage_meter.is_exempt).
PLANS = {
    "free": {"label": "Free", "price_krw": 0, "translate_unlimited": False,
             "limits": {"collect": 30, "translate": 20, "precheck": 10},
             "features": {"auto_register": False, "sourcing_monitor": False, "priority_support": False},
             "desc": "수집 월 30개 · 번역 20회 · 사전검증 월 10회."},
    "plus": {"label": "Plus", "price_krw": 19000, "translate_unlimited": True,
             "limits": {"collect": 500, "translate": None, "precheck": None},
             "features": {"auto_register": True, "sourcing_monitor": False, "priority_support": False},
             "desc": "수집 월 500개 · 번역·사전검증 무제한 · 자동 등록."},
    "pro": {"label": "Pro", "price_krw": 49000, "translate_unlimited": True,
            "limits": {"collect": None, "translate": None, "precheck": None},
            "features": {"auto_register": True, "sourcing_monitor": True, "priority_support": True},
            "desc": "전부 무제한 · 소싱 모니터링 · 우선 지원."},
}


class BillingCommitError(RuntimeError):
    """결제/플랜 저장 커밋 실패."""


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


def _normalize_account(plan: str, token_balance) -> dict:
    plan = str(plan or "free")
    if plan not in PLANS:
        plan = "free"
    try:
        bal = int(token_balance or 0)
    except (TypeError, ValueError):
        bal = 0
    return {"plan": plan, "token_balance": max(0, bal)}


def _sheet_account(ws, sid: str) -> Optional[dict]:
    for row in ws.get_all_records():
        if str(row.get("seller_id", "") or "") == sid:
            return _normalize_account(row.get("plan", "free"), row.get("token_balance", 0))
    return None


def _account_matches_saved(saved: Optional[dict], expected: dict) -> bool:
    if not saved:
        return False
    return (
        str(saved.get("plan", "free")) == str(expected.get("plan", "free"))
        and int(saved.get("token_balance", 0) or 0) == int(expected.get("token_balance", 0) or 0)
    )


def _sheet_get(sid: str) -> dict:
    """시트에서 이 셀러의 줄을 읽는다(없으면 free). 실패는 올린다 — 실패를 값으로 기억하지 않게."""
    ws = _get_worksheet()
    for row in ws.get_all_records():
        if str(row.get("seller_id", "") or "") == sid:
            return _normalize_account(row.get("plan", "free"), row.get("token_balance", 0))
    return {"plan": "free", "token_balance": 0}


def get_account(seller_id: Optional[str]) -> dict:
    """셀러 결제 상태 {plan, token_balance} — **원본을 읽는다**(돈·한도를 다루는 자리)."""
    sid = str(seller_id or "")
    if _SHEET_ID:
        try:
            return _sheet_get(sid)
        except Exception as exc:
            logger.warning("billing 조회 실패(인메모리 폴백): %s", exc)
    acc = _in_memory.get(sid) or {}
    return {"plan": acc.get("plan", "free"), "token_balance": max(0, int(acc.get("token_balance", 0)))}


#: 화면 머리줄의 요금제 이름을 기억하는 시간(초). 묵으면 묵은 값을 먼저 보이고 뒤에서 다시 읽는다.
VIEW_TTL = 300.0


#: 시트 전체를 한 번 읽어 **모든 셀러**의 화면용 값을 기억하는 열쇠 — 셀러마다 따로 읽지 않는다(시트는 어차피 통째로 온다).
VIEW_KEY = "billing:all"


def _sheet_all() -> dict:
    """시트의 모든 줄 → `{seller_id: {plan, token_balance}}`. 실패는 올린다 — 실패를 값으로 기억하지 않게."""
    ws = _get_worksheet()
    out: dict = {}
    for row in ws.get_all_records():
        sid = str(row.get("seller_id", "") or "")
        if sid:
            out[sid] = _normalize_account(row.get("plan", "free"), row.get("token_balance", 0))
    return out


def get_account_view(seller_id: Optional[str]) -> dict:
    """**보여 주기용** 결제 상태 — 화면마다 시트를 읽지 않는다(감독 12-09 아침 2).

    실측: 모든 로그인 화면의 공통 머리줄이 `get_account`로 시트 전체를 읽어 요청마다 1.3초가 나갔다.
    여기는 기억한 값을 돌려주고(묵으면 뒤에서 갱신), 저장(`_save`)이 기억을 지운다.
    시트를 한 번 읽으면 **모든 셀러** 값이 채워진다 — 서버가 뜰 때 뒤에서 미리 읽어 두면(`warm_view`) 배포 뒤 첫 화면도 기다리지 않는다.
    돈을 깎거나 한도를 재는 자리는 `get_account`(원본)를 그대로 쓴다."""
    sid = str(seller_id or "")
    if not _SHEET_ID:
        return get_account(sid)                  # 시트가 없으면(테스트·개발) 기억하지 않는다 — 예전과 같은 길
    try:
        from src.utils import swr
        try:
            acc = (swr.get(VIEW_KEY, _sheet_all, ttl=VIEW_TTL, fail_ttl=VIEW_TTL, fail_behind=True) or {}).get(sid)
            return dict(acc) if acc else {"plan": "free", "token_balance": 0}
        except swr.RecentFailure:
            pass                                 # 방금 실패 — 화면마다 다시 기다리지도, 같은 경고를 되풀이하지도 않는다(뒤에서 다시 읽는다)
    except Exception as exc:
        logger.warning("billing 조회 실패(인메모리 폴백): %s", exc)
    acc = _in_memory.get(sid) or {}
    return {"plan": acc.get("plan", "free"), "token_balance": max(0, int(acc.get("token_balance", 0)))}


def warm_view() -> bool:
    """서버가 뜰 때 뒤에서 한 번 — 화면용 값을 미리 읽어 둔다(시트가 없으면 아무것도 안 함). 읽었으면 True."""
    if not _SHEET_ID:
        return False
    from src.utils import swr
    swr.get(VIEW_KEY, _sheet_all, ttl=VIEW_TTL, fail_ttl=VIEW_TTL, fail_behind=True)
    return True


def is_unlimited(seller_id: Optional[str]) -> bool:
    """현재 플랜이 번역 무제한인지."""
    plan = get_account(seller_id).get("plan", "free")
    return bool(PLANS.get(plan, {}).get("translate_unlimited"))


def set_plan(seller_id: Optional[str], plan: str) -> dict:
    """플랜 설정(실제 결제 확인 후/무료). 잘못된 plan은 free."""
    sid = str(seller_id or "")
    plan = plan if plan in PLANS else "free"
    cur = get_account(sid)
    cur["plan"] = plan
    durable = _save(sid, cur)
    cur["durable"] = durable
    try:
        from .usage_meter import forget_plan
        forget_plan(sid)                    # Y15: 올린 직후 한도가 바로 풀리게(플랜 캐시 60초를 기다리지 않는다)
    except Exception:
        pass
    return cur


def add_tokens(seller_id: Optional[str], amount: int) -> dict:
    sid = str(seller_id or "")
    cur = get_account(sid)
    cur["token_balance"] = max(0, cur["token_balance"] + int(amount or 0))
    durable = _save(sid, cur)
    cur["durable"] = durable
    return cur


def _save(sid: str, acc: dict) -> bool:
    normalized = _normalize_account(acc.get("plan", "free"), acc.get("token_balance", 0))
    try:
        from src.utils import swr
        swr.drop(VIEW_KEY)                       # 저장하면 화면용 기억을 지운다(다음 화면이 새 값을 읽는다)
    except Exception:
        pass
    if _SHEET_ID:
        try:
            ws = _get_worksheet()
            values = ws.get_all_values()
            header = values[0] if values else _HEADERS
            col = {h: i for i, h in enumerate(header)}
            for r, row in enumerate(values[1:], start=2):
                if col.get("seller_id", 0) < len(row) and str(row[col["seller_id"]] or "") == sid:
                    ws.update_cell(r, col.get("plan", 1) + 1, normalized["plan"])
                    ws.update_cell(r, col.get("token_balance", 2) + 1, str(normalized["token_balance"]))
                    saved = _sheet_account(ws, sid)
                    if not _account_matches_saved(saved, normalized):
                        raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.")
                    return True
            new_row = [""] * len(header)
            new_row[col.get("seller_id", 0)] = sid
            new_row[col.get("plan", 1)] = normalized["plan"]
            new_row[col.get("token_balance", 2)] = str(normalized["token_balance"])
            ws.append_row(new_row)
            saved = _sheet_account(ws, sid)
            if not _account_matches_saved(saved, normalized):
                raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.")
            return True
        except BillingCommitError:
            raise
        except Exception as exc:
            logger.warning("billing 저장 실패(비영속): %s", exc)
            raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.") from exc
    _in_memory[sid] = dict(normalized)
    return False


def create_pending_payment(*, seller_id: Optional[str], plan: str, order_id: str, amount: int) -> dict:
    """결제 대기 주문 저장(결제 승인 콜백 검증용)."""
    sid = str(seller_id or "")
    payload = {
        "seller_id": sid,
        "plan": plan if plan in PLANS else "free",
        "order_id": str(order_id or ""),
        "amount": int(amount or 0),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    _pending_payments[payload["order_id"]] = payload
    return payload


def get_pending_payment(order_id: str) -> Optional[dict]:
    item = _pending_payments.get(str(order_id or ""))
    return dict(item) if item else None


def pop_pending_payment(order_id: str) -> Optional[dict]:
    item = _pending_payments.pop(str(order_id or ""), None)
    return dict(item) if item else None
