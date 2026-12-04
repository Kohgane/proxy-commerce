"""12-04 앱 심사 — App Privacy 신고 근거와 /privacy 가 같은 것을 말하는지(빠진 항목이 다시 사라지지 않게)."""
import pytest


@pytest.fixture
def client():
    from src.order_webhook import app
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def test_privacy_lists_what_code_actually_handles(client):
    h = client.get("/privacy").get_data(as_text=True)
    for must in ("앱 알림 기기 토큰", "프로필 사진", "패스키 공개키", "셀러가 올린 사진", "소싱 검색어", "기능 사용 횟수",
                 "텔레그램 대화방 번호", "접속 기록(IP·브라우저/기기 정보", "고객 통관 정보", "구매대행 주문 고객 이메일",
                 "MyMemory", "Anthropic", "Resend", "Apple(APNs)", "분석 도구·광고 도구·크래시 수집 도구를 넣지 않았습니다",
                 "Supabase(데이터베이스)", "구매자 원본 정보는 저장하지 않습니다", "2026-12-04 보완"):
        assert must in h, must
    t = client.get("/privacy.txt").get_data(as_text=True)
    assert "앱 알림 기기 토큰" in t and "추적 없음" in t and "Anthropic" in t and "Resend" in t


def test_ios_app_has_no_third_party_sdk_and_review_kit_table():
    import pathlib
    proj = pathlib.Path("mobile/ios/project.yml").read_text(encoding="utf-8")
    assert "packages:" not in proj and "dependencies:\n      - target: GogabridjShare" in proj   # 외부 SDK 0 — 표의 「추적 아니요·크래시 없음」 근거
    kit = pathlib.Path("docs/appstore/review_kit_1204.md").read_text(encoding="utf-8")
    for must in ("연락처 정보 › 이메일 주소", "식별자 › 기기 ID", "사용자 콘텐츠 › 사진 또는 비디오", "진단 › 기타 진단 데이터",
                 "검색 기록", "추적(Tracking): 전부 「아니요」"):
        assert must in kit, must
