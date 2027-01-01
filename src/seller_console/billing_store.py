"""src/seller_console/billing_store.py — 셀러 요금제/토큰 잔액 (Phase 258, v6 쉽고 간편 결제).

셀러별 plan(free/plus/pro) + token_balance를 저장한다. 유료 활성은 실제 결제 확인 시에만
(가짜 활성 금지 — 결제 미설정 시 free 유지 + 정직 안내).

저장: GOOGLE_SHEET_ID 있으면 `billing` 워크시트, 없으면 인메모리.
"""
from __future__ import annotations

import contextlib
import contextvars
import copy
import logging
import os
import threading
from datetime import datetime, timezone
from typing import Optional

logger = logging.getLogger(__name__)

_SHEET_ID = os.getenv("GOOGLE_SHEET_ID")
_WS_NAME = "billing"
_HEADERS = ["seller_id", "plan", "token_balance"]

_in_memory: dict[str, dict] = {}
_pending_payments: dict[str, dict] = {}
_confirmed_payments: dict[str, dict] = {}
_terminated_payments: dict[str, dict] = {}
_test_claimed_payments: dict[str, dict] = {}
_unapplied_by_seller: dict[str, list[str]] = {}
_ledger_by_seller: dict[str, dict] = {}
_SELLER_LOCKS_GUARD = threading.Lock()
_SELLER_LOCKS: dict[str, threading.RLock] = {}
_SHEET_STRUCTURE_LOCK = threading.RLock()
_APPLYING_RECEIPT_SEQ: contextvars.ContextVar[Optional[int]] = contextvars.ContextVar(
    "kgp_billing_applying_seq", default=None
)
_HELD_PG_SHEET_LOCKS: contextvars.ContextVar[frozenset[str]] = contextvars.ContextVar(
    "kgp_held_pg_sheet_locks", default=frozenset()
)
_HELD_PG_SHEET_CUR: contextvars.ContextVar[Optional[dict]] = contextvars.ContextVar(
    "kgp_held_pg_sheet_cur", default=None
)
PENDING_TTL_SEC = 1800
_PENDING_PREFIX = "billing:pending:"
_CONFIRMED_PREFIX = "billing:confirmed:"
_TERMINATED_PREFIX = "billing:terminated:"
_TEST_CLAIMED_PREFIX = "billing:test_claimed:"
_UNAPPLIED_PREFIX = "billing:unapplied:"
_ACCOUNT_PREFIX = "billing:account:"
_LEDGER_PREFIX = "billing:ledger:"
_MAX_APPLIED_RECEIPTS = 30
DELAY_NOTICE_ERROR = "결제는 승인됐으나 요금제 반영이 지연됐어요. 잠시 후 이 화면을 새로고침하면 추가 결제 없이 바로 반영됩니다."
CONFIRM_CHECK_DELAY_ERROR = "결제 승인 결과를 확인하고 있어요. 잠시 후 이 화면을 새로고침해 주세요."


def _pg_state():
    try:
        from src.db import image_translate_queue_pg as st
        return st
    except Exception:
        return None


def _seller_lock(sid: str) -> threading.RLock:
    key = str(sid or "")
    with _SELLER_LOCKS_GUARD:
        lock = _SELLER_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _SELLER_LOCKS[key] = lock
        return lock


def _held_cur_for(sid: str):
    if not sid or not _real_pg_enabled():
        return None
    return (_HELD_PG_SHEET_CUR.get() or {}).get(str(sid))


def _acquire_pg_sheet_structure_lock(sid: str) -> None:
    hcur = _held_cur_for(sid)
    if hcur is not None and hasattr(hcur, "execute"):
        # 고정 2단계 advisory lock 순서: billing:sheet:<sid> -> billing:sheet:__structure__
        hcur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("billing:sheet:__structure__",))


def _read_pg_account_for_seller(sid: str) -> tuple[Optional[dict], bool]:
    hcur = _held_cur_for(sid)
    if hcur is not None:
        try:
            raw = _tx_peek_for_update(hcur, _ACCOUNT_PREFIX + sid)
        except Exception as exc:
            logger.warning("billing 트랜잭션 내 계정 조회 실패(%s): %s", sid, exc)
            return None, True
        return (dict(raw) if isinstance(raw, dict) and raw else None), False
    return _state_get_or_error(_ACCOUNT_PREFIX + sid)


def _update_pg_account_for_seller(sid: str, fn, *, required: bool) -> tuple[dict, bool]:
    hcur = _held_cur_for(sid)
    st = _pg_state()
    if hcur is not None and st is not None and hasattr(st, "state_update_in_tx"):
        try:
            return dict(st.state_update_in_tx(hcur, _ACCOUNT_PREFIX + sid, fn) or {}), True
        except Exception as exc:
            logger.warning("billing 트랜잭션 내 계정 갱신 실패(%s): %s", sid, exc)
            if required:
                raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.") from exc
            return {}, False
    return _state_update_checked(_ACCOUNT_PREFIX + sid, fn, required=required)


def _direct_revert_sheet_cells(
    sid: str,
    *,
    fallback_row: Optional[int],
    plan_col_1based: Optional[int] = None,
    old_plan: Optional[str] = None,
    bal_col_1based: Optional[int] = None,
    old_bal: Optional[str] = None,
) -> None:
    try:
        w_rb = _get_worksheet()
        target_row = None
        eff_plan_col = plan_col_1based
        eff_bal_col = bal_col_1based
        try:
            cur_vals = w_rb.get_all_values()
            hdr = cur_vals[0] if cur_vals else _HEADERS
            c_map = {h: i for i, h in enumerate(hdr)}
            sid_idx = c_map.get("seller_id", 0)
            for r_num in range(2, len(cur_vals) + 1):
                row = cur_vals[r_num - 1]
                if sid_idx < len(row) and str(row[sid_idx] or "") == sid:
                    target_row = r_num
                    if eff_plan_col is not None:
                        eff_plan_col = c_map.get("plan", 1) + 1
                    if eff_bal_col is not None:
                        eff_bal_col = c_map.get("token_balance", 2) + 1
                    break
        except Exception:
            pass
        if target_row is None:
            return
        if eff_plan_col is not None and old_plan is not None:
            w_rb.update_cell(target_row, eff_plan_col, old_plan)
        if eff_bal_col is not None and old_bal is not None:
            w_rb.update_cell(target_row, eff_bal_col, old_bal)
    except Exception:
        pass


def _undo_sheet_mutation(sid: str, undo_spec: Optional[dict]) -> None:
    if not isinstance(undo_spec, dict):
        return
    mode = undo_spec.get("mode")
    if not mode:
        return
    if mode == "append":
        _rollback_appended_seller_row(sid)
    elif mode == "plan":
        _direct_revert_sheet_cells(
            sid,
            fallback_row=undo_spec.get("row"),
            plan_col_1based=undo_spec.get("plan_col"),
            old_plan=undo_spec.get("old_plan"),
        )
    elif mode == "bal":
        _direct_revert_sheet_cells(
            sid,
            fallback_row=undo_spec.get("row"),
            bal_col_1based=undo_spec.get("bal_col"),
            old_bal=undo_spec.get("old_bal"),
        )
    elif mode == "both":
        _direct_revert_sheet_cells(
            sid,
            fallback_row=undo_spec.get("row"),
            plan_col_1based=undo_spec.get("plan_col"),
            old_plan=undo_spec.get("old_plan"),
            bal_col_1based=undo_spec.get("bal_col"),
            old_bal=undo_spec.get("old_bal"),
        )
    try:
        from src.utils import swr
        swr.drop(VIEW_KEY)
    except Exception:
        pass


def _compensate_sheet_after_pg_rollback(
    sid: str,
    *,
    had_row_before: bool,
    prev_plan: str,
    prev_bal: int,
) -> None:
    """외부 PG 트랜잭션이 롤백된 뒤 커밋된 원장/이전 시트 상태를 기준으로 Google Sheets를 복구한다."""
    _in_memory.pop(sid, None)
    _ledger_by_seller.pop(sid, None)
    if not _SHEET_ID or not sid:
        return
    prev_plan_norm = prev_plan if prev_plan in PLANS else "free"
    prev_bal_norm = max(0, int(prev_bal or 0))
    restored = False
    try:
        with _with_pg_seller_lock(sid):
            committed_ledger, _l_err = _read_ledger(sid, strict_on_error=False)
            auth_plan = _authoritative_ledger_plan(committed_ledger)
            if (
                not had_row_before
                and int((committed_ledger or {}).get("last_applied_seq") or 0) == 0
                and auth_plan not in PLANS
            ):
                _rollback_appended_seller_row(sid)
                restored = True
            else:
                if _live_toss_configured():
                    try:
                        _restore_sheet_to_ledger(sid)
                    except Exception:
                        pass
                restore_plan = (
                    auth_plan
                    if (auth_plan in PLANS and (auth_plan == "free" or _live_toss_configured()))
                    else prev_plan_norm
                )
                cur_sheet = _sheet_get(sid)
                if str(cur_sheet.get("plan") or "free") != restore_plan:
                    _save(
                        sid,
                        {"plan": restore_plan, "token_balance": prev_bal_norm},
                        only_plan=True,
                        mirror_pg=False,
                    )
                restored = True
    except Exception:
        pass
    if not restored:
        try:
            if not had_row_before:
                _rollback_appended_seller_row(sid)
            else:
                cur_sheet = _sheet_get(sid)
                if str(cur_sheet.get("plan") or "free") != prev_plan_norm:
                    _save(
                        sid,
                        {"plan": prev_plan_norm, "token_balance": prev_bal_norm},
                        only_plan=True,
                        mirror_pg=False,
                    )
        except Exception:
            pass
    try:
        from src.utils import swr
        swr.drop(VIEW_KEY)
    except Exception:
        pass
    try:
        from .usage_meter import forget_plan
        forget_plan(sid)
    except Exception:
        pass


def _rollback_appended_seller_row(sid: str) -> None:
    """추가 실패 시 행 번호 추정(len+1) 대신 공통 잠금(PG -> Python) 아래 다시 읽어 본인 seller_id 행만 제거/초기화한다."""
    try:
        _acquire_pg_sheet_structure_lock(sid)
        with _SHEET_STRUCTURE_LOCK:
            w_rb = _get_worksheet()
            cur_vals = w_rb.get_all_values()
            hdr = cur_vals[0] if cur_vals else _HEADERS
            c_map = {h: i for i, h in enumerate(hdr)}
            sid_idx = c_map.get("seller_id", 0)
            p_idx = c_map.get("plan", 1)
            b_idx = c_map.get("token_balance", 2)
            for r_num in range(len(cur_vals), 1, -1):
                row = cur_vals[r_num - 1]
                if sid_idx < len(row) and str(row[sid_idx] or "") == sid:
                    if hasattr(w_rb, "delete_rows"):
                        w_rb.delete_rows(r_num)
                    else:
                        w_rb.update_cell(r_num, p_idx + 1, "free")
                        w_rb.update_cell(r_num, b_idx + 1, "0")
                    break
    except Exception:
        pass


_SHEET_TX = contextvars.ContextVar("billing_sheet_effects", default=None)


def _cache_payment(cache, oid, value=None):
    effects = _SHEET_TX.get()
    if effects is not None:
        effects["writes"].append((cache, oid, value))
    elif value is None:
        cache.pop(oid, None)
    else:
        cache[oid] = dict(value)


@contextlib.contextmanager
def _locked_sheet_rows(sid):
    _acquire_pg_sheet_structure_lock(sid)
    with _SHEET_STRUCTURE_LOCK:
        yield


def _repair_sheet(sid, effects):
    # A failed COMMIT can also mean a lost acknowledgement. Re-lock and
    # prefer any newer committed account over our pre-write snapshot.
    with _with_pg_seller_lock(sid), _locked_sheet_rows(sid):
        account, error = _read_pg_account_for_seller(sid)
        if error:
            raise BillingCommitError(DELAY_NOTICE_ERROR)
        target = effects["before"] if account == effects["account"] else account
        ws = _get_worksheet()
        values = ws.get_all_values()
        if not values:
            return
        header = values[0]
        idx = header.index("seller_id")
        for r, row in enumerate(values[1:], 2):
            if len(row) <= idx or str(row[idx]) != sid:
                continue
            if target is None and hasattr(ws, "delete_rows"):
                ws.delete_rows(r)
                return
            for field, default in (("plan", "free"), ("token_balance", 0)):
                col = header.index(field)
                value = str((target or {}).get(field, default))
                if len(row) <= col or str(row[col]) != value:
                    ws.update_cell(r, col + 1, value)
            return


@contextlib.contextmanager
def _sheet_transaction_effects(sid):
    effects = {"writes": []}
    token = _SHEET_TX.set(effects)
    try:
        try:
            yield
        finally:
            _SHEET_TX.reset(token)
    except Exception:
        for cache, oid, _ in effects["writes"]:
            cache.pop(oid, None)
        if "before" in effects:
            for attempt in range(2):
                try:
                    _repair_sheet(sid, effects)
                    break
                except Exception:
                    if attempt:
                        logger.error("Billing sheet recovery failed for %s", sid)
        raise
    else:
        for cache, oid, value in effects["writes"]:
            if value is None:
                cache.pop(oid, None)
            else:
                cache[oid] = dict(value)


@contextlib.contextmanager
def _with_pg_seller_lock(sid: str):
    key = str(sid or "")
    held = _HELD_PG_SHEET_LOCKS.get()
    if key and key in held:
        yield
        return
    if key and _SHEET_ID and not _real_pg_enabled() and not _is_testing_env():
        raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.")
    if key and _real_pg_enabled() and _SHEET_ID:
        try:
            from src.db import pg
            with _sheet_transaction_effects(key), pg.tx() as cur:
                if hasattr(cur, "execute"):
                    cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"billing:sheet:{key}",))
                # 고정 잠금 순서(ledger -> account)를 외부 트랜잭션 진입 시 미리 확보해 교착과 커서 불일치를 막는다.
                _tx_lock_and_read(cur, _LEDGER_PREFIX + key)
                _tx_lock_and_read(cur, _ACCOUNT_PREFIX + key)
                tok = _HELD_PG_SHEET_LOCKS.set(held | {key})
                cur_map = dict(_HELD_PG_SHEET_CUR.get() or {})
                cur_map[key] = cur
                cur_tok = _HELD_PG_SHEET_CUR.set(cur_map)
                try:
                    yield
                finally:
                    _HELD_PG_SHEET_CUR.reset(cur_tok)
                    _HELD_PG_SHEET_LOCKS.reset(tok)
            return
        except BillingCommitError:
            _in_memory.pop(key, None)
            _ledger_by_seller.pop(key, None)
            raise
        except Exception as exc:
            _in_memory.pop(key, None)
            _ledger_by_seller.pop(key, None)
            logger.warning("billing PG advisory lock 실패(%s): %s", key, exc)
            raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.") from exc
    yield


def _lock_pg_billing_keys(
    cur,
    *,
    sid: str,
    oid: str = "",
    need_account: bool = False,
    need_terminated: bool = False,
    need_confirmed: bool = False,
    need_pending: bool = False,
    need_test_claimed: bool = False,
) -> dict[str, dict]:
    """PG 행 잠금 단일 진입점 — 고정 순서: ledger -> account -> terminated -> confirmed -> pending -> test_claimed."""
    locked: dict[str, dict] = {
        "ledger": _tx_lock_and_read(cur, _LEDGER_PREFIX + sid) if sid else {},
        "account": {},
        "terminated": {},
        "confirmed": {},
        "pending": {},
        "test_claimed": {},
    }
    if sid and need_account:
        locked["account"] = _tx_lock_and_read(cur, _ACCOUNT_PREFIX + sid)
    # FOR UPDATE cannot lock an absent receipt. Serialize first writers even
    # when two sellers hold different ledger rows for the same order ID.
    if oid and hasattr(cur, "execute"):
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("billing:order:" + oid,))
    if oid and need_terminated:
        locked["terminated"] = _tx_peek_for_update(cur, _TERMINATED_PREFIX + oid)
    if oid and need_confirmed:
        locked["confirmed"] = _tx_peek_for_update(cur, _CONFIRMED_PREFIX + oid)
    if oid and need_pending:
        locked["pending"] = _tx_peek_for_update(cur, _PENDING_PREFIX + oid)
    if oid and need_test_claimed:
        locked["test_claimed"] = _tx_peek_for_update(cur, _TEST_CLAIMED_PREFIX + oid)
    return locked


def _tx_lock_and_read(cur, key: str) -> dict:
    if hasattr(cur, "execute"):
        import json as _json
        cur.execute(
            "INSERT INTO app_state (key, value, updated_at) VALUES (%s, '{}'::jsonb, now()) "
            "ON CONFLICT (key) DO NOTHING",
            (key,),
        )
        cur.execute("SELECT value FROM app_state WHERE key=%s FOR UPDATE", (key,))
        row = cur.fetchone()
        val = row[0] if row else {}
        val = val if isinstance(val, dict) else (_json.loads(val) if val else {})
        return dict(val) if isinstance(val, dict) else {}
    if isinstance(cur, dict):
        val = cur.get(key)
        return dict(val) if isinstance(val, dict) else {}
    return {}


def _tx_peek_for_update(cur, key: str) -> dict:
    if hasattr(cur, "execute"):
        import json as _json
        cur.execute("SELECT value FROM app_state WHERE key=%s FOR UPDATE", (key,))
        row = cur.fetchone()
        if not row or not row[0]:
            return {}
        val = row[0] if isinstance(row[0], dict) else _json.loads(row[0])
        return dict(val) if isinstance(val, dict) else {}
    if isinstance(cur, dict):
        val = cur.get(key)
        return dict(val) if isinstance(val, dict) else {}
    return {}


def _tx_update_ledger(cur, st, sid: str, fn) -> dict:
    return st.state_update_in_tx(
        cur,
        _LEDGER_PREFIX + sid,
        lambda raw: _prune_ledger_receipts(_normalize_ledger(fn(_normalize_ledger(raw)))),
    )


def _real_pg_enabled() -> bool:
    try:
        from src.db import pg
        return bool(pg.pg_enabled())
    except Exception:
        return False


def _is_testing_env() -> bool:
    try:
        from flask import current_app, has_app_context
        if has_app_context() and current_app.config.get("TESTING"):
            return True
    except Exception:
        pass
    return bool(os.getenv("PYTEST_CURRENT_TEST"))


def _live_toss_configured() -> bool:
    ready, is_test = toss_mode()
    return bool(ready and not is_test)


def _durable_state_required() -> bool:
    return _real_pg_enabled()


def _payment_persistence_required() -> bool:
    """실결제(live_)는 pg_enabled()가 꺼져 있어도 반드시 영속 저장 실패 시 fail-closed."""
    return bool(_durable_state_required() or _live_toss_configured())


def _test_persistence_required() -> bool:
    """테스트 키(test_) 결제도 배포 환경에서는 영속 저장이 실패하면 멈춘다(테스트 실행 중엔 메모리 허용)."""
    return bool(_durable_state_required() or (toss_mode() == (True, True) and not _is_testing_env()))


def _plan_change_persistence_required() -> bool:
    """영속 원장/저장소가 필수인지 — PG 활성, 배포 환경 전체, 또는 실결제 키 검증."""
    return bool(_durable_state_required() or not _is_testing_env() or _live_toss_configured())


def _persistence_unavailable_in_prod() -> bool:
    """배포 환경(비테스트)에서는 키 설정 유무와 무관하게 영속 PG 상태 저장소(app_state)가 필수다."""
    return bool(not _is_testing_env() and not _durable_state_required())


def _state_get_or_error(key: str) -> tuple[Optional[dict], bool]:
    if _persistence_unavailable_in_prod():
        return None, True
    st = _pg_state()
    if st is None:
        return None, _plan_change_persistence_required()
    getter = getattr(st, "state_get_fresh", None) or st.state_get
    try:
        val = getter(key)
    except Exception as exc:
        logger.warning("billing app_state 조회 실패(%s): %s", key, exc)
        return None, True
    return (dict(val) if isinstance(val, dict) and val else None), False


def _state_get(key: str):
    val, _had_err = _state_get_or_error(key)
    return val


def _state_set_checked(key: str, value: dict, *, required: Optional[bool] = None) -> bool:
    need = _durable_state_required() if required is None else bool(required)
    if _persistence_unavailable_in_prod():
        if need:
            raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.")
        return False
    st = _pg_state()
    if st is None:
        if need:
            raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.")
        return False
    try:
        st.state_set(key, value)
        return True
    except Exception as exc:
        logger.warning("billing app_state 저장 실패(%s): %s", key, exc)
        if need:
            raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.") from exc
        return False


def _state_set(key: str, value) -> bool:
    return _state_set_checked(key, value, required=False)


def _state_update_checked(key: str, fn, *, required: Optional[bool] = None) -> tuple[dict, bool]:
    need = _durable_state_required() if required is None else bool(required)
    if _persistence_unavailable_in_prod():
        if need:
            raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.")
        return {}, False
    st = _pg_state()
    if st is None:
        if need:
            raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.")
        return {}, False
    try:
        updater = getattr(st, "state_update", None)
        if updater is not None:
            return dict(updater(key, fn) or {}), True
        cur_val = (getattr(st, "state_get_fresh", None) or st.state_get)(key)
        new_val = dict(fn(dict(cur_val) if isinstance(cur_val, dict) else {}) or {})
        st.state_set(key, new_val)
        return new_val, True
    except Exception as exc:
        logger.warning("billing app_state 원자 갱신 실패(%s): %s", key, exc)
        if need:
            raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.") from exc
        return {}, False


def clear_memory() -> None:
    """테스트 격리용 — 인메모리 결제 캐시를 비운다."""
    _in_memory.clear()
    _pending_payments.clear()
    _confirmed_payments.clear()
    _terminated_payments.clear()
    _test_claimed_payments.clear()
    _unapplied_by_seller.clear()
    _ledger_by_seller.clear()


def toss_mode() -> tuple[bool, bool]:
    """(결제 가능 여부, 테스트 모드 여부). 같은 환경(test_/live_)이고 클라이언트·시크릿 키 역할이 맞을 때만 연다."""
    from src.payments.toss import validate_toss_keys
    return validate_toss_keys()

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


class BillingTerminatedError(BillingCommitError):
    """이미 취소·종결된 주문이라 승인·반영을 차단함."""


class BillingTerminationPersistError(BillingCommitError):
    """취소·종결 상태 영속 저장 실패."""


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


def get_account_with_status(seller_id: Optional[str]) -> tuple[dict, bool]:
    """셀러 결제 상태와 조회 오류 여부 `({plan, token_balance}, had_err)` 반환.

    영속 저장소(Sheets/PG) 조회 실패 시 오래된 작업자 메모리 캐시(`_in_memory`)로 폴백하지 않고
    `(free, True)`를 반환해 다른 작업자에서 내려간 유료 권한이 되살아나지 않게 한다.
    """
    sid = str(seller_id or "")
    if _SHEET_ID:
        try:
            account = _sheet_get(sid)
            if _real_pg_enabled():
                committed, error = _state_get_or_error(_ACCOUNT_PREFIX + sid)
                if error:
                    return {"plan": "free", "token_balance": 0}, True
                if committed and "token_balance" in committed:
                    account["token_balance"] = max(0, int(committed["token_balance"]))
                if account["plan"] != "free":
                    ledger, ledger_error = _state_get_or_error(_LEDGER_PREFIX + sid)
                    if (ledger_error or (committed or {}).get("plan") != account["plan"]
                            or _authoritative_ledger_plan(ledger) != account["plan"]):
                        return {"plan": "free", "token_balance": 0}, True
            return account, False
        except Exception as exc:
            logger.warning("billing 조회 실패(fail-closed free): %s", exc)
            return {"plan": "free", "token_balance": 0}, True
    if _durable_state_required() or _persistence_unavailable_in_prod():
        saved, had_err = _state_get_or_error(_ACCOUNT_PREFIX + sid)
        if had_err:
            return {"plan": "free", "token_balance": 0}, True
        if saved:
            norm = _normalize_account(saved.get("plan", "free"), saved.get("token_balance", 0))
            saved_seq = int(saved.get("last_seq") or 0)
            if saved_seq > 0 and _durable_state_required():
                led, l_err = _state_get_or_error(_LEDGER_PREFIX + sid)
                if l_err:
                    return {"plan": "free", "token_balance": 0}, True
                if isinstance(led, dict) and led:
                    norm_led = _normalize_ledger(led)
                    if saved_seq > int(norm_led.get("last_applied_seq") or 0):
                        auth_plan = _authoritative_ledger_plan(norm_led) or "free"
                        return {"plan": auth_plan, "token_balance": norm["token_balance"]}, False
            return norm, False
        return {"plan": "free", "token_balance": 0}, False
    acc = _in_memory.get(sid) or {}
    return _normalize_account(acc.get("plan", "free"), acc.get("token_balance", 0)), False


def get_account(seller_id: Optional[str]) -> dict:
    """셀러 결제 상태 {plan, token_balance} — **원본을 읽는다**(돈·한도를 다루는 자리)."""
    return get_account_with_status(seller_id)[0]


_DEFAULT_GET_ACCOUNT = get_account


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
            if swr.refresh_failed(VIEW_KEY):
                return {"plan": "free", "token_balance": 0}
            if acc and (acc.get("plan") != "free" or acc.get("token_balance")) and _real_pg_enabled():
                return get_account(sid)
            return dict(acc) if acc else {"plan": "free", "token_balance": 0}
        except swr.RecentFailure:
            return {"plan": "free", "token_balance": 0}
    except Exception as exc:
        logger.warning("billing 조회 실패(보수적 free 반환): %s", exc)
        return {"plan": "free", "token_balance": 0}


def warm_view() -> bool:
    """서버가 뜰 때 뒤에서 한 번 — 화면용 값을 미리 읽어 둔다(시트가 없으면 아무것도 안 함). 읽었으면 True."""
    if not _SHEET_ID:
        return False
    from src.utils import swr
    swr.get(VIEW_KEY, _sheet_all, ttl=VIEW_TTL, fail_ttl=VIEW_TTL, fail_behind=True)
    return True


def is_unlimited(seller_id: Optional[str]) -> bool:
    """현재 플랜이 번역 무제한인지(영속 조회 실패 시 False)."""
    acc, had_err = get_account_with_status(seller_id)
    if had_err:
        return False
    plan = acc.get("plan", "free")
    return bool(PLANS.get(plan, {}).get("translate_unlimited"))


def _get_account_strict(sid: str) -> dict:
    """변경 경로용 엄격 조회 — 일시 오류를 기본값(0/free)으로 삼키지 않고 올린다."""
    if _SHEET_ID:
        try:
            return _sheet_get(sid)
        except Exception as exc:
            logger.warning("billing 엄격 조회 실패(Sheets): %s", exc)
            raise BillingCommitError("결제 정보를 불러오지 못했어요. 잠시 후 다시 시도해 주세요.") from exc
    if _durable_state_required():
        saved, had_err = _state_get_or_error(_ACCOUNT_PREFIX + sid)
        if had_err:
            raise BillingCommitError("결제 정보를 불러오지 못했어요. 잠시 후 다시 시도해 주세요.")
        if saved:
            return _normalize_account(saved.get("plan", "free"), saved.get("token_balance", 0))
        return {"plan": "free", "token_balance": 0}
    acc = _in_memory.get(sid) or {}
    return _normalize_account(acc.get("plan", "free"), acc.get("token_balance", 0))


def _normalize_account_record(raw: Optional[dict]) -> dict:
    data = raw if isinstance(raw, dict) else {}
    norm = _normalize_account(data.get("plan", "free"), data.get("token_balance", 0))
    try:
        last_seq = max(0, int(data.get("last_seq") or 0))
    except (TypeError, ValueError):
        last_seq = 0
    norm["last_seq"] = last_seq
    return norm


def _apply_plan_and_ledger_atomic(
    sid: str, *, target_plan: str, oid: str = "", manual: bool = False, fallback_receipt: Optional[dict] = None
) -> dict:
    """셀러 원장 잠금 안에서 순서 재검사·계정(plan만 갱신, 잔액 보존)·영수증 완료를 한 번에 처리한다."""
    plan_norm = target_plan if target_plan in PLANS else "free"
    now_iso = datetime.now(timezone.utc).isoformat()
    result: dict = {
        "applied": True,
        "superseded": False,
        "plan": plan_norm,
        "durable": False,
        "account": {"plan": plan_norm, "token_balance": 0},
    }
    superseded_others: list[dict] = []
    updated_receipt: Optional[dict] = None
    updated_acc: Optional[dict] = None
    updated_ledger: Optional[dict] = None

    def _mutate_acc(existing: dict, *, plan_val: str, seq_val: int) -> dict:
        base = _normalize_account_record(existing if isinstance(existing, dict) and existing else None)
        cur_seq = int(base.get("last_seq") or 0)
        if seq_val > 0 and cur_seq > seq_val:
            return base  # 더 최신 seq가 이미 계정에 반영됨 — 덮어쓰지 않는다
        base["plan"] = plan_val
        base["last_seq"] = max(cur_seq, max(0, int(seq_val or 0)))
        return base

    def _mutate_ledger_and_account(raw_ledger: dict, acc_updater) -> dict:
        nonlocal updated_receipt, updated_acc
        ledger = _normalize_ledger(raw_ledger if raw_ledger else (_ledger_by_seller.get(sid) or {}))
        if manual:
            seq = int(ledger["next_seq"]) + 1
            ledger["next_seq"] = seq
            ledger["last_applied_seq"] = max(int(ledger["last_applied_seq"]), seq)
            ledger["last_applied_plan"] = plan_norm
            updated_acc = acc_updater(plan_norm, seq)
            for old_oid in list(ledger["unapplied"]):
                rec = ledger["receipts"].get(old_oid)
                if isinstance(rec, dict) and int(rec.get("seq") or 0) < seq:
                    upd = dict(rec)
                    upd["applied"] = True
                    upd["superseded"] = True
                    upd["applied_at"] = now_iso
                    ledger["receipts"][old_oid] = upd
                    superseded_others.append(upd)
            ledger["unapplied"] = []
            result.update(
                applied=True,
                superseded=False,
                plan=str(updated_acc.get("plan") or plan_norm),
                account={"plan": str(updated_acc.get("plan") or plan_norm),
                         "token_balance": int(updated_acc.get("token_balance") or 0)},
            )
            return _prune_ledger_receipts(ledger)

        if oid and oid in ledger["terminated"]:
            raise BillingTerminatedError("결제 상태를 완료로 확인하지 못했어요.")
        cur_rec = dict(ledger["receipts"].get(oid) or {})
        if not cur_rec:
            if isinstance(fallback_receipt, dict) and fallback_receipt.get("seller_id") == sid:
                fb_seq = int(fallback_receipt.get("seq") or 0)
                fb_applied = bool(fallback_receipt.get("applied"))
                last_seq = int(ledger["last_applied_seq"])
                if fb_applied or (fb_seq > 0 and fb_seq <= last_seq):
                    was_sup = bool(fallback_receipt.get("superseded") or (fb_seq > 0 and fb_seq < last_seq))
                    winner = str(ledger.get("last_applied_plan") or fallback_receipt.get("plan") or "free")
                    result.update(
                        applied=True,
                        superseded=was_sup,
                        plan=(winner if winner in PLANS else plan_norm),
                    )
                    return _prune_ledger_receipts(ledger)
            raise BillingCommitError(DELAY_NOTICE_ERROR)
        rec_seq = int(cur_rec.get("seq") or 0)
        already_applied = bool(cur_rec.get("applied"))
        last_seq = int(ledger["last_applied_seq"])
        last_plan = str(ledger.get("last_applied_plan") or "")
        later_replaced = bool(
            (rec_seq > 0 and rec_seq < last_seq)
            or (last_seq > 0 and last_plan not in ("", str(cur_rec.get("plan") or "")))
        )
        is_superseded = bool(
            cur_rec.get("superseded")
            or cur_rec.get("live") is False
            or (not already_applied and rec_seq > 0 and rec_seq <= last_seq)
            or (already_applied and later_replaced)
        )
        if already_applied or is_superseded:
            cur_rec["applied"] = True
            cur_rec["superseded"] = is_superseded
            cur_rec["applied_at"] = cur_rec.get("applied_at") or now_iso
            ledger["receipts"][oid] = dict(cur_rec)
            ledger["unapplied"] = [x for x in ledger["unapplied"] if x != oid]
            updated_receipt = dict(cur_rec)
            winner = str(ledger.get("last_applied_plan") or "")
            result.update(applied=True, superseded=is_superseded, plan=(winner if winner in PLANS else plan_norm))
            return _prune_ledger_receipts(ledger)

        rec_plan = str(cur_rec.get("plan") or plan_norm)
        rec_plan = rec_plan if rec_plan in PLANS else "free"
        updated_acc = acc_updater(rec_plan, rec_seq)
        cur_rec["applied"] = True
        cur_rec["superseded"] = False
        cur_rec["applied_at"] = cur_rec.get("applied_at") or now_iso
        ledger["receipts"][oid] = dict(cur_rec)
        ledger["confirming"].pop(oid, None)
        if rec_seq >= int(ledger["last_applied_seq"]):
            ledger["last_applied_seq"] = rec_seq
            ledger["last_applied_plan"] = rec_plan
        cutoff = int(ledger["last_applied_seq"])
        keep: list[str] = []
        for other_oid in list(ledger["unapplied"]):
            if other_oid == oid:
                continue
            other = ledger["receipts"].get(other_oid)
            other_seq = int(other.get("seq") or 0) if isinstance(other, dict) else 0
            if other_seq > 0 and other_seq <= cutoff and isinstance(other, dict):
                upd_other = dict(other)
                upd_other["applied"] = True
                upd_other["superseded"] = True
                upd_other["applied_at"] = now_iso
                ledger["receipts"][other_oid] = upd_other
                superseded_others.append(upd_other)
            else:
                keep.append(other_oid)
        ledger["unapplied"] = keep
        updated_receipt = dict(cur_rec)
        result.update(
            applied=True,
            superseded=False,
            plan=rec_plan,
            account={"plan": str(updated_acc.get("plan") or rec_plan),
                     "token_balance": int(updated_acc.get("token_balance") or 0)},
        )
        return _prune_ledger_receipts(ledger)

    with _seller_lock(sid):
        st = _pg_state()
        if _durable_state_required() and _real_pg_enabled() and st is not None and hasattr(st, "state_update_in_tx"):
            try:
                from src.db import pg
                with pg.tx() as cur:
                    locked = _lock_pg_billing_keys(
                        cur,
                        sid=sid,
                        oid=oid,
                        need_account=True,
                        need_terminated=bool(oid),
                        need_confirmed=bool(oid),
                    )
                    if oid:
                        tval = locked["terminated"]
                        if tval and not tval.get("deleted"):
                            raise BillingTerminatedError("결제 상태를 완료로 확인하지 못했어요.")

                    def _tx_acc(plan_val: str, seq_val: int) -> dict:
                        return st.state_update_in_tx(
                            cur,
                            _ACCOUNT_PREFIX + sid,
                            lambda existing: _mutate_acc(existing, plan_val=plan_val, seq_val=seq_val),
                        )
                    updated_ledger = st.state_update_in_tx(
                        cur, _LEDGER_PREFIX + sid, lambda raw: _mutate_ledger_and_account(raw, _tx_acc)
                    )
                    if oid and updated_receipt is not None:
                        st.state_update_in_tx(cur, _CONFIRMED_PREFIX + oid, lambda _v: dict(updated_receipt))
                    for other_rec in superseded_others:
                        other_oid = str(other_rec.get("order_id") or "")
                        if other_oid:
                            st.state_update_in_tx(cur, _CONFIRMED_PREFIX + other_oid, lambda _v, r=other_rec: dict(r))
                result["durable"] = True
            except BillingCommitError:
                raise
            except Exception as exc:
                logger.warning("billing 원자 PG 커밋 실패(%s): %s", sid, exc)
                raise BillingCommitError(DELAY_NOTICE_ERROR if oid else "결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.") from exc
        else:
            need = _durable_state_required()
            if need:
                # 계정·원장 조회 오류 시 상태를 건드리기 전에 먼저 중단하고(계정은 단일 조회), 중간 실패 시 이전 스냅샷으로 되돌린다.
                prev_acc_raw, acc_err = _state_get_or_error(_ACCOUNT_PREFIX + sid)
                if acc_err:
                    raise BillingCommitError(DELAY_NOTICE_ERROR if oid else "결제 정보를 불러오지 못했어요. 잠시 후 다시 시도해 주세요.")
                prev_led_raw, led_err = _state_get_or_error(_LEDGER_PREFIX + sid)
                if led_err:
                    raise BillingCommitError(DELAY_NOTICE_ERROR if oid else "결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.")
                acc_written = {"done": False}
                led_written = {"done": False}

                def _fp_acc(plan_val: str, seq_val: int) -> dict:
                    acc_val, _ok = _state_update_checked(
                        _ACCOUNT_PREFIX + sid,
                        lambda existing: _mutate_acc(existing, plan_val=plan_val, seq_val=seq_val),
                        required=True,
                    )
                    acc_written["done"] = True
                    return acc_val

                try:
                    updated_ledger = _update_ledger(
                        sid, lambda raw: _mutate_ledger_and_account(raw, _fp_acc), required=True
                    )
                    led_written["done"] = True
                    result["durable"] = True
                    if oid and updated_receipt is not None:
                        _state_set_checked(_CONFIRMED_PREFIX + oid, updated_receipt, required=need)
                except BillingCommitError:
                    if acc_written["done"]:
                        _state_set_checked(
                            _ACCOUNT_PREFIX + sid,
                            copy.deepcopy(prev_acc_raw) if prev_acc_raw else {"plan": "free", "token_balance": 0, "last_seq": 0},
                            required=False,
                        )
                        _in_memory.pop(sid, None)
                    if led_written["done"]:
                        _state_set_checked(
                            _LEDGER_PREFIX + sid,
                            copy.deepcopy(prev_led_raw) if prev_led_raw else _normalize_ledger({}),
                            required=False,
                        )
                        _ledger_by_seller.pop(sid, None)
                    raise
            else:
                def _mem_acc(plan_val: str, seq_val: int) -> dict:
                    return _mutate_acc(_in_memory.get(sid) or {}, plan_val=plan_val, seq_val=seq_val)
                updated_ledger = _update_ledger(
                    sid, lambda raw: _mutate_ledger_and_account(raw, _mem_acc), required=False
                )
                result["durable"] = False
                if oid and updated_receipt is not None:
                    _state_set_checked(_CONFIRMED_PREFIX + oid, updated_receipt, required=False)
            for other_rec in superseded_others:
                other_oid = str(other_rec.get("order_id") or "")
                if other_oid:
                    _state_set_checked(_CONFIRMED_PREFIX + other_oid, other_rec, required=False)

        if updated_acc is not None:
            _in_memory[sid] = dict(updated_acc)
        if updated_ledger is not None:
            _ledger_by_seller[sid] = _normalize_ledger(updated_ledger)
        if oid and updated_receipt is not None:
            _confirmed_payments[oid] = dict(updated_receipt)
        for other_rec in superseded_others:
            other_oid = str(other_rec.get("order_id") or "")
            if other_oid:
                _cache_payment(_confirmed_payments, other_oid, other_rec)

    try:
        from src.utils import swr
        swr.drop(VIEW_KEY)
    except Exception:
        pass
    try:
        from .usage_meter import forget_plan
        forget_plan(sid)
    except Exception:
        pass
    return result


def _reconcile_sheet_with_ledger(sid: str) -> str:
    if not _SHEET_ID or not sid:
        return ""
    ledger, l_err = _read_ledger(sid, strict_on_error=True)
    if l_err and _plan_change_persistence_required():
        raise BillingCommitError(DELAY_NOTICE_ERROR)
    if ledger and int(ledger.get("last_applied_seq") or 0) > 0:
        winner_plan = str(ledger.get("last_applied_plan") or "")
        winner_seq = int(ledger.get("last_applied_seq") or 0)
        if winner_plan in PLANS:
            cur_sheet = _sheet_get(sid)
            if str(cur_sheet.get("plan") or "free") != winner_plan:
                if winner_plan != "free" and not _live_toss_configured():
                    return ""
                _save(
                    sid,
                    {"plan": winner_plan, "token_balance": 0},
                    only_plan=True,
                    expected_seq=winner_seq,
                    is_repair=True,
                )
            return winner_plan
    return ""


def set_plan(seller_id: Optional[str], plan: str) -> dict:
    """플랜 설정(실제 결제 확인 후/무료). 잘못된 plan은 free."""
    sid = str(seller_id or "")
    plan = plan if plan in PLANS else "free"
    with _seller_lock(sid):
        if _APPLYING_RECEIPT_SEQ.get() is None and _persistence_unavailable_in_prod():
            # 배포 환경에서 PG가 꺼져 있으면 live_/test_ 및 Sheets 유무와 무관하게 플랜을 바꾸지 않는다.
            raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.")
        if _APPLYING_RECEIPT_SEQ.get() is None and sid and not _SHEET_ID:
            if _durable_state_required() or sid in _ledger_by_seller:
                outcome = _apply_plan_and_ledger_atomic(sid, target_plan=plan, manual=True)
                acc = dict(outcome.get("account") or {"plan": plan, "token_balance": 0})
                acc["durable"] = bool(outcome.get("durable"))
                return acc
            saved_ledger, _err = _state_get_or_error(_LEDGER_PREFIX + sid)
            if saved_ledger:
                outcome = _apply_plan_and_ledger_atomic(sid, target_plan=plan, manual=True)
                acc = dict(outcome.get("account") or {"plan": plan, "token_balance": 0})
                acc["durable"] = bool(outcome.get("durable"))
                return acc
        manual_sheet = bool(_APPLYING_RECEIPT_SEQ.get() is None and sid and _SHEET_ID)
        need_ledger = _plan_change_persistence_required()
        outer_pg_owner = sid not in _HELD_PG_SHEET_LOCKS.get()
        tx_meta: dict = {
            "mutated": False,
            "had_row": True,
            "prev_plan": "free",
            "prev_bal": 0,
            "inner_compensated": False,
        }
        cur: dict = {}
        manual_seq = 0
        superseded_receipts: list[dict] = []
        pending_mem_acc: Optional[dict] = None
        try:
            with _with_pg_seller_lock(sid):
                if manual_sheet:
                    try:
                        ws_pre = _get_worksheet()
                        existing_sheet = _sheet_account(ws_pre, sid)
                    except Exception as exc:
                        logger.warning("billing 엄격 조회 실패(Sheets): %s", exc)
                        raise BillingCommitError("결제 정보를 불러오지 못했어요. 잠시 후 다시 시도해 주세요.") from exc
                    tx_meta["had_row"] = existing_sheet is not None
                    cur = dict(existing_sheet) if existing_sheet is not None else {"plan": "free", "token_balance": 0}
                else:
                    cur = _get_account_strict(sid)
                prev_sheet_plan = str(cur.get("plan") or "free")
                prev_bal = int(cur.get("token_balance") or 0)
                tx_meta["prev_plan"] = prev_sheet_plan
                tx_meta["prev_bal"] = prev_bal
                if manual_sheet:
                    saved_ledger = None
                    if need_ledger or sid not in _ledger_by_seller:
                        saved_ledger, l_err = _read_ledger(sid, strict_on_error=False)
                        if l_err and need_ledger:
                            raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.")
                    has_ledger = need_ledger or (sid in _ledger_by_seller) or bool(saved_ledger)
                    if has_ledger:
                        # 1단계: next_seq만 예약한다 — last_applied_*와 unapplied는 아직 건드리지 않아
                        # Sheets·PG 계정 쓰기가 연달아 실패해도 기존 승인 영수증과 플랜이 사라지지 않는다.
                        seq_holder: dict = {"seq": 0}

                        def _reserve_manual_only(ledger: dict) -> dict:
                            nxt = int(ledger["next_seq"]) + 1
                            ledger["next_seq"] = nxt
                            seq_holder["seq"] = nxt
                            return ledger

                        _update_ledger(sid, _reserve_manual_only, required=need_ledger)
                        manual_seq = int(seq_holder["seq"] or 0)
                # 2단계: Sheets 셀만 갱신 → 3단계: PG 계정 미러 → PG 원장 확정.
                # 쓰기 중 검증 TimeoutError 등 일반 예외도 전부 보상해 Sheets·PG 상태를 되돌린다.
                cur["plan"] = plan
                pg_acc_written = False
                prev_pg_acc: Optional[dict] = None
                winner_holder: dict = {"plan": plan, "seq": manual_seq}
                tx_meta["mutated"] = bool(manual_sheet)
                try:
                    durable = _save(
                        sid,
                        cur,
                        only_plan=True,
                        expected_seq=(manual_seq if manual_seq > 0 else None),
                        is_repair=False,
                        mirror_pg=(not manual_sheet),
                    )
                    if (need_ledger if manual_sheet else _durable_state_required()) and not durable:
                        raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.")
                    verified_sheet_bal = max(0, int(cur.get("token_balance", prev_bal) or 0))
                    if manual_sheet and _durable_state_required():
                        prev_pg_acc, pg_read_err = _read_pg_account_for_seller(sid)
                        if pg_read_err:
                            raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.")

                        def _mirror_manual_acc(existing: dict) -> dict:
                            had_row = isinstance(existing, dict) and bool(existing)
                            base = _normalize_account_record(existing if had_row else None)
                            if not had_row:
                                base["token_balance"] = verified_sheet_bal
                            if manual_seq > 0 and int(base.get("last_seq") or 0) > manual_seq:
                                return base
                            base["plan"] = plan
                            if manual_seq > 0:
                                base["last_seq"] = max(int(base.get("last_seq") or 0), manual_seq)
                            return base

                        saved_pg_acc, _ok = _update_pg_account_for_seller(sid, _mirror_manual_acc, required=True)
                        pg_acc_written = True
                        if saved_pg_acc:
                            pending_mem_acc = dict(saved_pg_acc)

                    if manual_seq > 0:
                        now_iso = datetime.now(timezone.utc).isoformat()

                        def _commit_manual_seq(ledger: dict) -> dict:
                            superseded_receipts.clear()
                            if manual_seq >= int(ledger["last_applied_seq"]):
                                ledger["last_applied_seq"] = manual_seq
                                ledger["last_applied_plan"] = plan
                                winner_holder.update(plan=plan, seq=manual_seq)
                            else:
                                w_plan = str(ledger.get("last_applied_plan") or "")
                                if w_plan in PLANS:
                                    winner_holder.update(plan=w_plan, seq=int(ledger["last_applied_seq"]))
                            cutoff = int(ledger["last_applied_seq"])
                            keep: list[str] = []
                            for old_oid in list(ledger["unapplied"]):
                                rec = ledger["receipts"].get(old_oid)
                                if isinstance(rec, dict) and int(rec.get("seq") or 0) <= cutoff:
                                    upd = dict(rec)
                                    upd["applied"] = True
                                    upd["superseded"] = True
                                    upd["applied_at"] = now_iso
                                    ledger["receipts"][old_oid] = upd
                                    superseded_receipts.append(upd)
                                else:
                                    keep.append(old_oid)
                            ledger["unapplied"] = keep
                            return ledger

                        _update_ledger(sid, _commit_manual_seq, required=need_ledger)
                except Exception as exc:
                    if pg_acc_written:
                        prev_restore = copy.deepcopy(prev_pg_acc) if prev_pg_acc else {
                            "plan": prev_sheet_plan, "token_balance": max(0, prev_bal), "last_seq": 0,
                        }

                        def _revert_manual_acc(existing: dict) -> dict:
                            base = _normalize_account_record(existing if isinstance(existing, dict) and existing else None)
                            if manual_seq == 0 or int(base.get("last_seq") or 0) == manual_seq:
                                return dict(prev_restore)
                            return base

                        _update_pg_account_for_seller(sid, _revert_manual_acc, required=False)
                        _in_memory.pop(sid, None)
                    if manual_sheet and _SHEET_TX.get() is None:
                        try:
                            if not tx_meta["had_row"]:
                                _rollback_appended_seller_row(sid)
                            else:
                                now_sheet = _sheet_get(sid)
                                if str(now_sheet.get("plan") or "free") != prev_sheet_plan:
                                    _save(
                                        sid,
                                        {"plan": prev_sheet_plan, "token_balance": prev_bal},
                                        only_plan=True,
                                        mirror_pg=False,
                                    )
                        except Exception:
                            pass
                        tx_meta["inner_compensated"] = True
                    if isinstance(exc, BillingCommitError):
                        raise
                    raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.") from exc
                cur["durable"] = durable
                if manual_seq > 0:
                    hcur = _held_cur_for(sid)
                    st = _pg_state()
                    for rec in sorted(superseded_receipts, key=lambda r: str(r.get("order_id") or "")):
                        old_oid = str(rec.get("order_id") or "")
                        if not old_oid:
                            continue
                        if hcur is not None and st is not None and hasattr(st, "state_update_in_tx"):
                            st.state_update_in_tx(hcur, _CONFIRMED_PREFIX + old_oid, lambda _v, r=rec: dict(r))
                        else:
                            _state_set_checked(_CONFIRMED_PREFIX + old_oid, rec, required=False)
                elif _APPLYING_RECEIPT_SEQ.get() is None and sid:
                    superseded_receipts = _bump_ledger_for_manual_plan(sid, applied_plan=plan)
        except Exception:
            if manual_sheet and not _real_pg_enabled() and tx_meta["mutated"] and not tx_meta["inner_compensated"] and outer_pg_owner:
                _compensate_sheet_after_pg_rollback(
                    sid,
                    had_row_before=bool(tx_meta["had_row"]),
                    prev_plan=str(tx_meta["prev_plan"]),
                    prev_bal=int(tx_meta["prev_bal"]),
                )
            raise
        if pending_mem_acc is not None and outer_pg_owner:
            _in_memory[sid] = dict(pending_mem_acc)
        if outer_pg_owner:
            for rec in superseded_receipts:
                old_oid = str(rec.get("order_id") or "")
                if old_oid:
                    _confirmed_payments[old_oid] = dict(rec)
        if _SHEET_ID and sid and _APPLYING_RECEIPT_SEQ.get() is None:
            try:
                winner = _reconcile_sheet_with_ledger(sid)
                if winner in PLANS:
                    cur["plan"] = winner
            except BillingCommitError:
                raise
            except Exception as exc:
                logger.warning("Sheets 최종 플랜 보정 확인 실패(%s): %s", sid, exc)
    try:
        from .usage_meter import forget_plan
        forget_plan(sid)                    # Y15: 올린 직후 한도가 바로 풀리게(플랜 캐시 60초를 기다리지 않는다)
    except Exception:
        pass
    return cur


_DEFAULT_SET_PLAN = set_plan


def add_tokens(seller_id: Optional[str], amount: int) -> dict:
    if _persistence_unavailable_in_prod():
        raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.")
    sid = str(seller_id or "")
    delta = int(amount or 0)
    with _seller_lock(sid):
        if _SHEET_ID and _real_pg_enabled():
            # Seed the balance once, before the first non-transactional write.
            with _with_pg_seller_lock(sid), _locked_sheet_rows(sid):
                account, error = _read_pg_account_for_seller(sid)
                if error:
                    raise BillingCommitError(DELAY_NOTICE_ERROR)
                if not account or "token_balance" not in account or "plan" not in account:
                    initial = _get_account_strict(sid)
                    ledger = _tx_peek_for_update(_held_cur_for(sid), _LEDGER_PREFIX + sid)
                    # A sheet alone cannot authorize a paid plan after a rollback.
                    seed = {"plan": _authoritative_ledger_plan(ledger) or "free",
                            "token_balance": initial["token_balance"]}
                    _update_pg_account_for_seller(
                        sid, lambda old: {**seed, **(old or {})}, required=True)
        cur = _get_account_strict(sid)
        cur["token_balance"] = max(0, cur["token_balance"] + delta)
        durable = _save(sid, cur, token_delta=delta)
        cur["durable"] = durable
        return cur


def _save(
    sid: str,
    acc: dict,
    *,
    only_plan: bool = False,
    token_delta: Optional[int] = None,
    expected_seq: Optional[int] = None,
    is_repair: bool = False,
    mirror_pg: bool = True,
    authoritative_seq: bool = False,
) -> bool:
    normalized = _normalize_account(acc.get("plan", "free"), acc.get("token_balance", 0))
    eff_seq = expected_seq if expected_seq is not None else _APPLYING_RECEIPT_SEQ.get()
    eff_seq_int = int(eff_seq) if eff_seq is not None else 0
    if eff_seq_int > 0 and sid:
        ledger, had_err = _read_ledger(sid, strict_on_error=True)
        if had_err and _durable_state_required():
            raise BillingCommitError(DELAY_NOTICE_ERROR)
        if ledger:
            last_seq = int(ledger.get("last_applied_seq") or 0)
            if (last_seq > eff_seq_int) if is_repair else (last_seq >= eff_seq_int):
                return True  # 더 최신 seq가 이미 커밋됨 — 구 플랜으로 덮어쓰지 않는다
    try:
        from src.utils import swr
        swr.drop(VIEW_KEY)                       # 저장하면 화면용 기억을 지운다(다음 화면이 새 값을 읽는다)
    except Exception:
        pass
    if _SHEET_ID:
        outer_pg_owner = sid not in _HELD_PG_SHEET_LOCKS.get()
        sheet_undo: dict = {"mode": None}
        pending_mem_pg: Optional[dict] = None
        try:
            with _with_pg_seller_lock(sid), _locked_sheet_rows(sid):
                effects = _SHEET_TX.get()
                if effects is not None and "before" not in effects:
                    account, error = _read_pg_account_for_seller(sid)
                    if error:
                        raise BillingCommitError(DELAY_NOTICE_ERROR)
                    effects["account"] = account
                    effects["before"] = _sheet_account(_get_worksheet(), sid)
                if effects is not None and token_delta is not None:
                    balance = int(effects["account"]["token_balance"])
                    normalized["token_balance"] = max(0, balance + int(token_delta))
                    acc["token_balance"] = normalized["token_balance"]
                if only_plan:
                    target_plan = normalized["plan"]
                    converged = False
                    wrote_row = None
                    wrote_plan_col = None
                    old_row_plan = None
                    did_append = False
                    verified_bal = normalized["token_balance"]
                    try:
                        for _attempt in range(3):
                            ws = _get_worksheet()
                            values = ws.get_all_values()
                            header = values[0] if values else _HEADERS
                            col = {h: i for i, h in enumerate(header)}
                            plan_col_idx = col.get("plan", 1)
                            bal_col_idx = col.get("token_balance", 2)
                            found_row = None
                            for r, row in enumerate(values[1:], start=2):
                                if col.get("seller_id", 0) < len(row) and str(row[col["seller_id"]] or "") == sid:
                                    found_row = r
                                    break
                            if found_row is None:
                                new_row = [""] * len(header)
                                new_row[col.get("seller_id", 0)] = sid
                                new_row[plan_col_idx] = target_plan
                                new_row[bal_col_idx] = str(normalized["token_balance"])
                                did_append = True
                                sheet_undo = {"mode": "append"}
                                ws.append_row(new_row)
                                saved = _sheet_account(ws, sid)
                                if not _account_matches_saved(saved, {**normalized, "plan": target_plan}):
                                    raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.")
                                verified_bal = max(0, int((saved or {}).get("token_balance", normalized["token_balance"]) or 0))
                            else:
                                if old_row_plan is None:
                                    raw_row = values[found_row - 1]
                                    old_row_plan = str(raw_row[plan_col_idx] if plan_col_idx < len(raw_row) else "free") or "free"
                                    wrote_row = found_row
                                    wrote_plan_col = plan_col_idx + 1
                                    sheet_undo = {
                                        "mode": "plan",
                                        "row": found_row,
                                        "plan_col": plan_col_idx + 1,
                                        "old_plan": old_row_plan,
                                    }
                                ws.update_cell(found_row, plan_col_idx + 1, target_plan)
                                saved = _sheet_account(ws, sid)
                                if not saved or str(saved.get("plan", "free")) != str(target_plan):
                                    raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.")
                                verified_bal = max(0, int(saved.get("token_balance", normalized["token_balance"]) or 0))
                            normalized["plan"] = target_plan
                            acc["token_balance"] = verified_bal
                            if eff_seq_int > 0 and sid:
                                after_ledger, a_err = _read_ledger(sid, strict_on_error=True)
                                if a_err and _plan_change_persistence_required():
                                    raise BillingCommitError(DELAY_NOTICE_ERROR)
                                if after_ledger:
                                    last_seq = int(after_ledger.get("last_applied_seq") or 0)
                                    winner_plan = str(after_ledger.get("last_applied_plan") or "")
                                    if last_seq > eff_seq_int and winner_plan in PLANS and winner_plan != target_plan:
                                        target_plan = winner_plan
                                        eff_seq_int = last_seq
                                        continue
                            converged = True
                            break
                        if not converged:
                            raise BillingCommitError(DELAY_NOTICE_ERROR)
                        if mirror_pg and _durable_state_required():
                            def _mirror_plan(existing: dict) -> dict:
                                had_row = isinstance(existing, dict) and bool(existing)
                                base = _normalize_account_record(existing if had_row else None)
                                if not had_row:
                                    base["token_balance"] = verified_bal
                                if authoritative_seq:
                                    if eff_seq_int == 0 or int(base.get("last_seq") or 0) >= eff_seq_int:
                                        base["plan"] = normalized["plan"]
                                        base["last_seq"] = eff_seq_int
                                        return base
                                elif eff_seq_int > 0 and int(base.get("last_seq") or 0) > eff_seq_int:
                                    return base
                                base["plan"] = normalized["plan"]
                                if eff_seq_int > 0:
                                    base["last_seq"] = max(int(base.get("last_seq") or 0), eff_seq_int)
                                return base
                            saved_pg, _ok = _update_pg_account_for_seller(sid, _mirror_plan, required=True)
                            if saved_pg:
                                pending_mem_pg = dict(saved_pg)
                    except Exception as exc:
                        if effects is None and wrote_row is not None and wrote_plan_col is not None and old_row_plan is not None:
                            _direct_revert_sheet_cells(
                                sid,
                                fallback_row=wrote_row,
                                plan_col_1based=wrote_plan_col,
                                old_plan=old_row_plan,
                            )
                        elif effects is None and did_append:
                            _rollback_appended_seller_row(sid)
                        sheet_undo["mode"] = None
                        try:
                            from src.utils import swr
                            swr.drop(VIEW_KEY)
                        except Exception:
                            pass
                        if isinstance(exc, BillingCommitError):
                            raise
                        raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.") from exc
                else:
                    ws = _get_worksheet()
                    values = ws.get_all_values()
                    header = values[0] if values else _HEADERS
                    col = {h: i for i, h in enumerate(header)}
                    updated_existing = False
                    for r, row in enumerate(values[1:], start=2):
                        if col.get("seller_id", 0) < len(row) and str(row[col["seller_id"]] or "") == sid:
                            updated_existing = True
                            old_plan_val = str(row[col.get("plan", 1)] if col.get("plan", 1) < len(row) else "free") or "free"
                            old_bal_val = str(row[col.get("token_balance", 2)] if col.get("token_balance", 2) < len(row) else "0") or "0"
                            plan_col_1 = col.get("plan", 1) + 1
                            bal_col_1 = col.get("token_balance", 2) + 1
                            wrote_any = False
                            try:
                                if token_delta is not None:
                                    bal_idx = col.get("token_balance", 2)
                                    existing_bal = 0
                                    if bal_idx < len(row):
                                        try:
                                            existing_bal = max(0, int(row[bal_idx] or 0))
                                        except (TypeError, ValueError):
                                            existing_bal = 0
                                    new_bal = normalized["token_balance"] if effects is not None else max(0, existing_bal + int(token_delta))
                                    wrote_any = True
                                    sheet_undo = {
                                        "mode": "bal",
                                        "row": r,
                                        "bal_col": bal_col_1,
                                        "old_bal": old_bal_val,
                                    }
                                    ws.update_cell(r, bal_col_1, str(new_bal))
                                    saved = _sheet_account(ws, sid)
                                    if not saved or int(saved.get("token_balance", 0) or 0) != new_bal:
                                        raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.")
                                    normalized["token_balance"] = new_bal
                                    verified_plan = str(saved.get("plan", old_plan_val) or "free")
                                else:
                                    wrote_any = True
                                    sheet_undo = {
                                        "mode": "both",
                                        "row": r,
                                        "plan_col": plan_col_1,
                                        "old_plan": old_plan_val,
                                        "bal_col": bal_col_1,
                                        "old_bal": old_bal_val,
                                    }
                                    ws.update_cell(r, plan_col_1, normalized["plan"])
                                    ws.update_cell(r, bal_col_1, str(normalized["token_balance"]))
                                    saved = _sheet_account(ws, sid)
                                    if not _account_matches_saved(saved, normalized):
                                        raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.")
                                    verified_plan = str((saved or {}).get("plan", normalized["plan"]) or "free")
                                acc["plan"] = verified_plan if verified_plan in PLANS else "free"
                                acc["token_balance"] = normalized["token_balance"]
                                if mirror_pg and _durable_state_required():
                                    def _mirror(existing: dict) -> dict:
                                        had_row = isinstance(existing, dict) and bool(existing)
                                        base = _normalize_account_record(existing if had_row else None)
                                        if eff_seq_int > 0 and int(base.get("last_seq") or 0) > eff_seq_int:
                                            return base
                                        if token_delta is not None:
                                            if not had_row and verified_plan in PLANS:
                                                base["plan"] = verified_plan
                                            # 검증 완료된 Sheets 잔액으로 맞춘다(기존 PG 행이 없거나 뒤처져도 drift 방지)
                                            base["token_balance"] = normalized["token_balance"]
                                        else:
                                            base["plan"] = normalized["plan"]
                                            base["token_balance"] = normalized["token_balance"]
                                        if eff_seq_int > 0:
                                            base["last_seq"] = max(int(base.get("last_seq") or 0), eff_seq_int)
                                        return base
                                    saved_pg, _ok = _update_pg_account_for_seller(sid, _mirror, required=True)
                                    if saved_pg:
                                        pending_mem_pg = dict(saved_pg)
                            except Exception as exc:
                                if effects is None and wrote_any:
                                    if token_delta is not None:
                                        _direct_revert_sheet_cells(
                                            sid,
                                            fallback_row=r,
                                            bal_col_1based=bal_col_1,
                                            old_bal=old_bal_val,
                                        )
                                    else:
                                        _direct_revert_sheet_cells(
                                            sid,
                                            fallback_row=r,
                                            plan_col_1based=plan_col_1,
                                            old_plan=old_plan_val,
                                            bal_col_1based=bal_col_1,
                                            old_bal=old_bal_val,
                                        )
                                    sheet_undo["mode"] = None
                                    try:
                                        from src.utils import swr
                                        swr.drop(VIEW_KEY)
                                    except Exception:
                                        pass
                                if isinstance(exc, BillingCommitError):
                                    raise
                                raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.") from exc
                            break
                    if not updated_existing:
                        new_row = [""] * len(header)
                        new_row[col.get("seller_id", 0)] = sid
                        new_row[col.get("plan", 1)] = normalized["plan"]
                        new_row[col.get("token_balance", 2)] = str(normalized["token_balance"])
                        did_append_gen = False
                        try:
                            did_append_gen = True
                            sheet_undo = {"mode": "append"}
                            ws.append_row(new_row)
                            saved = _sheet_account(ws, sid)
                            if not _account_matches_saved(saved, normalized):
                                raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.")
                            if mirror_pg and _durable_state_required():
                                saved_pg, _ok = _update_pg_account_for_seller(
                                    sid,
                                    lambda existing: {
                                        "plan": normalized["plan"],
                                        "token_balance": normalized["token_balance"],
                                        "last_seq": max(int((existing or {}).get("last_seq") or 0), max(0, eff_seq_int)),
                                    },
                                    required=True,
                                )
                                if saved_pg:
                                    pending_mem_pg = dict(saved_pg)
                        except Exception as exc:
                            if effects is None and did_append_gen:
                                _rollback_appended_seller_row(sid)
                            sheet_undo["mode"] = None
                            try:
                                from src.utils import swr
                                swr.drop(VIEW_KEY)
                            except Exception:
                                pass
                            if isinstance(exc, BillingCommitError):
                                raise
                            raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.") from exc
        except BillingCommitError:
            if outer_pg_owner and not _real_pg_enabled() and sheet_undo.get("mode"):
                _undo_sheet_mutation(sid, sheet_undo)
            raise
        except Exception as exc:
            if outer_pg_owner and not _real_pg_enabled() and sheet_undo.get("mode"):
                _undo_sheet_mutation(sid, sheet_undo)
            logger.warning("billing 저장 실패(비영속): %s", exc)
            raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.") from exc
        if pending_mem_pg is not None and outer_pg_owner:
            _in_memory[sid] = dict(pending_mem_pg)
        return True
    if _durable_state_required():
        def _mutate_acc(existing: dict) -> dict:
            base = _normalize_account_record(existing if isinstance(existing, dict) and existing else None)
            if eff_seq_int > 0 and int(base.get("last_seq") or 0) > eff_seq_int:
                return base
            if only_plan:
                base["plan"] = normalized["plan"]
            elif token_delta is not None:
                base["token_balance"] = max(0, base["token_balance"] + int(token_delta))
            else:
                base["plan"] = normalized["plan"]
                base["token_balance"] = normalized["token_balance"]
            if eff_seq_int > 0:
                base["last_seq"] = max(int(base.get("last_seq") or 0), eff_seq_int)
            return base

        saved_acc, _ok = _state_update_checked(_ACCOUNT_PREFIX + sid, _mutate_acc, required=True)
        _in_memory[sid] = dict(saved_acc)
        return True
    prev_mem = _normalize_account_record(_in_memory.get(sid))
    if eff_seq_int > 0 and int(prev_mem.get("last_seq") or 0) > eff_seq_int:
        return False
    if only_plan:
        prev_mem["plan"] = normalized["plan"]
    elif token_delta is not None:
        prev_mem["token_balance"] = max(0, prev_mem["token_balance"] + int(token_delta))
    else:
        prev_mem["plan"] = normalized["plan"]
        prev_mem["token_balance"] = normalized["token_balance"]
    if eff_seq_int > 0:
        prev_mem["last_seq"] = max(int(prev_mem.get("last_seq") or 0), eff_seq_int)
    _in_memory[sid] = prev_mem
    return False


def _normalize_ledger(raw: Optional[dict]) -> dict:
    data = raw if isinstance(raw, dict) else {}
    receipts = {}
    for k, v in (data.get("receipts") or {}).items():
        if isinstance(v, dict):
            receipts[str(k)] = dict(v)
    confirming = {}
    for k, v in (data.get("confirming") or {}).items():
        if isinstance(v, dict):
            confirming[str(k)] = dict(v)
    terminated = {}
    for k, v in (data.get("terminated") or {}).items():
        if isinstance(v, dict):
            terminated[str(k)] = dict(v)
    unapplied = [str(x) for x in dict.fromkeys(data.get("unapplied") or []) if x]
    last_plan = str(data.get("last_applied_plan") or "")
    if last_plan not in PLANS:
        last_plan = ""
    base_plan = str(data.get("baseline_plan") or "")
    if base_plan not in PLANS:
        base_plan = ""
    return {
        "next_seq": max(0, int(data.get("next_seq") or 0)),
        "last_applied_seq": max(0, int(data.get("last_applied_seq") or 0)),
        "last_applied_plan": last_plan,
        "baseline_plan": base_plan,
        "unapplied": unapplied,
        "receipts": receipts,
        "confirming": confirming,
        "terminated": terminated,
    }


def _authoritative_ledger_plan(ledger: Optional[dict]) -> str:
    if not isinstance(ledger, dict):
        return ""
    last_seq = int(ledger.get("last_applied_seq") or 0)
    last_plan = str(ledger.get("last_applied_plan") or "")
    if last_seq > 0 and last_plan in PLANS:
        return last_plan
    base_plan = str(ledger.get("baseline_plan") or "")
    if base_plan in PLANS:
        return base_plan
    return ""


def _ensure_sheet_baseline_plan(sid: str, ledger: Optional[dict]) -> dict:
    if not _SHEET_ID or not sid:
        return ledger if isinstance(ledger, dict) else _normalize_ledger({})
    cur = _normalize_ledger(ledger)
    if int(cur.get("last_applied_seq") or 0) > 0 or cur.get("baseline_plan") in PLANS:
        return cur
    pre_sheet = _get_account_strict(sid)
    pre_plan = str(pre_sheet.get("plan") or "free")
    if pre_plan not in PLANS:
        pre_plan = "free"

    def _save_base(raw_l: dict) -> dict:
        if int(raw_l.get("last_applied_seq") or 0) == 0 and raw_l.get("baseline_plan") not in PLANS:
            raw_l["baseline_plan"] = pre_plan
        return raw_l

    return _update_ledger(sid, _save_base, required=_durable_state_required())


def _prune_ledger_receipts(ledger: dict) -> dict:
    unapplied_set = set(ledger.get("unapplied") or [])
    receipts = ledger.get("receipts") or {}
    applied_items = [
        (int(v.get("seq") or 0), k)
        for k, v in receipts.items()
        if k not in unapplied_set and isinstance(v, dict) and v.get("applied")
    ]
    if len(applied_items) > _MAX_APPLIED_RECEIPTS:
        applied_items.sort(key=lambda pair: pair[0])
        for _seq, old_k in applied_items[: len(applied_items) - _MAX_APPLIED_RECEIPTS]:
            receipts.pop(old_k, None)
    ledger["receipts"] = receipts
    terminated = ledger.get("terminated") or {}
    if len(terminated) > _MAX_APPLIED_RECEIPTS:
        term_items = sorted(
            ((str(v.get("terminated_at") or ""), k) for k, v in terminated.items() if isinstance(v, dict)),
            key=lambda pair: pair[0],
        )
        for _ts, old_k in term_items[: len(term_items) - _MAX_APPLIED_RECEIPTS]:
            terminated.pop(old_k, None)
    ledger["terminated"] = terminated
    return ledger


def _read_ledger(sid: str, *, strict_on_error: bool = False) -> tuple[Optional[dict], bool]:
    if not sid:
        return None, False
    hcur = _held_cur_for(sid)
    if hcur is not None:
        try:
            raw = _tx_peek_for_update(hcur, _LEDGER_PREFIX + sid)
        except Exception as exc:
            logger.warning("billing 트랜잭션 내 원장 조회 실패(%s): %s", sid, exc)
            if strict_on_error and _plan_change_persistence_required():
                raise BillingCommitError(DELAY_NOTICE_ERROR)
            mem = _ledger_by_seller.get(sid)
            return (_normalize_ledger(mem) if mem else None), True
        if raw:
            norm = _normalize_ledger(raw)
            _ledger_by_seller[sid] = dict(norm)
            return norm, False
        return None, False
    saved, had_err = _state_get_or_error(_LEDGER_PREFIX + sid)
    if had_err:
        if strict_on_error and _plan_change_persistence_required():
            raise BillingCommitError(DELAY_NOTICE_ERROR)
        mem = _ledger_by_seller.get(sid)
        return (_normalize_ledger(mem) if mem else None), True
    if saved:
        norm = _normalize_ledger(saved)
        _ledger_by_seller[sid] = dict(norm)
        return norm, False
    mem = _ledger_by_seller.get(sid)
    return (_normalize_ledger(mem) if mem else None), False


def _update_ledger(sid: str, fn, *, required: Optional[bool] = None) -> dict:
    need = _durable_state_required() if required is None else bool(required)
    hcur = _held_cur_for(sid)
    st = _pg_state()
    if hcur is not None and st is not None and hasattr(st, "state_update_in_tx"):
        try:
            updated = _tx_update_ledger(hcur, st, sid, fn)
        except Exception as exc:
            logger.warning("billing 트랜잭션 내 원장 갱신 실패(%s): %s", sid, exc)
            if need:
                raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.") from exc
            if _durable_state_required():
                raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.") from exc
            local = _prune_ledger_receipts(_normalize_ledger(fn(_normalize_ledger(_ledger_by_seller.get(sid) or {}))))
            _ledger_by_seller[sid] = local
            return local
        norm = _normalize_ledger(updated)
        _ledger_by_seller[sid] = norm
        return norm
    holder: dict = {}

    def _apply(cur: dict) -> dict:
        base = cur if cur else (_ledger_by_seller.get(sid) or {})
        nxt = _prune_ledger_receipts(_normalize_ledger(fn(_normalize_ledger(base))))
        holder["val"] = nxt
        return nxt

    updated, ok = _state_update_checked(_LEDGER_PREFIX + sid, _apply, required=need)
    if ok:
        norm = _normalize_ledger(updated)
        _ledger_by_seller[sid] = norm
        return norm
    # Non-strict fallback when app_state is unavailable (in-memory only).
    if _durable_state_required():
        return _normalize_ledger(_ledger_by_seller.get(sid) or {})
    local = _apply(_ledger_by_seller.get(sid) or {})
    _ledger_by_seller[sid] = local
    return local


def _bump_ledger_for_manual_plan(sid: str, *, applied_plan: str = "") -> list[dict]:
    mem_ledger = _ledger_by_seller.get(sid)
    saved_ledger, had_err = _read_ledger(sid, strict_on_error=False)
    if had_err:
        if _payment_persistence_required():
            raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.")
        if not mem_ledger:
            return []
    if not mem_ledger and not saved_ledger:
        return []
    superseded_receipts: list[dict] = []
    plan_norm = applied_plan if applied_plan in PLANS else ""

    def _bump(ledger: dict) -> dict:
        seq = int(ledger["next_seq"]) + 1
        ledger["next_seq"] = seq
        ledger["last_applied_seq"] = max(int(ledger["last_applied_seq"]), seq)
        if plan_norm:
            ledger["last_applied_plan"] = plan_norm
        now_iso = datetime.now(timezone.utc).isoformat()
        for old_oid in list(ledger["unapplied"]):
            rec = ledger["receipts"].get(old_oid)
            if isinstance(rec, dict) and int(rec.get("seq") or 0) < seq:
                upd = dict(rec)
                upd["applied"] = True
                upd["superseded"] = True
                upd["applied_at"] = now_iso
                ledger["receipts"][old_oid] = upd
                superseded_receipts.append(upd)
        ledger["unapplied"] = []
        return ledger

    _update_ledger(sid, _bump, required=_payment_persistence_required())
    hcur = _held_cur_for(sid)
    st = _pg_state()
    for rec in sorted(superseded_receipts, key=lambda r: str(r.get("order_id") or "")):
        old_oid = str(rec.get("order_id") or "")
        if not old_oid:
            continue
        if hcur is not None and st is not None and hasattr(st, "state_update_in_tx"):
            st.state_update_in_tx(hcur, _CONFIRMED_PREFIX + old_oid, lambda _v, r=rec: dict(r))
        else:
            _state_set_checked(_CONFIRMED_PREFIX + old_oid, rec, required=False)
    return superseded_receipts


def claim_confirm_payment(
    *, seller_id: Optional[str], plan: str, order_id: str, amount: int, payment_key: str, live: bool = True
) -> tuple[dict, str]:
    """원장 잠금 안에서 최초 /confirm 호출권과 seq, 결제 환경(live)을 원자적으로 예약한다.

    반환: `(기록, 상태)` — 상태: `claimed` | `already_confirming` | `already_confirmed` | `terminated` | `env_mismatch` | `mismatch`.
    """
    sid = str(seller_id or "")
    oid = str(order_id or "")
    plan_norm = plan if plan in PLANS else "free"
    now_iso = datetime.now(timezone.utc).isoformat()
    intent = {
        "seller_id": sid,
        "plan": plan_norm,
        "order_id": oid,
        "amount": int(amount or 0),
        "payment_key": str(payment_key or ""),
        "seq": 0,
        "live": bool(live),
        "started_at": now_iso,
    }
    if _persistence_unavailable_in_prod():
        raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.")
    if not sid or not oid:
        return intent, "mismatch"

    need = _payment_persistence_required() if live else _test_persistence_required()
    holder: dict = {"rec": intent, "state": "claimed"}

    def _check_prior_dicts(prior_term: Optional[dict], prior_confirmed: Optional[dict], prior_test_claim: Optional[dict]) -> bool:
        if isinstance(prior_term, dict) and prior_term and not prior_term.get("deleted"):
            if prior_term.get("seller_id") and prior_term.get("seller_id") != sid:
                holder.update(rec=dict(prior_term), state="mismatch")
            else:
                holder.update(rec=dict(prior_term), state="terminated")
            return True
        if isinstance(prior_confirmed, dict) and prior_confirmed and not prior_confirmed.get("deleted"):
            if prior_confirmed.get("seller_id") != sid or int(prior_confirmed.get("amount") or 0) != int(amount or 0) or (
                prior_confirmed.get("payment_key") and prior_confirmed.get("payment_key") != str(payment_key or "")
            ):
                holder.update(rec=dict(prior_confirmed), state="mismatch")
            elif bool(prior_confirmed.get("live", True)) != bool(live):
                holder.update(rec=dict(prior_confirmed), state="env_mismatch")
            else:
                holder.update(rec=dict(prior_confirmed), state="already_confirmed")
            return True
        if isinstance(prior_test_claim, dict) and prior_test_claim and not prior_test_claim.get("deleted"):
            if prior_test_claim.get("seller_id") != sid or int(prior_test_claim.get("amount") or 0) != int(amount or 0) or (
                prior_test_claim.get("payment_key") and prior_test_claim.get("payment_key") != str(payment_key or "")
            ):
                holder.update(rec=dict(prior_test_claim), state="mismatch")
            elif bool(prior_test_claim.get("live", False)) != bool(live):
                holder.update(rec=dict(prior_test_claim), state="env_mismatch")
            elif prior_test_claim.get("done") is True:
                holder.update(rec=dict(prior_test_claim), state="already_confirmed")
            elif prior_test_claim.get("sandbox_rejected") is True:
                holder.update(rec=dict(prior_test_claim), state="terminated")
            else:
                holder.update(rec=dict(prior_test_claim), state="already_confirming")
            return True
        return False

    def _claim(ledger: dict) -> dict:
        term = ledger["terminated"].get(oid)
        if isinstance(term, dict) and term:
            holder.update(rec=dict(term), state="terminated")
            return ledger
        existing_rec = ledger["receipts"].get(oid)
        if isinstance(existing_rec, dict) and existing_rec:
            if (
                existing_rec.get("seller_id") != sid
                or int(existing_rec.get("amount") or 0) != int(amount or 0)
                or (existing_rec.get("payment_key") and existing_rec.get("payment_key") != str(payment_key or ""))
            ):
                holder.update(rec=dict(existing_rec), state="mismatch")
                return ledger
            if bool(existing_rec.get("live", True)) != bool(live):
                holder.update(rec=dict(existing_rec), state="env_mismatch")
                return ledger
            holder.update(rec=dict(existing_rec), state="already_confirmed")
            return ledger
        existing_intent = ledger["confirming"].get(oid)
        if isinstance(existing_intent, dict) and existing_intent:
            if (
                existing_intent.get("seller_id") != sid
                or int(existing_intent.get("amount") or 0) != int(amount or 0)
                or (existing_intent.get("payment_key") and existing_intent.get("payment_key") != str(payment_key or ""))
            ):
                holder.update(rec=dict(existing_intent), state="mismatch")
                return ledger
            if bool(existing_intent.get("live", True)) != bool(live):
                holder.update(rec=dict(existing_intent), state="env_mismatch")
                return ledger
            holder.update(rec=dict(existing_intent), state="already_confirming")
            return ledger
        claimed = dict(intent)
        if live:
            seq = int(ledger["next_seq"]) + 1
            ledger["next_seq"] = seq
            claimed["seq"] = seq
        ledger["confirming"][oid] = claimed
        holder.update(rec=dict(claimed), state="claimed")
        return ledger

    with _seller_lock(sid):
        with _with_pg_seller_lock(sid):
            st = _pg_state()
            if _real_pg_enabled() and st is not None and hasattr(st, "state_update_in_tx"):
                updated_ledger = None
                try:
                    from src.db import pg
                    held_cur = (_HELD_PG_SHEET_CUR.get() or {}).get(sid)
                    tx_ctx = contextlib.nullcontext(held_cur) if held_cur is not None else pg.tx()
                    with tx_ctx as cur:
                        locked = _lock_pg_billing_keys(
                            cur,
                            sid=sid,
                            oid=oid,
                            need_terminated=True,
                            need_confirmed=True,
                            need_pending=True,
                            need_test_claimed=True,
                        )
                        if _check_prior_dicts(locked["terminated"], locked["confirmed"], locked["test_claimed"]):
                            return dict(holder["rec"]), str(holder["state"])
                        pending_locked = locked["pending"]
                        if isinstance(pending_locked, dict) and pending_locked:
                            if pending_locked.get("deleted") is True:
                                return dict(intent), "mismatch"
                            if pending_locked.get("seller_id") and pending_locked.get("seller_id") != sid:
                                return dict(pending_locked), "mismatch"
                            if "live" in pending_locked and bool(pending_locked.get("live")) != bool(live):
                                return dict(pending_locked), "env_mismatch"
                        updated_ledger = _tx_update_ledger(cur, st, sid, _claim)
                        if not live and holder["state"] == "claimed":
                            st.state_update_in_tx(cur, _TEST_CLAIMED_PREFIX + oid, lambda _v: dict(holder["rec"]))
                except BillingCommitError:
                    raise
                except Exception as exc:
                    logger.warning("billing 호출권 원자 예약 실패(%s, %s): %s", sid, oid, exc)
                    raise BillingCommitError(DELAY_NOTICE_ERROR) from exc
                if updated_ledger is not None:
                    _ledger_by_seller[sid] = _normalize_ledger(updated_ledger)
                if not live and holder["state"] == "claimed":
                    _cache_payment(_test_claimed_payments, oid, holder["rec"])
                return dict(holder["rec"]), str(holder["state"])

            prior_term, t_err = _state_get_or_error(_TERMINATED_PREFIX + oid)
            if t_err and need:
                raise BillingCommitError(DELAY_NOTICE_ERROR)
            if not prior_term:
                prior_term = _terminated_payments.get(oid)

            prior_confirmed, p_err = _state_get_or_error(_CONFIRMED_PREFIX + oid)
            if p_err and need:
                raise BillingCommitError(DELAY_NOTICE_ERROR)

            prior_test_claim, tc_err = _state_get_or_error(_TEST_CLAIMED_PREFIX + oid)
            if tc_err and need:
                raise BillingCommitError(DELAY_NOTICE_ERROR)
            if not prior_test_claim and not need:
                prior_test_claim = _test_claimed_payments.get(oid)

            if _check_prior_dicts(prior_term, prior_confirmed, prior_test_claim):
                return dict(holder["rec"]), str(holder["state"])
            pending_rec, pend_err = _state_get_or_error(_PENDING_PREFIX + oid)
            if pend_err and need:
                raise BillingCommitError(DELAY_NOTICE_ERROR)
            if not pending_rec and not need:
                pending_rec = _pending_payments.get(oid)
            if isinstance(pending_rec, dict) and pending_rec:
                if pending_rec.get("deleted") is True:
                    return dict(intent), "mismatch"
                if pending_rec.get("seller_id") and pending_rec.get("seller_id") != sid:
                    return dict(pending_rec), "mismatch"
                if "live" in pending_rec and bool(pending_rec.get("live")) != bool(live):
                    return dict(pending_rec), "env_mismatch"

            _update_ledger(sid, _claim, required=need)

            if holder["state"] == "claimed":
                post_term, pt_err = _state_get_or_error(_TERMINATED_PREFIX + oid)
                if pt_err and need:
                    clear_confirming_payment(seller_id=sid, order_id=oid)
                    raise BillingCommitError(DELAY_NOTICE_ERROR)
                if not post_term:
                    post_term = _terminated_payments.get(oid)
                if isinstance(post_term, dict) and post_term and not post_term.get("deleted"):
                    clear_confirming_payment(seller_id=sid, order_id=oid)
                    if post_term.get("seller_id") and post_term.get("seller_id") != sid:
                        return dict(post_term), "mismatch"
                    return dict(post_term), "terminated"
                if not live:
                    _state_set_checked(_TEST_CLAIMED_PREFIX + oid, dict(holder["rec"]), required=need)
                    _cache_payment(_test_claimed_payments, oid, holder["rec"])
            return dict(holder["rec"]), str(holder["state"])


def finish_test_confirm_payment(
    *,
    seller_id: Optional[str],
    order_id: str,
    completed: bool = True,
    amount: int = 0,
    payment_key: str = "",
    plan: str = "",
) -> None:
    """테스트 키 결제의 최종 결과(완료/샌드박스 거절)를 기록한다.

    이미 종결(취소·만료)된 주문이면 **완료로 덮지 않는다** — 종결 기록을 지우고 `done=True`로 되살리면
    같은 주문이 '승인됨'으로 보인다. 완료 기록 요청이면 `BillingTerminatedError`를 올린다.
    """
    sid = str(seller_id or "")
    oid = str(order_id or "")
    now_iso = datetime.now(timezone.utc).isoformat()
    if not oid:
        return
    if _persistence_unavailable_in_prod():
        raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.")
    need = bool(_test_persistence_required() or toss_mode() == (True, True))
    term_hit = {"hit": False}

    def _finish(cur_v: dict) -> dict:
        if isinstance(cur_v, dict) and not cur_v.get("deleted") and cur_v.get("live") is True:
            raise ValueError("live payment cannot finish as test payment")
        if isinstance(cur_v, dict) and cur_v.get("terminated") is True:
            term_hit["hit"] = True
            return dict(cur_v)
        if isinstance(cur_v, dict) and cur_v and not cur_v.get("deleted"):
            base = dict(cur_v)
        else:
            base = dict(_test_claimed_payments.get(oid) or {})
        base["seller_id"] = str(base.get("seller_id") or sid)
        base["order_id"] = oid
        if not int(base.get("amount") or 0) and int(amount or 0):
            base["amount"] = int(amount)
        if not base.get("payment_key") and payment_key:
            base["payment_key"] = str(payment_key)
        if not base.get("plan") and plan in PLANS:
            base["plan"] = plan
        base["deleted"] = False
        base["live"] = False
        if completed:
            base["done"] = True
            base["completed_at"] = base.get("completed_at") or now_iso
        else:
            base["done"] = False
            base["sandbox_rejected"] = True
            base["rejected_at"] = now_iso
        return base

    updated: Optional[dict] = None
    updated_ledger: Optional[dict] = None
    with _seller_lock(sid):
        st = _pg_state()
        if _real_pg_enabled() and st is not None and hasattr(st, "state_update_in_tx"):
            try:
                from src.db import pg
                with pg.tx() as cur:
                    locked = _lock_pg_billing_keys(
                        cur,
                        sid=sid,
                        oid=oid,
                        need_terminated=True,
                        need_confirmed=True,
                        need_pending=True,
                        need_test_claimed=True,
                    )
                    cval = locked["confirmed"]
                    pval = locked["pending"]
                    tcval = locked["test_claimed"]
                    led_conf = (_normalize_ledger(locked["ledger"]).get("confirming") or {}).get(oid) if sid else None
                    if (
                        (isinstance(cval, dict) and cval and not cval.get("deleted") and cval.get("live") is not False)
                        or (isinstance(pval, dict) and pval and not pval.get("deleted") and pval.get("live") is True)
                        or (isinstance(tcval, dict) and tcval and not tcval.get("deleted") and tcval.get("live") is True)
                        or (isinstance(led_conf, dict) and led_conf.get("live") is True)
                    ):
                        raise ValueError("live payment cannot finish as test payment")
                    term = locked["terminated"]
                    led_term = (_normalize_ledger(locked["ledger"]).get("terminated") or {}).get(oid) if sid else None
                    if (isinstance(term, dict) and term and not term.get("deleted")) or led_term or (
                        isinstance(locked["test_claimed"], dict) and locked["test_claimed"].get("terminated") is True
                    ):
                        term_hit["hit"] = True
                    else:
                        updated = st.state_update_in_tx(cur, _TEST_CLAIMED_PREFIX + oid, _finish)
                        if not term_hit["hit"]:
                            st.state_update_in_tx(cur, _PENDING_PREFIX + oid, lambda _v: {"deleted": True})
                            if sid:
                                updated_ledger = _tx_update_ledger(
                                    cur, st, sid, lambda l: (l["confirming"].pop(oid, None), l)[1]
                                )
            except (BillingCommitError, ValueError):
                raise
            except Exception as exc:
                logger.warning("billing 테스트 결제 결과 저장 실패(%s, %s): %s", sid, oid, exc)
                raise BillingCommitError(DELAY_NOTICE_ERROR) from exc
            if updated_ledger is not None:
                _ledger_by_seller[sid] = _normalize_ledger(updated_ledger)
        else:
            saved_term, t_err = _state_get_or_error(_TERMINATED_PREFIX + oid)
            if t_err and need:
                raise BillingCommitError(DELAY_NOTICE_ERROR)
            prior_term = (
                dict(saved_term)
                if isinstance(saved_term, dict) and saved_term and not saved_term.get("deleted") and saved_term.get("seller_id") == sid
                else (get_terminated_payment(oid, seller_id=sid) if sid else _terminated_payments.get(oid))
            )
            if prior_term:
                term_hit["hit"] = True
            else:
                prev_tc_raw, tc_read_err = _state_get_or_error(_TEST_CLAIMED_PREFIX + oid)
                if tc_read_err and need:
                    raise BillingCommitError(DELAY_NOTICE_ERROR)
                prev_pend_raw, pend_read_err = _state_get_or_error(_PENDING_PREFIX + oid)
                if pend_read_err and need:
                    raise BillingCommitError(DELAY_NOTICE_ERROR)
                prev_conf_raw, conf_read_err = _state_get_or_error(_CONFIRMED_PREFIX + oid)
                if conf_read_err and need:
                    raise BillingCommitError(DELAY_NOTICE_ERROR)
                prev_led_raw = None
                if sid:
                    prev_led_raw, led_read_err = _state_get_or_error(_LEDGER_PREFIX + sid)
                    if led_read_err and need:
                        raise BillingCommitError(DELAY_NOTICE_ERROR)
                led_conf_raw = (_normalize_ledger(prev_led_raw).get("confirming") or {}).get(oid) if isinstance(prev_led_raw, dict) else None
                mem_pend_raw = _pending_payments.get(oid)
                mem_tc_raw = _test_claimed_payments.get(oid)
                if (
                    (isinstance(prev_conf_raw, dict) and prev_conf_raw and not prev_conf_raw.get("deleted") and prev_conf_raw.get("live") is not False)
                    or (isinstance(prev_pend_raw, dict) and prev_pend_raw and not prev_pend_raw.get("deleted") and prev_pend_raw.get("live") is True)
                    or (isinstance(prev_tc_raw, dict) and prev_tc_raw and not prev_tc_raw.get("deleted") and prev_tc_raw.get("live") is True)
                    or (isinstance(mem_pend_raw, dict) and mem_pend_raw and not mem_pend_raw.get("deleted") and mem_pend_raw.get("live") is True)
                    or (isinstance(mem_tc_raw, dict) and mem_tc_raw and not mem_tc_raw.get("deleted") and mem_tc_raw.get("live") is True)
                    or (isinstance(led_conf_raw, dict) and led_conf_raw.get("live") is True)
                ):
                    raise ValueError("live payment cannot finish as test payment")
                prev_mem_tc = copy.deepcopy(_test_claimed_payments.get(oid))
                prev_mem_pend = copy.deepcopy(_pending_payments.get(oid))
                prev_mem_led = copy.deepcopy(_ledger_by_seller.get(sid)) if sid else None
                try:
                    saved, ok = _state_update_checked(_TEST_CLAIMED_PREFIX + oid, _finish, required=need)
                    updated = saved if (ok and saved) else _finish(_test_claimed_payments.get(oid) or {})
                    if not term_hit["hit"]:
                        _state_set_checked(_PENDING_PREFIX + oid, {"deleted": True}, required=need)
                        if sid:
                            _update_ledger(sid, lambda l: (l["confirming"].pop(oid, None), l)[1], required=need)
                except BillingCommitError:
                    _state_set_checked(
                        _TEST_CLAIMED_PREFIX + oid,
                        copy.deepcopy(prev_tc_raw) if prev_tc_raw else {"deleted": True},
                        required=False,
                    )
                    if prev_mem_tc is not None:
                        _test_claimed_payments[oid] = prev_mem_tc
                    else:
                        _cache_payment(_test_claimed_payments, oid)
                    if prev_pend_raw is not None:
                        _state_set_checked(_PENDING_PREFIX + oid, copy.deepcopy(prev_pend_raw), required=False)
                    if prev_mem_pend is not None:
                        _pending_payments[oid] = prev_mem_pend
                    elif isinstance(prev_pend_raw, dict) and prev_pend_raw and not prev_pend_raw.get("deleted"):
                        _pending_payments[oid] = copy.deepcopy(prev_pend_raw)
                    if sid and prev_led_raw is not None:
                        _state_set_checked(_LEDGER_PREFIX + sid, copy.deepcopy(prev_led_raw), required=False)
                    if sid:
                        if prev_mem_led is not None:
                            _ledger_by_seller[sid] = prev_mem_led
                        else:
                            _ledger_by_seller.pop(sid, None)
                    raise
        if term_hit["hit"]:
            _cache_payment(_test_claimed_payments, oid)
            if sid:
                clear_confirming_payment(seller_id=sid, order_id=oid)
        else:
            if isinstance(updated, dict) and updated:
                _test_claimed_payments[oid] = dict(updated)
            _cache_payment(_pending_payments, oid)
    if term_hit["hit"]:
        raise BillingTerminatedError("결제 상태를 완료로 확인하지 못했어요.")


def get_terminated_payment(order_id: str, *, seller_id: Optional[str]) -> Optional[dict]:
    sid = str(seller_id or "")
    oid = str(order_id or "")
    if not sid or not oid:
        return None
    saved_term, t_err = _state_get_or_error(_TERMINATED_PREFIX + oid)
    if isinstance(saved_term, dict) and saved_term and not saved_term.get("deleted"):
        if saved_term.get("seller_id") == sid:
            return dict(saved_term)
        return None
    if t_err and _plan_change_persistence_required():
        raise BillingCommitError(DELAY_NOTICE_ERROR)
    ledger, had_err = _read_ledger(sid, strict_on_error=True)
    if had_err and ledger is None and _plan_change_persistence_required():
        raise BillingCommitError(DELAY_NOTICE_ERROR)
    entry = (ledger or {}).get("terminated", {}).get(oid) if isinstance(ledger, dict) else None
    if isinstance(entry, dict) and entry:
        return dict(entry)
    mem_term = _terminated_payments.get(oid)
    if isinstance(mem_term, dict) and mem_term and mem_term.get("seller_id") == sid:
        return dict(mem_term)
    return None


def _require_payment_owner(sid, *records):
    for record in records:
        if isinstance(record, dict) and record and not record.get("deleted"):
            if not sid or record.get("seller_id") != sid:
                raise BillingCommitError(DELAY_NOTICE_ERROR)


def _scoped_receipt(record, seller_id):
    if seller_id is not None and (not seller_id or record.get("seller_id") != str(seller_id)):
        return None
    return dict(record)


def mark_payment_terminated(*, seller_id: Optional[str], order_id: str, status: str = "CANCELED") -> None:
    """명시적 취소·중단·만료 결제를 원장과 종결 키에 원자적으로 기록하고 미반영 영수증·pending을 함께 닫는다."""
    sid = str(seller_id or "")
    oid = str(order_id or "")
    if not sid or not oid:
        return
    if _persistence_unavailable_in_prod():
        raise BillingTerminationPersistError("결제 상태를 저장하지 못했어요. 잠시 후 다시 시도해주세요.")
    need = bool(_payment_persistence_required() or _test_persistence_required())
    persist_err_msg = "결제 상태를 저장하지 못했어요. 잠시 후 다시 시도해주세요."

    now_iso = datetime.now(timezone.utc).isoformat()
    term_payload = {
        "seller_id": sid,
        "order_id": oid,
        "status": str(status or "CANCELED").upper(),
        "terminated_at": now_iso,
    }
    revoked_payload = {"deleted": True, "terminated": True, "seller_id": sid, "order_id": oid}
    holder: dict = {"terminated": False, "already_applied": False, "already_terminated": False, "is_test_order": False}

    def _terminate(ledger: dict) -> dict:
        existing_term = ledger["terminated"].get(oid)
        if isinstance(existing_term, dict) and existing_term:
            # 이미 종결된 주문은 최초 status·terminated_at을 유지한다(재종결로 시각·사유가 덮이지 않게).
            holder["already_terminated"] = True
            return ledger
        existing_rec = ledger["receipts"].get(oid)
        if isinstance(existing_rec, dict) and existing_rec.get("applied") is True:
            holder["already_applied"] = True
            return ledger
        conf_intent = ledger["confirming"].get(oid)
        if isinstance(conf_intent, dict) and conf_intent.get("live") is False:
            holder["is_test_order"] = True
        ledger["receipts"].pop(oid, None)
        ledger["confirming"].pop(oid, None)
        ledger["unapplied"] = [x for x in ledger["unapplied"] if x != oid]
        ledger["terminated"][oid] = dict(term_payload)
        holder["terminated"] = True
        return ledger

    with _seller_lock(sid):
        try:
            with _with_pg_seller_lock(sid):
                st = _pg_state()
                if _real_pg_enabled() and st is not None and hasattr(st, "state_update_in_tx"):
                    updated_ledger = None
                    try:
                        from src.db import pg
                        held_cur = (_HELD_PG_SHEET_CUR.get() or {}).get(sid)
                        tx_ctx = contextlib.nullcontext(held_cur) if held_cur is not None else pg.tx()
                        with tx_ctx as cur:
                            locked = _lock_pg_billing_keys(
                                cur,
                                sid=sid,
                                oid=oid,
                                need_terminated=True,
                                need_confirmed=True,
                                need_pending=True,
                                need_test_claimed=True,
                            )
                            _require_payment_owner(
                                sid, locked["confirmed"], locked["pending"], locked["test_claimed"], locked["terminated"],
                            )
                            tval = locked["terminated"]
                            led_tval = (_normalize_ledger(locked["ledger"]).get("terminated") or {}).get(oid)
                            if (isinstance(tval, dict) and tval and not tval.get("deleted")) or (
                                isinstance(led_tval, dict) and led_tval
                            ):
                                return
                            cval = locked["confirmed"]
                            if cval and not cval.get("deleted") and cval.get("applied") is True:
                                return
                            tcval = locked["test_claimed"]
                            if isinstance(tcval, dict) and not tcval.get("deleted") and tcval.get("done") is True:
                                return
                            pval = locked["pending"]
                            if (
                                (isinstance(tcval, dict) and tcval and tcval.get("live") is False)
                                or (isinstance(pval, dict) and pval and pval.get("live") is False)
                                or not _live_toss_configured()
                            ):
                                holder["is_test_order"] = True
                            updated_ledger = _tx_update_ledger(cur, st, sid, _terminate)
                            if holder["already_applied"]:
                                return
                            if holder["terminated"]:
                                st.state_update_in_tx(cur, _TERMINATED_PREFIX + oid, lambda _v: dict(term_payload))
                                if cval and not cval.get("deleted"):
                                    st.state_update_in_tx(
                                        cur,
                                        _CONFIRMED_PREFIX + oid,
                                        lambda cur_v: cur_v if (isinstance(cur_v, dict) and cur_v.get("applied") is True) else dict(revoked_payload),
                                    )
                                st.state_update_in_tx(cur, _PENDING_PREFIX + oid, lambda _v: {"deleted": True})
                                st.state_update_in_tx(
                                    cur,
                                    _TEST_CLAIMED_PREFIX + oid,
                                    lambda cur_v: cur_v if (isinstance(cur_v, dict) and not cur_v.get("deleted") and cur_v.get("done") is True) else {"deleted": True, "terminated": True},
                                )
                    except BillingTerminationPersistError:
                        raise
                    except Exception as exc:
                        logger.warning("billing 종결 원자 커밋 실패(%s, %s): %s", sid, oid, exc)
                        raise BillingTerminationPersistError(persist_err_msg) from exc
                    if updated_ledger is not None:
                        _ledger_by_seller[sid] = _normalize_ledger(updated_ledger)
                    if holder["terminated"]:
                        _cache_payment(_terminated_payments, oid, term_payload)
                        _cache_payment(_confirmed_payments, oid)
                        _cache_payment(_pending_payments, oid)
                        _cache_payment(_test_claimed_payments, oid)
                        if _SHEET_ID and not holder["is_test_order"]:
                            try:
                                _restore_sheet_to_ledger(sid)
                            except Exception as exc:
                                logger.warning("종결 후 Sheets 즉시 원복 보류(%s): %s", sid, exc)
                    return

                prior_term, pt_err = _state_get_or_error(_TERMINATED_PREFIX + oid)
                if pt_err and need:
                    raise BillingTerminationPersistError(persist_err_msg)
                if isinstance(prior_term, dict) and prior_term and not prior_term.get("deleted"):
                    return
                prior_confirmed, p_err = _state_get_or_error(_CONFIRMED_PREFIX + oid)
                if p_err and need:
                    raise BillingTerminationPersistError(persist_err_msg)
                if isinstance(prior_confirmed, dict) and prior_confirmed and not prior_confirmed.get("deleted") and prior_confirmed.get("applied") is True:
                    return
                prior_tc, tc_err = _state_get_or_error(_TEST_CLAIMED_PREFIX + oid)
                if tc_err and need:
                    raise BillingTerminationPersistError(persist_err_msg)
                if not prior_tc:
                    prior_tc = _test_claimed_payments.get(oid)
                if isinstance(prior_tc, dict) and not prior_tc.get("deleted") and prior_tc.get("done") is True:
                    return
                prior_pend, _pend_err = _state_get_or_error(_PENDING_PREFIX + oid)
                if _pend_err and need:
                    raise BillingTerminationPersistError(persist_err_msg)
                _require_payment_owner(sid, prior_confirmed or _confirmed_payments.get(oid),
                                       prior_pend or _pending_payments.get(oid), prior_tc)
                if (
                    (isinstance(prior_tc, dict) and prior_tc and prior_tc.get("live") is False)
                    or (isinstance(prior_pend, dict) and prior_pend and prior_pend.get("live") is False)
                    or not _live_toss_configured()
                ):
                    holder["is_test_order"] = True
                _update_ledger(sid, _terminate, required=need)
                if holder["already_applied"] or holder["already_terminated"]:
                    return
                if holder["terminated"]:
                    _state_set_checked(_TERMINATED_PREFIX + oid, term_payload, required=need)
                    if isinstance(prior_confirmed, dict) and prior_confirmed and not prior_confirmed.get("deleted"):
                        applied_conflict = {"hit": False}

                        def _revoke_unapplied(cur_v: dict) -> dict:
                            if isinstance(cur_v, dict) and not cur_v.get("deleted") and cur_v.get("applied") is True:
                                applied_conflict["hit"] = True
                                return cur_v
                            return dict(revoked_payload)

                        _state_update_checked(_CONFIRMED_PREFIX + oid, _revoke_unapplied, required=need)
                        if applied_conflict["hit"]:
                            raise BillingTerminationPersistError(persist_err_msg)
                    _state_set_checked(_PENDING_PREFIX + oid, {"deleted": True}, required=need)
                    tc_done_conflict = {"hit": False}

                    def _mark_tc_term(cur_v: dict) -> dict:
                        if isinstance(cur_v, dict) and not cur_v.get("deleted") and cur_v.get("done") is True:
                            tc_done_conflict["hit"] = True
                            return cur_v
                        return {"deleted": True, "terminated": True}

                    _state_update_checked(_TEST_CLAIMED_PREFIX + oid, _mark_tc_term, required=need)
                    _cache_payment(_terminated_payments, oid, term_payload)
                    _cache_payment(_confirmed_payments, oid)
                    _cache_payment(_pending_payments, oid)
                    if not tc_done_conflict["hit"]:
                        _cache_payment(_test_claimed_payments, oid)
                    if _SHEET_ID and not holder["is_test_order"]:
                        try:
                            _restore_sheet_to_ledger(sid)
                        except Exception as exc:
                            logger.warning("종결 후 Sheets 즉시 원복 보류(%s): %s", sid, exc)
        except BillingTerminationPersistError:
            raise
        except BillingCommitError as exc:
            raise BillingTerminationPersistError(persist_err_msg) from exc


def latest_ledger_outcome(seller_id: Optional[str]) -> str:
    """최근 결제 결과 유형(`applied` | `terminated` | ``) — 일반 지연 안내 해소에 사용."""
    sid = str(seller_id or "")
    if not sid:
        return ""
    ledger, had_err = _read_ledger(sid, strict_on_error=True)
    if had_err or not ledger:
        return ""
    latest_applied = ""
    for rec in (ledger.get("receipts") or {}).values():
        if isinstance(rec, dict) and rec.get("applied") and rec.get("live") is not False:
            ts = str(rec.get("applied_at") or rec.get("confirmed_at") or "")
            if ts > latest_applied:
                latest_applied = ts
    latest_term = ""
    for rec in (ledger.get("terminated") or {}).values():
        if isinstance(rec, dict):
            ts = str(rec.get("terminated_at") or "")
            if ts > latest_term:
                latest_term = ts
    if latest_term and latest_term >= latest_applied:
        return "terminated"
    if latest_applied:
        return "applied"
    return ""


def begin_confirm_payment(
    *, seller_id: Optional[str], plan: str, order_id: str, amount: int, payment_key: str
) -> dict:
    """Toss /confirm 호출 직전 영속 복구 의도를 기록해 승인 직후 장애에도 재조회 복구할 수 있게 한다."""
    rec, _state = claim_confirm_payment(
        seller_id=seller_id,
        plan=plan,
        order_id=order_id,
        amount=amount,
        payment_key=payment_key,
        live=_live_toss_configured(),
    )
    return rec


def get_confirming_payment(order_id: str, *, seller_id: Optional[str]) -> Optional[dict]:
    sid = str(seller_id or "")
    oid = str(order_id or "")
    if not sid or not oid:
        return None
    ledger, had_err = _read_ledger(sid, strict_on_error=True)
    if had_err and ledger is None and _plan_change_persistence_required():
        raise BillingCommitError(DELAY_NOTICE_ERROR)
    entry = (ledger or {}).get("confirming", {}).get(oid) if isinstance(ledger, dict) else None
    return dict(entry) if isinstance(entry, dict) else None


def clear_confirming_payment(*, seller_id: Optional[str], order_id: str) -> None:
    if _persistence_unavailable_in_prod():
        raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.")
    sid = str(seller_id or "")
    oid = str(order_id or "")
    if not sid or not oid:
        return

    def _clear(ledger: dict) -> dict:
        ledger["confirming"].pop(oid, None)
        return ledger

    _update_ledger(sid, _clear, required=_plan_change_persistence_required())


def _is_expired(created_at: str, ttl_sec: int = PENDING_TTL_SEC) -> bool:
    if not created_at:
        return False
    try:
        dt = datetime.fromisoformat(str(created_at).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt).total_seconds() > ttl_sec
    except (TypeError, ValueError):
        return True


def _update_pending(oid, change):
    """주문을 잠근 뒤에만 변경한다. 거절·반복 요청은 updated_at도 건드리지 않는다."""
    if _persistence_unavailable_in_prod():
        raise BillingCommitError(DELAY_NOTICE_ERROR)

    class Unchanged(Exception):
        pass

    def update(current):
        result = change(current)
        if result == current:
            # Abort the provisional INSERT as well when the order does not exist.
            raise Unchanged(current)
        return result

    try:
        return _pg_state().state_update(_PENDING_PREFIX + oid, update)
    except Unchanged as same:
        return same.args[0]
    except Exception as exc:
        raise BillingCommitError(DELAY_NOTICE_ERROR) from exc


def create_pending_payment(
    *, seller_id: Optional[str], plan: str, order_id: str, amount: int, live: Optional[bool] = None
) -> dict:
    """결제 대기 주문 저장(결제 승인 콜백 검증용 — 실결제는 실제 영속 원장 저장 불가 시 즉시 차단)."""
    sid = str(seller_id or "")
    oid = str(order_id or "")
    if _persistence_unavailable_in_prod():
        raise BillingCommitError("결제 정보를 영속 저장할 수 없어 결제를 시작하지 못했어요.")
    is_live = _live_toss_configured() if live is None else bool(live)
    test_keys = toss_mode() == (True, True)
    if (is_live or test_keys) and not _durable_state_required() and not _is_testing_env():
        # 테스트 결제도 작업자 재시작·여러 작업자에서 완료/대기 상태가 사라지면 안 된다 — 메모리만으로 열지 않는다
        raise BillingCommitError("결제 정보를 영속 저장할 수 없어 결제를 시작하지 못했어요.")
    payload = {
        "seller_id": sid,
        "plan": plan if plan in PLANS else "free",
        "order_id": oid,
        "amount": int(amount or 0),
        "live": bool(is_live),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    if not sid or not oid:
        raise BillingCommitError(DELAY_NOTICE_ERROR)
    # First writer owns the order. A repeat must not restart the payment TTL.
    saved = _update_pending(oid, lambda current: current or payload)
    if (saved.get("deleted") or _is_expired(saved.get("created_at", ""))
            or any(saved.get(k) != payload[k] for k in ("seller_id", "order_id", "plan", "amount", "live"))):
        raise BillingCommitError(DELAY_NOTICE_ERROR)
    _cache_payment(_pending_payments, oid, saved)
    return dict(saved)


def get_pending_payment(order_id: str, *, seller_id: str) -> Optional[dict]:
    try:
        return get_pending_payment_strict(order_id, seller_id=seller_id)
    except BillingCommitError:
        return None


def get_test_claimed_payment(order_id: str, *, seller_id: Optional[str] = None) -> Optional[dict]:
    oid = str(order_id or "")
    if not oid or not seller_id:
        return None
    saved, had_err = _state_get_or_error(_TEST_CLAIMED_PREFIX + oid)
    if had_err and _test_persistence_required():
        raise BillingCommitError("결제 승인 확인을 시작하지 못했어요. 잠시 후 다시 시도해주세요.")
    if isinstance(saved, dict) and saved:
        if saved.get("deleted"):
            _cache_payment(_test_claimed_payments, oid)
            return None
        return _scoped_receipt(saved, seller_id)
    if not _test_persistence_required():
        mem = _test_claimed_payments.get(oid)
        if isinstance(mem, dict) and mem and not mem.get("deleted"):
            return _scoped_receipt(mem, seller_id)
    return None


def get_pending_payment_strict(order_id: str, *, seller_id: str) -> Optional[dict]:
    """승인 전에 저장된 주문을 한 번 읽고 소유자를 확인한 뒤에만 만료를 처리한다."""
    oid = str(order_id or "")
    if not oid or not seller_id:
        return None
    item, had_err = _state_get_or_error(_PENDING_PREFIX + oid)
    if had_err:
        raise BillingCommitError(DELAY_NOTICE_ERROR)
    if not item or item.get("deleted"):
        _cache_payment(_pending_payments, oid)
        return None
    scoped = _scoped_receipt(item, seller_id)
    if scoped is None or scoped.get("order_id") != oid:
        return None
    if _is_expired(scoped.get("created_at", "")):
        _consume_pending(oid, seller_id=seller_id, expected=scoped)
        return None
    return scoped


def _consume_pending(oid: str, *, seller_id: Optional[str], expected=None) -> Optional[dict]:
    removed = None

    def consume(current):
        nonlocal removed
        if not current or current.get("deleted") or current.get("order_id") != oid:
            return current
        if expected is not None and current != expected:
            return current
        removed = _scoped_receipt(current, seller_id)
        return {"deleted": True} if removed is not None else current

    saved = _update_pending(oid, consume)
    if saved.get("deleted"):
        _cache_payment(_pending_payments, oid)
    return removed


def pop_pending_payment(order_id: str, *, seller_id: str) -> Optional[dict]:
    oid = str(order_id or "")
    if not oid or not seller_id:
        return None
    return _consume_pending(oid, seller_id=seller_id)


def _merge_confirmed_receipt(cur: dict, new_rec: dict) -> dict:
    if isinstance(cur, dict) and cur and not cur.get("deleted") and cur.get("applied") is True:
        merged = dict(cur)
        if new_rec.get("superseded") is True:
            merged["superseded"] = True
        return merged
    return dict(new_rec)


def record_confirmed_payment(
    *,
    seller_id: Optional[str],
    plan: str,
    order_id: str,
    amount: int,
    payment_key: str,
    strict: Optional[bool] = None,
    live: Optional[bool] = None,
    reserved_seq: int = 0,
) -> dict:
    """실결제 승인(DONE) 영수증을 원자적 셀러 원장에 기록해 커밋 실패 시 중복 결제 없이 복구한다."""
    sid = str(seller_id or "")
    oid = str(order_id or "")
    plan_norm = plan if plan in PLANS else "free"
    now_iso = datetime.now(timezone.utc).isoformat()
    need = _payment_persistence_required() if strict is None else bool(strict)
    recorded: dict = {}

    if live is False:
        raise ValueError("test payment cannot record live plan receipt")
    if _persistence_unavailable_in_prod():
        raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.")

    def _build_record_fn(prior_confirmed_val):
        def _record(ledger: dict) -> dict:
            existing = ledger["receipts"].get(oid)
            intent = ledger["confirming"].get(oid)
            if not (isinstance(existing, dict) and existing.get("applied") is True) and oid in ledger["terminated"]:
                recorded["terminated"] = True
                return ledger
            if (isinstance(intent, dict) and intent.get("live") is False) or (
                isinstance(existing, dict) and existing.get("live") is False
            ):
                recorded["reject_test"] = True
                return ledger
            if (
                not isinstance(existing, dict)
                and isinstance(prior_confirmed_val, dict)
                and not prior_confirmed_val.get("deleted")
                and prior_confirmed_val.get("seller_id") == sid
                and int(prior_confirmed_val.get("seq") or 0) > 0
                and prior_confirmed_val.get("applied")
            ):
                ledger["confirming"].pop(oid, None)
                ledger["unapplied"] = [x for x in ledger["unapplied"] if x != oid]
                recorded["val"] = dict(prior_confirmed_val)
                recorded["already_done"] = True
                return ledger
            if isinstance(existing, dict) and int(existing.get("seq") or 0) > 0:
                seq = int(existing["seq"])
                applied = bool(existing.get("applied"))
                superseded = bool(existing.get("superseded"))
            elif isinstance(intent, dict) and int(intent.get("seq") or 0) > 0:
                seq = int(intent["seq"])
                applied = False
                superseded = False
            elif (
                isinstance(prior_confirmed_val, dict)
                and not prior_confirmed_val.get("deleted")
                and prior_confirmed_val.get("seller_id") == sid
                and int(prior_confirmed_val.get("seq") or 0) > 0
            ):
                seq = int(prior_confirmed_val["seq"])
                applied = bool(prior_confirmed_val.get("applied"))
                superseded = bool(prior_confirmed_val.get("superseded"))
            elif int(reserved_seq or 0) > 0:
                seq = int(reserved_seq)
                ledger["next_seq"] = max(int(ledger["next_seq"]), seq)
                applied = False
                superseded = False
            else:
                seq = int(ledger["next_seq"]) + 1
                ledger["next_seq"] = seq
                applied = False
                superseded = False
            is_live = True if live is True else (
                bool(intent.get("live")) if isinstance(intent, dict) and "live" in intent else _live_toss_configured()
            )
            if not is_live:
                recorded["reject_test"] = True
                return ledger
            rec = {
                "seller_id": sid,
                "plan": plan_norm,
                "order_id": oid,
                "amount": int(amount or 0),
                "payment_key": str(payment_key or ""),
                "seq": seq,
                "live": True,
                "applied": applied,
                "superseded": superseded,
                "confirmed_at": (existing or {}).get("confirmed_at") or now_iso,
            }
            ledger["receipts"][oid] = dict(rec)
            ledger["confirming"].pop(oid, None)
            if not applied and oid not in ledger["unapplied"]:
                ledger["unapplied"].append(oid)
            recorded["val"] = rec
            return ledger
        return _record

    if oid and sid:
        with _seller_lock(sid):
            with _with_pg_seller_lock(sid):
                st = _pg_state()
                if _real_pg_enabled() and st is not None and hasattr(st, "state_update_in_tx"):
                    updated_ledger = None
                    try:
                        from src.db import pg
                        held_cur = (_HELD_PG_SHEET_CUR.get() or {}).get(sid)
                        tx_ctx = contextlib.nullcontext(held_cur) if held_cur is not None else pg.tx()
                        with tx_ctx as cur:
                            locked = _lock_pg_billing_keys(
                                cur,
                                sid=sid,
                                oid=oid,
                                need_terminated=True,
                                need_confirmed=True,
                                need_pending=True,
                                need_test_claimed=True,
                            )
                            _require_payment_owner(
                                sid, locked["confirmed"], locked["pending"], locked["test_claimed"], locked["terminated"],
                            )
                            prior_term = locked["terminated"]
                            prior_confirmed = locked["confirmed"]
                            pending_rec = locked["pending"]
                            prior_tc = locked["test_claimed"]
                            if prior_tc and not prior_tc.get("deleted"):
                                raise ValueError("test payment cannot record live plan receipt")
                            if pending_rec and pending_rec.get("live") is False:
                                raise ValueError("test payment cannot record live plan receipt")
                            if prior_confirmed and prior_confirmed.get("live") is False:
                                raise ValueError("test payment cannot record live plan receipt")
                            has_prior_applied = bool(
                                prior_confirmed and not prior_confirmed.get("deleted") and prior_confirmed.get("applied") is True
                            )
                            if not has_prior_applied and prior_term and not prior_term.get("deleted"):
                                raise BillingTerminatedError("결제 상태를 완료로 확인하지 못했어요.")
                            updated_ledger = _tx_update_ledger(cur, st, sid, _build_record_fn(prior_confirmed))
                            if recorded.get("terminated"):
                                raise BillingTerminatedError("결제 상태를 완료로 확인하지 못했어요.")
                            if recorded.get("reject_test"):
                                raise ValueError("test payment cannot record live plan receipt")
                            receipt = dict(recorded["val"])
                            if not recorded.get("already_done"):
                                merged = st.state_update_in_tx(
                                    cur,
                                    _CONFIRMED_PREFIX + oid,
                                    lambda cur_v: _merge_confirmed_receipt(cur_v, receipt),
                                )
                                if merged:
                                    receipt = dict(merged)
                    except (BillingCommitError, ValueError):
                        raise
                    except Exception as exc:
                        logger.warning("billing 영수증 원자 기록 실패(%s, %s): %s", sid, oid, exc)
                        raise BillingCommitError(DELAY_NOTICE_ERROR) from exc
                    if updated_ledger is not None:
                        _ledger_by_seller[sid] = _normalize_ledger(updated_ledger)
                    merged = _merge_confirmed_receipt(_confirmed_payments.get(oid) or {}, receipt)
                    _cache_payment(_confirmed_payments, oid, merged)
                    return dict(merged)

                pending_rec, pend_err = _state_get_or_error(_PENDING_PREFIX + oid)
                if pend_err and need:
                    raise BillingCommitError(DELAY_NOTICE_ERROR)
                if not pending_rec:
                    pending_rec = _pending_payments.get(oid)
                if isinstance(pending_rec, dict) and pending_rec.get("live") is False:
                    raise ValueError("test payment cannot record live plan receipt")

                prior_tc, tc_err = _state_get_or_error(_TEST_CLAIMED_PREFIX + oid)
                if tc_err and need:
                    raise BillingCommitError(DELAY_NOTICE_ERROR)
                if (isinstance(prior_tc, dict) and prior_tc and not prior_tc.get("deleted")) or (
                    isinstance(_test_claimed_payments.get(oid), dict) and _test_claimed_payments[oid] and not _test_claimed_payments[oid].get("deleted")
                ):
                    raise ValueError("test payment cannot record live plan receipt")

                prior_confirmed, p_err = _state_get_or_error(_CONFIRMED_PREFIX + oid)
                if p_err and need:
                    raise BillingCommitError(DELAY_NOTICE_ERROR)
                if isinstance(prior_confirmed, dict) and prior_confirmed.get("live") is False:
                    raise ValueError("test payment cannot record live plan receipt")

                prior_term, t_err = _state_get_or_error(_TERMINATED_PREFIX + oid)
                if t_err and need:
                    raise BillingCommitError(DELAY_NOTICE_ERROR)
                _require_payment_owner(sid, prior_confirmed or _confirmed_payments.get(oid),
                                       pending_rec, prior_tc, prior_term)
                has_prior_applied = bool(
                    isinstance(prior_confirmed, dict) and prior_confirmed and not prior_confirmed.get("deleted") and prior_confirmed.get("applied") is True
                )
                if not has_prior_applied and (
                    (isinstance(prior_term, dict) and prior_term and not prior_term.get("deleted"))
                    or (isinstance(_terminated_payments.get(oid), dict) and not _terminated_payments[oid].get("deleted"))
                ):
                    raise BillingTerminatedError("결제 상태를 완료로 확인하지 못했어요.")

                _update_ledger(sid, _build_record_fn(prior_confirmed), required=need)
                if recorded.get("terminated"):
                    raise BillingTerminatedError("결제 상태를 완료로 확인하지 못했어요.")
                if recorded.get("reject_test"):
                    raise ValueError("test payment cannot record live plan receipt")
                receipt = dict(recorded["val"])
                if recorded.get("already_done"):
                    merged = _merge_confirmed_receipt(_confirmed_payments.get(oid) or {}, receipt)
                    _cache_payment(_confirmed_payments, oid, merged)
                    return dict(merged)

                post_term, pt_err = _state_get_or_error(_TERMINATED_PREFIX + oid)
                if pt_err and need:
                    raise BillingCommitError(DELAY_NOTICE_ERROR)
                if not post_term:
                    post_term = _terminated_payments.get(oid)
                if not receipt.get("applied") and isinstance(post_term, dict) and post_term and not post_term.get("deleted"):
                    def _rollback_term(cur_l: dict) -> dict:
                        cur_rec = cur_l["receipts"].get(oid)
                        if isinstance(cur_rec, dict) and not cur_rec.get("applied"):
                            cur_l["receipts"].pop(oid, None)
                            cur_l["unapplied"] = [x for x in cur_l["unapplied"] if x != oid]
                        return cur_l
                    _update_ledger(sid, _rollback_term, required=need)
                    _cache_payment(_confirmed_payments, oid)
                    raise BillingTerminatedError("결제 상태를 완료로 확인하지 못했어요.")
    else:
        if live is None and not _live_toss_configured():
            raise ValueError("test payment cannot record live plan receipt")
        receipt = {
            "seller_id": sid,
            "plan": plan_norm,
            "order_id": oid,
            "amount": int(amount or 0),
            "payment_key": str(payment_key or ""),
            "seq": int(reserved_seq or 0),
            "live": True,
            "applied": False,
            "superseded": False,
            "confirmed_at": now_iso,
        }

    if oid:
        merged_val, ok = _state_update_checked(
            _CONFIRMED_PREFIX + oid,
            lambda cur: _merge_confirmed_receipt(cur, receipt),
            required=need,
        )
        if ok and merged_val:
            receipt = dict(merged_val)
        _confirmed_payments[oid] = _merge_confirmed_receipt(_confirmed_payments.get(oid) or {}, receipt)
        receipt = dict(_confirmed_payments[oid])
    return dict(receipt)


def _restore_sheet_to_ledger(sid: str) -> None:
    if not _SHEET_ID or not sid:
        return
    ledger, l_err = _read_ledger(sid, strict_on_error=True)
    if l_err and _plan_change_persistence_required():
        raise BillingCommitError(DELAY_NOTICE_ERROR)
    target_plan = _authoritative_ledger_plan(ledger)
    if target_plan not in PLANS:
        return
    if not _live_toss_configured():
        return
    target_seq = int((ledger or {}).get("last_applied_seq") or 0)
    cur_sheet = _sheet_get(sid)
    pg_drifted = False
    if _durable_state_required():
        pg_acc, pg_err = _read_pg_account_for_seller(sid)
        if pg_err:
            raise BillingCommitError(DELAY_NOTICE_ERROR)
        if isinstance(pg_acc, dict) and pg_acc and (
            str(pg_acc.get("plan") or "free") != target_plan
            or int(pg_acc.get("last_seq") or 0) > target_seq
        ):
            pg_drifted = True
    if str(cur_sheet.get("plan") or "free") != target_plan or pg_drifted:
        _save(
            sid,
            {"plan": target_plan, "token_balance": int(cur_sheet.get("token_balance", 0) or 0)},
            only_plan=True,
            expected_seq=target_seq,
            is_repair=True,
            authoritative_seq=True,
        )


def get_confirmed_payment(order_id: str, *, seller_id: Optional[str] = None) -> Optional[dict]:
    oid = str(order_id or "")
    if not oid:
        return None
    saved, had_err = _state_get_or_error(_CONFIRMED_PREFIX + oid)
    if isinstance(saved, dict) and saved.get("deleted"):
        _cache_payment(_confirmed_payments, oid)
        return None
    if not (isinstance(saved, dict) and saved and saved.get("applied") is True):
        term_rec, _t_err = _state_get_or_error(_TERMINATED_PREFIX + oid)
        if not term_rec:
            term_rec = _terminated_payments.get(oid)
        if isinstance(term_rec, dict) and term_rec and not term_rec.get("deleted"):
            _cache_payment(_confirmed_payments, oid)
            return None
    sid = str(seller_id or "")
    if isinstance(saved, dict) and saved and not saved.get("deleted"):
        if sid and not saved.get("applied"):
            ledger, _l_err = _read_ledger(sid, strict_on_error=False)
            if ledger:
                rec = (ledger.get("receipts") or {}).get(oid)
                if isinstance(rec, dict) and rec and rec.get("applied") is True and rec.get("seller_id") == saved.get("seller_id"):
                    return _scoped_receipt(rec, seller_id)
        return _scoped_receipt(saved, seller_id)
    if sid:
        ledger, l_err = _read_ledger(sid, strict_on_error=False)
        if ledger:
            if oid in (ledger.get("terminated") or {}):
                _cache_payment(_confirmed_payments, oid)
                return None
            rec = (ledger.get("receipts") or {}).get(oid)
            if isinstance(rec, dict) and rec and not rec.get("deleted"):
                return _scoped_receipt(rec, seller_id)
        had_err = had_err or l_err
    mem = _confirmed_payments.get(oid)
    if mem:
        return _scoped_receipt(mem, seller_id)
    if had_err and _plan_change_persistence_required():
        raise BillingCommitError(DELAY_NOTICE_ERROR)
    return None


def mark_confirmed_applied(order_id: str, *, seller_id: Optional[str] = None, superseded: bool = False) -> Optional[dict]:
    if _persistence_unavailable_in_prod():
        raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.")
    oid = str(order_id or "")
    receipt = get_confirmed_payment(oid, seller_id=seller_id)
    if not receipt:
        if seller_id and get_terminated_payment(oid, seller_id=seller_id):
            sid_chk = str(seller_id)
            if _SHEET_ID:
                with _seller_lock(sid_chk):
                    with _with_pg_seller_lock(sid_chk):
                        _restore_sheet_to_ledger(sid_chk)
            _cache_payment(_confirmed_payments, oid)
            raise BillingTerminatedError("결제 상태를 완료로 확인하지 못했어요.")
        return None
    sid = str(seller_id or receipt.get("seller_id") or "")
    now_iso = datetime.now(timezone.utc).isoformat()
    seq = int(receipt.get("seq") or 0)
    updated_holder: dict = {}
    winner_holder: dict = {}
    prev_state: dict = {}
    superseded_others: list[dict] = []

    if sid:
        def _mark(ledger: dict) -> dict:
            existing_in_ledger = ledger["receipts"].get(oid)
            if oid in ledger["terminated"] and not (isinstance(existing_in_ledger, dict) and existing_in_ledger.get("applied") is True):
                updated_holder["terminated"] = True
                return ledger
            if not isinstance(existing_in_ledger, dict) and not receipt.get("applied"):
                updated_holder["terminated"] = True
                return ledger
            prev_state["last_applied_seq"] = int(ledger["last_applied_seq"])
            prev_state["last_applied_plan"] = str(ledger.get("last_applied_plan") or "")
            prev_state["had_rec"] = isinstance(existing_in_ledger, dict)
            prev_state["prev_rec"] = dict(existing_in_ledger) if isinstance(existing_in_ledger, dict) else None
            cur_rec = dict(existing_in_ledger or receipt)
            rec_seq = int(cur_rec.get("seq") or seq)
            already_done = bool(cur_rec.get("applied"))
            last_seq = int(ledger["last_applied_seq"])
            last_plan = str(ledger.get("last_applied_plan") or "")
            later_replaced = bool(
                (rec_seq > 0 and rec_seq < last_seq)
                or (last_seq > 0 and last_plan not in ("", str(cur_rec.get("plan") or "")))
            )
            concurrently_superseded = (
                ((not already_done) and rec_seq > 0 and last_seq >= rec_seq)
                or (already_done and later_replaced)
            )
            cur_rec["superseded"] = bool(superseded or cur_rec.get("superseded") or concurrently_superseded)
            cur_rec["applied"] = True
            cur_rec["applied_at"] = cur_rec.get("applied_at") or now_iso
            ledger["receipts"][oid] = dict(cur_rec)
            ledger["confirming"].pop(oid, None)
            if cur_rec["superseded"]:
                winner = str(ledger.get("last_applied_plan") or "")
                if winner in PLANS:
                    winner_holder["plan"] = winner
                    winner_holder["seq"] = int(ledger["last_applied_seq"])
            elif rec_seq > 0 and rec_seq >= int(ledger["last_applied_seq"]):
                ledger["last_applied_seq"] = rec_seq
                rec_plan = str(cur_rec.get("plan") or "")
                if rec_plan in PLANS:
                    ledger["last_applied_plan"] = rec_plan
            cutoff = int(ledger["last_applied_seq"])
            keep: list[str] = []
            for other_oid in list(ledger["unapplied"]):
                if other_oid == oid:
                    continue
                other = ledger["receipts"].get(other_oid)
                other_seq = int(other.get("seq") or 0) if isinstance(other, dict) else 0
                if other_seq > 0 and other_seq <= cutoff and isinstance(other, dict):
                    upd_other = dict(other)
                    upd_other["applied"] = True
                    upd_other["superseded"] = True
                    upd_other["applied_at"] = now_iso
                    ledger["receipts"][other_oid] = upd_other
                    superseded_others.append(upd_other)
                else:
                    keep.append(other_oid)
            ledger["unapplied"] = keep
            updated_holder["val"] = cur_rec
            return ledger

        with _seller_lock(sid):
            with _with_pg_seller_lock(sid):
                need_mark = _plan_change_persistence_required()
                st = _pg_state()
                revoked_hit = {"hit": False}

                def _commit_confirmed(cur_v: dict) -> dict:
                    if isinstance(cur_v, dict) and cur_v.get("deleted") is True and cur_v.get("terminated") is True:
                        revoked_hit["hit"] = True
                        return cur_v
                    return dict(final_rec)

                if _real_pg_enabled() and st is not None and hasattr(st, "state_update_in_tx"):
                    updated_ledger = None
                    try:
                        from src.db import pg
                        held_cur = (_HELD_PG_SHEET_CUR.get() or {}).get(sid)
                        tx_ctx = contextlib.nullcontext(held_cur) if held_cur is not None else pg.tx()
                        with tx_ctx as cur:
                            locked = _lock_pg_billing_keys(
                                cur, sid=sid, oid=oid, need_terminated=True, need_confirmed=True
                            )
                            durable_saved = locked["confirmed"]
                            durable_applied = bool(isinstance(durable_saved, dict) and durable_saved.get("applied") is True)
                            tval = locked["terminated"]
                            if not durable_applied and isinstance(tval, dict) and tval and not tval.get("deleted"):
                                raise BillingTerminatedError("결제 상태를 완료로 확인하지 못했어요.")
                            updated_ledger = _tx_update_ledger(cur, st, sid, _mark)
                            if updated_holder.get("terminated"):
                                raise BillingTerminatedError("결제 상태를 완료로 확인하지 못했어요.")
                            final_rec = dict(updated_holder["val"])
                            st.state_update_in_tx(cur, _CONFIRMED_PREFIX + oid, _commit_confirmed)
                            if revoked_hit["hit"]:
                                raise BillingTerminatedError("결제 상태를 완료로 확인하지 못했어요.")
                            for other_rec in superseded_others:
                                other_oid = str(other_rec.get("order_id") or "")
                                if other_oid:
                                    st.state_update_in_tx(cur, _CONFIRMED_PREFIX + other_oid, lambda _v, r=other_rec: dict(r))
                    except BillingTerminatedError:
                        if _SHEET_ID and held_cur is None:
                            _restore_sheet_to_ledger(sid)
                        _cache_payment(_confirmed_payments, oid)
                        raise
                    except BillingCommitError:
                        raise
                    except Exception as exc:
                        logger.warning("billing 승인 완료 원자 커밋 실패(%s, %s): %s", sid, oid, exc)
                        raise BillingCommitError(DELAY_NOTICE_ERROR) from exc
                    if updated_ledger is not None:
                        _ledger_by_seller[sid] = _normalize_ledger(updated_ledger)
                else:
                    durable_saved, _ = _state_get_or_error(_CONFIRMED_PREFIX + oid)
                    durable_applied = bool(isinstance(durable_saved, dict) and durable_saved.get("applied") is True)
                    if not durable_applied and get_terminated_payment(oid, seller_id=sid):
                        if _SHEET_ID:
                            _restore_sheet_to_ledger(sid)
                        _cache_payment(_confirmed_payments, oid)
                        raise BillingTerminatedError("결제 상태를 완료로 확인하지 못했어요.")
                    prev_led_full, led_read_err = _state_get_or_error(_LEDGER_PREFIX + sid)
                    if led_read_err and need_mark:
                        raise BillingCommitError(DELAY_NOTICE_ERROR)
                    prev_led_norm = _normalize_ledger(prev_led_full) if prev_led_full else _normalize_ledger(_ledger_by_seller.get(sid) or {})
                    _update_ledger(sid, _mark, required=need_mark)
                    if updated_holder.get("terminated"):
                        if _SHEET_ID:
                            _restore_sheet_to_ledger(sid)
                        _cache_payment(_confirmed_payments, oid)
                        raise BillingTerminatedError("결제 상태를 완료로 확인하지 못했어요.")
                    final_rec = dict(updated_holder["val"])
                    try:
                        _state_update_checked(_CONFIRMED_PREFIX + oid, _commit_confirmed, required=need_mark)
                    except BillingCommitError:
                        # 원장 쓰기 후 개별 영수증 쓰기가 실패하면 원장을 조건부 원복해 두 상태를 일치시킨다.
                        sup_oids = {str(r.get("order_id") or "") for r in superseded_others if r.get("order_id")}

                        def _undo_confirm_write(cur_l: dict) -> dict:
                            cur_l["next_seq"] = max(int(cur_l.get("next_seq") or 0), int(prev_led_norm.get("next_seq") or 0))
                            if int(cur_l.get("last_applied_seq") or 0) == int(final_rec.get("seq") or 0):
                                cur_l["last_applied_seq"] = int(prev_state.get("last_applied_seq") or 0)
                                cur_l["last_applied_plan"] = str(prev_state.get("last_applied_plan") or "")
                            if prev_state.get("had_rec") and isinstance(prev_state.get("prev_rec"), dict):
                                cur_l["receipts"][oid] = copy.deepcopy(prev_state["prev_rec"])
                                if not prev_state["prev_rec"].get("applied") and oid not in cur_l["unapplied"]:
                                    cur_l["unapplied"].append(oid)
                            else:
                                cur_l["receipts"].pop(oid, None)
                                cur_l["unapplied"] = [x for x in cur_l["unapplied"] if x != oid]
                            for s_oid in sup_oids:
                                old_s = (prev_led_norm.get("receipts") or {}).get(s_oid)
                                if isinstance(old_s, dict) and s_oid not in (cur_l.get("terminated") or {}):
                                    cur_l["receipts"][s_oid] = copy.deepcopy(old_s)
                                    if not old_s.get("applied") and s_oid not in cur_l["unapplied"]:
                                        cur_l["unapplied"].append(s_oid)
                            return cur_l

                        _update_ledger(sid, _undo_confirm_write, required=False)
                        _ledger_by_seller.pop(sid, None)
                        _cache_payment(_confirmed_payments, oid)
                        raise
                    if revoked_hit["hit"] or (not durable_applied and not receipt.get("applied") and get_terminated_payment(oid, seller_id=sid)):
                        def _undo_mark(cur_l: dict) -> dict:
                            cur_l["receipts"].pop(oid, None)
                            cur_l["unapplied"] = [x for x in cur_l["unapplied"] if x != oid]
                            if (
                                int(cur_l.get("last_applied_seq") or 0) == int(final_rec.get("seq") or 0)
                                and str(cur_l.get("last_applied_plan") or "") == str(final_rec.get("plan") or "")
                            ):
                                cur_l["last_applied_seq"] = int(prev_state.get("last_applied_seq") or 0)
                                cur_l["last_applied_plan"] = str(prev_state.get("last_applied_plan") or "")
                            return cur_l

                        _update_ledger(sid, _undo_mark, required=False)
                        if _SHEET_ID:
                            _restore_sheet_to_ledger(sid)
                        _cache_payment(_confirmed_payments, oid)
                        raise BillingTerminatedError("결제 상태를 완료로 확인하지 못했어요.")
                    for other_rec in superseded_others:
                        other_oid = str(other_rec.get("order_id") or "")
                        if other_oid:
                            _cache_payment(_confirmed_payments, other_oid, other_rec)
                            _state_set_checked(_CONFIRMED_PREFIX + other_oid, other_rec, required=False)

                winner_plan = winner_holder.get("plan")
                winner_seq = int(winner_holder.get("seq") or 0)
                if _SHEET_ID and sid:
                    tok = _APPLYING_RECEIPT_SEQ.set(None)
                    try:
                        reconciled = _reconcile_sheet_with_ledger(sid)
                        if reconciled in PLANS and final_rec.get("superseded"):
                            winner_holder["plan"] = reconciled
                    finally:
                        _APPLYING_RECEIPT_SEQ.reset(tok)
                elif winner_plan and sid:
                    tok = _APPLYING_RECEIPT_SEQ.set(None)
                    try:
                        _save(
                            sid,
                            {"plan": winner_plan, "token_balance": 0},
                            only_plan=True,
                            expected_seq=(winner_seq if winner_seq > 0 else None),
                            is_repair=True,
                        )
                    finally:
                        _APPLYING_RECEIPT_SEQ.reset(tok)
    else:
        final_rec = dict(receipt)
        final_rec["applied"] = True
        final_rec["superseded"] = bool(superseded or final_rec.get("superseded"))
        final_rec["applied_at"] = final_rec.get("applied_at") or now_iso
        _state_set_checked(_CONFIRMED_PREFIX + oid, final_rec, required=_durable_state_required())

    _cache_payment(_confirmed_payments, oid, final_rec)
    for other_rec in superseded_others:
        other_oid = str(other_rec.get("order_id") or "")
        if other_oid:
            # 영속 저장은 위 PG 트랜잭션 또는 비-PG 분기에서 이미 마쳤다(별도 연결 재쓰기 금지 — 자기 잠금 대기 방지).
            _cache_payment(_confirmed_payments, other_oid, other_rec)
    return dict(final_rec)


def apply_confirmed_payment(order_id: str, *, seller_id: Optional[str] = None) -> dict:
    """원자적 seq 순서로 영수증을 반영한다 — 더 최근 플랜 변경이 있으면 구 영수증으로 다운그레이드하지 않는다."""
    if _persistence_unavailable_in_prod():
        raise BillingCommitError("결제 정보를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.")
    oid = str(order_id or "")
    receipt = get_confirmed_payment(oid, seller_id=seller_id)
    if not receipt:
        raise BillingCommitError(DELAY_NOTICE_ERROR)
    sid = str(seller_id or receipt.get("seller_id") or "")
    if not sid or receipt.get("seller_id") != sid:
        raise BillingCommitError(DELAY_NOTICE_ERROR)
    if receipt.get("live") is False:
        return {"applied": False, "superseded": True, "plan": get_account(sid).get("plan", "free")}
    if not _live_toss_configured():
        raise BillingCommitError(DELAY_NOTICE_ERROR)
    if get_terminated_payment(oid, seller_id=sid):
        raise BillingTerminatedError("결제 상태를 완료로 확인하지 못했어요.")
    plan = str(receipt.get("plan") or "free")
    with _seller_lock(sid):
        if not _SHEET_ID and set_plan is _DEFAULT_SET_PLAN:
            outcome = _apply_plan_and_ledger_atomic(
                sid, target_plan=plan, oid=oid, manual=False, fallback_receipt=receipt
            )
            pop_pending_payment(oid, seller_id=sid)
            return {
                "applied": True,
                "superseded": bool(outcome.get("superseded")),
                "plan": str(outcome.get("plan") or plan),
            }

        res_out: Optional[dict] = None
        tx_meta: dict = {
            "mutated": False,
            "had_row": True,
            "prev_plan": "free",
            "prev_bal": 0,
        }
        try:
            with _with_pg_seller_lock(sid):
                if not _live_toss_configured():
                    raise BillingCommitError(DELAY_NOTICE_ERROR)
                if get_terminated_payment(oid, seller_id=sid):
                    raise BillingTerminatedError("결제 상태를 완료로 확인하지 못했어요.")
                fresh_receipt = get_confirmed_payment(oid, seller_id=sid)
                if not fresh_receipt or fresh_receipt.get("seller_id") != sid:
                    if get_terminated_payment(oid, seller_id=sid):
                        raise BillingTerminatedError("결제 상태를 완료로 확인하지 못했어요.")
                    raise BillingCommitError(DELAY_NOTICE_ERROR)
                receipt = fresh_receipt
                ledger, had_err = _read_ledger(sid, strict_on_error=True)
                if had_err and ledger is None and _plan_change_persistence_required():
                    raise BillingCommitError(DELAY_NOTICE_ERROR)
                if isinstance(ledger, dict) and oid in (ledger.get("terminated") or {}):
                    raise BillingTerminatedError("결제 상태를 완료로 확인하지 못했어요.")
                seq = int(receipt.get("seq") or 0)
                ledger_rec = (ledger or {}).get("receipts", {}).get(oid) if isinstance(ledger, dict) else None
                if isinstance(ledger_rec, dict):
                    seq = max(seq, int(ledger_rec.get("seq") or 0))
                last_seq = int((ledger or {}).get("last_applied_seq") or 0)
                last_plan = str((ledger or {}).get("last_applied_plan") or "")
                already_applied = bool(receipt.get("applied") or (isinstance(ledger_rec, dict) and ledger_rec.get("applied")))
                later_replaced = bool(
                    (seq > 0 and seq < last_seq)
                    or (last_seq > 0 and last_plan not in ("", plan))
                )
                is_superseded = bool(
                    receipt.get("superseded")
                    or (isinstance(ledger_rec, dict) and ledger_rec.get("superseded"))
                    or (not already_applied and seq > 0 and seq <= last_seq)
                    or (already_applied and later_replaced)
                )
                if already_applied or is_superseded:
                    if ledger_rec is not None:
                        mark_confirmed_applied(oid, seller_id=sid, superseded=is_superseded)
                    res_out = {"applied": True, "superseded": is_superseded, "plan": get_account(sid).get("plan", "free")}
                else:
                    if _SHEET_ID:
                        try:
                            existing_sheet = _sheet_account(_get_worksheet(), sid)
                        except Exception as exc:
                            logger.warning("billing 엄격 조회 실패(Sheets): %s", exc)
                            raise BillingCommitError("결제 정보를 불러오지 못했어요. 잠시 후 다시 시도해 주세요.") from exc
                        tx_meta["had_row"] = existing_sheet is not None
                        prev_acc = dict(existing_sheet) if existing_sheet is not None else {"plan": "free", "token_balance": 0}
                    else:
                        prev_acc = _get_account_strict(sid)
                    prev_plan = str(prev_acc.get("plan") or "free")
                    prev_bal = int(prev_acc.get("token_balance") or 0)
                    tx_meta["prev_plan"] = prev_plan
                    tx_meta["prev_bal"] = prev_bal
                    if _SHEET_ID:
                        ledger = _ensure_sheet_baseline_plan(sid, ledger)

                    tx_meta["mutated"] = True
                    tok = _APPLYING_RECEIPT_SEQ.set(seq)
                    try:
                        acc = set_plan(sid, plan)
                    finally:
                        _APPLYING_RECEIPT_SEQ.reset(tok)
                    if _plan_change_persistence_required() and not acc.get("durable"):
                        raise BillingCommitError(DELAY_NOTICE_ERROR)
                    final_rec = mark_confirmed_applied(oid, seller_id=sid, superseded=False) or {}
                    was_superseded = bool(final_rec.get("superseded"))
                    res_out = {
                        "applied": True,
                        "superseded": was_superseded,
                        "plan": (get_account(sid).get("plan", "free") if was_superseded else plan),
                    }
        except (BillingTerminatedError, BillingCommitError):
            if tx_meta["mutated"] and not (_SHEET_ID and _real_pg_enabled()):
                # held_cur 롤백이 끝난 뒤 별도 잠금에서 커밋된 원장/이전 시트 기준으로 복구한다.
                if _SHEET_ID:
                    _compensate_sheet_after_pg_rollback(
                        sid,
                        had_row_before=bool(tx_meta["had_row"]),
                        prev_plan=str(tx_meta["prev_plan"]),
                        prev_bal=int(tx_meta["prev_bal"]),
                    )
                else:
                    try:
                        _save(
                            sid,
                            {"plan": str(tx_meta["prev_plan"]), "token_balance": int(tx_meta["prev_bal"])},
                            only_plan=True,
                        )
                        _in_memory[sid] = _normalize_account(str(tx_meta["prev_plan"]), int(tx_meta["prev_bal"]))
                    except Exception:
                        pass
                try:
                    from .usage_meter import forget_plan
                    forget_plan(sid)
                except Exception:
                    pass
            raise
        # pending 삭제는 외부 PG 트랜잭션 커밋 뒤 실행한다(별도 연결 자기 잠금 대기 방지).
        pop_pending_payment(oid, seller_id=sid)
        return res_out


def _reconcile_confirming(sid: str, ledger: dict) -> dict:
    confirming = dict(ledger.get("confirming") or {})
    if not confirming:
        return ledger
    receipts = ledger.get("receipts") or {}
    pay_ready, pay_test_mode = toss_mode()
    changed = False
    from src.payments.toss import lookup_payment
    for oid, info in confirming.items():
        if oid in receipts or not isinstance(info, dict):
            clear_confirming_payment(seller_id=sid, order_id=oid)
            changed = True
            continue
        if info.get("live") is False:
            # 테스트 예약은 완료·거절·종결 또는 TTL 만료 때만 정리한다(진행 중 페이지 조회로 지우지 않음).
            if oid in (ledger.get("terminated") or {}):
                clear_confirming_payment(seller_id=sid, order_id=oid)
                changed = True
                continue
            tc = get_test_claimed_payment(oid, seller_id=sid)
            if isinstance(tc, dict) and (
                tc.get("done") is True or tc.get("sandbox_rejected") is True or tc.get("terminated") is True
            ):
                clear_confirming_payment(seller_id=sid, order_id=oid)
                changed = True
                continue
            if _is_expired(str(info.get("started_at") or ""), ttl_sec=PENDING_TTL_SEC):
                mark_payment_terminated(seller_id=sid, order_id=oid, status="EXPIRED")
                changed = True
            continue
        if not pay_ready or pay_test_mode:
            logger.warning("실결제 복구 대기 유지(키 미설정/테스트 모드, seller=%s, order=%s)", sid, oid)
            continue
        chk = lookup_payment(
            order_id=oid,
            payment_key=str(info.get("payment_key") or ""),
            expected_amount=int(info.get("amount") or 0),
        ) or {}
        if chk.get("ok") and str(chk.get("status") or "").upper() == "DONE" and not chk.get("sandbox"):
            resp_key = str(chk.get("payment_key") or "").strip()
            expected_key = str(info.get("payment_key") or "").strip()
            if not resp_key or (expected_key and resp_key != expected_key):
                logger.warning("토스 복구 조회 paymentKey 불일치 보류(seller=%s, order=%s)", sid, oid)
                continue
            record_confirmed_payment(
                seller_id=sid,
                plan=str(info.get("plan") or "free"),
                order_id=oid,
                amount=int(info.get("amount") or 0),
                payment_key=resp_key,
                strict=_payment_persistence_required(),
                live=True,
                reserved_seq=int(info.get("seq") or 0),
            )
            changed = True
        elif chk.get("terminal_failure") is True:
            mark_payment_terminated(seller_id=sid, order_id=oid, status=str(chk.get("status") or "CANCELED"))
            changed = True
        elif chk.get("not_found") is True and _is_expired(str(info.get("started_at") or ""), ttl_sec=PENDING_TTL_SEC):
            mark_payment_terminated(seller_id=sid, order_id=oid, status="EXPIRED")
            changed = True
        else:
            logger.warning("토스 승인 복구 보류(seller=%s, order=%s, err=%s)", sid, oid, chk.get("error") or chk.get("status"))
    if changed:
        refreshed, _err = _read_ledger(sid, strict_on_error=True)
        return refreshed or ledger
    return ledger


def has_pending_recovery(seller_id: Optional[str]) -> bool:
    sid = str(seller_id or "")
    if not sid:
        return False
    ledger, had_err = _read_ledger(sid, strict_on_error=True)
    if had_err and ledger is None:
        return True
    if not ledger:
        return False
    has_live_confirming = any(
        isinstance(v, dict) and v.get("live") is not False for v in (ledger.get("confirming") or {}).values()
    )
    if ledger.get("unapplied") or has_live_confirming:
        return True
    if _SHEET_ID:
        auth_plan = _authoritative_ledger_plan(ledger)
        if auth_plan in PLANS:
            try:
                cur_sheet = _get_account_strict(sid)
            except BillingCommitError:
                return True
            if str(cur_sheet.get("plan") or "free") != auth_plan:
                return True
            if _durable_state_required():
                pg_acc, pg_err = _read_pg_account_for_seller(sid)
                if pg_err:
                    return True
                if isinstance(pg_acc, dict) and pg_acc and (
                    str(pg_acc.get("plan") or "free") != auth_plan
                    or int(pg_acc.get("last_seq") or 0) > int(ledger.get("last_applied_seq") or 0)
                ):
                    return True
    return False


def recover_unapplied_plan_outcome(seller_id: Optional[str]) -> dict:
    """신규 승인 반영과 기준선 원복을 구분해 복구 결과를 반환한다: `{plan, restored_baseline}`."""
    sid = str(seller_id or "")
    if not sid:
        return {"plan": None, "restored_baseline": False}
    ledger, had_err = _read_ledger(sid, strict_on_error=True)
    if had_err and ledger is None:
        return {"plan": None, "restored_baseline": False}
    if not ledger:
        return {"plan": None, "restored_baseline": False}
    initial_sheet_plan = ""
    if _SHEET_ID and _live_toss_configured():
        try:
            initial_sheet_plan = str(_get_account_strict(sid).get("plan") or "free")
        except BillingCommitError:
            initial_sheet_plan = ""
    ledger = _reconcile_confirming(sid, ledger)
    unapplied = list(ledger.get("unapplied") or [])
    recovered_plan: Optional[str] = None
    if unapplied:
        candidates: list[tuple[int, str]] = []
        stale_remove: list[str] = []
        receipts = ledger.get("receipts") or {}
        for oid in unapplied:
            rec = receipts.get(oid)
            if not isinstance(rec, dict):
                rec = get_confirmed_payment(oid, seller_id=sid)
            if not rec or rec.get("seller_id") != sid or rec.get("applied") or rec.get("live") is False:
                stale_remove.append(oid)
                continue
            candidates.append((int(rec.get("seq") or 0), oid))

        if stale_remove:
            def _prune_stale(cur: dict) -> dict:
                remove_set = set(stale_remove)
                cur["unapplied"] = [x for x in cur["unapplied"] if x not in remove_set]
                return cur
            _update_ledger(sid, _prune_stale, required=_durable_state_required())

        if not _live_toss_configured():
            return {"plan": None, "restored_baseline": False}

        candidates.sort(key=lambda pair: pair[0], reverse=True)
        for _seq, oid in candidates:
            outcome = apply_confirmed_payment(oid, seller_id=sid)
            if not outcome.get("superseded") and recovered_plan is None:
                recovered_plan = str(outcome.get("plan") or "free")

    if _SHEET_ID:
        if not _live_toss_configured():
            # 실결제 키가 아닌 동안(test_/미설정/혼합) 자동 복구는 Sheets를 덮지 않는다(Pro→Free도, Free→Pro도 아님).
            #   셀러가 직접 고른 요금제 변경(set_plan)은 그대로 동작한다.
            return {"plan": None, "restored_baseline": False}
        with _seller_lock(sid):
            with _with_pg_seller_lock(sid):
                locked_ledger, r_err = _read_ledger(sid, strict_on_error=True)
                if r_err and _plan_change_persistence_required():
                    raise BillingCommitError(DELAY_NOTICE_ERROR)
                eff_ledger = locked_ledger or ledger
                auth_plan = _authoritative_ledger_plan(eff_ledger)
                winner_seq = int(eff_ledger.get("last_applied_seq") or 0)
                if auth_plan in PLANS:
                    cur_sheet = _get_account_strict(sid)
                    sheet_plan = str(cur_sheet.get("plan") or "free")
                    pg_needs_repair = False
                    if _durable_state_required():
                        pg_acc, pg_err = _read_pg_account_for_seller(sid)
                        if pg_err:
                            raise BillingCommitError(DELAY_NOTICE_ERROR)
                        if isinstance(pg_acc, dict) and pg_acc and (
                            str(pg_acc.get("plan") or "free") != auth_plan
                            or int(pg_acc.get("last_seq") or 0) > winner_seq
                        ):
                            pg_needs_repair = True
                    if sheet_plan != auth_plan or pg_needs_repair:
                        if auth_plan != "free" and not _live_toss_configured():
                            return {"plan": None, "restored_baseline": False}
                        _save(
                            sid,
                            {"plan": auth_plan, "token_balance": int(cur_sheet.get("token_balance", 0) or 0)},
                            only_plan=True,
                            expected_seq=winner_seq,
                            is_repair=True,
                            authoritative_seq=True,
                        )
                    final_ledger, f_err = _read_ledger(sid, strict_on_error=True)
                    if f_err and _plan_change_persistence_required():
                        raise BillingCommitError(DELAY_NOTICE_ERROR)
                    final_sheet = _get_account_strict(sid)
                    final_auth = _authoritative_ledger_plan(final_ledger)
                    final_sheet_plan = str(final_sheet.get("plan") or "free")
                    final_seq = int((final_ledger or {}).get("last_applied_seq") or 0)
                    if final_auth in PLANS and final_sheet_plan == final_auth:
                        if recovered_plan is None and final_seq == 0 and (
                            sheet_plan != final_sheet_plan
                            or (initial_sheet_plan and initial_sheet_plan != final_sheet_plan)
                        ):
                            # 첫 결제 실패 뒤 기준선(Free 포함)으로 되돌린 경우(재조회 종결 중 먼저 원복된 경우도 포함) —
                            # 「현재 … 요금제가 적용 중」 안내를 보인다
                            return {"plan": final_sheet_plan, "restored_baseline": True}
                        if final_sheet_plan == "free":
                            return {"plan": None, "restored_baseline": False}
                        if recovered_plan is None and sheet_plan != final_sheet_plan:
                            return {"plan": final_sheet_plan, "restored_baseline": False}
                        if recovered_plan is not None:
                            return {"plan": final_sheet_plan, "restored_baseline": False}
                        return {"plan": None, "restored_baseline": False}
                    return {"plan": None, "restored_baseline": False}
    elif recovered_plan is not None:
        final_acc_plan = str(_get_account_strict(sid).get("plan") or "free")
        if final_acc_plan == "free":
            return {"plan": None, "restored_baseline": False}
        if final_acc_plan in PLANS:
            recovered_plan = final_acc_plan
    return {"plan": recovered_plan, "restored_baseline": False}


def recover_unapplied_plan(seller_id: Optional[str]) -> Optional[str]:
    """승인은 끝났지만 저장 지연으로 못 올린 유료 요금제를 추가 결제 없이 복구한다(기준선 원복은 None)."""
    out = recover_unapplied_plan_outcome(seller_id)
    return None if out.get("restored_baseline") else out.get("plan")
