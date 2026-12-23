"""tests/test_responsive_smoke.py — 모바일 반응형 점검 (Phase 147)."""


def test_base_html_has_viewport_meta():
    """_base.html에 viewport 메타태그가 존재해야 한다."""
    with open("src/seller_console/templates/_base.html", encoding="utf-8") as f:
        content = f.read()
    assert 'name="viewport"' in content
    assert "width=device-width" in content


def test_base_html_has_manifest_link():
    """_base.html에 PWA manifest 링크가 존재해야 한다."""
    with open("src/seller_console/templates/_base.html", encoding="utf-8") as f:
        content = f.read()
    assert 'rel="manifest"' in content


def test_base_html_loads_shared_app_css():
    with open("src/seller_console/templates/_base.html", encoding="utf-8") as f:
        content = f.read()
    assert "static', filename='app.css'" in content


def test_base_html_has_hamburger_toggle():
    """_base.html에 모바일 메뉴 여는 버튼이 있어야 한다 — 순찰 122b-U1부터 상단 햄버거 대신 하단 탭바 「더보기」(bi-three-dots)."""
    # 오너 11-23 개정: 폰 메뉴 = 공용 셸 하단 탭 「더보기」(/seller/m?tab=more) — 사이드바 시트 대신 화면 하나
    with open("src/seller_console/templates/_base.html", encoding="utf-8") as f:
        content = f.read()
    with open("src/seller_console/templates/partials/m_shell.html", encoding="utf-8") as f:
        shell = f.read()
    assert "ms.tabbar(" in content
    assert "bi-three-dots" in shell and "/seller/m?tab=more" in shell


def test_base_html_has_drawer_sidebar():
    """사이드바가 모바일 drawer 클래스를 지원해야 한다."""
    with open("src/seller_console/templates/_base.html", encoding="utf-8") as f:
        content = f.read()
    assert "sidebarDrawer" in content


def test_seller_css_has_mobile_drawer():
    """seller.css에 모바일 drawer 스타일이 있어야 한다."""
    import re
    with open("src/seller_console/static/seller.css", encoding="utf-8") as f:
        content = f.read()
    assert ".sidebar.show" in content
    # 모바일 셸(m_shell.css)과 같은 경계 767.98px — 768px로 두면 정확히 768px 폭에서
    # 사이드바는 화면 밖, 모바일 상단바·탭바는 안 뜨는 「내비 0」 구간이 생긴다(다섯 폭 점검 12-24).
    assert re.search(r"max-width\s*:\s*767\.98px", content)
    assert not re.search(r"max-width\s*:\s*768px", content)
    assert re.search(r"min-width\s*:\s*768px", content) and "769px" not in content


def test_seller_css_has_min_touch_target():
    """버튼 최소 터치 영역 44px이 seller.css에 설정되어야 한다."""
    with open("src/seller_console/static/seller.css", encoding="utf-8") as f:
        content = f.read()
    assert "44px" in content


def test_seller_css_has_table_responsive():
    """table overflow-x:auto 래퍼가 seller.css에 있어야 한다."""
    with open("src/seller_console/static/seller.css", encoding="utf-8") as f:
        content = f.read()
    assert "overflow-x" in content


def test_base_html_has_service_worker_registration():
    """_base.html에 Service Worker 등록 스크립트가 있어야 한다."""
    with open("src/seller_console/templates/_base.html", encoding="utf-8") as f:
        content = f.read()
    assert "serviceWorker" in content
    assert "register" in content


def test_seller_page_renders_with_test_client():
    """셀러 콘솔 페이지가 정상적으로 렌더링되어야 한다."""
    from src.order_webhook import app
    with app.test_client() as client:
        resp = client.get("/seller/dashboard")
        # 리다이렉트이거나 200 OK 모두 허용
        assert resp.status_code in (200, 302, 301)


def test_me_notifications_route_exists():
    """푸시 알림 설정 페이지 라우트가 등록되어야 한다."""
    from src.order_webhook import app
    assert "seller_console.me_notifications" in app.view_functions


def test_inventory_omni_route_exists():
    """옴니채널 재고 라우트가 등록되어야 한다."""
    from src.order_webhook import app
    assert "seller_console.inventory_omni" in app.view_functions
