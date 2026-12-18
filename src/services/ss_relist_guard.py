"""스마트스토어 재개·복제 직전 실제 할인 적용가와 같은 상품의 원가를 대조한다."""
from decimal import Decimal

from src import price
from src.db import settings_pg
from src.pricing.policy import merge_policy, registration_terms
from src.services import live_guard, smartstore_relist as SR
from src.services.ss_price_relist import buyer_of, discount_of


def _amount(value):
    n = Decimal(str(value))
    if not n.is_finite() or n < 0:
        raise ValueError
    return n


def check_sale(res, target, job, *, replacement=None):
    try:
        return _check(res, target, job, replacement)
    except Exception:
        source = "판매중 마진" if target.get("status") == "SALE" else "판매 재개"
        return live_guard.skip_row(f"확인 못 함 — 가격·원가·운임·환율 또는 정책을 확인하고 {source} 목록을 다시 만들어 주세요.")


def _check(res, t, job, replacement):
    if not isinstance(res, dict) or "error" in res:
        raise ValueError
    op = res["originProduct"]
    if not t.get("status") or not t.get("channel_no") or not t.get("origin_no"):
        raise ValueError
    if str(op["originProductNo"]) != str(t["origin_no"]):
        raise ValueError
    changed = live_guard.changed(op, {"statusType": t["status"], "leafCategoryId": t.get("now")})
    if changed:
        return live_guard.skip_row(changed)
    if t["status"] == "SALE":
        from src.services import ss_sale_margin
        plan = ss_sale_margin.plan(job["store"])
    elif t["status"] == "SUSPENSION":
        plan = SR.plan(job["store"])
    else:
        raise ValueError
    age = SR._plan_age_days(plan)
    if age is None or not 0 <= age <= SR.STALE_DAYS:
        raise ValueError
    row, = (r for r in plan["rows"] if str(r["channel_no"]) == str(t["channel_no"]))
    if str(row["origin_no"]) != str(t["origin_no"]):
        raise ValueError
    discount = discount_of(op)
    if discount["kind"] == "odd":
        raise ValueError
    listed = _amount(op["salePrice"])
    if not listed or listed != int(listed):
        raise ValueError
    current = buyer_of(int(listed), discount)
    if current != _amount(t["sale_price"]) or current != _amount(row["sale_price"]):
        return live_guard.skip_row("할인 적용 판매가 변경")
    if row.get("list_price") is not None and listed != _amount(row["list_price"]):
        return live_guard.skip_row("정상가 변경")
    # 마이너스 옵션은 기준가로 수익을 보장하지 못한다.
    options = (op.get("detailAttribute") or {}).get("optionInfo") or {}
    for item in options.get("optionCombinations") or []:
        _amount(item.get("price", 0))
    sale = listed if replacement is None else _amount(replacement)
    if not sale or sale != int(sale):
        raise ValueError
    buyer = buyer_of(int(sale), discount)
    cost = _amount(row["cost"])
    currency = str(row["currency"]).strip().upper()
    if not cost or currency == "KRW" or row.get("ship_unknown") or not row.get("cost_live"):
        raise ValueError
    if row.get("conflict") or "cost_name_only" in (row.get("exclude") or []):
        raise ValueError
    if row.get("src_state") in ("soldout", "gone") or "duty_krw" not in row:
        raise ValueError
    ship = _amount(row["ship_krw"])
    duty = row.get("duty_krw")
    rates = price.registration_fx_rates(currency)
    if duty is None and currency != "USD":
        rates["USDKRW"] = price.registration_fx_rates("USD")["USDKRW"]
    landed = price.policy_landed_cost_krw(cost, currency, ship,
                                         duty_krw=None if duty is None else _amount(duty), fx_rates=rates)
    uid = str(job.get("by_uid") or "").strip()
    if not uid:
        raise ValueError
    stored = settings_pg.get_policy(uid)["policy"]
    if not isinstance(stored, dict):
        raise ValueError
    fee, minimum = registration_terms(merge_policy(stored), "smartstore", price.commission_pct("smartstore")[0])
    result = price.send_guard(buyer, "smartstore", landed_krw=landed, commission=fee,
                              min_margin_pct=max(minimum, _amount(row["floor"])))
    if not result["ok"]:
        return {"ok": True, "skipped": True, "raw": "판매 보류 — " + result["reason"]}
    return None
