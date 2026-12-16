"""반려·거부 사유 → 수정법 사전(오너 브리프 2026-12-16 21:14 · 5).

지금까지 실제로 받은 사유(outbox · 실행 기록)에서 뽑았다. 순서:
  ① 표에 있으면 **규칙**으로 고친다(이미 코드가 있는 길을 가리킨다 — 여기서 다시 만들지 않는다)
  ② 표에 없을 때만 무료 모델(`src.ai.llm` 의 `free` — 손님 이름·주소·전화가 보이면 보내지 않는다)
  ③ 그래도 안 되면 「사람 확인」 카드 한 통.

`path`: rule(규칙이 고침) · reregister(지우지 않고 다시 등록 목록으로) · hold(후보에서 뺌 — 글자로 풀 일이 아님) ·
        human(사람이 정해야 함) · free_model(표에 없음).
표의 한 줄은 사유 원문의 **일부**(정규식)와, 고치는 코드가 어디 있는지(`where`)를 같이 적는다 — 근거 없는 줄은 두지 않는다.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional

RULE, REREGISTER, HOLD, HUMAN, FREE = "rule", "reregister", "hold", "human", "free_model"

#: (id · 마켓 · 사유 원문 조각 · 사유 이름 · 길 · 고치는 법 · 코드 위치 · 처음 본 때)
ENTRIES: List[Dict[str, str]] = [
    # ── 네이버 스마트스토어(커머스 API 거부 응답) ──
    {"id": "ss_tag_code", "market": "smartstore", "re": r"유효하지 않[는은] 판매자 입력 태그|태그\s*코드",
     "kind_ko": "거부된 검색 태그", "path": RULE, "how_ko": "거부된 태그만 빼고 같은 몸통으로 한 번 더 보낸다(뺀 태그는 줄마다 기록)",
     "where": "src.uploaders.naver_tags.carry", "seen": "12-10 고코스모스 2건(#1139 · #1140)"},
    {"id": "ss_kc_kind", "market": "smartstore", "re": r"KC\s*인증대상 인증 종류|productCertificationInfos",
     "kind_ko": "KC 인증 종류 누락", "path": RULE, "how_ko": "구매대행 KC 면제 칸을 채워 싣는다",
     "where": "src.services.ss_reregister._fill_kc_exemption", "seen": "12-10 다시 등록 5건(#1165)"},
    {"id": "ss_customs_tax", "market": "smartstore", "re": r"관부가세 입력이 필수|customsTaxType",
     "kind_ko": "해외 출고지 관부가세 칸 누락", "path": RULE, "how_ko": "출고지가 해외면 관부가세 칸을 항상 싣는다",
     "where": "src.services.ss_reregister", "seen": "12-10 다시 등록 1건(#1165)"},
    {"id": "ss_display_enum", "market": "smartstore", "re": r"channelProductDisplayStatusType|NotValidEnum",
     "kind_ko": "전시 상태 값 누락", "path": RULE, "how_ko": "전시 상태를 ON 으로 싣는다",
     "where": "src.services.ss_reregister", "seen": "12-10 다시 등록 첫 1건(#1146)"},
    {"id": "ss_discount_rule", "market": "smartstore", "re": r"즉시\s*할인|immediateDiscount",
     "kind_ko": "즉시할인 값 규칙", "path": RULE, "how_ko": "할인 종류(원·비율)에 맞는 값으로 다시 계산해 싣는다(보내기 직전 재확인)",
     "where": "src.services.ss_price_relist", "seen": "12-05 고코스모스 25줄"},
    {"id": "ss_major_category", "market": "smartstore", "re": r"대분류는 변경할 수 없",
     "kind_ko": "대분류 변경 불가", "path": REREGISTER, "how_ko": "카테고리 고치기로는 못 옮긴다 — 지우지 않고 「다시 등록」 목록으로",
     "where": "src.services.ss_category_fix", "seen": "12-02 · 12-16 Laffizz 1건(#1175)"},
    {"id": "ss_chem_cert", "market": "smartstore", "re": r"생활화학제품|안전확인대상",
     "kind_ko": "인증 정보 필요(생활화학제품)", "path": HOLD, "how_ko": "글자로 풀 일이 아니다 — 후보에서 빼고 사유를 남긴다",
     "where": "src.services.smartstore_relist", "seen": "12-08 캔들 7건"},
    {"id": "ss_child_model", "market": "smartstore", "re": r"어린이인증 대상 카테고리.*모델명|modelName",
     "kind_ko": "어린이 제품 리프(모델명 필수)", "path": HUMAN, "how_ko": "성인용이면 리프부터 다시 정한다 — 모델명을 지어내지 않는다",
     "where": "", "seen": "12-10 다시 등록 1건"},
    {"id": "ss_ip", "market": "smartstore", "re": r"IP_NOT_ALLOWED|허용\s*IP",
     "kind_ko": "허용 IP 미등록", "path": HUMAN, "how_ko": "네이버 커머스 API 센터의 허용 IP 에 서버 IP 를 넣는다(오너 손)",
     "where": "src.seller_console.smartstore_routing", "seen": "06-14"},
    # ── 쿠팡(심사 반려 사유 — 분류는 `src.pipeline.reject_watch.classify_rejection` 과 같은 뜻) ──
    {"id": "cp_image_spec", "market": "coupang", "re": r"대표\s*이미지|최소\s*500\s*\*\s*500|이미지.*규격|해상도",
     "kind_ko": "이미지 규격", "path": RULE, "how_ko": "큰 사진으로 다시 받아 바꾼 뒤 다시 낸다",
     "where": "src.pipeline.reject_watch.apply_prescription", "seen": "08-25 반려 1호"},
    {"id": "cp_option_unit", "market": "coupang", "re": r"구매 옵션 값 혹은 단위|옵션.*단위",
     "kind_ko": "옵션 단위", "path": RULE, "how_ko": "카테고리 메타의 기본 단위를 붙여 다시 보낸다",
     "where": "src.uploaders.coupang_options", "seen": "09월"},
    {"id": "cp_option_value", "market": "coupang", "re": r"옵션\s*값|구매\s*옵션|옵션\s*정보",
     "kind_ko": "옵션값", "path": RULE, "how_ko": "허용값 목록에 있는 값으로 바꾼다",
     "where": "src.uploaders.coupang_options", "seen": "09월"},
    {"id": "cp_saved_pending", "market": "coupang", "re": r"임시\s*저장|\bSAVED\b",
     "kind_ko": "임시저장(승인요청 누락)", "path": RULE, "how_ko": "다시 등록하지 않고 승인 요청만 다시 건다",
     "where": "src.services.reject_route", "seen": "09월"},
    {"id": "cp_trademark", "market": "coupang", "re": r"상표|권리\s*침해|지식\s*재산|위조|가품",
     "kind_ko": "상표권", "path": HUMAN, "how_ko": "삭제 권고 — 지우는 것은 사람이 확인한 뒤에",
     "where": "src.pipeline.reject_watch", "seen": "08월"},
    {"id": "cp_apple", "market": "coupang", "re": r"애플|아이폰|사전\s*승인",
     "kind_ko": "애플 카테고리 사전승인", "path": HOLD, "how_ko": "아이폰 표기 상품은 보류 · 삼성·픽셀용은 다시 낼 수 있다",
     "where": "src.pipeline.reject_watch", "seen": "08월"},
    # ── 글자 사유(두 마켓 공통 — 사전검증이 잡는다) ──
    {"id": "ad_claim", "market": "*", "re": r"표시광고|최저가|무료배송|할인율|쿠폰",
     "kind_ko": "표시광고 위험 문구", "path": RULE, "how_ko": "걸린 조각만 뺀다(다른 과장 표현으로 바꾸지 않는다)",
     "where": "src.services.reject_autofix.rule_fix", "seen": "10-13 · 10-27"},
    {"id": "foreign_name", "market": "*", "re": r"한자·가나가 남았|원문\(외국어\)이 남은",
     "kind_ko": "상품명에 남은 원문", "path": RULE, "how_ko": "남은 한자·가나 조각을 뺀다(뺀 뒤 이름이 너무 짧아지면 규칙으로 고치지 않는다)",
     "where": "src.services.reject_autofix.rule_fix", "seen": "10-13"},
]

_COMPILED = [(e, re.compile(e["re"], re.I)) for e in ENTRIES]


def lookup(market: str, text: str) -> Optional[Dict[str, str]]:
    """사유 원문 → 표의 한 줄(없으면 None). 마켓이 맞는 줄을 먼저 본다."""
    s = str(text or "")
    if not s.strip():
        return None
    m = str(market or "").partition(":")[0].lower()
    hits = [e for e, rx in _COMPILED if rx.search(s)]
    for e in hits:
        if e["market"] == m:
            return e
    for e in hits:
        if e["market"] == "*":
            return e
    return hits[0] if hits and not m else None


def plan(market: str, text: str) -> Dict[str, str]:
    """`{path, id, kind_ko, how_ko, where}` — 표에 없으면 `path=free_model`(그다음은 사람 확인)."""
    e = lookup(market, text)
    if not e:
        return {"path": FREE, "id": "", "kind_ko": "표에 없는 사유", "how_ko": "무료 모델에 한 번 묻고, 안 되면 사람 확인 카드", "where": ""}
    return {k: e[k] for k in ("path", "id", "kind_ko", "how_ko", "where")}


def table() -> List[Dict[str, str]]:
    """보고·화면용 표(정규식은 빼고)."""
    return [{k: e[k] for k in ("id", "market", "kind_ko", "path", "how_ko", "where", "seen")} for e in ENTRIES]
