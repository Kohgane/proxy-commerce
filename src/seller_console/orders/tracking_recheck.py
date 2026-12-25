"""송장 보류 주문의 마켓 재조회. 배송 API 호출 없이 해당 주문 한 건만 대조한다."""
from datetime import datetime, timedelta
import json
import time
import uuid

from src.db.image_translate_queue_pg import state_get, state_update
from . import accounts, sheets_adapter
from .tracking_claim import _key, requires_check, tracking_candidate


class ReviewRequired(Exception):
    pass


def recheck(svc, market, oid):
    own = svc.own_seller
    if market not in ((*accounts.LABELS, "shopify") if svc.can_sync else svc.own_track_markets):
        raise ReviewRequired("조회할 수 없는 마켓입니다.")
    row = svc.sheets.find_row(oid, market, viewer=svc.viewer)
    if not row or (row.get("user_id") or "") != own or row.get("tracking_no") or not tracking_candidate(market, row.get("status")):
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
        if market == "shopify":
            return _read_shopify(svc, oid, row, key, reserved)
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
    own = svc.own_seller
    sources = list(accounts.own_linked(own, market) if own else accounts.linked(market))
    if (not owner or claim.get("account") != owner or not sources
            or (not own and sorted(label for label, _, _ in sources) != sorted(accounts.LABELS[market]))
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
    return _release_unshipped(svc, market, oid, row, key, claim)


def _release_unshipped(svc, market, oid, row, key, claim):
    if svc.sheets.find_row(oid, market, viewer=svc.viewer) != row:
        raise ReviewRequired("조회 중 주문이 변경되었습니다. 새로고침하세요.")
    if state_update(key, lambda cur: {} if cur == claim else cur):
        raise ReviewRequired("송장 처리 상태가 바뀌었습니다. 새로고침하세요.")
    return "마켓에서 미발송을 확인해 보류를 해제했습니다. 송장은 전송하지 않았습니다."


def _read_shopify(svc, oid, row, key, claim):
    account = accounts.shopify_account()
    if not account or claim.get("account") != account or not claim.get("number_tag"):
        raise ReviewRequired("전송 당시 Shopify 연결과 송장 기록을 확인하세요.")
    gid = f"gid://shopify/Order/{oid}"
    query = """
    query($id: ID!) {
      order(id: $id) {
        id cancelledAt displayFinancialStatus displayFulfillmentStatus
        fulfillments(first: 2) { id status trackingInfo { number company } }
      }
    }
    """
    response = svc.adapters["shopify"]._market().graphql(query, {"id": gid})
    data = response.json() if response.status_code == 200 else {}
    order = (data.get("data") or {}).get("order") or {}
    if (data.get("errors") or order.get("id") != gid or order.get("cancelledAt", "") is not None
            or order.get("displayFinancialStatus") not in ("PAID", "PARTIALLY_REFUNDED")):
        raise ReviewRequired("Shopify 주문 및 결제 상태를 확인하세요. 보류를 유지합니다.")
    if claim["checking_until"] <= time.time() or state_get(key) != claim:
        raise ReviewRequired("조회 시간이 지났습니다. 주문 목록에서 다시 확인하세요.")
    shipments = order.get("fulfillments")
    status = order.get("displayFulfillmentStatus")
    if (status == "UNFULFILLED" and shipments == [] and claim["state"] != "approved"
            and row["status"] in ("paid", "preparing")):
        return _release_unshipped(svc, "shopify", oid, row, key, claim)
    if status != "FULFILLED" or not isinstance(shipments, list) or len(shipments) != 1:
        raise ReviewRequired("Shopify에서 출고 내역을 확인하세요. 보류를 유지합니다.")
    shipment = shipments[0]
    info = shipment.get("trackingInfo")
    if (not shipment.get("id") or shipment.get("status") != "SUCCESS"
            or not isinstance(info, list) or len(info) != 1):
        raise ReviewRequired("Shopify에서 출고와 송장 내역을 확인하세요.")
    number = info[0].get("number")
    if not isinstance(number, str) or not number or accounts.tag(account, number) != claim["number_tag"]:
        raise ReviewRequired("전송한 송장번호와 일치하지 않습니다. Shopify에서 확인하세요.")
    if not sheets_adapter._order_backend().update_tracking(
            oid, "shopify", info[0].get("company") or "", number,
            "delivered" if row["status"] == "delivered" else "shipped", expected=row):
        raise ReviewRequired("주문이 변경되어 송장을 저장하지 않았습니다. 동기화하세요.")
    state_update(key, lambda cur: {**cur, "state": "approved"} if cur == claim else cur)
    return "Shopify에서 확인한 송장을 주문에 반영했습니다."
