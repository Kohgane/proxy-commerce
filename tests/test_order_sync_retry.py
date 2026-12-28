"""Retry only the failed seller order sources, without changing the healthy schedule."""
from datetime import timedelta

import pytest

from tests.test_seller_auto_sync import auto, orders_mem, env, seller, saved, market  # noqa: F401
from tests.test_seller_own_orders import NAVER
from tests.test_order_sync_wait import clock, load_orders, page  # noqa: F401
from tests.test_z7_orders_scope import _client

URL = "/seller/orders/sync/failed"


@pytest.fixture
def receipt(orders_mem, seller, saved, market, clock, auto):
    saved["seller-7"]["smartstore"] = dict(NAVER)
    market["fail"] = {"coupang"}
    data = seller.post("/seller/orders/sync").json
    assert data["sync_failures"] == ["coupang"]
    market["calls"].clear()
    return {"retry_token": data["sync_retry_token"]}


def test_targeted_retry_and_cooldown(receipt, seller, market, clock, auto):
    assert seller.post(URL, json=receipt).status_code == 429
    clock.value += timedelta(seconds=61)
    market["fail"].clear()
    data = seller.post(URL, json=receipt).json
    assert data["ok"] and data["sync_failures"] == []
    assert list(data["results"]) == ["coupang · 내 가게"]
    assert "실패 마켓만 재조회" in auto.last_sync_label("seller-7")
    clock.value += timedelta(seconds=61)
    assert seller.post(URL, json=receipt).status_code == 409
    assert [name for name, _ in market["calls"]] == ["coupang"]


def test_failed_retry_does_not_delay_other_market(receipt, seller, market, clock, auto):
    clock.value += timedelta(minutes=25)
    data = seller.post(URL, json=receipt).json
    assert not data["ok"] and data["sync_retry_token"] != receipt["retry_token"]
    clock.value += timedelta(minutes=6)
    assert auto.own_sync_tick()["sellers"] == 1
    assert [name for name, _ in market["calls"]] == ["coupang", "smartstore"]
    assert auto.own_sync_failures("seller-7") == ["coupang"]


def test_stale_and_untrusted_requests_never_fall_back_to_all(receipt, seller, market, clock, auto, saved):
    clock.value += timedelta(seconds=61)
    for body in ({}, [], {**receipt, "markets": ["smartstore"]}, {"retry_token": None}):
        assert seller.post(URL, json=body).status_code == 400
    assert _client("mom-1", "mom@example.com").post(URL, json=receipt).status_code == 403
    saved["seller-8"] = saved["seller-7"]
    assert _client("seller-8", "seller8@example.com").post(URL, json=receipt).status_code == 409
    auto.stop_auto("seller-7")
    assert seller.post(URL, json=receipt).status_code == 409
    assert not market["calls"]


def test_change_inside_claim_blocks_retry(receipt, seller, market, clock, auto, monkeypatch):
    clock.value += timedelta(seconds=61)
    claim = auto._claim_own_sync

    def changed(owner, **kwargs):
        auto.stop_auto(owner)
        return claim(owner, **kwargs)

    monkeypatch.setattr(auto, "_claim_own_sync", changed)
    assert seller.post(URL, json=receipt).status_code == 409
    assert not market["calls"]


@pytest.mark.parametrize("path,width", [("/seller/orders", 1366), ("/seller/m?tab=orders", 390)])
def test_retry_button_posts_only_once(receipt, seller, market, clock, page, path, width):
    page.set_viewport_size({"width": width, "height": 844})
    page.clock.install()
    load_orders(page, seller.get(path).text)
    retry = page.locator("#ordersRetryFailed")
    assert retry.is_disabled()
    clock.value += timedelta(seconds=61)
    page.clock.fast_forward(61000)
    assert retry.is_enabled()
    market["fail"].clear()
    calls = []

    def post(url, body):
        calls.append((url, body))
        return seller.post(url, json=body).json

    page.expose_function("postOrders", post)
    page.evaluate("""() => {
        window.showToast = () => {};
        window.fetch = async (url, opts) => ({json: () => postOrders(url, JSON.parse(opts.body))});
        const retry = document.getElementById("ordersRetryFailed");
        retry.click();
        retry.click();
        syncNow();
    }""")
    page.locator("#orderSyncFailures").wait_for(state="hidden")
    assert calls == [(URL, receipt)]
    assert [name for name, _ in market["calls"]] == ["coupang"]


def test_two_failures_shrink_to_one_then_clear(orders_mem, seller, saved, market, clock, auto):
    saved["seller-7"]["smartstore"] = dict(NAVER)
    market["fail"] = {"coupang", "smartstore"}
    data = seller.post("/seller/orders/sync").json
    assert data["sync_failures"] == ["coupang", "smartstore"]
    for failing in (["smartstore"], []):
        market["calls"].clear()
        market["fail"] = set(failing)
        clock.value += timedelta(seconds=61)
        previous = data
        data = seller.post(URL, json={"retry_token": previous["sync_retry_token"]}).json
        assert [name for name, _ in market["calls"]] == previous["sync_failures"]
        assert data["sync_failures"] == failing
    assert data["ok"] and data["sync_retry_token"] is None
    clock.value += timedelta(seconds=61)
    assert seller.post("/seller/orders/sync").json["ok"]
    assert "실패 마켓만 재조회" not in auto.last_sync_label("seller-7")
