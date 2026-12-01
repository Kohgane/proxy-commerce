"""오너 12-01 감독 — 계약.

2. 카테고리 판정에서 브랜드 칸을 뺀다 — 「트레이백스 TRAYVAX …」가 사전의 「트레이」에 걸려 「주방잡화>쟁반」(운영 12-01 블루호스트 확인).
"""
from __future__ import annotations


def test_strip_brand_removes_brand_and_its_transliteration_only():
    from src.uploaders.naver_categories import strip_brand as S
    # 운영 이름 그대로(브랜드 칸 없이도 음역 짝이면 뺌)
    assert S("트레이백스 TRAYVAX 카드지갑 미니지갑 Contour Wallet - Raw 해외직구") == "카드지갑 미니지갑 Contour Wallet - Raw 해외직구"
    assert S("트레이백스 TRAYVAX The Merit Badge Hoodie 해외직구 정품") == "The Merit Badge Hoodie 해외직구 정품"
    assert S("[해외직구] 트레이백스 TRAYVAX 벨트") == "[해외직구] 벨트"
    # 브랜드 칸을 알면 그 낱말 + 바로 앞 한글 음역
    assert S("가방 바론피그 BARON FIG Venture Backpack 해외직구 정품", "BARON FIG") == "가방 Venture Backpack 해외직구 정품"
    assert S("토라스 Product 1 폰액세서리 충전기 해외직구 정품", "TORRAS") == "Product 1 폰액세서리 충전기 해외직구 정품"
    # 지우면 안 되는 것 — 카테고리 낱말이 앞에 있음 · 소리가 다름 · 짧은 약어
    assert S("카드지갑 TRAYVAX Contour") == "카드지갑 TRAYVAX Contour"
    assert S("가방 바론피그 BARON FIG Venture Backpack") == "가방 바론피그 BARON FIG Venture Backpack"
    assert S("강아지 LED 목줄") == "강아지 LED 목줄"
    assert S("충전기 토라스 Product", "TORRAS") == "충전기 토라스 Product"


def test_category_pick_and_bridge_use_name_without_brand(monkeypatch):
    from src.uploaders import naver_categories as NC
    from src.uploaders.naver_uploader import NaverSmartStoreUploader as SS
    seen = []
    monkeypatch.setattr(SS, "match_category", classmethod(lambda cls, title: seen.append(title) or ""))
    monkeypatch.setattr(NC, "learned", lambda scope, title: "")
    monkeypatch.setattr(NC, "suggest", lambda p: {"id": ""})
    NC.pick({"title": "트레이백스 TRAYVAX 카드지갑 Contour Wallet"})
    assert seen == ["카드지갑 Contour Wallet"]
    name, _ = NC._predict_input({"title_ko": "토라스 Product 1 충전기", "brand": "TORRAS"})
    assert name == "Product 1 충전기"


import pytest  # noqa: E402
from datetime import datetime, timezone  # noqa: E402


@pytest.fixture
def state(monkeypatch):
    s = {}
    import src.db.image_translate_queue_pg as st
    monkeypatch.setattr(st, "state_get", lambda k: s.get(k))
    monkeypatch.setattr(st, "state_set", lambda k, v: s.__setitem__(k, v))
    return s


BOOK = [{"id": "111", "name": "국내", "kind": "GENERAL", "overseas": False}, {"id": "999", "name": "해외", "kind": "RELEASE", "overseas": True}]


def _census(state, store, rows):
    from src.services import ss_address_audit as A
    state[A.census_key(store)] = {"state": "done", "finished_at": datetime.now(timezone.utc).isoformat(), "book": BOOK, "targets": rows}


def _r(s, c, n, g, sh="111"):
    return {"s": s, "o": "o" + c, "c": c, "n": n, "k": "", "g": g, "sh": sh, "rt": "222", "dv": {}}


def test_category_scan_uses_brandless_name_and_marks_unfixable_root_changes(state):
    """12-01 운영 오매칭 그대로: TRAYVAX 지갑=쟁반(대분류 다름 → 수정 불가 · 다시 등록) · 토라스 충전기=보드게임 ·
    다리가 후보만 내면 「후보」(빼지 않음) · 못 고르면 「못 정함 + 왜」 · 맞으면 「맞음」."""
    from src.services import ss_category_scan as CS
    from src.services import durable_job as DJ
    _census(state, "gocosmos", [
        _r("SALE", "1", "트레이백스 TRAYVAX 카드지갑 미니지갑 Contour Wallet", "생활/건강>주방용품>주방잡화>쟁반"),
        _r("SALE", "2", "토라스 Product 1 폰액세서리 충전기", "생활/건강>수집품>게임>보드게임", sh="999"),
        _r("SUSPENSION", "3", "가방 바론피그 BARON FIG Venture Backpack", "패션잡화>여성가방>백팩"),
        _r("SALE", "4", "이상한 물건", "생활/건강>생활용품"),
        _r("SALE", "5", "니콜라토이 What The Dog Doing Slider", "생활/건강>수집품>게임>보드게임")])
    asked = []

    def sug(p):
        q = p["title_ko"]
        asked.append(q)
        if "카드지갑" in q:
            return {"id": "50000662", "name": "패션잡화>지갑>카드/명함지갑", "score": 0.82, "coupang": "카드지갑"}
        if "충전기" in q:
            return {"id": "50004600", "name": "디지털/가전>휴대폰액세서리>휴대폰충전기>충전기", "score": 0.8, "coupang": "충전기"}
        if "Backpack" in q:
            return {"id": "50000644", "name": "패션잡화>여성가방>백팩", "score": 0.9, "coupang": "백팩"}
        if "Slider" in q:
            return {"id": "", "name": "", "candidates": [{"id": "50000221", "name": "디지털/가전>기타"}], "coupang": "피젯"}
        return {"id": "", "name": "", "why": "쿠팡 예측이 카테고리 이름을 돌려주지 않았어요"}
    assert CS.start("gocosmos")["ok"]
    rec = DJ.get(CS.KEY.format("gocosmos"))
    rec = CS._step(CS.KEY.format("gocosmos"), rec, time.time() + 5, suggest=sug)
    DJ.save(CS.KEY.format("gocosmos"), rec)
    assert asked[0] == "카드지갑 미니지갑 Contour Wallet"                                       # 브랜드 뺀 이름으로 물음
    r = CS.result("gocosmos")
    assert r["ok"] and r["verdicts"] == {"어긋남": 2, "맞음": 1, "못 정함": 1, "후보": 1}
    by = {x["c"]: x for x in r["bad"]}
    assert set(by) == {"1", "2"} and not by["1"]["fixable"] and not by["2"]["fixable"]          # 대분류 다름 → 수정 불가
    assert r["groups"] == {"생활/건강 → 패션잡화": 1, "생활/건강 → 디지털/가전": 1}
    assert by["2"]["when"] == "지금 가능" and len(r["sample"]) == 2
    bad = CS.bad_channels("gocosmos")
    assert set(bad) == {"1", "2"} and bad["1"]["want_root"] == "패션잡화"                         # 켤 목록 「카테고리 확인 필요」 재료


import time  # noqa: E402


def test_fit_price_meets_floor_with_same_formula_and_rounds_up_100(monkeypatch):
    """12-01 감독 3: 마진 미달 줄 — 하한을 채우는 판매가 = 등록 판매가와 같은 식 → 100원 올림 → 그 값으로 다시 재면 하한 이상.
    수수료율은 운영 값(margin_inputs commission_pct 15) — 없으면 가격을 안 낸다(짐작 금지)."""
    monkeypatch.setenv("MARKET_COMMISSION_PCT_SMARTSTORE", "15")
    from decimal import Decimal
    from src.price import landed_cost_krw, net_margin_pct
    from src.services import smartstore_relist as SR
    mg = {"cost": 190.0, "currency": "USD", "margin": 12.0, "floor": 25.0}
    f = SR._fit(mg, 480000)
    assert f["fit_price"] % 100 == 0 and f["fit_up"] == f["fit_price"] - 480000 and f["fit_pct"] == round(f["fit_up"] / 480000 * 100, 1)
    m = net_margin_pct(Decimal(f["fit_price"]), landed_cost_krw(Decimal("190"), "USD"), "smartstore")
    assert float(m) >= 25.0 and float(net_margin_pct(Decimal(f["fit_price"] - 100), landed_cost_krw(Decimal("190"), "USD"), "smartstore")) < 25.0 + 0.1
    assert SR._fit({**mg, "margin": 30.0}, 480000)["fit_price"] is None                       # 이미 하한 이상
    assert SR._fit({**mg, "cost": None}, 480000)["fit_price"] is None                          # 원가 없음 — 지어내지 않음
    monkeypatch.delenv("MARKET_COMMISSION_PCT_SMARTSTORE")
    assert SR._fit(mg, 480000)["fit_price"] is None                                            # 수수료율 모르면 안 냄


def test_category_fix_only_same_root_sends_by_group_first_fail_and_revert(state, monkeypatch):
    """12-01 감독 2: 고칠 목록 = 같은 대분류만(TRAYVAX 목줄 쟁반→반려 리드줄) · 대분류 다른 줄은 「다시 등록해야 함」(버튼 없음) ·
    묶음 단위 · 1건 먼저 실패면 멈춤 · 잠긴 스토어는 「지금 가능」 줄만 · 되돌리기 = 원래 리프."""
    from src.services import ss_category_fix as CF
    from src.services import smartstore_relist as SR
    audit = {"rows": [
        {"channel_no": "c1", "origin_no": "o1", "name": "TRAYVAX 강아지 리드줄", "status": "SALE", "now": "생활/건강>주방용품>주방잡화>쟁반",
         "suggest_id": "50015781", "suggest_path": "생활/건강>반려동물>외출용품>리드줄", "why": "상품명 낱말", "when": "지금 가능"},
        {"channel_no": "c2", "origin_no": "o2", "name": "TRAYVAX Kilo Leash", "status": "SALE", "now": "생활/건강>주방용품>주방잡화>쟁반",
         "suggest_id": "50015781", "suggest_path": "생활/건강>반려동물>외출용품>리드줄", "why": "상품명 낱말", "when": "권한 뒤"},
        {"channel_no": "c3", "origin_no": "o3", "name": "Cloud7 Dog Collar", "status": "SUSPENSION", "now": "화장품/미용>네일케어>네일아트",
         "suggest_id": "50015542", "suggest_path": "생활/건강>반려동물>외출용품>목줄", "why": "관리 코드", "when": "권한 뒤"},
        {"channel_no": "c4", "origin_no": "o4", "name": "MiaCara Parete", "status": "SUSPENSION", "now": "화장품/미용>네일케어>네일아트",
         "suggest_id": "", "suggest_path": "", "suggest_why": "「생활/건강>반려동물」 아래 맞는 리프 낱말 없음 — 오너가 고름", "why": "관리 코드", "when": "권한 뒤"}]}
    scan = {"ok": True, "bad": [{"c": "c5", "o": "o5", "n": "트레이백스 TRAYVAX 카드지갑", "s": "SALE", "now": "생활/건강>주방용품>주방잡화>쟁반",
                                 "sug_id": "50000662", "sug_path": "패션잡화>지갑>카드/명함지갑", "why": "쿠팡 예측", "when": "지금 가능"}]}
    p = CF.build_plan("gocosmos", audit=audit, scan=scan)
    assert p["fix_n"] == 2 and p["redo_n"] == 2 and p["none_n"] == 1
    assert p["redo_groups"] == {"화장품/미용 → 생활/건강": 1, "생활/건강 → 패션잡화": 1}
    g = p["groups"][0]
    assert g["n"] == 2 and g["now_n"] == 1 and g["to_id"] == "50015781"
    from src.utils import bg_job
    monkeypatch.setattr(bg_job, "start", lambda name, fn: (True, {}))
    state[SR._RUN_KEY.format("gocosmos")] = {"state": "finished", "done": [{"channel_no": "x", "ok": False,
                                                                           "raw": "NotValid.address.overseas.salesAuthority"}]}
    assert CF.start("gocosmos", g["key"], 2, "o")["ok"] is False                                       # 잠김 → 지금 가능 1건만
    calls = []

    def bad(t):
        calls.append(t)
        return {"ok": False, "raw": "NotChangable.product.category.id 상품 등록 후 대분류는 변경할 수 없습니다."}
    assert CF.start("gocosmos", g["key"], 1, "o", runner=bad)["ok"]

    def drive():
        rec = state[CF.RUN_KEY.format("gocosmos")]
        while rec.get("state") == "running":
            rec = CF._step(CF.RUN_KEY.format("gocosmos"), rec, time.time() + 5)
        return rec
    rec = drive()
    assert rec["state"] == "done" and calls[0]["to"] == "50015781" and not CF.done_rows("gocosmos")
    state.pop(SR._RUN_KEY.format("gocosmos"))                                                            # 권한 있는 스토어
    ok = lambda t: {"ok": True, "before": "50004828"}                                                    # noqa: E731
    assert CF.start("gocosmos", g["key"], 2, "o", runner=ok)["ok"]
    assert drive()["tally"].startswith("2건 보냄 · 성공 2")
    seen = []
    assert CF.start("gocosmos", g["key"], 2, "o", revert=True, runner=lambda t: seen.append(t) or {"ok": True})["ok"]
    drive()
    assert [t["to"] for t in seen] == ["50004828", "50004828"] and all(d["reverted"] for d in CF.done_rows("gocosmos"))


def test_relgap_summary_counts_prefix_host_and_overlap(monkeypatch):
    """12-01 감독 4 진단: 셰고가는 줄 전부가 읽기 한도를 넘어 「store|sum」으로 건수만 — 접두·가게·같이 걸린 사유."""
    from src.services import diag_export as D
    from src.services import smartstore_relist as SR
    rows = [{"seller_code": "CP-16387177193", "exclude": ["mirror", "dup_selling"], "src_url": ""},
            {"seller_code": "CP-16387177194", "exclude": ["mirror"], "src_url": ""},
            {"seller_code": "699b07668d8f23157b2ad7a7", "exclude": ["no_source"], "src_url": ""},
            {"seller_code": "PT-CLOUD7-0001", "exclude": ["cost_name_only"], "src_url": "https://cloud7.de/products/x"}]
    monkeypatch.setattr(SR, "plan", lambda store: {"at": "t", "rows": rows})
    r = D._relgap("chezgoga|sum")
    assert r["mirror"] == {"n": 2, "prefix": {"CP": 2}, "host": {"(없음)": 2}, "also": {"dup_selling": 1}}
    assert r["no_source"]["prefix"] == {"24자리 16진": 1} and r["cost_name_only"]["host"] == {"cloud7.de": 1}


def test_fit_hist_bands_live_and_only_margin():
    """오너 12-01 감독 3: 마진 미달 줄 전부의 인상 폭 띠 — 현재가 확인/미확인 따로, 마진만 걸린 줄 따로(진단에 80줄만 실리던 것 보완)."""
    from src.services.diag_export import fit_hist
    fits = [{"fit_pct": 0.2, "cost_live": True, "exclude": ["margin_low"]},
            {"fit_pct": 7.0, "cost_live": True, "exclude": ["margin_low", "dup_selling"]},
            {"fit_pct": 40.0, "cost_live": False, "exclude": ["margin_low"]},
            {"fit_pct": 15.0, "cost_live": True, "exclude": ["margin_low"]}]
    h = fit_hist(fits)
    assert h["live"] == {"≤5%": 1, "5~10%": 1, "10~15%": 1}
    assert h["unmeasured"] == {">30%": 1}
    assert h["only_margin"]["live"] == {"≤5%": 1, "10~15%": 1}
    assert h["only_margin"]["unmeasured"] == {">30%": 1}


def test_build_plan_fills_audit_no_suggestion_from_scan_and_says_why_left(state):
    """오너 12-01 감독 2: 반려 단서 「제안 못 함」 줄은 같은 줄의 쿠팡 예측 다리 답으로 채우고, 그래도 못 정한 줄은 줄마다 이유."""
    from src.services import ss_category_fix as CF
    pet = "생활/건강>반려동물>외출용품>리드줄"
    audit = {"rows": [
        {"channel_no": "1", "origin_no": "o1", "name": "A", "now": "생활/건강>주방용품>쟁반", "suggest_id": "", "suggest_why": "리프 모름", "when": "지금 가능"},
        {"channel_no": "2", "origin_no": "o2", "name": "B", "now": "생활/건강>주방용품>쟁반", "suggest_id": "", "suggest_why": "리프 모름", "when": "지금 가능"},
        {"channel_no": "3", "origin_no": "o3", "name": "C", "now": pet, "suggest_id": "", "suggest_why": "리프 모름", "when": "지금 가능"},
        {"channel_no": "4", "origin_no": "o4", "name": "D", "now": pet, "suggest_id": "", "suggest_why": "리프 모름", "when": "지금 가능"},
        {"channel_no": "5", "origin_no": "o5", "name": "MiaCara Coperta", "now": "화장품/미용>네일케어>네일아트", "suggest_id": "",
         "suggest_why": "리프 모름", "when": "권한 뒤"}]}
    scan = {"ok": True, "bad": [], "all": [
        {"c": "1", "sug_id": "500", "sug_path": pet, "verdict": "맞음", "why": "쿠팡 예측 「목줄」"},
        {"c": "2", "sug_id": "", "sug_path": "", "verdict": "못 정함", "why": "쿠팡 예측·네이버 다리가 고르지 못함"},
        {"c": "3", "sug_id": "500", "sug_path": pet, "verdict": "맞음", "why": "같음"},
        {"c": "5", "sug_id": "700", "sug_path": "화장품/미용>향수>여성향수", "verdict": "후보", "why": "쿠팡 예측 「오 드 퍼퓸」"}]}
    p = CF.build_plan("gocosmos", audit=audit, scan=scan)
    assert p["fix_n"] == 1 and p["groups"][0]["to_id"] == "500" and p["groups"][0]["rows"][0]["src"] == "반려 단서 + 쿠팡 예측 다리"
    why = {r["channel_no"]: r["none_why"] for r in p["none"]}
    assert set(why) == {"2", "3", "4", "5"}                         # 12-01 운영: 미아카라가 향수 묶음에 들어가던 것
    assert "반려 단서와 어긋나" in why["5"] and all("향수" not in g["key"] for g in p["groups"])
    assert "고르지 못함" in why["2"] and "지금 카테고리와 같음" in why["3"] and "전수에 이 줄 없음" in why["4"]


def test_image_translate_lane_does_not_send_when_inflight_could_reach_pause_cap(monkeypatch):
    """12-01 스위트 빨강(21 ≠ 20): 다른 줄이 보내는 중인 장이 실패하면 상한에 닿는 순간엔 이 줄은 보내지 않고 대기로 되돌린다."""
    from src.services import image_translate_auto as A

    class Q:
        requeued, sent = [], []
        def lease_next(self): return {"id": "j1"}
        def requeue(self, i): self.requeued.append(i)
        def failed_since(self, _): return A.FAIL_PAUSE_AT - 1
        def day_count(self, _): return 0
        def finish(self, *a): pass
    q = Q()
    monkeypatch.setattr(A, "_q", lambda: q)
    monkeypatch.setattr(A, "pause_state", lambda: {})
    monkeypatch.setattr(A, "_translate_job", lambda job: q.sent.append(job) or ("failed", "x"))
    from src.services import workers as W
    monkeypatch.setattr(W, "lease", lambda name: True)
    monkeypatch.setitem(A._GATE, "inflight", 1)                    # 다른 줄이 한 장 보내는 중
    assert A._drain(5) == 0 and q.requeued == ["j1"] and q.sent == []


def test_scan_same_thing_pairs_are_not_mismatch_even_for_stored_rows(state):
    """12-01 손검수: 시계줄 ↔ 웨어러블 액세서리 같은 쌍은 어긋남이 아니다 — 새 판정과 이미 저장된 전수 줄 둘 다."""
    from src.services import ss_category_scan as CS
    j = CS.judge("밴드", "패션잡화>시계줄", {"id": "1", "name": "디지털/가전>웨어러블 디바이스>웨어러블 디바이스 액세서리"})
    assert j["verdict"] == "맞음"
    j2 = CS.judge("지갑", "생활/건강>주방용품>쟁반", {"id": "2", "name": "패션잡화>지갑>카드/명함지갑"})
    assert j2["verdict"] == "어긋남"
    from src.db import image_translate_queue_pg as st
    st.state_set(CS.KEY.format("chezgoga"), {"state": "done", "out": [
        {"s": "SUSPENSION", "c": "9", "now": "패션잡화>시계줄", "sug_path": "디지털/가전>웨어러블 디바이스 액세서리", "verdict": "어긋남", "why": "x"},
        {"s": "SUSPENSION", "c": "8", "now": "생활/건강>쟁반", "sug_path": "패션잡화>카드/명함지갑", "verdict": "어긋남", "why": "y"}]})
    from src.services import ss_address_audit as A
    A_rows = {"ok": True, "rows": []}
    import pytest
    mp = pytest.MonkeyPatch()
    mp.setattr(A, "census_rows", lambda store: A_rows)
    try:
        r = CS.result("chezgoga", sample=0)
    finally:
        mp.undo()
    assert r["bad_n"] == 1 and r["bad"][0]["c"] == "8" and r["verdicts"] == {"맞음": 1, "어긋남": 1}


def test_sscatfix_diag_summarizes_plan_with_none_reasons(monkeypatch):
    """오너 12-01 감독 2: 고칠 목록 진단 — 묶음 건수·다시 등록 머리·못 정한 줄 이유(줄마다)."""
    from src.services import diag_export as D
    from src.services import ss_category_fix as CF
    row = {"channel_no": "1", "name": "A", "status": "SALE", "now": "생활/건강>쟁반", "to_path": "생활/건강>리드줄", "when": "지금 가능",
           "src": "반려 단서", "why": "w", "origin_no": "o1"}
    monkeypatch.setattr(CF, "build_plan", lambda store: {"ok": True, "store": store, "fix_n": 1, "redo_n": 0, "none_n": 1,
                                                          "groups": [{"key": "k", "n": 1, "now_n": 1, "to_id": "5", "rows": [row]}],
                                                          "redo": [], "none": [{**row, "none_why": "이유"}]})
    r = D._sscatfix("gocosmos")
    assert r["fix_n"] == 1 and r["groups"][0]["n"] == 1 and "origin_no" not in r["groups"][0]["head"][0]
    assert r["none"] == [{"channel_no": "1", "name": "A", "now": "생활/건강>쟁반", "none_why": "이유"}]
