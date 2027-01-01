"""L1(오너 2026-10-05) — 공개 론칭 페이지: 랜딩 · /pricing · /terms · /privacy · /contact · 공통 푸터.

카카오쇼핑(톡스토어)·ESM 심사자가 로그인 없이 서비스를 확인한다. 로그인 세션이면 / 는 기존처럼 콘솔.
"""
from __future__ import annotations

import pytest


@pytest.fixture()
def client():
    from src.order_webhook import app
    from src.public_site import stats
    stats.reset()
    return app.test_client()


def _h(c, path):
    r = c.get(path)
    return r.status_code, r.get_data(as_text=True)


def test_root_anonymous_is_landing_with_l1_sections(client):
    code, h = _h(client, "/")
    assert code == 200 and 'data-role="l1-summary"' in h and "해외 상품 링크 하나로" in h
    assert 'data-role="l1-stats"' in h and 'data-role="l1-shots"' in h and h.count("/public-static/l1/shot-") == 3   # 목록(PC) · 목록(폰) · 편집
    assert 'data-role="cta-signup"' in h and 'href="/auth/signup"' in h and 'href="/contact"' in h
    for m in ("쿠팡", "네이버 스마트스토어", "Shopify", "WooCommerce"):
        assert f'data-role="market-live">{m}<' in h
    for m in ("11번가", "롯데온"):
        assert f'data-role="market-soon">{m} <span>준비 중</span>' in h
    for m in ("지마켓·옥션(ESM)", "카카오 톡스토어"):                  # 마켓 승인 전에는 자동 등록 불가 — 「준비 중」과 다른 말
        assert f'data-role="market-soon">{m} <span>마켓 승인 필요</span>' in h
    assert 'data-role="l1-need-api"' in h and "아직 지원하지 않습니다" in h
    # 지금 되는 것 = 상품 등록까지(주문 가져오기·송장 전송은 오너 계정만 — 공개 문장이 그 이상을 약속하지 않는다)
    assert 'data-role="l1-scope"' in h and "지금은 상품 등록과 쿠팡·스마트스토어 주문 가져오기까지 됩니다" in h and "송장 전송은 준비 중" in h
    assert "한 곳에서 처리" not in h and "쿠팡·스마트스토어 주문 확인 · 송장은 판매자센터에서" in h
    assert 'data-role="site-footer"' in h and "사업자등록번호 217-21-25749" in h and "대표 고우진" in h
    # 가짜 KPI 목업(총 수집 128 · 오늘 12) 제거 — 숫자는 DB 실측만
    assert '<div class="v">128</div>' not in h and "Amazon" not in h


def test_root_logged_in_goes_to_console(client):
    with client.session_transaction() as s:
        s["user_id"] = "seller-l1"
    r = client.get("/")
    assert r.status_code == 302 and r.headers["Location"].endswith("/seller/")


@pytest.mark.parametrize("path,marker", [("/pricing", "public-pricing"), ("/terms", "public-terms"),
                                         ("/privacy", "public-privacy"), ("/contact", "public-contact")])
def test_public_pages_200_with_footer(client, path, marker):
    code, h = _h(client, path)
    assert code == 200 and f'data-role="{marker}"' in h and "사업자등록번호 217-21-25749" in h
    assert "noindex" not in h and 'data-role="legal-version"' in h


def test_footer_hides_empty_env_and_shows_set_env(client, monkeypatch):
    for k in ("BIZ_MAILORDER_NO", "BIZ_ADDRESS", "CONTACT_EMAIL", "LEGAL_OWNER_EMAIL"):
        monkeypatch.delenv(k, raising=False)
    _c, h = _h(client, "/terms")
    assert 'data-role="biz-mailorder"' not in h and "통신판매업신고번호" not in h
    assert 'data-role="biz-address"' not in h and 'data-role="biz-email"' not in h and "BIZ_" not in h
    monkeypatch.setenv("BIZ_MAILORDER_NO", "2026-서울강남-01234")
    monkeypatch.setenv("BIZ_ADDRESS", "서울특별시 어딘가 1")
    monkeypatch.setenv("CONTACT_EMAIL", "help@example.com")
    _c, h = _h(client, "/terms")
    assert "통신판매업신고번호 2026-서울강남-01234" in h and "주소 서울특별시 어딘가 1" in h and "mailto:help@example.com" in h


def test_stats_are_real_counts(client):
    from src.public_site import stats
    from src.seller_console import collect_history_store as S
    from src.db import market_registrations_pg as R
    stats.reset()
    before = stats.live()
    S.append(source="share_text", url="https://item.taobao.com/item.htm?id=1", seller_id="l1-stats", title="x",
             price="", currency="", extra={})
    stats.reset()
    after = stats.live()
    assert after["collected"] == before["collected"] + 1
    assert after["registered"] == sum(1 for r in R._MEM.values() if r.get("status") != "rejected")
    assert after["markets"] is None                         # 인메모리(개발)는 모름 → 화면 「—」(0으로 꾸미지 않음)
    _c, h = _h(client, "/")
    assert f'data-role="stat-collected">{after["collected"]:,}<' in h and 'data-role="stat-markets">—<' in h


def test_stats_failure_shows_dash(client, monkeypatch):
    from src.public_site import stats
    monkeypatch.setattr(stats, "_collected", lambda: (_ for _ in ()).throw(RuntimeError("db down")))
    stats.reset()
    _c, h = _h(client, "/")
    assert 'data-role="stat-collected">—<' in h


def test_terms_skeleton(client):
    _c, h = _h(client, "/terms")
    for must in ("제1조 서비스", "상품 등록 · 등록한 상품의 수정 · 주문 조회", "셀러가 검수 화면에서 확인하고 결정",
                 "타인의 마켓 API 키", "지식재산권을 침해하는 상품", "무료(Free) 플랜을 다음 사용 한도 안에서 요금 없이", "적용 30일 전",
                 "해지", "데이터", "마켓의 정책·카테고리·API 규격이 바뀌어", "API의 장애", "대한민국 법"):
        assert must in h, must


def test_terms_fee_clause_states_the_enforced_free_limits(client, monkeypatch):
    """제5조는 집행되는 Free 한도(`billing_store.PLANS`)를 그대로 적는다 — 「전 기능이 무료」는 한도 집행과 어긋났다."""
    from src.seller_console.billing_store import PLANS
    h = _h(client, "/terms")[1]
    assert "전 기능이 무료" not in h
    lim = PLANS["free"]["limits"]
    assert f"월 수집 {lim['collect']:,}건 · 번역 누적 {lim['translate']:,}회 · 사전검증 월 {lim['precheck']:,}회" in h
    monkeypatch.setitem(PLANS["free"]["limits"], "collect", 1234)
    assert "월 수집 1,234건" in _h(client, "/terms")[1]
    assert "사용 한도" in _h(client, "/terms.txt")[1] and "베타 무료," not in _h(client, "/terms.txt")[1]


def test_landing_scope_in_english(client):
    h = _h(client, "/?lang=en")[1]
    assert "Listing works today, and you can pull in your Coupang and SmartStore orders. Tracking-number upload is coming" in h
    assert "Handle in one place" not in h and "View Coupang and SmartStore orders · tracking in the seller center" in h
    assert "Kakao TalkStore <span>needs the market&#39;s API approval</span>" in h and "11st <span>coming</span>" in h


def test_pricing_says_free_beta_and_listing_only(client, monkeypatch):
    for k in ("TOSS_CLIENT_KEY", "TOSS_SECRET_KEY"):
        monkeypatch.delenv(k, raising=False)
    h = _h(client, "/pricing")[1]
    assert "지금은 무료로 쓸 수 있어요" in h and "결제는 아직 열지 않았고" in h
    assert 'data-role="orders-scope"' in h and "주문 가져오기 · 송장 전송" in h and "송장 전송은 준비 중 (모든 플랜)" in h
    en = _h(client, "/pricing?lang=en")[1]
    assert "The service is free for now." in en and "Order sync · tracking upload" in en and "tracking upload is coming (all plans)" in en
    monkeypatch.setenv("TOSS_CLIENT_KEY", "test_ck_sample")                      # 결제가 열리면 「아직 열지 않았다」고 하지 않는다
    monkeypatch.setenv("TOSS_SECRET_KEY", "test_sk_sample")
    h = _h(client, "/pricing")[1]
    assert "지금은 무료로 쓸 수 있어요" not in h and "무료 플랜으로 시작할 수 있어요" in h
    en = _h(client, "/pricing?lang=en")[1]                                # 결제가 열린 영어 화면의 첫 줄도 영어
    assert "You can start on the Free plan." in en and "무료 플랜으로" not in en


def test_pricing_in_english_is_english_all_the_way(client, monkeypatch):
    """영어 /pricing 본문(제목 · 표 · 값 · 안내 · 버튼)에 한글이 남지 않는다 — 한국어 화면의 글자는 그대로."""
    import re
    for k in ("TOSS_CLIENT_KEY", "TOSS_SECRET_KEY"):
        monkeypatch.delenv(k, raising=False)
    en = _h(client, "/pricing?lang=en")[1]
    body = re.sub(r"<[^>]+>", " ", en[en.index('class="kick"'):en.index("<footer")])
    assert not re.search(r"[가-힣]", body), re.findall(r"[가-힣]+", body)
    for word in ("Monthly price", "₩19,000", "₩49,000", "Unlimited", "Markets you can list on",
                 "Coupang · Naver SmartStore · Shopify · WooCommerce", "Start free"):
        assert word in body, word
    assert 'data-role="free-items">30<' in en
    ko = _h(client, "/pricing")[1]
    for word in ("<h1>플랜</h1>", "<th>구분</th>", "<th>월 요금</th>", "<th>월 수집</th>", "<th>등록 가능한 마켓</th>",
                 "쿠팡 · 네이버 스마트스토어 · Shopify · WooCommerce", "수집과 사전검증은 매월, 번역은 누적 사용량을 기준으로 해요.",
                 '>무료로 시작</a><a class="pub-btn ghost" href="/contact">문의</a>'):
        assert word in ko, word


def test_orders_screen_tells_other_sellers_listing_only(monkeypatch):
    """오너·공유가 아닌 셀러의 주문 화면 맨 위: 지금은 등록까지 — 오너·공유 계정 화면에는 그 줄이 없다."""
    from src.order_webhook import app
    monkeypatch.setenv("FAMILY_EMAILS", "mom@example.com")
    monkeypatch.setenv("ADMIN_EMAILS", "owner@example.com")
    monkeypatch.setenv("ADMIN_USER_IDS", "owner-1")

    def _page(uid, email):
        c = app.test_client()
        with c.session_transaction() as s:
            s["user_id"], s["user_email"], s["user_role"] = uid, email, "seller"
        r = c.get("/seller/orders")
        assert r.status_code == 200
        return r.get_data(as_text=True)

    other = _page("l1-stranger", "l1-stranger@example.com")
    assert 'data-role="orders-listing-only"' in other and "마켓을 연결하면 내 주문을 볼 수 있어요" in other
    assert "송장 전송은 준비 중" in other and 'id="ordersSyncButton"' not in other
    shared = _page("mom-1", "mom@example.com")
    assert 'data-role="orders-listing-only"' not in shared and 'id="ordersSyncButton"' in shared
    owner = _page("owner-1", "owner@example.com")
    assert 'data-role="orders-listing-only"' not in owner and 'id="ordersSyncButton"' in owner


def test_privacy_lists_google_sheets_in_both_languages(client):
    ko, en = _h(client, "/privacy")[1], _h(client, "/privacy?lang=en")[1]
    assert "<td>Google(Google Sheets)</td>" in ko and "2026-12-24 보완" in ko
    assert "<td>Google (Google Sheets)</td>" in en and "Updated 2026-12-24" in en
    assert "Google Sheets" in _h(client, "/privacy.txt")[1]


def test_footer_has_no_invented_phone_or_hosting_slot(client):
    """고객센터 전화·호스팅 제공자 값은 설정에 아직 없다 — 지어낸 값도 빈 칸도 내지 않는다."""
    h = _h(client, "/terms")[1]
    foot = h[h.index('data-role="site-footer"'):]
    assert "전화" not in foot and "호스팅" not in foot


def test_privacy_skeleton(client):
    _c, h = _h(client, "/privacy")
    for must in ("이메일", "마켓 API 키", "상품 데이터", "구매자 정보", "암호화해 저장하고 평문으로 저장하지 않습니다",
                 "구매자 원본 정보는 저장하지 않습니다", "마켓 API 호출", "파파고", "DeepL", "Azure", "OpenAI",
                 "텐센트 클라우드", "Cloudinary", "온바운드", "싱가포르", "중국", "보유기간", "파기",
                 "열람·정정·삭제", "개인정보 보호책임자: <strong>고우진</strong>"):
        assert must in h, must


def test_effective_date_and_version_env(client, monkeypatch):
    monkeypatch.setenv("LEGAL_EFFECTIVE_DATE", "2026-11-01")
    monkeypatch.setenv("LEGAL_VERSION", "v1.1")
    _c, h = _h(client, "/privacy")
    assert "v1.1 · 시행일 2026-11-01" in h and "약관·개인정보처리방침 v1.1 (시행 2026-11-01)" in h
    _c, t = _h(client, "/privacy.txt")
    assert "v1.1" in t and "2026-11-01" in t


def test_pricing_uses_enforced_limits(client, monkeypatch):
    from src.seller_console.billing_store import PLANS
    monkeypatch.setenv("PLAN_FREE_MONTHLY_ITEMS", "250")
    h = _h(client, "/pricing")[1]
    assert 'data-role="free-items">30건' in h and '250건' not in h
    assert 'data-role="pro-price">49,000원' in h and "19,000원" in h
    assert "20회" in h and "10회" in h and "무제한" in h
    assert "결제하기" not in h and "toss" not in h.lower()
    monkeypatch.setitem(PLANS["free"]["limits"], "collect", 1234)
    assert 'data-role="free-items">1,234건' in _h(client, "/pricing")[1]


def test_contact_email_and_telegram(client, monkeypatch):
    for k in ("CONTACT_EMAIL", "LEGAL_OWNER_EMAIL", "CONTACT_TELEGRAM_URL"):
        monkeypatch.delenv(k, raising=False)
    _c, h = _h(client, "/contact")
    assert 'data-role="contact-none"' in h and "<form" not in h
    assert 'href="/seller/guide/business">도움말' in h and "고객센터 연락처는 아직 등록되지 않았어요" in h
    assert "도움말에서 문의" not in h and "아래 고객센터" not in h
    monkeypatch.setenv("CONTACT_EMAIL", "help@example.com")
    monkeypatch.setenv("CONTACT_TELEGRAM_URL", "https://t.me/gogabridj_bot")
    _c, h = _h(client, "/contact")
    assert 'data-role="contact-email"' in h and "mailto:help@example.com" in h
    assert 'href="https://t.me/gogabridj_bot"' in h and "<form" not in h
    monkeypatch.setenv("CONTACT_TELEGRAM_URL", "javascript:alert(1)")              # t.me 링크만
    assert 'data-role="contact-telegram"' not in _h(client, "/contact")[1]


def test_console_footer_and_service_info(client):
    with client.session_transaction() as s:
        s["user_id"] = "seller-l1"
        s["email"] = "seller@example.com"
    _c, h = _h(client, "/seller/me")
    assert 'data-role="site-footer"' in h and "사업자등록번호 217-21-25749" in h
    assert 'data-role="service-info"' in h and 'href="/terms"' in h and 'href="/pricing"' in h


def test_landing_shots_are_served(client):
    for name in ("shot-products", "shot-mobile", "shot-editor"):
        r = client.get(f"/public-static/l1/{name}.webp")
        assert r.status_code == 200 and r.data[:4] == b"RIFF" and r.data[8:12] == b"WEBP"
