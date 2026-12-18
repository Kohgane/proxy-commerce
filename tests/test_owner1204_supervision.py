"""오너 12-04 감독 — 쿠팡 자동(앱 길) · 「다른 손이 바꾼 줄」 건너뜀 · 되돌리기 대조 · 셰고가 넘침 순서."""
from datetime import datetime, timedelta, timezone

import pytest


@pytest.fixture
def state(monkeypatch):
    from src.db import image_translate_queue_pg as st
    mem = {}
    monkeypatch.setattr(st, "state_get", lambda k: mem.get(k))
    monkeypatch.setattr(st, "state_set", lambda k, v: mem.__setitem__(k, v))
    return mem


class _Op:
    """스스 원상품 흉내 — _modify_origin(mutate) · GET origin-products · change-status."""
    def __init__(self, **op):
        self.op, self.sent, self.status_puts = dict(op), [], []

    def _modify_origin(self, no, mutate):
        before = dict(self.op)
        ch = mutate(dict(self.op))
        if ch is None:
            return {"unchanged": True, "before": before}
        self.op.update(ch)
        self.sent.append(ch)
        return {"success": True, "before": before}

    def _api_request(self, m, path, data=None):
        if m == "GET":
            return {"originProduct": dict(self.op)}
        if path.endswith("/change-status"):
            self.status_puts.append(data)
            self.op["statusType"] = data["statusType"]
        return {}


def test_live_guard_reads_each_field():
    from src.services import live_guard as LG
    op = {"salePrice": 58700, "statusType": "SALE", "leafCategoryId": "5", "deliveryInfo": {"shippingAddressId": 9}}
    assert LG.changed(op, {"salePrice": 58700, "statusType": "SALE"}) == ""
    assert "판매가 목록 44,500 → 지금 58,700" in LG.changed(op, {"salePrice": 44500})
    assert "카테고리" in LG.changed(op, {"leafCategoryId": "6"}) and "출고지" in LG.changed(op, {"shippingAddressId": 8})
    assert LG.changed(op, {"salePrice": None, "statusType": ""}) == ""          # 빈 값은 안 봄


def test_sale_paths_skip_rows_another_hand_changed():
    """12-03 사고 꼴: 목록 44,500 · 지금 58,700(다른 손) → 값 맞추기·품절·자리 비우기 모두 안 보냄."""
    from src.services import ss_sale_margin as SM
    t = {"origin_no": "1", "fit_price": 54000, "sale_price": 44500}
    up = _Op(salePrice=58700, statusType="SALE", stockQuantity=5)
    r = SM._go_one(up, "price", t)
    assert r["ok"] and r["skipped"] and "다른 손" in r["raw"] and up.sent == []
    r = SM._go_one(up, "soldout", t)
    assert r["skipped"] and up.sent == []
    up2 = _Op(salePrice=44500, statusType="SUSPENSION")                    # 이미 누가 판매중지
    r = SM._go_one(up2, "free", t)
    assert r["skipped"] and up2.status_puts == []
    up3 = _Op(salePrice=44500, statusType="SALE")                          # 목록 그대로 → 보냄
    r = SM._go_one(up3, "price", t)
    assert r["ok"] and not r["skipped"] and up3.sent == [{"salePrice": 54000}]


def test_price_revert_reads_back_and_fails_when_value_differs(monkeypatch):
    from src.services import ss_sale_margin as SM
    from src.services import first_verify as FV
    up = _Op(salePrice=54000, statusType="SALE")
    up.account = "gocosmos"
    r = SM._revert_one(up, "price", {"origin_no": "1", "before_price": 58700})
    assert r["ok"] and up.op["salePrice"] == 58700 and "대조 통과" in r.get("verify", "")
    up2 = _Op(salePrice=54000, statusType="SALE")
    up2.account = "gocosmos"
    monkeypatch.setitem(FV._READER, "gocosmos", lambda org: {"salePrice": 54000})   # 다시 읽은 값이 안 바뀜(마켓이 안 받음)
    r = SM._revert_one(up2, "price", {"origin_no": "1", "before_price": 60000})
    assert not r["ok"] and "되돌림 대조 실패" in r["raw"]


def test_ship_category_relist_rereg_skip_when_changed(monkeypatch):
    from src.services import ss_ship_switch as SW
    from src.services import ss_category_fix as CF
    from src.services import ss_reregister as RR
    up = _Op(salePrice=1000, statusType="SALE", leafCategoryId="7", deliveryInfo={"shippingAddressId": 5})
    r = SW._switch_one(up, "1", {"shippingAddressId": 9}, expect={"shippingAddressId": 4})
    assert r["skipped"] and up.sent == []
    r = CF._fix_one(up, "1", "8", {"leafCategoryId": "6"})
    assert r["skipped"] and up.sent == []
    called = []
    monkeypatch.setattr(RR, "clone_register", lambda *a, **k: called.append(a) or {"ok": True})
    r = RR._go_one(up, {"origin_no": "1", "status": "SUSPENSION", "now": "7", "to_id": "8"}, {})
    assert r["skipped"] and called == []


def test_price_on_skips_when_someone_resumed_or_repriced():
    from src.services import ss_price_relist as PR
    up = _Op(salePrice=1000, statusType="SALE")                            # 다른 손이 이미 켬
    r = PR._go_one(up, {"origin_no": "1", "fit_price": 1200, "sale_price": 1000}, {})
    assert r["ok"] and r["skipped"] and up.sent == [] and up.status_puts == []


# ── 쿠팡 자동(앱 길) ───────────────────────────────────────────────────────────

def _cp_plan(state, acc, rows, hours=1):
    from src.services import cp_sale_fix as CP
    at = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="seconds")
    state[CP.PLAN_KEY.format(acc)] = {"acc": acc, "at": at, "rows": [CP._clean(r) for r in rows]}


def _row(vid, sale, fit, neg=True, src=True, sid=None):
    return {"vid": str(vid), "sid": str(sid or vid), "name": "n", "sale": sale, "fit": fit, "neg": neg, "src": src}


def test_cp_auto_targets_conditions(state):
    from src.services import cp_sale_fix as CP
    _cp_plan(state, "gogane", [_row(1, 1000, 1100), _row(2, 1000, 1500), _row(3, 1000, 1100, src=False), _row(4, 1000, 1050, neg=False)])
    at = CP.auto_targets("gogane")
    assert [x["vid"] for x in at["rows"]] == ["4", "1"]                  # 1건 먼저 = 인상 폭 가장 작은 줄
    assert at["why"] == {"인상 30% 넘음(따로 누름)": 1, "소싱처 주소 없음": 1}


def test_cp_auto_run_both_accounts_once_a_day_cap_and_old_list(state, monkeypatch):
    from src.services import cp_sale_fix as CP
    from src.services import durable_job as DJ
    begun = []
    monkeypatch.setattr(DJ, "begin", lambda key, kind, rec, by_uid="": begun.append(rec))
    monkeypatch.setattr(DJ, "status", lambda key: {})
    state[CP.PLAN_KEY.format("woojoo")] = {"at": datetime.now(timezone.utc).isoformat(), "rows": [{"vid": "9", "sale": 1, "fit": 2}]}
    r = CP.auto_run("woojoo")
    assert not r["ok"] and "옛 목록" in r["why"] and CP.auto_state("woojoo").get("day") is None   # 옛 목록은 오늘을 막지 않음
    _cp_plan(state, "gogane", [_row(i, 1000, 1100) for i in range(60)])
    _cp_plan(state, "woojoo", [_row(100 + i, 1000, 1100) for i in range(3)])
    r1, r2 = CP.auto_run("gogane"), CP.auto_run("woojoo")
    assert r1["ok"] and r1["total"] == 50 and r1["cap"] == 50 and r2["ok"] and r2["total"] == 3
    assert begun[0]["auto"] is True and len(begun[0]["targets"]) == 50
    assert CP.auto_run("gogane")["why"] == "오늘 이미 돌았어요"
    _cp_plan(state, "gogane", [_row(1, 1000, 1100)], hours=80)
    state[CP.AUTO_KEY.format("gogane")]["day"] = "1999-01-01"
    r = CP.auto_run("gogane")
    assert not r["ok"] and "시간 전 것" in r["why"]


def test_cp_auto_finish_marks_touched_and_watch_then_reads_status(state):
    from src.services import cp_sale_fix as CP
    rec = {"acc": "gogane", "auto": True, "total": 2, "done": [
        {"vid": "1", "sid": "s1", "ok": True, "sale": 1000, "fit": 1100},
        {"vid": "2", "sid": "s2", "ok": True, "skipped": True, "raw": "다른 손이 바꿈 — 건너뜀"}]}
    CP._finish(rec)
    a = CP.auto_state("gogane")
    assert a["last"]["ok"] == 1 and a["last"]["skip"] == 1 and set(a["touched"]) == {"s1", "s2"} and set(a["watch"]) == {"s1"}
    _cp_plan(state, "gogane", [_row(5, 1000, 1100, sid="s1"), _row(6, 1000, 1100, sid="s7")])
    assert [x["vid"] for x in CP.auto_targets("gogane")["rows"]] == ["6"]   # 같은 날 같은 상품 두 번 안 건드림

    class Up:
        def _api_request(self, m, path, data=None):
            return {"data": {"statusName": "승인완료"}}
    later = datetime.now(timezone.utc) + timedelta(hours=3)
    CP.watch_tick("gogane", up=Up(), now=later)
    last = CP.auto_state("gogane")["last"]
    assert last["watch_ok"] == 1 and last["watch_bad"] == []


def test_cp_go_one_skips_other_hand_and_revert_reads_back():
    from src.services import cp_sale_fix as CP

    class Up:
        def __init__(self, price):
            self.price, self.puts = price, []

        def _api_request(self, m, path, data=None):
            if m == "GET":
                return {"data": {"salePrice": self.price}}
            self.puts.append(path)
            self.price = int(path.split("/prices/")[1].split("?")[0])
            return {"code": "SUCCESS"}
    up = Up(1200)                                                       # 목록 1000 → 지금 1200(LADDERDOWN·값 지킴 등)
    r = CP._go_one(up, {"vid": "1", "sale": 1000, "fit": 1100})
    assert r["skipped"] and "다른 손" in r["raw"] and up.puts == []
    up = Up(1100)
    r = CP._revert_one(up, {"vid": "1", "before": 1000, "after": 1100})
    assert r["ok"] and r["after"] == 1000


def test_revert_one_op_and_cp_ops_allowed():
    from src.services import oneshot_ops as OO
    for op in ("sale_fix_revert_one", "cp_auto_run", "cp_auto_cap"):
        assert op in OO.OPS


# ── 셰고가 ─────────────────────────────────────────────────────────────────────

def test_overflow_cuts_in_owner_order(monkeypatch):
    from src.services import owner_today as OT
    from src.services import ss_price_relist as PR
    p = {"room": 3, "rows": [{"action": "on", "channel_no": "r1", "tier": 1}, {"action": "on", "channel_no": "r2", "tier": 4},
                             {"action": "on", "channel_no": "r3", "tier": 3}]}
    monkeypatch.setattr(PR, "candidates", lambda store, plan=None: {"rows": [
        {"channel_no": "p1", "tier": 3, "fit_pct": 5}, {"channel_no": "p2", "tier": 4, "fit_pct": 2, "sold_ss": 1},
        {"channel_no": "p3", "tier": 4, "fit_pct": 9}]})
    ov = OT.overflow("chezgoga", p)
    assert ov["total"] == 6 and ov["cut_n"] == 3
    kept = [x["channel_no"] for x in ov["last_kept"]]
    assert kept == ["r1", "p2", "r3"]                                    # 팔린 줄 두 개 → 주제(인상 0) 먼저
    assert ov["cut_by_why"] == {"주제": 1, "나머지": 2} and ov["first_cut"][0]["channel_no"] == "p1"


def test_chezgoga_sale_steps_now_not_probe(monkeypatch):
    from src.services import owner_today as OT
    assert OT._when(False) == "지금"


def test_rep_photo_one_sends_only_first(state, monkeypatch):
    from src.services import ss_rep_photo as RP
    from src.services import durable_job as DJ
    from src.services import oneshot_ops as OO
    monkeypatch.setattr(RP, "targets", lambda store: [{"channel_no": "1", "origin_no": "o1"}, {"channel_no": "2", "origin_no": "o2"}])
    seen = {}
    monkeypatch.setattr(DJ, "begin", lambda key, kind, rec, by_uid="": seen.update(rec))
    monkeypatch.setattr(DJ, "status", lambda key: {})
    out = OO._run({"op": "rep_photo_one", "item_id": "chezgoga:rep1", "store": "chezgoga"})
    assert out == {"ok": True, "total": 1} and [t["channel_no"] for t in seen["targets"]] == ["1"]


def test_cp_auto_waits_for_all_parts_and_readback_retries_once(state, monkeypatch):
    from src.services import cp_sale_fix as CP
    _cp_plan(state, "gogane", [_row(1, 1000, 1100)])
    state[CP.PLAN_KEY.format("gogane")].update(part=7, parts=8)
    r = CP.auto_run("gogane")
    assert not r["ok"] and "7/8" in r["why"] and CP.auto_state("gogane").get("day") is None
    monkeypatch.setattr(CP, "READBACK_WAIT", 0)

    class Up:
        def __init__(self):
            self.price, self.reads = 1000, 0

        def _api_request(self, m, path, data=None):
            if m == "GET":
                self.reads += 1
                return {"data": {"salePrice": 1000 if self.reads < 3 else 1100}}   # 보낸 직후 한 번은 옛 값
            return {"code": "SUCCESS"}
    up = Up()
    r = CP._go_one(up, {"vid": "1", "sale": 1000, "fit": 1100})
    assert r["ok"] and r["after"] == 1100 and up.reads == 3


def test_overseas_switch_fills_missing_customs_tax_type():
    """12-03 판매 재개 실패 2건 원문: 해외 출고지면 관부가세(customsTaxType) 필수 — 없는 옛 줄은 등록과 같은 값으로 채움."""
    from src.services import ss_ship_switch as SW
    from src.uploaders.naver_uploader import NaverSmartStoreUploader as N
    up = _Op(statusType="SUSPENSION", deliveryInfo={"shippingAddressId": 1, "claimDeliveryInfo": {}}, detailAttribute={"x": 1})
    r = SW._switch_one(up, "1", {"shippingAddressId": 9})
    assert r["ok"] and up.op["detailAttribute"] == {"x": 1, "customsTaxType": N.CUSTOMS_TAX_TYPE}
    assert SW.CUSTOMS_TAX_TYPE == N.CUSTOMS_TAX_TYPE                    # 등록과 같은 값
    up2 = _Op(statusType="SALE", deliveryInfo={"shippingAddressId": 1}, detailAttribute={"customsTaxType": "INCLUDED"})
    SW._switch_one(up2, "1", {"shippingAddressId": 9})
    assert "detailAttribute" not in up2.sent[0]                        # 값 목록 안의 값이 이미 있으면 안 건드림
