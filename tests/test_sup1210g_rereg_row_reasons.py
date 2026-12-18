"""감독 12-10 밤 ② — 「다시 등록」: 새 리프가 요구하는 칸 · 줄 자체의 사유 · 끝난 뒤 목록 · 이미 다시 등록한 줄.

운영 원문(고코스모스 12-10 22:13~22:14 KST · 25건 보냄 · 성공 18 · 실패 7 · 안 보냄 17 · 「같은 사유 연속 5건」으로 멈춤):
- 5건 `productCertificationInfos … KC 인증대상 인증 종류를 선택하셔야 합니다.`(블랙박스 · 충전기 · 에스프레소머신)
- 1건 `naverShoppingSearchInfo.modelName … 어린이인증 대상 카테고리 상품은 모델명 입력이 필수`
- 1건 `customsTaxType … 출고지가 해외 주소인 경우 … 관부가세 입력이 필수`
서로 다른 칸 셋이 앞 60자가 같은 `BAD_REQUEST` 머리라 한 사유로 묶여 멈췄고, 끝난 뒤에도 버튼은 「42건」이었다.
"""
import time

import pytest

KC_RAW = ('{"code":"BAD_REQUEST","message":"입력한 데이터가 유효하지 않습니다.","invalidInputs":[{"name":"originProduct.detailAttribute.productCertificationInfos",'
          '"type":"Empty.product.detailAttribute.certificationInfos.kindType","message":"KC 인증대상 인증 종류를 선택하셔야 합니다."}],"timestamp":"2026-12-10T22:13:38"}')
MODEL_RAW = ('{"code":"BAD_REQUEST","message":"입력한 데이터가 유효하지 않습니다.","invalidInputs":[{"name":"originProduct.detailAttribute.naverShoppingSearchInfo.modelName",'
             '"type":"NotEmpty.detailAttribute.naverShoppingSearchInfo.modelName.childCertification","message":"어린이인증 대상 카테고리 상품은 모델명 입력이 필수입니다."}]}')
CUSTOMS_RAW = ('{"code":"BAD_REQUEST","message":"입력한 데이터가 유효하지 않습니다.","invalidInputs":[{"name":"originProduct.detailAttribute.customsTaxType",'
               '"type":"customsTaxType.required.overseas","message":"출고지가 해외 주소인 경우 해외 상품에 해당 하므로 관부가세 입력이 필수입니다."}]}')
BOARD = "생활/건강>수집품>게임>보드게임"
CAM = "디지털/가전>카메라/캠코더용품>기타카메라/캠코더용품"


class _Up:
    """네이버 흉내 — 옛 몸통 GET · 카테고리 GET · 새 등록 POST. 보낸 몸통을 남긴다."""

    def __init__(self, op=None, kc_leaves=(), cat_error=False):
        self.op = {"originProductNo": 1, "statusType": "SUSPENSION", "leafCategoryId": "1", "name": "x", "salePrice": 1000, "detailContent": "<p>본문</p>",
                   "detailAttribute": {}, "deliveryInfo": {"deliveryType": "DELIVERY", "claimDeliveryInfo": {"shippingAddressId": 100}}}
        self.op.update(op or {})
        self.kc_leaves, self.cat_error, self.sent = set(kc_leaves), cat_error, []

    def _api_request(self, method, path, data=None):
        if path.startswith("/v1/categories/"):
            if self.cat_error:
                return {"error": "HTTP 500"}
            return {"exceptionalCategories": ["KC_CERTIFICATION"] if path.rsplit("/", 1)[-1] in self.kc_leaves else []}
        if method == "GET":
            return {"originProduct": dict(self.op), "smartstoreChannelProduct": {"channelProductNo": 9}}
        self.sent.append(data)
        return {"originProductNo": 2, "smartstoreChannelProductNo": 3}


@pytest.fixture()
def st(monkeypatch):
    monkeypatch.setattr("src.services.ss_relist_guard.check_sale", lambda *a, **k: None)  # KC·통관·거부 사유만 검사
    from src.db import image_translate_queue_pg as S
    from src.uploaders import naver_kc as KC
    S.reset_for_tests()
    KC._MEM.clear()
    yield S
    S.reset_for_tests()
    KC._MEM.clear()


# ── 2a. KC 인증 대상 리프 — 해외구매대행 특례 칸 ─────────────────────────────────────────────

def test_a_kc_leaf_gets_the_overseas_agent_exemption_and_the_agent_notice(st):
    from src.services import ss_reregister as RR
    up = _Up(kc_leaves={"50001"})
    r = RR.clone_register(up, "1", "50001")
    op = up.sent[0]["originProduct"]
    assert r["ok"]
    assert op["detailAttribute"]["certificationTargetExcludeContent"] == {"kcCertifiedProductExclusionYn": "KC_EXEMPTION_OBJECT", "kcExemptionType": "OVERSEAS"}
    assert "productCertificationInfos" not in op["detailAttribute"]                      # 받은 인증이 없으면 인증 번호는 지어 넣지 않는다
    assert op["detailContent"].endswith("<p>본문</p>") and op["detailContent"] != "<p>본문</p>"   # 구매대행 고지가 본문 맨 위에 붙는다


def test_a_leaf_that_is_not_a_kc_target_is_sent_as_it_was(st):
    from src.services import ss_reregister as RR
    up = _Up(kc_leaves={"50001"})
    RR.clone_register(up, "1", "50002")
    op = up.sent[0]["originProduct"]
    assert op["detailAttribute"] == {} and op["detailContent"] == "<p>본문</p>"


def test_an_exemption_already_on_the_old_listing_is_kept(st):
    from src.services import ss_reregister as RR
    for ex in ({"kcCertifiedProductExclusionYn": "KC_EXEMPTION_OBJECT", "kcExemptionType": "PARALLEL_IMPORT"}, {"kcCertifiedProductExclusionYn": "TRUE"}):
        up = _Up(op={"detailAttribute": {"certificationTargetExcludeContent": dict(ex)}}, kc_leaves={"50001"})
        RR.clone_register(up, "1", "50001")
        assert up.sent[0]["originProduct"]["detailAttribute"]["certificationTargetExcludeContent"] == ex


def test_when_the_category_cannot_be_read_nothing_is_made_up(st):
    from src.services import ss_reregister as RR
    up = _Up(cat_error=True)
    RR.clone_register(up, "1", "50001")
    assert up.sent[0]["originProduct"]["detailAttribute"] == {}


# ── 2c. 해외 출고지 — 관부가세 칸 ───────────────────────────────────────────────────────────

WANT6 = {"shippingAddressId": "777", "deliveryType": "DELIVERY", "deliveryCompany": "CJGLS", "returnDeliveryFee": 30000, "exchangeDeliveryFee": 60000}


def test_a_listing_moved_to_the_overseas_shipping_place_always_carries_the_customs_field(st):
    """★ 13747281290 — 옛 몸통에 관부가세 칸이 없던 줄(해외 출고지로 맞춘 적 없음)."""
    from src.services import ss_reregister as RR
    up = _Up()
    RR.clone_register(up, "1", "50002", want6=WANT6)
    op = up.sent[0]["originProduct"]
    assert op["deliveryInfo"]["claimDeliveryInfo"]["shippingAddressId"] == 777
    assert op["detailAttribute"]["customsTaxType"] == "NOT_APPLICABLE"


def test_a_customs_value_already_on_the_listing_is_not_overwritten(st):
    from src.services import ss_reregister as RR
    up = _Up(op={"detailAttribute": {"customsTaxType": "INCLUDED"}})
    RR.clone_register(up, "1", "50002", want6=WANT6)
    assert up.sent[0]["originProduct"]["detailAttribute"]["customsTaxType"] == "INCLUDED"


def test_without_an_overseas_base_the_customs_field_is_left_alone(st):
    from src.services import ss_reregister as RR
    up = _Up()
    RR.clone_register(up, "1", "50002")
    assert "customsTaxType" not in up.sent[0]["originProduct"]["detailAttribute"]


# ── 3. 줄 자체의 사유 ─────────────────────────────────────────────────────────────────────

def test_the_three_production_rejections_are_three_different_row_reasons(st):
    from src.services import ss_reregister as RR
    kc, model, customs = RR.row_reason(KC_RAW), RR.row_reason(MODEL_RAW), RR.row_reason(CUSTOMS_RAW)
    assert (kc["label"], kc["field"]) == ("인증 정보 필요", "productCertificationInfos") and "KC 인증대상" in kc["line"]
    assert (model["label"], model["field"]) == ("필수 칸 누락", "modelName") and "어린이인증" in model["line"]
    assert (customs["label"], customs["field"]) == ("필수 칸 누락", "customsTaxType")
    assert len({RR._fail_code(x) for x in (KC_RAW, MODEL_RAW, CUSTOMS_RAW)}) == 3            # 12-10: 셋이 한 사유로 묶여 멈췄다


def test_authority_limits_and_server_errors_are_not_row_reasons(st):
    from src.services import ss_reregister as RR
    for raw in ("HTTP 500 upstream", "ConnectionError: reset", '{"code":"GW.RATE_LIMIT","message":"요청이 많습니다"}',
                '{"code":"BAD_REQUEST","invalidInputs":[{"name":"originProduct.deliveryInfo","type":"NotValid.address.overseas.salesAuthority","message":"해외상품 판매권한이 없습니다"}]}',
                "판매 가능한 상품 수를 초과했습니다", ""):
        assert RR.row_reason(raw) == {}, raw


def _targets(n):
    return [{"origin_no": f"o{i}", "channel_no": f"c{i}", "name": f"상품 {i}", "status": "SUSPENSION", "to_id": "50001", "to_path": CAM, "group": "boardgame"}
            for i in range(1, n + 1)]


def _run(RR, st, store, answers, n=None):
    """실행 한 번 — answers[채널] = 그 줄의 결과(없으면 성공). 보낸 채널 순서와 끝난 기록을 돌려준다."""
    from src.services import durable_job as DJ
    tg = _targets(n or len(answers))
    sent = []

    def runner(t):
        sent.append(t["channel_no"])
        r = answers.get(t["channel_no"])
        return dict(r) if r else {"ok": True, "raw": "", "new_origin_no": "n" + t["origin_no"], "new_channel_no": "N" + t["channel_no"]}
    RR._RUNNER[store] = runner
    key = RR.RUN_KEY.format(store)
    DJ.begin(key, RR.KIND, {"store": store, "total": len(tg), "by": "t", "targets": tg, "done": [], "stop": False}, start=False)
    rec = RR._step(key, DJ.get(key), time.time() + 5)
    RR._RUNNER.pop(store, None)
    return sent, rec


def test_a_row_reason_at_the_head_does_not_stop_the_run(st, monkeypatch):
    """★ 「지금은 맨 앞 줄이 KC 건이라 나머지 17건을 못 보낸다」 — 그 줄만 사유를 적어 빼고 다음 줄로."""
    from src.services import ss_reregister as RR
    monkeypatch.setattr(RR, "build_plan", lambda store, **k: {})
    sent, rec = _run(RR, st, "gocosmos", {"c1": {"ok": False, "raw": KC_RAW}, "c3": {"ok": False, "raw": MODEL_RAW}}, n=6)
    assert sent == ["c1", "c2", "c3", "c4", "c5", "c6"] and rec["state"] == "done" and not rec.get("halt")
    by = {d["channel_no"]: d for d in rec["done"]}
    assert by["c1"]["row_hold"] == "인증 정보 필요" and by["c3"]["row_hold"] == "필수 칸 누락" and by["c3"]["hold_line"].startswith("모델명 — 어린이인증")
    assert [d["ok"] for d in rec["done"]] == [False, True, False, True, True, True]
    assert rec["tally"].endswith("그중 줄 사유로 후보에서 뺌 2") and "성공 4 · 실패 2" in rec["tally"]
    assert set(RR.holds("gocosmos")) == {"c1", "c3"}


def test_five_different_row_reasons_in_a_row_do_not_stop_the_run(st, monkeypatch):
    """12-10 22:14: 모델명 1 · 관부가세 1 · KC 3 이 이어져 「같은 사유 5건」으로 멈췄다 — 줄 사유는 멈춤에 세지 않는다."""
    from src.services import ss_reregister as RR
    monkeypatch.setattr(RR, "build_plan", lambda store, **k: {})
    ans = {"c2": {"ok": False, "raw": MODEL_RAW}, "c3": {"ok": False, "raw": CUSTOMS_RAW}, "c4": {"ok": False, "raw": KC_RAW},
           "c5": {"ok": False, "raw": KC_RAW}, "c6": {"ok": False, "raw": KC_RAW}}
    sent, rec = _run(RR, st, "gocosmos", ans, n=8)
    assert sent == [f"c{i}" for i in range(1, 9)] and rec["state"] == "done"


def test_a_common_reason_still_stops_at_the_first_row_and_after_five_in_a_row(st, monkeypatch):
    from src.services import ss_reregister as RR
    monkeypatch.setattr(RR, "build_plan", lambda store, **k: {})
    sent, rec = _run(RR, st, "gocosmos", {"c1": {"ok": False, "raw": "HTTP 500 upstream"}}, n=4)
    assert sent == ["c1"] and rec["halt"] == "first_fail"
    st.reset_for_tests()
    ans = {f"c{i}": {"ok": False, "raw": "HTTP 500 upstream"} for i in range(2, 7)}
    sent, rec = _run(RR, st, "gocosmos", ans, n=9)
    assert sent == ["c1", "c2", "c3", "c4", "c5", "c6"] and rec["halt"] == "same_reason" and "연속 5건" in rec["halt_why"]
    assert RR.holds("gocosmos") == {}                                                     # 공통 사유는 줄을 후보에서 빼지 않는다


def test_row_reasons_between_common_failures_do_not_reset_or_count(st, monkeypatch):
    from src.services import ss_reregister as RR
    monkeypatch.setattr(RR, "build_plan", lambda store, **k: {})
    ans = {"c2": {"ok": False, "raw": "HTTP 500 upstream"}, "c3": {"ok": False, "raw": KC_RAW}, "c4": {"ok": False, "raw": "HTTP 500 upstream"},
           "c5": {"ok": False, "raw": "HTTP 500 upstream"}, "c6": {"ok": False, "raw": "HTTP 500 upstream"}, "c7": {"ok": False, "raw": "HTTP 500 upstream"}}
    sent, rec = _run(RR, st, "gocosmos", ans, n=9)
    assert sent[-1] == "c7" and rec["halt"] == "same_reason"                              # 공통 사유 5건(c2·c4·c5·c6·c7) — 사이의 KC 줄은 안 센다


def test_when_no_row_passes_and_every_row_is_refused_for_the_same_field_the_run_stops(st, monkeypatch):
    """12-10 21:41 전시 상태 칸처럼 **우리 몸통 조립이 틀린 경우** — 모든 줄이 같은 칸으로 거부된다. 남은 줄을 다 태우지 않는다."""
    from src.services import ss_reregister as RR
    monkeypatch.setattr(RR, "build_plan", lambda store, **k: {})
    sent, rec = _run(RR, st, "gocosmos", {f"c{i}": {"ok": False, "raw": KC_RAW} for i in range(1, 10)}, n=9)
    assert sent == ["c1", "c2", "c3", "c4", "c5"] and rec["halt"] == "same_field" and "한 줄도 통과 못 함" in rec["halt_why"]


# ── 3·4·5. 목록 — 사유로 뺀 줄 · 후보가 앞 · 끝나면 저절로 · 이미 다시 등록한 줄 ──────────────────

def _cf(n=4):
    return {"ok": True, "at": "t", "groups": [], "none": [],
            "redo": [{"channel_no": f"c{i}", "origin_no": f"o{i}", "name": f"에델크로네 부품 {i}", "status": "SUSPENSION", "now": BOARD,
                      "to_id": "50001", "to_path": CAM, "why": "상품명", "src": "상품명·브랜드로 정함"} for i in range(1, n + 1)]}


@pytest.fixture()
def plan_env(st, monkeypatch):
    from src.services import ss_reregister as RR, ss_category_fix as CF, smartstore_relist as SR
    monkeypatch.setattr(CF, "plan", lambda store: _cf())
    monkeypatch.setattr(RR, "_sales", lambda store: {})
    monkeypatch.setattr(SR, "plan", lambda store: {"rows": [], "room": 50})
    monkeypatch.setattr(SR, "authority", lambda store: {"locked": False})
    return RR


def test_a_row_refused_for_its_own_reason_leaves_the_candidates_with_that_reason(plan_env, st):
    RR = plan_env
    RR._remember_hold("gocosmos", {"channel_no": "c2", "to_id": "50001", "name": "에델크로네 부품 2"}, RR.row_reason(KC_RAW), KC_RAW)
    p = RR.build_plan("gocosmos")
    by = {r["channel_no"]: r for r in p["rows"]}
    assert by["c2"]["verdict"] == "인증 정보 필요" and by["c2"]["hold_why"] == "인증 정보 — KC 인증대상 인증 종류를 선택하셔야 합니다."
    assert p["candidates"] == 3 and p["by_verdict"] == {"다시 등록 후보": 3, "인증 정보 필요": 1}


def test_a_new_leaf_for_that_row_makes_it_a_candidate_again(plan_env, st, monkeypatch):
    RR = plan_env
    from src.services import ss_category_fix as CF
    RR._remember_hold("gocosmos", {"channel_no": "c2", "to_id": "50001"}, RR.row_reason(MODEL_RAW), MODEL_RAW)
    cf = _cf()
    cf["redo"][1].update(to_id="50009", to_path="디지털/가전>카메라/캠코더용품>삼각대/헤드>삼각대")
    monkeypatch.setattr(CF, "plan", lambda store: cf)
    by = {r["channel_no"]: r for r in RR.build_plan("gocosmos")["rows"]}
    assert by["c2"]["verdict"] == "다시 등록 후보"                                        # 사유는 그 리프로 보냈을 때의 것 — 리프가 바뀌면 다시 후보


def test_candidates_come_first_so_their_menus_are_on_screen(plan_env, st):
    """★ 감독 12-10 밤 ② 4 — 화면은 앞 20줄만 그린다. 「다시 등록함」 줄이 앞을 채워 「이 줄 빼기」가 붙는 후보 줄이 안 보였다."""
    RR = plan_env
    st.state_set(RR.MAP_KEY.format("gocosmos"), {"map": {"c1": {"new_channel_no": "N1"}, "c2": {"new_channel_no": "N2"}}})
    RR._remember_hold("gocosmos", {"channel_no": "c3", "to_id": "50001"}, RR.row_reason(KC_RAW), KC_RAW)
    p = RR.build_plan("gocosmos")
    assert [(r["channel_no"], r["verdict"]) for r in p["rows"]] == [("c4", "다시 등록 후보"), ("c3", "인증 정보 필요"),
                                                                    ("c1", "다시 등록함"), ("c2", "다시 등록함")]


def test_rows_already_reregistered_are_never_sent_again_even_from_a_stale_list(plan_env, st):
    """★ 감독 12-10 밤 ② 5 — 실행이 끝난 뒤에도 버튼이 「42건」이었다. 목록을 다시 만들기 전에 눌러도 방금 다시 등록한 줄은 나가지 않는다."""
    RR = plan_env
    from src.services import durable_job as DJ
    RR.build_plan("gocosmos")                                                             # 실행 전 목록 — 4줄 모두 후보
    st.state_set(RR.MAP_KEY.format("gocosmos"), {"map": {"c1": {"new_channel_no": "N1"}, "c2": {"new_channel_no": "N2"}}})   # 그 뒤 두 줄이 다시 등록됨
    RR._remember_hold("gocosmos", {"channel_no": "c3", "to_id": "50001"}, RR.row_reason(KC_RAW), KC_RAW)                      # 한 줄은 KC 로 거부됨
    assert [r["verdict"] for r in RR.plan("gocosmos")["rows"]] == ["다시 등록 후보"] * 4      # 목록은 아직 옛 그대로(버튼 「4건」)
    assert RR.start("gocosmos", 4, "t")["ok"] is False                                    # 옛 건수로는 안 나간다 — 화면을 새로 고치라고 한다
    out = RR.start("gocosmos", 1, "t", runner=lambda t: {"ok": True})
    assert out == {"ok": True, "total": 1}
    assert [t["channel_no"] for t in DJ.get(RR.RUN_KEY.format("gocosmos"))["targets"]] == ["c4"]


def test_the_list_is_rebuilt_by_itself_when_a_run_ends(plan_env, st):
    RR = plan_env
    RR.build_plan("gocosmos")
    sent, rec = _run(RR, st, "gocosmos", {"c2": {"ok": False, "raw": KC_RAW}}, n=4)
    assert sent == ["c1", "c2", "c3", "c4"] and rec["state"] == "done"
    p = RR.plan("gocosmos")                                                               # 누가 「목록 만들기」를 누르지 않아도
    assert p["by_verdict"] == {"다시 등록함": 3, "인증 정보 필요": 1} and p["candidates"] == 0
    assert RR.start("gocosmos", 0, "t") == {"ok": False, "error": "다시 등록할 줄이 없어요(리프 정한 줄만)."}


def test_a_reason_written_under_an_older_fix_version_no_longer_holds_the_row(plan_env, st, monkeypatch):
    RR = plan_env
    RR._remember_hold("gocosmos", {"channel_no": "c2", "to_id": "50001"}, RR.row_reason(CUSTOMS_RAW), CUSTOMS_RAW)
    monkeypatch.setattr(RR, "HOLD_VER", RR.HOLD_VER + 1)                                  # 등록 몸통 조립을 고친 판
    assert RR.holds("gocosmos") == {} and RR.build_plan("gocosmos")["candidates"] == 4
