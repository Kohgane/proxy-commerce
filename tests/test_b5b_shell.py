import re

import pytest


@pytest.fixture
def client():
    from src.order_webhook import app
    return app.test_client()


@pytest.mark.parametrize("path,title", [
    ("settings", "기본 등록 마켓"),
    ("settings/shipping", "배송 설정"),
    ("settings/ship-route", "발주 경로 기본값"),
    ("settings/naver-notice", "네이버 상품정보제공고시"),
    ("guide/iphone", "아이폰으로 상품 담기"),
])
def test_settings_keep_console_and_phone_back_link(client, path, title):
    response = client.get("/seller/" + path)
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert 'data-role="nav-tree"' in html
    assert 'data-role="m-back" data-fallback="/seller/m?tab=more"' in html
    assert f'data-role="m-title">{title}</h1>' in html
    assert "SHIPPING_RATE_" not in html and "SHIPPING_VOL_" not in html
    if path == "settings":
        assert 'href="/seller/settings/shipping">배송 설정' in html.split('data-role="market-settings"')[1]


def test_menu_labels_distinguish_destinations(client, monkeypatch):
    from types import SimpleNamespace
    from src.auth import user_store
    from src.seller_console import billing_store
    store = SimpleNamespace(find_by_id=lambda uid: {"name": "테스트", "role": "seller"})
    monkeypatch.setattr(user_store, "get_store", lambda: store)
    monkeypatch.setattr(billing_store, "get_account", lambda sid: {"plan": "free", "token_balance": 17})
    with client.session_transaction() as session:
        session["user_id"] = "settings-test"
    html = client.get("/seller/me").get_data(as_text=True)
    for path, name in (("sourcing", "AI 소싱·등록"), ("listing/ai-create", "AI 상품 설명 작성"),
                       ("notifications", "텔레그램·이메일 알림"), ("me/notifications", "기기 알림 설정"),
                       ("me", "내 정보")):
        assert re.search(f'href="/seller/{path}"[^>]*><span>{name}</span>', html)
    assert 'href="/seller/settings">기본 등록 마켓' in html
    balance = html.split('data-role="balance-link">')[1].split("</a>")[0]
    assert "남은 충전량" in balance and ">17<" in balance
    assert 'href="/seller/billing" class="text-decoration-none" data-role="balance-link"' in html
    assert 'href="/seller/me/tokens">연결 키 관리' in html


def test_key_issuance_wraps_and_has_labels(client):
    html = client.get("/seller/me/tokens").get_data(as_text=True)
    assert 'data-role="m-title">연결 키 관리' in html
    assert 'flex-wrap gap-2 mb-2' in html and 'flex-shrink-0 text-nowrap' in html
    assert "새 연결 키 발급" in html
    assert 'for="expiresDays"' in html and 'aria-label="발급된 연결 키"' in html


def test_global_search_covers_collected_items_and_links_orders(client):
    html = client.get("/seller/settings").get_data(as_text=True)
    forms = re.findall(r'<form [^>]*role="search".*?</form>', html, re.S)
    assert len(forms) == 2
    for form in forms:
        assert 'action="/seller/collect/history" method="get"' in form
        assert 'name="q" type="search"' in form and 'name="days" value="3650"' in form
        assert 'href="/seller/orders">주문에서 찾기' in form


@pytest.mark.parametrize("path", ["/missing-b5b", "/seller/missing-b5b"])
def test_missing_page_has_safe_navigation(client, path):
    response = client.get(path)
    assert response.status_code == 404
    html = response.get_data(as_text=True)
    assert ('data-role="nav-tree"' in html) == path.startswith("/seller/")
    panel = html.split('data-role="page-missing">')[1].split("</section>")[0]
    assert panel.count("<a ") == 2 and "홈으로" in panel and "도움말" in panel
    for name in ("관리자 패널", "API 문서", "시스템 상태", "OAuth 로그인", "비상 진입"):
        assert name not in html


@pytest.mark.parametrize("path", ["/auth/reset", "/auth/reset?token=%20", "/mail/reset"])
def test_reset_without_token_can_request_another_link(client, path):
    html = client.get(path).get_data(as_text=True)
    assert "링크가 만료됐어요" in html and 'action="/auth/forgot"' in html
    assert 'name="email"' in html and 'name="password"' not in html
    valid = client.get("/auth/reset?token=example").get_data(as_text=True)
    assert 'action="/auth/reset"' in valid and 'name="password"' in valid
    assert 'action="/auth/forgot"' not in valid


def test_service_settings_show_human_names_and_no_credentials(client, monkeypatch):
    from src.seller_console import views
    monkeypatch.setattr(views, "_is_admin_user", lambda: True)
    html = client.get("/seller/api-status").get_data(as_text=True)
    assert 'data-role="service-group"' in html
    for name in ("고객 응대", "도매", "광고", "정기 구독", "설정됨", "미설정"):
        assert name in html
    for internal in ("GitHub Secrets", "Render Dashboard", "Manual Deploy", "JSON 보기", "cs_bot",
                     "TOSS_SECRET_KEY", "Phase 154", "이름을 확인할 수 없는 서비스"):
        assert internal not in html


def test_guides_and_notifications_use_plain_language(client):
    guide = client.get("/seller/guide/sources").get_data(as_text=True)
    guide = re.sub(r"<script.*?</script>", "", guide, flags=re.S)
    for term in ("제네릭", "하네스", "스냅샷", "어댑터", "폴백"):
        assert term not in guide
    assert "원본과 일치하는지" in guide and "소싱처 관리" in guide
    html = client.get("/seller/notifications").get_data(as_text=True)
    assert "텔레그램·이메일 알림 설정" in html and "기기 알림 설정" in html
    assert "바로 받아보세요" not in html
