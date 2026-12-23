"""src/seller_console/i18n.py — 셀러 콘솔 경량 i18n (v15, 한국어 기본 + 영어 1급).

원칙(오너): 국내(ko) 우선, 영어(en)도 1급으로 동작. 모든 UI 문자열을 점진적으로 외부화한다.
- 언어 선택은 `kgp_lang` 쿠키(ko|en) — 기존 /i18n/set 라우트가 설정(단일 소스).
- `t(key, lang)` 로 문구를 가져온다. 키 없으면 키 자체를 반환(누락이 화면에 드러나 정직).
- 새 문자열은 STRINGS에 ko/en 쌍으로 추가 → 템플릿에서 {{ t('key') }} 로 사용.
"""
from __future__ import annotations

SUPPORTED = ("ko", "en")
DEFAULT_LANG = "ko"

# 핵심 UI 문자열(점진 확장). ko=국내 기본, en=영어 1급.
STRINGS: dict[str, dict[str, str]] = {
    # 공통/내비
    "nav.home": {"ko": "홈(대시보드)", "en": "Home (Dashboard)"},
    "nav.collect": {"ko": "상품 수집", "en": "Collect products"},
    "nav.history": {"ko": "수집 이력", "en": "Collection history"},
    "nav.orders": {"ko": "주문 관리", "en": "Orders"},
    "nav.markets": {"ko": "마켓 연동", "en": "Connect markets"},
    "nav.help": {"ko": "도움말·가이드", "en": "Help & guides"},
    "nav.advanced": {"ko": "고급 기능 더보기", "en": "More (advanced)"},
    # 공통 액션
    "action.save": {"ko": "저장", "en": "Save"},
    "action.cancel": {"ko": "취소", "en": "Cancel"},
    "action.confirm": {"ko": "확인", "en": "Confirm"},
    "action.next": {"ko": "다음", "en": "Next"},
    "action.prev": {"ko": "이전", "en": "Back"},
    "action.logout": {"ko": "로그아웃", "en": "Log out"},
    # For Beginners 고정 버튼
    "fb.cta": {"ko": "처음이신가요?", "en": "New here?"},
    "fb.hide": {"ko": "가이드 버튼 숨기기", "en": "Hide guide button"},
    # 언어 토글
    "lang.korean": {"ko": "한국어", "en": "한국어"},
    "lang.english": {"ko": "English", "en": "English"},
    "lang.label": {"ko": "언어", "en": "Language"},
    # 문서 제목·푸터(영어 모드에서 한글로 남던 자리)
    "title.console": {"ko": "셀러 콘솔", "en": "Seller console"},
    "title.landing": {"ko": "해외 상품 수집부터 멀티마켓 등록까지", "en": "From overseas sourcing to multi-market listing"},
    # 메뉴 줄이 따로 없는 화면의 영어 문서 제목(`_base.html`이 읽는다) — 키 = "title.page:" + 주소.
    #   메뉴 이름을 빌려 쓰면 「가격 변동 이력」이 "Price rules"가 된다. 여기 없는 화면은 제 한국어 제목 그대로.
    "title.page:/seller/collect": {"ko": "상품 수집", "en": "Collect products"},
    "title.page:/seller/collect/image-audit": {"ko": "이미지 수집 점검", "en": "Image collection check"},
    "title.page:/seller/collect/translate-audit": {"ko": "번역 정리 점검", "en": "Translation check"},
    "title.page:/seller/collect/receiver": {"ko": "수집 중…", "en": "Collecting…"},
    "title.page:/seller/discovery/keywords": {"ko": "찾을 키워드", "en": "Keywords to search"},
    "title.page:/seller/guide/business": {"ko": "사업자 등록 가이드", "en": "Business registration guide"},
    "title.page:/seller/guide/sources": {"ko": "기본 지원 소싱처", "en": "Supported sources"},
    "title.page:/seller/guide/iphone": {"ko": "아이폰으로 상품 담기", "en": "Collect with iPhone"},
    "title.page:/seller/guide/iphone/use": {"ko": "상품 담는 법", "en": "How to collect products"},
    "title.page:/seller/guide/iphone/photos": {"ko": "폰에서 사진·옵션 넣기", "en": "Add photos and options on your phone"},
    "title.page:/seller/markets/guide": {"ko": "API 키 발급 가이드", "en": "API key guide"},
    "title.page:/seller/pricing": {"ko": "마진 계산기", "en": "Margin calculator"},
    "title.page:/seller/pricing/history": {"ko": "가격 변동 이력", "en": "Price change history"},
    "title.page:/seller/settings/naver-notice": {"ko": "네이버 상품정보제공고시", "en": "Naver product information notice"},
    "title.page:/seller/settings/ship-route": {"ko": "발주 경로 기본값", "en": "Default order route"},
    "title.page:/seller/cs/faq": {"ko": "CS FAQ", "en": "CS FAQ"},
    "title.page:/seller/cs/sla": {"ko": "CS SLA", "en": "CS SLA"},
    "title.page:/seller/cs/stats": {"ko": "CS 통계", "en": "CS stats"},
    "title.page:/seller/cs/quality": {"ko": "CS 품질", "en": "CS quality"},
    "title.page:/seller/cs/mobile": {"ko": "CS Mobile", "en": "CS Mobile"},
    "title.page:/seller/me/notifications": {"ko": "알림 설정", "en": "Notification settings"},
    "title.page:/seller/me/tokens": {"ko": "연결 키 관리", "en": "API tokens"},
    "title.page:/seller/messaging": {"ko": "고객 메시징 허브", "en": "Customer messaging hub"},
    # 공개 페이지(/pricing·/terms·/privacy·/contact) 윗줄 메뉴 — 영어 모드에서 한글로 남던 자리
    "pub.nav.plans": {"ko": "플랜", "en": "Plans"},
    "pub.nav.terms": {"ko": "약관", "en": "Terms"},
    "pub.nav.privacy": {"ko": "개인정보", "en": "Privacy"},
    "pub.nav.contact": {"ko": "문의", "en": "Contact"},
    "pub.nav.login": {"ko": "로그인", "en": "Log in"},
    "foot.privacy": {"ko": "개인정보처리방침", "en": "Privacy Policy"},
    "foot.terms": {"ko": "이용약관", "en": "Terms"},
    # 수집 페이지
    "collect.title": {"ko": "상품 수집 → 등록", "en": "Collect → List products"},
    "collect.what_is": {
        "ko": "상품 수집이란?",
        "en": "What is product collection?",
    },
    # 주문 페이지
    "orders.market": {"ko": "마켓", "en": "Market"},
    "orders.status": {"ko": "상태", "en": "Status"},
    "orders.start_date": {"ko": "시작일", "en": "Start date"},
    "orders.end_date": {"ko": "종료일", "en": "End date"},
    "orders.search": {"ko": "검색", "en": "Search"},
    "orders.sync_now": {"ko": "주문 즉시 동기화", "en": "Sync orders now"},
    "orders.bulk_tracking": {"ko": "일괄 운송장 등록", "en": "Bulk add tracking"},
    "orders.bulk_ship": {"ko": "배송중 처리", "en": "Mark as shipping"},
    "orders.bulk_status": {"ko": "일괄 상태 변경", "en": "Bulk status change"},
    "orders.export_csv": {"ko": "CSV 내보내기", "en": "Export CSV"},
    # 마켓 페이지
    "markets.title": {"ko": "마켓 상품 현황", "en": "Market product status"},
    "markets.sync_all": {"ko": "전체 동기화", "en": "Sync all"},
    "markets.refresh": {"ko": "새로고침", "en": "Refresh"},
    "markets.guide": {"ko": "발급 가이드", "en": "Issuance guide"},
    "markets.connect": {"ko": "마켓 연결(키 입력)", "en": "Connect market (enter keys)"},
    "markets.check_connection": {"ko": "연결 확인", "en": "Check connection"},
}


def normalize_lang(lang: str | None) -> str:
    lang = (lang or "").strip().lower()
    return lang if lang in SUPPORTED else DEFAULT_LANG


def query_lang(req) -> str:
    """주소의 `?lang=en|ko` — 명시 선택일 때만 값, 아니면 빈 문자열."""
    try:
        q = str(req.args.get("lang") or "").strip().lower()
    except Exception:
        return ""
    return q if q in SUPPORTED else ""


def request_lang(req) -> str:
    """이 요청의 화면 언어 — `?lang=`이 먼저, 없으면 `kgp_lang` 쿠키, 기본 한국어.

    랜딩·콘솔·목록 화면이 전부 이 함수 하나로 고른다(쿠키만 보던 자리가 `?lang=en`을 못 들었다).
    """
    q = query_lang(req)
    if q:
        return q
    try:
        return normalize_lang(req.cookies.get("kgp_lang"))
    except Exception:
        return DEFAULT_LANG


def t(key: str, lang: str | None = None) -> str:
    """키에 해당하는 현지화 문구.

    **폴백 규칙(오너 v87-S4 확정): 미번역은 한국어로 떨어진다.** en 문구가 없으면 ko를 쓴다 —
    화면 절반이 키나 빈칸으로 남는 것보다 한국어가 섞이는 편이 낫다(혼재 화면이 red인 계약).

    키 자체가 없으면 키 문자열이 그대로 나가는데, 그건 사용자에게 개발 표기를 노출하는 것이라
    **템플릿이 쓰는 키는 전부 STRINGS에 있어야 한다**(test_v87_s4_language가 기계 판정).
    """
    lng = normalize_lang(lang)
    entry = STRINGS.get(key)
    if not entry:
        return key
    return entry.get(lng) or entry.get(DEFAULT_LANG) or key
