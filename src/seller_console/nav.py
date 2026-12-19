"""콘솔 메뉴 한 벌 — PC 사이드바(`_base.html`)와 폰 「더보기」(`mobile_home.html`)가 같은 표를 그린다.

메뉴를 더하거나 빼는 자리는 여기(`GROUPS`) 하나다. 일반·고급·공유·관리자 메뉴는 렌더링할 때 구분한다.
"""
from __future__ import annotations

from typing import Dict, List
from urllib.parse import parse_qs, urlsplit

from .advanced_gate import is_advanced_path


def _i(ko: str, en: str, href: str, icon: str, also=(), **flags) -> Dict:
    """also = 이 메뉴에 속하는 다른 주소(앞부분). 그 화면에 있어도 이 줄이 켜진다."""
    return {"ko": ko, "en": en, "href": href, "icon": icon, "also": tuple(also), **flags}


#: admin = 관리자만 · owner = 오너 풀(공유 사용자)만 · web = 앱 안에서는 숨김 · role = data-role 이름
GROUPS = (
    {"key": "home", "ko": "홈(대시보드)", "en": "Home (Dashboard)", "icon": "bi-house", "items": (
        _i("홈(대시보드)", "Home (Dashboard)", "/seller/dashboard", "bi-house"),)},
    {"key": "today", "ko": "오늘 할 일", "en": "Today", "icon": "bi-list-check", "items": (
        _i("셰고가 정리", "Chezgoga store", "/seller/admin/smartstore-relist?store=chezgoga#rl-today", "bi-list-check", admin=True, role="today-chezgoga"),
        _i("고코스모스 정리", "Gocosmos store", "/seller/admin/smartstore-relist?store=gocosmos#rl-today", "bi-list-check", admin=True, role="today-gocosmos"),
        _i("쿠팡 값 맞추기", "Coupang prices", "/seller/admin/coupang-sale", "bi-tag", admin=True, role="coupang-sale"))},
    {"key": "collect", "ko": "상품 수집", "en": "Collect", "icon": "bi-cloud-download", "items": (
        _i("상품 수집", "Collect products", "/seller/manual-collect", "bi-cloud-download", ("/seller/collect", "/seller/collect/quick")),
        _i("AI 소싱·등록", "Sources & AI picks", "/seller/sourcing", "bi-stars", ("/seller/listing/ai-create", "/seller/guide/sources")),
        _i("관심 상품", "Watchlist", "/seller/sourcing/watches", "bi-bookmark-heart"),
        _i("수집 대기", "Waiting to collect", "/seller/sourcing/candidates", "bi-hourglass-split"),
        _i("소싱처 가격·품절 변동", "Source price & stock", "/seller/sourcing/monitor", "bi-broadcast"),
        _i("검색어 흐름", "Keyword trends", "/seller/keywords", "bi-graph-up", ("/seller/discovery",)),
        _i("소싱처 등록", "Add source", "/seller/sourcing#registryDomainInput", "bi-plus-circle", advanced=True),
        _i("등록 전 검수", "Review listings", "/seller/sourcing/register-pipe", "bi-clipboard-check", shared=True),
        _i("AI 상품 설명 작성", "AI listing editor", "/seller/listing/ai-create", "bi-stars"),
        _i("소싱처 발굴", "Discover sources", "/seller/discovery", "bi-compass"),)},
    {"key": "products", "ko": "상품 관리", "en": "Products", "icon": "bi-box-seam", "items": (
        _i("수집한 상품", "Collected products", "/seller/collect/history", "bi-grid", ("/seller/collect-history", "/seller/collect/preview", "/seller/m/item")),
        _i("마켓에 올린 상품", "Listed products", "/seller/catalog", "bi-shop-window"),
        _i("승인 반려", "Rejected", "/seller/sourcing/reject-watch", "bi-clipboard-x"),
        _i("등록 기록", "Listing log", "/seller/listing/history", "bi-clock-history"),
        _i("금지어·단어 바꾸기", "Word rules", "/seller/listing/word-rules", "bi-slash-circle"),
        _i("이미지 처리 대기", "Image queue", "/seller/media/queue", "bi-image"),)},
    {"key": "orders", "ko": "주문·배송", "en": "Orders", "icon": "bi-receipt", "items": (
        _i("주문 관리", "Orders", "/seller/orders", "bi-receipt", ("/seller/shipping/tracking",)),
        _i("발주 처리", "Purchasing", "/seller/orders/auto", "bi-bag-check"),
        _i("반품·환불", "Returns", "/seller/returns/inbox", "bi-arrow-counterclockwise", ("/seller/returns",)),
        _i("통관번호 확인", "Customs ID", "/seller/customs/pccc", "bi-shield-check"),
        _i("고객 문의", "Customer messages", "/seller/cs/inbox", "bi-chat-dots", ("/seller/cs",), owner=True),
        _i("고객 메시지", "Messaging", "/seller/cs/messaging", "bi-chat", owner=True),
        _i("자동 답변", "Auto replies", "/seller/cs/autoreply", "bi-envelope", owner=True),)},
    {"key": "money", "ko": "가격·정산", "en": "Pricing & sales", "icon": "bi-cash-coin", "items": (
        _i("마진 계산기", "Margin calculator", "/seller/margin", "bi-calculator", ("/seller/pricing",)),
        _i("가격 규칙", "Price rules", "/seller/pricing/rules", "bi-sliders", ("/seller/pricing/history",)),
        _i("경쟁 가격", "Competitor prices", "/seller/pricing/competitors", "bi-people"),
        _i("환율 영향", "FX impact", "/seller/pricing/fx-impact", "bi-currency-exchange"),
        _i("장부·정산", "Settlement", "/seller/settlement", "bi-cash-coin"),
        _i("판매 분석", "Analytics", "/seller/analytics", "bi-bar-chart"),
        _i("할인가 미리보기", "Discount preview", "/seller/marketing/campaigns", "bi-tag"),)},
    {"key": "settings", "ko": "내 정보·설정", "en": "Account & settings", "icon": "bi-gear", "items": (
        _i("마켓 현황", "Market status", "/seller/markets", "bi-shop", ("/seller/market-status",)),
        _i("마켓 연결", "Connect markets", "/seller/markets/connect", "bi-plug", ("/seller/markets/guide",)),
        _i("기본 등록 마켓", "Default markets", "/seller/settings", "bi-check2-square"),
        _i("배송 설정", "Shipping defaults", "/seller/settings/shipping", "bi-truck"),
        _i("텔레그램·이메일 알림", "Telegram & email", "/seller/notifications", "bi-bell", ("/seller/me/notifications",)),
        _i("요금제", "Plans", "/seller/billing", "bi-credit-card", web=True),
        _i("내 정보", "My account", "/seller/me", "bi-person-circle", ("/seller/api/tokens", "/seller/billing", "/seller/subscriptions")),
        _i("연결 상태", "API status", "/seller/api/status", "bi-key", admin=True),
        _i("API 토큰", "API tokens", "/seller/api/tokens", "bi-key", ("/seller/me/tokens",)),
        _i("기기 알림 설정", "Push settings", "/seller/me/notifications", "bi-bell"),)},
    {"key": "extra", "ko": "추가 도구", "en": "More tools", "icon": "bi-grid", "items": (
        _i("광고 캠페인", "Ads", "/seller/ads/campaigns", "bi-megaphone"),
        _i("광고 검색어", "Ad keywords", "/seller/ads/keywords", "bi-search"),
        _i("재고 발주", "Reorder", "/seller/inventory/reorder", "bi-box"),
        _i("정기구독 관리", "Subscriptions", "/seller/subscriptions", "bi-arrow-repeat", owner=True),
        _i("내 구독", "My subscriptions", "/seller/me/subscriptions", "bi-person"),
        _i("도매 등급", "Wholesale tiers", "/seller/wholesale/tiers", "bi-box", owner=True),
        _i("도매 신청함", "Wholesale applications", "/seller/wholesale/applications", "bi-inbox", owner=True))},
    {"key": "help", "ko": "도움말", "en": "Help", "icon": "bi-question-circle", "items": (
        _i("도움말", "Guides", "/seller/guide/business", "bi-question-circle", ("/seller/guide",)),
        _i("시작 가이드", "First setup", "/seller/start", "bi-play-circle", role="start-guide"),
        _i("고가수집기 설치", "Install the collector", "/seller/extension", "bi-puzzle", ("/seller/bookmarklet",)),
        _i("업데이트 소식", "What's new", "/seller/changelog", "bi-megaphone", ("/seller/about",)),
        _i("진단", "Diagnostics", "/seller/diagnostics", "bi-activity",
           ("/seller/collect/link-diag", "/seller/media/queue", "/seller/api/status", "/seller/api-status", "/seller/admin"),
           role="diagnostics"),
        _i("북마클릿", "Bookmarklet", "/seller/bookmarklet", "bi-bookmark", web=True),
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


def tree(path: str = "", query_string: str = "", *, is_admin: bool = False, owner_ok: bool = False, shared: bool = False,
         advanced: bool = True, is_app: bool = False, lang: str = "ko") -> List[Dict]:
    """이 사람에게 보일 메뉴 — `[{key, label, icon, open, items: [{label, href, icon, role, active}]}]`. 빈 묶음은 뺀다."""
    path = "/seller/dashboard" if path.rstrip("/") in ("/seller", "/seller/dashboard") else (path.rstrip("/") or "/")
    query = parse_qs(query_string or "")
    en = lang == "en"
    out, best, best_item = [], 0, None
    for g in GROUPS:
        items = []
        for it in g["items"]:
            if ((it.get("advanced") and not advanced) or (it.get("shared") and not shared)
                    or (it.get("admin") and not is_admin) or (it.get("owner") and not owner_ok)
                    or (it.get("web") and is_app) or (not advanced and is_advanced_path(urlsplit(it["href"]).path))):
                continue
            row = {"label": it["en"] if en else it["ko"], "href": it["href"], "icon": it["icon"], "role": it.get("role", ""), "active": False}
            n = _match_len(it, path, query)
            if n > best or (n and n == best and not urlsplit(it["href"]).fragment and urlsplit(it["href"]).path == path):
                best, best_item = n, row
            items.append(row)
        if items:
            out.append({"key": g["key"], "label": g["en"] if en else g["ko"], "icon": g["icon"], "items": items, "open": False})
    if best_item is not None:
        best_item["active"] = True
        for g in out:
            g["open"] = any(x is best_item for x in g["items"])
    return out
