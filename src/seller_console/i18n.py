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
    "nav.home": {"ko": "홈", "en": "Home"},
    "nav.collect": {"ko": "상품 수집", "en": "Collect products"},
    "nav.history": {"ko": "수집 이력", "en": "Collection history"},
    "nav.orders": {"ko": "주문 관리", "en": "Orders"},
    "nav.markets": {"ko": "마켓 연결", "en": "Connect markets"},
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
    "title.page:/seller/markets/guide": {"ko": "마켓 연결 가이드", "en": "Market connection guide"},
    "title.page:/seller/pricing": {"ko": "마진 계산기", "en": "Margin calculator"},
    "title.page:/seller/pricing/history": {"ko": "가격 변동 이력", "en": "Price change history"},
    "title.page:/seller/settings/naver-notice": {"ko": "네이버 상품정보제공고시", "en": "Naver product information notice"},
    "title.page:/seller/settings/ship-route": {"ko": "발주 경로 기본값", "en": "Default order route"},
    "title.page:/seller/cs/faq": {"ko": "자주 묻는 질문", "en": "Frequently asked questions"},
    "title.page:/seller/cs/sla": {"ko": "답변 기한", "en": "Reply deadlines"},
    "title.page:/seller/cs/stats": {"ko": "문의 통계", "en": "Inquiry stats"},
    "title.page:/seller/cs/quality": {"ko": "답변 품질", "en": "Reply quality"},
    "title.page:/seller/cs/mobile": {"ko": "고객 문의 (휴대폰)", "en": "Customer inquiries (phone)"},
    "title.page:/seller/me/notifications": {"ko": "알림 설정", "en": "Notification settings"},
    "title.page:/seller/me/tokens": {"ko": "연결 키 관리", "en": "Connection keys"},
    "title.page:/seller/messaging": {"ko": "고객 메시지", "en": "Customer messages"},
    # 공개 페이지(/pricing·/terms·/privacy·/contact) 윗줄 메뉴 — 영어 모드에서 한글로 남던 자리
    "pub.nav.plans": {"ko": "플랜", "en": "Plans"},
    "pub.nav.terms": {"ko": "약관", "en": "Terms"},
    "pub.nav.privacy": {"ko": "개인정보", "en": "Privacy"},
    "pub.nav.contact": {"ko": "문의", "en": "Contact"},
    "pub.nav.login": {"ko": "로그인", "en": "Log in"},
    # 공개 페이지 — 지금 되는 것만 적는다(상품 등록은 셀러 본인 키로, 주문은 쿠팡·스마트스토어만 읽어 오고, 송장 전송은 아직)
    "pub.scope.listing_only": {
        "ko": "지금은 상품 등록과 쿠팡·스마트스토어 주문 가져오기까지 됩니다. 송장 전송은 준비 중이라, 송장은 각 마켓 판매자센터에서 등록해 주세요.",
        "en": "Listing works today, and you can pull in your Coupang and SmartStore orders. Tracking-number upload is coming, so for now you enter tracking numbers in each market's seller center.",
    },
    "pub.market.need_api": {"ko": "마켓 승인 필요", "en": "needs the market's API approval"},
    "pub.market.need_api_note": {
        "ko": "지마켓·옥션과 카카오 톡스토어는 마켓의 승인이 나야 자동 등록을 할 수 있어 아직 지원하지 않습니다.",
        "en": "Gmarket, Auction and Kakao TalkStore need the market's API approval before automatic listing is possible, so they are not supported yet.",
    },
    # 지마켓·옥션 — 승인 전에도 콘솔에서 등록 시트를 열 수 있다(자동 등록이 아니다. 수수료율은 셀러가 확인한다)
    "pub.market.hand_sheet_note": {
        "ko": "지마켓·옥션은 승인 전에도 등록 시트로 입력값을 점검한 뒤 ESM PLUS에서 직접 등록할 수 있습니다. 자동 등록이 아니며, 판매수수료율은 직접 확인해야 합니다.",
        "en": "For Gmarket and Auction, a checked listing sheet is available before approval, and you enter the values yourself in ESM PLUS. This is not automatic listing, and you need to check the selling fee rate yourself.",
    },
    "pub.step.orders_soon": {"ko": "쿠팡·스마트스토어 주문 확인 · 송장은 판매자센터에서", "en": "View Coupang and SmartStore orders · tracking in the seller center"},
    "pub.pricing.beta": {
        "ko": "지금은 무료로 쓸 수 있어요. 유료 플랜(Plus·Pro) 결제는 아직 열지 않았고, 가입하면 Free 한도가 적용됩니다.",
        "en": "The service is free for now. Paid plans (Plus, Pro) are not open for purchase yet, and new accounts get the Free limits.",
    },
    "pub.pricing.app": {
        "ko": "지금은 무료로 쓸 수 있어요. 앱에서는 결제를 받지 않고, 가입하면 아래 한도가 적용돼요.",
        "en": "The service is free for now. The app takes no payments, and new accounts can use the service within the limits below.",
    },
    "pub.pricing.app_paid": {
        "ko": "앱에서는 결제를 받지 않아요. 가입하면 아래 한도 안에서 쓸 수 있어요.",
        "en": "The app takes no payments. New accounts can use the service within the limits below.",
    },
    "pub.pricing.orders_label": {"ko": "주문 가져오기 · 송장 전송", "en": "Order sync · tracking upload"},
    "pub.pricing.orders_value": {"ko": "주문은 쿠팡·스마트스토어만, 송장 전송은 준비 중 (모든 플랜)", "en": "Orders from Coupang and SmartStore only; tracking upload is coming (all plans)"},
    "pub.pricing.lead_paid": {
        "ko": "무료 플랜으로 시작할 수 있어요. 플랜별 요금과 사용 한도를 확인해 주세요.",
        "en": "You can start on the Free plan. Check each plan's price and usage limits.",
    },
    "pub.pricing.col": {"ko": "구분", "en": "Plan"},
    "pub.pricing.price": {"ko": "월 요금", "en": "Monthly price"},
    "pub.pricing.free": {"ko": "무료", "en": "Free"},
    "pub.pricing.collect": {"ko": "월 수집", "en": "Products collected per month"},
    "pub.pricing.translate": {"ko": "번역", "en": "Translations"},
    "pub.pricing.precheck": {"ko": "사전검증", "en": "Pre-checks"},
    "pub.pricing.unlimited": {"ko": "무제한", "en": "Unlimited"},
    "pub.pricing.markets": {"ko": "등록 가능한 마켓", "en": "Markets you can list on"},
    "pub.pricing.note": {
        "ko": "수집과 사전검증은 매월, 번역은 누적 사용량을 기준으로 해요.",
        "en": "Collection and pre-check limits count per month. The translation limit counts total use.",
    },
    "pub.pricing.start": {"ko": "무료로 시작", "en": "Start free"},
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
    "orders.export_csv": {"ko": "주문 목록 내려받기", "en": "Download order list"},
    # 마켓 페이지
    "markets.title": {"ko": "마켓 현황", "en": "Market status"},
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


# ---------------------------------------------------------------------------
# 화면 단위 영어(1단계 a) — 한국어 원문이 곧 키다.
#
# 규칙 세 가지.
#   1. 한국어 모드는 **아무것도 바뀌지 않는다** — 아래 도우미는 받은 한국어를 그대로 돌려준다.
#   2. 화면 본문(`tx`·`txn`·`tr`·`trn`·`won`)은 「영어 모드 + 그 화면이 `i18n_screens`에 en으로 등록 + 사전에 그 문장이 있음」
#      셋이 다 맞을 때만 영어다. 하나라도 빠지면 한국어 — 반쯤 영어인 화면을 내보내지 않는다.
#   3. 껍데기(`sx` — 사이드바·상단 바·폰 탭)는 영어 모드의 콘솔 주소(/seller…)면 영어다. 등록 안 된 화면은 영어 껍데기 안에
#      `<main lang="ko">`와 한 줄 안내로 그려진다(`_base.html`).
#
# 사전 = `locale/en/<이름>.json` — {"한국어 원문": "English"} 또는 {"한국어 원문": {"en"|"one"+"other", "ctx", "critical"}}.
# 같은 한국어를 자리에 따라 다르게 옮길 때는 키를 "원문##자리"로 적고 `tx('원문', _ctx='자리')`로 부른다.
# ---------------------------------------------------------------------------
import json as _json
import os as _os
import re as _re
import time as _time

_LOCALE_DIR = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "locale", "en")
SHELL_CATALOG = "_shell"
#: 오너·운영자만 보는 껍데기 문장(관리자 도구 이름). 서버에서만 읽는다 — 로그인 없이 받는 브라우저 사전에는 싣지 않는다.
OWNER_SHELL_CATALOG = "_shell_owner"
#: 서버에서만 읽는 사전 — 오너 도구 이름, 그리고 서버가 그리는 칸 이름·도움말·오류 문장(브라우저 `kt`가 쓸 일이 없다).
#: 첫 화면(`dashboard` · 관리자 카드 `dashboard_owner`)은 `kt`를 쓰지 않는다 — 스크립트의 문장도 서버가 `tx`로 그려 넣는다.
#: 폰 홈(`mobile_home`) · 처음 안내(`start`)도 같다 — 제 문서 안 스크립트의 문장까지 서버가 `tx`로 그려 넣는다.
#: 오류 화면(`errors`)에는 스크립트 문장이 없다. 로그인(`auth`)은 패스키 스크립트가 `kt`로 쓰므로 여기 넣지 않는다.
#: 메일 문장(`auth_mail`)은 화면에 나가지 않는다 — `mail_tr`만 읽는다.
#: 상품 수집(`manual_collect`)도 같다 — 스크립트의 문장은 서버가 `tx`로 그려 넣고, API 사유는 서버가 내보낼 때 옮긴다.
#: 북마클릿 수집 결과(`collect_quick_result`) · 고가수집기 설치(`extension_install`)도 서버가 `tx`로만 그린다. 북마클릿 받는 화면
#: (`collect_receiver`)은 개수 문장 둘을 스크립트가 `ktn`으로 세므로 여기 넣지 않는다.
SERVER_ONLY_CATALOGS = frozenset({OWNER_SHELL_CATALOG, "markets_connect_server", "dashboard", "dashboard_owner",
                                  "mobile_home", "start", "errors", "auth_mail", "manual_collect",
                                  "collect_quick_result", "extension_install",
                                  # 내 작업공간 · 요금제 · 계정 삭제 · 연결 키 · 알림 설정 — 스크립트의 문장도 서버가 `tx`로 그려 넣는다
                                  # (내 작업공간 사전에는 관리자에게만 보이는 서류 표의 말도 있다).
                                  "my_page", "billing", "account_delete", "personal_tokens", "notifications",
                                  # 고객 메시지 · 고객 문의 — 스크립트의 문장도 서버가 `tx`로 그려 넣는다(이름표는 `labels.say`).
                                  "messaging", "cs",
                                  # 주문 관리의 서버 문장(주문 주소가 돌려주는 사유 · 틀 · 택배사 이름) — 스크립트 문장은 `orders`에 따로 있고 `kt`가 쓴다.
                                  "orders_server"})
#: 메일 문장을 찾는 사전(앞이 먼저) — 메일 전용 문장, 로그인 화면과 같이 쓰는 말(소셜 이름 · 「비밀번호 만들기」), 마켓 이름.
MAIL_CATALOGS = ("auth_mail", "auth", "market_names")
#: 사전이 아닌 파일 — 용어집(사람이 보는 표)과 손으로 가른 영어 블록의 잠금표(`tests/test_i18n_catalog_lint.py`).
NOT_CATALOGS = frozenset({"glossary", "blocks.lock"})
CTX_SEP = "##"
#: 사전 파일이 바뀌었는지(mtime)는 이 간격으로만 다시 본다 — 문장마다 파일 시스템을 부르지 않는다.
_RECHECK_SEC = 5.0
_catalog_cache: dict[str, tuple[float, dict, float]] = {}


def catalog_names() -> list[str]:
    """사전 파일 이름(확장자 뺌) — 용어집(glossary)은 사람이 보는 표라 뺀다."""
    try:
        names = sorted(f[:-5] for f in _os.listdir(_LOCALE_DIR) if f.endswith(".json"))
    except OSError:
        return []
    return [n for n in names if n not in NOT_CATALOGS]


def catalog(name: str) -> dict:
    """사전 한 벌. 파일이 없거나 깨졌으면 빈 사전(= 그 화면은 한국어로 남는다)."""
    hit = _catalog_cache.get(name)
    now = _time.monotonic()
    if hit and now - hit[2] < _RECHECK_SEC:
        return hit[1]
    path = _os.path.join(_LOCALE_DIR, f"{name}.json")
    try:
        mtime = _os.path.getmtime(path)
    except OSError:
        _catalog_cache[name] = (-1.0, {}, now)
        return {}
    if hit and hit[0] == mtime:
        _catalog_cache[name] = (mtime, hit[1], now)
        return hit[1]
    try:
        with open(path, encoding="utf-8") as fh:
            data = _json.load(fh)
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    _catalog_cache[name] = (mtime, data, now)
    return data


def _is_one(n) -> bool:
    """개수가 1인가 — 숫자든 「1」 글자든 같게(브라우저 `ktn`의 `Number(n) === 1`과 같은 규칙)."""
    try:
        return float(n) == 1
    except (TypeError, ValueError):
        return False


def _en_of(entry, n=None):
    """사전 값 → 영어 문장. 없으면 None."""
    if isinstance(entry, str):
        return entry or None
    if isinstance(entry, dict):
        if n is not None and ("one" in entry or "other" in entry):
            form = entry.get("one") if _is_one(n) else entry.get("other")
            return form or entry.get("en") or None
        return entry.get("en") or entry.get("other") or None
    return None


def lookup(ko: str, names, ctx: str | None = None, n=None):
    """사전들에서 영어 문장을 찾는다(앞 사전이 먼저). 없으면 None."""
    for name in names:
        cat = catalog(name)
        if ctx:
            hit = _en_of(cat.get(f"{ko}{CTX_SEP}{ctx}"), n)
            if hit:
                return hit
        hit = _en_of(cat.get(ko), n)
        if hit:
            return hit
    return None


def _req():
    try:
        from flask import has_request_context, request
        return request if has_request_context() else None
    except Exception:
        return None


def lang_is_en() -> bool:
    """이 요청이 영어 모드인가(요청 밖이면 아니다)."""
    req = _req()
    return bool(req is not None and request_lang(req) == "en")


def use_page(name: str) -> None:
    """이 응답은 주소가 없는 화면(오류 화면)을 그린다 — 오류 처리기가 HTML을 그리기 직전에 부른다(`i18n_screens.PAGES`)."""
    # 요청에 적는다(`g` 아님) — `g`는 앱 문맥에 묶여, 문맥이 겹쳐 남은 자리에서는 다음 요청까지 따라와 엉뚱한 화면을 오류 화면으로 본다.
    try:
        from flask import request
        request.environ["kgp.i18n_page"] = name
    except Exception:
        pass


def _page():
    try:
        from flask import request
        return request.environ.get("kgp.i18n_page")
    except Exception:
        return None


def shell_is_en() -> bool:
    """영어 껍데기를 그리는가 — 영어 모드의 콘솔 주소(/seller…), 그리고 콘솔 밖이라도 **영어로 등록한** 화면
    (로그인 · 가입 · 비밀번호 · 오류 — 등록부 `outside`). 그 밖의 공개 화면은 제 규칙대로 둔다."""
    req = _req()
    if req is None or request_lang(req) != "en":
        return False
    from . import i18n_screens
    if i18n_screens.outside(screen_endpoint()):
        return True
    path = req.path or ""
    if not (path == "/seller" or path.startswith("/seller/")):
        # 콘솔 밖 JSON 주소(패스키 `/auth/passkey/…`)라도 **영어로 등록한 콘솔 화면이 제 `apis`에 적고 부른 호출**이면 그 화면을 따른다.
        host = screen_endpoint()
        return bool(host and host != req.endpoint and i18n_screens.status(host) == "en")
    # 제 한국어 문서를 통째로 그리는 화면(주소 값으로 고르는 한국어 칸 포함)은 껍데기도 한국어 그대로
    return i18n_screens.shell(req.endpoint, req.args) != "ko"


def screen_endpoint():
    """본문 언어를 정하는 화면의 엔드포인트 — 화면 요청이면 그 화면, 화면이 부른 JSON 호출이면 **부른 화면**.

    JSON 주소(토스트·오류 문장을 돌려주는 곳)는 제 등록이 없다. 그 주소가 부른 화면(`Referer`)의 등록부 `apis`에
    적혀 있을 때만 그 화면을 따른다(주소 그대로, 또는 번호가 끼는 주소의 경로 틀). 같은 주소를 한국어 화면이 부르면 한국어 그대로다 — 한국어 화면에 영어 토스트가 뜨지 않는다.
    다른 사이트에서 온 호출·`Referer`가 없는 호출도 한국어 그대로."""
    req = _req()
    if req is None:
        return None
    from . import i18n_screens
    page = _page()
    if page:                                                 # 오류 화면 — 주소가 아니라 처리기가 고른다
        return page
    ep = i18n_screens.SAME_SCREEN.get(req.endpoint, req.endpoint)   # 폼 제출 · 메일 링크는 다시 그리는 그 화면을 따른다
    own = ep in i18n_screens.SCREENS
    # 제 등록이 있는 화면은 제 등록을 따른다. 하나만 다르다 — 같은 주소가 `?fmt=json`처럼 **값을 달고 JSON으로도** 불릴 때
    # (등록부 `apis`에 「주소?이름=값」으로 적힌 주소)는 부른 화면을 따른다. 그 값 없이 연 화면은 언제나 제 등록이다.
    if own and (req.path or "") not in i18n_screens.QUERY_APIS:
        return ep
    from urllib.parse import parse_qsl as _qsl
    # 제 등록이 있는 화면 주소가 **그 값을 달고**(`?fmt=json`) 불렸으면 화면이 아니라 JSON 호출이다 — 제 등록을 따르지 않는다.
    # 부른 화면이 등록부에 그 줄을 적었을 때만 그 화면의 언어이고, 그 밖(한국어 화면 · 다른 사이트 · `Referer` 없음)은 한국어 그대로다.
    # (이 주소의 화면이 영어로 등록돼도, 한국어 화면이 받는 JSON 한 줄이 영어로 바뀌지 않는다.)
    if own and any(base == req.path and query and all(req.args.get(k) == v for k, v in _qsl(query))
                   for e in i18n_screens.SCREENS.values() for api in e.get("apis") or ()
                   for base, _sep, query in (api.partition("?"),)):
        ep = None
    try:
        from urllib.parse import urlsplit
        from flask import current_app
        ref = urlsplit(req.headers.get("Referer") or "")
        if not ref.path or (ref.netloc and ref.netloc != req.host):
            return ep
        host_ep, _args = current_app.url_map.bind("").match(ref.path, method="GET")
    except Exception:
        return ep
    host = i18n_screens.SCREENS.get(host_ep)
    if not host:
        return ep
    if host.get("ko_query"):                                 # 부른 주소가 그 화면의 한국어 칸(`?tab=orders`)이면 한국어 그대로
        if i18n_screens.shell(host_ep, dict(_qsl(ref.query))) == "ko":
            return ep
    # 주소에 상품 번호가 끼는 호출(`/seller/collect/<item_id>/discard`)은 등록부에 **경로 틀**(Flask 규칙 글자 그대로)로 적는다.
    rule = getattr(getattr(req, "url_rule", None), "rule", "") or ""
    for api in host.get("apis") or ():
        base, _, query = api.partition("?")
        if base != (req.path or "") and not (rule and base == rule):
            continue
        if own and not query:                                # 제 등록이 있는 화면은 값이 적힌 줄로만 남의 언어를 따른다
            continue
        if all(req.args.get(k) == v for k, v in _qsl(query)):
            return host_ep
    return ep


def screen_is_en() -> bool:
    """이 요청의 화면이 영어로 등록돼 있고 영어 모드인가 — 본문 도우미가 묻는 단 하나의 조건."""
    if not shell_is_en():
        return False
    from . import i18n_screens
    return i18n_screens.status(screen_endpoint()) == "en"


def _screen_catalogs() -> list[str]:
    from . import i18n_screens
    return i18n_screens.catalogs(screen_endpoint()) + [SHELL_CATALOG]


_SLOT = _re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _fill(text: str, vars: dict, escape=None) -> str:
    """`{이름}` 자리에 값을 끼운다 — 넘긴 이름만 바꾸고 그 밖의 중괄호는 글자 그대로 둔다(브라우저 `kt`와 같은 규칙).

    `str.format`을 쓰지 않는다: 문장에 다른 중괄호가 하나만 있어도 양쪽 언어에서 화면이 죽는다."""
    def one(m):
        key = m.group(1)
        if key not in vars:
            return m.group(0)
        val = vars[key]
        return str(escape(val)) if escape else str(val)
    return _SLOT.sub(one, text)


def tr(ko: str, /, _ctx: str | None = None, **vars) -> str:
    """요청 중에 만드는 파이썬 문장(토스트·JSON 메시지) — 등록된 화면의 영어 모드에서만 영어.

    자리(ctx)는 `_ctx=`로 넘긴다 — `ctx`·`ko`·`n`은 문장에 끼우는 값의 이름으로 쓸 수 있다."""
    text = ko
    if screen_is_en():
        text = lookup(ko, _screen_catalogs(), _ctx) or ko
    return _fill(text, vars) if vars else text


def mail_tr(ko: str, /, **vars) -> str:
    """메일로 나가는 문장(제목 · 본문) — 메일을 부른 요청이 영어 모드면 영어, 아니면 받은 글자 그대로.

    메일은 화면이 아니라 화면 등록부를 묻지 않는다(메일을 보내는 주소는 화면을 그리지 않고 돌려보내기만 한다). 영어 화면에서
    「메일로 링크를 보냈어요」라고 하고 한국어 메일을 보내지 않으려는 것이다. 사전에 없는 문장은 한국어 그대로 나간다."""
    text = ko
    if lang_is_en():
        text = lookup(ko, MAIL_CATALOGS) or ko
    return _fill(text, vars) if vars else text


def trn(ko: str, n, /, _ctx: str | None = None, **vars) -> str:
    """개수가 들어가는 문장 — 영어는 one/other, 한국어는 원문 그대로. `{n}`은 자동으로 채운다."""
    text = ko
    if screen_is_en():
        text = lookup(ko, _screen_catalogs(), _ctx, n=n) or ko
    return _fill(text, dict(vars, n=n))


def _markup(text: str, vars: dict):
    from markupsafe import Markup, escape
    # 템플릿에 적혀 있던 글자 그대로(이스케이프 안 함 — 원래도 템플릿 본문이었다). 끼워 넣는 값만 이스케이프된다.
    # 그래서 첫 인자는 **글자 그대로 적은 문장**이어야 한다(변수를 넘기면 그 값이 HTML로 나간다) — 사전 검사가 템플릿을 본다.
    return Markup(_fill(text, vars, escape) if vars else text)


#: 아래층(마켓 호출·저장소·올리기)이 **한국어로 만들어 올려 보내는** 문장의 틀 — 화면에 낼 때(`trmsg`) 옮긴다.
#: 만든 자리는 한국어 그대로 둔다(로그·기록·다른 화면이 같은 값을 읽고, 요청 밖에서도 돈다). 틀의 열쇠는 사전의 열쇠와 같다 —
#: `{이름}` 자리는 무엇이든 받고, 받은 조각도 다시 이 표를 거친다(「쿠팡 인증 실패 — … (서명 키 = …)」처럼 틀 안에 틀이 있다).
#: 위에서부터 맞춰 보므로 **좁은 틀이 먼저**다. 영어 문장은 `locale/en/markets_connect_server.json`
#: (이번 달 수집 한도 세 줄은 폰 홈이 보이는 문장이라 `locale/en/mobile_home.json`, 상품 수집 화면의 사유는 `locale/en/manual_collect.json`).
MESSAGE_FRAMES = (
    "쿠팡 인증 실패 — {detail} (서명 키 = 무접두 COUPANG_ACCESS_KEY · COUPANG_SECRET_KEY)",
    "쿠팡 인증 실패 — {detail} (서명 키 = {a_env} …{a_tail} ({a_len}자) · {s_env} {s_len}자 — 같은 쌍인지 Wing 「API 키」와 대조)",
    "쿠팡 인증 실패 — {detail}",
    "쿠팡 서버 오류 — {detail}",
    "쿠팡 거부 — {detail}",
    "쿠팡 릴레이 실패 — {detail}",
    "쿠팡 요청 실패(최대 {tries}회) — {detail}",
    "쿠팡 키 사용 안 함 — {why}",
    "저장한 값이 다시 읽히지 않습니다({count}칸: {names}) — {why}",
    "저장한 값이 다시 읽히지 않습니다({count}칸: {names})",
    "저장 뒤 확인에 실패했습니다: {cls}",
    "저장소 상태를 확인하지 못했습니다: {cls}",
    "이번 달 수집 한도({limit}개)를 다 썼어요 — 다음 달 1일에 다시 열려요",
    "이번 달 {label} 한도(수집 {limit}개)를 다 썼어요 — Plus로 올리거나 다음 달 1일에 풀려요",
    "이번 달 {label} 한도(수집 {limit}개)를 다 썼어요 — Pro로 올리거나 다음 달 1일에 풀려요",
    "Cloudinary 자격 미설정: {names}",
    "cloudinary 라이브러리 없음: {cls}",
    # 로그인 · 가입 · 비밀번호 화면(`locale/en/auth.json`) — 인증 코드가 한국어로 만든 한 줄을 화면이 낼 때 옮긴다.
    # 같은 값이 두 번 끼는 문장은 자리 이름을 둘로 적는다(`{social}` · `{social2}`).
    "이 이메일은 {social}로 가입돼 있어요 — 위의 「{social2}로 로그인」을 눌러 주세요.",
    "메일을 보내지 못했어요 — 메일 발송 설정이 꺼져 있거나 거절됐어요. 그동안은 위의 「{social}로 로그인」을 써 주세요.",
    "{social}로 가입된 계정이에요 — 비밀번호를 만드는 링크를 메일로 보냈어요(1시간 유효). 만들고 나면 이메일로도 로그인할 수 있어요.",
    "계정 저장소에 연결하지 못했어요 — {why}",
    "계정을 저장하지 못했어요 — {why}",
    "비밀번호를 저장하지 못했어요 — {why} · 메일의 링크를 다시 요청해 주세요.",
    "{provider} 로그인이 설정되지 않았습니다.",
    "로그인 취소 또는 오류: {error}",
    "로그인 확인 실패: {error}",
    "인증 메일을 보내지 못했어요(AUTH-MAIL-FAIL: {error}).",
    "환영합니다, {email}님! ({role})",
    # 상품 수집 화면(`locale/en/manual_collect.json`) — 수집 코어 · 등록 몸통이 한국어로 만든 사유 한 줄. 화면에 낼 때만 옮긴다
    # (같은 값을 폰 알림 · 텔레그램 회신 · 수집 목록이 읽는다). 틀은 이 사전을 읽는 화면에서만 맞는다.
    "{host}를 읽다가 오류가 났어요 — 다시 눌러 주세요. 같은 오류가 반복되면 PC 고가수집기로 담아 주세요.",
    "{who} 상품은 주소만으로는 가져올 수 없어요 — PC 크롬에서 그 상품 페이지를 열고 고가수집기 버튼을 눌러 주세요.",
    "{who}에서 상품 정보를 읽지 못했어요 — 로그인이 필요하거나 자동으로 읽을 수 없게 막아 둔 쇼핑몰이에요. PC 크롬에서 그 상품 페이지를 열고 고가수집기 버튼을 눌러 주세요.",
    "주소만 담았어요 — 상품 주소는 읽었어요({url}). 사진·가격·옵션은 PC 고가수집기나 「다시 가져오기」로 채워요.",
    "받은 것이 링크가 아니라 타오바오 앱 전용 코드입니다(淘口令, 길이 {len}자). 서버에서는 이 코드를 열 수 없어요 — 앱에서 공유할 때 「링크 복사」를 고르시면 링크가 옵니다.",
    "링크처럼 보이는 조각은 있는데 주소를 읽지 못했습니다(길이 {len}자). 주소가 중간에 잘렸거나 줄바꿈이 섞인 경우입니다 — 공유 글을 통째로 다시 붙여넣어 주세요.",
    "받은 내용에 상품 링크가 없어요. 앱에서 「공유 → 링크 복사」로 받은 글을 통째로 보내 주세요.",
    "로그인 필요 — {wall}",
    "판매가를 계산하지 못했어요 — {why}",
    "사진 {count}장이 아직 안 떠 있었어요. 화면을 끝까지 내린 뒤 다시 수집해 주세요.",
    "이 마켓은 옛 등록본이 있어 「새로 등록 → 승인 → 옛 상품 판매중지」(relist) 경로로만 올려요: {markets}",
    "이미 등록된 마켓이 있어요 — 다시 올리면 같은 상품이 하나 더 생겨요: {markets}",
    "위험 항목을 먼저 정해 주세요 — {items}",
    # 위험 검사가 막은 항목 한 줄(`risk_gate.holds`의 `short`) — 「 · 」로 이어 붙어 위 틀의 `{items}`에 낀다. 걸린 낱말 · 오너
    # 규칙표의 분류 이름은 데이터라 한국어로 남을 수 있다(그러면 그 줄은 KO 표가 붙는다).
    "위험({grade}) — {cat}: {found}",
    "등록 보류: {reason}",
    "이미지 검사 대기 {count}장",
    "약 {min}분",
    "약 {sec}초",
    # 등록 직전 가격 관문(`price.send_guard` · `upload_dispatcher._price_gate`)이 만든 사유 — 좁은 틀이 먼저다.
    # 앞머리가 정해진 틀(뒤에 다른 사유가 끼는 줄)이 먼저 — 자리로 시작하는 틀(`{cur} …`)이 앞머리까지 삼키지 않게.
    "원가를 몰라 손해인지 확인할 수 없어요 — {why}",
    "판매수수료를 몰라 손해인지 확인할 수 없어요 — {why}",
    "판매가를 정하지 못해 등록하지 않았습니다 — {why}",
    "전송 전에 보류했습니다 — {why}",
    "{cur} 최신 환율을 확인할 수 없어요.",
    "{cur} 환율이 오래됐거나 확인되지 않았어요. 최신 환율을 확인해 주세요.",
    "{cur} 환율을 확인할 수 없어요.",
    "{cur} 환율을 구하지 못했습니다: {cls}",
    "{cur} 환율이 없습니다(원가 그대로 등록하지 않습니다)",
    "지원하지 않는 통화: {currency}",
    "{label} 값이 올바르지 않아 원가를 확인할 수 없어요.",
    "이 값으로 팔면 1원 미만의 손해라 보내지 않았어요. {floor}원부터 가능해요",
    "이 값으로 팔면 {loss}원 손해라 보내지 않았어요. {floor}원부터 가능해요",
    "이 값으로 팔면 {loss}원 손해라 보내지 않았어요.",
    "남는 비율이 {pct}%로 최소 {least}%보다 낮아요. {floor}원부터 가능해요",
    "남는 비율이 {pct}%로 최소 {least}%보다 낮아요.",
    "마켓 연결 › {lbl}에서 키를 입력하고 ‘연결 확인’을 눌러 주세요.",
    "업로드 중 오류: {why}",
    "쇼피파이 업로드 성공 (ID: {id})",
    "지원하지 않는 마켓: {market}",
    "오류: {why}",
    # 스마트스토어 연결 보류(`upload_dispatcher._ss_shared_why`) · 올리는 코드를 못 불러온 마켓 · 연결 정보가 없는 마켓 — 자리로 시작하는 틀이라
    # 앞머리가 정해진 틀(「전송 전에 보류했습니다 — …」) 뒤에 둔다. 스토어 · 마켓 이름은 사전(`market_names`)에서 옮긴다.
    "{store} — 스마트스토어 연결이 아직 확인되지 않았어요.",
    "{store} — 스마트스토어 키 미설정 — 오너에게 요청",
    "지금은 {label}에 올릴 수 없어요. 문의해 주세요.",
    "{market} 연결 정보가 아직 없어요. 마켓 연결 화면에서 입력해 주세요.",
    # 요금제 화면(`locale/en/billing.json`) — 결제 콜백이 주소에 실어 돌려보낸 한 줄. 토스가 준 사유 원문은 한국어로 남을 수 있다(KO 표).
    "{plan} 요금제 결제가 완료되었습니다.",
    "현재 {plan} 요금제가 적용 중이에요.",
    "{message} (사유: {code})",
    # 고객 문의 화면(`locale/en/cs.json`) — 마켓 문의 자동 수집 한 줄(`cs_bot.scheduler.market_poll_status`). 화면이 낼 때 옮긴다.
    # 자리로 시작하는 틀이라 맨 뒤에 둔다(이 사전을 읽는 화면에서만 맞는다).
    "마지막 자동 수집 {stamp} KST",
    "{name} 조회 완료",
    "{name} 연결 확인",
    "{name} 조회 오류",
    "{name} 결과 미확인",
    # 주문 관리(`locale/en/orders_server.json`) — 상태 변경 · 동기화 · 운송장 · 여러 건 미리보기 · 마지막 동기화 한 줄.
    "‘취소’에서 ‘{target}’ 상태로 바로 변경할 수 없습니다.",
    "‘{current}’에서 ‘취소’ 상태로 바로 변경할 수 없습니다.",
    "‘{current}’에서 ‘{target}’ 상태로 바로 변경할 수 없습니다.",
    "방금 동기화를 요청했어요. {wait}초 뒤에 다시 시도하세요.",
    "알 수 없는 마켓: {market}",
    "주문 {count}건의 번호·원화 금액·저장 상태를 확인하세요.",
    "{saved}건 저장, 기존 발송 유지 {kept}건, 분리배송·번호 충돌 등 {skipped}건 보류. 마켓에서 확인하세요.",
    "{saved}건 저장, 분리배송·번호 충돌 등 {skipped}건 보류. 마켓에서 확인하세요.",
    "{market}는 운송장 연동이 없습니다. 판매자센터에서 등록하세요.",
    "마켓 호출 중 오류: {kind}",
    "쿠팡 코드표의 코드가 필요합니다 — 「{val}」은(는) 택배사 **이름**으로 보입니다. 쿠팡 Wing의 택배사 코드(영문/숫자)를 넣어 주세요.",
    "쿠팡 코드표에 없는 코드입니다 — 「{val}」",
    "{name}({code})는 합병/폐업 — 쿠팡 미지원입니다 — 다른 택배사를 골라 주세요",
    "{name}({code})는 합병/폐업 — 쿠팡 미지원입니다",
    "쿠팡 규격에 맞지 않습니다 — {name}({code}) {spec} · 예: {example}",
    "쿠팡 규격에 맞지 않습니다 — {name}({code}) {spec}",
    "{name}({code})는 숫자만 받습니다",
    "쿠팡 규격: {spec} — 넣은 값은 {len}자리입니다 · 예: {example}",
    "쿠팡 규격: {spec} — 넣은 값은 {len}자리입니다",
    "형식 {pattern}",
    "{min}~{max}자리",
    "{digits}자리",
    "마켓 재조회 중입니다. {when} KST 이후 목록을 새로고침하세요.",
    "송장 처리 중 · 다시 보내지 말고 마켓에서 등록 여부를 확인하세요. {when} KST 이후 목록을 새로고침하세요.",
    "송장 확인 필요 · 판매자센터에서 송장번호를 대조한 뒤 동기화하세요. {when} KST 이후 목록을 새로고침하세요.",
    "마켓 등록 완료 · 다시 보내지 말고 주문을 동기화하세요. {when} KST 이후 목록을 새로고침하세요.",
    "쇼피파이 등록 완료 · 재전송하지 마세요. {when} KST 이후 목록을 새로고침하세요.",
    "쇼피파이 송장 확인 필요 · 재전송하지 마세요. {when} KST 이후 목록을 새로고침하세요.",
    "{index}행의 주문 정보를 확인하세요.",
    "{index}행 주문을 찾을 수 없어요. 다시 동기화하세요.",
    "{oid} 주문번호가 중복됐어요. 마켓별로 나눠 선택하세요.",
    "{oid} 주문은 마켓 판매자센터에서 송장을 등록하세요.",
    "{oid} 주문은 미발송 상태가 아니에요. 주문 상태를 확인하세요.",
    "{oid} 주문은 쿠팡에서 상품 준비 중으로 변경한 뒤 동기화하세요.",
    "{oid} 택배사와 운송장 번호를 확인하세요. 엑셀의 번호 열은 텍스트로 복사하세요.",
    "{oid} 가게를 확인하지 못했어요. 다시 동기화하세요.",
    "{oid} 운송장이 중복됐어요. 묶음배송은 마켓에서 확인하세요.",
    "송장을 보내지 않았습니다. {reason}",
    "{min}분 전 · {rest}",
    "{min}분 전",
)
#: 틀에 끼는 값이 **코드 이름**일 때 영어 문장에 넣는 표기(자리 이름 → 값 → 표기). 한국어 문장은 만든 그대로다.
SLOT_NAMES = {"provider": {"google": "Google", "kakao": "Kakao", "naver": "Naver", "apple": "Apple"}}
#: 옮기지 못한 한국어가 남은 문장 앞에 붙이는 표 — 영어 화면에서 「이 줄은 한국어 원문」임을 숨기지 않는다.
#: 브라우저(`partials/_i18n_kt.html`)가 이 표를 보고 작은 KO 표와 `lang="ko"`로 감싼다.
KO_MARK = "KO · "
#: 세척기(`src/utils/redact.scrub_infra`)가 주소·값을 가리고 남기는 표 — 문장 어디에든 낀다. 사전(`_shell.json`)에서 옮긴다.
#: 「<주소 생략>」은 로그인 화면의 저장소 오류 한 줄(`auth.views._why`)이 접속 주소를 가리고 남기는 표(사전 `auth.json`).
SCRUB_MARKS = ("[주소]", "[아이피]", "[호스트]", "[포트]", "[값]", "<주소 생략>")
_frame_res: dict = {}
_message_misses: dict = {}
_MISS_KEEP = 200


def _frame_re(frame: str):
    hit = _frame_res.get(frame)
    if hit is None:
        parts, last = [], 0
        for m in _SLOT.finditer(frame):
            parts.append(_re.escape(frame[last:m.start()]))
            parts.append(f"(?P<{m.group(1)}>.+?)")
            last = m.end()
        parts.append(_re.escape(frame[last:]))
        hit = _frame_res[frame] = _re.compile("".join(parts), _re.S)
    return hit


def _msg_en(text: str, names, depth: int = 0) -> str:
    """한 문장을 통째로 → 틀로 → 못 찾으면 받은 그대로."""
    hit = lookup(text, names)
    if hit:
        return hit
    if depth >= 3 or not _HANGUL.search(text):
        return text
    for frame in MESSAGE_FRAMES:
        m = _frame_re(frame).fullmatch(text)
        if not m:
            continue
        en = lookup(frame, names)
        if not en:
            continue
        return _fill(en, {k: SLOT_NAMES.get(k, {}).get(v) or _slot_en(v, names, depth + 1) for k, v in m.groupdict().items()})
    return text


_NAME_GAP = _re.compile(r"( — | · |, | |\(|\))")
_LIST_GAP = " · "


def _slot_en(value: str, names, depth: int) -> str:
    """틀에 낀 조각 — 문장이면 문장으로(`_msg_en`), 아니면 **이름을 늘어놓은 값**(「쿠팡 12345 · 스마트스토어 — 셰고가」)으로 읽는다.

    늘어놓은 값은 조각이 전부 사전에 있을 때만 옮긴다. 하나라도 모르면 받은 그대로 둔다 — 반쯤 옮긴 줄을 만들지 않는다."""
    if _LIST_GAP in value:                        # 「 · 」로 이은 여러 줄(위험 항목 이름들) — 줄마다 옮긴다.
        lines = [_msg_en(p, names, depth) for p in value.split(_LIST_GAP)]
        if any(a != b for a, b in zip(lines, value.split(_LIST_GAP))):   # 못 옮긴 줄(데이터가 낀 줄)은 그 줄만 남는다
            return _LIST_GAP.join(lines)
    out = _msg_en(value, names, depth)
    if not _HANGUL.search(out):
        return out
    parts = [p if _NAME_GAP.fullmatch(p) or not _HANGUL.search(p) else lookup(p, names) for p in _NAME_GAP.split(value)]
    if not all(p is not None for p in parts):
        return out
    return "".join(parts).replace("(", " (").replace("  (", " (").strip()     # 「테무(temu.com)」 → 「Temu (temu.com)」


def message_misses() -> dict:
    """영어 화면에 한국어로 나간 아래층 문장 — `{(화면, 문장 앞 80자): 횟수}`. 다음에 사전·틀에 더할 것을 여기서 본다."""
    return dict(_message_misses)


def trmsg(text):
    """아래층이 올려 보낸 문장을 **화면에 낼 때** 옮긴다 — 등록된 화면의 영어 모드에서만. 그 밖엔 받은 값 그대로.

    사전에 통째로 있으면 그 말, 없으면 틀(`MESSAGE_FRAMES`)로 푼다. 그래도 한글이 남으면(마켓이 준 한국어 원문 · 아직 틀이
    없는 문장) 지어내지 않는다 — 한국어 그대로 두고 앞에 `KO_MARK`를 붙이고, 놓친 문장으로 센다."""
    if not text or not isinstance(text, str) or not screen_is_en():
        return text
    names = _screen_catalogs()
    out = _msg_en(text, names)
    for mark in SCRUB_MARKS:
        if mark in out:
            out = out.replace(mark, lookup(mark, names, "scrubbed value") or mark)
    if not _HANGUL.search(out):
        return out
    key = (str(screen_endpoint() or ""), text[:80])
    if key in _message_misses or len(_message_misses) < _MISS_KEEP:
        _message_misses[key] = _message_misses.get(key, 0) + 1
    try:
        import logging
        logging.getLogger(__name__).info("[i18n] 영어 화면에 한국어로 나간 문장(%s): %s", key[0], text[:200])
    except Exception:
        pass
    return out if out.startswith(KO_MARK) else KO_MARK + out


_LABEL_GAP = _re.compile(r"( — | · | )")
_LABEL_WON = _re.compile(r"-?\d[\d,]*원")


def trl(text):
    """데이터에서 온 **정해진 이름**(마켓·계정·상태 낱말, 금액 글자)을 화면에 낼 때 — 등록된 화면의 영어 모드에서만 옮긴다.

    통째로 사전에 있으면 그 말, 없으면 「 — 」「 · 」빈칸으로 가른 조각마다 찾는다(「쿠팡 고가네」→「Coupang Gogane」,
    「12,000원」→「₩12,000」). 모르는 조각은 한국어 그대로 둔다(가드가 잡는다). 한국어 모드·미등록 화면은 받은 값 그대로 —
    그래서 `{{ trl(x) }}`는 `{{ x }}`와 바이트가 같다. 상품 제목 같은 **사용자 데이터에는 쓰지 않는다**."""
    if not text or not isinstance(text, str) or not screen_is_en():
        return text
    names = _screen_catalogs()
    hit = lookup(text, names)
    if hit:
        return hit

    def one(part):
        if _LABEL_GAP.fullmatch(part):
            return part
        if _LABEL_WON.fullmatch(part):
            return won(part)
        return lookup(part, names) or part
    return "".join(one(p) for p in _LABEL_GAP.split(text))


_HANGUL = _re.compile(r"[\u3131-\u318E\uAC00-\uD7A3]")


def ko_lang(value):
    """사람이 넣은 값(주소·담당자 이름)을 담는 태그에 붙이는 ` lang="ko"` — 등록된 화면의 영어 모드에서, 그 값에 한글이 있을 때만.

    한국어 모드·미등록 화면·한글 없는 값은 빈 글자다 — 그래서 `<div{{ ko_lang(x) }}>`는 `<div>`와 바이트가 같다.
    붙은 자리는 가드가 섬으로 센다(등록부 `islands` 예산 안에서만). 번역할 문장에는 쓰지 않는다."""
    if not value or not isinstance(value, str) or not _HANGUL.search(value) or not screen_is_en():
        return ""
    from markupsafe import Markup
    return Markup(' lang="ko"')


def ko_data(value):
    """**사용자 데이터**(상품 제목)를 담는 태그에 붙이는 ` lang="ko" data-i18n-data` — 등록된 화면의 영어 모드에서, 값에 한글이 있을 때만.

    영어 문서 안의 한국어 제목을 화면 낭독기가 한국어로 읽게 한다. `ko_lang`과 달리 번역 안 된 문장의 섬이 아니다 — 가드는
    이 표식이 붙은 자리를 섬으로 세지 않고, 그 대신 **안의 글자를 그대로 잰다**(심어 둔 데이터가 아닌 한글이 있으면 걸린다).
    그래서 우리가 쓴 문장을 이 표식으로 숨길 수 없다. 한국어 모드·미등록 화면·한글 없는 값은 빈 글자다(바이트가 안 바뀐다)."""
    if not value or not isinstance(value, str) or not _HANGUL.search(value) or not screen_is_en():
        return ""
    from markupsafe import Markup
    return Markup(' lang="ko" data-i18n-data')


def tx(ko: str, /, _ctx: str | None = None, **vars):
    """템플릿 본문 문장. 한국어 모드·미등록 화면·사전에 없는 문장 = 받은 한국어 그대로."""
    text = ko
    if screen_is_en():
        text = lookup(ko, _screen_catalogs(), _ctx) or ko
    return _markup(text, vars)


def txn(ko: str, n, /, _ctx: str | None = None, **vars):
    """템플릿 본문의 개수 문장."""
    text = ko
    if screen_is_en():
        text = lookup(ko, _screen_catalogs(), _ctx, n=n) or ko
    return _markup(text, dict(vars, n=n))


def sx(ko: str, /, _ctx: str | None = None, **vars):
    """껍데기(사이드바·상단 바·폰 탭) 문장 — 영어 모드면 화면 등록과 무관하게 영어."""
    text = ko
    if shell_is_en():
        text = lookup(ko, [SHELL_CATALOG, OWNER_SHELL_CATALOG], _ctx) or ko
    return _markup(text, vars)


def _amount(value):
    """금액으로 읽히면 정수, 아니면 None — 「12,000」「12,000원」처럼 쉼표·단위가 붙은 글자도 읽는다."""
    try:
        return int(round(float(value)))
    except (TypeError, ValueError, OverflowError):
        pass
    if isinstance(value, str):
        try:
            return int(round(float(value.replace(",", "").replace("원", "").replace("₩", "").strip())))
        except (ValueError, OverflowError):
            return None
    return None


def won(amount) -> str:
    """금액. 한국어 = 예전 그대로 「12,000원」, 등록된 화면의 영어 = 「₩12,000」. 못 읽는 값은 지어내지 않고 그대로."""
    n = _amount(amount)
    if n is None:
        return "" if amount is None else str(amount)
    if not screen_is_en():
        return f"{n:,}원"
    return f"-₩{-n:,}" if n < 0 else f"₩{n:,}"


class _Flag:
    """템플릿 전역 깃발 — `{% if EN %}`가 **그 요청의** 언어를 그때 묻는다(값을 미리 넣어 두면 매크로에 안 닿는다)."""

    __slots__ = ("_fn",)

    def __init__(self, fn):
        self._fn = fn

    def __bool__(self) -> bool:
        try:
            return bool(self._fn())
        except Exception:
            return False


def notice_text() -> str:
    """영어 모드인데 본문이 한국어인 화면에 띄우는 한 줄. 영어 화면·한국어 모드면 빈 문자열."""
    req = _req()
    if not shell_is_en():
        return ""
    from . import i18n_screens
    if i18n_screens.status(screen_endpoint()) == "en":
        return ""
    return i18n_screens.NOTICES.get(i18n_screens.kind(req.endpoint), i18n_screens.NOTICES[""])


def tag_nav(tree: list, resolve) -> list:
    """영어 모드 메뉴 — 가는 화면이 아직 한국어면 그 줄에 `ko=True`(템플릿이 작은 KO 표를 붙인다).

    resolve(path) → 엔드포인트 이름 또는 None. 한국어 모드에서는 부르지 않는다."""
    from urllib.parse import urlsplit
    from . import i18n_screens
    for group in tree:
        for item in group.get("items", ()):
            try:
                endpoint = resolve(urlsplit(item["href"]).path)
            except Exception:
                endpoint = None
            # 넘겨 보내기만 하는 옛 주소(메뉴의 /seller/cs/messaging)는 도착하는 화면의 언어를 따른다
            item["ko"] = i18n_screens.status(i18n_screens.SAME_SCREEN.get(endpoint, endpoint)) != "en"
    return tree


def js_dictionary() -> dict:
    """브라우저 사전(`/seller/i18n/en.js`) — 사전을 합친 {한국어: 영어 | {one, other}}. 자리(ctx) 키도 그대로 싣는다.

    로그인 없이 받는 파일이라 서버 전용 사전(오너 도구 이름)은 뺀다."""
    out: dict = {}
    for name in [SHELL_CATALOG] + [n for n in catalog_names() if n != SHELL_CATALOG and n not in SERVER_ONLY_CATALOGS]:
        for ko, entry in catalog(name).items():
            if ko in out:
                continue
            if isinstance(entry, dict) and ("one" in entry or "other" in entry):
                out[ko] = {"one": entry.get("one") or entry.get("other"), "other": entry.get("other") or entry.get("one")}
            else:
                en = _en_of(entry)
                if en:
                    out[ko] = en
    return out


_SAY_KEYS = ("error", "message", "last_sync")


def _say_text(text: str) -> str:
    """한 줄을 옮긴다. 「주문번호 · 사유」처럼 앞에 번호가 붙은 줄은 번호를 두고 뒤의 사유만 옮긴다(사유 안의 가운뎃점은 그대로)."""
    head, gap, rest = text.partition(_LIST_GAP)
    if gap and rest and not _HANGUL.search(head):
        out = _msg_en(rest, _screen_catalogs())
        if not _HANGUL.search(out):
            return head + gap + out
    return trmsg(text)


def _say_row(row) -> bool:
    changed = False
    if isinstance(row, dict):
        for key in _SAY_KEYS:
            val = row.get(key)
            if isinstance(val, str) and val and _HANGUL.search(val):
                row[key] = _say_text(val)
                changed = changed or row[key] != val
    return changed


def say_response(resp):
    """문장을 한국어로만 만드는 주소의 답을 **나가는 길목에서** 옮긴다 — 등록부 `SAY_SCREENS`의 화면이 부른 답, 영어 모드에서만.

    JSON은 맨 위와 `results`(줄마다)의 `error` · `message` · `last_sync`만 본다. 그 밖의 칸(주문 · 미리보기 `items`)은 데이터라
    건드리지 않는다(화면이 받은 값을 그대로 되돌려 보내 대조한다). CSV는 머리글 한 줄, 짧은 오류 한 줄(태그 없는 글)은 통째로.
    한국어 모드 · 다른 화면 · 다른 사이트에서 온 호출은 한 바이트도 안 바뀐다. 무엇이 어긋나도 받은 답 그대로 나간다."""
    try:
        from . import i18n_screens
        if screen_endpoint() not in i18n_screens.SAY_SCREENS or not screen_is_en() or resp.direct_passthrough:
            return resp
        kind = resp.mimetype or ""
        if kind == "application/json":
            body = resp.get_json(silent=True)
            if not isinstance(body, dict):
                return resp
            rows = body.get("results")
            rows = list(rows.values()) if isinstance(rows, dict) else rows if isinstance(rows, list) else []
            if any([_say_row(row) for row in [body, *rows]]):
                from flask import current_app
                resp.set_data(current_app.json.dumps(body) + "\n")
        elif kind == "text/csv":
            text = resp.get_data(as_text=True)
            head, gap, rest = text.partition("\r\n")
            names = _screen_catalogs()
            cells = [lookup(cell, names) or cell for cell in head.lstrip("\ufeff").split(",")]
            resp.set_data(("\ufeff" if head.startswith("\ufeff") else "") + ",".join(cells) + gap + rest)
        elif kind in ("text/plain", "text/html") and resp.status_code >= 400:
            text = resp.get_data(as_text=True)
            if len(text) <= 300 and "<" not in text and _HANGUL.search(text):
                resp.set_data(trmsg(text))
    except Exception:
        pass
    return resp


def install_jinja(env) -> None:
    """Jinja 환경 전역으로 싣는다 — 문맥 없이 불러온 매크로(`partials/m_shell.html` 등)에서도 닿는다."""
    env.globals.update(
        tx=tx, txn=txn, sx=sx, won=won, trl=trl, ko_lang=ko_lang, ko_data=ko_data, trmsg=trmsg,
        EN=_Flag(shell_is_en), screen_en=_Flag(screen_is_en),
        i18n_notice=notice_text,
    )
    # 문장을 한국어로만 만드는 주소(주문 관리)의 답은 나가는 길목에서 옮긴다 — 앱마다 한 번만 건다.
    funcs = getattr(getattr(env, "app", None), "after_request_funcs", None)
    if funcs is not None and say_response not in funcs.setdefault(None, []):
        funcs[None].append(say_response)
    # 고객 문의·고객 메시지 화면의 이름표 — 채널·안내 종류·언어·문의 종류를 코드 대신 판매자 말로(한 곳에서).
    from src.cs_bot.channels import ALL_CHANNEL_LABELS, account_label, channel_label
    from src.cs_bot.classifier import CATEGORY_LABELS, category_label
    from src.messaging import labels as _msg_labels
    env.globals.update(
        channel_label=channel_label, CHANNEL_LABELS=ALL_CHANNEL_LABELS, cs_account_label=account_label,
        category_label=category_label, CATEGORY_LABELS=CATEGORY_LABELS,
        event_label=_msg_labels.event_label, EVENT_LABELS=_msg_labels.EVENT_LABELS,
        locale_label=_msg_labels.locale_label, LOCALE_LABELS=_msg_labels.LOCALE_LABELS,
        send_error_label=_msg_labels.send_error_label, SEND_ERROR_LABELS=_msg_labels.SEND_ERROR_LABELS,
        message_routes=_msg_labels.message_routes, label_table=_msg_labels.label_table,
    )
