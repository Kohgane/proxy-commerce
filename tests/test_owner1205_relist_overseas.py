"""감독 12-05 아침 1 — 이미 해외 출고지인 판매중지 줄을 켤 때: 출고지 같고 돈 칸(반품·교환비)이 기준 이상이면 **수정 요청(PUT) 없이**
change-status만. 돈 칸이 기준보다 낮으면 돈 칸만 올리고 배송 방법·택배사·통관 판매 칸(businessCustomsClearanceSaleYn)은 그 줄 값 그대로."""
from src.uploaders.naver_uploader import NaverSmartStoreUploader as N

BASE = {"shippingAddressId": 9, "deliveryType": "DELIVERY", "deliveryCompany": "CJGLS", "returnDeliveryFee": 30000,
        "exchangeDeliveryFee": 50000, "businessCustomsClearanceSaleYn": False}


def _op(ret=30000, exc=50000, bcc=True, customs="NOT_APPLICABLE"):
    return {"statusType": "SUSPENSION", "name": "시험",
            "deliveryInfo": {"deliveryType": "DELIVERY", "deliveryCompany": "CJGLS", "businessCustomsClearanceSaleYn": bcc,
                             "claimDeliveryInfo": {"shippingAddressId": 9, "returnDeliveryFee": ret, "exchangeDeliveryFee": exc}},
            "detailAttribute": {"customsTaxType": customs, "taxType": "TAX"}}


class Up(N):
    def __init__(self, op):
        self.op, self.calls, self.puts = op, [], []

    def _api_request(self, m, path, data=None):
        self.calls.append((m, path))
        if m == "GET":
            return {"originProduct": dict(self.op)}
        if m == "PUT" and not path.endswith("change-status"):
            self.puts.append(data)
        return {}


def test_already_overseas_fees_at_base_sends_status_only():
    from src.services import smartstore_relist as SR
    up = Up(_op())                                                         # 22:4x 실패 줄 꼴(통관 판매 칸 true · 돈 칸 = 기준)
    r = SR._resume_one(up, "1", "", BASE)
    assert r["ok"] and up.puts == []                                       # 수정 요청 0
    assert [p for m, p in up.calls if m == "PUT"] == ["/v1/products/origin-products/1/change-status"]


def test_already_overseas_higher_fees_also_status_only():
    from src.services import smartstore_relist as SR
    up = Up(_op(ret=50000, exc=100000, bcc=False))
    assert SR._resume_one(up, "1", "", BASE)["ok"] and up.puts == []       # 기준보다 높은 돈 칸은 낮추지 않고 그대로


def test_already_overseas_lower_fees_raises_only_fees_keeps_customs_flag():
    from src.services import smartstore_relist as SR
    up = Up(_op(ret=20000, exc=40000, bcc=True))
    r = SR._resume_one(up, "1", "", BASE)
    assert r["ok"] and len(up.puts) == 1
    di = up.puts[0]["originProduct"]["deliveryInfo"]
    assert di["claimDeliveryInfo"]["returnDeliveryFee"] == 30000 and di["claimDeliveryInfo"]["exchangeDeliveryFee"] == 50000
    assert di["businessCustomsClearanceSaleYn"] is True and di["deliveryType"] == "DELIVERY"   # 통관 판매 칸 그대로(true→false 안 함)
    assert up.puts[0]["originProduct"]["detailAttribute"]["customsTaxType"] == "NOT_APPLICABLE"


def test_domestic_row_switch_still_uses_store_base():
    """국내 출고지 → 해외(switch_to)는 그대로 기준 6칸(해외 출고지 맞추기와 같은 길)."""
    from src.services import smartstore_relist as SR
    op = _op()
    op["deliveryInfo"]["claimDeliveryInfo"]["shippingAddressId"] = 1
    up = Up(op)
    assert SR._resume_one(up, "1", "9", BASE)["ok"] and len(up.puts) == 1
    di = up.puts[0]["originProduct"]["deliveryInfo"]
    assert di["claimDeliveryInfo"]["shippingAddressId"] == 9 and di["businessCustomsClearanceSaleYn"] is False


def test_outofstock_row_is_skipped_not_failed_and_does_not_halt(monkeypatch):
    """감독 12-05 오전 4 — 11:10 해외 출고지 맞추기가 품절 5줄 연속을 「같은 사유 실패」로 세어 274/702에서 멈췄다."""
    from src.services import ss_ship_switch as SW, smartstore_relist as SR
    op = _op()
    op["statusType"] = "OUTOFSTOCK"
    op["deliveryInfo"]["claimDeliveryInfo"]["shippingAddressId"] = 1
    up = Up(op)
    r = SW._switch_one(up, "1", BASE)
    assert r["ok"] and r["skipped"] and "OUTOFSTOCK" in r["raw"] and up.puts == []
    rec = {"done": [{"ok": True}, {"ok": True, "skipped": True}, {"ok": False}], "total": 5}
    assert SR.tally(rec) == "2건 보냄 · 성공 1 · 실패 1 · 건너뜀 1 · 안 보냄 2"
