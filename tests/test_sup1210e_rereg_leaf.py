"""감독 12-10 저녁 2 — 「다시 등록」 목록: 쿠팡 카테고리 예측 한 줄을 그대로 옮긴 리프는 후보가 아니다.

12-10 표에서 본 것(운영): 에델크로네 카메라 슬라이더 → 「셀카봉」 · 닐킨 차량용 충전기 → 「이어폰 거치대」 · 아웃인 에스프레소 세트 → 「바디소품」 ·
Craighill 금속 퍼즐 → 「골프 헤드커버」 · 「edelkrone Store Credit」(적립금 — 상품이 아님).
규칙: 상품명·브랜드로 정한 리프(`rereg_load` kind=leaf)만 후보 · 못 정한 줄은 「리프 못 정함」 · 상품이 아닌 줄은 목록에서 뺀다.
"""
import pytest

BOARD = "생활/건강>수집품>게임>보드게임"
TRAY = "생활/건강>주방용품>주방잡화>쟁반"
NAIL = "화장품/미용>네일케어>네일아트"


def _row(c, name, now, to_id="", to_path="", why="", src="쿠팡 예측 다리", status="SALE"):
    return {"channel_no": c, "origin_no": "o" + c, "name": name, "status": status, "now": now, "to_id": to_id, "to_path": to_path,
            "why": why, "src": src}


def _bridge(a, b):
    return f"쿠팡 예측 「{a}」 → 네이버 「{b}」"


@pytest.fixture()
def rr(monkeypatch):
    from src.db import image_translate_queue_pg as st
    from src.services import ss_reregister as RR, smartstore_relist as SR
    from src.uploaders import naver_categories as NC
    st.reset_for_tests()
    monkeypatch.setattr(SR, "plan", lambda store: {"rows": []})
    tree = {"50001": "디지털/가전>카메라/캠코더용품>삼각대/헤드>슬라이더", "50002": "패션잡화>지갑>카드/명함지갑",
            "50003": "생활/건강>반려동물>외출용품>리드줄"}
    monkeypatch.setattr(NC, "leaf_state", lambda cid, **k: "leaf" if str(cid) in tree else ("not_leaf" if str(cid) == "40000" else "unknown_id"))
    monkeypatch.setattr(NC, "name_of", lambda cid: tree.get(str(cid), ""))
    yield RR, st
    st.reset_for_tests()


def _cf():
    selfie = "디지털/가전>휴대폰액세서리>셀카봉"
    return {"ok": True, "at": "t", "groups": [],
            "redo": [_row("E1", "에델크로네 SliderONE v3 촬영장비 짐벌슬라이더", BOARD, "9001", selfie, _bridge("셀카봉", selfie)),
                     _row("E2", "에델크로네 edelkrone Store Credit 촬영장비 짐벌슬라이더", BOARD, "9001", selfie, _bridge("셀카봉", selfie)),
                     _row("T1", "트레이백스 TRAYVAX 카드지갑 미니지갑 Armored Summit Wallet", TRAY, "9002", "패션잡화>지갑>카드/명함지갑",
                          _bridge("남녀공용카드/명함지갑", "패션잡화>지갑>카드/명함지갑")),
                     _row("T2", "트레이백스 TRAYVAX 카드지갑 미니지갑 Summit Notebook", TRAY, "9002", "패션잡화>지갑>카드/명함지갑",
                          _bridge("남녀공용카드/명함지갑", "패션잡화>지갑>카드/명함지갑")),
                     _row("P1", "Cloud7 Dog Leash Tivoli", NAIL, "50003", "생활/건강>반려동물>외출용품>리드줄", "관리 코드 PT-CLOUD7-0001(반려동물 브랜드 라인)",
                          src="반려 단서", status="SUSPENSION")],
            "none": []}


def test_a_leaf_carried_over_from_the_coupang_prediction_alone_is_not_a_candidate(rr):
    """★ 쿠팡 예측 한 줄뿐인 줄은 「리프 못 정함」 — 누를 수 있는 후보에서 빠진다. 관리 코드로 정한 반려용품 줄은 그대로."""
    RR, st = rr
    p = RR.build_plan("gocosmos", catfix=_cf(), sales={})
    by = {r["channel_no"]: r for r in p["rows"]}
    for c in ("E1", "T1", "T2"):
        assert by[c]["verdict"] == "리프 못 정함" and by[c]["to_id"] == "" and "쿠팡 예측 한 줄뿐" in by[c]["to_why"], c
    assert "셀카봉" in by["E1"]["to_why"]                                      # 무엇이 제안됐었는지는 사유에 남긴다
    assert by["P1"]["verdict"] == "다시 등록 후보" and by["P1"]["to_id"] == "50003"
    assert p["candidates"] == 1 and p["by_verdict"] == {"리프 못 정함": 3, "다시 등록 후보": 1}


def test_rows_that_are_not_products_are_taken_out_of_the_list(rr):
    RR, st = rr
    p = RR.build_plan("gocosmos", catfix=_cf(), sales={})
    assert "E2" not in {r["channel_no"] for r in p["rows"]} and p["n"] == 4
    assert [(x["channel_no"], x["why"]) for x in p["removed"]] == [("E2", "상품이 아닌 줄(적립금·상품권)")]
    for name in ("스타벅스 기프트카드 5만원", "OO몰 상품권", "Brand e-Gift Card", "edelkrone STORE CREDIT"):
        assert RR.NOT_PRODUCT.search(name), name
    for name in ("TRAYVAX Credit Card Wallet", "카드지갑", "Gift Set 에스프레소"):
        assert not RR.NOT_PRODUCT.search(name), name                           # 「카드지갑」·「선물 세트」는 상품이다


def test_a_leaf_decided_from_the_product_name_makes_the_row_a_candidate_again(rr):
    RR, st = rr
    out = RR.load("gocosmos", "leaf", [
        {"channel_no": "E1", "leaf_id": "50001", "leaf_path": "손으로 적은 이름", "by": RR.NAME_DECIDED, "why": "SliderONE = 카메라 슬라이더"},
        {"channel_no": "T1", "leaf_id": "50002", "by": RR.NAME_DECIDED, "why": "Wallet = 카드지갑"},
        {"channel_no": "T2", "none": True, "why": "Notebook(수첩) — 카드지갑이 아님 · 맞는 리프를 상품명만으로 못 고름"}])
    assert out["ok"] and out["n"] == 3 and "bad" not in out
    p = RR.build_plan("gocosmos", catfix=_cf(), sales={})
    by = {r["channel_no"]: r for r in p["rows"]}
    assert by["E1"]["verdict"] == "다시 등록 후보" and by["E1"]["to_id"] == "50001"
    assert by["E1"]["to_path"] == "디지털/가전>카메라/캠코더용품>삼각대/헤드>슬라이더"      # 이름은 운영 트리 것(손으로 적은 이름을 믿지 않는다)
    assert by["E1"]["to_why"].startswith("상품명·브랜드로 정함 — ")
    assert by["T1"]["verdict"] == "다시 등록 후보" and by["T1"]["to_path"] == "패션잡화>지갑>카드/명함지갑"
    assert by["T2"]["verdict"] == "리프 못 정함" and "Notebook" in by["T2"]["to_why"] and by["T2"]["to_id"] == ""
    assert p["candidates"] == 3


def test_an_explicit_undecided_mark_overrides_an_earlier_leaf(rr):
    """반려용품 줄도: 「이 줄은 못 정한다」고 적으면 옛 판정이 살아나지 않는다(Found My Animal → 고양이 장난감 같은 줄)."""
    RR, st = rr
    RR.load("gocosmos", "leaf", [{"channel_no": "P1", "none": True, "why": "상품명에 종류가 없음"}])
    p = RR.build_plan("gocosmos", catfix=_cf(), sales={})
    by = {r["channel_no"]: r for r in p["rows"]}
    assert by["P1"]["verdict"] == "리프 못 정함" and by["P1"]["to_id"] == "" and "상품명에 종류가 없음" in by["P1"]["to_why"]


def test_a_number_that_is_not_a_leaf_in_the_live_tree_is_refused(rr):
    RR, st = rr
    out = RR.load("gocosmos", "leaf", [{"channel_no": "E1", "leaf_id": "40000", "why": "상위 카테고리 번호"},
                                       {"channel_no": "T1", "leaf_id": "77777", "why": "없는 번호"},
                                       {"channel_no": "T2", "leaf_id": "50002", "why": "ok"}])
    assert out["n"] == 1 and sorted((b["channel_no"], b["why"]) for b in out["bad"]) == [("E1", "not_leaf"), ("T1", "unknown_id")]
    rows = st.state_get(RR.LEAF_KEY.format("gocosmos"))["rows"]
    assert set(rows) == {"T2"}


def test_start_sends_only_candidates(rr, monkeypatch):
    """누를 때 실제로 나가는 것은 후보뿐 — 「리프 못 정함」 줄은 대상 목록에 없다."""
    RR, st = rr
    RR.build_plan("gocosmos", catfix=_cf(), sales={})
    p = RR.plan("gocosmos")
    tg = [r for r in p.get("rows") or [] if r.get("verdict") == "다시 등록 후보" and r.get("to_id")]
    assert [r["channel_no"] for r in tg] == ["P1"]


def test_oneshot_op_can_load_leaves_and_rebuild_in_one_go(rr, monkeypatch):
    RR, st = rr
    from src.services import oneshot_ops as OO, ss_category_fix as CF
    monkeypatch.setattr(CF, "plan", lambda store: _cf())
    monkeypatch.setattr(RR, "_sales", lambda store: {})
    out = OO._run({"op": "rereg_load", "item_id": "gocosmos:rereg_leaf:t", "store": "gocosmos", "kind": "leaf", "rebuild": True,
              "rows": [{"channel_no": "E1", "leaf_id": "50001", "by": RR.NAME_DECIDED, "why": "슬라이더"}]})
    assert out["ok"] and out["n"] == 1
    assert out["plan"] == {"ok": True, "n": 4, "candidates": 2, "by_verdict": {"다시 등록 후보": 2, "리프 못 정함": 2},
                           "by_group": {"boardgame": 1, "trayvax": 2, "pet_nail": 1}, "removed": 1}


# ── 감독 12-10 밤 5 — 손으로 정한 리프가 지금과 같은 대분류면 「다시 등록」이 아니라 「카테고리 고치기」 ─────────────

def _scan_bad():
    card = "패션잡화>지갑>카드/명함지갑"
    return {"ok": True, "all": [], "bad": [
        {"c": "N1", "o": "oN1", "n": "트레이백스 TRAYVAX 카드지갑 미니지갑 Summit Notebook", "s": "SALE", "now": TRAY, "sug_id": "9002", "sug_path": card,
         "why": _bridge("남녀공용카드/명함지갑", card), "when": "지금 가능"},
        {"c": "W1", "o": "oW1", "n": "트레이백스 TRAYVAX 카드지갑 미니지갑 Armored Summit Wallet", "s": "SALE", "now": TRAY, "sug_id": "9002", "sug_path": card,
         "why": _bridge("남녀공용카드/명함지갑", card), "when": "지금 가능"},
        {"c": "H1", "o": "oH1", "n": "트레이백스 TRAYVAX Journey Hoodie", "s": "SALE", "now": TRAY, "sug_id": "9003", "sug_path": "패션의류>여성의류>아우터>후드집업",
         "why": _bridge("여성 후드집업", "패션의류>여성의류>아우터>후드집업"), "when": "지금 가능"}]}


def test_a_hand_leaf_in_the_same_top_category_moves_the_row_to_the_fix_list(rr, monkeypatch):
    """★ 노트 · 차량용휴대폰충전기 · 퍼즐 — 새 리프가 같은 「생활/건강」 안이면 새 상품을 만들 필요가 없다(자리를 안 쓴다)."""
    RR, st = rr
    from src.services import ss_category_fix as CF
    from src.uploaders import naver_categories as NC
    tree = {"50556": "생활/건강>문구/사무용품>노트/수첩>노트", "50002": "패션잡화>지갑>카드/명함지갑"}
    monkeypatch.setattr(NC, "leaf_state", lambda cid, **k: "leaf" if str(cid) in tree else "unknown_id")
    monkeypatch.setattr(NC, "name_of", lambda cid: tree.get(str(cid), ""))
    RR.load("gocosmos", "leaf", [{"channel_no": "N1", "leaf_id": "50556", "by": RR.NAME_DECIDED, "why": "Summit Notebook — 이름에 Notebook"},
                                 {"channel_no": "W1", "leaf_id": "50002", "by": RR.NAME_DECIDED, "why": "Wallet"},
                                 {"channel_no": "H1", "none": True, "why": "후드 — 성별 모름"}])
    cf = CF.build_plan("gocosmos", audit={"rows": []}, scan=_scan_bad())
    fix_rows = {x["channel_no"]: x for g in cf["groups"] for x in g["rows"]}
    assert set(fix_rows) == {"N1"} and cf["fix_n"] == 1                                  # 같은 대분류 → 고칠 수 있음
    assert fix_rows["N1"]["to_id"] == "50556" and fix_rows["N1"]["to_path"] == "생활/건강>문구/사무용품>노트/수첩>노트"
    assert fix_rows["N1"]["src"] == CF.HAND_SRC and "Notebook" in fix_rows["N1"]["why"]
    redo = {x["channel_no"]: x for x in cf["redo"]}
    assert set(redo) == {"W1", "H1"}                                                     # 다른 대분류 · 못 정한 줄은 다시 등록 쪽 그대로
    assert redo["W1"]["to_id"] == "50002" and redo["W1"]["src"] == CF.HAND_SRC
    assert redo["H1"]["to_id"] == "9003"                                                 # 「못 정함」 표시는 고칠 목록 제안을 바꾸지 않는다(다시 등록 쪽에서 뺀다)
    p = RR.build_plan("gocosmos", catfix=cf, sales={})
    by = {r["channel_no"]: r for r in p["rows"]}
    assert "N1" not in by                                                                # 고칠 목록으로 간 줄은 다시 등록 목록에서 빠진다
    assert by["W1"]["verdict"] == "다시 등록 후보" and by["H1"]["verdict"] == "리프 못 정함" and p["candidates"] == 1


def test_without_hand_leaves_the_fix_list_is_built_as_before(rr):
    RR, st = rr
    from src.services import ss_category_fix as CF
    cf = CF.build_plan("gocosmos", audit={"rows": []}, scan=_scan_bad())
    assert cf["fix_n"] == 0 and {x["channel_no"] for x in cf["redo"]} == {"N1", "W1", "H1"}
    assert all(x["src"] == "쿠팡 예측 다리" for x in cf["redo"])


def test_oneshot_op_rebuilds_the_fix_list_first_when_asked(rr, monkeypatch):
    RR, st = rr
    from src.services import oneshot_ops as OO, ss_category_fix as CF, ss_category_audit as CA, ss_category_scan as CS
    from src.uploaders import naver_categories as NC
    tree = {"50556": "생활/건강>문구/사무용품>노트/수첩>노트"}
    monkeypatch.setattr(NC, "leaf_state", lambda cid, **k: "leaf" if str(cid) in tree else "unknown_id")
    monkeypatch.setattr(NC, "name_of", lambda cid: tree.get(str(cid), ""))
    monkeypatch.setattr(CA, "audit", lambda store, **k: {"rows": []})
    monkeypatch.setattr(CS, "result", lambda store, **k: _scan_bad())
    monkeypatch.setattr(RR, "_sales", lambda store: {})
    out = OO._run({"op": "rereg_load", "item_id": "gocosmos:rereg_leaf:t2", "store": "gocosmos", "kind": "leaf", "rebuild": "catfix",
                   "rows": [{"channel_no": "N1", "leaf_id": "50556", "by": RR.NAME_DECIDED, "why": "Notebook"}]})
    assert out["ok"] and out["catfix"]["ok"] and out["catfix"]["fix_n"] == 1
    assert out["catfix"]["hand_fix"] == [{"channel_no": "N1", "to_path": "생활/건강>문구/사무용품>노트/수첩>노트"}]
    assert out["plan"]["n"] == 2 and out["plan"]["candidates"] == 0                      # W1 · H1 은 쿠팡 예측뿐 → 못 정함 · N1 은 고칠 목록으로


def test_a_hand_leaf_on_a_pet_clue_row_keeps_it_in_the_pet_group(rr, monkeypatch):
    """★ 12-10 밤 운영(셰고가): 고칠 목록을 다시 만들었더니 「다시 등록」 목록이 227 → 183줄이 됐다.

    12-02 에 소싱처 상품 화면으로 리프를 정해 둔 미아카라 43줄(네일아트 → 반려동물)의 출처가 통째로 바뀌어 「반려 단서」가 지워졌고,
    반려 묶음은 그 표시로 가르기 때문에 43줄이 목록에서 사라졌다. 손으로 정한 리프를 얹어도 단서는 남아야 한다.
    """
    RR, st = rr
    from src.services import ss_category_fix as CF
    from src.uploaders import naver_categories as NC
    bed = "생활/건강>반려동물>리빙용품>침대/해먹"
    tree = {"50777": bed}
    monkeypatch.setattr(NC, "leaf_state", lambda cid, **k: "leaf" if str(cid) in tree else "unknown_id")
    monkeypatch.setattr(NC, "name_of", lambda cid: tree.get(str(cid), ""))
    RR.load("chezgoga", "leaf", [{"channel_no": "M1", "leaf_id": "50777", "why": "소싱처 화면 — 강아지 침대"}])      # 12-02 표: by 없음
    audit = {"rows": [{"channel_no": "M1", "origin_no": "oM1", "name": "MiaCara Rotolo", "status": "SUSPENSION", "now": NAIL,
                       "suggest_id": "", "suggest_path": "", "why": "관리 코드 PT-MIACARA-0001(반려동물 브랜드 라인)", "when": "지금 가능"},
                      {"channel_no": "M2", "origin_no": "oM2", "name": "MiaCara Torre", "status": "SUSPENSION", "now": NAIL,
                       "suggest_id": "50777", "suggest_path": bed, "why": "관리 코드 PT-MIACARA-0002", "when": "지금 가능"}]}
    cf = CF.build_plan("chezgoga", audit=audit, scan={"ok": True, "all": [], "bad": []})
    redo = {x["channel_no"]: x for x in cf["redo"]}
    assert set(redo) == {"M1", "M2"} and cf["fix_n"] == 0
    assert redo["M1"]["to_id"] == "50777" and redo["M1"]["src"] == "반려 단서 + 소싱처 상품 화면으로 정함"
    assert redo["M2"]["src"] == "반려 단서"                                              # 손 리프가 없는 줄은 그대로
    p = RR.build_plan("chezgoga", catfix=cf, sales={})
    by = {r["channel_no"]: r for r in p["rows"]}
    assert set(by) == {"M1", "M2"} and p["by_group"] == {"pet_nail": 2}                  # 둘 다 반려 묶음에 남는다
    assert by["M1"]["verdict"] == "다시 등록 후보" and by["M1"]["to_path"] == bed


def test_every_row_that_must_be_reregistered_is_kept_not_only_the_first_300(rr):
    """12-10 밤 운영(셰고가): 다시 등록 쪽 309줄 중 300줄만 저장됐다 — 「다시 등록」 목록은 저장된 줄로 만들기 때문에 넘친 줄은 조용히 빠진다."""
    RR, st = rr
    from src.services import ss_category_fix as CF
    card = "패션잡화>지갑>카드/명함지갑"
    bad = [{"c": f"W{i}", "o": f"oW{i}", "n": f"트레이백스 TRAYVAX 카드지갑 미니지갑 Wallet {i}", "s": "SALE", "now": TRAY, "sug_id": "9002", "sug_path": card,
            "why": _bridge("남녀공용카드/명함지갑", card), "when": "지금 가능"} for i in range(320)]
    cf = CF.build_plan("chezgoga", audit={"rows": []}, scan={"ok": True, "all": [], "bad": bad})
    assert cf["redo_n"] == 320 and len(cf["redo"]) == 320
    assert len(CF.plan("chezgoga")["redo"]) == 320                                       # 저장된 것도 전부
    assert RR.build_plan("chezgoga", sales={})["n"] == 320
