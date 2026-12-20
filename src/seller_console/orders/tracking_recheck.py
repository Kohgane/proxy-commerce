"""송장 보류 주문의 마켓 재조회. 배송 API 호출 없이 해당 주문 한 건만 대조한다."""
from datetime import datetime, timedelta
import json
import time
import uuid

from src.db.image_translate_queue_pg import state_get, state_update
from . import accounts, sheets_adapter
from .tracking_claim import _key, requires_check


class ReviewRequired(Exception):
    pass


def recheck(svc, market, oid):
    if not svc.can_sync or market not in accounts.LABELS:
        raise ReviewRequired("조회할 수 없는 마켓입니다.")
    row = svc.sheets.find_row(oid, market, viewer=svc.viewer)
    if not row or row.get("user_id") or row.get("tracking_no") or row.get("status") not in ("paid", "preparing"):
        raise ReviewRequired("주문 상태가 바뀌었습니다. 주문 목록을 새로고침하세요.")
    key = _key(market, oid)
    claim = state_get(key)
    if not requires_check(market, claim) or not claim.get("token") or claim["until"] > time.time():
        raise ReviewRequired("재조회할 보류 건이 없습니다. 주문 목록을 새로고침하세요.")
    # 같은 주문을 여러 창에서 조회해도 먼저 도착한 응답이 다른 판정을 덮지 않는다.
    token = uuid.uuid4().hex
    now = time.time()

    def reserve(cur):
        if cur != claim or cur.get("checking_until", 0) > now:
            return cur
        return {**cur, "checking": token, "checking_until": now + 300}

    reserved = state_update(key, reserve)
    if reserved.get("checking") != token:
        raise ReviewRequired("이미 재조회 중이거나 상태가 바뀌었습니다. 새로고침하세요.")
    try:
        return _read_market(svc, market, oid, row, key, reserved)
    finally:
        def finish(cur):
            if cur.get("checking") == token:
                cur.pop("checking", None)
                cur.pop("checking_until", None)
            return cur
        state_update(key, finish)


def _read_market(svc, market, oid, row, key, claim):
    owner = accounts.saved_account(row)
    if not claim.get("account") or (market == "coupang" and not claim.get("box")):
        raise ReviewRequired("전송 당시 계정 또는 배송 상자 기록이 없습니다. 판매자센터에서 직접 확인하세요.")
    sources = list(accounts.linked(market))
    if (not owner or claim.get("account") != owner
            or sorted(label for label, _, _ in sources) != sorted(accounts.LABELS[market])
            or len({tag for _, tag, _ in sources}) != len(sources)):
        raise ReviewRequired("마켓 계정 연결을 확인하세요. 보류를 유지합니다.")

    # 기본 7일 동기화 범위 밖의 주문도 UTC 주문일 하루만 대조한다.
    placed = sheets_adapter._parse_dt(str(row.get("placed_at") or ""))
    if not placed or placed > datetime.utcnow():
        raise ReviewRequired("주문일을 확인할 수 없습니다. 보류를 유지합니다.")
    start = placed.replace(hour=0, minute=0, second=0, microsecond=0)
    end = min(start + timedelta(days=1), datetime.utcnow())
    matches = []
    for _, tag, source in sources:
        orders = source.fetch_orders_unified(since=start, until=end)
        if oid in getattr(source, "split_ids", ()):
            raise ReviewRequired("분리배송 주문입니다. 마켓에서 박스별로 확인하세요.")
        matches.extend((tag, order) for order in orders if order.order_id == oid)
    if len(matches) != 1 or matches[0][0] != owner or matches[0][1].marketplace != market:
        raise ReviewRequired("같은 계정의 주문 한 건으로 확인되지 않았습니다. 보류를 유지합니다.")
    order = matches[0][1]
    if market == "coupang":
        boxes = {str(item["options"]["shipment_box_id"]) for item in json.loads(row["items_json"])}
        actual = str(order.raw.get("shipmentBoxId") or "")
        if not actual or boxes != {actual} or claim.get("box") != actual or any(
                item.options.get("cancel_count") != 0 or item.options.get("hold_count_for_cancel") != 0
                for item in order.items):
            raise ReviewRequired("배송 상자 또는 취소 내역을 윙에서 확인하세요.")

    if claim["checking_until"] <= time.time() or state_get(key) != claim:
        raise ReviewRequired("조회 시간이 지났습니다. 주문 목록에서 다시 확인하세요.")
    if order.tracking_no and order.status in ("shipped", "delivered"):
        if not sheets_adapter._order_backend().update_tracking(
                oid, market, order.courier or "", str(order.tracking_no), order.status.value, expected=row):
            raise ReviewRequired("주문이 변경되어 송장을 저장하지 않았습니다. 동기화하세요.")
        # 승인 증거를 유지한다. 이후 오래된 동기화가 미발송 상태를 덮어써도 재전송하지 않는다.
        state_update(key, lambda cur: {**cur, "state": "approved"} if cur == claim else cur)
        return "마켓에서 확인한 송장을 주문에 반영했습니다."
    if claim["state"] == "approved":
        raise ReviewRequired("이미 승인된 송장입니다. 판매자센터에서 확인하세요. 재전송은 차단됩니다.")
    if (order.tracking_no or order.shipped_at or order.courier or not order.items
            or order.status not in ("paid", "preparing") or (market == "coupang" and order.status != "preparing")):
        raise ReviewRequired("미발송으로 확인되지 않았습니다. 판매자센터에서 주문을 확인하세요.")
    if svc.sheets.find_row(oid, market, viewer=svc.viewer) != row:
        raise ReviewRequired("조회 중 주문이 변경되었습니다. 새로고침하세요.")
    if state_update(key, lambda cur: {} if cur == claim else cur):
        raise ReviewRequired("송장 처리 상태가 바뀌었습니다. 새로고침하세요.")
    return "마켓에서 미발송을 확인해 보류를 해제했습니다. 송장은 전송하지 않았습니다."
