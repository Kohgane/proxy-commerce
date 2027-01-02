"""src/seller_console/i18n_screens.py — 어느 화면이 영어로 나가는가(화면 단위 스위치).

`SCREENS[엔드포인트] = {status, reason, kind, catalogs, scripts, apis, islands}`
  status   "en" = 본문까지 영어(가드 `tests/test_i18n_screen_guard.py` 통과한 화면만) · "ko" = 본문은 한국어(기본값).
  reason   왜 그 상태인가(사람이 읽는 한 줄).
  kind     한국어로 남는 까닭의 종류 — "" 아직 안 옮김 · "owner" 오너 도구(계속 한국어) · "guide" 한국 절차 안내(계속 한국어).
  catalogs 그 화면이 읽는 사전 이름들(`locale/en/<이름>.json`). 껍데기 사전(`_shell`)은 늘 뒤에 붙는다.
  scripts  그 화면이 싣는 정적 JS(가드가 한글 문자열을 센다) · apis 그 화면이 부르는 JSON 주소(가드가 메시지 칸을 본다).
           화면 주소가 값을 달고 JSON으로도 불리면 「주소?이름=값」으로 적는다(`/seller/collect/quick?fmt=json`) —
           그 값이 붙은 호출만 부른 화면의 언어를 따르고, 값 없이 연 그 화면은 제 등록 그대로다.
  islands  영어 화면 안에 남겨도 되는 `lang="ko"` 섬 개수(원문 자료·법정 고지 등).
  data_ok  한국어가 **데이터로** 실리는 속성 이름들(`data-status`, 숨은 입력은 `hidden:<name>`) — 가드가 그 자리만 봐준다.
  no_data  True = 데이터로 그려지는 자리가 없는 화면(씨앗 없이 재도 된다). 그 밖의 영어 화면은 씨앗이 있어야 한다
           (`tests/_i18n_seeds.py` — 표·배지·상태 글자를 실제로 그려서 잰다).
  shell    "ko" = 공용 껍데기를 쓰지 않고 제 한국어 문서(`<html lang="ko">`)를 통째로 그리는 화면. 영어 모드에서도
           껍데기 도우미(`sx`·`EN`)가 한국어로 남는다 — 탭만 영어인 반쪽 화면을 만들지 않는다. 영어로 옮길 때 이 값을 뺀다.
           제 문서를 그리는 화면이 영어로 등록되면 그 문서가 스스로 `<html lang="en">`과 영어 본문을 낸다(폰 홈 · 처음 안내).
  ko_query 영어로 등록한 화면인데 **주소 값으로 고르는 칸 하나가 아직 한국어**일 때 — `{"tab": ("orders",)}`처럼 적는다.
           그 주소로 열면 예전 그대로 제 한국어 문서(`shell: "ko"`와 같은 대접 — 껍데기도 한국어, 쿠키도 안 바뀐다)다.

  outside  True = 콘솔(/seller) 밖의 화면(로그인 · 가입 · 비밀번호 · 오류 화면). 콘솔 화면은 주소가 /seller 아래여야 영어지만,
           이 값이 붙은 화면은 등록만으로 영어다 — 제 문서가 스스로 `<html lang>`을 고르거나(로그인), 바깥 틀이 고른다(오류).

`SAME_SCREEN[엔드포인트] = 화면 엔드포인트` — 같은 화면을 **다시 그려 돌려주는** 다른 주소(폼 제출 · 메일 링크). 그 응답도 그 화면의 언어다.
`PAGES[이름]` — 주소가 없는 화면(오류 화면). 오류 처리기가 `i18n.use_page(이름)`으로 고른다. 모양은 `SCREENS`와 같다.

여기에 없는 엔드포인트는 "ko"다. 화면을 영어로 바꾸는 일 = 사전을 채우고, 여기 status를 "en"으로 바꾸고, 가드를 통과시키는 것.
가드를 못 넘는 화면은 등록하지 않는다 — 영어 모드에서는 영어 껍데기 + `<main lang="ko">` + 한 줄 안내로 나간다.
"""
from __future__ import annotations

#: 영어 모드에서 본문이 한국어인 화면 맨 위에 띄우는 한 줄(영어로만 보인다).
NOTICES = {
    "": "This screen is still in Korean.",
    "owner": "Owner tools are Korean only.",
    "guide": "This guide covers Korea-specific steps and is Korean only.",
}

#: 오너·관리자 도구 — 오너 결정: 계속 한국어.
_OWNER = (
    "seller_console.admin_account_deletes",                # /seller/admin/account-deletes
    "seller_console.admin_coupang_sale",                   # /seller/admin/coupang-sale
    "seller_console.discovery_status_home",                # /seller/admin/discovery
    "seller_console.identity_audit",                       # /seller/admin/identity-audit
    "seller_console.image_storage_diag",                   # /seller/admin/image-storage
    "seller_console.image_translate_bench",                # /seller/admin/image-translate-bench
    "seller_console.admin_ko_polish",                      # /seller/admin/ko-polish
    "seller_console.admin_smartstore_relist",              # /seller/admin/smartstore-relist
    "seller_console.api_status",                           # /seller/api-status
    "seller_console.collect_image_audit",                  # /seller/collect/image-audit
    "seller_console.collect_link_diag_page",               # /seller/collect/link-diag
    "seller_console.collect_translate_audit",              # /seller/collect/translate-audit
    "seller_console.diagnostics_home",                     # /seller/diagnostics
    "seller_console.media_queue",                          # /seller/media/queue
    "seller_console.sourcing_register_pipe",               # /seller/sourcing/register-pipe
)

#: 한국 절차 안내(사업자 등록·아이폰 단축어·마켓 키 발급·북마클릿) — 오너 결정: 계속 한국어.
_GUIDE = (
    "seller_console.bookmarklet",                          # /seller/bookmarklet
    "seller_console.bookmarklet_testpage",                 # /seller/bookmarklet/testpage
    "seller_console.guide_business",                       # /seller/guide/business
    "seller_console.guide_iphone",                         # /seller/guide/iphone
    "seller_console.guide_iphone_make",                    # /seller/guide/iphone/make
    "seller_console.guide_iphone_photos",                  # /seller/guide/iphone/photos
    "seller_console.guide_iphone_use",                     # /seller/guide/iphone/use
    "seller_console.guide_sources",                        # /seller/guide/sources
    "seller_console.markets_guide",                        # /seller/markets/guide
)

#: 셀러 화면 — 아직 영어로 옮기지 않았다(단계 1b~10에서 화면마다 옮긴다).
_PENDING = (
    "seller_console.marketing_campaigns",                  # /seller/marketing/campaigns (로그인해야 열린다)
    "seller_console.about_page",                           # /seller/about
    "seller_console.analytics_dashboard",                  # /seller/analytics
    "seller_console.catalog",                              # /seller/catalog
    "seller_console.changelog",                            # /seller/changelog
    "seller_console.collect_naver_category",               # /seller/collect/<item_id>/naver-category
    "seller_console.collect_history",                      # /seller/collect/history
    "seller_console.collect_preview_by_id",                # /seller/collect/preview/<item_id>
    "seller_console.collect_share",                        # /seller/collect/share
    "seller_console.pccc_page",                            # /seller/customs/pccc
    "seller_console.discovery",                            # /seller/discovery
    "seller_console.discovery_keywords",                   # /seller/discovery/keywords
    "seller_console.keyword_trends",                       # /seller/keywords
    "ai_listing.ai_listing_create",                        # /seller/listing/ai-create
    "seller_console.listing_history",                      # /seller/listing/history
    "seller_console.word_rules_page",                      # /seller/listing/word-rules
    "seller_console.mobile_list_flow",                     # /seller/m/item/<item_id>
    "seller_console.order_detail",                         # /seller/orders/<marketplace>/<order_id>
    "seller_console.po_card",                              # /seller/po/<token>
    "seller_console.pricing",                              # /seller/pricing
    "seller_console.pricing_competitors",                  # /seller/pricing/competitors
    "seller_console.pricing_fx_impact",                    # /seller/pricing/fx-impact
    "seller_console.pricing_history",                      # /seller/pricing/history
    "seller_console.pricing_rules",                        # /seller/pricing/rules
    "seller_console.returns_inbox",                        # /seller/returns/inbox
    "seller_console.settings_naver_notice",                # /seller/settings/naver-notice
    "seller_console.settings_ship_route",                  # /seller/settings/ship-route
    "seller_console.settings_shipping",                    # /seller/settings/shipping
    "seller_console.shipping_tracking",                    # /seller/shipping/tracking
    "seller_console.sourcing_hub",                         # /seller/sourcing
    "seller_console.sourcing_candidates",                  # /seller/sourcing/candidates
    "seller_console.sourcing_monitor",                     # /seller/sourcing/monitor
    "seller_console.sourcing_reject_watch",                # /seller/sourcing/reject-watch
    "seller_console.sourcing_watches",                     # /seller/sourcing/watches
)


#: 제 한국어 문서를 통째로 그리는 화면(공용 껍데기 밖) — 영어 모드에서도 한 글자도 안 바뀐다.
_OWN_KOREAN_DOCUMENT = (
    "seller_console.bookmarklet_testpage",                 # /seller/bookmarklet/testpage
)


def _ko(reason: str, kind: str = "") -> dict:
    return {"status": "ko", "reason": reason, "kind": kind, "catalogs": (), "scripts": (), "apis": (), "islands": 0,
            "data_ok": (), "no_data": False, "shell": "", "ko_query": {}, "outside": False}


SCREENS: dict[str, dict] = {}
for _ep in _OWNER:
    SCREENS[_ep] = _ko("오너·관리자 도구 — 한국어로 둔다(오너 결정)", "owner")
for _ep in _GUIDE:
    SCREENS[_ep] = _ko("한국 절차 안내 — 한국어로 둔다(오너 결정)", "guide")
for _ep in _PENDING:
    SCREENS[_ep] = _ko("아직 영어로 옮기지 않음")
for _ep in _OWN_KOREAN_DOCUMENT:
    SCREENS[_ep]["shell"] = "ko"
del _ep


def _en(reason: str, catalogs, *, scripts=(), apis=(), islands: int = 0, data_ok=(), no_data: bool = False,
        ko_query=None, outside: bool = False) -> dict:
    return {"status": "en", "reason": reason, "kind": "", "catalogs": tuple(catalogs), "scripts": tuple(scripts),
            "apis": tuple(apis), "islands": islands, "data_ok": tuple(data_ok), "no_data": no_data, "shell": "",
            "ko_query": {k: tuple(v) for k, v in (ko_query or {}).items()}, "outside": outside}


# ── 영어로 나가는 화면(가드 통과) ────────────────────────────────────────────
#: /seller/markets — 마켓 현황. 섬 5 = 관리자에게만 보이는 「자세히」 진단 원문 목록(마켓 카드마다 하나, 오너 도구라 한국어).
#:   진단 JSON(`integration-diagnostics`)의 hint·detail은 그 목록에만 쓰인다 — 셀러에게 보이는 문장은 화면이 제 말로 적는다.
SCREENS["seller_console.markets_overview"] = _en(
    "1단계 b — 스토어별 건수·등록 목록·연결 점검까지 영어",
    ("markets", "market_names"),
    apis=("/seller/markets/sync", "/seller/markets/integration-diagnostics"),
    islands=5)
#: /seller/markets/connect(+/<market>) — 마켓 키 넣기. 두 주소가 한 템플릿을 그린다(단독 화면은 마켓 하나만).
#: 부르는 JSON 주소는 경로에 마켓·계정 이름이 들어가 하나씩 적는다(적힌 주소만 이 화면의 언어를 따른다).
#: 섬 = 사람이 넣은 한국어 값(쿠팡 반품지 주소·상세주소·담당자 이름)이 보이는 자리 — 계정 카드 둘 + 드로어 입력칸 셋 + 요약 하나.
_CONNECT_APIS = (
    "/seller/markets/naver-as",
    "/seller/markets/connect/coupang/lookup",
    "/seller/markets/connect/coupang/invoice",
    "/seller/markets/connect/coupang/gogane/lookup",
    "/seller/markets/connect/coupang/gogane/profile",
    "/seller/markets/connect/coupang/woojoo/lookup",
    "/seller/markets/connect/coupang/woojoo/profile",
    "/seller/markets/connect/coupang",
    "/seller/markets/connect/coupang/test",
    "/seller/markets/connect/coupang/disconnect",
    "/seller/markets/connect/smartstore",
    "/seller/markets/connect/smartstore/test",
    "/seller/markets/connect/smartstore/disconnect",
    "/seller/markets/connect/elevenst",
    "/seller/markets/connect/elevenst/test",
    "/seller/markets/connect/elevenst/disconnect",
    "/seller/markets/connect/shopify",
    "/seller/markets/connect/shopify/test",
    "/seller/markets/connect/shopify/disconnect",
    "/seller/markets/connect/woocommerce",
    "/seller/markets/connect/woocommerce/test",
    "/seller/markets/connect/woocommerce/disconnect",
)
for _ep in ("seller_console.markets_connect", "seller_console.markets_connect_one"):
    SCREENS[_ep] = _en(
        "1단계 b — 마켓 키 넣기·쿠팡 출고지 불러오기·A/S 전화번호까지 영어",
        ("markets_connect", "markets_connect_server", "market_names"),
        apis=_CONNECT_APIS,
        islands=6)
#: /seller/settings — 기본 등록 마켓. 섬 2 = 공유 계정의 스마트스토어 두 스토어가 승인 대기일 때 네이버가 준 사유 원문.
SCREENS["seller_console.settings_markets"] = _en(
    "1단계 b — 기본 등록 마켓·위험 검사 허용 이름까지 영어",
    ("market_settings", "market_names"),
    apis=("/seller/settings/risk-allow",),
    islands=2)

#: /seller/settlement — 장부 · 정산. 스크립트도 JSON 호출도 없다. 금액은 `won()`(₩12,000), 줄마다 적는 빠진 이유는
#: `net_profit.display_reason`이 화면에 낼 때 옮긴다(만든 값은 한국어 그대로 — 내려받는 CSV·Excel은 한국어 시트다).
#: 내려받기 주소(`export.csv`·`export.xlsx`)는 이 화면의 본문이 아니라 등록하지 않는다 — 그쪽 오류 한 줄은 한국어로 남는다.
SCREENS["seller_console.settlement_report"] = _en(
    "1단계 b — 숫자 띠·주문별 순이익 표·빠진 이유·빈 달 안내까지 영어",
    ("settlement", "market_names"))


#: /seller/dashboard · /seller/ — 첫 화면(두 주소가 같은 화면을 그린다). 줄(오늘 할 일 · 돌아가는 것 · 최근 동작 · 관리자의 「오늘 누를 것」)은
#: 아래층이 한국어로 만든 값이라 `home_i18n`이 화면에 낼 때 옮긴다(만든 값 · 저장된 값은 한국어 그대로 — 수집 목록 · 폰 홈이 같은 값을 읽는다).
#: 「다시 수집」「버리기」가 부르는 주소는 상품 번호가 끼어 경로 틀로 적는다. 같은 주소를 한국어 화면(수집 목록)이 부르면 한국어 그대로다.
#: 섬 = 틀에 끼는 값이 한국어로 남는 자리(마켓이 준 등록 보류 사유 원문 · 확인이 필요한 상표 이름 · 스토어에 붙인 한국어 이름).
#: `dashboard_owner`는 관리자에게만 보이는 카드의 문장이라 브라우저 사전에 싣지 않는다(`i18n.SERVER_ONLY_CATALOGS`).
for _ep in ("seller_console.dashboard", "seller_console.index"):
    SCREENS[_ep] = _en(
        "2단계 — 첫 화면: 오늘 할 일 · 상품 현황 · 마켓별 현황 · 최근 동작 · 다시 수집/버리기 토스트까지 영어",
        ("dashboard", "dashboard_owner", "market_names", "markets"),
        apis=("/seller/admin/today-cards.json", "/seller/collect/<item_id>/recollect", "/seller/collect/<item_id>/discard"),
        islands=2)
del _ep

#: /seller/m — 폰 홈(수집 칸 · 주문 칸 · 더보기 칸). 공용 껍데기 밖의 제 문서라 `<html lang>`도 스스로 고른다.
#: 수집·더보기 스크립트의 문장(수집 진행 한 줄 · 실패 안내 · 공유로 받은 줄)은 서버가 `tx`로 그려 넣는다(사전 `mobile_home`은 서버 전용).
#: 주문 칸(`?tab=orders`)은 주문 관리와 같은 `orders.js` + `SAY_SCREENS`(송장 · 동기화 JSON)를 쓰며, 템플릿 문장은 `tx`/`trl`/`trmsg`로 옮긴다.
#: 부르는 JSON = 링크 수집(`collect/quick?fmt=json` — 실패 사유를 `trmsg`가 옮긴다) · 공유로 받은 줄(담지 못한 사유) · 그 줄 닫기 ·
#: 주문 칸의 동기화 · 송장 · 재조회 주소.
#: 섬 1 = 언어 고르기의 「한국어」(그 언어의 제 이름).
SCREENS["seller_console.mobile_home"] = _en(
    "2단계 — 폰 홈: 링크로 수집 · 최근 수집 · 공유로 받은 줄 · 주문 칸(동기화 · 보류 · 송장 입력) · 더보기(메뉴 · 계정 · 언어)까지 영어",
    ("mobile_home", "dashboard", "orders", "orders_server", "market_names"),
    apis=("/seller/collect/quick?fmt=json", "/seller/collect/share/inbox.json", "/seller/collect/share/inbox/<job_id>/dismiss",
          "/seller/orders/sync", "/seller/orders/sync/failed", "/seller/orders/sync/status",
          "/seller/orders/<marketplace>/<order_id>/tracking", "/seller/orders/<marketplace>/<order_id>/tracking/recheck"),
    islands=1, data_ok=("hidden:shopify_courier_names",))
#: /seller/orders — 주문 관리(목록 · 찾기 · 운송장 · 상태 변경 · 동기화). 스크립트(`orders.js`)의 문장은 전부 `kt`로 사전을 거친다.
#: 주문 주소의 JSON 문장(동기화 · 운송장 · 상태 · 원가)은 만든 자리(views · orders/*)가 한국어 그대로 두고, 나가는 길목
#: (`i18n.say_response` — 아래 `SAY_SCREENS`)에서 `trmsg`로 옮긴다(서버 문장 사전 = `orders_server`, 브라우저 사전에는 안 싣는다). 내려받는 CSV는 머리글 한 줄만 옮긴다(칸의 값은 데이터).
#: `data-copy-order` = 소싱처 주문서에 붙여 넣을 글(상품 이름 · 옵션 — 판매자 데이터). 섬 1 = 관리자에게만 보이는 택배사 판별 카드(오너 도구).
#: 쿠팡 미발송 확인(`coupang-pending` — 공유 계정의 오너 도구)의 답은 옮기지 않는다. 주문 한 건 JSON(`order_detail`)은 화면이 부르지 않는다.
SCREENS["seller_console.orders"] = _en(
    "주문 관리 — 목록 · 찾기 · 운송장 입력(한 건 · 여러 건) · 상태 변경 · 동기화 결과 · 스크립트 문장 · 주문 주소의 JSON 문장까지 영어",
    ("orders", "orders_server", "market_names"),
    apis=("/seller/orders/sync", "/seller/orders/sync/failed", "/seller/orders/sync/status",
          "/seller/orders/<marketplace>/<order_id>/status", "/seller/orders/<marketplace>/<order_id>/tracking",
          "/seller/orders/<marketplace>/<order_id>/tracking/recheck", "/seller/orders/<marketplace>/<order_id>/cost",
          "/seller/orders/<marketplace>/<order_id>/sourced", "/seller/orders/bulk/status", "/seller/orders/bulk/tracking",
          "/seller/orders/bulk/tracking/preview", "/seller/orders/export.csv"),
    islands=1,
    data_ok=("data-copy-order", "hidden:shopify_courier_names"))
#: 문장을 한국어로만 만들어 돌려주는 주소를 부르는 화면 — 그 화면이 제 `apis`에 적고 부른 답(JSON의 `error` · `message` ·
#: `last_sync`, CSV 머리글, 짧은 오류 한 줄)을 나가는 길목에서 옮긴다. 제 손으로 `tr`을 부르는 주소의 화면은 여기 적지 않는다.
SAY_SCREENS = frozenset({"seller_console.orders", "seller_console.mobile_home"})
#: /seller/usage — 요금제와 사용 한도(앱의 요금제 메뉴가 여는 화면). 데이터는 숫자와 요금제 이름(Free · Plus · Pro)뿐이다.
SCREENS["seller_console.usage_limits_page"] = _en(
    "요금제와 사용 한도 — 결제 안내 · 지금 한도 · 쓴 양까지 영어",
    ("usage_limits",),
    no_data=True)
#: /seller/start — 처음 안내(일곱 단계). 제 문서 하나에 단계 글이 전부 스크립트로 들어 있다 — 서버가 `tx`로 그려 넣는다.
#: 데이터로 그려지는 자리가 없다(로그인 여부 · 연결한 마켓 수는 단계의 체크만 바꾼다). 부르는 JSON도 없다.
SCREENS["seller_console.onboarding_wizard"] = _en(
    "2단계 — 처음 안내: 일곱 단계의 제목 · 설명 · 버튼 · 소셜 로그인 버튼까지 영어",
    ("start",),
    no_data=True)

#: /seller/collect — 상품 수집(주소 붙여넣기 → 미리보기 → 마켓 고르기 → 등록 · 여러 개 가져오기 · 소싱처 바로가기).
#: `/seller/manual-collect`는 이 주소로 돌려보내기만 한다(화면이 아니다). 스크립트의 문장은 서버가 `tx`로 그려 넣는다(사전은 서버 전용).
#: 부르는 JSON 일곱 = 미리보기 · 여러 개 가져오기 · 번역 · 내 상품에 저장 · 마켓 등록(+ 등록 잡 결과) · 초안 상태. 사유 한 줄은 아래층이
#: 한국어로 만든다 — `views._collect_say`가 **내보낼 때** 옮긴다(등록 잡에 적힌 값 · 폰 알림은 한국어 그대로). 같은 주소를 한국어 화면
#: (수집한 상품 · 편집 서랍)이 부르면 한국어 그대로다. 틀에 없는 문장(마켓이 준 원문 · 위험 항목 이름)은 지어내지 않고 작은 KO 표를 붙인다.
#: 상품 제목 · 브랜드 · 소싱처 원문 · 주소는 데이터다 — 옮기지 않고 `lang="ko"` + `data-i18n-data`로 표시한다(내 소싱처 칩은 서버가,
#: 스크립트가 그리는 미리보기 · 여러 개 결과 · 번역 칸은 영어 화면에서만 실리는 작은 스크립트가 붙인다).
#: `data-country-name` = 아마존 나라 기억의 **저장 값**(브라우저 저장소 `kgp_amazon_country`)이다 — 두 언어가 같은 값을 써야 한국어 화면이
#: 예전 그대로다(한국어 화면은 저장된 값을 그대로 보인다). 보이는 나라 이름은 옮긴다. 영어 화면은 저장 값을 지우지도 바꾸지도 않는다.
SCREENS["seller_console.collect"] = _en(
    "3단계 — 상품 수집: 주소로 가져오기 · 미리보기 · 마켓 고르기 · 번역 · 등록 결과 · 여러 개 가져오기 · 소싱처 바로가기까지 영어",
    ("manual_collect", "mobile_home", "market_names"),
    apis=("/seller/collect/preview", "/seller/collect/bulk", "/seller/collect/localize", "/seller/collect/save",
          "/seller/collect/upload", "/seller/collect/upload/job/<job_id>", "/seller/collect/<item_id>/state"),
    data_ok=("data-country-name",))

#: /seller/collect/receiver — 북마클릿이 새 창으로 여는 받는 화면(수집 중 → 수집 완료 · 어려운 페이지 · 로그인 필요 · 8초 동안 아무것도 안 옴).
#: 화면 상태는 전부 스크립트가 그린다 — 문장은 서버가 `tx`로 그려 넣고, 개수 둘(이미지 · 리뷰)만 `ktn`이라 사전이 브라우저에도 실린다.
#: 저장 주소(`collect/receive`)의 사유 한 줄은 내보낼 때 옮긴다(`views._collect_say` — 확장 · 한국어 화면이 부르면 한국어 그대로).
#: 서버가 그리는 데이터는 없다(수집한 제목은 스크립트가 받아 그린다 — 한글이면 `lang="ko" data-i18n-data`를 붙인다).
SCREENS["seller_console.collect_receiver"] = _en(
    "3단계 — 북마클릿 받는 화면: 수집 중 · 수집 완료 · 어려운 페이지 · 로그인 안내 · 저장 사유까지 영어",
    ("collect_receiver", "manual_collect", "mobile_home"),
    apis=("/seller/collect/receive",),
    no_data=True)
#: /seller/collect/quick — 북마클릿 · 공유가 새 탭으로 여는 결과 화면(수집 완료 · 이번 달 한도 · 어려운 페이지). 사유 한 줄은 수집 코어가
#: 한국어로 만든다 — 화면이 낼 때 `trmsg`가 옮긴다(폰 홈이 `?fmt=json`으로 부르는 같은 문장이라 사전 `mobile_home`을 같이 읽는다).
#: 그려지는 데이터는 상품 주소 하나(한글이 든 주소면 `lang="ko" data-i18n-data`). `?fmt=json` 호출은 예전대로 부른 화면(폰 홈)을 따른다.
SCREENS["seller_console.collect_quick"] = _en(
    "3단계 — 북마클릿 수집 결과: 수집 완료 · 이번 달 한도 · 어려운 페이지 · 사유 한 줄까지 영어",
    ("collect_quick_result", "collect_receiver", "mobile_home", "manual_collect"))
#: /seller/extension — 고가수집기(크롬 확장) 설치 안내: 폰에서 연 안내 · 새 버전으로 바꾸기 · 처음 설치 일곱 단계(스크립트가 그린다 —
#: 문장은 서버가 `tx`로 그려 넣는다). 크롬의 메뉴 이름은 영어 크롬의 제 글자(Developer mode · Load unpacked · Options · Remove · Reload)로 적는다.
#: 화면 그림(스크린샷)은 없다. 확장 자신의 팝업 · 옵션 화면 문장은 이 화면의 몫이 아니다(확장 묶음은 한 바이트도 안 바뀐다).
#: 데이터는 확장 버전 숫자뿐이다. 부르는 JSON도 없다.
SCREENS["seller_console.extension_install"] = _en(
    "3단계 — 고가수집기 설치: 폰 안내 · 새 버전으로 바꾸기 · 처음 설치 일곱 단계 · 복사 토스트까지 영어",
    ("extension_install", "mobile_home"),
    no_data=True)


# ── 내 작업공간 · 요금제 · 계정 삭제 · 연결 키 · 알림 설정 ───────────────────────────
#: 스크립트의 문장은 서버가 `tx`로 그려 넣는다. JSON 사유는 뷰가 내보낼 때 옮긴다(`views._me_say` · `_me_msg` — 한국어 화면이 부르면 그대로).
#: /seller/me — 내 작업공간. 데이터 = 로그인이 쥔 이름 · 서류의 발급 기관(사람이 넣은 값 — `ko_data`) · 서류 종류 이름과 요금제 설명 ·
#: 고급 기능 목록(정해진 문장 — 사전에서 옮긴다). 개수 뒤의 「곳」「개」는 영어에서 뺀다(칸 이름이 무엇의 수인지 말한다).
SCREENS["seller_console.my_page"] = _en(
    "내 작업공간 — 계정 · 지금 쓰고 있는 것 · 서류함 · 고급 기능 · 이미지 자동 번역 · 로그인 연결 · 알림 채널까지 영어",
    ("my_page", "market_names"),
    apis=("/seller/me/docs", "/seller/me/docs/<doc_id>/delete", "/seller/me/advanced", "/seller/me/deactivate",
          "/seller/image-translate/auto", "/seller/image-translate/auto/resume", "/seller/image-translate/auto/settings"))
#: /seller/billing — 요금제. 데이터 = 요금제 이름(Free · Plus · Pro)과 숫자뿐. 결제 콜백이 주소에 실어 보낸 한 줄은 화면이 낼 때 옮긴다.
#: `data-pay-method` · `data-pay-customer` = 토스 결제창에 **그대로 넘기는 값**(결제수단 이름 「카드」 · 이름 없는 손님 「고객」)이다 —
#: 화면에 보이는 글자가 아니고, 두 언어가 같은 값을 넘겨야 결제가 예전 그대로 열린다.
SCREENS["seller_console.billing_page"] = _en(
    "요금제 — 이번 달 쓴 양 · 요금제 카드 · 요금표 · 결제 안내와 결과 한 줄까지 영어",
    ("billing",),
    apis=("/seller/billing/select",),
    data_ok=("data-pay-method", "data-pay-customer"),
    no_data=True)
#: /seller/me/delete — 계정 삭제(공용 껍데기 밖의 제 문서 — `<html lang>`도 스스로 고른다). 지워지는 것 · 남는 것 목록은 정해진 문장이라
#: 사전에서 옮긴다. 확인 낱말은 영어 화면에서 DELETE다(서버는 두 낱말을 다 받는다). 데이터는 가입 이메일과 요청 날짜뿐이다.
SCREENS["seller_console.account_delete_page"] = _en(
    "계정 삭제 — 지워지는 것 · 남는 것 · 두 단계 확인 · 요청 거두기까지 영어",
    ("account_delete",),
    apis=("/seller/me/delete", "/seller/me/delete/cancel"),
    no_data=True)
#: /seller/me/tokens — 연결 키 관리 + 패스키. 데이터 = 발급 계정 이름(`ko_data`) · 키 앞부분 · 날짜. 패스키 JSON은 콘솔 밖 주소
#: (`/auth/passkey/…`)라 여기 적힌 호출만 이 화면의 언어를 따른다(`i18n.shell_is_en`). 싣는 스크립트 `passkey.js`의 문장은 사전 `auth`다.
SCREENS["seller_console.personal_tokens"] = _en(
    "연결 키 관리 — 설명 · 키 목록 · 발급 · 삭제 · 이력 · 패스키 등록까지 영어",
    ("personal_tokens", "auth"),
    scripts=("seller_console/static/passkey.js",),
    apis=("/seller/me/tokens/generate", "/seller/me/tokens/revoke", "/seller/me/tokens/revoke-bulk",
          "/auth/passkey/list", "/auth/passkey/delete", "/auth/passkey/register/options", "/auth/passkey/register/verify"))
#: /seller/notifications · /seller/me/notifications — 알림 설정(두 주소가 같은 화면을 그린다). 그려지는 데이터는 없다(연결 여부뿐).
for _ep in ("seller_console.notifications", "seller_console.me_notifications"):
    SCREENS[_ep] = _en(
        "알림 설정 — 텔레그램 상태 · 이 브라우저의 푸시 알림 켜기/끄기 · 시험 전송까지 영어",
        ("notifications",),
        apis=("/seller/notifications/test", "/seller/me/notifications/status", "/seller/me/notifications/subscribe",
              "/seller/me/notifications/unsubscribe", "/seller/me/notifications/test"),
        no_data=True)
del _ep


# ── 고객 메시지 · 고객 문의 ─────────────────────────────────────────────────────
#: 이름표(채널 · 안내 종류 · 언어 · 보내지 못한 사유 · 문의 종류)는 파이썬 표가 한국어로 쥐고, **화면에 낼 때** `messaging.labels.say`가
#: 옮긴다(표 · 기록 · 알림은 한국어 그대로). 문의 상태 · 계정 이름은 `trl`, 마켓 문의 자동 수집 한 줄 · 답변을 처리한 뒤의 한 줄(플래시)
#: · 답변이 나가지 않은 사유는 `trmsg`가 화면에서 옮긴다. 스크립트의 문장은 서버가 `tx`로 그려 넣는다(사전 둘은 서버 전용).
#: /seller/messaging — 고객 메시지. 데이터 = 보낸 기록의 시각뿐(채널 · 안내 종류 · 언어 · 사유는 정해진 이름). 스크립트가 다시 그리는
#: 기록 줄도 같은 이름표(`label_table`)를 받는다. 부르는 JSON 둘 = 테스트 보내기(못 보낸 사유를 `send_error_label`이 옮긴다) · 기록 다시 읽기.
SCREENS["seller_console.messaging"] = _en(
    "고객 메시지 — 채널 상태 · 테스트 메시지 · 언어별 보내는 순서 · 최근 보낸 기록(스크립트가 다시 그리는 줄 포함)까지 영어",
    ("messaging", "market_names"),
    apis=("/seller/messaging/test", "/seller/messaging/log"),
    no_data=True)
#: /seller/cs/… — 고객 문의 여섯 화면(문의함 · 휴대폰 · 통계 · 답변 기한 · 자주 묻는 질문 · 답변 품질). 채널 · 언어 이름은 고객 메시지
#: 사전을 같이 읽는다. 손님 이름 · 문의 원문 · 추천 답변 · 넣어 둔 질문과 답변 · 주문번호는 데이터다 — 옮기지 않고 `ko_data`로 표시한다.
#: 부르는 JSON은 없다(답변 폼은 화면으로 돌려보내고, 그 한 줄은 도착한 화면이 낸다). 문의 기록을 못 읽은 화면(503)도 같은 사전이다.
_CS = ("cs", "messaging", "market_names")
SCREENS["seller_console.cs_inbox"] = _en(
    "고객 문의 — 숫자 띠 · 마켓 문의 수집 한 줄 · 필터 · 문의 목록 · 답변 폼 · 처리 결과 한 줄까지 영어", _CS)
SCREENS["seller_console.cs_mobile"] = _en(
    "고객 문의(휴대폰) — 숫자 셋 · 문의 카드 · 답변 폼 · 처리 결과 한 줄까지 영어", _CS)
#: 통계 · 답변 기한은 숫자와 정해진 이름만 그린다(사람이 쓴 글이 없다 — `no_data`. 씨앗은 그래도 줄을 심어 이름표를 다 그린다).
SCREENS["seller_console.cs_stats"] = _en("문의 통계 — 숫자 띠 · 채널별 · 문의 종류별 · 언어별 표까지 영어", _CS, no_data=True)
SCREENS["seller_console.cs_sla"] = _en("답변 기한 — 기한 숫자 둘 · 채널별 · 문의 종류별 개수까지 영어", _CS, no_data=True)
SCREENS["seller_console.cs_faq"] = _en("자주 묻는 질문 — 추가 폼 · 미리 보기 · 질문 표 · 삭제 확인까지 영어", _CS)
SCREENS["seller_console.cs_quality"] = _en("답변 품질 — 응답 시간 둘 · 고쳐 쓰면 좋은 답변 표까지 영어", _CS)


# ── 콘솔 밖 — 로그인 · 가입 · 비밀번호 · 오류 화면(3단계) ───────────────────────
#: /auth/login · /auth/signup · /auth/reset · /auth/magic-link — 제 문서를 통째로 그리는 화면 넷(사전 `auth` 하나를 같이 읽는다).
#: 문장은 템플릿이 `tx`로, 서버가 한국어로 만든 오류 · 안내 · 플래시 한 줄은 **화면에 낼 때** `trmsg`가 옮긴다 — 인증 코드는
#: 한 줄도 안 바뀐다(어떤 오류를 보이는지 · 어디로 보내는지 · 횟수 제한 그대로). 틀에 없는 문장은 지어내지 않고 작은 KO 표를 붙인다.
#: 데이터로 그려지는 자리는 없다(오류 갈래는 `tests/test_i18n_auth_errors.py`가 하나씩 그려서 잰다).
#: 로그인 화면이 부르는 JSON = 패스키 로그인 둘(사유 문장을 서버가 `tr`로 만든다 — 같은 주소를 한국어 화면이 부르면 한국어 그대로).
#: 섬 1 = 운영자 진단(`?diag=1` · 관리자 세션에서만 보이는 OAuth 설정 점검 — 오너 도구라 한국어).
_AUTH = ("auth", "market_names")
SCREENS["auth.login"] = _en(
    "3단계 — 로그인: 이메일 · 소셜 · 패스키 · 비밀번호 찾기 · 오류와 안내 한 줄까지 영어",
    _AUTH, apis=("/auth/passkey/login/options", "/auth/passkey/login/verify"), islands=1, no_data=True, outside=True)
SCREENS["auth.signup"] = _en(
    "3단계 — 회원가입: 이메일 · 소셜 가입 · 오류 한 줄까지 영어", _AUTH, islands=1, no_data=True, outside=True)
SCREENS["auth.reset"] = _en(
    "3단계 — 비밀번호 재설정 · 만들기(만료된 링크의 다시 요청 포함)까지 영어", _AUTH, no_data=True, outside=True)
SCREENS["magic_link.magic_link_request"] = _en(
    "3단계 — 메일로 로그인 링크 받기까지 영어", _AUTH, no_data=True, outside=True)
#: /auth/diagnostic-token/issue — 운영자 비상 진입 링크(오너 도구). 제 한국어 문서 그대로.
SCREENS["diagnostic_token.issue_token"] = _ko("운영자 비상 진입 — 한국어로 둔다(오너 도구)", "owner")
SCREENS["diagnostic_token.issue_token"]["shell"] = "ko"

#: 같은 화면을 다시 그려 돌려주는 주소 — 폼 제출(오류가 그 응답 안에 적힌다)과 메일 링크. 넘겨 보내기만 하는 주소
#: (로그아웃 · 소셜 콜백 · 메일 링크 로그인)는 적지 않는다: 그쪽이 남긴 한 줄은 도착한 화면이 낼 때 옮긴다.
SAME_SCREEN = {
    "auth.login_post": "auth.login",
    "auth.forgot": "auth.login",
    "auth.verify_email": "auth.login",
    "auth.verify_email_resend": "auth.login",
    "auth_mail_verify_email": "auth.login",
    "auth.reset_post": "auth.login",
    "auth_mail_reset": "auth.reset",
    "auth.signup_post": "auth.signup",
    "magic_link.magic_link_send": "magic_link.magic_link_request",
    # 자동 등록이 안 되는 마켓 화면 — 폼들(준비 · 직접 올렸어요 · 번호 고치기 · 기록 빼기 · 판매자 정보)이 같은 화면을 다시 그린다
    "seller_console.markets_hand_prepare": "seller_console.markets_connect_one",
    "seller_console.markets_hand_listed": "seller_console.markets_connect_one",
    "seller_console.markets_hand_fields": "seller_console.markets_connect_one",
    "seller_console.markets_hand_number": "seller_console.markets_connect_one",
    "seller_console.markets_hand_remove": "seller_console.markets_connect_one",
    # 등록 시트(자동 등록이 안 되는 마켓의 한 상품) — 같은 마켓 화면의 한 장이다(같은 사전 · 같은 언어)
    "seller_console.markets_hand_sheet": "seller_console.markets_connect_one",
    # 요금제 결제 콜백 — 직접 503 렌더 시 요금제 화면과 같은 영어 등록 · 사전을 따른다
    "seller_console.billing_success": "seller_console.billing_page",
    "seller_console.billing_fail": "seller_console.billing_page",
    # 문의 답변 폼 — 보통은 문의함으로 돌려보내지만, 문의 기록을 못 읽으면 그 자리에서 문의함의 장애 화면을 그린다
    "seller_console.cs_inbox_respond": "seller_console.cs_inbox",
    # 메뉴의 「고객 메시지」가 가리키는 옛 주소(/seller/cs/messaging) — 고객 메시지 화면으로 넘겨 보내기만 한다. 적지 않으면 메뉴가 영어 화면에 KO 표를 붙인다
    "seller_console.cs_messaging_alias": "seller_console.messaging",
}

#: 주소가 없는 화면 — 오류 화면 둘. 404 템플릿은 405도 그린다. /seller 아래에서는 콘솔 틀 안에, 그 밖에서는 바깥 틀에 그려진다.
#: JSON으로 답하는 오류(API 주소 · fetch)는 이 화면을 안 그리므로 그대로다.
PAGES: dict[str, dict] = {
    "errors.not_found": _en("3단계 — 없는 주소(404) · 바로 열 수 없는 주소(405) 화면", ("errors",), no_data=True, outside=True),
    "errors.server_error": _en("3단계 — 서버 오류(500) 화면", ("errors",), no_data=True, outside=True),
}


#: 값을 달고 JSON으로도 불리는 화면 주소들(`apis`에 「주소?이름=값」으로 적힌 줄의 주소) — `i18n.screen_endpoint`가 본다.
QUERY_APIS = frozenset(api.partition("?")[0] for _e in SCREENS.values() for api in _e.get("apis") or () if "?" in api)


def entry(endpoint: str | None) -> dict | None:
    return SCREENS.get(endpoint or "") or PAGES.get(endpoint or "")


def outside(endpoint: str | None) -> bool:
    """콘솔(/seller) 밖의 화면으로 **영어 등록**돼 있는가 — 로그인 · 가입 · 비밀번호 · 오류 화면."""
    e = entry(endpoint)
    return bool(e and e.get("status") == "en" and e.get("outside"))


def status(endpoint: str | None) -> str:
    """"en" 또는 "ko" — 등록이 없으면 "ko"."""
    e = entry(endpoint)
    return "en" if e and e.get("status") == "en" else "ko"


def kind(endpoint: str | None) -> str:
    e = SCREENS.get(endpoint or "")
    return (e or {}).get("kind", "") or ""


def shell(endpoint: str | None, args=None) -> str:
    """"ko" = 제 한국어 문서를 그리는 화면(껍데기도 한국어), "" = 공용 껍데기(영어 모드면 영어).

    args = 그 요청의 주소 값. 등록부가 「이 값이면 아직 한국어 칸」(`ko_query`)이라고 적은 주소도 "ko"다."""
    e = SCREENS.get(endpoint or "") or {}
    if e.get("shell"):
        return e["shell"]
    if args is not None:
        for key, values in (e.get("ko_query") or {}).items():
            try:
                if args.get(key) in values:
                    return "ko"
            except Exception:
                continue
    return ""


def catalogs(endpoint: str | None) -> list[str]:
    e = entry(endpoint)
    return list((e or {}).get("catalogs") or ())


def english_screens() -> list[str]:
    return sorted(ep for ep, e in SCREENS.items() if e.get("status") == "en")
