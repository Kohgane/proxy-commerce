from datetime import datetime, timezone
from decimal import Decimal

import pytest

from src.services import smartstore_relist as sr, ss_reregister as rr

JOB = {"store": "shop", "by_uid": "owner"}


class Market:
    def __init__(self):
        self.writes = []
        self.op = {"originProductNo": 1, "statusType": "SUSPENSION", "salePrice": 250000}

    def _api_request(self, method, path, data=None):
        if method == "GET":
            if "channel-products" in path:
                return {"originProduct": {"statusType": "SALE"}}
            return {"originProduct": self.op} if self.op else {"error": "offline"}
        self.writes.append((method, data))
        return {"originProductNo": 3, "smartstoreChannelProductNo": 4}


@pytest.fixture
def case(monkeypatch):
    row = dict(origin_no="1", channel_no="2", sale_price=250000, cost=100, currency="USD",
               ship_krw=12000, duty_krw=None, floor=15, cost_live=True)
    plan = {"at": datetime.now(timezone.utc).isoformat(), "rows": [row]}
    monkeypatch.setattr(sr, "plan", lambda store: plan)
    monkeypatch.setattr("src.services.ss_sale_margin.plan", lambda store: plan)
    monkeypatch.setattr("src.db.settings_pg.get_policy", lambda uid: {"policy": {}})
    monkeypatch.setattr("src.price.sell_fx_rates", lambda: (
        {"USDKRW": Decimal(1350), "JPYKRW": Decimal(9)}, {"USD": {"source": "live"}, "JPY": {"source": "live"}}))
    monkeypatch.setenv("MARKET_COMMISSION_PCT_SMARTSTORE", "6")
    monkeypatch.setattr(rr, "_fill_kc_exemption", lambda *a: False)
    return Market(), row, dict(origin_no="1", channel_no="2", sale_price=250000, status="SUSPENSION", to_id="7", name="test")


@pytest.mark.parametrize("mode", ["resume", "clone"])
@pytest.mark.parametrize("bad", ["legacy", "unverified", "discount", "cost", "ship", "loss", "margin", "changed", "wrong", "offline", "krw", "option", "policy", "fx", "ok"])
def test_writes_only_after_price_check(case, mode, bad, monkeypatch):
    up, row, t = case
    if bad == "legacy":
        del t["sale_price"]
    elif bad == "unverified":
        row["cost_live"] = False
    elif bad == "discount":
        up.op["customerBenefit"] = {"immediateDiscountPolicy": {"discountMethod": {"value": 50, "unitType": "PERCENT"}}}
        row["sale_price"] = t["sale_price"] = 125000
    elif bad in ("cost", "ship"):
        row["cost" if bad == "cost" else "ship_krw"] = None
    elif bad in ("loss", "margin"):
        row["cost"] = 180 if bad == "loss" else 125
    elif bad == "changed":
        up.op["salePrice"] -= 1000
    elif bad == "wrong":
        row["origin_no"] = "other"
    elif bad == "offline":
        up.op = None
    elif bad == "krw":
        row["currency"] = "KRW"
    elif bad == "option":
        up.op["detailAttribute"] = {"optionInfo": {"optionCombinations": [{"price": -50000}]}}
    elif bad == "policy":
        monkeypatch.setattr("src.db.settings_pg.get_policy", lambda uid: {"policy": {"margin": {"min_margin_guard_pct": 50}}})
    elif bad == "fx":
        monkeypatch.setattr("src.price.sell_fx_rates", lambda: ({}, {}))
    result = sr._checked_resume(up, t, JOB) if mode == "resume" else rr._go_one(up, t, {}, job=JOB)
    if bad == "ok":
        assert result["ok"] and [m for m, _ in up.writes] == ["PUT" if mode == "resume" else "POST"]
    else:
        assert not up.writes and (not result["ok"] or result.get("skipped"))


def test_discount_after_repricing_controls_clone_and_old_suspension(case, monkeypatch):
    monkeypatch.setattr(sr, "plan", lambda store: {})  # 판매중 원가는 판매중 목록에서만 읽는다
    up, row, t = case
    up.op["statusType"] = t["status"] = "SALE"
    up.op["customerBenefit"] = {"immediateDiscountPolicy": {"discountMethod": {"value": 50000, "unitType": "WON"}}}
    row["sale_price"] = t["sale_price"] = 200000
    t["fit_price"] = 210000
    assert rr._go_one(up, t, {}, job=JOB)["skipped"] and not up.writes
    t["fit_price"] = 300000
    assert rr._go_one(up, t, {}, job=JOB)["ok"]
    assert [m for m, _ in up.writes] == ["POST", "PUT"]
    assert up.writes[0][1]["originProduct"]["salePrice"] == 300000


@pytest.mark.parametrize("mode", ["resume", "clone"])
def test_hold_does_not_stop_next_safe_item(case, mode, monkeypatch):
    import time
    from src.services import first_verify
    up, row, t = case
    rec = dict(JOB, targets=[dict(t, channel_no="unknown"), t], done=[], want6={}, total=2)
    if mode == "resume":
        monkeypatch.setattr(sr, "run_state", lambda store: rec)
        monkeypatch.setattr(sr, "_state_set", lambda *a: None)
        monkeypatch.setattr(sr, "_finish", lambda store, cur, up: cur)
        monkeypatch.setattr(first_verify, "first_halt", lambda *a, **kw: "")
        sr._run_step("key", rec, time.time() + 5, up=up)
    else:
        monkeypatch.setattr(rr._st(), "state_get", lambda key: rec)
        monkeypatch.setattr(rr._st(), "state_set", lambda *a: None)
        monkeypatch.setattr(rr, "_finish", lambda cur: cur)
        rr._step("key", rec, time.time() + 5, up=up)
    assert [x["skipped"] for x in rec["done"]] == [True, False]
    assert rec["done"][1]["ok"] and len(up.writes) == 1
