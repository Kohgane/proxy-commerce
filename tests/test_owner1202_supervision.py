"""오너 12-02 감독 계약."""
from datetime import datetime, timezone

import pytest


@pytest.fixture
def state(monkeypatch):
    from src.db import image_translate_queue_pg as st
    s = {}
    monkeypatch.setattr(st, "state_get", lambda k: s.get(k))
    monkeypatch.setattr(st, "state_set", lambda k, v: s.__setitem__(k, v))
    return s


BOOK = [{"id": "111", "name": "출고지", "overseas": False}, {"id": "999", "name": "해외출고지", "overseas": True}]
GO_SALE = {"deliveryType": "DELIVERY", "deliveryCompany": "CJGLS", "returnDeliveryFee": 30000, "exchangeDeliveryFee": 50000,
           "businessCustomsClearanceSaleYn": None}


def _census(state, store, rows):
    from src.services import ss_address_audit as A
    state[A.census_key(store)] = {"state": "done", "finished_at": datetime.now(timezone.utc).isoformat(), "book": BOOK, "targets": rows}


def _t(s, o, sh, dv):
    return {"s": s, "o": o, "c": "c" + o, "n": "상품" + o, "k": "", "g": "생활/건강>생활용품", "sh": sh, "rt": "222", "dv": dict(dv)}


# ── 1. 맞출 값 = 판매중 해외 출고지 값 · 돈 칸은 낮추지 않음 ────────────────────────────

def test_want_for_never_lowers_fees_and_keeps_unknown_fields():
    from src.services import ss_ship_switch as SW
    base = {"shippingAddressId": 999, **GO_SALE}
    low = {"shippingAddressId": 999, "deliveryType": "DELIVERY", "deliveryCompany": "CJGLS", "returnDeliveryFee": 5000,
           "exchangeDeliveryFee": 10000, "businessCustomsClearanceSaleYn": None}
    w = SW.want_for(low, base)
    assert (w["returnDeliveryFee"], w["exchangeDeliveryFee"]) == (30000, 50000)                    # 5,000·10,000 → 올림
    hi = {**low, "returnDeliveryFee": 30000, "exchangeDeliveryFee": 60000}
    assert SW.want_for(hi, base)["exchangeDeliveryFee"] == 60000                                     # 더 높은 값은 그대로
    direct = {**low, "deliveryType": "DIRECT", "deliveryCompany": None, "returnDeliveryFee": 50000,
              "exchangeDeliveryFee": 100000, "businessCustomsClearanceSaleYn": False}
    wd = SW.want_for(direct, base)
    assert wd["deliveryType"] == "DELIVERY" and wd["deliveryCompany"] == "CJGLS"
    assert (wd["returnDeliveryFee"], wd["exchangeDeliveryFee"]) == (50000, 100000)
    assert wd["businessCustomsClearanceSaleYn"] is False                                             # 기준에 값 없음 → 그 줄 값


def test_chezgoga_plan_uses_gocosmos_sale_values_and_summarizes_fee_changes(state):
    from src.services import ss_ship_switch as SW
    low = {**GO_SALE, "returnDeliveryFee": 5000, "exchangeDeliveryFee": 10000}
    # 셰고가: 해외 출고지 줄은 전부 판매중지(최빈값 5,000·10,000) · 판매중 국내 줄 3
    _census(state, "chezgoga", [_t("SUSPENSION", f"s{i}", "999", low) for i in range(5)] +
            [_t("SALE", "a", "111", {**GO_SALE, "returnDeliveryFee": 25000, "exchangeDeliveryFee": 50000}),
             _t("SALE", "b", "111", {**GO_SALE, "returnDeliveryFee": 40000, "exchangeDeliveryFee": 80000}),
             _t("SALE", "c", "111", {**GO_SALE})])
    _census(state, "gocosmos", [_t("SALE", "g1", "999", GO_SALE), _t("SALE", "g2", "999", GO_SALE),
                                _t("SALE", "g3", "999", {**GO_SALE, "deliveryType": "DIRECT", "deliveryCompany": None,
                                                         "returnDeliveryFee": 50000, "exchangeDeliveryFee": 100000})])
    p = SW.build_plan("chezgoga")
    assert p["ok"] and p["want_from"] == "gocosmos" and p["want_from_n"] == 3
    assert p["store_mode"]["returnDeliveryFee"] == 5000                                              # 셰고가 자기 최빈값은 기록만
    assert p["want"]["returnDeliveryFee"] == 30000 and p["want"]["exchangeDeliveryFee"] == 50000
    by = {r["origin_no"]: r["want"] for r in p["targets"]}
    assert (by["a"]["returnDeliveryFee"], by["a"]["exchangeDeliveryFee"]) == (30000, 50000)
    assert (by["b"]["returnDeliveryFee"], by["b"]["exchangeDeliveryFee"]) == (40000, 80000)          # 높은 줄은 그대로
    fc = p["fee_change"]
    assert fc == {"n": 3, "return_up": 1, "exchange_up": 0, "kept_higher": 1, "fee_same": 2}


def test_resume_raises_overseas_rows_fees_and_leaves_domestic_stock_rows(state, monkeypatch):
    from src.services import smartstore_relist as SR
    from src.services import ss_ship_switch as SW
    base = {"shippingAddressId": 999, **GO_SALE}
    sent = []

    class Up:
        def __init__(self, sid, ret, exc):
            self.op = {"deliveryInfo": {"deliveryType": "DELIVERY", "deliveryCompany": "CJGLS",
                                        "claimDeliveryInfo": {"shippingAddressId": sid, "returnDeliveryFee": ret, "exchangeDeliveryFee": exc}}}

        def _modify_origin(self, no, mutate):
            ch = mutate(self.op)
            sent.append(ch)
            return {"success": True, "before": self.op} if ch else {"unchanged": True, "before": self.op}

        def _api_request(self, m, path, data=None):
            return {}
    assert SR._resume_one(Up(999, 5000, 10000), "o1", "", base)["ok"]
    cl = sent[-1]["deliveryInfo"]["claimDeliveryInfo"]
    assert (cl["returnDeliveryFee"], cl["exchangeDeliveryFee"]) == (30000, 50000)                     # 750줄 무리 → 올림
    assert SR._resume_one(Up(999, 30000, 60000), "o2", "", base)["ok"]
    assert sent[-1] is None                                                                           # 30,000·60,000 = 이미 맞음(높은 값 그대로 · 안 보냄)
    assert SR._resume_one(Up(111, 2500, 5000), "o3", "", base)["ok"]
    assert sent[-1] is None                                                                           # 국내 출고지 줄은 안 건드림
    sw = SW._switch_one(Up(111, 25000, 50000), "o4", {**base, "shippingAddressId": 999}, floor=True)
    assert sw["ok"] and sw["want"]["shippingAddressId"] == 999 and sw["want"]["returnDeliveryFee"] == 30000
