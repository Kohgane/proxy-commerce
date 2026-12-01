"""오너 11-30 감독 — 계약.

1. 재개 잠금은 줄 단위 — 권한이 필요한 줄(해외 출고지 · 켤 때 해외로 맞출 줄 · 출고지 모름)만 막는다 · 같은 상품 판매중이면 「중복」 ·
   카테고리 어긋남이면 「카테고리 확인 필요」.
2. 고코스모스도 같은 규칙(RUN_STORES) · 셰고가에서 고친 판정(MEMO 문맥·견본 실측·가격 이상)이 고코스모스에도 같은 함수로.
3. 카테고리 어긋남: PT- 코드·반려 낱말 → 「생활/건강>반려동물」 아래(네이버에 「반려동물용품」 루트는 없음) · 제안은 운영 트리 리프 · 지금 가능/권한 뒤.
7. 「1건만 보내 보기」 성공 → 목록 다시 만들기 · 이틀 넘은 목록은 재개 안 함 · 재개분 2시간 지켜보기 → 반려 목록.
8. 판매중 해외 출고지로 맞추기: 국내 재고 줄은 「유지」 · 1건 먼저 · 연속 5건 · 되돌리기 · 권한 잠금 · 다른 칸은 안 바꿈.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

import pytest


@pytest.fixture
def state(monkeypatch):
    s = {}
    import src.db.image_translate_queue_pg as st
    monkeypatch.setattr(st, "state_get", lambda k: s.get(k))
    monkeypatch.setattr(st, "state_set", lambda k, v: s.__setitem__(k, v))
    return s


AUTH = "NotValid.address.overseas.salesAuthority · 해외상품 판매권한을 신청하셔야"
BOOK = [{"id": "111", "name": "국내", "kind": "GENERAL", "overseas": False}, {"id": "999", "name": "해외", "kind": "RELEASE", "overseas": True},
        {"id": "222", "name": "반품", "kind": "REFUND_OR_EXCHANGE", "overseas": False}]


def _census(state, store, rows):
    from src.services import ss_address_audit as A
    state[A.census_key(store)] = {"state": "done", "finished_at": datetime.now(timezone.utc).isoformat(), "book": BOOK, "targets": rows}


def _t(s, o, c, n, sh, k="", g="생활/건강>생활용품"):
    return {"s": s, "o": o, "c": c, "n": n, "k": k, "g": g, "sh": sh, "rt": "222"}


# ── 1. 줄 단위 잠금 · 중복 · 카테고리 ─────────────────────────────────────────

def test_apply_census_ship_dup_and_category(state):
    from src.services import smartstore_relist as SR
    _census(state, "chezgoga", [
        _t("SALE", "o1", "c1", "HiFiGo xDuoo LINK10 Dual", "111"),
        _t("SUSPENSION", "o2", "c2", "하이파이고 HiFiGo xDuoo LINK10 Dual", "111"),
        _t("SUSPENSION", "o3", "c3", "Cloud7 Dog Collar Central Park", "999", "PT-CLOUD7-0072", "화장품/미용>네일케어>네일아트"),
        _t("SUSPENSION", "o4", "c4", "KeyUnity KR04 Titanium", "111"),
    ])
    judged = [{"origin_no": o, "channel_no": c, "name": n, "seller_code": "", "exclude": [], "exclude_detail": []}
              for o, c, n in (("o2", "c2", "HiFiGo xDuoo LINK10 Dual"), ("o3", "c3", "Cloud7 Dog Collar Central Park"), ("o4", "c4", "KeyUnity KR04 Titanium"))]
    SR._apply_census("chezgoga", judged, bad={"c3": {"now": "화장품/미용>네일케어>네일아트", "want_root": "생활/건강>반려동물", "suggest_id": ""}})
    by = {x["channel_no"]: x for x in judged}
    assert by["c2"]["exclude"] == ["dup_selling"] and "c1" in by["c2"]["exclude_detail"][0]          # 같은 상품 판매중
    assert by["c3"]["ship"] == "overseas" and "cat_check" in by["c3"]["exclude"]
    assert by["c4"]["ship"] == "domestic" and by["c4"]["switch_to"] == "999"                         # 켤 때 해외로 맞춤
    assert SR.needs_authority(by["c4"]) and SR.needs_authority(by["c3"])
    SR.SWITCH_ON_RESUME, old = (), SR.SWITCH_ON_RESUME
    try:
        j = [{"origin_no": "o4", "channel_no": "c4", "name": "x", "exclude": [], "exclude_detail": []}]
        SR._apply_census("chezgoga", j, bad={})
        assert not SR.needs_authority(j[0])                                                            # 맞추기 규칙이 없으면 국내 줄은 지금 가능
    finally:
        SR.SWITCH_ON_RESUME = old
    assert "dup_selling" in SR.LOCKED and SR.REASON_KO["cat_check"].startswith("카테고리 확인 필요")


def _plan(state, store, rows, age_days=0.1):
    from src.services import smartstore_relist as SR
    at = (datetime.now(timezone.utc) - timedelta(days=age_days)).isoformat()
    state[SR._PLAN_KEY.format(store)] = {"at": at, "rows": rows, "on": len(rows)}
    return SR


def _on(o, ship, switch=""):
    return {"origin_no": o, "channel_no": "c" + o, "name": "상품 " + o, "action": "on", "ship": ship, "switch_to": switch}


def _lock(state, store):
    from src.services import smartstore_relist as SR
    state[SR._RUN_KEY.format(store)] = {"state": "finished", "done": [{"channel_no": "x", "ok": False, "raw": AUTH}], "total": 1}


def test_locked_store_sends_only_rows_without_authority(state, monkeypatch):
    SR = _plan(state, "chezgoga", [_on("1", "overseas"), _on("2", "domestic"), _on("3", "domestic", "999")])
    _lock(state, "chezgoga")
    from src.utils import bg_job
    monkeypatch.setattr(bg_job, "start", lambda name, fn: (True, {}))
    assert SR.start("chezgoga", 3, "o")["ok"] is False                                  # 잠김 — 3건이 아니라 1건(국내·맞추기 없음)만
    d = SR.start("chezgoga", 1, "o")
    assert d["ok"] and SR.run_state("chezgoga")["targets"][0]["origin_no"] == "2"
    SR2 = _plan(state, "chezgoga", [_on("1", "overseas"), _on("3", "domestic", "999")])
    state[SR2._RUN_KEY.format("chezgoga")] = {"state": "finished", "done": [{"channel_no": "x", "ok": False, "raw": AUTH}]}
    r = SR2.start("chezgoga", 2, "o")
    assert r["ok"] is False and r["locked"] and "0건" in r["error"]                    # 맞출 줄뿐이면 지금 0건


def test_stale_plan_refused(state):
    SR = _plan(state, "gocosmos", [_on("1", "overseas")], age_days=2.5)
    r = SR.start("gocosmos", 1, "o")
    assert r["ok"] is False and r["stale"] and "다시 만들기" in r["error"]


def test_gocosmos_runs_and_switches_domestic_rows_before_resuming(state, monkeypatch):
    SR = _plan(state, "gocosmos", [_on("1", "overseas"), _on("2", "domestic", "999")])
    assert "gocosmos" in SR.RUN_STORES

    class Up:
        def __init__(self):
            self.calls = []

        def _modify_origin(self, no, mutate):
            op = {"deliveryInfo": {"claimDeliveryInfo": {"shippingAddressId": 111, "returnAddressId": 222}}}
            ch = mutate(op)
            self.calls.append(("MOD", no, ch))
            return {"success": True, "before": op}

        def _api_request(self, m, path, data=None):
            self.calls.append((m, path))
            return {}

        def count_products(self, s):
            return 0
    up = Up()
    import src.uploaders.naver_uploader as N
    monkeypatch.setattr(N, "NaverSmartStoreUploader", lambda account=None: up)
    from src.utils import bg_job
    monkeypatch.setattr(bg_job, "start", lambda name, fn: (True, {}))
    assert SR.start("gocosmos", 2, "o")["ok"]
    SR._run("gocosmos")
    mods = [c for c in up.calls if c[0] == "MOD"]
    assert len(mods) == 1 and mods[0][1] == "2"
    cl = mods[0][2]["deliveryInfo"]["claimDeliveryInfo"]
    assert cl["shippingAddressId"] == 999 and cl["returnAddressId"] == 222                    # 반품지는 그대로 · 출고지만
    puts = [c for c in up.calls if c[0] == "PUT"]
    assert [p[1] for p in puts] == ["/v1/products/origin-products/1/change-status", "/v1/products/origin-products/2/change-status"]


def test_judge_rules_same_for_gocosmos():
    from src.services import smartstore_relist as SR
    from src.services import risk_gate as RG
    row = {"origin_no": "o", "channel_no": "c", "name": "메모 Memo 오데옹 Odéon 오 드 퍼퓸 30ml", "sale_price": 300000, "category": ""}
    j = SR._judge_row(row, None, {}, [], ["Memo Paris"], [], None)
    assert "brand" in j["exclude"]
    assert RG.blacklist_words("MEMO Odéon 30ml", ["Memo Paris"]) == ["Memo Paris"]
    assert SR.live_mismatch("x 30ml", "https://s/products/x-sample-1-5ml")
    assert SR.price_ratio({"cost": 19.95, "currency": "USD", "prev": {"cost": 69.95, "currency": "USD"}}) < 0.5
    # 판정 함수는 스토어를 받지 않는다 — 고코스모스 목록도 같은 _judge_row·_apply_census를 탄다(스토어별 분기 없음)
    import inspect
    assert "store" not in inspect.signature(SR._judge_row).parameters


def test_probe_success_rebuilds_list_and_watch_added(state, monkeypatch):
    SR = _plan(state, "chezgoga", [_on("1", "overseas"), _on("2", "overseas")])
    _lock(state, "chezgoga")
    built = []
    monkeypatch.setattr(SR, "start_build", lambda store, by_uid="": built.append(store) or {"ok": True})
    from src.utils import bg_job
    monkeypatch.setattr(bg_job, "start", lambda name, fn: (True, {}))

    class Up:
        def count_products(self, s):
            return 0
    import src.uploaders.naver_uploader as N
    monkeypatch.setattr(N, "NaverSmartStoreUploader", lambda account=None: Up())
    assert SR.start("chezgoga", 1, "o", probe=True)["ok"]
    SR._run("chezgoga", lambda o: {"ok": True})
    r = SR.run_state("chezgoga")
    assert built == ["chezgoga"] and "잠금이 풀렸어요" in r["push"]["body"]
    from src.services import ss_relist_watch as W
    assert [x["channel_no"] for x in W.rows()] == ["c1"]


def test_relist_watch_records_rejection_when_back_to_suspension(state, monkeypatch):
    from src.services import ss_relist_watch as W
    from src.services import risk_gate as RG
    W.add("chezgoga", [{"channel_no": "c1", "name": "A", "ok": True}, {"channel_no": "c2", "name": "B", "ok": True}])
    rec = []
    monkeypatch.setattr(RG, "record_rejected", lambda **k: rec.append(k) or {"ok": True})

    class Up:
        def _api_request(self, m, path, data=None):
            return {"originProduct": {"statusType": "SUSPENSION" if path.endswith("/c1") else "SALE"}}
    out = W.tick(up_for=lambda s: Up())
    assert out["back_to_bad"] == ["c1"] and rec[0]["product_no"] == "c1" and rec[0]["market"] == "스마트스토어(셰고가)"
    assert [r["channel_no"] for r in W.rows()] == ["c2"]
    s = W.rows()
    s[0]["until"] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    state[W.KEY] = {"rows": s}
    assert W.tick(up_for=lambda s: Up())["left"] == 0                                         # 2시간 무사 → 뺌


# ── 3. 카테고리 ───────────────────────────────────────────────────────────────

#: 운영 네이버 트리(볼트 srv_snap/nv/nv_cats.json · 5,003 리프) 그대로의 경로·번호 — 반려는 전부 「생활/건강>반려동물>…」
LEAVES = {"50015542": "생활/건강>반려동물>외출용품>목줄", "50015920": "생활/건강>반려동물>외출용품>가슴줄",
          "50015781": "생활/건강>반려동물>외출용품>리드줄", "50007157": "생활/건강>반려동물>패션용품>레인코트",
          "50015601": "생활/건강>반려동물>외출용품>이동장/이동가방", "50006725": "생활/건강>반려동물>리빙용품>쿠션/방석",
          "50006675": "생활/건강>반려동물>강아지 장난감/훈련>장난감/토이", "50006720": "생활/건강>반려동물>고양이 장난감>토이/쿠션/공",
          "50000403": "화장품/미용>네일케어>네일아트"}


def test_category_mismatch_and_suggestion():
    from src.services import ss_category_audit as CA
    pet = CA.PET_ROOT
    assert pet == "생활/건강>반려동물"
    m = CA.mismatch("Cloud7 Dog Collar Central Park", "화장품/미용>네일케어>네일아트", "PT-CLOUD7-0072")
    assert m and m["want_root"] == pet and m["now_root"] == "화장품/미용>네일케어" and "PT-CLOUD7" in m["why"]
    assert CA.mismatch("MiaCara Parete", "화장품/미용>네일케어>네일아트", "PT-MIACARA-0010")                 # 이름에 단서 없어도 코드로
    # 11-30 고침: 제자리(생활/건강>반려동물>…)에 있는 반려용품은 어긋남이 아니다(옛 판은 루트 한 칸을 「반려동물용품」과 견줘 전부 걸었다)
    assert CA.mismatch("Cloud7 Dog Collar", "생활/건강>반려동물>외출용품>목줄", "PT-CLOUD7-1") is None
    assert CA.mismatch("Cloud7 Dog Collar", "생활/건강>공구>수작업공구", "PT-CLOUD7-1")                       # 같은 루트라도 반려 밖이면 어긋남
    assert CA.mismatch("KeyUnity KR04 Titanium", "생활/건강>공구", "") is None                               # 단서 없으면 안 걸림
    assert CA.mismatch("포터 PORTER 요시다 FREE STYLE SLING BAG", "패션잡화>남성가방>슬링백", "PT-707-15165") is None   # PT- 앞머리만으론 아님(포터)
    assert CA.mismatch("CAT6 Ethernet Cable 2m", "디지털/가전>PC부품>케이블", "") is None                     # cat·collar·harness는 다른 물건에도
    assert CA.mismatch("Linen Band Collar Shirt", "패션의류>남성의류>셔츠", "") is None
    assert CA.suggest("Cloud7 Dog Collar", pet, LEAVES)["leaf_id"] == "50015542"
    assert CA.suggest("Cloud7 Dog Harness Tivoli", pet, LEAVES)["leaf_id"] == "50015920"                     # 하네스 리프는 없음 → 가슴줄
    assert CA.suggest("Cloud7 Dog Raincoat Dublin", pet, LEAVES)["leaf_id"] == "50007157"
    assert CA.suggest("MiaCara Cat Toy Ball", pet, LEAVES)["leaf_id"] == "50006720"                          # 고양이 장난감은 고양이 갈래로
    assert CA.suggest("Cloud7 Dog Toy", pet, LEAVES)["leaf_id"] == "50006675"
    s = CA.suggest("Cloud7 Dog Collar", pet, LEAVES)
    assert "「Collar」" in s["why"] and "(?<!" not in s["why"]                                              # 근거는 상품명 낱말 그대로
    assert CA.suggest("MiaCara Parete", pet, LEAVES)["leaf_id"] == ""                                       # 못 정하면 오너가
    assert CA.suggest("Cloud7 Dog Blanket", pet, LEAVES)["leaf_id"] == ""                                   # 담요 리프 없음 — 지어내지 않음


def test_category_audit_marks_now_or_after_authority():
    from src.services import ss_category_audit as CA
    cr = {"ok": True, "book": BOOK, "overseas_ids": ["999"], "domestic_ids": ["111", "222"], "rows": [
        _t("SALE", "o1", "c1", "Found My Animal Leash", "111", "PT-FOUNDMY-0001", "화장품/미용>네일케어>네일아트"),
        _t("SUSPENSION", "o2", "c2", "Cloud7 Dog Collar", "999", "PT-CLOUD7-0072", "화장품/미용>네일케어>네일아트"),
        _t("SALE", "o4", "c4", "Cloud7 Dog Leash", "111", "PT-CLOUD7-0001", "생활/건강>반려동물>외출용품>리드줄"),
        _t("SALE", "o3", "c3", "KeyUnity KR04", "111", "", "생활/건강>공구")]}
    a = CA.audit("chezgoga", cr=cr, leaves=LEAVES)
    by = {r["channel_no"]: r for r in a["rows"]}
    assert a["n"] == 2 and by["c1"]["when"] == "지금 가능" and by["c2"]["when"] == "권한 뒤" and not a["authority"]
    assert "c4" not in by                                                                                  # 제자리 반려용품은 안 걸림
    assert by["c1"]["suggest_id"] == "50015781" and by["c2"]["suggest_id"] == "50015542"
    assert a["groups"] == {"화장품/미용>네일케어 → 생활/건강>반려동물": 2}
    cr["rows"].append(_t("SALE", "o9", "c9", "x", "999"))
    assert CA.audit("gocosmos", cr=cr, leaves=LEAVES)["rows"][1]["when"] == "지금 가능"                   # 해외 출고지 판매중 있음 = 권한 있음


# ── 8. 해외 출고지로 맞추기 ────────────────────────────────────────────────────

def test_ship_switch_plan_keeps_domestic_stock(state):
    from src.services import ss_ship_switch as SW
    _census(state, "gocosmos", [_t("SALE", "o1", "c1", "Cloud7 Collar", "111"), _t("SALE", "o2", "c2", "[국내 재고] 멜리타 유리 서버 1L", "111"),
                                _t("SALE", "o3", "c3", "이미 해외", "999"), _t("SUSPENSION", "o4", "c4", "중지", "111")])
    p = SW.build_plan("gocosmos")
    assert p["ok"] and [r["origin_no"] for r in p["targets"]] == ["o1"] and p["after"] == "999"
    assert p["keep"][0]["origin_no"] == "o2" and p["keep"][0]["keep_why"].startswith("국내 발송 — 유지")


def test_ship_switch_locked_first_fail_and_revert(state, monkeypatch):
    from src.services import ss_ship_switch as SW
    _census(state, "chezgoga", [_t("SALE", f"o{i}", f"c{i}", f"상품{i}", "111") for i in range(8)])
    SW.build_plan("chezgoga")
    _lock(state, "chezgoga")
    r = SW.start("chezgoga", 8, "o")
    assert r["ok"] is False and r["locked"] and "상품판매권한 신청" in r["error"]                          # 권한 잠금 그대로
    from src.services import smartstore_relist as SR
    state.pop(SR._RUN_KEY.format("chezgoga"))
    from src.utils import bg_job
    monkeypatch.setattr(bg_job, "start", lambda name, fn: (True, {}))
    assert SW.start("chezgoga", 8, "o", runner=lambda t: {"ok": False, "raw": AUTH})["ok"]
    rec = state[SW.RUN_KEY.format("chezgoga")]
    while rec.get("state") == "running":
        rec = SW._step(SW.RUN_KEY.format("chezgoga"), rec, time.time() + 5)
    assert rec["halt"] == "first_fail" and len(rec["done"]) == 1 and rec["tally"] == "1건 보냄 · 성공 0 · 실패 1 · 안 보냄 7"
    calls = []

    def ok(t):
        calls.append(t)
        return {"ok": True, "before": "111"}
    assert SW.start("chezgoga", 8, "o", runner=ok)["ok"]
    rec = state[SW.RUN_KEY.format("chezgoga")]
    while rec.get("state") == "running":
        rec = SW._step(SW.RUN_KEY.format("chezgoga"), rec, time.time() + 5)
    assert rec["state"] == "done" and all(t["to"] == "999" for t in calls)
    calls.clear()
    assert SW.start("chezgoga", 8, "o", revert=True, runner=ok)["ok"]
    rec = state[SW.RUN_KEY.format("chezgoga")]
    while rec.get("state") == "running":
        rec = SW._step(SW.RUN_KEY.format("chezgoga"), rec, time.time() + 5)
    assert rec["revert"] and len(calls) == 8 and all(t["to"] == "111" for t in calls)                      # 원래 출고지로


def test_switch_one_changes_only_shipping_address():
    from src.services import ss_ship_switch as SW

    class Up:
        def _modify_origin(self, no, mutate):
            op = {"deliveryInfo": {"deliveryType": "DELIVERY", "deliveryFee": {"baseFee": 0},
                                   "claimDeliveryInfo": {"shippingAddressId": 111, "returnAddressId": 222, "returnDeliveryFee": 25000}}}
            self.change = mutate(op)
            return {"success": True, "before": op}
    up = Up()
    assert SW._switch_one(up, "o1", "999") == {"ok": True, "raw": "", "before": "111"}
    di = up.change["deliveryInfo"]
    assert di["claimDeliveryInfo"] == {"shippingAddressId": 999, "returnAddressId": 222, "returnDeliveryFee": 25000}
    assert di["deliveryType"] == "DELIVERY" and di["deliveryFee"] == {"baseFee": 0} and list(up.change) == ["deliveryInfo"]


# ── 진단 ─────────────────────────────────────────────────────────────────────

def test_census_rows_and_deliv_compare(state):
    from src.services import ss_address_audit as A
    _census(state, "gocosmos", [_t("SALE", "o1", "c1", "해외 상품", "999"), _t("SALE", "o2", "c2", "국내 상품", "111")])
    cr = A.census_rows("gocosmos")
    assert cr["ok"] and cr["overseas_ids"] == ["999"] and A.ship_scope("111", cr) == "domestic"

    class Up:
        def _api_request(self, m, path, data=None):
            o = path.rsplit("/", 1)[1]
            ov = o == "o1"
            return {"originProduct": {"deliveryInfo": {"deliveryType": "DELIVERY", "deliveryFee": {"baseFee": 0 if ov else 3000},
                                                       "claimDeliveryInfo": {"shippingAddressId": 999 if ov else 111, "returnAddressId": 222}},
                                      "detailAttribute": {"importer": "x", "customsCode": "K-26"}}}
    d = A.deliv_compare("gocosmos", up=Up())
    keys = [x["key"] for x in d["diff"]]
    assert keys == ["deliveryFee.baseFee"]                                                          # 출고지 id 말고 갈리는 칸만
    assert "originProduct.detailAttribute.customsCode" in d["hint_keys"]


def test_old_census_without_rows_is_redone(state, monkeypatch):
    from src.services import ss_address_audit as A
    state[A.census_key("chezgoga")] = {"state": "done", "finished_at": datetime.now(timezone.utc).isoformat(), "targets": [{"s": "SALE", "o": "1"}]}
    assert not A.census_rows("chezgoga")["ok"]
    from src.utils import bg_job
    monkeypatch.setattr(bg_job, "start", lambda name, fn: (False, {}))
    assert A.start_census("chezgoga").get("already") is None                                       # 줄 없는 옛 판 → 다시 띄움


def test_diag_names_registered():
    from src.services.diag_export import NAMES, _BUILDERS
    for n in ("sscat", "ssprod", "ssship"):
        assert n in NAMES and n in _BUILDERS
    from src.services import durable_job as DJ
    assert DJ._KIND_MODULES["ss_ship_switch"] == "src.services.ss_ship_switch"


# ── 4. 실측 스크립트 — 변형 고르기 · 리다이렉트에 쿠키 다시 붙이기 ────────────────

def _srclive():
    import importlib.util
    spec = importlib.util.spec_from_file_location("src_live2_1127_t", "ops/oracle_a1/src_live2_1127.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_pick_variant_skips_addon_and_uses_ledger_variant():
    m = _srclive()
    m.VARS[("creative.lighting", "bombard-cannon-humidifier")] = [
        {"id": "1", "title": "Black", "sku": "bombard-cannon-humidifier-black", "av": True, "price": 74.95},
        {"id": "2", "title": "White", "sku": "bombard-cannon-humidifier-white", "av": True, "price": 74.95},
        {"id": "3", "title": "Liquid Scent - 3 - pack", "sku": "bombard-cannon-humidifier-liquid-scent-3-pack", "av": True, "price": 19.95}]
    p, av, how = m.pick_variant("creative.lighting", "bombard-cannon-humidifier", {"code": "bombard-cannon-hum", "cost": 54.95})
    assert p == 74.95 and how == "부속 변형 빼고 값 하나"                                   # 19.95 향 팩이 아니라 본품
    m.VARS[("s", "h")] = [{"id": "7", "title": "S", "sku": "a", "av": True, "price": 30.0}, {"id": "8", "title": "L", "sku": "b", "av": True, "price": 40.0}]
    assert m.pick_variant("s", "h", {"url": "https://s/products/h?variant=8"})[0] == 40.0
    assert m.pick_variant("s", "h", {"cost": 30.0})[2] == "장부 옛 원가와 같은 변형"
    p, av, how = m.pick_variant("s", "h", {"cost": 35.0})
    assert p is None and how.startswith("변형 못 정함")                                        # 못 정하면 안 넣음


def test_redirect_followed_with_same_cookie():
    m = _srclive()

    class R:
        def __init__(self, code, loc="", body=None):
            self.status_code, self.headers, self.ok, self._b = code, {"Location": loc} if loc else {}, code < 400, body

        def json(self):
            return self._b
    seen = []

    class S:
        def get(self, url, timeout=25, headers=None, allow_redirects=True):
            seen.append((url, (headers or {}).get("Cookie")))
            return R(301, "https://shop.com/cart.js") if url.startswith("https://www.") else R(200, body={"currency": "USD"})
    m.S = S()
    m.COOKIE[0] = "localization=US; cart_currency=USD"
    r = m._get_follow("https://www.shop.com/cart.js", 15)
    assert r.json()["currency"] == "USD" and seen[1] == ("https://shop.com/cart.js", "localization=US; cart_currency=USD")


# ── 3. 등록 쪽 — 같은 오매칭이 새로 나가지 않게 ──────────────────────────────────

def test_registration_holds_pet_into_nail_art(monkeypatch):
    """05-17 등록 119줄(반려 목줄 → 네일아트)과 같은 모양: 자동으로 정한 리프가 상품 갈래와 어긋나면 보내기 전에 보류."""
    from src.uploaders import naver_categories as NC
    leaves = {"50000403": "화장품/미용>네일케어>네일아트", "50015542": "생활/건강>반려동물>외출용품>목줄"}
    monkeypatch.setattr(NC, "tree", lambda *a, **k: {"leaves": leaves, "parents": []})
    auto = {}
    monkeypatch.setattr(NC, "pick", lambda p: (auto.get("cid", ""), auto.get("src", "")))
    pet = {"title": "Cloud7 Dog Collar Central Park Black Silver", "sku": "PT-CLOUD7-0072"}
    auto.update(cid="50000403", src="coupang")
    h = NC.hold(pet)
    assert h and h["code"] == NC.REASON_MISMATCH == "category_mismatch" and "생활/건강>반려동물" in h["line"]
    auto.update(cid="50000403", src="learned")
    assert NC.hold(pet)["code"] == "category_mismatch"
    auto.update(cid="50015542", src="coupang")
    assert NC.hold(pet) is None                                                         # 제자리
    auto.update(cid="50000403", src="manual")
    assert NC.hold(pet) is None                                                         # 오너가 직접 고른 리프는 오너 뜻
    auto.update(cid="50000403", src="coupang")
    assert NC.hold({"title": "OPI Nail Lacquer Big Apple Red"}) is None                 # 단서 없으면 안 걸림
    from src.seller_console.upload_dispatcher import UploadDispatcher
    hs = UploadDispatcher.readiness_holds({**pet, "images": ["https://x/a.jpg"], "price": 100000}, "smartstore")
    cat = [h for h in hs if h.get("fix") == "naver_category"]
    assert cat and cat[0]["code"] == "category_mismatch"                                # 사전검증·등록 직전 게이트도 같은 보류


def test_category_audit_production_false_positives_1201():
    """12-01 운영 전수(sscat 두 스토어)에서 걸린 오탐을 그대로 — 동물 말 하나·분류기 갈래로는 안 건다. 진짜(TRAYVAX 목줄이 「쟁반」)는 건다."""
    from src.services import ss_category_audit as CA
    fp = [("Softears RSV-MK2 / RSV-MKII 5BA Drivers", "디지털/가전>음향가전>이어폰/이어셋>유선이어폰/이어셋"),       # tea 포함
          ("펠로우 오푸스2 전동 커피그라인더 코니컬버 원두분쇄기 홈카페", "디지털/가전>주방가전>커피머신/메이커>원두분쇄기"),
          ("누누 NouNou Tea Jug 저그 장줄리앙", "생활/건강>주방용품>주전자/티포트>티포트"),
          ("바나나 먼지제거 롤러 귀여운 테이프클리너 고양이털 옷먼지 돌돌이 리필 가능", "생활/건강>청소용품>테이프클리너"),
          ("stacked matsui DOGS Plush Coin Purse Flat 인테리어소품", "패션잡화>지갑>동전지갑"),
          ("니콜라토이 What The Dog Doing Slider EDC 피젯토이", "생활/건강>수집품>게임>보드게임"),
          ("BK BEAUTY BRUSHES 컨실러바이럴 Kitten Paw 페이스 브러시", "화장품/미용>베이스메이크업>컨실러"),
          ("BLACK DOG 블랙 독 마자 포터블 스툴 야외 낚시 의자 캠핑 접이식 벤치", "스포츠/레저>캠핑>캠핑가구>캠핑의자")]
    for name, cat in fp:
        assert CA.mismatch(name, cat, "") is None, name
    for name in ("트레이백스 TRAYVAX 강아지 리드줄 목줄 Essential Dog Collar", "트레이백스 TRAYVAX 강아지 리드줄 목줄 Kilo Niner Leash EDC"):
        m = CA.mismatch(name, "생활/건강>주방용품>주방잡화>쟁반", "")
        assert m and m["want_root"] == CA.PET_ROOT and "+" in m["why"], name
    from src.uploaders import naver_categories as NC
    assert NC  # 등록 보류도 같은 함수 — 커피 그라인더가 등록에서 막히지 않는다
    assert CA.mismatch("펠로우 오푸스2 전동 커피그라인더", "디지털/가전>주방가전>커피머신/메이커>원두분쇄기", "") is None


def test_relist_ship_split_label_follows_store_lock(state, monkeypatch):
    """12-01 운영: 고코스모스(권한 있음 · 안 잠김)인데 「지금 0 · 권한 뒤 8」로 보였다(보내기 버튼은 8건 맞음). 안 잠긴 스토어는 「지금 N건」."""
    from datetime import datetime, timezone
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    from src.order_webhook import app
    import src.seller_console.views as V
    from src.services import smartstore_relist as SR
    monkeypatch.setattr(V, "_is_admin_user", lambda: True)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rows = [{"action": "on", "channel_no": f"c{i}", "origin_no": f"o{i}", "name": "x", "exclude": [], "exclude_detail": [],
             "ship": "domestic", "switch_to": "999", "modified": now[:10], "sale_price": 10000, "seller_code": "", "margin": 0.3,
             "cost_note": "", "cost_src": "", "policy_price": None, "price_diff": None, "owner_ok": False, "our_reason": "", "raw": ""}
            for i in range(8)]
    plan = {"at": now, "total": 392, "read": 392, "on": 8, "skip": 0, "room": 29, "limit": 1000, "now_count": 971, "secs": 24.4,
            "tiers": {"1": 0, "3": 4, "4": 4}, "by_reason": {}, "status_counts": {"SALE": 971, "SUSPENSION": 392}, "ledger_hit": 244,
            "on_unmeasured": 8, "ours": 1, "mirrors": 0, "owner_ok": 0, "price_diff": 5, "photos_checked": 0, "complete": True,
            "error": "", "on_now": 0, "on_after_auth": 8, "on_switch": 6, "census_note": "", "rows": rows}
    monkeypatch.setattr(SR, "plan", lambda store: dict(plan))
    c = app.test_client()
    lock = {"locked": False}
    monkeypatch.setattr(SR, "authority", lambda store: dict(lock))
    h = c.get("/seller/admin/smartstore-relist?store=gocosmos", headers={"Accept": "text/html"}).get_data(as_text=True)
    cell = h[h.index('data-role="rl-ship-split"'):][:400]
    assert "지금 켤 수 있음 8건" in cell and "권한 뒤" not in cell and "6건은 국내 출고지" in cell
    lock.update(locked=True, line="셰고가에 해외상품 판매권한이 없어요")
    h = c.get("/seller/admin/smartstore-relist?store=chezgoga", headers={"Accept": "text/html"}).get_data(as_text=True)
    cell = h[h.index('data-role="rl-ship-split"'):][:400]
    assert "지금 켤 수 있음 0건" in cell and "권한 뒤 켤 수 있음 8건" in cell
