"""Read-only check of Coupang orders outside the rolling sync window."""
from datetime import date, datetime, time, timedelta

from .accounts import LABELS, linked
from .coupang_reader import KST, identifier, instant, normalize


def _read(source, start, end):
    rows = source.fetch_orders(created_at_from=start, created_at_to=end, box_group="pending")
    found = {}
    boxes = {}
    for row in rows:
        oid = identifier(row["orderId"])
        boxes[oid] = boxes.get(oid, 0) + 1
        order = normalize(row)
        if order.tracking_no:
            continue
        held = any(i.options["cancel_count"] or i.options["hold_count_for_cancel"] for i in order.items)
        found[order.order_id] = {
            "id": order.order_id,
            "date": instant(row["orderedAt"]).astimezone(KST).date().isoformat(),
            "title": order.items[0].title + (f" 외 {len(order.items)-1}종" if len(order.items) > 1 else ""),
            "review": bool(held),
            "quantity": sum(item.qty for item in order.items),
            "status": "취소 확인 필요" if held else ("결제완료" if row["status"] == "ACCEPT" else "상품준비중"),
        }
    if not found:
        return []
    # A slow delivery-history request must not discard verified pending rows.
    try:
        shipped = source.fetch_orders(created_at_from=start, created_at_to=end, box_group="dispatched")
        seen = {identifier(r["shipmentBoxId"]) for r in rows}
        for sibling in shipped:
            if identifier(sibling["shipmentBoxId"]) in seen:
                raise ValueError("box changed during scan")
            oid = identifier(sibling["orderId"])
            if oid in found:
                boxes[oid] += 1
    except Exception:
        for oid, row in found.items():
            status = "분리배송 확인 필요" if boxes[oid] > 1 else row["status"]
            row.update(review=True, unchecked=True, status=status + " · 출고 이력 미확인")
            row.pop("quantity")
        return list(found.values())
    for oid, row in found.items():
        if boxes[oid] > 1:
            row.update(status=f"분리배송 {boxes[oid]}상자 확인 필요", review=True)
            row.pop("quantity")
    return list(found.values())


def scan(index, anchor=None):
    now = datetime.now(KST)
    today = now.date()
    if type(index) is not int or not 0 <= index < 4:
        raise ValueError("invalid period")
    day = date.fromisoformat(anchor) if isinstance(anchor, str) else today
    if day not in (today, today - timedelta(days=1)) or (index and not isinstance(anchor, str)):
        raise ValueError("invalid date")
    last = day - timedelta(days=28 * index)
    first = last - timedelta(days=27)
    start = datetime.combine(first, time.min, KST)
    end = min(now, datetime.combine(last + timedelta(days=1), time.min, KST))
    accounts = list(linked("coupang"))
    if len({key for _, key, _ in accounts}) != len(accounts):
        raise RuntimeError("duplicate accounts")
    results = {}
    for name, _, source in accounts:
        try:
            results[name] = _read(source, start, end)
        except Exception:
            continue
    failed = [name for name in LABELS["coupang"] if name not in results]
    unchecked = [name for name, rows in results.items() if any(r.get("unchecked") for r in rows)]
    return {"ok": not failed and not unchecked, "unchecked": unchecked, "anchor": day.isoformat(), "first": first.isoformat(),
            "last": last.isoformat(), "failed": failed, "stores": results}
