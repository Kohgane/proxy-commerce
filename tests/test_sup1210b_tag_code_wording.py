"""감독 12-10 낮 4 — 고코스모스 「판매중 값 맞추기 30%↑」 50건 중 실패 2건.

운영 원문(12-10 14:54 KST · 두 줄 같은 사유):
    네이버가 수정을 거부했어요 — (필드 이름 없음) — 값 확인(유효하지 않는 판매자 입력 태그 코드 (코드: 189598 태그명: 포터가방) 입니다.)

12-08 밤에 만든 「거부된 태그만 빼고 한 번 더」는 「태그로 등록할 수 없는 단어…」 문구만 알아봤다. 같은 거부의 다른 문구(태그 **코드**가 유효하지 않음)도
같은 길로 — 그 태그만 빼고 한 번 더 · 뺀 태그는 줄에 적는다.
"""
from tests.test_sup1208d_night import _Up, _body, _mem

CODE_BODY = ('{"code":"BAD_REQUEST","message":"잘못된 요청 파라미터 입니다.","invalidInputs":[{"type":"NotValid","message":'
             '"유효하지 않는 판매자 입력 태그 코드 (코드: 189598 태그명: 포터가방) 입니다."}]}')


def test_the_code_wording_is_read_as_a_tag_rejection():
    from src.uploaders import naver_tags as NT
    assert NT.rejected_tags(CODE_BODY) == ["포터가방"] and NT.rejected_codes(CODE_BODY) == ["189598"]
    assert NT.rejected_codes("태그로 등록할 수 없는 단어가 포함되었습니다. (태그명: extra)") == []          # 코드가 없는 문구
    assert NT.rejected_tags("유효하지 않는 카테고리 코드 (코드: 189598) 입니다.") == []                  # 태그 거부가 아니면 손대지 않는다
    assert NT.rejected_codes("유효하지 않는 카테고리 코드 (코드: 189598) 입니다.") == []


def test_drop_matches_by_code_when_the_text_differs():
    from src.uploaders import naver_tags as NT
    body = _body([{"code": 189598, "text": "포터 가방(구)"}, {"code": 2, "text": "서류가방"}])
    out, gone = NT.drop(body, ["포터가방"], codes=["189598"])
    assert gone == [{"text": "포터 가방(구)", "code": 189598}]
    assert out["originProduct"]["detailAttribute"]["seoInfo"]["sellerTags"] == [{"code": 2, "text": "서류가방"}]
    assert NT.drop(body, [], codes=[])[1] == [] and NT.drop(body, ["없는태그"], codes=["999"])[1] == []


def test_price_fix_goes_through_after_dropping_the_invalid_tag_code(monkeypatch):
    """★ 포터요시다 536-17048 · 요시다포터 538-16163 — 값만 바꾸려는 요청이 옛 태그 코드 때문에 막혔다."""
    from src.uploaders import naver_tags as NT
    mem = {}
    _mem(monkeypatch, mem)
    up = _Up([{"code": 189598, "text": "포터가방"}, {"code": 7, "text": "서류가방"}],
             {"error": "HTTP 400", "http_status": 400, "body": CODE_BODY}, {"ok": True})
    r = up._modify_origin("13122536879", lambda op: {"salePrice": 598000})
    assert r["success"] and r["tags_dropped"] == ["포터가방"] and len(up.puts) == 2
    sent = up.puts[1]["originProduct"]
    assert sent["detailAttribute"]["seoInfo"]["sellerTags"] == [{"code": 7, "text": "서류가방"}] and sent["salePrice"] == 598000
    row = NT.log("chezgoga")["13122536879"]
    assert [d["text"] for d in row["dropped"]] == ["포터가방"] and row["rejected"] == ["포터가방"]


def test_still_only_one_retry_for_the_code_wording(monkeypatch):
    mem = {}
    _mem(monkeypatch, mem)
    up = _Up([{"code": 189598, "text": "포터가방"}], {"error": "HTTP 400", "http_status": 400, "body": CODE_BODY},
             {"error": "HTTP 400", "http_status": 400, "body": CODE_BODY})
    r = up._modify_origin("1", lambda op: {"salePrice": 1})
    assert r["success"] is False and len(up.puts) == 2 and "또 거부" in r["error"]
