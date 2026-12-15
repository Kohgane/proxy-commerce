"""감독 12-15 14:25 편지 6 — 라이터 3줄의 스스 성인 인증 표시를 읽기 진단(`ssbody`)으로 본다.

몸통 한 줄 요약(`_body_line`)에 「미성년자 구매 가능」 칸을 싣는다. false = 성인 인증 상품 · true = 누구나 · 칸이 없으면 없다고 적는다."""
from src.services import diag_export as D


def _body(detail):
    return {"originProduct": {"statusType": "SALE", "name": "토치 라이터", "salePrice": 52000, "leafCategoryId": "50002729", "detailAttribute": detail},
            "smartstoreChannelProduct": {"channelProductDisplayStatusType": "ON"}}


def test_an_adult_only_listing_reads_as_not_purchasable_by_minors():
    assert D._body_line(_body({"minorPurchasable": False}))["미성년자구매"] is False


def test_an_ordinary_listing_reads_as_purchasable_by_minors():
    assert D._body_line(_body({"minorPurchasable": True}))["미성년자구매"] is True


def test_a_listing_without_the_field_says_so_instead_of_guessing():
    assert D._body_line(_body({}))["미성년자구매"] == "(칸 없음)"


def test_the_other_fields_of_the_line_are_unchanged():
    line = D._body_line(_body({"minorPurchasable": True, "customsTaxType": "TAX_PAID"}))
    assert line["status"] == "SALE" and line["판매가"] == 52000 and line["관부가세칸"] == "TAX_PAID" and line["전시"] == "ON"
