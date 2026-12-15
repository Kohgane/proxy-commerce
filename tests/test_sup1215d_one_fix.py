"""감독 12-15 밤 ② — 스마트스토어 한 줄만 고치기(카테고리 리프 + 「미성년자 구매 가능」).

셰고가 13510445052(Laffizz 토치라이터 2팩): 12-15 읽기에서 `minorPurchasable: true` · 캠핑용품 리프. 오너 승인으로 그 줄 하나만
리프 50004137 · 미성년자 구매 false 로. 순서 = GET 백업 → PUT(두 칸만) → GET 확인. 카테고리가 거부되면 성인 인증 칸만 한 번 더.
"""
import pytest

CH, ORIGIN = "13510445052", "13451362470"


class _Up:
    """네이버 흉내 — 채널 GET · 원상품 GET · 카테고리 GET · 원상품 PUT. 보낸 몸통을 남기고, PUT 이 받아들여지면 그 값으로 바뀐다."""
    account = "chezgoga"

    def __init__(self, reject_leaf=False, minor=True, leaf="50001304", status="SALE", price_after=None, get_error=False):
        from src.uploaders.naver_uploader import NaverSmartStoreUploader as N
        self._modify_origin = N._modify_origin.__get__(self)
        self.reject_leaf, self.price_after, self.get_error, self.puts, self.gets = reject_leaf, price_after, get_error, [], []
        self.op = {"name": "Laffizz 토치 라이터 2팩", "salePrice": 39800, "statusType": status, "leafCategoryId": leaf,
                   "detailContent": "<p>본문</p>", "detailAttribute": {"minorPurchasable": minor, "sellerCodeInfo": {"sellerManagementCode": "X1"}}}

    def _body(self):
        return {"originProduct": {**self.op, "detailAttribute": dict(self.op["detailAttribute"])}, "smartstoreChannelProduct": {"channelProductName": "L"}}

    def _api_request(self, m, path, data=None):
        if path.startswith("/v1/categories/"):
            return {"exceptionalCategories": []}
        if m == "GET":
            self.gets.append(path)
            return {"error": "HTTP 500"} if self.get_error else self._body()
        self.puts.append(data)
        sent = data["originProduct"]
        if self.reject_leaf and str(sent.get("leafCategoryId")) != str(self.op["leafCategoryId"]):
            return {"error": "HTTP 400", "http_status": 400, "body": '{"invalidInputs":[{"name":"originProduct.leafCategoryId","message":"카테고리를 변경할 수 없습니다."}]}'}
        self.op = {**sent, "detailAttribute": dict(sent["detailAttribute"])}
        if self.price_after is not None:
            self.op["salePrice"] = self.price_after
        return {"ok": True}


@pytest.fixture(autouse=True)
def _clean():
    from src.db import image_translate_queue_pg as S
    from src.uploaders import naver_kc as KC
    S.reset_for_tests()
    KC._MEM.clear()
    yield
    S.reset_for_tests()
    KC._MEM.clear()


def _fix(up, **kw):
    from src.services import ss_one_fix as F
    args = dict(leaf="50004137", minor=False, origin_no=ORIGIN, by="오너 승인(감독 12-15 밤 ②)", up=up)
    args.update(kw)
    return F.fix_one("chezgoga", CH, **args)


def test_both_cells_go_in_one_request_on_top_of_the_body_that_was_read():
    up = _Up()
    r = _fix(up)
    assert r["ok"] is True and len(up.puts) == 1
    sent = up.puts[0]["originProduct"]
    assert sent["leafCategoryId"] == "50004137" and sent["detailAttribute"]["minorPurchasable"] is False
    assert sent["salePrice"] == 39800 and sent["statusType"] == "SALE" and sent["name"] == "Laffizz 토치 라이터 2팩"
    assert sent["detailAttribute"]["sellerCodeInfo"] == {"sellerManagementCode": "X1"}       # 다른 칸은 조회한 값 그대로
    assert up.puts[0]["smartstoreChannelProduct"] == {"channelProductName": "L"}
    assert set(r["sent"]) == {"leafCategoryId", "minorPurchasable"} and r["cat_rejected"] == ""
    assert r["before"] == {"status": "SALE", "leaf": "50001304", "minor": True, "price": 39800, "name": "Laffizz 토치 라이터 2팩"}
    assert r["after"]["leaf"] == "50004137" and r["after"]["minor"] is False
    assert r["verify"] == {"minor": True, "leaf": True, "status_same": True, "price_same": True}


def test_the_body_is_backed_up_before_anything_is_sent():
    from src.db import image_translate_queue_pg as S
    from src.services import ss_one_fix as F
    up = _Up()
    r = _fix(up)
    saved = S.state_get(F.BACKUP_PREFIX + CH)
    assert r["backup_key"] == F.BACKUP_PREFIX + CH
    assert saved["body"]["originProduct"]["leafCategoryId"] == "50001304"
    assert saved["body"]["originProduct"]["detailAttribute"]["minorPurchasable"] is True
    assert up.gets[0].endswith(f"/channel-products/{CH}")                                    # 첫 요청이 백업용 GET


def test_when_the_category_is_refused_only_the_adult_cell_is_sent_again_and_the_refusal_is_reported():
    up = _Up(reject_leaf=True)
    r = _fix(up)
    assert len(up.puts) == 2
    assert up.puts[1]["originProduct"]["leafCategoryId"] == "50001304"                      # 두 번째 요청은 리프를 건드리지 않는다
    assert up.puts[1]["originProduct"]["detailAttribute"]["minorPurchasable"] is False
    assert "카테고리를 변경할 수 없습니다" in r["cat_rejected"]
    assert r["sent"] == ["minorPurchasable"]
    assert r["after"]["leaf"] == "50001304" and r["after"]["minor"] is False
    assert r["verify"]["leaf"] is False and r["ok"] is True                                  # 카테고리는 보고만 — 성인 인증이 맞으면 성공


def test_a_row_that_already_has_both_values_is_not_sent():
    up = _Up(minor=False, leaf="50004137")
    r = _fix(up)
    assert up.puts == [] and r["sent"] == [] and r["ok"] is True


def test_nothing_is_sent_when_the_origin_number_is_unknown():
    up = _Up()
    r = _fix(up, origin_no="")
    assert up.puts == [] and r["ok"] is False and "원상품 번호" in r["error"]


def test_nothing_is_sent_when_the_first_read_fails():
    up = _Up(get_error=True)
    r = _fix(up)
    assert up.puts == [] and r["ok"] is False and "조회 실패" in r["error"]


def test_a_price_that_differs_after_the_change_fails_the_check():
    up = _Up(price_after=41000)
    r = _fix(up)
    assert r["verify"]["price_same"] is False and r["ok"] is False


def test_a_sold_out_row_is_not_sent():
    up = _Up(status="OUTOFSTOCK")
    r = _fix(up)
    assert up.puts == [] and r["ok"] is False and r["status_type"] == "OUTOFSTOCK"


@pytest.mark.parametrize("bad", [dict(leaf="캠핑"), dict(leaf="", minor=None)])
def test_bad_input_is_refused_before_any_request(bad):
    up = _Up()
    r = _fix(up, **bad)
    assert up.gets == [] and up.puts == [] and r["ok"] is False


def test_the_ops_queue_row_reaches_the_same_function(monkeypatch):
    from src.services import oneshot_ops as O, ss_one_fix as F
    seen = {}
    monkeypatch.setattr(F, "fix_one", lambda *a: seen.setdefault("a", a) and {"ok": True})
    assert "ss_one_fix" in O.OPS and "ss_one_fix" not in O.REQUEUE_SAFE_OPS                 # 마켓 전송 — 끊겨도 다시 넣지 않는다
    O._run({"op": "ss_one_fix", "store": "chezgoga", "channel_no": CH, "leaf": "50004137", "minor": False, "why": "오너 승인"})
    assert seen["a"] == ("chezgoga", CH, "50004137", False, "", "오너 승인")
