from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.ai_listing import multi_publisher as ai
from src.pipeline.register_pipe import register_source_rows
from src.seller_console import registration_attempt as attempts
from src.seller_console.upload_dispatcher import UploadDispatcher
from src.uploaders.create_result import unknown


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    state = {}

    def update(key, fn):
        state[key] = fn(state.get(key, {}))
        return state[key]

    monkeypatch.setattr(attempts, "state_update", update)


def test_ai_unknown(monkeypatch):
    monkeypatch.setattr(ai, "_build_dispatch_product", lambda job: {})
    result = SimpleNamespace(success=False, queued=False, message="unknown",
                             hint="", error_code=attempts.UNKNOWN)
    send = Mock(return_value=SimpleNamespace(results=[result]))
    monkeypatch.setattr(UploadDispatcher, "dispatch", send)

    def run(seller="one", market="coupang", checks=None):
        job = ai.PublishJob("draft", market, {"_seller_id": seller, "_registration_checks": checks})
        return ai._publish_to_market(job)

    assert not run().retryable
    blocked = run()
    assert blocked.status == "failed" and not blocked.retryable
    assert send.call_count == 1
    run("two")
    run(market="smartstore")
    run(checks=blocked.registration_checks)
    run(checks=blocked.registration_checks)
    assert send.call_count == 4


def pipe(send, account="shop", market="coupang", **kwargs):
    rows = [{"url": "https://www.amazon.com/dp/B0AAAAAAA1", "sale_krw": 50000}]
    return register_source_rows(rows, dispatch_fn=send, market=market, account=account,
                                approved=True, enrich_fn=lambda r: {"images": ["a"]}, **kwargs)["results"][0]


@pytest.mark.parametrize("response", [unknown(), {}, {"success": True}])
def test_pipe_unknown(response):
    send = Mock(return_value=response)
    assert not pipe(send)["registered"]
    checks = pipe(send)["registration_checks"]
    assert send.call_count == 1
    pipe(send, account="other")
    pipe(send, market="smartstore")
    pipe(send, registration_checks=checks)
    pipe(send, registration_checks=checks)
    assert send.call_count == 4


def test_registry_failure():
    send = Mock(return_value={"success": True, "product_id": "123"})
    fail = Mock(side_effect=RuntimeError("offline"))
    assert not pipe(send, lookup_fn=fail)["registered"]
    send.assert_not_called()
    assert pipe(send, record_fn=fail)["registered"]
    known = pipe(send)
    assert known["duplicate"] and known["product_id"] == "123"
    assert not known["registration_checks"]
    assert send.call_count == 1


def test_exception_recovery_is_single_use():
    send = Mock(side_effect=[TimeoutError(), {"success": True, "product_id": "123"}])
    checks = pipe(send)["registration_checks"]
    assert not pipe(send, account="other", registration_checks=checks)["registered"]
    assert pipe(send, registration_checks=checks)["registered"]
    assert not pipe(send, registration_checks=checks)["registered"]
    assert send.call_count == 2


def test_invalid_confirmation_never_dispatches(monkeypatch):
    from flask import session
    from src.order_webhook import app
    from src.ai_listing import routes
    from src.seller_console import views

    monkeypatch.setattr(routes, "_ENABLED", True)
    monkeypatch.setattr(views, "_check_auth", lambda: True)
    monkeypatch.setattr(views, "_viewer_shared", lambda: True)
    monkeypatch.setattr(views, "build_review_for_urls", lambda *_: pytest.fail("unexpected lookup"))
    with app.test_request_context(method="POST", data={
        "urls": "https://shop.test/one", "confirm_duplicate": "1", "registration_checks": "{bad"
    }):
        assert views.sourcing_register_pipe_register()[1] == 400
    with app.test_request_context(method="POST", json={
        "markets": ["coupang", "smartstore"], "confirm_duplicate": True,
        "registration_checks": {"coupang": "test"}
    }):
        session["user_id"] = "one"
        assert routes.api_publish()[1] == 400
