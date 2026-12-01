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
