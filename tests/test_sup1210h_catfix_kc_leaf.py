"""감독 12-10 밤 ② 2b — 「카테고리 고치기」: 새 리프가 KC 인증 대상이면 KC 특례(해외구매대행) 칸을 같이 싣는다.

고코스모스 스털링 엔진 모형 2줄(13709977229 · 13709995489)은 어린이 교구 리프(자연/과학교구 — 모델명 필수)가 아니라
「수집품>모형」으로 다시 정했다. 지금 리프(보드게임)와 대분류가 같아 「다시 등록」이 아니라 「카테고리 고치기」로 간다.
운영 읽기(12-15 · `ssbody`): 모형 리프는 `exceptionalCategories` 에 `KC_CERTIFICATION` 이 있고, 두 줄의 KC 특례 칸은 `{}` 로 비어 있다.
리프만 바꿔 보내면 12-10 「다시 등록」 5건과 같은 거절(「KC 인증대상 인증 종류를 선택하셔야 합니다」)이 난다.
같은 리프(충전기)에 판매중인 우리 상품 34건은 `KC_EXEMPTION_OBJECT` · `OVERSEAS` 로 올라가 있다.
"""
import pytest

EXEMPT = {"kcCertifiedProductExclusionYn": "KC_EXEMPTION_OBJECT", "kcExemptionType": "OVERSEAS"}


class _Up:
    """네이버 흉내 — 원상품 GET · 카테고리 GET · 몸통 PUT. 보낸 몸통을 남긴다."""
    account = "gocosmos"

    def __init__(self, kc_leaves=(), da=None, cat_error=False):
        from src.uploaders.naver_uploader import NaverSmartStoreUploader as N
        self._modify_origin = N._modify_origin.__get__(self)
        self.kc_leaves, self.cat_error, self.puts = set(kc_leaves), cat_error, []
        self.op = {"name": "니콜라토이 Stirling Engine", "salePrice": 74400, "statusType": "SALE", "leafCategoryId": "50004132",
                   "detailContent": "<p>본문</p>", "detailAttribute": dict(da if da is not None else {"certificationTargetExcludeContent": {}})}

    def _api_request(self, m, path, data=None):
        if path.startswith("/v1/categories/"):
            if self.cat_error:
                return {"error": "HTTP 500"}
            return {"exceptionalCategories": ["KC_CERTIFICATION"] if path.rsplit("/", 1)[-1] in self.kc_leaves else []}
        if m == "GET":
            return {"originProduct": {**self.op, "detailAttribute": dict(self.op["detailAttribute"])}, "smartstoreChannelProduct": {}}
        self.puts.append(data)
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


def test_moving_to_a_kc_leaf_carries_the_overseas_agent_exemption_and_the_notice():
    from src.services import ss_category_fix as CF
    from src.uploaders import naver_kc as KC
    up = _Up(kc_leaves={"50004136"})
    r = CF._fix_one(up, "13647000001", "50004136")
    sent = up.puts[0]["originProduct"]
    assert r["ok"] and r.get("kc_exemption") is True
    assert sent["leafCategoryId"] == "50004136"
    assert sent["detailAttribute"]["certificationTargetExcludeContent"] == EXEMPT
    assert sent["detailContent"] == KC.with_notice("<p>본문</p>") != "<p>본문</p>"
    assert "productCertificationInfos" not in sent["detailAttribute"]          # 인증 번호는 지어 넣지 않는다


def test_moving_to_a_leaf_that_is_not_a_kc_target_changes_the_leaf_only():
    from src.services import ss_category_fix as CF
    up = _Up(kc_leaves=set())
    r = CF._fix_one(up, "13647000001", "50000662")
    sent = up.puts[0]["originProduct"]
    assert r["ok"] and "kc_exemption" not in r
    assert sent["leafCategoryId"] == "50000662"
    assert sent["detailAttribute"] == {"certificationTargetExcludeContent": {}} and sent["detailContent"] == "<p>본문</p>"


def test_an_exemption_already_on_the_listing_is_sent_back_untouched():
    from src.services import ss_category_fix as CF
    up = _Up(kc_leaves={"50004136"}, da={"certificationTargetExcludeContent": dict(EXEMPT), "taxType": "TAX"})
    r = CF._fix_one(up, "13647000001", "50004136")
    sent = up.puts[0]["originProduct"]
    assert r["ok"] and "kc_exemption" not in r
    assert sent["detailAttribute"] == {"certificationTargetExcludeContent": EXEMPT, "taxType": "TAX"} and sent["detailContent"] == "<p>본문</p>"


def test_when_the_category_cannot_be_read_only_the_leaf_is_sent():
    from src.services import ss_category_fix as CF
    up = _Up(kc_leaves={"50004136"}, cat_error=True)
    r = CF._fix_one(up, "13647000001", "50004136")
    sent = up.puts[0]["originProduct"]
    assert r["ok"] and "kc_exemption" not in r
    assert sent["leafCategoryId"] == "50004136" and sent["detailAttribute"] == {"certificationTargetExcludeContent": {}}


def test_other_fields_of_the_listing_survive_the_exemption():
    from src.services import ss_category_fix as CF
    up = _Up(kc_leaves={"50004136"}, da={"certificationTargetExcludeContent": {}, "taxType": "TAX", "customsTaxType": "NOT_APPLICABLE",
                                          "seoInfo": {"sellerTags": [{"text": "모형"}]}})
    CF._fix_one(up, "13647000001", "50004136")
    da = up.puts[0]["originProduct"]["detailAttribute"]
    assert da["taxType"] == "TAX" and da["customsTaxType"] == "NOT_APPLICABLE" and da["seoInfo"] == {"sellerTags": [{"text": "모형"}]}
    assert up.puts[0]["originProduct"]["name"] == "니콜라토이 Stirling Engine" and up.puts[0]["originProduct"]["salePrice"] == 74400
