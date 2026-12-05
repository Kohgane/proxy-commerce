"""감독 12-05 오후 3 — 즉시할인 걸린 줄 값 규칙.

원 할인: 판매가 = 맞춘가 + 할인액(손님 값 = 맞춘가) · 율 할인: 판매가 = 맞춘가 ÷ (1 − 율), 10원 단위 올림.
30% 검증은 손님 값(할인가) 기준 · 보내기 직전 할인을 다시 읽어 바뀌었으면 건너뜀 · 할인 걸린 줄도 목록에 다시 넣는다.
"""
from src.services import ss_price_relist as PR


def _op(sale, dm=None, mm=None, st="SALE"):
    op = {"salePrice": sale, "statusType": st}
    if dm or mm:
        op["customerBenefit"] = {"immediateDiscountPolicy": {**({"discountMethod": dm} if dm else {}), **({"mobileDiscountMethod": mm} if mm else {})}}
    return op


class Up:
    def __init__(self, op):
        self.op, self.sent = op, []

    def _modify_origin(self, no, mutate, channel_mutate=None, dry=False):
        ch = mutate(self.op)
        if ch is None:
            return {"success": True, "unchanged": True, "before": self.op}
        self.sent.append(ch)
        return {"success": True, "before": dict(self.op)}


def test_won_discount_sale_price_is_fit_plus_discount():
    # 고코스모스 실측 원문(c:13517946084): 판매가 110,400 · 즉시할인 21,000원 → 손님 값 89,400
    d = PR.discount_of(_op(110400, {"value": 21000, "unitType": "WON"}))
    assert d["kind"] == "WON" and PR.buyer_of(110400, d) == 89400
    up = Up(_op(110400, {"value": 21000, "unitType": "WON"}))
    r = PR._set_price(up, "1", 98000, up_only=True, expect={"salePrice": 110400, "statusType": "SALE"}, buyer_plan=89400)
    assert r["ok"] and up.sent == [{"salePrice": 119000}] and r["sent_price"] == 119000     # 98,000 + 21,000 → 손님 값 98,000
    assert PR.buyer_of(119000, d) == 98000 and "21,000원" in r["discount"]


def test_percent_discount_rounds_up_to_10_won():
    d = PR.discount_of(_op(100000, {"value": 15, "unitType": "PERCENT"}))
    assert d["kind"] == "PERCENT"
    assert PR.list_for(98000, d) == 115300                        # 98,000 ÷ 0.85 = 115,294.1… → 10원 올림 115,300
    assert PR.buyer_of(115300, d) >= 98000                         # 손님 값이 맞춘가 아래로 안 내려감
    up = Up(_op(100000, {"value": 15, "unitType": "PERCENT"}))
    r = PR._set_price(up, "1", 98000, up_only=True, expect={"salePrice": 100000, "statusType": "SALE"}, buyer_plan=85000)
    assert up.sent == [{"salePrice": 115300}] and r["sent_price"] == 115300


def test_discount_changed_after_plan_is_skipped():
    # 목록 때 할인 21,000원(손님 89,400) → 지금 할인 30,000원(손님 80,400): 안 보냄
    up = Up(_op(110400, {"value": 30000, "unitType": "WON"}))
    r = PR._set_price(up, "1", 98000, up_only=True, expect={"salePrice": 110400, "statusType": "SALE"}, buyer_plan=89400)
    assert up.sent == [] and r.get("skipped") and "즉시할인이 목록 만든 뒤 바뀜" in r["raw"]
    # 목록 때 할인 없음(손님 = 판매가) → 지금 할인이 생김: 안 보냄
    up = Up(_op(110400, {"value": 10000, "unitType": "WON"}))
    r = PR._set_price(up, "1", 120000, up_only=True, expect={"salePrice": 110400, "statusType": "SALE"}, buyer_plan=110400)
    assert up.sent == [] and r.get("skipped")
    # 목록 때 할인 있었는데 지금 꺼짐: 안 보냄
    up = Up(_op(110400))
    r = PR._set_price(up, "1", 98000, up_only=True, expect={"salePrice": 110400, "statusType": "SALE"}, buyer_plan=89400)
    assert up.sent == [] and r.get("skipped") and "지금 할인 없음" in r["raw"]


def test_pc_mobile_mismatch_and_unknown_unit_not_sent():
    up = Up(_op(110400, {"value": 21000, "unitType": "WON"}, {"value": 25000, "unitType": "WON"}))
    r = PR._set_price(up, "1", 98000, up_only=True, buyer_plan=89400)
    assert up.sent == [] and r.get("skipped") and "모바일" in r["raw"]
    assert PR.discount_of(_op(1000, {"value": 5, "unitType": "POINT"}))["kind"] == "odd"


def test_no_discount_row_unchanged_behaviour_and_up_only():
    up = Up(_op(50000))
    r = PR._set_price(up, "1", 56000, up_only=True, expect={"salePrice": 50000, "statusType": "SALE"}, buyer_plan=50000)
    assert up.sent == [{"salePrice": 56000}] and r["sent_price"] == 56000 and not r.get("discount")
    # 손님 값이 이미 맞춘가 이상이면 안 보냄(값 내리기 금지)
    up = Up(_op(130000, {"value": 21000, "unitType": "WON"}))
    r = PR._set_price(up, "1", 98000, up_only=True, buyer_plan=109000)
    assert up.sent == [] and r.get("skipped") and "손님 값 109,000원" in r["raw"]
    # 옛 목록(판매가 칸 없음) = buyer_plan None → 예전처럼 판매가를 맞춘가로
    assert PR._buyer_plan({"sale_price": 89400}) is None and PR._buyer_plan({"sale_price": 89400, "list_price": 110400}) == 89400


def test_discounted_rows_back_in_candidates(monkeypatch):
    from src.services import smartstore_relist as SR, row_drop as RD
    monkeypatch.setattr(PR, "done_rows", lambda store: [])
    monkeypatch.setattr(RD, "ids", lambda scope: set())
    monkeypatch.setattr(RD, "listing", lambda scope: [])
    base = {"cost_live": True, "exclude": ["margin_low"], "fit_up": 8600, "cost": 50, "currency": "USD"}
    plan = {"rows": [{**base, "origin_no": "o1", "channel_no": "c1", "sale_price": 89400, "list_price": 110400, "fit_price": 98000, "fit_pct": 9.6},
                     {**base, "origin_no": "o2", "channel_no": "c2", "sale_price": 50000, "list_price": 50000, "fit_price": 52000, "fit_pct": 4.0}],
            "room": None}
    c = PR.candidates("gocosmos", plan=plan)
    assert c["n"] == 2 and c["odd_n"] == 0
    row = [x for x in c["rows"] if x["channel_no"] == "c1"][0]
    assert "즉시할인" in row["disc"] and row["list_price"] == 110400
    assert [x for x in c["rows"] if x["channel_no"] == "c2"][0]["disc"] == ""


def test_first_verify_compares_sent_list_price():
    from src.services import first_verify as FV
    seen = {}
    orig = FV.check
    try:
        FV.check = lambda store, kind, t, up=None: seen.update(t) or {"ok": True, "line": ""}
        dn = [{"ok": True, "sent_price": 119000}]
        assert FV.first_halt("gocosmos", "price", {"origin_no": "1", "fit_price": 98000}, dn) == ""
        assert seen["fit_price"] == 119000
    finally:
        FV.check = orig
