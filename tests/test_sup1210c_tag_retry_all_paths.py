"""감독 12-10 오후 6 — 「거부된 태그만 빼고 한 번 더」를 원상품 몸통을 PUT 하는 **모든 길**에 · 뺀 태그는 줄마다.

운영 원문(12-10 고코스모스 「판매중 값 맞추기 30%↑」 실패 2건 · 채널 13180802743 · 13180876989):
    네이버가 수정을 거부했어요 — (필드 이름 없음) — 값 확인(유효하지 않는 판매자 입력 태그 코드 (코드: 189598 태그명: 포터가방) 입니다.)

다시 보내기는 `NaverSmartStoreUploader._modify_origin` 한 곳에 있다. 원상품 몸통을 고치는 길 — 판매중 값 맞추기(30% 이하 · 30%↑) ·
품절 처리 · 판매 재개(출고지 맞춘 뒤 켬) · 카테고리 고치기 · 해외 출고지 맞추기 · 대표 사진 · 값 올려 켜기 — 은 전부 그 함수를 지난다.
여기서는 길마다: ① 첫 PUT 이 태그로 거부되면 그 태그만 빼고 **한 번** 더 보내 통과한다 ② 그 줄에 뺀 태그가 남는다(`tags_dropped`).
"""
import pytest

from tests.test_sup1208d_night import _mem
from tests._ast_probe import calls_in

CODE_BODY = ('{"code":"BAD_REQUEST","message":"잘못된 요청 파라미터 입니다.","invalidInputs":[{"type":"NotValid","message":'
             '"유효하지 않는 판매자 입력 태그 코드 (코드: 189598 태그명: 포터가방) 입니다."}]}')
REJECT = {"error": "HTTP 400", "http_status": 400, "body": CODE_BODY}
KEEP = {"code": 7, "text": "서류가방"}
SIX = {"shippingAddressId": 111, "returnAddressId": 222, "deliveryCompany": None, "returnDeliveryFee": 30000, "exchangeDeliveryFee": 60000}


def _op(status="SALE"):
    return {"name": "포터요시다 536-17048 인터랙티브 2웨이 서류가방", "salePrice": 400000, "stockQuantity": 3, "statusType": status,
            "leafCategoryId": "50004828", "images": {"representativeImage": {"url": "https://shop-phinf.pstatic.net/old.jpg"}, "optionalImages": []},
            "deliveryInfo": {"deliveryCompany": "CJGLS", "claimDeliveryInfo": {"shippingAddressId": 1, "returnAddressId": 2,
                                                                                "returnDeliveryFee": 5000, "exchangeDeliveryFee": 10000}},
            "detailAttribute": {"seoInfo": {"sellerTags": [{"code": 189598, "text": "포터가방"}, dict(KEEP)]}, "taxType": "TAX",
                                "customsTaxType": "NOT_APPLICABLE"}}


class _Up:
    """네이버 흉내 — 몸통 PUT(`/v2/…/origin-products/{no}`)의 첫 번째는 태그 코드 거부, 두 번째부터는 통과. 상태 바꾸기는 통과."""
    account = "gocosmos"

    def __init__(self, status="SALE", always_reject=False):
        from src.uploaders.naver_uploader import NaverSmartStoreUploader as N
        self._modify_origin = N._modify_origin.__get__(self)
        self.op, self.body_puts, self.status_puts, self.always = _op(status), [], [], always_reject

    def _api_request(self, m, path, data=None):
        if m == "GET":
            return {"originProduct": {**self.op, "detailAttribute": {**self.op["detailAttribute"]}},
                    "smartstoreChannelProduct": {"naverShoppingRegistration": True}}
        if path.endswith("/change-status"):
            self.status_puts.append(data)
            return {"ok": True}
        self.body_puts.append(data)
        return dict(REJECT) if (self.always or len(self.body_puts) == 1) else {"ok": True}


def _price(up, mode):
    from src.services import ss_sale_margin as SM
    return SM._go_one(up, mode, {"origin_no": "13122536879", "fit_price": 598000, "sale_price": 400000})


def _stock(up):
    from src.services import ss_sale_margin as SM
    return SM._go_one(up, "soldout", {"origin_no": "13122536879", "sale_price": 400000})


def _resume(up):
    from src.services import smartstore_relist as SR
    return SR._resume_one(up, "13122536879", "", dict(SIX))


def _resume_switch(up):
    from src.services import smartstore_relist as SR
    return SR._resume_one(up, "13122536879", "999", dict(SIX))


def _category(up):
    from src.services import ss_category_fix as CF
    return CF._fix_one(up, "13122536879", "50000639", {"leafCategoryId": "50004828"})


def _ship(up):
    from src.services import ss_ship_switch as SW
    return SW._switch_one(up, "13122536879", dict(SIX))


def _photo(up):
    from src.services import ss_rep_photo as RP
    return RP._set_rep(up, "13122536879", "https://shop-phinf.pstatic.net/new.jpg")


def _price_on(up):
    from src.services import ss_price_relist as PR
    return PR._go_one(up, {"origin_no": "13122536879", "fit_price": 598000, "sale_price": 400000}, dict(SIX))


PATHS = [("판매중 값 맞추기(30% 이하)", lambda up: _price(up, "price"), "SALE"),
         ("판매중 값 맞추기(30%↑)", lambda up: _price(up, "price_big"), "SALE"),
         ("품절 처리", _stock, "SALE"),
         ("판매 재개(출고지 바꿔 켬)", _resume_switch, "SUSPENSION"),
         ("카테고리 고치기", _category, "SALE"),
         ("해외 출고지 맞추기", _ship, "SALE"),
         ("대표 사진 바꾸기", _photo, "SALE"),
         ("값 올려 켜기", _price_on, "SUSPENSION")]


@pytest.mark.parametrize("label,go,status", PATHS, ids=[p[0] for p in PATHS])
def test_every_body_put_path_retries_once_without_the_rejected_tag_and_writes_it_on_the_row(monkeypatch, label, go, status):
    """★ 12-10 고코스모스 포터 2줄 — 어느 버튼으로 보내든 같은 일이 일어난다."""
    from src.uploaders import naver_tags as NT
    mem = {}
    _mem(monkeypatch, mem)
    up = _Up(status)
    r = go(up)
    assert r.get("ok"), (label, r)
    assert r.get("tags_dropped") == ["포터가방"], (label, r)                       # 줄에 남는다
    assert len(up.body_puts) == 2, (label, len(up.body_puts))                    # 처음 한 번 + 다시 한 번 — 그 이상 없음
    first, second = (b["originProduct"]["detailAttribute"]["seoInfo"]["sellerTags"] for b in up.body_puts)
    assert [t["text"] for t in first] == ["포터가방", "서류가방"] and second == [KEEP]   # 거부된 태그만 빠지고 나머지는 그대로
    kept = {k: v for k, v in up.body_puts[1]["originProduct"].items() if k != "detailAttribute"}
    assert kept == {k: v for k, v in up.body_puts[0]["originProduct"].items() if k != "detailAttribute"}   # 고치려던 칸은 두 번 다 같은 값
    row = NT.log("gocosmos")["13122536879"]                                      # 스토어 기록(화면 「태그를 빼고 보낸 줄」)에도
    assert [d["text"] for d in row["dropped"]] == ["포터가방"]


def test_resume_of_a_row_already_on_the_overseas_address_sends_no_body_and_has_nothing_to_drop(monkeypatch):
    """판매 재개에서 출고지가 이미 맞는 줄은 몸통을 보내지 않는다(상태만 바꿈) — 태그를 건드릴 일이 없다."""
    mem = {}
    _mem(monkeypatch, mem)
    up = _Up("SUSPENSION")
    r = _resume(up)                                                 # only_if_sid = 111 인데 그 줄은 1 → 몸통 PUT 없음
    assert r["ok"] and r.get("status_only") and not up.body_puts and len(up.status_puts) == 1 and "tags_dropped" not in r


@pytest.mark.parametrize("label,go,status", PATHS, ids=[p[0] for p in PATHS])
def test_a_second_rejection_is_a_plain_failure_and_nothing_is_recorded_as_dropped(monkeypatch, label, go, status):
    """다시 보낸 것도 거부되면 실패 그대로 — 뺐다고 적지 않는다(네이버에는 안 빠졌으니) · 세 번째는 보내지 않는다."""
    from src.uploaders import naver_tags as NT
    mem = {}
    _mem(monkeypatch, mem)
    up = _Up(status, always_reject=True)
    r = go(up)
    assert not r.get("ok") and "tags_dropped" not in r, (label, r)
    assert "또 거부" in str(r.get("raw") or r.get("error") or ""), (label, r)
    n_first = 2                                                     # 고치려던 요청: 처음 + 다시
    assert len(up.body_puts) in (n_first, n_first + 2), (label, len(up.body_puts))   # 값 올려 켜기만 값 되돌리기(처음 + 다시)가 더 있다
    assert not (NT.log("gocosmos").get("13122536879") or {}).get("dropped")


def test_run_records_keep_the_dropped_tags_per_row(monkeypatch):
    """실행 기록(done 줄)이 `tags_dropped`를 버리지 않는다 — 값 맞추기 실행을 끝까지 돌려 본다."""
    from src.services import ss_sale_margin as SM
    row = SM._go_one(_UpNoStore(monkeypatch), "price_big", {"origin_no": "13122536879", "fit_price": 598000, "sale_price": 400000})
    assert row["ok"] and row["tags_dropped"] == ["포터가방"] and row["sent_price"] == 598000


def _UpNoStore(monkeypatch):
    _mem(monkeypatch, {})
    return _Up("SALE")


def test_the_one_helper_is_what_every_path_uses():
    """구조: 줄에 뺀 태그를 싣는 것은 `naver_tags.carry` 한 함수 · 몸통을 고치는 것은 `_modify_origin` 한 함수."""
    from src.services import ss_sale_margin as SM, ss_category_fix as CF, ss_ship_switch as SW, ss_rep_photo as RP
    from src.services import ss_price_relist as PR, smartstore_relist as SR, relist_fix as RF
    for fn in (SM._set_stock, CF._fix_one, SW._switch_one, RP._set_rep, PR._set_price):
        c = calls_in(fn)
        assert "_modify_origin" in c and "carry" in c, fn.__qualname__
    assert "carry" in calls_in(SR._resume_one) and "_switch_one" in calls_in(SR._resume_one)
    assert {"carry", "_modify_origin"} <= calls_in(RF.naver)
    for fn in (SM._go_one, SM._set_stock, CF._fix_one, SW._switch_one, RP._set_rep, PR._set_price):
        assert "_api_request" not in {x.split(".")[-1] for x in calls_in(fn)}, fn.__qualname__   # 몸통을 직접 PUT 하지 않는다


def test_carry_is_a_noop_without_dropped_tags():
    from src.uploaders import naver_tags as NT
    assert NT.carry({"ok": True}, {"success": True}) == {"ok": True}
    assert NT.carry({"ok": True}, None) == {"ok": True}
    assert NT.carry({"ok": True}, {"tags_dropped": ["a", "b"]}) == {"ok": True, "tags_dropped": ["a", "b"]}
