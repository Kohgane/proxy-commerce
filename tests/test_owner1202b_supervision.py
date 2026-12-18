"""오너 12-02 오후 감독 계약 — 판매중 마진 전수 · 값 올려 켜기 30% · 다시 등록 순서 · 대표 사진 직접 바꾸기."""
import time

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


# ── 1. 판매중 마진 전수 ─────────────────────────────────────────────────────────

def _sale(c, name, price, *, code="", reg="2026-05-20", stock=5):
    return {"origin_no": "o" + c, "channel_no": c, "name": name, "sale_price": price, "list_price": price, "reg": reg, "modified": "",
            "rep_image": "", "stock": stock, "category": "생활/건강>문구", "seller_code": code}


def _ledger(state, store, rows):
    rows = [dict(r, src=r.get("src", "소싱처 실측")) for r in rows]
    state[f"relist:ledger:{store}"] = {"rows": {"ch:" + r["channel_no"]: {r["src"]: r} for r in rows}}


@pytest.fixture
def sale_env(state, monkeypatch):
    from src.services import smartstore_relist as SR
    monkeypatch.setattr(SR, "_ours_index", lambda store: {})
    monkeypatch.setattr(SR, "_sales_index", lambda ours: {})
    monkeypatch.setattr(SR, "_rules", lambda: ([], []))
    monkeypatch.setattr(SR, "rereg_channels", lambda store: {"R1": {"why": "다시 등록 묶음"}})
    from src.seller_console import smartstore_routing as R
    monkeypatch.setattr(R, "rules", lambda: {"limit": 1000, "stores": {}})
    from src import price as P
    monkeypatch.setattr(P, "landed_cost_krw", lambda c, cur: c * 1000)                      # 원가 1 = 1,000원(손계산 쉽게)
    monkeypatch.setattr(P, "net_margin_pct", lambda sale, landed, mk: (sale - landed) / sale * 100)
    monkeypatch.setattr(P, "calc_sell_price", lambda c, cur, mk, fl: float(c) * 1000 / (1 - fl / 100))
    monkeypatch.setattr(P, "target_margin_pct", lambda ex=None: 25.0)
    # 감독 12-15 14:25 편지 1·2: 해외배송을 줄별로 잰 줄은 정책 식 — 손계산 쉽게 원가 1 = 1,000원 + 잰 운임 · 손해일 때만 27% 값
    monkeypatch.setattr(P, "policy_landed_cost_krw", lambda c, cur, ship, duty_krw=None: c * 1000 + ship)
    monkeypatch.setattr(P, "policy_sell_price", lambda landed, mk, m: float(landed) / (1 - m / 100))
    monkeypatch.setattr(P, "loss_raise_margin_pct", lambda: 27.0)
    ship = {"ship_krw": 0, "ship_src": "시험 실측"}
    _ledger(state, "gocosmos", [
        {"channel_no": "N1", "cost": 120.0, "currency": "USD", "updated": "2026-12-02", "src_state": "ok", **ship},     # 판매가 100,000 → 역마진
        {"channel_no": "L1", "cost": 80.0, "currency": "USD", "updated": "2026-12-02", "src_state": "ok", **ship},      # 마진 20% — 손해 아님(안 건드림)
        {"channel_no": "G1", "cost": 50.0, "currency": "USD", "updated": "2026-12-02", "src_state": "ok", **ship},      # 50% 통과
        {"channel_no": "S1", "cost": 50.0, "currency": "USD", "updated": "2026-12-02", "src_state": "soldout", **ship},
        {"channel_no": "D1", "cost": 50.0, "currency": "USD", "updated": "2026-12-02", "src_state": "gone", **ship},
        {"channel_no": "U1", "cost": 90.0, "currency": "USD", "updated": "2026-06-01", "src": "볼트 소싱맵"},   # 옛 원가(미확인) · 운임도 못 잼
        {"channel_no": "K1", "cost": 130.0, "currency": "USD", "updated": "2026-12-02", "src_state": "ok"},     # 오늘 원가는 있는데 운임을 못 잼
        {"channel_no": "R1", "cost": 120.0, "currency": "USD", "updated": "2026-12-02", "src_state": "ok", **ship}])
    rows = [_sale("N1", "역마진 상품", 100000), _sale("L1", "하한 미만", 100000), _sale("G1", "정상", 100000),
            _sale("S1", "품절 상품", 100000), _sale("D1", "내려간 상품", 100000), _sale("U1", "옛 원가", 100000),
            _sale("K1", "운임 못 잰 줄", 100000),
            _sale("R1", "다시 등록 옛 줄", 100000), _sale("X1", "같은 상품 A", 100000, code="SKU-9", reg="2026-05-01"),
            _sale("X2", "같은 상품 A", 100000, code="SKU-9", reg="2026-06-01"), _sale("Z1", "원가 없음", 100000)]
    return {"ok": True, "rows": rows, "total": len(rows), "complete": True}


def test_sale_margin_classifies_with_relist_judgement(sale_env):
    from src.services import ss_sale_margin as SM
    p = SM.build_plan("gocosmos", fetched=sale_env)
    by = {x["channel_no"]: x for x in p["rows"]}
    assert by["N1"]["neg"] and by["N1"]["below"] and by["N1"]["margin"] == -20.0
    assert by["N1"]["fit_price"] == 164400 and by["N1"]["fit_pct"] == 64.4                                  # 손해 줄만: 120,000 ÷ 0.73 → 100원 올림(27% 값)
    # 감독 12-15 14:25 편지 2: 손해가 아닌 줄(마진 20%)은 건드리지 않는다 — 올릴 줄도 아니고 맞춘가도 없다
    assert not by["L1"]["below"] and not by["L1"]["neg"] and by["L1"]["fit_price"] is None and by["L1"]["margin"] == 20.0
    assert not by["G1"]["below"]
    assert by["S1"]["src_state"] == "soldout" and by["D1"]["src_state"] == "gone"
    assert not by["U1"]["cost_live"] and by["X2"]["dup_of"] == "X1" and by["R1"]["rereg"]
    # 편지 1: 해외배송을 못 잰 줄은 「운임 미확인」 — 예전 식으로는 역마진(−30%)이어도 올리지도 내리지도 않는다
    assert by["K1"]["ship_unknown"] and not by["K1"]["below"] and not by["K1"]["neg"] and by["K1"]["fit_price"] is None
    assert "운임 미확인" in by["K1"]["cost_note"] and by["U1"]["ship_unknown"]
    assert (p["n"], p["neg"], p["soldout"], p["gone"], p["dup"], p["rereg_old"]) == (11, 2, 1, 1, 1, 1)
    assert p["unmeasured"] == 4 and p["no_cost"] == 3                                                      # 옛 원가 U1 + 장부에 없는 X1·X2·Z1
    assert (p["ship_unknown"], p["ship_known"], p["below"]) == (2, 6, 2)                                    # 못 잰 줄 U1·K1 · 손해 N1·R1


def test_sale_targets_live_only_neg_first_and_separate_soldout_free(sale_env):
    from src.services import ss_sale_margin as SM
    p = SM.build_plan("gocosmos", fetched=sale_env)
    price = SM.targets("gocosmos", "price", p=p)
    # 12-03 감독 1: 인상 30%↑(N1 +64%)는 따로 한 묶음 · 다시 등록 옛 줄(R1)·옛 원가(U1) 빠짐
    # 12-15: 손해 줄만 27% 값으로 올리므로 인상 폭은 늘 30%를 넘는다 — 「30% 이하」 묶음은 빈다(마진 20% 인 L1 은 안 건드림 · 운임 못 잰 K1 도)
    assert [t["channel_no"] for t in price] == []
    assert [t["channel_no"] for t in SM.targets("gocosmos", "price_big", p=p)] == ["N1"]
    assert [t["channel_no"] for t in SM.targets("gocosmos", "soldout", p=p)] == ["S1"]
    assert sorted(t["channel_no"] for t in SM.targets("gocosmos", "free", p=p)) == ["D1", "X2"]


class _Up:
    def __init__(self, stock=5, combos=None, fail=""):
        self.op = {"statusType": "SALE", "salePrice": 100000, "stockQuantity": stock,
                   "detailAttribute": {"optionInfo": {"optionCombinations": combos or []}}}
        self.fail, self.calls = fail, []

    def _modify_origin(self, no, mutate):
        before = {**self.op}
        ch = mutate(self.op)
        self.calls.append(("modify", no, ch))
        if ch is None:
            return {"success": True, "unchanged": True, "before": before}
        if self.fail:
            return {"success": False, "error": self.fail}
        self.op.update(ch)
        return {"success": True, "before": before}

    def _api_request(self, m, path, data=None):
        self.calls.append((m, path, data))
        if m == "GET" and not self.fail:                                # 12-04: 보내기 직전 다시 읽기 · 되돌리기 뒤 대조
            return {"originProduct": dict(self.op)}
        return {"error": self.fail} if self.fail else {}


def test_soldout_sets_every_option_stock_zero_and_revert_restores():
    from src.services import ss_sale_margin as SM
    up = _Up(stock=7, combos=[{"id": 1, "stockQuantity": 3}, {"id": 2, "stockQuantity": 4}])
    r = SM._go_one(up, "soldout", {"origin_no": "o1"})
    combos = up.op["detailAttribute"]["optionInfo"]["optionCombinations"]
    assert r["ok"] and up.op["stockQuantity"] == 0 and [c["stockQuantity"] for c in combos] == [0, 0] and up.op["statusType"] == "SALE"
    back = SM._revert_one(up, "soldout", {"origin_no": "o1", "before_stock": r["before_stock"]})
    combos = up.op["detailAttribute"]["optionInfo"]["optionCombinations"]
    assert back["ok"] and up.op["stockQuantity"] == 7 and [c["stockQuantity"] for c in combos] == [3, 4]


def test_sale_price_and_free_and_their_reverts():
    from src.services import ss_sale_margin as SM
    up = _Up()
    r = SM._go_one(up, "price", {"origin_no": "o1", "fit_price": 106700})
    assert r["ok"] and r["before_price"] == 100000 and up.op["salePrice"] == 106700
    assert SM._revert_one(up, "price", {"origin_no": "o1", "before_price": 100000})["ok"] and up.op["salePrice"] == 100000
    up = _Up()
    assert SM._go_one(up, "free", {"origin_no": "o9"})["ok"]
    assert up.calls[-1] == ("PUT", "/v1/products/origin-products/o9/change-status", {"statusType": "SUSPENSION"})
    assert up.calls[-2][0] == "GET"                                    # 12-04: 판매중지 직전 지금 상태를 다시 읽음
    assert SM._revert_one(up, "free", {"origin_no": "o9"})["ok"] and up.calls[-1][2] == {"statusType": "SALE"}


def test_sale_run_first_fail_stops_and_authority_reply_locks_only_this_job(sale_env, no_bg, monkeypatch):
    from src.services import ss_sale_margin as SM
    from src.services import durable_job as DJ
    SM.build_plan("gocosmos", fetched=sale_env)
    key = SM.RUN_KEY.format("gocosmos")
    assert SM.start("gocosmos", "price", 9, "o")["ok"] is False                                 # 건수 다르면 안 보냄
    raw = "400 Bad Request - {\"code\":\"NotValid.salesAuthority\",\"message\":\"해외상품 판매권한이 없습니다\"}"
    assert SM.start("gocosmos", "price_big", 1, "o", runner=lambda t: {"ok": False, "raw": raw})["ok"]
    rec = SM._step(key, DJ.get(key), time.time() + 5)
    assert len(rec["done"]) == 1 and not rec["done"][0]["ok"]
    assert SM.authority("gocosmos")["locked"] and SM.start("gocosmos", "price", 1, "o")["locked"]


def test_sale_run_ok_rows_watched_and_drop_out_of_targets(sale_env, no_bg, state):
    from src.services import ss_sale_margin as SM
    from src.services import durable_job as DJ
    SM.build_plan("gocosmos", fetched=sale_env)
    key = SM.RUN_KEY.format("gocosmos")
    assert SM.targets("gocosmos", "price") == []                                                # 12-15: 손해 아닌 줄은 올릴 줄이 아니다
    assert SM.start("gocosmos", "price_big", 1, "o", runner=lambda t: {"ok": True, "before_price": 100000})["ok"]
    rec = SM._step(key, DJ.get(key), time.time() + 5)
    assert rec["state"] == "done" and SM.targets("gocosmos", "price_big") == []
    from src.services import ss_relist_watch as W
    assert {r["channel_no"] for r in W.rows()} == {"N1"}
    v = SM.view("gocosmos")
    assert v["modes"]["price"]["undo"] == 0 and v["modes"]["price_big"]["undo"] == 1 and v["modes"]["soldout"]["n"] == 1


# ── 2. 값 올려 켜기 — 30% · 값 이상 · 순서 ─────────────────────────────────────

def _prow(no, pct, *, tier=4, sold=0, ratio=None, via="", prev_cur="", cur="USD"):
    return {"origin_no": "o" + no, "channel_no": "c" + no, "name": "상품" + no, "sale_price": 100000, "fit_price": int(100000 * (1 + pct / 100)),
            "fit_up": int(100000 * pct / 100), "fit_pct": pct, "margin": 20.0, "floor": 25.0, "cost": 50.0, "currency": cur,
            "cost_src": "소싱처 실측", "cost_live": True, "exclude": ["margin_low"], "tier": tier, "sold_ss": sold, "sold_cp": 0,
            "price_ratio": ratio, "cost_via": via, "prev_currency": prev_cur}


def test_price_30pct_band_odd_check_and_order():
    from src.services import ss_price_relist as PR
    rows = [_prow("a", 25.0), _prow("b", 3.0), _prow("c", 12.0, tier=3), _prow("d", 40.0, sold=1, tier=1),
            _prow("e", 45.0, ratio=1.8), _prow("f", 50.0, via="shopify products.json(시장 US · 변형 모름(우리 이름·옵션에 낱말 없음) — 최고 원가"),
            _prow("g", 60.0, prev_cur="JPY", cur="USD"), _prow("h", 35.0)]
    c = PR.candidates("gocosmos", plan={"at": "t", "room": 100, "on": 0, "rows": rows})
    assert [x["channel_no"] for x in c["rows"]] == ["cd", "cc", "cb", "ca", "ch"]               # 팔린 줄 → 주제 → 인상 폭 작은 순
    assert [x["over30"] for x in c["rows"]] == [True, False, False, False, True]
    odd = {x["channel_no"]: x["why"] for x in c["odd"]}
    assert set(odd) == {"ce", "cf", "cg"} and "1.80배" in odd["ce"] and "가장 비싼 변형" in odd["cf"] and "JPY → USD" in odd["cg"]
    assert c["by_band"] == {"30%↑": 2, "10~15%": 1, "≤5%": 1, "15~30%": 1}
    c2 = PR.candidates("gocosmos", plan={"at": "t", "room": 3, "on": 1, "rows": rows})
    assert c2["room_left"] == 2 and c2["total"] == 5 and c2["n"] == 2 and c2["over_room"] == 3


# ── 3. 다시 등록 — 판매중 옛 줄은 새 줄 확인 뒤에만 ─────────────────────────────

def test_rereg_sale_row_waits_for_new_row_confirmation(monkeypatch):
    monkeypatch.setattr("src.services.ss_relist_guard.check_sale", lambda *a, **k: None)  # 복제 본문·확인 순서만 검사
    from src.services import ss_reregister as RR
    calls = []

    class Up:
        def __init__(self, new_state):
            self.new_state = new_state

        def _api_request(self, m, path, data=None):
            calls.append((m, path))
            if m == "GET" and "channel-products/8" in path:
                return {"originProduct": {"statusType": self.new_state}}
            if m == "GET":
                return {"originProduct": {"originProductNo": 1, "statusType": "SALE", "leafCategoryId": "9", "salePrice": 1}}
            if m == "POST":
                return {"originProductNo": 2, "smartstoreChannelProductNo": 8}
            return {}
    r = RR._go_one(Up("WAIT"), {"origin_no": "1", "to_id": "5", "status": "SALE"}, {})
    assert r["ok"] and r["old_still_selling"] and "판매중이 아니에요(WAIT" in r["raw"]
    assert not any(p.endswith("change-status") for _, p in calls)                              # 옛 줄 안 건드림 — 상품이 사라지지 않게
    calls.clear()
    r = RR._go_one(Up("SALE"), {"origin_no": "1", "to_id": "5", "status": "SALE"}, {})
    assert r["ok"] and not r.get("old_still_selling")
    i_get, i_put = [i for i, c in enumerate(calls) if "channel-products/8" in c[1]][0], [i for i, c in enumerate(calls) if c[1].endswith("change-status")][0]
    assert i_get < i_put                                                                        # 다시 읽기 → 그다음 옛 줄 판매중지


# ── 4. 대표 사진 직접 바꾸기 ───────────────────────────────────────────────────

def _png(w, h):
    from io import BytesIO
    from PIL import Image
    b = BytesIO()
    Image.new("RGB", (w, h), (200, 180, 160)).save(b, format="PNG")
    return b.getvalue()


class _Resp:
    def __init__(self, data, code=200):
        self.content, self.status_code = data, code


def test_fetch_raw_keeps_bytes_and_refuses_small_or_webp():
    from src.services import ss_rep_photo as RP
    data = _png(800, 600)
    ok = RP.fetch_raw("https://shop/x.png", get=lambda u: _Resp(data))
    assert ok["ok"] and ok["data"] == data and ok["ext"] == "png"                               # 바이트 그대로
    small = RP.fetch_raw("https://shop/s.png", get=lambda u: _Resp(_png(800, 400)))
    assert not small["ok"] and "500px" in small["raw"]
    from io import BytesIO
    from PIL import Image
    b = BytesIO()
    Image.new("RGB", (900, 900)).save(b, format="WEBP")
    webp = RP.fetch_raw("https://shop/w.webp", get=lambda u: _Resp(b.getvalue()))
    assert not webp["ok"] and "WEBP" in webp["raw"]


class _RepUp:
    def __init__(self, rep="https://shop-phinf/card.jpg", stick=True):
        self.op = {"statusType": "SUSPENSION", "images": {"representativeImage": {"url": rep}, "optionalImages": [{"url": "https://shop-phinf/2.jpg"}]}}
        self.stick, self.uploaded = stick, []

    def _upload_parts(self, parts, nos=None):
        self.uploaded.append(parts[0].data)
        return {"ok": True, "urls": ["https://shop-phinf/new.jpg"]}

    def _modify_origin(self, no, mutate):
        ch = mutate(self.op)
        if ch is None:
            return {"success": True, "unchanged": True}
        if self.stick:
            self.op.update(ch)
        return {"success": True}

    def _api_request(self, m, path, data=None):
        return {"originProduct": self.op}


def test_rep_go_uploads_raw_sets_only_rep_and_verifies_then_reverts(monkeypatch):
    from src.services import ss_rep_photo as RP
    data = _png(1000, 1000)
    up = _RepUp()
    r = RP._go_one(up, {"origin_no": "o1", "url": "https://shop/p.png"}, get=lambda u: _Resp(data))
    assert r["ok"] and up.uploaded == [data] and r["before_url"] == "https://shop-phinf/card.jpg"
    assert up.op["images"]["representativeImage"]["url"] == "https://shop-phinf/new.jpg"
    assert up.op["images"]["optionalImages"] == [{"url": "https://shop-phinf/2.jpg"}]                  # 추가 사진 그대로
    back = RP._revert_one(up, {"origin_no": "o1", "before_url": r["before_url"]})
    assert back["ok"] and up.op["images"]["representativeImage"]["url"] == "https://shop-phinf/card.jpg"
    bad = RP._go_one(_RepUp(stick=False), {"origin_no": "o1", "url": "https://shop/p.png"}, get=lambda u: _Resp(data))
    assert not bad["ok"] and "다시 읽어" in bad["raw"]                                                  # 다시 읽어 대조


def test_rep_bad_rows_leave_relist_until_fixed(state, monkeypatch):
    from src.services import ss_rep_photo as RP
    from src.services import smartstore_relist as SR
    from src.services import oneshot_ops as O
    monkeypatch.setattr(RP, "_origin_index", lambda store: {"13541": "o1"})
    assert O._run({"op": "rep_load", "store": "chezgoga", "kind": "bad", "rows": [{"channel_no": "13541", "why": "MELT WARNING 안내 카드"}]})["ok"]
    assert RP.load("chezgoga", "fix", [{"channel_no": "13541", "url": "https://shop/p.png", "why": "공식몰 첫 상품 사진"}])["n"] == 1
    assert RP.targets("chezgoga")[0]["origin_no"] == "o1"
    from tests.test_owner1202_supervision import _census, _t, GO_SALE
    _census(state, "chezgoga", [_t("SALE", "s1", "111", GO_SALE)])
    judged = [{"channel_no": "13541", "origin_no": "o1", "name": "x", "exclude": [], "exclude_detail": []}]
    SR._apply_census("chezgoga", judged, bad={})
    assert judged[0]["exclude"] == ["rep_check"] and "MELT" in judged[0]["exclude_detail"][0]
    state[RP.DONE_KEY.format("chezgoga")] = {"rows": [{"channel_no": "13541", "ok": True, "before_url": "u"}]}
    judged = [{"channel_no": "13541", "origin_no": "o1", "name": "x", "exclude": [], "exclude_detail": []}]
    SR._apply_census("chezgoga", judged, bad={})
    assert judged[0]["exclude"] == [] and RP.targets("chezgoga") == []                                 # 고친 줄은 풀림


def test_new_diags_registered():
    from src.services import diag_export as D
    assert {"sssale", "ssrep"} <= set(D.NAMES)
    from src.services import durable_job as DJ
    assert DJ._KIND_MODULES["ss_sale_fix"] == "src.services.ss_sale_margin" and DJ._KIND_MODULES["ss_rep_photo"] == "src.services.ss_rep_photo"


def test_rereg_marks_sales_unknown_when_orders_do_not_cover(state, monkeypatch):
    """12-02 오후 운영 원문: 주문 표에 스마트스토어 주문 0건 — 판매 0은 「미확인」(그래도 후보)."""
    from src.services import ss_reregister as RR
    from src.services import smartstore_relist as SR
    from src.seller_console.orders import sheets_adapter as SA
    monkeypatch.setattr(SR, "plan", lambda store: {"rows": []})

    class B:
        def __init__(self, rows):
            self.rows = rows

        def all_row_dicts(self):
            return self.rows
    monkeypatch.setattr(SA, "_order_backend", lambda: B([{"marketplace": "coupang", "placed_at": "2026-08-03T10:00:00"}]))
    cf = {"ok": True, "groups": [], "none": [], "redo": [{"channel_no": "A", "origin_no": "oA", "name": "목줄", "status": "SUSPENSION",
                                                          "now": "화장품/미용>네일케어>네일아트", "to_id": "1", "to_path": "생활/건강>반려동물>외출용품>목줄",
                                                          "why": "w", "src": "반려 단서"}]}
    p = RR.build_plan("chezgoga", catfix=cf, sales={})
    assert p["orders_cover"]["n"] == 0 and "미확인" in p["orders_cover"]["line"]
    assert p["rows"][0]["sold_unknown"] and p["rows"][0]["verdict"] == "다시 등록 후보"
    monkeypatch.setattr(SA, "_order_backend", lambda: B([{"marketplace": "smartstore", "placed_at": "2026-05-10"},
                                                          {"marketplace": "smartstore", "placed_at": "2026-11-30"}]))
    p = RR.build_plan("chezgoga", catfix=cf, sales={})
    assert p["orders_cover"]["covers"] and not p["rows"][0]["sold_unknown"]


def test_tbsearch_diag_counts_quota_and_keeps_only_item_fields(state, monkeypatch):
    from src.services import diag_export as D
    from src.collectors import taobao_provider_onebound as OB
    monkeypatch.setattr(OB, "keys_missing", lambda: [])
    monkeypatch.setattr(OB, "quota_block", lambda now=None: {})
    took = []
    monkeypatch.setattr(OB, "_take", lambda manual=False: took.append(1) or len(took) <= 1)
    monkeypatch.setattr(OB, "used_today", lambda: len(took))
    body = '{"items": {"item": [{"title": "观夏 昆仑煮雪 香薰", "price": "298", "num_iid": "123", "nick": "观夏旗舰店", "buyer": "x"}]}}'
    monkeypatch.setattr(D, "_tb_transport", lambda: (lambda ep, p: (200, body)))
    r = D._tbsearch("观夏|to summer")
    assert r["rows"][0]["n"] == 1 and r["rows"][0]["items"][0]["nick"] == "观夏旗舰店" and "buyer" not in r["rows"][0]["items"][0]
    assert r["rows"][1]["why"] == "오늘 온바운드 한도 다 씀"                                         # 한도 넘으면 안 부름
    monkeypatch.setattr(OB, "quota_block", lambda now=None: {"code": "4013"})
    assert D._tbsearch("观夏")["ok"] is False


def test_tbsearch_preset_turns_ascii_name_into_chinese_queries(state, monkeypatch):
    from src.services import diag_export as D
    from src.collectors import taobao_provider_onebound as OB
    monkeypatch.setattr(OB, "keys_missing", lambda: [])
    monkeypatch.setattr(OB, "quota_block", lambda now=None: {})
    monkeypatch.setattr(OB, "_take", lambda manual=False: True)
    monkeypatch.setattr(OB, "used_today", lambda: 0)
    seen = []
    monkeypatch.setattr(D, "_tb_transport", lambda: (lambda ep, p: seen.append(p["q"]) or (200, '{"items": {"item": []}}')))
    D._tbsearch("tosummer")
    assert seen == ["观夏", "观夏 香薰", "To Summer 观夏"]


def test_sale_price_skips_rows_whose_cost_may_be_another_variant(sale_env, state):
    """12-02 오후 손검수: 크리에이티브라이팅 조명 「역마진 −555%」 = 변형을 몰라 가장 비싼 변형(묶음) 값 — 판매중 값을 그 값으로 올리지 않는다."""
    from src.services import ss_sale_margin as SM
    led = state["relist:ledger:gocosmos"]["rows"]
    led["ch:N1"]["소싱처 실측"]["via"] = "shopify products.json(시장 US · 변형 모름(우리 이름·옵션에 낱말 없음) — 최고 원가"
    p = SM.build_plan("gocosmos", fetched=sale_env)
    by = {x["channel_no"]: x for x in p["rows"]}
    assert "가장 비싼 변형" in by["N1"]["odd"] and not by["L1"]["odd"]
    assert SM.targets("gocosmos", "price", p=p) == [] and SM.targets("gocosmos", "price_big", p=p) == []
    assert p["neg_sure"] == 1 and p["odd"] == 1 and p["neg_live"] == 2                                      # R1(다시 등록 옛 줄)은 믿을 수 있는 역마진


def test_same_group_siblings_outside_hand_list_never_turn_on(state, monkeypatch):
    """12-02 오후 운영 원문: 고코스모스 켤 20줄 중 8줄이 손검수 목록 밖 형제 줄(TRAYVAX Venture 쟁반 4 · 보드게임 리프 4)."""
    from src.services import smartstore_relist as SR
    monkeypatch.setattr(SR, "rereg_channels", lambda store: {})
    judged = [
        {"channel_no": "t1", "name": "트레이백스 TRAYVAX 카드지갑 Venture Billfold", "category": "생활/건강>주방용품>주방잡화>쟁반"},
        {"channel_no": "b1", "name": "에델크로네 Vertical Module v2", "category": "생활/건강>수집품>게임>보드게임"},
        {"channel_no": "k1", "name": "다른 쟁반 원목 트레이", "category": "생활/건강>주방용품>주방잡화>쟁반"},       # TRAYVAX 아님 — 그대로
        {"channel_no": "a1", "name": "알레시 에스프레소 메이커", "category": "생활/건강>주방용품>커피용품>커피추출기"},
    ]
    for j in judged:
        j.update(origin_no="o" + j["channel_no"], exclude=[], exclude_detail=[])
    SR._apply_census("gocosmos", judged, cr={"ok": True, "rows": [], "overseas_ids": []}, bad={})
    assert [j["exclude"] for j in judged] == [["cat_check"], ["cat_check"], [], []]
    assert "같은 묶음 규칙" in judged[0]["exclude_detail"][0] and "보드게임" in judged[1]["exclude_detail"][0]
