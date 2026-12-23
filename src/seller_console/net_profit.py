"""src/seller_console/net_profit.py — 주문별 순이익. 원가식은 `src/price.py` 하나만 쓴다.

    순이익 = 손님이 낸 돈 − 판매수수료 − Σ(상품별 도착원가 × 수량) − 국내배송비(주문당 한 번)

- 도착원가 = `price.landed_cost_krw`(줄별로 잰 해외배송이 있으면 `price.policy_landed_cost_krw`). 판매가를 정할 때와
  같은 식이라 25% 남게 올린 상품은 여기서도 25%로 나온다.
- 상품 하나라도 원가를 모르면 순이익은 **미입력**(일부만 더해 이익을 부풀리지 않는다).
- 손님이 낸 배송비(`shipping_fee_krw`)는 비용이 아니다 — 빼지 않는다.
- 취소·반품·환불요청 주문은 합계에서 빼고 따로 센다.
- 주인이 직접 적은 원가(`landed_cost_krw`, 주문 전체 · 상품값+해외배송+관세)가 있으면 그 값이 먼저다.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Optional

#: 합계에서 빼는 상태(돈이 돌아갔거나 돌아갈 주문)
EXCLUDED_STATUSES = frozenset({"canceled", "returned", "refund_requested"})


def _dec(v) -> Optional[Decimal]:
    """숫자화(미상은 None — 가짜 0 금지)."""
    if v is None or v == "":
        return None
    try:
        d = Decimal(str(v))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return d if d.is_finite() else None


def _default_lookup_fn():
    """예전 상품 시트에서 SKU로 찾기. 연결이 없으면 None(정직)."""
    try:
        from src.orders.catalog_lookup import CatalogLookup
        cl = CatalogLookup(for_view=True)        # 화면의 순이익 표시용 — 시트는 기억한 값(주문 처리 길은 원본)
    except Exception:
        return lambda sku: None

    def _lk(sku):
        try:
            return cl.lookup_by_sku(sku)
        except Exception:
            return None
    return _lk


def _default_find():
    from .orders.product_match import ProductMatcher
    return ProductMatcher(sheet_fn=_default_lookup_fn()).find


def _sku_find(lookup_fn):
    """`lookup_fn(sku)`(시험·외부 주입) → `find(market, item)` 모양."""
    def _find(_market, item):
        row = lookup_fn(str((item or {}).get("sku") or "").strip()) or {}
        return {"buy_price": row.get("buy_price"), "buy_currency": row.get("buy_currency"),
                "ship_krw": row.get("ship_krw"), "duty_krw": row.get("duty_krw"), "source": "상품 시트"}
    return _find


def _qty(item) -> int:
    try:
        return max(1, int((item or {}).get("qty") or 1))
    except (TypeError, ValueError):
        return 1


def _fee(marketplace: str) -> tuple:
    """`(수수료 %, 추정인가)` — 실측·입력한 수수료가 있으면 그 값, 없으면 마켓 기본 가정값(추정으로 표시)."""
    from src.price import _market_key, commission_pct
    rate, _why = commission_pct(marketplace)
    if rate is not None and rate.is_finite() and 0 <= rate < 100:
        return Decimal(str(rate)), False
    from .margin_calculator import _DEFAULT_PG_FEE, default_commission_rate
    key = {"woocommerce": "kohganemultishop", "elevenst": "11st"}.get(_market_key(marketplace), _market_key(marketplace))
    pg = _DEFAULT_PG_FEE if key in ("kohganemultishop", "shopify") else Decimal("0")       # 자체몰은 결제 수수료가 따로 붙는다
    return default_commission_rate(key) + pg, True


def _item_cost(found: dict, fx_rates) -> dict:
    """상품 하나의 도착원가 `{goods, ship, duty, landed}`(원). 못 내면 `{why}`."""
    buy = _dec(found.get("buy_price"))
    cur = str(found.get("buy_currency") or "").strip().upper()
    if buy is None or buy <= 0 or not cur:
        return {"why": "원가 없음"}
    if cur == "KRW":
        # 국내 가게 상품에 해외배송·관세를 얹으면 멀쩡한 주문이 손해로 보인다(판매중 판정도 같은 이유로 보류한다)
        return {"why": "국내 가게 상품이라 실제 든 돈을 적어야 해요"}
    from src import price
    ship = _dec(found.get("ship_krw"))
    try:
        goods = price._to_krw(buy, cur, fx_rates)
        if ship is not None and ship >= 0:
            landed = price.policy_landed_cost_krw(buy, cur, ship, found.get("duty_krw"), fx_rates=fx_rates)
            goods = goods * price.card_fee_mult()
            duty = landed - goods - ship
        else:
            landed = price.landed_cost_krw(buy, cur, fx_rates=fx_rates)
            base = price.landed_cost_krw(buy, cur, fx_rates=fx_rates, customs_rate=0)
            ship, duty = base - goods, landed - base
    except ValueError:
        return {"why": f"{cur} 환율 없음"}
    return {"goods": goods, "ship": ship, "duty": duty, "landed": landed}


def resolve_order_cost(order: dict, *, lookup_fn=None, find=None, fx_rates=None) -> dict:
    """주문 전체 도착원가. `{found, source, landed_cost_krw, goods_krw, ship_krw, duty_krw, reason}`.

    직접 적은 원가가 먼저, 없으면 **모든 상품**의 원가 × 수량을 더한다. 하나라도 모르면 found=False.
    """
    landed = _dec(order.get("landed_cost_krw"))
    if landed is not None and landed > 0:
        return {"found": True, "source": "직접 입력", "landed_cost_krw": landed}
    items = order.get("items") or []
    if any(not it or not str(it.get("qty", 1)).isdigit() or int(it.get("qty", 1)) <= 0 for it in items):
        return {"found": False, "source": None, "reason": "주문 수량을 확인하세요"}
    if not items:
        return {"found": False, "source": None, "reason": "주문에 상품 정보가 없어요"}
    find = find or (_sku_find(lookup_fn) if lookup_fn else _default_find())
    if fx_rates is None:
        from src.price import sell_fx_rates
        fx_rates = sell_fx_rates()[0]
    total = {"goods": Decimal(0), "ship": Decimal(0), "duty": Decimal(0), "landed": Decimal(0)}
    sources, whys = [], []
    for it in items:
        f = find(str(order.get("marketplace") or ""), it) or {}
        c = _item_cost(f, fx_rates)
        if "why" in c:
            whys.append(c["why"])
            continue
        for k in total:
            total[k] += c[k] * _qty(it)
        if f.get("source") and f["source"] not in sources:
            sources.append(f["source"])
    if whys:
        return {"found": False, "source": None, "reason": whys[0] if len(items) == 1
                else f"상품 {len(items)}개 중 {len(whys)}개 — {whys[0]}"}
    return {"found": True, "source": " · ".join(sources) or None, "landed_cost_krw": total["landed"],
            "goods_krw": total["goods"], "ship_krw": total["ship"], "duty_krw": total["duty"]}


def _partly_canceled(order: dict) -> bool:
    """일부 취소된 주문 — 저장된 금액은 주문 때 금액(취소분을 안 뺀 값)이라 순이익을 낼 수 없다."""
    for it in order.get("items") or []:
        opts = (it or {}).get("options")
        if isinstance(opts, dict) and any((_dec(opts.get(k)) or 0) > 0 for k in ("cancel_count", "hold_count_for_cancel")):
            return True
    return False


def order_net_profit(order: dict, *, lookup_fn=None, find=None, fx_rates=None) -> dict:
    """주문 하나의 순이익. 판매가나 원가를 모르면 complete=False · net_krw=None · missing[](가짜 0 금지)."""
    from src.price import domestic_shipping_krw
    mp = str(order.get("marketplace") or "").strip()
    sale = _dec(order.get("total_krw"))
    fee_pct, fee_estimated = _fee(mp)
    cost = resolve_order_cost(order, lookup_fn=lookup_fn, find=find, fx_rates=fx_rates)
    ok_sale = sale is not None and sale > 0
    fee = sale * fee_pct / Decimal(100) if ok_sale else None
    domestic = domestic_shipping_krw(mp)

    def _i(v):
        return None if v is None else int(round(v))
    items = order.get("items") or []
    row = {"order_id": order.get("order_id"), "marketplace": mp,
           "placed_at": order.get("placed_at"), "status": str(order.get("status") or ""),
           "title": next((str(it.get("title")) for it in items if it and it.get("title")), ""),
           "item_count": len(items), "qty": sum(_qty(it) for it in items),
           "excluded": str(order.get("status") or "") in EXCLUDED_STATUSES,
           "sale_krw": _i(sale), "fee_rate_pct": float(fee_pct), "fee_estimated": fee_estimated,
           "fee_krw": _i(fee), "domestic_krw": _i(domestic), "shipping_fee_krw": _i(_dec(order.get("shipping_fee_krw")) or Decimal(0)),
           "cost_source": cost.get("source"), "landed_cost_krw": _i(cost.get("landed_cost_krw")),
           "goods_krw": _i(cost.get("goods_krw")), "ship_krw": _i(cost.get("ship_krw")), "duty_krw": _i(cost.get("duty_krw"))}
    from .orders.models import SYNC_HOLDS
    if row["status"] in SYNC_HOLDS:
        return {**row, "complete": False, "sale_krw": None, "fee_krw": None, "net_krw": None,
                "margin_pct": None, "missing": ["주문 확인"], "reason": SYNC_HOLDS[row["status"]]}
    missing, reason = [], ""
    if not cost.get("found"):
        missing.append("원가")
        reason = cost.get("reason") or "원가 없음"
    if not ok_sale:
        missing.append("판매가")
        reason = "판매가를 몰라요"
    elif _partly_canceled(order):
        missing.append("판매가")
        reason = "일부 취소된 주문이라 실제 받은 금액을 몰라요"
    if row["excluded"]:
        missing.append("취소·반품")
        reason = "취소·반품·환불 요청으로 집계 제외"
    if missing:
        return {**row, "complete": False, "net_krw": None, "margin_pct": None, "missing": missing, "reason": reason}
    net = sale - fee - cost["landed_cost_krw"] - domestic
    return {**row, "complete": True, "net_krw": _i(net), "margin_pct": float(round(net / sale * 100, 1)), "missing": [], "reason": ""}


def net_profit_summary(orders, *, lookup_fn=None, find=None) -> dict:
    """주문 목록 → 순이익 요약. 합계는 **원가를 아는 · 취소되지 않은** 주문만. 나머지는 따로 센다."""
    orders = list(orders or [])
    fx_rates = None
    if any(o.get("items") and (_dec(o.get("landed_cost_krw")) or 0) <= 0 for o in orders):
        from src.price import sell_fx_rates
        fx_rates = sell_fx_rates()[0]
        find = find or (_sku_find(lookup_fn) if lookup_fn else _default_find())
    rows = [order_net_profit(o, find=find, fx_rates=fx_rates) for o in orders]
    live = [r for r in rows if not r["excluded"]]
    gone = [r for r in rows if r["excluded"]]
    complete = [r for r in live if r["complete"]]
    total_sales = sum(r["sale_krw"] for r in complete)
    total_net = sum(r["net_krw"] for r in complete)
    return {
        "rows": rows,
        "order_count": len(live),
        "complete_count": len(complete),
        "incomplete_count": len(live) - len(complete),
        "excluded_count": len(gone),
        "excluded_krw": sum(r["sale_krw"] or 0 for r in gone),
        "loss_count": sum(1 for r in complete if r["net_krw"] < 0),
        "estimated_fee_count": sum(1 for r in complete if r["fee_estimated"]),
        "order_sales_krw": sum(r["sale_krw"] or 0 for r in live),       # 원가를 모르는 주문까지 — 이 달에 판 돈 전부
        "total_sales_krw": total_sales,                                  # 순이익을 낸 주문의 매출
        "total_net_krw": total_net,
        # 합계 순이익 ÷ 합계 매출(비율끼리 평균 내면 싼 주문이 크게 잡힌다). 낼 주문이 없으면 None.
        "avg_margin_pct": round(total_net / total_sales * 100, 1) if total_sales else None,
    }


_REASON_SOME = None


def display_reason(reason) -> str:
    """빠진 이유를 **화면에 낼 때** 옮긴다 — 영어로 등록된 화면의 영어 모드에서만 영어, 그 밖엔 받은 글자 그대로.

    위 함수들이 돌려주는 `reason`은 한국어 그대로 둔다(요청 밖에서도 돌고, 내려받는 파일·다른 화면이 같은 값을 읽는다).
    값이 끼는 두 모양(「USD 환율 없음」·「상품 3개 중 2개 — …」)만 풀어서 찾고, 나머지는 문장째 찾는다."""
    global _REASON_SOME
    text = str(reason or "")
    if not text:
        return text
    from .i18n import screen_is_en, tr
    if not screen_is_en():
        return text
    import re
    if _REASON_SOME is None:
        _REASON_SOME = (re.compile(r"상품 (\d+)개 중 (\d+)개 — (.+)"), re.compile(r"([A-Za-z]{2,5}) 환율 없음"))
    m = _REASON_SOME[0].fullmatch(text)
    if m:
        return tr("상품 {total}개 중 {count}개 — {why}", total=m.group(1), count=m.group(2), why=display_reason(m.group(3)))
    m = _REASON_SOME[1].fullmatch(text)
    if m:
        return tr("{currency} 환율 없음", currency=m.group(1))
    return tr(text)
