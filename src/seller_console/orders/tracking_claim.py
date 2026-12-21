"""한 주문의 단건·일괄 송장이 동시에 마켓으로 나가지 않게 한다."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import math
import hashlib
import json
import logging
import time
import uuid

from src.db.image_translate_queue_pg import _fetch_many_text, state_update

logger = logging.getLogger(__name__)
# 워커가 강제 종료되어도 영구 잠금은 남기지 않는다. 마켓 호출 제한은 10초.
_LEASE_SECONDS = 600


class TrackingUnconfirmed(Exception):
    """송장을 전송했지만 해당 주문의 승인·거절을 확인하지 못했다."""


def _key(marketplace, order_id):
    identity = f"{marketplace}:{str(order_id).strip()}"
    return "tracking:send:" + hashlib.sha256(identity.encode()).hexdigest()


_MESSAGES = {
    "sending": "송장 처리 중 · 다시 보내지 말고 마켓에서 등록 여부를 확인하세요.",
    "unknown": "송장 확인 필요 · 판매자센터에서 송장번호를 대조한 뒤 동기화하세요.",
    "approved": "마켓 등록 완료 · 다시 보내지 말고 주문을 동기화하세요.",
}


def requires_check(market, row):
    return market in ("coupang", "smartstore", "shopify") and row.get("state") in ("sending", "unknown", "approved")


class TrackingLookupError(Exception):
    """보류 목록을 정확히 만들 수 없음."""


def _refresh_hint(until):
    when = datetime.fromtimestamp(math.ceil(until), timezone(timedelta(hours=9)))
    return f" {when:%m/%d %H:%M:%S} KST 이후 목록을 새로고침하세요."


def tracking_holds(orders, *, recheck=None, strict=False, owners=None):
    """권한 확인이 끝난 주문만 한 번에 조회하고 화면에는 안내 문구만 넘긴다."""
    targets = {_key(market, oid): (market, oid) for market, oid in orders
               if market in ("coupang", "smartstore", "shopify") and oid}
    if not targets:
        return {}
    try:
        records = _fetch_many_text(list(targets))
        now = time.time()
        holds = {}
        for key, order in targets.items():
            row = json.loads(records[key])
            if requires_check(order[0], row) and row["until"] <= now:
                if row.get("checking_until", 0) > now:
                    holds[order] = "마켓 재조회 중입니다." + _refresh_hint(row["checking_until"])
                    continue
                if (not row.get("token") or not row.get("account")
                        or (order[0] == "coupang" and not row.get("box"))
                        or (order[0] == "shopify" and not row.get("number_tag"))):
                    holds[order] = ("전송 기록이 부족해 자동 대조할 수 없습니다. 재전송하지 말고 Shopify 관리자에서 출고 내역을 직접 확인하세요."
                                    if order[0] == "shopify" else
                                    "전송 기록이 부족합니다. 판매자센터에서 송장을 확인하고 주문을 동기화하세요.")
                    continue
                if owners is not None and owners.get(order) != row["account"]:
                    holds[order] = "주문 소유자와 마켓 계정 연결을 확인하세요. 송장 전송 보류를 유지합니다."
                    continue
                if recheck is not None:
                    recheck.add(order)
                holds[order] = ("마켓 등록 완료 · 다시 보내지 말고 마켓 재조회로 송장을 확인하세요." if row["state"] == "approved"
                                else "송장 확인 필요 · 마켓에서 등록 여부를 다시 조회하세요.")
            elif row.get("until", 0) > now:
                holds[order] = _MESSAGES.get(row.get("state"), _MESSAGES["sending"])
                if requires_check(order[0], row):
                    if order[0] == "shopify" and row["state"] in ("approved", "unknown"):
                        label = "Shopify 등록 완료" if row["state"] == "approved" else "Shopify 송장 확인 필요"
                        holds[order] = label + " · 재전송하지 마세요."
                    holds[order] += _refresh_hint(row["until"])
        return holds
    except Exception:
        logger.warning("송장 전송 상태 조회 실패")
        if strict:
            raise TrackingLookupError from None
        if recheck is not None:
            recheck.clear()
        return {order: "송장 상태 조회 불가 · 새로고침 후 다시 확인하세요." for order in targets.values()}


def tracking_candidate(market, status):
    return status in ("paid", "preparing") or (market == "shopify" and status in ("shipped", "delivered"))


def order_tracking_snapshot(orders, *, strict=False):
    owners = {}
    for order in orders:
        if not tracking_candidate(order.marketplace, order.status) or order.tracking_no:
            continue
        pair = (order.marketplace, order.order_id)
        raw = getattr(order, "raw", None) or {}
        owners[pair] = raw.get("_recheck_account") if pair not in owners and isinstance(raw, dict) else None
    recheck = set()
    holds = tracking_holds(owners, recheck=recheck, strict=strict, owners=owners)
    return holds, recheck


def apply_tracking_holds(orders, holds, recheck):
    for order in orders:
        order["tracking_recheck"] = (order.get("marketplace"), order.get("order_id")) in recheck
        order["tracking_hold"] = holds.get((order.get("marketplace"), order.get("order_id")), "")


def mark_sending(market, oid, identity):
    """마켓 호출 전에 계정과 배송 상자를 보존한다. 저장을 확인할 수 없으면 보내지 않는다."""
    def prepare(cur):
        now = time.time()
        if cur.get("token") != identity["token"] or cur.get("until", 0) <= now:
            return cur
        # Shopify의 조회·인증 시간이 길어져도 실제 발송부터 대기 시간을 확보한다.
        until = now + _LEASE_SECONDS if market == "shopify" else cur["until"]
        return {**cur, **identity, "state": "sending", "until": until}

    saved = state_update(_key(market, oid), prepare)
    return saved.get("token") == identity["token"] and saved.get("state") == "sending"


@contextmanager
def claim_tracking(marketplace, order_id, *, result=None, identity=None):
    key = _key(marketplace, order_id)
    token = uuid.uuid4().hex

    def reserve(current):
        now = time.time()
        if current.get("until", 0) > now or requires_check(marketplace, current):
            return current
        return {"token": token, "until": now + _LEASE_SECONDS}

    try:
        acquired = state_update(key, reserve).get("token") == token
    except Exception:
        logger.exception("송장 전송 잠금 확인 실패")
        yield "전송 상태를 확인하지 못해 송장을 보내지 않았습니다. 주문을 다시 동기화하세요."
        return
    if not acquired:
        yield "이미 송장을 처리 중이거나 저장 확인이 필요합니다. 재전송하지 말고 마켓 확인 후 동기화하세요."
        return
    if identity is not None:
        identity["token"] = token
    try:
        yield None
    finally:
        try:
            def finish(current):
                if current.get("token") != token:
                    return current
                if result and result.get("tracking_unknown"):
                    return {**current, "state": "unknown", **(identity or {})}
                if result and result.get("ok") and not result.get("local_ok"):
                    return {**current, "state": "approved", **(identity or {})}
                return {}

            state_update(key, finish)
        except Exception:
            # 잠금 해제 장애가 이미 받은 마켓 승인 결과를 바꾸면 안 된다.
            logger.exception("송장 전송 잠금 해제 실패")
