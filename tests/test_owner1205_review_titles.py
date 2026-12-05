"""감독 12-05 오후 3 — 심사 견본 제목이 쿠팡 상품명 20자 넘게(편집 첫 화면에 빨간 「20자보다 짧아요」 없게) ·
같은 유형: 끝 글자가 조사처럼 보이는 외래어(그레이 → 그레) 잘림."""
from src.uploaders import coupang_title as CT
from src.services import review_account as RA


def test_review_samples_have_no_coupang_name_warning():
    for t, *_ in RA.SAMPLES:
        r = CT.build_name({"title_ko": t, "title": t})
        assert len(r["name"]) >= CT.MIN_LEN and not r["warnings"], (t, r)


def test_loanword_ending_not_stripped_as_particle():
    assert CT._strip_particle("그레이") == "그레이"
    assert CT._strip_particle("트레이") == "트레이"
    assert CT._strip_particle("가방이") == "가방"                   # 진짜 조사는 그대로 뗌
    assert "그레이" in CT.build_name({"title_ko": "빈티지 가죽 브리프케이스 그레이 소가죽 서류가방"})["name"]
