"""tests/test_me_notifications_route.py — /seller/me/notifications 라우트 hotfix 테스트 (Phase 148).

Phase 147에서 /seller/me/notifications 라우트를 정의했으나,
사이드바 매트릭스 테스트가 이를 누락했던 회귀를 방지한다.
"""
from __future__ import annotations

import os
import pytest


@pytest.fixture(scope="module")
def app():
    os.environ.setdefault("TESTING", "1")
    os.environ.setdefault("SECRET_KEY", "test-secret")
    import src.order_webhook as wh
    wh.app.config["TESTING"] = True
    return wh.app


@pytest.fixture(scope="module")
def client(app):
    with app.test_client() as c:
        yield c


def test_me_notifications_route_registered(app):
    """/seller/me/notifications 엔드포인트가 Flask에 등록되어야 한다."""
    assert "seller_console.me_notifications" in app.view_functions, (
        "/seller/me/notifications (seller_console.me_notifications) 라우트가 등록되지 않았습니다"
    )


def test_me_notifications_route_not_404(client):
    """/seller/me/notifications 경로가 404를 반환하지 않아야 한다."""
    resp = client.get("/seller/me/notifications")
    assert resp.status_code != 404, (
        f"/seller/me/notifications이 404를 반환합니다 (status={resp.status_code})"
    )


def test_me_notifications_subscribe_route_registered(app):
    """/seller/me/notifications/subscribe POST 엔드포인트가 등록되어야 한다."""
    assert "seller_console.me_notifications_subscribe" in app.view_functions


def test_me_notifications_unsubscribe_route_registered(app):
    """/seller/me/notifications/unsubscribe POST 엔드포인트가 등록되어야 한다."""
    assert "seller_console.me_notifications_unsubscribe" in app.view_functions


def test_one_notification_entry_in_shared_nav():
    from src.seller_console.nav import tree
    for path in ("/seller/notifications", "/seller/me/notifications"):
        for is_app in (True, False):
            links = [item for group in tree(path, is_app=is_app) for item in group["items"]
                     if item["href"].endswith("/notifications")]
            assert len(links) == 1
            assert links[0]["active"] and links[0]["href"] == "/seller/notifications"


def test_me_notifications_subscribe_returns_json(client):
    """subscribe API가 JSON을 반환해야 한다."""
    resp = client.post(
        "/seller/me/notifications/subscribe",
        json={"subscription": {"endpoint": "", "keys": {}}},
    )
    data = resp.get_json()
    assert data is not None
    assert "ok" in data


def test_me_notifications_test_returns_json(client):
    """test API가 JSON을 반환해야 한다."""
    resp = client.post("/seller/me/notifications/test")
    assert resp.content_type.startswith("application/json")


@pytest.mark.parametrize("path", ["/seller/notifications", "/seller/me/notifications"])
@pytest.mark.parametrize("configured", [True, False])
def test_notification_settings_only_show_available_controls(client, monkeypatch, path, configured):
    from bs4 import BeautifulSoup
    from src.notifications import web_push
    from src.utils import env_catalog

    monkeypatch.setattr("src.seller_console.views._is_admin_user", lambda: True)
    monkeypatch.setattr(web_push, "vapid_configured", lambda: configured)
    monkeypatch.setattr(web_push, "get_vapid_public_key", lambda: "AQID")
    monkeypatch.setattr(env_catalog, "is_active", lambda name: configured)
    response = client.get(path)
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    page = BeautifulSoup(html, "html.parser")
    assert "새 주문 알림은 아직 연결 전이에요" in page.get_text()
    assert "텔레그램 알림" in page.get_text()
    assert bool(page.select_one("#btnTestTelegram")) == configured
    assert bool(page.select_one("#subscribeBtn")) == configured
    assert page.select_one("#unsubscribeBtn") is not None
    assert "off.hidden = !sub" in html and "manager.getSubscription()" in html
    if not configured:
        assert "브라우저 알림 서비스가 아직 연결되지 않았어요" in page.get_text()
    for token in ("cat_order", "cat_cs", "cat_shipping", "cat_ads", "categoryForm",
                  "WEB_PUSH_VAPID", "VAPID", "Phase 147", "현재 구독자", "이메일 알림", "🔔"):
        assert token not in html


@pytest.fixture
def push_store(monkeypatch, tmp_path):
    from src.notifications import web_push
    store = web_push.PushSubscriptionStore(str(tmp_path / "browser.jsonl"))
    monkeypatch.setattr(web_push, "PushSubscriptionStore", lambda: store)
    monkeypatch.setattr(web_push, "vapid_configured", lambda: True)
    return store


PUSH = "/seller/me/notifications/"
SUB = {"endpoint": "https://example.test/device", "keys": {"p256dh": "test", "auth": "test"}}


def test_subscription_tracks_device_and_owner(flask_client, push_store, monkeypatch):
    from src.notifications import web_push
    c = flask_client
    with c.session_transaction() as session:
        session["user_id"] = "seller-a"
    device = {"endpoint": SUB["endpoint"]}
    assert not c.post(PUSH + "status", json=device).get_json()["subscribed"]
    assert c.post(PUSH + "subscribe", json={"subscription": SUB}).get_json()["ok"]
    assert c.post(PUSH + "status", json=device).get_json()["subscribed"]
    with c.session_transaction() as session:
        session["user_id"] = "seller-b"
    for action in ("status", "subscribe", "unsubscribe"):
        assert c.post(PUSH + action, json=SUB).status_code == 409
    assert len(push_store.list_for_user("seller-a")) == 1
    with c.session_transaction() as session:
        session["user_id"] = "seller-a"
    monkeypatch.setattr(web_push, "vapid_configured", lambda: False)
    assert c.post(PUSH + "unsubscribe", json=device).get_json()["ok"]
    assert not push_store.list_all()
    assert c.post(PUSH + "subscribe", json=SUB).status_code == 503
    assert c.post(PUSH + "test").get_json()["ok"] is False


def test_subscription_does_not_claim_failed_writes(flask_client, push_store, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(push_store, "_save_all", lambda items: None)
        assert flask_client.post(PUSH + "subscribe", json=SUB).status_code == 503
    assert flask_client.post(PUSH + "subscribe", json=SUB).get_json()["ok"]
    monkeypatch.setattr(push_store, "_save_all", lambda items: None)
    assert flask_client.post(PUSH + "unsubscribe", json=SUB).status_code == 503


def test_push_settings_and_actions_require_login(flask_client, monkeypatch):
    from src.seller_console import views
    monkeypatch.setattr(views, "_AUTH_ENABLED", True)
    assert flask_client.get(PUSH.rstrip("/")).status_code == 302
    for action in ("status", "subscribe", "unsubscribe", "test"):
        assert flask_client.post(PUSH + action, json=SUB).status_code == 401


@pytest.mark.parametrize("admin", [False, True])
def test_shared_telegram_test_is_admin_only(client, monkeypatch, admin):
    from unittest.mock import Mock
    send = Mock(return_value=True)
    monkeypatch.setattr("src.seller_console.views._check_auth", lambda: True)
    monkeypatch.setattr("src.seller_console.views._is_admin_user", lambda: admin)
    monkeypatch.setattr("src.utils.env_catalog.is_active", lambda name: True)
    monkeypatch.setattr("src.notifications.telegram.send_telegram", send)
    html = client.get("/seller/notifications").get_data(as_text=True)
    assert ('id="btnTestTelegram"' in html) == admin
    response = client.post("/seller/notifications/test")
    assert response.status_code == (200 if admin else 403)
    assert send.call_count == int(admin)
