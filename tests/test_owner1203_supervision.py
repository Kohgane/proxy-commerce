"""오너 12-03 감독 계약 — 판매중 값 맞추기 순서·30%↑ 검증·원가 의심 · 주문 기록 · 매일 실측 요약·재고 되살리기 · 오늘 누를 것."""
import time
from datetime import datetime, timedelta, timezone

import pytest


@pytest.fixture
def state(monkeypatch):
    from src.db import image_translate_queue_pg as st
    s = {}
    monkeypatch.setattr(st, "state_get", lambda k: s.get(k))
    monkeypatch.setattr(st, "state_set", lambda k, v: s.__setitem__(k, v))
    return s


@pytest.fixture
def no_bg(monkeypatch):
    from src.utils import bg_job
    monkeypatch.setattr(bg_job, "start", lambda name, fn: (True, {}))


def _row(c, *, margin, fit_pct, neg=None, odd="", check="", stock=5, cur="USD", src_state="", name="상품"):
    return {"origin_no": "o" + c, "channel_no": c, "name": name + c, "sale_price": 100000, "fit_price": int(100000 * (1 + fit_pct / 100)),
            "fit_up": int(100000 * fit_pct / 100), "fit_pct": fit_pct, "margin": margin, "floor": 25.0, "cost": 50.0, "currency": cur,
            "cost_src": "소싱처 실측(12-03)", "cost_live": True, "below": margin < 25, "neg": margin < 0 if neg is None else neg,
            "stock": stock, "src_state": src_state, "dup_of": "", "rereg": False, "odd": odd, "check": check}


# ── 1. 값 맞추기 순서 · 30%↑ 검증 · 원가 의심 ─────────────────────────────────────────

def test_probe_is_smallest_raise_then_neg_then_below_and_big_is_separate():
    from src.services import ss_sale_margin as SM
    rows = [_row("A", margin=10.0, fit_pct=20.0), _row("B", margin=-30.0, fit_pct=28.0), _row("C", margin=20.0, fit_pct=3.0),
            _row("D", margin=-5.0, fit_pct=25.0), _row("E", margin=-60.0, fit_pct=80.0), _row("F", margin=-70.0, fit_pct=90.0,
                                                                                         check="실측 상품이 묶음·세트(set of 2)")]
    p = {"rows": rows}
    assert [t["channel_no"] for t in SM.targets("x", "price", p=p)] == ["C", "B", "D", "A"]   # 1건 먼저 = 인상 최소 → 역마진 → 미달
    assert [t["channel_no"] for t in SM.targets("x", "price_big", p=p)] == ["E"]              # 30%↑ 검증 통과만 · 따로 누름
    held = {x["channel_no"]: x["why"] for x in SM.held(rows)}
    assert held == {"F": "실측 상품이 묶음·세트(set of 2)"}                                  # 검증 실패 = 실측 가격 이상(값 맞추기 안 함)


def test_suspect_takes_neg_rows_that_failed_check_but_not_krw_domestic():
    from src.services import ss_sale_margin as SM
    rows = [_row("F", margin=-70.0, fit_pct=90.0, check="실측 ÷ 장부 옛 원가 1.60배"),
            _row("G", margin=-40.0, fit_pct=10.0, odd="변형을 몰라 가장 비싼 변형 값으로 잼(묶음일 수 있음)"),
            _row("K", margin=-20.0, fit_pct=60.0, cur="KRW", odd="원화 원가(국내 가게) — 해외 배송식 마진이라 틀림",
                 check="원화 원가(국내 가게) — 해외 배송·관부가세를 붙인 마진이라 틀림"),
            _row("Z", margin=-40.0, fit_pct=10.0, odd="변형", stock=0),                          # 이미 재고 0
            _row("L", margin=10.0, fit_pct=10.0, odd="변형")]                                    # 역마진 아님
    sus = SM.targets("x", "suspect", p={"rows": rows})
    assert [t["channel_no"] for t in sus] == ["F", "G"]                                          # 원화 국내 가게(K)는 손해가 아니라 뺌
    assert "1.60배" in sus[0]["check"]


def test_suspect_go_sets_stock_zero_and_revert_restores():
    from src.services import ss_sale_margin as SM

    class Up:
        def __init__(self):
            self.op = {"stockQuantity": 4, "statusType": "SALE", "detailAttribute": {"optionInfo": {"optionCombinations": []}}}

        def _modify_origin(self, no, mutate):
            ch = mutate(self.op)
            if ch:
                self.op.update(ch)
            return {"success": True}
    up = Up()
    r = SM._go_one(up, "suspect", {"origin_no": "o1"})
    assert r["ok"] and up.op["stockQuantity"] == 0
    assert SM._revert_one(up, "suspect", {"origin_no": "o1", "before_stock": r["before_stock"]})["ok"] and up.op["stockQuantity"] == 4


def test_check_rule_bundle_krw_currency_ratio_variant():
    from src.services import ss_price_relist as PR
    base = {"name": "크리에이티브라이팅 조명", "currency": "USD", "price_ratio": 1.1, "cost_via": "값 하나", "prev_currency": "USD"}
    assert PR.odd_reasons(base) == []
    assert "묶음·세트" in " ".join(PR.odd_reasons(dict(base, src_title="Wall Aura - Set of 2")))
    assert "묶음·세트" in " ".join(PR.odd_reasons(dict(base, src_url="https://x.com/products/aura-2-pack")))
    assert PR.odd_reasons(dict(base, name="조명 2개 세트", src_title="Aura Set of 2")) == []          # 우리도 세트를 판다
    assert PR.odd_reasons(dict(base, src_title="Pro Full Kit")) == []                              # kit은 상품 이름(오탐 막음)
    assert "원화" in " ".join(PR.odd_reasons(dict(base, currency="KRW")))
    assert "통화가 바뀜" in " ".join(PR.odd_reasons(dict(base, prev_currency="EUR")))
    assert "1.60배" in " ".join(PR.odd_reasons(dict(base, price_ratio=1.6)))
    assert "가장 비싼 변형" in " ".join(PR.odd_reasons(dict(base, cost_via="shopify(… 변형 모름 — 최고 원가)")))


def test_sale_odd_reason_flags_krw_live_cost():
    from src.services import ss_sale_margin as SM
    assert "원화" in SM.odd_reason({"cost_live": True, "currency": "KRW", "cost_via": "값 하나"})
    assert SM.odd_reason({"cost_live": True, "currency": "USD", "cost_via": "값 하나"}) == ""


def test_ledger_keeps_source_title_and_find_merges_it():
    from src.services import relist_ledger as RL
    r = RL.clean_row({"channel_no": "13742940541", "url": "https://x.com/products/a", "title": "Aura Set of 2"})
    assert r["title"] == "Aura Set of 2"
    idx = {"ch:13742940541": {"소싱처 실측": {"channel_no": "13742940541", "cost": 139.95, "currency": "USD", "src": "소싱처 실측(12-02)"},
                              "소싱처 상품명": dict(r, src="소싱처 상품명")}}
    assert RL.find(idx, {"channel_no": "13742940541"})["title"] == "Aura Set of 2"


# ── 2. 주문 기록 — 손님 칸 0 · 채우기 · 판매 수 ─────────────────────────────────────

def _po(po, ch, qty=1, amt=10000, status="PAYED", paid="2026-06-01T10:00:00.0+09:00"):
    return {"order": {"orderId": "o" + po, "ordererName": "홍길동", "ordererTel": "010-0000-0000", "paymentDate": paid},
            "productOrder": {"productOrderId": po, "productId": ch, "originalProductId": "or" + ch, "quantity": qty,
                             "totalPaymentAmount": amt, "productOrderStatus": status, "shippingAddress": {"name": "홍길동", "baseAddress": "서울"},
                             "productName": "상품"}}


def test_orders_minimal_drops_customer_fields():
    from src.services import ss_orders as SO
    m = SO.minimal(_po("P1", "111", qty=2))
    assert set(m) == {"po", "ch", "origin", "qty", "amt", "paid", "status"}
    assert "홍길동" not in str(m) and "010" not in str(m) and "서울" not in str(m)


def test_orders_load_sold_index_skips_cancel_and_feeds_sales(state, monkeypatch):
    from src.services import ss_orders as SO
    assert SO.load("gocosmos", [_po("P1", "111", qty=2), _po("P2", "111"), _po("P3", "222", status="CANCELED")])["ok"]
    assert SO.load("gocosmos", [_po("P2", "111", status="RETURNED")])["total"] == 3                 # 같은 상품주문번호 = 새 상태가 이김
    assert SO.sold_index("gocosmos") == {"111": 2}
    assert not SO.load("nope", [])["ok"]
    from src.services import smartstore_relist as SR
    from src.seller_console.orders import sheets_adapter as SA
    monkeypatch.setattr(SA, "_order_backend", lambda: type("B", (), {"all_row_dicts": lambda self: []})())
    assert SR._sales_index({})["111"]["ss"] == 2


def test_orders_backfill_walks_24h_windows_and_sets_cover(state, no_bg, monkeypatch):
    from src.services import ss_orders as SO
    from src.services import durable_job as DJ
    calls = []

    class P:
        def changed_product_order_ids(self, a, b, **kw):
            calls.append((a, b))
            assert (b - a) <= timedelta(hours=24)
            return ["P%d" % len(calls)] if len(calls) == 2 else []

        def product_orders(self, ids):
            return [_po(ids[0], "333")]
    since = (datetime.now(timezone(timedelta(hours=9))) - timedelta(days=3)).date().isoformat()
    assert SO.start_backfill("chezgoga", since=since)["ok"]
    key = SO.RUN_KEY.format("chezgoga")
    rec = SO._step(key, DJ.get(key), time.time() + 5, poller=P())
    assert rec["state"] == "done" and len(calls) >= 3 and rec["n"] == 1
    c = SO.cover("chezgoga")
    assert c["from"] == since and c["n"] == 1


def test_orders_backfill_stops_with_raw_on_failure(state, no_bg):
    from src.services import ss_orders as SO
    from src.services import durable_job as DJ

    class P:
        def changed_product_order_ids(self, a, b, **kw):
            raise RuntimeError("403 GW.IP_NOT_ALLOWED")
    assert SO.start_backfill("gocosmos")["ok"]
    key = SO.RUN_KEY.format("gocosmos")
    rec = SO._step(key, DJ.get(key), time.time() + 5, poller=P())
    assert rec["state"] == "stopped" and "IP_NOT_ALLOWED" in rec["halt_raw"]


def test_rereg_cover_line_uses_app_order_record(state, monkeypatch):
    from src.services import ss_reregister as RR
    from src.services import ss_orders as SO
    yday = (datetime.now(timezone(timedelta(hours=9))) - timedelta(days=1)).date().isoformat()
    for s in ("chezgoga", "gocosmos"):
        state[SO.KEY.format(s)] = {"rows": {"P": {"po": "P", "ch": "1", "qty": 1, "paid": "2026-06-01T10:00:00.0+09:00"}},
                                   "cover": {"from": "2026-05-17", "to": yday}}
    oc = RR.orders_cover()
    assert oc["covers"] and oc["src"] == "ss_orders" and "덮어요" in oc["line"]
    # 12-03 실측: 창을 다 돌았어도 30일 넘은 주문이 0건이면(API가 지난 기간을 안 줌) 덮음 인정 안 함
    for s in ("chezgoga", "gocosmos"):
        state[SO.KEY.format(s)]["rows"] = {"P": {"po": "P", "ch": "1", "qty": 1, "paid": yday + "T10:00:00.0+09:00"}}
    oc = RR.orders_cover()
    assert not oc["covers"] and "미확인" in oc["line"] and "지난 기간" in oc["line"]


# ── 3. 매일 실측 — 하루 한 통 · 재고 되살리기 · 끊김 감시 ───────────────────────────────

def test_restock_targets_and_run_restores_before_stock(state, no_bg):
    from src.services import ss_sale_margin as SM
    from src.services import durable_job as DJ
    state[SM.DONE_KEY.format("gocosmos")] = {"rows": [
        {"mode": "soldout", "channel_no": "S1", "origin_no": "oS1", "name": "a", "before_stock": {"stock": 7, "combos": {}}, "ok": True},
        {"mode": "soldout", "channel_no": "S2", "origin_no": "oS2", "name": "b", "before_stock": {"stock": 3, "combos": {}}, "ok": True}]}
    state[SM.PLAN_KEY.format("gocosmos")] = {"rows": [dict(_row("S1", margin=30, fit_pct=0), stock=0, src_state="ok"),
                                                      dict(_row("S2", margin=30, fit_pct=0), stock=0, src_state="soldout")]}
    t = SM.restock_targets("gocosmos")
    assert [x["channel_no"] for x in t] == ["S1"]
    got = []
    assert SM.start("gocosmos", "restock", 1, "o", runner=lambda x: got.append(x) or {"ok": True})["ok"]
    key = SM.RUN_KEY.format("gocosmos")
    rec = SM._step(key, DJ.get(key), time.time() + 5)
    assert rec["state"] == "done" and got[0]["before_stock"]["stock"] == 7
    assert SM.restock_targets("gocosmos") == []                                                  # 되살린 줄은 다시 안 나옴
    assert [d["reverted"] for d in SM.done_rows("gocosmos") if d["channel_no"] == "S1"] == [True]


def test_daily_summary_once_a_day_and_silent_when_zero(state, monkeypatch):
    from src.services import ss_sale_margin as SM
    sent = []
    monkeypatch.setattr(SM, "_push", lambda t, b, p: sent.append(t) or True)
    state[SM.PLAN_KEY.format("gocosmos")] = {"rows": [_row("N", margin=-10, fit_pct=20),
                                                      dict(_row("S", margin=30, fit_pct=0), src_state="soldout"),
                                                      dict(_row("G", margin=30, fit_pct=0), src_state="gone")]}
    r = SM.daily_summary("gocosmos")
    assert r["sent"] and (r["neg"], r["soldout"], r["gone"], r["restock"]) == (1, 1, 1, 0)
    assert "역마진 1 · 품절 1 · 내려감 1 · 재입고 0" in sent[0]
    assert not SM.daily_summary("gocosmos")["sent"] and len(sent) == 1                          # 같은 날 두 번 안 보냄
    state[SM.PLAN_KEY.format("chezgoga")] = {"rows": [_row("G", margin=30, fit_pct=0)]}
    assert SM.daily_summary("chezgoga")["why"] == "전부 0" and len(sent) == 1


def test_live_stale_check_pushes_after_48h_once(state, monkeypatch):
    from src.services import ss_sale_margin as SM
    sent = []
    monkeypatch.setattr(SM, "_push", lambda t, b, p: sent.append(t) or True)
    old = (datetime.now(timezone.utc) - timedelta(hours=50)).isoformat()
    state["relist:ledger:gocosmos"] = {"sources": {"소싱처 실측": {"at": old}}, "rows": {}}
    assert SM.live_stale_check("gocosmos")["stale"] and len(sent) == 1 and "실측" in sent[0]
    assert not SM.live_stale_check("gocosmos").get("sent") and len(sent) == 1
    state["relist:ledger:chezgoga"] = {"sources": {"소싱처 실측": {"at": datetime.now(timezone.utc).isoformat()}}, "rows": {}}
    assert not SM.live_stale_check("chezgoga")["stale"]


def test_ledger_live_last_part_rebuilds_sale_plan_and_summary(state, monkeypatch):
    from src.services import oneshot_ops as OO
    from src.services import smartstore_relist as SR
    from src.services import ss_sale_margin as SM
    monkeypatch.setattr(SR, "_busy", lambda s: False)
    monkeypatch.setattr(SR, "start_build", lambda s, by_uid="": {"ok": True})
    monkeypatch.setattr(SM, "build_plan", lambda s, **k: {"ok": True, "n": 3})
    monkeypatch.setattr(SM, "daily_summary", lambda s: {"sent": True})
    out = OO._run({"op": "relist_ledger_load", "store": "gocosmos", "part": 1, "parts": 1, "src": "source_live", "rebuild": True,
                   "rows": [{"channel_no": "13742940541", "cost": 1.0, "currency": "USD", "src_state": "ok"}]})
    assert out["sale_plan"]["ok"] and out["daily"]["sent"]
    out2 = OO._run({"op": "relist_ledger_load", "store": "gocosmos", "part": 1, "parts": 1, "src": "porter_june", "rebuild": True,
                    "rows": [{"channel_no": "13742940541", "cost": 1.0, "currency": "JPY"}]})
    assert "daily" not in out2                                                                    # 실측이 아닌 장부는 요약 안 보냄


# ── 5. 오늘 누를 것 ─────────────────────────────────────────────────────────────

def _view(**kw):
    d = {"plan": {"at": "2026-12-03T00:00:00+00:00", "on": 12, "room": 29}, "auth": {"locked": False},
         "sale": {"modes": {"free": {"n": 101}, "soldout": {"n": 64}, "suspect": {"n": 3}, "price": {"n": 300}, "price_big": {"n": 20},
                            "restock": {"n": 0}}, "run": {}, "auth": {"locked": False}},
         "ship": {"targets": []}, "ship_switched": [], "ship_run": {}, "catfix": {"fix_n": 2, "groups": [{"now_n": 2}]},
         "catfix_run": {}, "catfix_done": [], "run": {}, "price": {"room_left": 17, "total": 49, "n": 17}, "price_run": {},
         "price_done": [], "rereg": {"candidates": 51}, "rereg_run": {}}
    d.update(kw)
    return d


def test_today_order_counts_and_free_recalc():
    from src.services import owner_today as OT
    t = OT.steps(_view())
    assert [s["key"] for s in t["steps"]] == ["free", "soldout", "price", "ship", "cat", "relist", "price_on", "rereg"]
    by = {s["key"]: s for s in t["steps"]}
    assert by["free"]["n"] == 101 and by["soldout"]["n"] == 67 and by["price"]["n"] == 320 and by["relist"]["n"] == 12
    assert by["price_on"]["n"] == 17 and "자리 비우기 뒤 49건" in by["price_on"]["sub"]
    done = [{"mode": "free", "at": "2026-12-03T01:00:00+00:00"}] * 10                           # 목록 뒤 자리 비우기 10건 성공
    by2 = {s["key"]: s for s in OT.steps(_view(), sale_done=done)["steps"]}
    assert by2["price_on"]["n"] == 27 and "10자리 늘어" in by2["price_on"]["sub"]


def test_today_locked_store_and_finished_step_folds():
    from src.services import owner_today as OT
    v = _view(auth={"locked": True}, plan={"at": "t", "on": 282, "on_now": 0, "on_after_auth": 282, "room": 702})
    v["sale"]["run"] = {"mode": "free", "state": "done", "done": [{"ok": True}, {"ok": True}, {"ok": False}]}
    v["sale"]["modes"]["free"] = {"n": 0, "undo": 2}
    by = {s["key"]: s for s in OT.steps(v)["steps"]}
    assert by["free"]["done"] and (by["free"]["ok"], by["free"]["fail"], by["free"]["undo"]) == (2, 1, 2)
    assert by["soldout"]["when"] == "지금" and by["rereg"]["when"] == "권한 뒤"   # 12-04 감독 5
    assert by["relist"]["n"] == 0 and "권한 뒤 282" in by["relist"]["sub"]
    assert OT.done_line(by["free"]) == "성공 2 · 실패 1 · 되돌리기 2"


# ── 4. 쿠팡 판매중 값 맞추기 ─────────────────────────────────────────────────────

def test_cp_load_targets_probe_first_then_neg(state):
    from src.services import cp_sale_fix as CP
    rows = [{"vid": "11", "sid": "1", "name": "a", "sale": 100000, "fit": 120000, "neg": False},
            {"vid": "12", "sid": "1", "name": "b", "sale": 100000, "fit": 150000, "neg": True},
            {"vid": "13", "sid": "2", "name": "c", "sale": 100000, "fit": 103000, "neg": False},
            {"vid": "x", "sale": 1, "fit": 2}, {"vid": "14", "sale": 100000, "fit": 90000}]                   # 번호 꼴 아님 · 내리는 값 = 버림
    assert CP.load("gogane", 1, 1, rows, {"neg": 1})["total"] == 3
    assert [t["vid"] for t in CP.targets("gogane")] == ["13", "12", "11"]                                     # 1건 먼저 = 인상 최소 → 역마진
    assert not CP.load("nope", 1, 1, rows)["ok"]


def test_cp_go_skips_when_price_already_raised_and_verifies_after():
    from src.services import cp_sale_fix as CP

    class Up:
        def __init__(self, now):
            self.now, self.calls = now, []

        def _api_request(self, m, path, data=None):
            self.calls.append((m, path))
            if m == "GET":
                return {"data": {"salePrice": self.now}}
            self.now = int(path.rsplit("/prices/", 1)[1].split("?")[0])
            return {"code": "SUCCESS"}
    up = Up(130000)
    r = CP._go_one(up, {"vid": "11", "fit": 120000, "sale": 100000})
    assert r["ok"] and r["skipped"] and not any(m == "PUT" for m, _ in up.calls)               # 이미 맞춘가 이상 — 안 보냄
    up = Up(100000)
    r = CP._go_one(up, {"vid": "11", "fit": 120000, "sale": 100000})
    assert r["ok"] and r["before"] == 100000 and r["after"] == 120000
    assert ("PUT", "/v2/providers/seller_api/apis/api/v1/marketplace/vendor-items/11/prices/120000?forceSalePriceUpdate=true") in up.calls
    assert CP._revert_one(up, {"vid": "11", "before": 100000, "after": 120000})["ok"] and up.now == 100000


def test_cp_run_first_fail_stops_and_done_rows_revertable(state, no_bg):
    from src.services import cp_sale_fix as CP
    from src.services import durable_job as DJ
    CP.load("woojoo", 1, 1, [{"vid": "21", "sale": 100000, "fit": 110000}, {"vid": "22", "sale": 100000, "fit": 130000, "neg": True}])
    key = CP.RUN_KEY.format("woojoo")
    assert CP.start("woojoo", 2, "o", runner=lambda t: {"ok": False, "raw": "403 권한"})["ok"]
    rec = CP._step(key, DJ.get(key), time.time() + 5)
    assert rec["halt"] == "first_fail" and len(rec["done"]) == 1
    assert CP.start("woojoo", 2, "o", runner=lambda t: {"ok": True, "before": 100000, "after": t["fit"]})["ok"]
    rec = CP._step(key, DJ.get(key), time.time() + 5)
    assert rec["state"] == "done" and CP.targets("woojoo") == [] and CP.view("woojoo")["undo"] == 2


def test_cp_screen_renders_for_admin(flask_client, state, monkeypatch):
    client = flask_client
    from src.seller_console import views as V
    from src.services import cp_sale_fix as CP
    monkeypatch.setattr(V, "_is_admin_user", lambda: True)
    CP.load("gogane", 1, 1, [{"vid": "11", "sid": "1", "name": "대시월렛 패스포트", "sale": 100000, "fit": 120000, "be": 110000, "neg": True}],
            {"sale_opts": 83310, "approved": 25399, "neg": 506, "low": 5733, "unknown": 3775, "qty0": 1799})
    monkeypatch.setenv("MARKET_COMMISSION_PCT_COUPANG", "10")
    html = client.get("/seller/admin/coupang-sale", headers={"Accept": "text/html"}).get_data(as_text=True)
    assert "-9,000원 → 9,000원" in html and "12-03 실측" not in html
    assert "원래 값으로 되돌려요" in html and "price_confirm.js" in html
    assert "대시월렛 패스포트" in html and "1건 먼저" in html and "역마진" in html and "confirm(" not in html
    assert client.get("/seller/admin/coupang-sale?raw=1").get_json()["accs"][0]["n"] == 1


def test_bundle_host_holds_creative_lighting_rows_even_under_30pct():
    from src.services import ss_price_relist as PR
    from src.services import ss_sale_margin as SM
    x = {"name": "크리에이티브라이팅 Solar Powered Wall Aura", "src_url": "https://creative.lighting/products/solar-powered-wall-aura",
         "currency": "USD", "cost_live": True, "cost_via": "shopify products.json(시장 US · 값 하나)"}
    assert "Pack 묶음" in " ".join(PR.odd_reasons(x)) and "Pack 묶음" in SM.odd_reason(x)
    assert PR.bundle_host(dict(x, name="크리에이티브라이팅 조명 2개 세트")) == ""                # 우리도 묶음을 판다
    assert PR.bundle_host(dict(x, src_url="https://nounou.kr/products/spoon")) == ""
    rows = [dict(_row("A", margin=-130.0, fit_pct=266.0), odd=SM.odd_reason(x))]
    assert SM.targets("x", "price_big", p={"rows": rows}) == [] and [t["channel_no"] for t in SM.targets("x", "suspect", p={"rows": rows})] == ["A"]


def test_sstoday_diag_reads_same_screen_data_as_view(monkeypatch):
    """감독 7 — 보고 맨 위 표 = 화면 「오늘 누를 것」 숫자 그대로(진단 `sstoday`는 화면과 같은 재료 · 읽기만)."""
    from src.services import diag_export as D
    from src.services import owner_today as OT
    assert "sstoday" in D.NAMES
    fake = {"plan": {"at": "2026-12-03T00:00"}, "auth": {"locked": True},
            "today": {"todo_n": 2, "now_n": 1, "first": "품절 처리",
                      "steps": [{"no": 1, "key": "soldout", "label": "품절 처리", "n": 3, "when": "지금", "sub": "", "done": False,
                                 "ok": 0, "fail": 0, "undo": 0, "running": False, "line": "x", "extra": "빠짐"}]}}
    seen = []
    monkeypatch.setattr(OT, "screen_data", lambda store, p=None: seen.append(store) or fake)
    out = D._sstoday("chezgoga")
    assert seen == ["chezgoga"] and out["locked"] is True and out["first"] == "품절 처리"
    assert out["steps"][0]["n"] == 3 and "extra" not in out["steps"][0]
    import src.seller_console.views as V
    from tests._ast_probe import calls_in
    assert "_OT.screen_data" in calls_in(V._admin_smartstore_relist)                # 화면도 같은 함수(두 곳에서 따로 세지 않음)
