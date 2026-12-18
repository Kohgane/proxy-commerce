"""감독 12-15 밤 ③ — 스마트스토어 수수료 진단(`ssfee` · 읽기만): 앱이 쓰는 값과 출처 · 실제 정산 수수료 · 다른 수수료율이면 판정 차이.

식은 그대로 두고(`src/price.py` 의 같은 함수) 수수료율만 바꿔 넣어 센다. 주문은 금액 칸만 읽는다.
"""
import pytest


class _Poller:
    """네이버 흉내 — 변경 내역(구분 없이)·상품주문 상세·주문의 상품주문 목록."""
    def __init__(self, rows, changed=None, by_order=None):
        self.rows, self.changed, self.by_order, self.paths, self.asked = rows, changed, by_order or {}, [], []

    def _api(self, method, path, data=None):
        self.paths.append(path)
        if "/orders/" in path:
            return {"data": self.by_order.get(path.split("/orders/")[1].split("/")[0], [])}
        first = sum(1 for p in self.paths if "last-changed-statuses" in p) == 1
        return {"data": {"lastChangeStatuses": (self.changed if first else [])}}

    def product_orders(self, ids):
        self.asked.append(list(ids))
        return [r for r in self.rows if str(r["productOrder"].get("productOrderId")) in set(ids)]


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
                                "expectedSettlementAmount": 94370, "productOrderStatus": "PURCHASE_DECIDED", "productOrderId": "2026121012345678", "productId": "13503623993",
                                "shippingAddress": {"name": "손님"}}, "order": {"ordererName": "손님", "paymentDate": "2026-12-09T10:00:00+09:00"}},
              {"productOrder": {"totalPaymentAmount": 50000, "productOrderStatus": "PAYED", "productOrderId": "2026121100000001"}},
              {"productOrder": {"totalPaymentAmount": 200000, "paymentCommission": 7260, "expectedSettlementAmount": 192740,
                                "productOrderStatus": "DELIVERED", "productOrderId": "2026120999999999"}}]
    changed = [{"productOrderId": "2026121012345678", "lastChangedType": "PURCHASE_DECIDED", "productOrderStatus": "PURCHASE_DECIDED"},
               {"productOrderId": "2026121100000001", "lastChangedType": "PAYED", "productOrderStatus": "PAYED"}]
    poller = _Poller(orders, changed, {"2026120982721141": ["2026120999999999"]})
    monkeypatch.setattr(SM, "plan", lambda store: plan)
    monkeypatch.setattr(SM, "done_rows", lambda store: done)
    monkeypatch.setattr(SO, "_poller", lambda store: poller)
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


def test_settlement_reads_every_kind_of_change_not_only_paid(diag):
    """12-15 판은 「결제완료로 바뀐 주문」만 물어 0건이었다 — 최종 변경 구분이 발송·구매확정으로 넘어간 주문도 읽는다."""
    s = diag()["정산"]
    assert s["변경_내역"] == 2 and s["최종_변경_구분"] == {"PURCHASE_DECIDED": 1, "PAYED": 1} and s["PAYED_로만_물으면"] == 1
    assert s["주문"] == 2 and s["수수료_칸_있는_주문"] == 1 and s["실제_수수료율"] == 5.63 and s["정산예정_기준_율"] == 5.63
    assert s["예"][0]["결제"] == 100000 and s["예"][0]["율"] == 5.63 and s["예"][0]["결제일"] == "2026-12-09"
    assert s["채널별_주문"] == {"13503623993": {"n": 1, "결제일": ["2026-12-09"], "상태": ["PURCHASE_DECIDED"]}}   # 어느 상품에 주문이 있었나
    flat = str(s)
    assert "손님" not in flat and "2026121012345678" not in flat      # 손님 칸·상품주문번호는 싣지 않는다


def test_an_order_number_given_directly_is_read_through_its_product_orders(diag):
    s = diag("gocosmos|6|2026-12-10|2|2026120982721141")["정산"]
    d = s["직접_조회"]
    assert d["물은_번호_수"] == 1 and d["상품주문번호로_읽힌_수"] == 0 and d["주문번호로_찾은_상품주문_수"] == 1
    assert d["읽힌_주문_상태"] == ["DELIVERED"]
    assert s["수수료_칸_있는_주문"] == 2 and s["결제_합"] == 300000 and s["실제_수수료율"] == 4.3
    assert "2026120982721141" not in str(s) and "2026120999999999" not in str(s)


def test_an_unknown_store_or_a_bad_number_is_refused(diag):
    assert "error" in diag("nostore|6") and "error" in diag("gocosmos|여섯")
