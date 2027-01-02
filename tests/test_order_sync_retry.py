"""Retry only the failed seller order sources, without changing the healthy schedule."""
from contextvars import Context
from datetime import timedelta

import pytest

from tests.test_seller_auto_sync import auto, orders_mem, env, seller, saved, market  # noqa: F401
from tests.test_seller_own_orders import NAVER, _order, _find
from src.db import image_translate_queue_pg as state
from src.seller_console.market_adapters.coupang_adapter import CoupangAdapter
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


def test_original_schedule(receipt, seller, market, clock, auto):
    clock.value += timedelta(minutes=25)
    market["fail"].clear()
    assert seller.post(URL, json=receipt).json["ok"]
    clock.value += timedelta(minutes=4)
    assert auto.own_sync_tick()["sellers"] == 0
    clock.value += timedelta(minutes=2)
    assert auto.own_sync_tick()["sellers"] == 1
    assert [m for m, _ in market["calls"]] == ["coupang", "coupang", "smartstore"]


def test_disconnect(receipt, seller, market, clock, auto, orders_mem, monkeypatch):
    clock.value += timedelta(minutes=2)
    market["fail"].clear()
    market["coupang"] = [_order("8834")]
    old = CoupangAdapter.fetch_orders_unified
    def change(self, **kw):
        rows = old(self, **kw)
        Context().run(auto.stop_auto, "seller-7")
        return rows
    monkeypatch.setattr(CoupangAdapter, "fetch_orders_unified", change)
    assert not seller.post(URL, json=receipt).json["ok"]
    info = state.state_get_fresh(auto._sync_key("seller-7"))
    assert not info["auto"] and not info["bad"] and not info.get("active_sync")
    assert _find(orders_mem, "8834") is None


@pytest.mark.parametrize("duration", [0, 61])
def test_concurrent_tick(receipt, seller, market, clock, auto, orders_mem, monkeypatch, duration):
    clock.value += timedelta(minutes=31)
    market["fail"].clear()
    market["coupang"] = [_order("8835")]
    old = CoupangAdapter.fetch_orders_unified
    events = []
    def overlap(self, **kw):
        rows = old(self, **kw)
        clock.value += timedelta(seconds=duration)
        events.append(Context().run(auto.own_sync_tick))
        return rows
    monkeypatch.setattr(CoupangAdapter, "fetch_orders_unified", overlap)
    assert seller.post(URL, json=receipt).json["ok"]
    assert len(events) == 1
    assert [m for m, _ in market["calls"]] == ["coupang"]
    assert _find(orders_mem, "8835") is not None
    assert events[0]["ok"] and events[0]["sellers"] == events[0]["failed"] == 0


def test_active_retry_excludes_manual_requests_and_expires(receipt, seller, market, clock, auto):
    owner = "seller-7"
    clock.value += timedelta(minutes=31)
    old = auto._claim_own_sync(owner, retry_token=receipt["retry_token"])
    assert old
    clock.value += timedelta(seconds=auto.OWN_SYNC_LEASE_SEC - 1)
    info = state.state_get_fresh(auto._sync_key(owner))
    assert not auto._auto_due(info, clock.value)
    assert auto._claim_own_sync(owner, auto=True) is None
    token = auto.own_sync_receipt(owner)[1]
    for path, body in [(URL, {"retry_token": token}), ("/seller/orders/sync", {})]:
        response = seller.post(path, json=body)
        assert response.status_code == 429 and "끝나지 않았어요" in response.json["error"]
        assert "retry_after" not in response.json and "Retry-After" not in response.headers
    assert not market["calls"]
    assert state.state_get_fresh(auto._sync_key(owner)) == info
    clock.value += timedelta(seconds=1)
    assert auto._auto_due(info, clock.value)
    new = auto._claim_own_sync(owner, auto=True)
    assert new and new != old
    auto.record_sync({"coupang": {"status": "ok"}}, owner, claim=old, retry=True)
    auto._release_sync_claim(owner, old)
    assert auto._claim_current(owner, new)


def test_successful_slow_retry_releases_lease(receipt, seller, market, clock, auto, monkeypatch):
    clock.value += timedelta(minutes=31)
    market["fail"].clear()
    original = CoupangAdapter.fetch_orders_unified

    def slow(self, **kwargs):
        clock.value += timedelta(seconds=90)
        return original(self, **kwargs)

    monkeypatch.setattr(CoupangAdapter, "fetch_orders_unified", slow)
    assert seller.post(URL, json=receipt).json["ok"]
    assert auto.own_sync_tick()["sellers"] == 0
    clock.value += timedelta(seconds=60)
    assert auto.own_sync_tick()["sellers"] == 1
    assert [m for m, _ in market["calls"]] == ["coupang", "coupang", "smartstore"]


def test_crashed_retry_releases_only_claim_and_preserves_cooldown(receipt, seller, market, clock, auto, monkeypatch):
    clock.value += timedelta(seconds=61)

    def crash(*args, **kwargs):
        raise RuntimeError("sync stopped")

    with monkeypatch.context() as patch:
        patch.setattr(auto.OrderSyncService, "sync_one", crash)
        assert seller.post(URL, json=receipt).status_code == 500
    info = state.state_get_fresh(auto._sync_key("seller-7"))
    assert "active_sync" not in info and list(info["bad"]) == ["coupang"]
    assert seller.post("/seller/orders/sync").status_code == 429
    clock.value += timedelta(seconds=60)
    market["fail"].clear()
    assert seller.post("/seller/orders/sync").json["ok"]


def test_result_write_error_releases_claim_without_erasing_failed_markets(receipt, clock, auto, monkeypatch):
    owner = "seller-7"
    clock.value += timedelta(seconds=61)
    token = auto._claim_own_sync(owner, retry_token=receipt["retry_token"])
    assert token
    original = state.state_update
    writes = []

    def fail_once(key, update):
        writes.append(key)
        if len(writes) == 1:
            raise RuntimeError("write failed")
        return original(key, update)

    monkeypatch.setattr(state, "state_update", fail_once)
    auto.record_sync({"coupang": {"status": "ok"}}, owner, claim=token, retry=True)
    assert writes == [auto._sync_key(owner)] * 2
    assert not auto._claim_current(owner, token)
    assert auto.own_sync_wait(owner) == 60
    assert auto.own_sync_failures(owner) == ["coupang"]


STATUS = "/seller/orders/sync/status"


def test_status_read_only_scope_and_expiry(receipt, seller, market, clock, auto, monkeypatch):
    clock.value += timedelta(seconds=61)
    assert auto._claim_own_sync("seller-7")
    clock.value += timedelta(seconds=899)
    response = seller.get(STATUS)
    assert response.cache_control.no_store and response.json == {"active": True, "retry_after": 0}
    assert _client("seller-8", "other@example.com").get(STATUS + "?owner=seller-7").json == {
        "active": False, "retry_after": 0}
    assert _client("mom-1", "mom@example.com").get(STATUS).status_code == 403
    clock.value += timedelta(seconds=1)
    assert seller.get(STATUS).json == {"active": False, "retry_after": 0}
    monkeypatch.setattr(state, "state_get_fresh", lambda *_: 1 / 0)
    assert seller.get(STATUS).status_code == 503
    assert not market["calls"]


@pytest.mark.parametrize("path,width", [("/seller/orders", 1366), ("/seller/m?tab=orders", 390)])
@pytest.mark.parametrize("reload", [True, False])
def test_active_sync_watch(receipt, seller, market, clock, auto, page, path, width, reload):
    clock.value += timedelta(seconds=61)
    before = seller.get(path).text
    claim = auto._claim_own_sync("seller-7")
    clock.value += timedelta(seconds=61)
    conflict = seller.post("/seller/orders/sync")
    assert conflict.status_code == 429 and conflict.json["sync_active"]
    page.set_viewport_size({"width": width, "height": 844})
    page.clock.install()
    load_orders(page, seller.get(path).text if reload else before)
    page.evaluate("""conflict => {
        window.calls = [];
        window.fetch = async (url, opts) => {
            calls.push([url, opts.method]);
            if (opts.method === "POST") return {status:429, json:async()=>conflict};
            return {ok:true, json:async()=>window.statusData};
        };
    }""", conflict.json)
    button = page.locator("#ordersSyncButton")
    retry = page.locator("#ordersRetryFailed")
    if not reload:
        button.click()
    assert button.is_disabled() and retry.is_disabled() and "주문 수집 중" in button.inner_text()
    page.evaluate("syncNow()")
    page.evaluate("x => window.statusData=x", seller.get(STATUS).json)
    page.clock.fast_forward(11000)
    assert button.is_disabled() and retry.is_disabled()
    auto._release_sync_claim("seller-7", claim)
    if reload:
        assert auto._claim_own_sync("seller-7")
        auto._release_sync_claim("seller-7", state.state_get_fresh(auto._sync_key("seller-7"))["active_sync"])
        clock.value += timedelta(seconds=55)
        page.evaluate("x => window.statusData=x", seller.get(STATUS).json)
    else:
        page.evaluate("window.statusData={}")
    page.clock.fast_forward(11000)
    if reload:
        assert "동기화 대기" in button.inner_text()
        page.clock.fast_forward(6000)
    assert button.is_enabled() and retry.is_enabled() and "지금 동기화" in button.inner_text()
    page.clock.fast_forward(11000)
    assert page.evaluate("calls") == ([] if reload else [["/seller/orders/sync", "POST"]]) + [[STATUS, "GET"]] * 2
    assert not market["calls"]


def test_status_receipt_is_bound_to_open_seller_page(receipt, seller, market, clock, auto):
    from src.seller_console.orders.accounts import tag

    headers = {"X-Order-Sync-Scope": tag("order-sync", "seller-7")}
    other = _client("seller-8", "other@example.com")
    assert other.get(STATUS, headers=headers).status_code == 403
    assert seller.get(STATUS, headers={"X-Order-Sync-Scope": ""}).status_code == 403
    assert seller.get(STATUS).json == {"active": False, "retry_after": 60}
    data = seller.get(STATUS, headers=headers).json
    assert data["sync_retry_token"] == receipt["retry_token"]
    assert data["sync_failures"] == ["coupang"]
    clock.value += timedelta(seconds=61)
    assert auto._claim_own_sync("seller-7")
    assert seller.get(STATUS, headers=headers).json == {"active": True, "retry_after": 60}
    assert not market["calls"]


@pytest.mark.parametrize("path,width", [("/seller/orders", 1366), ("/seller/m?tab=orders", 390)])
@pytest.mark.parametrize("outcome", ["changed", "recovered", "account", "login_redirect"])
def test_finished_watch_receipt(receipt, seller, market, clock, auto, page, path, width, outcome):
    clock.value += timedelta(seconds=61)
    claim = auto._claim_own_sync("seller-7")
    assert claim
    clock.value += timedelta(seconds=61)
    page.set_viewport_size({"width": width, "height": 844})
    page.clock.install()
    load_orders(page, seller.get(path).text)
    panel = page.locator("#orderSyncFailures")
    retry = page.locator("#ordersRetryFailed")
    assert panel.locator("a:visible").get_attribute("href").endswith("/coupang")
    bad = {"smartstore": clock.value.isoformat()} if outcome == "changed" else {}
    auto.record_sync({"coupang": {"status": "ok"}}, "seller-7", claim=claim, bad=bad)
    client = _client("seller-8", "other@example.com") if outcome == "account" else seller
    headers = {"X-Order-Sync-Scope": panel.get_attribute("data-sync-scope")}
    response = client.get(STATUS, headers=headers)
    page.evaluate("""([status, data, redirected]) => {
        window.calls = [];
        window.reloads = 0;
        window.refreshOrders = () => window.reloads++;
        window.fetch = async (url, opts) => {
            calls.push([url, opts.method, opts.headers, opts.body]);
            if (redirected && opts.redirect === "manual") return {type:"opaqueredirect"};
            return {ok:status===200, status, json:async()=>data};
        };
    }""", [response.status_code, response.json, outcome == "login_redirect"])
    page.clock.fast_forward(11000)
    assert page.evaluate("calls") == [[STATUS, "GET", headers, None]]
    assert retry.is_disabled() and not market["calls"]
    if outcome in ("account", "login_redirect"):
        assert panel.is_hidden() and page.locator("#ordersSyncButton").is_disabled()
        assert not retry.get_attribute("data-retry-token")
        return
    assert response.json["orders_updated"] is True
    assert "0분 전" in page.locator("[data-order-last-sync]").inner_text()
    page.clock.fast_forward(61000)
    if outcome == "recovered":
        assert panel.is_hidden() and not retry.get_attribute("data-retry-token")
        assert retry.is_disabled()
    else:
        assert panel.locator("a:visible").get_attribute("href").endswith("/smartstore")
        assert retry.is_enabled()
        assert retry.get_attribute("data-retry-token") == auto.own_sync_receipt("seller-7")[1]
        assert retry.get_attribute("data-retry-token") != receipt["retry_token"]
    assert page.evaluate("calls.length") == 1
    assert page.evaluate("reloads") == 1


@pytest.mark.parametrize("mode", ["expired", "disconnected", "failed", "released"])
def test_status_without_new_result_does_not_reload(receipt, seller, clock, auto, mode):
    from src.seller_console.orders.accounts import tag

    clock.value += timedelta(seconds=61)
    claim = auto._claim_own_sync("seller-7")
    assert claim
    if mode == "expired":
        clock.value += timedelta(seconds=900)
    elif mode == "disconnected":
        auto.stop_auto("seller-7")
    elif mode == "failed":
        auto.record_sync({"coupang": {"status": "fail"}}, "seller-7", claim=claim)
    else:
        auto._release_sync_claim("seller-7", claim)
    data = seller.get(STATUS, headers={"X-Order-Sync-Scope": tag("order-sync", "seller-7")}).json
    assert data["active"] is False and data["orders_updated"] is False


@pytest.mark.parametrize("retry", [False, True])
def test_sync_post_rejects_changed_pool_before_market_call(receipt, seller, saved, market, clock, auto, retry):
    from src.seller_console.orders.accounts import tag

    clock.value += timedelta(seconds=61)
    path = URL if retry else "/seller/orders/sync"
    personal = {"X-Order-Sync-Scope": tag("order-sync", "seller-7")}
    shared = {"X-Order-Sync-Scope": tag("order-sync-shared", "mom-1")}
    body = receipt if retry else {}
    saved["seller-8"] = {"smartstore": dict(NAVER)}
    other = _client("seller-8", "other@example.com")
    family = _client("mom-1", "mom@example.com")
    before = state.state_get_fresh(auto._sync_key("seller-7")).copy()
    for client, headers in [(other, personal), (family, personal), (seller, shared),
                            (seller, {"X-Order-Sync-Scope": ""})]:
        response = client.post(path, headers=headers, json=body)
        assert response.status_code == 403
        assert set(response.json) == {"ok", "error"}
    assert not market["calls"]
    assert state.state_get_fresh(auto._sync_key("seller-7")) == before
    market["fail"].clear()
    assert seller.post(path, headers=personal, json=body).json["ok"]
    assert len(market["calls"]) == (1 if retry else 2)


@pytest.mark.parametrize("path,width", [("/seller/orders", 1366), ("/seller/m?tab=orders", 390)])
@pytest.mark.parametrize("retry", [False, True])
def test_account_switch_locks_both_sync_actions(receipt, seller, market, clock, page, path, width, retry):
    from src.seller_console.orders.accounts import tag

    clock.value += timedelta(seconds=61)
    page.set_viewport_size({"width": width, "height": 844})
    load_orders(page, seller.get(path).text)
    page.evaluate("""async retry => {
        window.calls = [];
        window.showToast = () => {};
        window.fetch = async (url, opts) => {
            calls.push([url, opts.headers['X-Order-Sync-Scope'], opts.redirect]);
            return {status:403, json: () => {throw Error('Do not read another account');}};
        };
        await runOrderSync(retry);
        await syncNow();
        await runOrderSync(true);
    }""", retry)
    button = page.locator("#ordersSyncButton")
    assert button.is_disabled() and "로그인 확인 필요" in button.inner_text()
    assert page.locator("#orderSyncFailures").is_hidden()
    assert page.locator("#ordersRetryFailed").get_attribute("data-retry-token") == ""
    assert page.evaluate("calls") == [[URL if retry else "/seller/orders/sync", tag("order-sync", "seller-7"), "manual"]]
    assert not market["calls"]


@pytest.mark.parametrize("path", ["/seller/orders", "/seller/m?tab=orders"])
def test_shared_sync_scope_matches_only_current_login(env, orders_mem, monkeypatch, path):
    from src.seller_console.orders.accounts import tag
    from src.seller_console.orders.sync_service import OrderSyncService

    calls = []

    def sync(self):
        calls.append(self.can_sync)
        return {"coupang": {"status": "ok", "count": 0}}

    monkeypatch.setattr(OrderSyncService, "sync_all", sync)
    family = _client("mom-1", "mom@example.com")
    scope = tag("order-sync-shared", "mom-1")
    assert f'data-sync-scope="{scope}"' in family.get(path).text
    headers = {"X-Order-Sync-Scope": scope}
    other = _client("mom-2", "mom@example.com")
    assert other.post("/seller/orders/sync", headers=headers).status_code == 403
    assert not calls
    assert family.post("/seller/orders/sync", headers=headers).json["ok"]
    assert calls == [True]
