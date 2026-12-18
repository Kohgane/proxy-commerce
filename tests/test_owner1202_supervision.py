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


# ── 2. 값 올려 켜기 ─────────────────────────────────────────────────────────────

def _prow(no, pct, *, live=True, exclude=("margin_low",), switch_to=""):
    return {"origin_no": "o" + no, "channel_no": "c" + no, "name": "상품" + no, "sale_price": 100000, "fit_price": int(100000 * (1 + pct / 100)),
            "fit_up": int(100000 * pct / 100), "fit_pct": pct, "margin": 20.0, "floor": 25.0, "cost": 50.0, "currency": "USD",
            "cost_src": "소싱처 실측", "cost_live": live, "exclude": list(exclude), "switch_to": switch_to}


def test_price_candidates_only_live_margin_only_and_room():
    """12-02 오후 감독 정정 ②: 10% 상한은 뺐다(30% 이하는 전부 · 그 위는 값 이상 검사) — 현재가·마진만 조건과 빈자리는 그대로."""
    from src.services import ss_price_relist as PR
    plan = {"at": "t", "room": 3, "on": 1, "rows": [_prow("1", 0.2), _prow("2", 9.9), _prow("3", 4.0), _prow("4", 10.1),
                                                     _prow("5", 1.0, live=False), _prow("6", 2.0, exclude=("margin_low", "dup_selling"))]}
    c = PR.candidates("gocosmos", plan=plan)
    assert [x["channel_no"] for x in c["rows"]] == ["c1", "c3"]                 # 빈자리 3 − 켤 목록 1 = 2건 · 인상 폭 작은 순
    assert c["total"] == 4 and c["over_room"] == 2 and c["by_band"] == {"≤5%": 2}


def test_price_go_raises_then_resumes_and_restores_price_when_resume_fails(state, monkeypatch):
    from src.services import ss_price_relist as PR
    from src.services import smartstore_relist as SR
    calls = []

    class Up:
        def __init__(self, fail_resume=False):
            self.price, self.fail = 100000, fail_resume

        def _modify_origin(self, no, mutate):
            op = {"salePrice": self.price, "statusType": "SUSPENSION"}     # 12-04: 값 올려 켜기는 판매중지 줄 · 목록 값 그대로일 때만
            ch = mutate(op)
            calls.append(("price", no, ch))
            if ch:
                self.price = ch["salePrice"]
            return {"success": True, "before": op} if ch else {"unchanged": True, "before": op}

        def _api_request(self, m, path, data=None):
            calls.append((m, path, data))
            return {"error": "BAD_REQUEST 판매 재개 거부"} if self.fail else {}
    monkeypatch.setattr(SR, "_resume_one", lambda up, o, sw, w: {"ok": not up.fail, "raw": "" if not up.fail else "거부"})
    t = _prow("1", 4.0)
    ok = PR._go_one(Up(), t, {})
    assert ok["ok"] and ok["before_price"] == 100000 and calls[0][2] == {"salePrice": 104000}
    calls.clear()
    up = Up(fail_resume=True)
    bad = PR._go_one(up, t, {})
    assert not bad["ok"] and bad["price_restored"] and up.price == 100000                               # 재개 실패 → 값 원래대로
    calls.clear()
    rv = PR._revert_one(Up(), {"origin_no": "o1", "before_price": 90000})
    assert rv["ok"] and calls[0][2] == {"salePrice": 90000} and calls[1][2] == {"statusType": "SUSPENSION"}


def test_price_run_first_fail_stops_and_ok_rows_go_to_watch(state, monkeypatch):
    from src.services import ss_price_relist as PR
    from src.services import smartstore_relist as SR
    from src.services import durable_job as DJ
    monkeypatch.setattr(SR, "authority", lambda store: {"locked": False})
    monkeypatch.setattr(SR, "plan", lambda store: {"at": "t", "room": 10, "on": 0, "rows": [_prow(str(i), 1.0 + i) for i in range(4)]})
    from src.utils import bg_job
    monkeypatch.setattr(bg_job, "start", lambda name, fn: (True, {}))
    assert PR.start("gocosmos", 3, "o")["ok"] is False                                                   # 건수 다르면 안 보냄
    assert PR.start("gocosmos", 4, "o", runner=lambda t: {"ok": False, "raw": "NotValid.x"})["ok"]
    rec = DJ.get(PR.RUN_KEY.format("gocosmos"))
    rec = PR._step(PR.RUN_KEY.format("gocosmos"), rec, __import__("time").time() + 5)
    assert rec["halt"] == "first_fail" and len(rec["done"]) == 1
    state.pop(PR.RUN_KEY.format("gocosmos"), None)
    assert PR.start("gocosmos", 4, "o", runner=lambda t: {"ok": True, "before_price": 100000})["ok"]
    rec = PR._step(PR.RUN_KEY.format("gocosmos"), DJ.get(PR.RUN_KEY.format("gocosmos")), __import__("time").time() + 5)
    assert rec["state"] == "done" and len(PR.done_rows("gocosmos")) == 4
    from src.services import ss_relist_watch as W
    assert {r["channel_no"] for r in W.rows()} == {"c0", "c1", "c2", "c3"}
    assert PR.candidates("gocosmos")["n"] == 0                                                           # 올린 줄은 후보에서 빠짐
    monkeypatch.setattr(SR, "authority", lambda store: {"locked": True, "line": "권한 없음"})
    assert PR.start("gocosmos", 4, "o", revert=True)["locked"]                                           # 권한 잠금이면 안 보냄


# ── 3. 다시 등록(지우지 않음) ───────────────────────────────────────────────────

def _cf_row(c, name, now, to_id="", to_path="", src="쿠팡 예측 다리", status="SUSPENSION"):
    return {"channel_no": c, "origin_no": "o" + c, "name": name, "status": status, "now": now, "to_id": to_id, "to_path": to_path,
            "why": "w", "src": src}


def test_rereg_plan_only_sure_groups_zero_records_and_leaf(state, monkeypatch):
    from src.services import ss_reregister as RR
    from src.services import smartstore_relist as SR
    monkeypatch.setattr(SR, "plan", lambda store: {"rows": []})
    pet = "생활/건강>반려동물>외출용품>리드줄"
    cf = {"ok": True, "at": "t",
          "groups": [{"rows": [_cf_row("L1", "TRAYVAX 강아지 리드줄", "생활/건강>주방용품>쟁반", "1", pet)]}],
          "redo": [_cf_row("A", "Cloud7 목줄", "화장품/미용>네일케어>네일아트", "1", pet, src="반려 단서"),
                   _cf_row("B", "edelkrone 슬라이더", "생활/건강>문구/사무>보드게임", "2", "디지털/가전>카메라>셀카봉", status="SALE"),
                   _cf_row("C", "TRAYVAX 카드지갑", "생활/건강>주방용품>쟁반", "3", "패션잡화>지갑>카드/명함지갑"),
                   _cf_row("D", "포터 메신저백", "패션잡화>크로스백", "4", "스포츠/레저>보스턴백"),               # 다리 예측만 → 대상 아님
                   _cf_row("L1", "TRAYVAX 강아지 리드줄", "생활/건강>주방용품>쟁반", "1", pet)],                 # 같은 대분류 고칠 줄 → 제외
          "none": [_cf_row("M", "MiaCara Coperta", "화장품/미용>네일케어>네일아트", src="반려 단서")]}
    p = RR.build_plan("chezgoga", catfix=cf, sales={"B": {"ss": 2, "cp": 0}})
    by = {r["channel_no"]: r for r in p["rows"]}
    assert set(by) == {"A", "B", "C", "M"} and by["A"]["group"] == "pet_nail" and by["B"]["group"] == "boardgame"
    # 12-02 오후 감독 정정 ①: 리뷰·찜 0 확인 조건 뺌 — 리프 정한 줄은 판매·리뷰·찜과 상관없이 후보(표로만 보여 줌)
    assert by["B"]["verdict"] == "다시 등록 후보" and by["B"]["sold_ss"] == 2
    assert by["A"]["verdict"] == "다시 등록 후보" and by["A"]["reviews"] is None
    assert by["M"]["verdict"] == "리프 못 정함" and by["M"]["to_id"] == "" and "반려용품 종류" in by["M"]["to_why"]
    assert p["candidates"] == 3
    RR.load("chezgoga", "signals", [{"channel_no": c, "reviews": "0", "wish": "0"} for c in ("A", "C", "M")])
    RR.load("chezgoga", "leaf", [{"channel_no": "M", "leaf_id": "50014430", "leaf_path": "생활/건강>반려동물>쿠션/방석", "why": "Coperta = 담요"}])
    p = RR.build_plan("chezgoga", catfix=cf, sales={})
    by = {r["channel_no"]: r for r in p["rows"]}
    assert by["A"]["verdict"] == by["C"]["verdict"] == by["M"]["verdict"] == "다시 등록 후보" and by["M"]["to_id"] == "50014430"
    assert p["candidates"] == 4


def test_rereg_clone_keeps_body_changes_category_price_ship_and_old_sale_row_suspended(monkeypatch):
    monkeypatch.setattr("src.services.ss_relist_guard.check_sale", lambda *a, **k: None)  # 복제 본문·확인 순서만 검사
    from src.services import ss_reregister as RR
    calls = []

    class Up:
        def _api_request(self, m, path, data=None):
            calls.append((m, path, data))
            if m == "GET" and "channel-products/8" in path:                  # 12-02 오후 감독 3: 새 줄을 다시 읽어 판매중 확인
                return {"originProduct": {"statusType": "SALE"}, "smartstoreChannelProduct": {"channelProductDisplayStatusType": "ON"}}
            if m == "GET":
                return {"originProduct": {"originProductNo": 1, "statusType": "SALE", "name": "N", "leafCategoryId": "999",
                                          "salePrice": 50000, "images": {"representativeImage": {"url": "https://shop-phinf/x.jpg"}},
                                          "deliveryInfo": {"deliveryType": "DELIVERY", "deliveryCompany": "CJGLS",
                                                           "claimDeliveryInfo": {"shippingAddressId": 111, "returnDeliveryFee": 5000,
                                                                                 "exchangeDeliveryFee": 10000}}},
                        "smartstoreChannelProduct": {"channelProductNo": 7, "channelProductName": "N"}}
            if m == "POST":
                return {"originProductNo": 2, "smartstoreChannelProductNo": 8}
            return {}
    base = {"shippingAddressId": 999, **GO_SALE}
    r = RR._go_one(Up(), {"origin_no": "1", "to_id": "50015781", "fit_price": 61000, "status": "SALE"}, base)
    assert r["ok"] and r["new_channel_no"] == "8"
    post = next(c for c in calls if c[0] == "POST")[2]
    op = post["originProduct"]
    assert op["leafCategoryId"] == "50015781" and op["salePrice"] == 61000 and op["statusType"] == "SALE" and "originProductNo" not in op
    assert op["images"]["representativeImage"]["url"] == "https://shop-phinf/x.jpg"                     # 사진 그대로
    cl = op["deliveryInfo"]["claimDeliveryInfo"]
    assert cl["shippingAddressId"] == 999 and (cl["returnDeliveryFee"], cl["exchangeDeliveryFee"]) == (30000, 50000)
    assert "channelProductNo" not in post["smartstoreChannelProduct"]
    assert calls[-1] == ("PUT", "/v1/products/origin-products/1/change-status", {"statusType": "SUSPENSION"})   # 판매중이던 옛 줄 → 판매중지


def test_replaced_rows_leave_relist_for_good(state):
    from src.services import ss_reregister as RR
    from src.services import smartstore_relist as SR
    from src.db import image_translate_queue_pg as st
    st.state_set(RR.MAP_KEY.format("chezgoga"), {"map": {"c1": {"new_channel_no": "n1"}}})
    _census(state, "chezgoga", [_t("SALE", "s1", "111", GO_SALE)])
    judged = [{"channel_no": "c1", "origin_no": "o1", "name": "x", "exclude": [], "exclude_detail": []}]
    SR._apply_census("chezgoga", judged, bad={})
    assert judged[0]["exclude"] == ["replaced"] and "replaced" in SR.LOCKED and "n1" in judged[0]["exclude_detail"][0]


def test_rereg_group_rows_never_turn_on(state, monkeypatch):
    """12-02 감독 7 원문: 고코스모스 켤 11줄 중 7줄이 다시 등록 묶음(보드게임 기본 리프 3 · 쟁반 TRAYVAX 4) — 「카테고리 확인 필요」로 빠진다."""
    from src.services import ss_reregister as RR
    from src.services import smartstore_relist as SR
    from src.services import ss_category_audit as CA
    from src.services import ss_category_scan as CS
    from src.db import image_translate_queue_pg as st
    monkeypatch.setattr(CA, "audit", lambda store, **k: {"rows": []})
    monkeypatch.setattr(CS, "bad_channels", lambda store: {})
    st.state_set(RR.PLAN_KEY.format("gocosmos"), {"rows": [
        {"channel_no": "c1", "group": "boardgame", "now": "생활/건강>수집품>게임>보드게임", "to_id": "", "to_path": ""},
        {"channel_no": "c2", "group": "trayvax", "now": "생활/건강>주방용품>주방잡화>쟁반", "to_id": "5", "to_path": "패션잡화>지갑>카드지갑"}]})
    _census(state, "gocosmos", [_t("SALE", "s9", "111", GO_SALE)])
    judged = [{"channel_no": c, "origin_no": "o" + c, "name": "x" + c, "exclude": [], "exclude_detail": []} for c in ("c1", "c2", "c3")]
    SR._apply_census("gocosmos", judged)
    assert [j["exclude"] for j in judged] == [["cat_check"], ["cat_check"], []]
    assert "보드게임" in judged[0]["exclude_detail"][0] and "패션잡화" in judged[1]["exclude_detail"][0]
    assert SR.rereg_channels("gocosmos")["c2"]["why"].endswith("쟁반에 앉은 TRAYVAX")


def test_rereg_channels_falls_back_to_catfix_groups(state, monkeypatch):
    from src.services import ss_category_fix as CF
    from src.services import smartstore_relist as SR
    monkeypatch.setattr(CF, "plan", lambda store: {"redo": [{"channel_no": "c1", "now": "a>보드게임", "name": "x"},
                                                           {"channel_no": "c2", "now": "a>향수", "name": "y"}], "none": []})
    assert list(SR.rereg_channels("gocosmos")) == ["c1"]                                         # 묶음 밖(다리 예측만) 줄은 안 뺀다


# ── 6. 사진 재료 진단 ───────────────────────────────────────────────────────────

def test_ssimgs_reps_chunks_and_name_match_reads_all_our_images(monkeypatch):
    from src.services import diag_export as D
    from src.services import smartstore_relist as SR
    rows = [{"channel_no": f"c{i}", "origin_no": f"o{i}", "name": "n", "rep_image": f"https://img/{i}.jpg", "seller_code": "KM-1",
             "src_url": "https://shop/products/x", "exclude": ["cost_name_only"] if i < 2 else ["margin_low"]} for i in range(1203)]
    monkeypatch.setattr(SR, "plan", lambda store: {"rows": rows})
    r = D._ssimgs("chezgoga|reps|2")
    assert r["parts"] == 3 and r["n"] == 203 and r["rows"][0] == ["c1000", "https://img/1000.jpg"]

    class Up:
        def __init__(self, account=None):
            pass

        def _api_request(self, m, path, data=None):
            return {"originProduct": {"images": {"representativeImage": {"url": "https://ours/rep.jpg"},
                                                 "optionalImages": [{"url": "https://ours/a.jpg"}, {"url": "https://ours/b.jpg"}]}}}
    import src.uploaders.naver_uploader as N
    monkeypatch.setattr(N, "NaverSmartStoreUploader", Up)
    r = D._ssimgs("chezgoga|nm")
    assert r["of"] == 2 and r["rows"][0]["ours"] == ["https://ours/rep.jpg", "https://ours/a.jpg", "https://ours/b.jpg"]


# ── 4. 옵션 조합 이름 ───────────────────────────────────────────────────────────

def test_census_keeps_option_names_and_ssopts_chunks(state):
    from src.services import ss_address_audit as A
    from src.services import diag_export as D

    class Up:
        def _api_request(self, m, path, data=None):
            return {"originProduct": {"deliveryInfo": {"claimDeliveryInfo": {}}, "detailAttribute": {"optionInfo": {"optionCombinations": [
                {"optionName1": "Black", "optionName2": "M", "price": 0}, {"optionName1": "Olive", "optionName2": "L", "price": 5000}]}}}}
    d = A.delivery_of(Up(), "o1")
    assert d["opt"] == [["Black/M", 0], ["Olive/L", 5000]]
    _census(state, "chezgoga", [{**_t("SALE", "o1", "111", GO_SALE), "opt": d["opt"]}, _t("SALE", "o2", "111", GO_SALE)])
    r = D._ssopts("chezgoga|0")
    assert r["with_opt"] == 1 and r["rows"][0][0] == "co1" and r["rows"][0][3][1] == ["Olive/L", 5000] and r["no_opt_field"] == 1


def test_rereg_leaf_by_keyword_only_when_one_pet_leaf(state, monkeypatch):
    from src.services import ss_reregister as RR
    from src.uploaders import naver_categories as NC
    tree = [{"id": "1", "name": "생활/건강>반려동물>강아지 용품>방석/쿠션"}, {"id": "2", "name": "생활/건강>반려동물>고양이 용품>방석/쿠션"},
            {"id": "3", "name": "생활/건강>반려동물>식기/급수기>식기/식탁"}, {"id": "4", "name": "가구/인테리어>침구>방석"}]
    monkeypatch.setattr(NC, "search", lambda q, limit=30: [t for t in tree if all(w in t["name"] for w in q.split())])
    out = RR.load("chezgoga", "leaf", [{"channel_no": "a", "leaf_q": "식기", "why": "Gusto = bowl"},
                                       {"channel_no": "b", "leaf_q": "방석", "why": "Coperta = blanket"}])
    rows = state[RR.LEAF_KEY.format("chezgoga")]["rows"]
    assert out["n"] == 1 and rows["a"]["leaf_id"] == "3" and "b" not in rows          # 방석은 반려동물 아래 둘 → 안 정함


# ── 6. 대표 사진 바꾸기 ─────────────────────────────────────────────────────────

def test_rep_pick_moves_official_first_card_last_and_marks_resend(monkeypatch):
    import json
    from src.services import photo_fix as PF
    from src.services import smartstore_relist as SR
    from src.seller_console import collect_history_store as CH
    store = {"it1": {"id": "it1", "extra_json": json.dumps({
        "images": ["https://shop/card.jpg", "https://shop/a.jpg", "https://shop/b.jpg"],
        "uploaded": [{"market": "smartstore_chezgoga", "product_id": "13", "at": "2026-11-01T00:00:00+00:00"}]})}}
    monkeypatch.setattr(SR, "plan", lambda s: {"rows": [{"channel_no": "c1", "item_id": "it1"}]})
    monkeypatch.setattr(CH, "get", lambda i, **k: store.get(i))
    saved = {}
    monkeypatch.setattr(CH, "update", lambda i, **f: saved.update(f) or True)
    r = PF.rep_pick("chezgoga", "c1", "https://kate/official1.jpg", "https://shop/card.jpg", "MELT WARNING 카드")
    ex = json.loads(saved["extra_json"])
    assert r["ok"] and ex["images"] == ["https://kate/official1.jpg", "https://shop/a.jpg", "https://shop/b.jpg", "https://shop/card.jpg"]
    assert saved["image_url"] == "https://kate/official1.jpg" and ex["rep_fix"]["before"] == "https://shop/card.jpg"
    from src.seller_console import listing_status as MS
    monkeypatch.setattr(MS, "records", lambda e: [{"market": "smartstore_chezgoga", "product_id": "13", "at": "2026-11-01T00:00:00+00:00"}])
    t = PF.resend_targets(ex)
    assert [x["product_id"] for x in t] == ["13"] and t[0]["why"] == "대표 사진 바꿈"            # 다시 보내기 대상(전송은 오너 탭)
    assert PF.rep_pick("chezgoga", "zz", "https://x/y.jpg")["ok"] is False                       # 수집 행 못 찾으면 안 바꿈
