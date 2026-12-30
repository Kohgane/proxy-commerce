"""src/seller_console/changelog.py — v81 STEP7: 변경 가시성(체인지로그 + 콘솔 배너 단일 소스).

배치 버전별 3줄 요약을 **자동 누적**한다(새 배치는 리스트 맨 앞에 dict 하나 추가). 콘솔 상단 배너와
`/seller/changelog` 페이지가 이 단일 소스를 읽는다. 사용자 언어로(시스템 용어·개발 표기 금지, 정직).

각 항목: {version, date, title, lines:[≤3]}. 최신이 맨 앞.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Dict, List

KST = timezone(timedelta(hours=9))

# 최신이 맨 앞(prepend). 3줄 요약 = 사용자 눈높이(무엇이 좋아졌나).
CHANGELOG: List[Dict] = [
    # `version`은 배너를 한 번만 띄우는 표식이다 — 화면에는 날짜만 보인다(내부 번호는 판매자에게 뜻이 없다).
    # `banner: False` = 나중에 채워 적은 지난 소식. 목록에는 나오고, 화면 위 「이번 업데이트」 띠는 띄우지 않는다.
    {
        "version": "2026-12-24",
        "date": "2026-12-24",
        "banner": False,
        "title": "영어 화면",
        "lines": [
            "오른쪽 위 계정 단추(폰은 더보기)를 열어 EN을 누르면 영어 화면을 쓸 수 있어요.",
            "메뉴 · 홈 · 마켓 현황 · 마켓 연결 · 정산 · 로그인 · 가입 화면이 영어로 나와요.",
            "아직 옮기지 못한 화면은 한국어 그대로 보여요. 차례로 옮기고 있어요.",
        ],
    },
    {
        "version": "2026-11-26",
        "date": "2026-11-26",
        "banner": False,
        "title": "계정 삭제 요청",
        "lines": [
            "계정 삭제를 화면에서 바로 요청할 수 있어요.",
            "요청하면 7일 안에 지워요. 그 전에 다시 로그인하면 요청을 거둘 수 있어요.",
        ],
    },
    {
        "version": "2026-09-28",
        "date": "2026-09-28",
        "banner": False,
        "title": "아이폰으로 상품 담기",
        "lines": [
            "아이폰에서 타오바오 상품을 단축어 한 번으로 담을 수 있어요. 처음 한 번만 설치하면 돼요.",
            "텔레그램으로 상품 공유 글을 보내도 똑같이 담겨요.",
            "PC 없이 폰에서 사진과 옵션을 직접 넣어 등록할 수 있어요.",
        ],
    },
    {
        "version": "v81",
        "date": "2026-07-22",
        "title": "수집 정직화·소싱처 판정 통일",
        "lines": [
            "간이 수집(제목·이미지만)일 때 ‘간이’로 정직하게 표시하고, ‘다시 수집’으로 상세·가격을 채울 수 있어요.",
            "라쿠텐·아마존 각국 사이트에서 수집 버튼 판정이 팝업과 항상 일치하고, 톱페이지의 추천·최근 본 상품은 수집하지 않아요.",
            "상품명 끝에 붙던 판매처 이름(예: | YOSHIDA & Co.)을 저장 전에 자동으로 정리해요.",
        ],
    },
    {
        "version": "v80",
        "date": "2026-07-21",
        "title": "선택 버튼·알리 목록 안정화",
        "lines": [
            "목록에서 상품을 고르는 체크 버튼이 사이트 배경과 겹쳐도 또렷하게 보여요.",
            "알리익스프레스 카드에 마우스를 올려 이미지가 넘어가도 수집 버튼이 사라지지 않아요.",
            "라쿠텐 상세에서 다른 상품 이미지가 섞이던 문제를 바로잡았어요.",
        ],
    },
    {
        "version": "v79",
        "date": "2026-07-20",
        "title": "옵션·이미지 정제",
        "lines": [
            "옵션 값에 화살표·원산지·브랜드 같은 군더더기가 섞이지 않아요.",
            "대표 이미지에 배너·다른 상품 사진이 끼어드는 걸 걸러내요.",
            "아마존 리뷰의 작성자와 본문을 정확히 구분해 담아요.",
        ],
    },
    {
        "version": "v78",
        "date": "2026-07-19",
        "title": "상세설명·리뷰 품질",
        "lines": [
            "상세설명이 광고 문구 대신 실제 상품 설명으로 채워져요.",
            "리뷰 수·평점이 실제 값으로 반영돼요.",
            "여러 소싱처에서 같은 수준으로 정보를 가져와요.",
        ],
    },
    {
        "version": "v77",
        "date": "2026-07-18",
        "title": "수집 버튼 단일화",
        "lines": [
            "사이트가 화면을 바꿔도 수집 버튼이 깜빡이거나 사라지지 않아요.",
            "목록·상세 어디서나 같은 방식으로 버튼이 떠요.",
            "버튼 위치·모양을 하나의 규칙으로 통일했어요.",
        ],
    },
]


def get_changelog() -> List[Dict]:
    """전체 체인지로그(최신순)."""
    return CHANGELOG


def latest() -> Dict:
    """가장 최신 배치 항목(배너용). 비어 있으면 빈 dict."""
    return CHANGELOG[0] if CHANGELOG else {}


def banner_summary(today: date | None = None) -> Dict:
    """게시일을 포함한 한국 날짜 14일 동안만 제목 전체를 보여 준다."""
    top = latest()
    if top.get("banner") is False:
        return {}
    try:
        published = date.fromisoformat(top.get("date", ""))
    except (ValueError, TypeError):
        return {}
    age = ((today or datetime.now(KST).date()) - published).days
    if not 0 <= age < 14:
        return {}
    return {"version": top.get("version", ""), "title": top.get("title", "")}
