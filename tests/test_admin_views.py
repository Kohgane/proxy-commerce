"""tests/test_admin_views.py — 관리자 패널 뷰 테스트.

Phase 25: Frontend Admin Panel
Phase 124: HTML escape 검증 + Bootstrap CDN 로드 확인
"""

import pytest
from flask import Flask


@pytest.fixture
def admin_app(mock_env):
    """관리자 Blueprint가 등록된 Flask 테스트 앱."""
    from src.dashboard.admin_views import admin_panel_bp

    app = Flask(__name__)
    app.config["TESTING"] = True
    app.secret_key = "test-secret"   # session_transaction(admin 세션)용
    app.register_blueprint(admin_panel_bp)
    return app


@pytest.fixture
def client(admin_app):
    c = admin_app.test_client()
    # v13 P0: /admin/* 는 admin 전용 게이트 → 테스트는 admin 세션으로 접근.
    with c.session_transaction() as sess:
        sess["user_id"] = "admin1"
        sess["user_role"] = "admin"
        sess["user_email"] = "admin@example.com"
    return c


@pytest.mark.parametrize("path,target", [
    ("/admin/", "/seller/dashboard"), ("/admin/products", "/seller/catalog"),
    ("/admin/orders", "/seller/orders"), ("/admin/inventory", "/seller/inventory/reorder"),
])
def test_admin_redirects_to_seller(client, path, target):
    response = client.get(path)
    assert response.status_code == 302 and response.location == target
    assert "card-stat" not in response.get_data(as_text=True)


@pytest.mark.parametrize("path", ["/admin/", "/admin/products", "/admin/orders", "/admin/inventory"])
def test_admin_gate_precedes_redirect(admin_app, path):
    client = admin_app.test_client()
    assert client.get(path).location == "/auth/login?next=" + path
    with client.session_transaction() as sess:
        sess.update(user_id="ordinary", user_role="user")
    assert client.get(path).status_code == 403


def test_admin_shell_still_renders_vendor_assets(client):
    body = client.get("/admin/users").get_data(as_text=True)
    assert "/static/vendor/bootstrap-5.3.3/" in body and "jsdelivr.net" not in body
    assert "&lt;div" not in body and "</html>" in body
