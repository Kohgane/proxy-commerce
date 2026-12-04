"""감독 12-04 밤 — 관부가세 칸 수리 실전 실패 뒤: dry = 실제 보내는 길(같은 mutate·같은 몸통) · 거부되면 보낸 칸·원문 전체 기록 ·
「수리 중 — 누르지 마세요」 한 줄(수리 판 올리면 사라짐) · 판매 재개·값 올려 켜기·출고지 맞추기·셰고가 1건이 같은 길."""
import pytest

from src.uploaders.naver_uploader import NaverSmartStoreUploader as N


@pytest.fixture
def state(monkeypatch):
    from src.db import image_translate_queue_pg as st
    mem = {}
    monkeypatch.setattr(st, "state_get", lambda k: mem.get(k))
    monkeypatch.setattr(st, "state_set", lambda k, v: mem.__setitem__(k, v))
    return mem


def _op(customs=None):
    da = {"originAreaInfo": {"originAreaCode": "0200037", "importer": "x"}, "taxType": "TAX"}
    if customs is not None:
        da["customsTaxType"] = customs
    return {"statusType": "SUSPENSION", "name": "시험",
            "deliveryInfo": {"deliveryType": "DELIVERY", "claimDeliveryInfo": {"shippingAddressId": 1, "returnDeliveryFee": 5000}},
            "detailAttribute": da}


class Up(N):
    """실제 `_modify_origin`(GET→mutate→몸통 조립→PUT) — 네이버 호출만 흉내. `reject`면 PUT에 400."""
    def __init__(self, op, reject=False):
        self.op, self.reject, self.puts, self.calls = op, reject, [], []

    def _api_request(self, m, path, data=None):
        self.calls.append((m, path))
        if m == "GET":
            return {"originProduct": dict(self.op)}
        if m == "PUT" and "origin-products" in path and not path.endswith("change-status"):
            self.puts.append(data)
            if self.reject:
                return {"error": "HTTP 400", "http_status": 400,
                        "body": '{"code":"InvalidInputs","invalidInputs":[{"name":"originProduct.detailAttribute.customsTaxType","message":"관부가세 입력이 필수"}]}'}
        return {}


WANT = {"shippingAddressId": 9, "deliveryType": "DELIVERY", "deliveryCompany": None, "returnDeliveryFee": 5000,
        "exchangeDeliveryFee": 10000, "businessCustomsClearanceSaleYn": None}


def test_dry_body_is_exactly_the_body_that_is_sent():
    from src.services import ss_ship_switch as SW
    dry_up, real_up = Up(_op()), Up(_op())
    d = SW._switch_one(dry_up, "1", WANT, floor=True, dry=True)
    assert d["dry"] and not dry_up.puts                                   # 보내지 않음
    SW._switch_one(real_up, "1", WANT, floor=True)
    assert real_up.puts and d["body"] == real_up.puts[0]                 # 같은 mutate · 같은 조립 = 같은 몸통
    assert d["sent"]["detailAttribute"]["customsTaxType"] == "NOT_APPLICABLE"
    r = SW.dry_one(Up(_op()), "1", WANT, floor=True)
    assert r["needs_fill"] and r["customs_after"] == "NOT_APPLICABLE" and r["sent"]["deliveryInfo"]["claimDeliveryInfo"]["shippingAddressId"] == 9


def test_relist_dry_follows_the_same_branch_and_never_sends():
    from src.services import smartstore_relist as SR
    up = Up(_op())
    r = SR._resume_one(up, "1", "9", WANT, dry=True)
    assert r["dry"] and r["ship"]["dry"] and not up.puts
    assert not any(p.endswith("change-status") for _m, p in up.calls)    # 상태 바꾸기도 안 보냄


def test_rejected_put_keeps_sent_fields_and_full_naver_body():
    from src.services import smartstore_relist as SR
    up = Up(_op(), reject=True)
    r = SR._resume_one(up, "1", "9", WANT)
    assert not r["ok"] and r["raw"].startswith("출고지 맞추기 실패")
    assert r["sent"]["detailAttribute"]["customsTaxType"] == "NOT_APPLICABLE"
    assert "invalidInputs" in r["naver_full"] and "customsTaxType" in r["naver_full"]
    assert "detailContent" not in str(r["sent"])                         # 본문·사진 같은 큰 칸은 안 남김


def test_hold_line_shows_until_fix_version_bumps(state, monkeypatch):
    from src.services import smartstore_relist as SR, ss_ship_switch as SW
    assert SW.customs_hold("gocosmos") == {"hold": False}
    raw = "출고지 맞추기 실패 — 네이버가 수정을 거부했어요 — originProduct.detailAttribute.customsTaxType — 값 확인"
    state[SR._RUN_KEY.format("gocosmos")] = {"finished_at": "2026-12-04T13:45:00+00:00", "done": [{"channel_no": "111", "ok": False, "raw": raw}]}
    assert SW.CUSTOMS_FIX_VER == 2 and SW.customs_hold("gocosmos") == {"hold": False}   # 12-04 밤 실패(판 1)는 이번 수리(판 2)로 사라짐
    state[SR._RUN_KEY.format("gocosmos")]["done"][0]["fix_ver"] = 2                     # 수리 뒤에도 또 거부되면 → 다시 뜬다
    h = SW.customs_hold("gocosmos")
    assert h["hold"] and h["line"] == "관부가세 칸 수리 중 — 누르지 마세요" and h["channel_no"] == "111"
    monkeypatch.setattr(SW, "CUSTOMS_FIX_VER", 3)                       # 다음 수리 커밋이 판을 올리면 → 사라짐
    assert SW.customs_hold("gocosmos") == {"hold": False}


def test_failed_row_1204_body_keeps_valid_customs_and_matches_selling_rows():
    """22:4x 실전 실패 줄 꼴(택배·CJ·통관 판매 칸 true·관세 칸 NOT_APPLICABLE · 이미 해외 출고지) → 기준값(통관 판매 칸 false)으로 보낼 몸통.
    고친 뒤: 관세 칸은 NOT_APPLICABLE 그대로(덮지 않음) — 판매중 해외 줄(택배·CJ·false·NOT_APPLICABLE)과 같은 꼴."""
    from src.services import ss_ship_switch as SW
    op = {**_op("NOT_APPLICABLE"), "deliveryInfo": {"deliveryType": "DELIVERY", "deliveryCompany": "CJGLS", "businessCustomsClearanceSaleYn": True,
          "claimDeliveryInfo": {"shippingAddressId": 9, "returnDeliveryFee": 30000, "exchangeDeliveryFee": 50000}}}
    want = {**WANT, "deliveryCompany": "CJGLS", "returnDeliveryFee": 30000, "exchangeDeliveryFee": 50000, "businessCustomsClearanceSaleYn": False}
    d = SW._switch_one(Up(op), "1", want, floor=True, dry=True)
    sent = d["sent"]
    assert sent["detailAttribute"]["customsTaxType"] == "NOT_APPLICABLE" and "customsTaxType" not in d["want"]
    assert sent["deliveryInfo"]["businessCustomsClearanceSaleYn"] is False and sent["deliveryInfo"]["deliveryType"] == "DELIVERY"
    for bad in ("", None, "PURCHASE_AGENT"):                              # 비었거나 목록 밖 값만 채운다
        d2 = SW._switch_one(Up(_op(bad)), "1", WANT, floor=True, dry=True)
        assert d2["sent"]["detailAttribute"]["customsTaxType"] == "NOT_APPLICABLE"
    assert SW.CUSTOMS_TAX_TYPE in SW.CUSTOMS_VALID and N.CUSTOMS_TAX_TYPE in SW.CUSTOMS_VALID


def test_hold_line_renders_above_three_buttons(state, monkeypatch):
    from src.order_webhook import app
    from src.seller_console import views as V
    monkeypatch.setattr(V, "_customs_hold", lambda store: {"hold": True, "line": "관부가세 칸 수리 중 — 누르지 마세요", "channel_no": "111"})
    monkeypatch.setattr(V, "_is_admin_user", lambda: True)
    app.config["TESTING"] = True
    html = app.test_client().get("/seller/admin/smartstore-relist?store=gocosmos", headers={"Accept": "text/html"}).get_data(as_text=True)
    if 'data-role="rl-go"' not in html:
        pytest.skip("판매 재개 화면이 이 환경에서 목록 없이 그려짐")
    assert html.count('data-role="rl-customs-hold"') == 3 and "관부가세 칸 수리 중 — 누르지 마세요" in html


def test_ssfail_groups_pass_rows_and_dries_with_store_target(state, monkeypatch):
    """2회차: 통과 줄을 (배송 방법 × 통관 판매 칸) 묶음마다 · dry는 실행처럼 base_want로(기록에 want6가 없음)."""
    from src.services import diag_export as D, smartstore_relist as SR, ss_address_audit as A, ss_ship_switch as SW
    import src.uploaders.naver_uploader as NU
    op_fail = {**_op("NOT_APPLICABLE"), "deliveryInfo": {"deliveryType": "DELIVERY", "deliveryCompany": "CJGLS", "businessCustomsClearanceSaleYn": True,
               "claimDeliveryInfo": {"shippingAddressId": 9, "returnDeliveryFee": 30000, "exchangeDeliveryFee": 50000}}}
    ops = {"F": op_fail, "P1": {**_op("NOT_APPLICABLE"), "statusType": "SALE"}, "P2": {**_op("PURCHASE_AGENT"), "statusType": "SALE"}}

    class FakeUp(Up):
        def __init__(self, account=None):
            super().__init__(op_fail)

        def _api_request(self, m, path, data=None):
            if m == "GET":
                return {"originProduct": dict(ops[path.rsplit("/", 1)[-1]])}
            return super()._api_request(m, path, data)
    monkeypatch.setattr(NU, "NaverSmartStoreUploader", FakeUp)
    monkeypatch.setattr(SR, "run_state", lambda store: {"done": [{"channel_no": "c1", "ok": False, "raw": "… detailAttribute.customsTaxType …"}],
                                                        "targets": [{"channel_no": "c1", "origin_no": "F", "switch_to": ""}]})
    monkeypatch.setattr(SW, "base_want", lambda store, **k: {"ok": True, "want": {**WANT, "shippingAddressId": 9, "deliveryType": "DELIVERY",
                                                                                  "deliveryCompany": "CJGLS", "businessCustomsClearanceSaleYn": False}})
    monkeypatch.setattr(A, "census_rows", lambda store: {"ok": True, "overseas_ids": ["9"], "rows": [
        {"s": "SALE", "sh": "9", "o": "P1", "c": "p1", "dv": {"deliveryType": "DIRECT", "businessCustomsClearanceSaleYn": False}},
        {"s": "SALE", "sh": "9", "o": "P2", "c": "p2", "dv": {"deliveryType": "DELIVERY", "businessCustomsClearanceSaleYn": False}}]})
    out = D._ssfail("gocosmos|1")
    assert out["dry"]["dry"] is True                                        # 기준값으로 실제 몸통을 만들었다
    assert {(g["배송 방법"], g["통관 판매 칸"]) for g in out["groups"]} == {("DIRECT", "False"), ("DELIVERY", "False")}
    assert {r["관세 칸"] for r in out["pass_rows"]} == {"NOT_APPLICABLE", "PURCHASE_AGENT"}
    dry_rows = {r["field"]: r.get("실패 줄 보낼 몸통(dry)") for r in out["table"]}
    assert dry_rows["deliveryInfo.businessCustomsClearanceSaleYn"] is False and dry_rows["detailAttribute.customsTaxType"] == "NOT_APPLICABLE"
