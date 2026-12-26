"""마켓 호출 없이 선택한 주문과 송장 자료를 대조한다."""
import re

from .accounts import LABELS, own_store_labels, saved_account, store_labels
from .courier_catalog import get_courier_catalog
from .sync_service import courier_code_hold


def _courier_codes(market):
    field = "naver_code" if market == "smartstore" else "coupang_code"
    codes = {}
    for row in get_courier_catalog(include_dynamic=False):
        code = row.get(field)
        if code:
            for name in (row["name"], code, *row.get("aliases", [])):
                codes.setdefault(name.casefold(), set()).add(code)
    return codes


def preview(items, rows, own=""):
    """한 건이라도 모호하면 전체 전송을 보류한다. 번호는 문자열로 유지한다. `own` = 자기 키로 보내는 셀러."""
    orders = {(row.get("marketplace"), row.get("order_id")): row for row in rows}
    seen, numbers, result, stores, codes = set(), set(), [], {}, {}
    for index, item in enumerate(items, 1):
        if not isinstance(item, dict):
            raise ValueError(f"{index}행의 주문 정보를 확인하세요.")
        market, oid, courier, number = (str(item.get(k) or "").strip() for k in
                                        ("marketplace", "order_id", "courier", "tracking_no"))
        row = orders.get((market, oid))
        if not row or not oid:
            raise ValueError(f"{index}행 주문을 찾을 수 없어요. 다시 동기화하세요.")
        if oid in seen:
            raise ValueError(f"{oid} 주문번호가 중복됐어요. 마켓별로 나눠 선택하세요.")
        seen.add(oid)
        if market not in (LABELS if own else (*LABELS, "shopify")):
            raise ValueError(f"{oid} 주문은 마켓 판매자센터에서 송장을 등록하세요.")
        if row.get("tracking_no") or row.get("status") not in ("paid", "preparing"):
            raise ValueError(f"{oid} 주문은 미발송 상태가 아니에요. 주문 상태를 확인하세요.")
        if market == "coupang" and row.get("status") != "preparing":
            raise ValueError(f"{oid} 주문은 쿠팡에서 상품 준비 중으로 변경한 뒤 동기화하세요.")
        if market == "coupang":
            from .coupang_reader import tracking_shipment
            try:
                tracking_shipment(row)
            except ValueError as exc:
                raise ValueError(f"{oid} · {exc}") from None
        if not courier or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*", number):
            raise ValueError(f"{oid} 택배사와 운송장 번호를 확인하세요. 엑셀의 번호 열은 텍스트로 복사하세요.")
        store = ""
        if market in LABELS:
            if market not in stores:
                stores[market] = own_store_labels(own, market) if own else store_labels(market)
                codes[market] = _courier_codes(market)
            key = saved_account(row)
            store = stores[market].get(key) if isinstance(key, str) and (row.get("user_id") or "") == own else ""
            if not store:
                raise ValueError(f"{oid} 가게를 확인하지 못했어요. 다시 동기화하세요.")
            matches = codes[market].get(courier.casefold(), set())
            if len(matches) == 1:
                courier = next(iter(matches))
            reason = courier_code_hold(market, courier, number)
            if reason:
                raise ValueError(f"{oid} · {reason}")
        if (courier, number) in numbers:
            raise ValueError(f"{oid} 운송장이 중복됐어요. 묶음배송은 마켓에서 확인하세요.")
        numbers.add((courier, number))
        result.append(dict(order_id=oid, marketplace=market, store=store, courier=courier, tracking_no=number))
    from .tracking_claim import tracking_holds
    holds = tracking_holds((r["marketplace"], r["order_id"]) for r in result)
    if holds:
        (_, oid), message = next(iter(holds.items()))
        raise ValueError(f"{oid} · {message}")
    return result


def checked_batch(items, svc, seller):
    """Return signed public items and a server-only snapshot for each dispatch."""
    import hashlib
    import json
    from flask import current_app
    from itsdangerous import Signer

    rows = list(svc.sheets._visible_rows(svc.viewer))
    checked = preview(items, rows, own="" if svc.can_sync else svc.own_seller)
    orders = {(r.get("marketplace"), r.get("order_id")): r for r in rows}
    shop = None
    if any(item["marketplace"] == "shopify" for item in checked):
        from .accounts import shopify_account
        shop = shopify_account()
        if not shop:
            raise ValueError("Shopify 가게 연결을 확인하세요.")
    expected = {}
    snapshot = []
    for item in checked:
        key = item["marketplace"], item["order_id"]
        row = orders[key]
        if key[0] == "shopify" and row.get("user_id"):
            raise ValueError("Shopify 주문의 소유자를 확인하세요.")
        fields = {name: row.get(name) for name in ("user_id", "status", "items_json", "tracking_no")}
        expected[key] = (fields, shop if key[0] == "shopify" else None)
        snapshot.append([item, *expected[key]])
    payload = json.dumps([seller, snapshot], sort_keys=True).encode()
    signature = Signer(current_app.secret_key, salt="bulk-tracking-v1", digest_method=hashlib.sha256).get_signature(payload)
    return [dict(item, preview_token=signature.decode("ascii")) for item in checked], expected
