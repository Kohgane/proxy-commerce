"""콘솔 메뉴 한 벌 — PC 사이드바(`_base.html`)와 폰 「더보기」(`mobile_home.html`)가 같은 표를 그린다.

메뉴를 더하거나 빼는 자리는 여기(`GROUPS`) 하나다. 일반·고급·공유·관리자 메뉴는 렌더링할 때 구분한다.
"""
from __future__ import annotations

from typing import Dict, List
from urllib.parse import parse_qs, urlsplit

from src.utils.app_shell import APP_PLAN_URL

from .advanced_gate import is_advanced_path


def _i(ko: str, en: str, href: str, icon: str, also=(), **flags) -> Dict:
    """also = 이 메뉴에 속하는 다른 주소(앞부분). 그 화면에 있어도 이 줄이 켜진다."""
    return {"ko": ko, "en": en, "href": href, "icon": icon, "also": tuple(also), **flags}


#: admin = 관리자만 · owner = 오너 풀(공유 사용자)만 · store = 오너 한 벌짜리 저장소 화면(인증 ON에서 공유 사용자만) · web = 앱 안에서는 숨김 · app = 앱 안에서 대신 여는 주소 · role = data-role 이름
GROUPS = (
    {"key": "home", "ko": "홈", "en": "Home", "icon": "bi-house", "items": (
        _i("홈", "Home", "/seller/dashboard", "bi-house"),)},
    {"key": "today", "ko": "오늘 할 일", "en": "Today", "icon": "bi-list-check", "items": (
        _i("셰고가 정리", "Chezgoga cleanup", "/seller/admin/smartstore-relist?store=chezgoga#rl-today", "bi-list-check", admin=True, role="today-chezgoga"),
        _i("고코스모스 정리", "Gocosmos cleanup", "/seller/admin/smartstore-relist?store=gocosmos#rl-today", "bi-list-check", admin=True, role="today-gocosmos"),
        _i("쿠팡 값 맞추기", "Coupang price matching", "/seller/admin/coupang-sale", "bi-tag", admin=True, role="coupang-sale"))},
    {"key": "collect", "ko": "상품 수집", "en": "Collect", "icon": "bi-cloud-download", "items": (
        _i("상품 수집", "Collect products", "/seller/manual-collect", "bi-cloud-download", ("/seller/collect", "/seller/collect/quick")),
        _i("AI 소싱·등록", "AI sourcing & listing", "/seller/sourcing", "bi-stars", ("/seller/listing/ai-create", "/seller/guide/sources")),
        _i("소싱처 가격·품절 변동", "Source price & stock changes", "/seller/sourcing/monitor", "bi-broadcast"),
        _i("검색어 흐름", "Keyword trends", "/seller/keywords", "bi-graph-up", ("/seller/discovery",)),
        _i("소싱처 등록", "Add source", "/seller/sourcing#registryDomainInput", "bi-plus-circle", advanced=True),
        _i("등록 전 검수", "Pre-listing review", "/seller/sourcing/register-pipe", "bi-clipboard-check", shared=True),
        _i("AI 상품 설명 작성", "AI listing editor", "/seller/listing/ai-create", "bi-stars"),
        _i("소싱처 발굴", "Discover sources", "/seller/discovery", "bi-compass"),)},
    {"key": "products", "ko": "상품 관리", "en": "Products", "icon": "bi-box-seam", "items": (
        _i("수집한 상품", "Collected products", "/seller/collect/history", "bi-grid", ("/seller/collect-history", "/seller/collect/preview", "/seller/m/item")),
        _i("마켓에 올린 상품", "Listed products", "/seller/catalog", "bi-shop-window"),
        _i("승인 반려", "Rejected", "/seller/sourcing/reject-watch", "bi-clipboard-x"),
        _i("등록 기록", "Listing log", "/seller/listing/history", "bi-clock-history"),
        _i("금지어·단어 바꾸기", "Word rules", "/seller/listing/word-rules", "bi-slash-circle"),
        _i("이미지 처리 대기", "Image queue", "/seller/media/queue", "bi-image"),)},
    {"key": "orders", "ko": "주문·배송", "en": "Orders & shipping", "icon": "bi-receipt", "items": (
        _i("주문 관리", "Orders", "/seller/orders", "bi-receipt"),
        _i("배송 중 주문", "In transit", "/seller/shipping/tracking", "bi-truck"),
        _i("반품·환불·교환", "Returns, refunds & exchanges", "/seller/returns/inbox", "bi-arrow-counterclockwise", ("/seller/returns",)),
        _i("통관고유부호 관리", "Customs codes", "/seller/customs/pccc", "bi-shield-check"),
        _i("고객 문의", "Customer inquiries", "/seller/cs/inbox", "bi-chat-dots", ("/seller/cs",), owner=True),
        _i("고객 메시지", "Customer messages", "/seller/cs/messaging", "bi-chat", owner=True),
        _i("자동 답변", "Auto replies", "/seller/cs/autoreply", "bi-envelope", owner=True),)},
    {"key": "money", "ko": "가격·정산", "en": "Pricing & settlement", "icon": "bi-cash-coin", "items": (
        _i("마진 계산기", "Margin calculator", "/seller/margin", "bi-calculator", ("/seller/pricing",)),
        _i("가격 규칙", "Price rules", "/seller/pricing/rules", "bi-sliders", ("/seller/pricing/history",)),
        _i("경쟁사 가격 비교", "Competitor prices", "/seller/pricing/competitors", "bi-people"),
        _i("환율 영향", "FX impact", "/seller/pricing/fx-impact", "bi-currency-exchange"),
        _i("장부·정산", "Ledger & settlement", "/seller/settlement", "bi-cash-coin"),
        _i("매출 분석", "Analytics", "/seller/analytics", "bi-bar-chart"),
        _i("할인가 미리보기", "Discount preview", "/seller/marketing/campaigns", "bi-tag"),)},
    {"key": "settings", "ko": "내 정보·설정", "en": "Account & settings", "icon": "bi-gear", "items": (
        _i("마켓 현황", "Market status", "/seller/markets", "bi-shop", ("/seller/market-status",)),
        _i("마켓 연결", "Connect markets", "/seller/markets/connect", "bi-plug", ("/seller/markets/guide",)),
        _i("기본 등록 마켓", "Default markets", "/seller/settings", "bi-check2-square"),
        _i("배송 설정", "Shipping defaults", "/seller/settings/shipping", "bi-truck"),
        _i("알림 설정", "Notification settings", "/seller/notifications", "bi-bell", ("/seller/me/notifications",)),
        _i("요금제", "Plans", "/seller/billing", "bi-credit-card", ("/seller/usage",), app=APP_PLAN_URL),
        _i("내 작업공간", "My workspace", "/seller/me", "bi-person-circle", ("/seller/api/tokens", "/seller/billing")),
        _i("연결 상태", "Connection status", "/seller/api/status", "bi-key", admin=True),
        _i("연결 키", "Connection keys", "/seller/api/tokens", "bi-key", ("/seller/me/tokens",)),)},
    {"key": "help", "ko": "도움말", "en": "Help", "icon": "bi-question-circle", "items": (
        _i("사업자 등록 가이드", "Business registration guide", "/seller/guide/business", "bi-question-circle", ("/seller/guide",)),
        _i("시작 가이드", "Getting started", "/seller/start", "bi-play-circle", role="start-guide"),
        _i("고가수집기 설치", "Install Goga Collector", "/seller/extension", "bi-puzzle", ("/seller/bookmarklet",)),
        _i("업데이트 소식", "What’s new", "/seller/changelog", "bi-megaphone", ("/seller/about",)),
        _i("진단", "Diagnostics", "/seller/diagnostics", "bi-activity",
           ("/seller/collect/link-diag", "/seller/media/queue", "/seller/api/status", "/seller/api-status", "/seller/admin"),
           role="diagnostics"),
        _i("북마클릿", "Bookmarklet", "/seller/bookmarklet", "bi-bookmark", web=True, advanced=True),
        _i("고가브릿지 소개", "About", "/seller/about", "bi-info-circle"),
        _i("링크 진단", "Link diagnostics", "/seller/collect/link-diag", "bi-link"),)},
)


def _match_len(item: Dict, path: str, query: Dict) -> int:
    """지금 화면이 이 메뉴에 얼마나 가까운가(길이). 0 = 아님. `?store=` 처럼 물음표까지 같은 줄이 먼저다."""
    best = 0
    u = urlsplit(item["href"])
    for i, p in enumerate((u.path,) + item["also"]):
        if path != p and not path.startswith(p + "/"):
            continue
        n = len(p) * 2
        if i == 0 and u.query:
            if any((query.get(k) or [""])[0] != v[0] for k, v in parse_qs(u.query).items()):
                continue
            n += 1
        best = max(best, n)
    return best


def _norm(path: str) -> str:
    return "/seller/dashboard" if path.rstrip("/") in ("/seller", "/seller/dashboard") else (path.rstrip("/") or "/")


def _here(path: str, query: Dict):
    """지금 화면에 가장 가까운 메뉴 줄(`GROUPS` 의 원본 줄) — 보이든 안 보이든 전부에서 고른다. 없으면 None."""
    best, found = 0, None
    for g in GROUPS:
        for it in g["items"]:
            n = _match_len(it, path, query)
            if n > best or (n and n == best and not urlsplit(it["href"]).fragment and urlsplit(it["href"]).path == path):
                best, found = n, it
    return found


def page_label(path: str = "", query_string: str = "", lang: str = "ko") -> str:
    """이 주소가 곧 어느 메뉴 줄의 주소일 때 그 메뉴 이름 — 줄이 이 사람에게 숨겨져 있어도 준다(영어 모드 탭 제목용). 아니면 빈 글자."""
    path = _norm(path)
    it = _here(path, parse_qs(query_string or ""))
    if it is None or urlsplit(it["href"]).path != path:
        return ""
    return it["en"] if lang == "en" else it["ko"]


def tree(path: str = "", query_string: str = "", *, is_admin: bool = False, owner_ok: bool = False, store_ok: bool = True,
         shared: bool = False,
         advanced: bool = True, is_app: bool = False, lang: str = "ko") -> List[Dict]:
    """이 사람에게 보일 메뉴 — `[{key, label, icon, open, items: [{label, href, icon, role, active}]}]`. 빈 묶음은 뺀다."""
    path = _norm(path)
    en = lang == "en"
    # 지금 화면의 줄은 숨긴 줄까지 넣어 고른다 — 그 줄이 이 사람에게 안 보이면 아무 줄도 켜지 않는다
    # (숨긴 줄을 빼고 고르면 더 짧은 주소의 다른 메뉴가 「지금 화면」으로 켜졌다).
    here = _here(path, parse_qs(query_string or ""))
    out, best_item = [], None
    for g in GROUPS:
        items = []
        for it in g["items"]:
            if ((it.get("advanced") and not advanced) or (it.get("shared") and not shared)
                    or (it.get("admin") and not is_admin) or (it.get("owner") and not owner_ok)
                    or (it.get("store") and not store_ok)
                    or (it.get("web") and is_app) or (not advanced and is_advanced_path(urlsplit(it["href"]).path))):
                continue
            row = {"label": it["en"] if en else it["ko"], "href": (is_app and it.get("app")) or it["href"], "icon": it["icon"], "role": it.get("role", ""), "active": False}
            if it is here:
                best_item = row
            items.append(row)
        if items:
            out.append({"key": g["key"], "label": g["en"] if en else g["ko"], "icon": g["icon"], "items": items, "open": False})
    if best_item is not None:
        best_item["active"] = True
        for g in out:
            g["open"] = any(x is best_item for x in g["items"])
    return out
