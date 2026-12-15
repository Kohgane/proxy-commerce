"""감독 12-15 밤 ③ — 스마트스토어 수수료 진단(`ssfee` · 읽기만): 앱이 쓰는 값과 출처 · 실제 정산 수수료 · 다른 수수료율이면 판정 차이.

식은 그대로 두고(`src/price.py` 의 같은 함수) 수수료율만 바꿔 넣어 센다. 주문은 금액 칸만 읽는다.
"""
import pytest


class _Poller:
    def __init__(self, rows):
        self.rows, self.asked = rows, 0

    def changed_product_order_ids(self, since, until):
        self.asked += 1
        return ["x"] if self.asked == 1 else []

    def product_orders(self, ids):
        return self.rows


@pytest.fixture
def diag(monkeypatch):
    from src import price as PR
    from src.services import diag_export as D, ss_orders as SO, ss_sale_margin as SM
    monkeypatch.setenv("MARKET_COMMISSION_PCT_SMARTSTORE", "15")
    monkeypatch.setenv("LOSS_RAISE_MARGIN_PCT", "27")
    monkeypatch.setattr(PR, "policy_landed_cost_krw", lambda c, cur, ship, duty_krw=None, fx_rates=None: float(c) * 1000 + float(ship))
    monkeypatch.setattr(PR, "landed_cost_krw", lambda c, cur, **k: float(c) * 1000 + 12000)
    plan = {"rows": [
        {"channel_no": "A1", "name": "손해가 수수료 때문인 줄", "sale_price": 100000, "cost": 80, "currency": "USD", "ship_krw": 8000},   # 15% → -6% · 6% → +3%
        {"channel_no": "A2", "name": "어느 쪽이든 손해", "sale_price": 100000, "cost": 95, "currency": "USD", "ship_krw": 8000},
        {"channel_no": "A3", "name": "어느 쪽이든 남는 줄", "sale_price": 100000, "cost": 40, "currency": "USD", "ship_krw": 8000},
        {"channel_no": "A4", "name": "운임 못 잰 줄", "sale_price": 100000, "cost": 80, "currency": "USD", "ship_krw": None},
        {"channel_no": "A5", "name": "원가 없는 줄", "sale_price": 100000, "cost": None, "ship_krw": None},
        {"channel_no": "A6", "name": "중복 줄", "sale_price": 100000, "cost": 95, "currency": "USD", "ship_krw": 8000, "dup_of": "A2"}]}
    done = [{"channel_no": "B1", "mode": "price", "at": "2026-12-10T06:00:00+00:00", "sale_price": 100000, "cost": 75, "currency": "USD"},      # 15% → -5 · 6% → +4
            {"channel_no": "B2", "mode": "price_big", "at": "2026-12-10T06:10:00+00:00", "sale_price": 100000, "cost": 90, "currency": "USD"},  # 둘 다 손해
            {"channel_no": "B3", "mode": "price", "at": "2026-12-10T06:20:00+00:00", "sale_price": 100000, "cost": 50, "currency": "USD"},      # 6% → 29%
            {"channel_no": "B4", "mode": "price", "at": "2026-12-10T06:30:00+00:00", "sale_price": 100000, "cost": None},
            {"channel_no": "B5", "mode": "price", "at": "2026-12-11T06:00:00+00:00", "sale_price": 100000, "cost": 75, "currency": "USD"},      # 다른 날
            {"channel_no": "B6", "mode": "soldout", "at": "2026-12-10T07:00:00+00:00", "sale_price": 100000, "cost": 75, "currency": "USD"}]
    orders = [{"productOrder": {"totalPaymentAmount": 100000, "paymentCommission": 3630, "knowledgeShoppingSellingInterlockCommission": 2000,
                                "expectedSettlementAmount": 94370, "productOrderStatus": "PAYED", "productOrderId": "2026121012345678",
                                "shippingAddress": {"name": "손님"}}, "order": {"ordererName": "손님"}},
              {"productOrder": {"totalPaymentAmount": 50000, "productOrderStatus": "PAYED"}}]
    monkeypatch.setattr(SM, "plan", lambda store: plan)
    monkeypatch.setattr(SM, "done_rows", lambda store: done)
    monkeypatch.setattr(SO, "_poller", lambda store: _Poller(orders))
    return lambda arg="gocosmos|6|2026-12-10|2": D.build("ssfee", arg)


def test_it_names_the_rate_the_app_uses_and_where_it_comes_from(diag):
    r = diag()
    assert r["앱이_쓰는_값"] == 15.0 and "MARKET_COMMISSION_PCT_SMARTSTORE" in r["출처"] and r["대조_수수료"] == 6.0


def test_rows_with_measured_shipping_are_counted_at_both_rates_with_the_same_formula(diag):
    g = diag()["판정_차이"]["운임_잰_줄"]
    assert g["줄"] == 3                                              # 원가 없는 줄 · 중복 줄 · 운임 못 잰 줄은 여기 안 든다
    assert g["손해_지금"] == 2 and g["손해_대조"] == 1 and g["지금만_손해"] == 1
    assert [x["channel_no"] for x in g["지금만_손해_예"]] == ["A1"]
    assert g["지금만_손해_예"][0]["마진_지금"] < 0 <= g["지금만_손해_예"][0]["마진_대조"]
    assert g["27값_합_지금"] > g["27값_합_대조"] > 0                    # 손해 줄이 줄고, 같은 줄도 27% 값이 낮아진다


def test_rows_without_measured_shipping_are_kept_apart(diag):
    d = diag()["판정_차이"]
    assert d["운임_못_잰_줄(예전_식)"]["줄"] == 1 and d["원가_있는_줄"] == 4 and d["판매중_판정_줄"] == 5


def test_rows_raised_that_day_are_recounted_at_the_other_rate(diag):
    z = diag()["그날_올린_줄"]
    assert z["올린_줄"] == 4 and z["원가_없어_못_센_줄"] == 1 and z["셈한_줄"] == 3
    assert z["그때_손해(지금_수수료)"] == 2 and z["대조로도_손해"] == 1 and z["대조로는_손해_아님"] == 2 and z["대조로_마진_25_이상"] == 1


def test_settlement_reads_amount_cells_only(diag):
    s = diag()["정산"]
    assert s["주문"] == 2 and s["수수료_칸_있는_주문"] == 1 and s["실제_수수료율"] == 5.63
    assert s["예"][0]["결제"] == 100000 and s["예"][0]["율"] == 5.63
    flat = str(s)
    assert "손님" not in flat and "2026121012345678" not in flat      # 손님 칸·상품주문번호는 싣지 않는다


def test_an_unknown_store_or_a_bad_number_is_refused(diag):
    assert "error" in diag("nostore|6") and "error" in diag("gocosmos|여섯")
