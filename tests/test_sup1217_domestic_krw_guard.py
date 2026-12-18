"""원화 원가는 국내 마진 기준이 정해질 때까지 확인 보류(저장된 옛 판정 포함)."""
from unittest.mock import Mock

import pytest

from src.services import cp_sale_fix as CP, diag_export as D, smartstore_relist as SR
from src.services import ss_price_relist as PR, ss_sale_margin as SM


@pytest.fixture(autouse=True)
def state(monkeypatch):
    from src.db import image_translate_queue_pg as st
    data = {}
    monkeypatch.setattr(st, "state_get", data.get)
    monkeypatch.setattr(st, "state_set", data.__setitem__)
    return data


def old_row(**changes):
    return dict({"origin_no": "o1", "channel_no": "1", "name": "누누", "stock": 4, "cost": 95000,
                 "currency": "KRW", "cost_live": True, "ship_krw": 3500, "ship_note": "해외배송 3,500원",
                 "sale_price": 100000, "margin": -8, "below": True, "neg": True, "exclude": ["margin_low"],
                 "fit_price": 148000, "fit_up": 48000, "fit_pct": 48, "send_price": 148000, "modified": "2026-12-01T00:00:00"}, **changes)


def assert_held(row):
    assert row["below"] is row["neg"] is False
    assert all(row.get(k) is None for k in ("margin", "fit_price", "fit_up", "fit_pct", "send_price"))
    assert "원화 원가(국내 가게)" in row["odd"] and "확인 필요" in row["cost_note"]
    assert "해외배송" not in row["ship_note"] and not row.get("ship_unknown")


@pytest.mark.parametrize("live", [True, False])
@pytest.mark.parametrize("ship", [3500, None])
def test_build_plan_domestic_never_uses_import_formula(monkeypatch, ship, live):
    from src import price
    from src.seller_console import smartstore_routing as routing
    from src.services import relist_ledger as ledger

    for name in ("policy_landed_cost_krw", "landed_cost_krw", "calc_sell_price", "policy_sell_price"):
        monkeypatch.setattr(price, name, lambda *a, **kw: pytest.fail("원화 원가에 해외식 적용"))
    monkeypatch.setattr(SR, "_ours_index", lambda store: {})
    monkeypatch.setattr(SR, "_sales_index", lambda ours: {})
    monkeypatch.setattr(SR, "_rules", lambda: ([], []))
    monkeypatch.setattr(SR, "rereg_channels", lambda store: {})
    monkeypatch.setattr(routing, "rules", lambda: {})
    led = {"src": "소싱처 실측" if live else "장부", "cost": 95000, "currency": "KRW", "ship_krw": ship}
    monkeypatch.setattr(ledger, "index", lambda store: {"ch:1": {"shop": led}})
    raw = {"channel_no": "1", "origin_no": "o1", "name": "누누", "category": "", "sale_price": 100000, "stock": 4}
    j = SR._judge_row(raw, None, {}, [], [], [], led)
    assert j["exclude"] == ["domestic_krw"] and j["policy_price"] is j["loss_price"] is None
    p = SM.build_plan("gocosmos", fetched={"ok": True, "rows": [raw]})
    row, = p["rows"]
    assert_held(row)
    assert row["cost_live"] is live and row["cost"] == 95000 and row["ship_krw"] == ship
    assert p["domestic_krw"] == 1 and p["measured"] == int(live)
    assert all(p[k] == 0 for k in ("below", "neg", "below_live", "neg_live", "below_sure", "neg_sure", "ship_known", "ship_unknown"))
    assert "원화" in SM.held([row])[0]["why"]
    assert not any(SM.targets("gocosmos", mode, p=p) for mode in ("price", "price_big", "suspect"))
    assert PR.candidates("gocosmos", plan={"rows": [j]})["total"] == 0
    led["conflict"] = "사진 불일치"
    row, = SM.build_plan("gocosmos", fetched={"ok": True, "rows": [raw]})["rows"]
    assert row["conflict"] and row["odd"].count("사진 불일치") == 1 and "원화 원가" in row["odd"]


@pytest.mark.parametrize("pct", [12, 30, 48])
@pytest.mark.parametrize("live", [True, False])
def test_old_plan_and_explicit_targets_cannot_bypass_guard(state, pct, live):
    x = old_row(fit_pct=pct, cost_live=live, currency=" krw ")
    assert "원화" in SM.odd_reason(x)
    assert_held(SM.apply_ship_rule(dict(x), {"ship_krw": 3500, "loss_price": 148000}))
    p = {"rows": [x], "neg": 1, "below": 1}
    state[SM.PLAN_KEY.format("x")] = p
    assert_held(SM.plan("x")["rows"][0])
    assert x["neg"] and SM.plan("x")["neg"] == SM.summary([x])["below"] == 0
    assert SM.daily_counts("x", p)["neg"] == 0 and SM.auto_targets("x", p=p) == []
    for mode in ("price", "price_big", "suspect"):
        assert SM.targets("x", mode, p=p) == []
        assert SM._go_one(None, mode, x)["skipped"]
    assert not SM.targets("x", "suspect", p={"rows": [dict(x, odd="변형 모름", check="묶음")]})
    assert PR._go_one(None, x, {})["skipped"]
    foreign = old_row(channel_no="2", origin_no="o2", currency="USD", fit_pct=pct)
    c = PR.candidates("x", plan={"rows": [x, foreign], "room": 1})
    assert c["total"] == c["n"] == 1 and c["rows"] == c["all_rows"] and c["rows"][0]["channel_no"] == "2"
    assert c["odd"][0]["fit_pct"] is None and "원화" in c["odd"][0]["why"]


def test_fee_diagnostic_does_not_recalculate_krw(monkeypatch):
    from src import price
    from src.services import ss_orders
    monkeypatch.setenv("MARKET_COMMISSION_PCT_SMARTSTORE", "15")
    monkeypatch.setattr(ss_orders, "_poller", lambda store: Mock(_api=Mock(return_value={})))
    monkeypatch.setattr(SM, "plan", lambda store: {"rows": [old_row(), old_row(ship_krw=None)]})
    monkeypatch.setattr(SM, "done_rows", lambda store: [old_row(mode="price", at="2026-12-10")])
    for name in ("policy_landed_cost_krw", "landed_cost_krw"):
        monkeypatch.setattr(price, name, lambda *a, **kw: pytest.fail("원화 재계산"))
    result = D._ssfee("gocosmos|6|2026-12-10|1")
    assert result["판정_차이"]["원가_있는_줄"] == result["그날_올린_줄"]["셈한_줄"] == 0
    assert not D.fit_hist([old_row()])["live"]


@pytest.mark.parametrize("key", ["cur", "currency"])
def test_cp_import_and_old_queue(key):
    x = {"vid": "123", "sale": 100000, "fit": 120000, "src": True, "neg": True, key: "KRW"}
    assert CP._clean(x) is None
    assert CP.targets("gogane", p={"rows": [x]}) == []
    assert CP._go_one(None, x)["skipped"]


def test_admin_shows_hold_instead_of_old_loss_or_missing_percent(state, flask_client, monkeypatch):
    from src.seller_console import views
    monkeypatch.setattr(views, "_is_admin_user", lambda: True)
    state[SM.PLAN_KEY.format("gocosmos")] = {"ok": True, "rows": [old_row()], "neg": 1, "below": 1}
    state[SR._PLAN_KEY.format("gocosmos")] = {
        "ok": True, "at": "A", "room": 1, "limit": 1000, "now_count": 1,
        "rows": [old_row(action="skip", exclude_detail=["-8% < 25%"], modified="")]}
    p = SR.plan("gocosmos")
    assert p["fit"]["n"] == 0 and p["by_reason"] == {"domestic_krw": 1}
    assert p["rows"][0]["margin"] is p["rows"][0]["fit_price"] is None
    response = flask_client.get("/seller/admin/smartstore-relist?store=gocosmos", headers={"Accept": "text/html"})
    html = response.get_data(as_text=True)
    assert response.status_code == 200 and "확인 필요 — 원화 원가(국내 가게)" in html
    assert 'data-role="rl-sale-held"' in html and 'data-role="rl-price-odd"' in html
    assert "인상 None%" not in html and "인상 48%" not in html and "해외배송 3,500원" not in html


def test_reregister_does_not_copy_a_legacy_krw_raise(monkeypatch):
    from src.services import durable_job, ss_reregister as RR
    monkeypatch.setattr(SR, "plan", lambda store: {"rows": [old_row()]})
    monkeypatch.setattr(SR, "authority", lambda store: {})
    monkeypatch.setattr(durable_job, "status", lambda key: {})
    begin = Mock()
    monkeypatch.setattr(durable_job, "begin", begin)
    r = old_row(now="보드게임", to_id="2", to_path="디지털/가전>카메라", status="SUSPENSION")
    p = RR.build_plan("gocosmos", catfix={"ok": True, "redo": [r]}, sales={})
    assert p["rows"][0]["fit_price"] is None
    monkeypatch.setattr(RR, "plan", lambda store: {"rows": [dict(r, verdict="다시 등록 후보")]})
    assert RR.start("gocosmos", 1, "test")["ok"]
    assert begin.call_args.args[2]["targets"][0]["fit_price"] is None


def test_reregister_step_clears_legacy_krw_fit_price_on_resume(state, monkeypatch):
    from src.services import ss_reregister as RR
    monkeypatch.setattr(SR, "plan", lambda store: {"rows": [old_row(channel_no="1")]})
    seen = []
    monkeypatch.setitem(RR._RUNNER, "gocosmos", lambda t: seen.append(dict(t)) or {"ok": True})
    try:
        key = RR.RUN_KEY.format("gocosmos")
        rec = {"store": "gocosmos", "state": "running", "want6": {}, "done": [],
               "targets": [{"origin_no": "o1", "channel_no": "1", "name": "누누", "to_id": "2", "fit_price": 148000}]}
        state[key] = dict(rec)
        RR._step(key, rec, 9e18)
        assert seen[0]["fit_price"] is None
    finally:
        RR._RUNNER.pop("gocosmos", None)


def test_non_price_rules_and_ui_dedupe_and_held_order(state, flask_client, monkeypatch):
    from src.seller_console import views
    monkeypatch.setattr(views, "_is_admin_user", lambda: True)
    krw_rows = [
        old_row(channel_no="10", src_state="soldout", stock=3),
        old_row(channel_no="11", src_state="gone", stock=3),
        old_row(channel_no="12", dup_of="99", stock=3),
        old_row(channel_no="13", conflict="사진 불일치", stock=3),
    ]
    p = {"rows": [apply for apply in (SM.apply_ship_rule(dict(r), r) for r in krw_rows)]}
    assert [x["channel_no"] for x in SM.targets("gocosmos", "soldout", p=p)] == ["10"]
    assert [x["channel_no"] for x in SM.targets("gocosmos", "free", p=p)] == ["11", "12"]
    assert [x["channel_no"] for x in SM.targets("gocosmos", "confirm", p=p)] == ["13"]
    assert "사진 불일치" in p["rows"][3]["odd"]

    # 외화 보류가 국내 원화 보류보다 먼저 노출되어야 앞 20건에서 밀리지 않는다.
    fx_hold = old_row(channel_no="20", currency="USD", odd="변형 모름", below=True, neg=True)
    held = SM.held([old_row(channel_no="1", currency="KRW"), fx_hold])
    assert [h["channel_no"] for h in held] == ["20", "1"]

    # 옛 action="on" 원화 줄도 owner_ok가 아니면 skip으로 내려가고, 템플릿에 사유 문구가 중복되지 않는다.
    state[SR._PLAN_KEY.format("gocosmos")] = {
        "ok": True, "at": "A", "room": 1, "limit": 1000, "now_count": 1,
        "rows": [
            old_row(channel_no="1", action="on", owner_ok=False, exclude=[], exclude_detail=[]),
            old_row(channel_no="2", action="on", owner_ok=True, exclude=[], exclude_detail=[]),
        ]}
    sp = SR.plan("gocosmos")
    assert sp["rows"][0]["action"] == "skip" and sp["rows"][0]["exclude"] == ["domestic_krw"]
    assert sp["rows"][1]["action"] == "on"
    html = flask_client.get("/seller/admin/smartstore-relist?store=gocosmos", headers={"Accept": "text/html"}).get_data(as_text=True)
    assert "확인 필요 — 원화 원가(국내 가게) — 확인 필요" not in html


def _relist(*rows, **kw):
    return dict({"ok": True, "at": "A", "room": 5, "limit": 1000, "now_count": 1, "rows": list(rows)}, **kw)


def _on(no, **kw):
    return old_row(**dict(dict(origin_no="o" + no, channel_no=no, action="on", exclude=[], exclude_detail=[], ship="domestic", margin=30, fit_price=None,
                               owner_ok=False), **kw))


def test_locked_store_button_count_matches_after_old_krw_row_is_held(state, monkeypatch):
    from src.services import durable_job
    begin = Mock(return_value={"started": True})
    monkeypatch.setattr(durable_job, "begin", begin)
    monkeypatch.setattr(SR, "authority", lambda store: {"locked": True, "line": "권한 잠김"})
    state[SR._PLAN_KEY.format("chezgoga")] = _relist(_on("1"), _on("2", currency="USD"), _on("3", currency="USD", cost_live=False),
                                                     on=3, on_now=3, on_after_auth=0, on_switch=0, on_unmeasured=1)
    p = SR.plan("chezgoga")
    assert (p["on"], p["on_now"], p["on_after_auth"], p["on_unmeasured"]) == (2, 2, 0, 1)
    assert SR.start("chezgoga", p["on_now"], "test").get("ok")


@pytest.mark.parametrize("legacy", [False, True])
def test_owner_approved_krw_row_survives_drop_and_undo(state, legacy):
    key = SR._PLAN_KEY.format("gocosmos")
    state[key] = _relist(old_row(action="skip", exclude=["domestic_krw"], exclude_detail=[""], margin=None, fit_price=None))
    assert SR.owner_pick("gocosmos", ["1"])["moved"] == 1
    assert SR.owner_drop("gocosmos", ["1"], "plain")["ok"]
    if legacy:
        state[key]["rows"][0]["drop_prev"].pop("owner_ok")
    assert SR.owner_undrop("gocosmos", ["1"])["on"] == 1
    x = SR.plan("gocosmos")["rows"][0]
    assert x["action"] == "on" and x["owner_ok"] is True


def test_undo_of_auto_selected_krw_row_reports_it_as_held(state):
    state[SR._PLAN_KEY.format("gocosmos")] = _relist(
        _on("1", action="skip", exclude=["owner_drop"], exclude_detail=["x"], margin=None,
            drop_prev={"action": "on", "exclude": [], "exclude_detail": []}))
    assert SR.owner_undrop("gocosmos", ["1"])["on"] == 0
    assert SR.plan("gocosmos")["rows"][0]["exclude"] == ["domestic_krw"]


@pytest.mark.parametrize("relist_rows, fit_cur, want", [
    ([], None, None),                                              # 목록에 그 줄이 없음(반쪽 목록)
    ([{"channel_no": "1", "currency": ""}], None, None),           # 원가가 빠져 통화를 모름
    ([{"channel_no": "1", "currency": "KRW"}], "USD", None),       # 둘 중 하나라도 원화면 보류
    ([], "KRW", None),
    ([{"channel_no": "1", "currency": "USD"}], None, 148000),
    ([], "USD", 148000),                                           # 새 목록은 통화를 같이 적어 둔다
])
def test_reregister_uses_raised_price_only_when_cost_is_known_foreign(state, monkeypatch, relist_rows, fit_cur, want):
    from src.services import durable_job, ss_reregister as RR
    monkeypatch.setattr(SR, "plan", lambda store: {"rows": relist_rows})
    monkeypatch.setattr(SR, "authority", lambda store: {})
    monkeypatch.setattr(durable_job, "status", lambda key: {})
    begin = Mock()
    monkeypatch.setattr(durable_job, "begin", begin)
    t = {"origin_no": "o1", "channel_no": "1", "name": "상품", "to_id": "2", "status": "SUSPENSION", "fit_price": 148000, "fit_cur": fit_cur}
    monkeypatch.setattr(RR, "plan", lambda store: {"rows": [dict(t, verdict="다시 등록 후보")]})
    assert RR.start("gocosmos", 1, "test")["ok"]
    assert begin.call_args.args[2]["targets"][0]["fit_price"] == want
    seen = []
    monkeypatch.setitem(RR._RUNNER, "gocosmos", lambda x: seen.append(x) or {"ok": True})
    key = RR.RUN_KEY.format("gocosmos")
    rec = {"store": "gocosmos", "state": "running", "want6": {}, "done": [], "targets": [t]}
    state[key] = dict(rec)
    RR._step(key, rec, 9e18)
    assert seen[0]["fit_price"] == want


def test_reregister_plan_records_cost_currency(state, monkeypatch):
    from src.services import ss_reregister as RR
    usd = old_row(currency="USD", now="보드게임", to_id="2", to_path="디지털/가전>카메라", status="SUSPENSION")
    monkeypatch.setattr(SR, "plan", lambda store: {"rows": [usd]})
    r = RR.build_plan("gocosmos", catfix={"ok": True, "redo": [usd]}, sales={})["rows"][0]
    assert (r["fit_price"], r["fit_cur"]) == (148000, "USD")


def test_price_relist_lists_foreign_holds_before_domestic(state):
    rows = [old_row(origin_no=f"k{i}", channel_no=str(i)) for i in range(25)]
    usd = old_row(origin_no="u", channel_no="99", currency="USD", prev_currency="EUR", fit_pct=50)
    odd = PR.candidates("gocosmos", plan={"rows": rows + [usd]})["odd"]
    assert odd[0]["channel_no"] == "99" and len(odd) == 26
