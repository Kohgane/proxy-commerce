"""Seller sync cooldown from the actual server clock through both rendered buttons."""
from datetime import datetime, timedelta, timezone

import pytest

from tests.test_b4_orders import load_orders, page  # noqa: F401
from tests.test_seller_own_orders import market, saved, seller  # noqa: F401
from tests.test_z7_orders_scope import env, orders_mem  # noqa: F401


@pytest.fixture
def clock(monkeypatch):
    from src.seller_console.orders import sync_service

    class Clock(datetime):
        value = datetime.now(timezone.utc)

        @classmethod
        def now(cls, tz=None):
            return cls.value.astimezone(tz) if tz else cls.value.replace(tzinfo=None)

    monkeypatch.setattr(sync_service, "datetime", Clock)
    return Clock


def test_retry_uses_remaining_seconds_and_is_scoped(orders_mem, seller, saved, market, clock):
    from src.seller_console.orders.sync_service import own_sync_wait
    assert seller.post("/seller/orders/sync").json["retry_after"] == 60
    assert own_sync_wait("seller-8") == 0
    clock.value += timedelta(seconds=56.75)
    again = seller.post("/seller/orders/sync")
    assert again.status_code == 429
    assert again.headers["Retry-After"] == "4" and again.json["retry_after"] == 4
    assert "4초 뒤" in again.json["error"] and len(market["calls"]) == 1
    clock.value += timedelta(seconds=3.25)
    assert own_sync_wait("seller-7") == 0
    assert seller.post("/seller/orders/sync").json["ok"] and len(market["calls"]) == 2


@pytest.mark.parametrize("path,width", [("/seller/orders", 1366), ("/seller/m?tab=orders", 390)])
def test_wait_after_reload_and_second_tab_conflict(orders_mem, seller, saved, market, clock, page, path, width):
    assert seller.post("/seller/orders/sync").json["ok"]
    clock.value += timedelta(seconds=45)
    page.set_viewport_size({"width": width, "height": 844})
    page.clock.install()
    load_orders(page, seller.get(path).text)
    page.add_script_tag(path="src/seller_console/static/seller.js")
    button = page.locator("#ordersSyncButton")
    assert button.is_disabled() and "동기화 대기" in button.inner_text()
    page.evaluate("""() => {
        window.calls = 0;
        window.showToast = () => {};
        window.fetch = async () => {
            calls++;
            return {status:429, json:async()=>({ok:false,retry_after:4,results:{}})};
        };
        syncNow();
    }""")
    page.clock.fast_forward(16000)
    assert button.is_enabled() and "지금 동기화" in button.inner_text()
    assert page.evaluate("calls") == 0
    page.evaluate("Promise.all([syncNow(), syncNow()])")
    assert button.is_disabled() and button.get_attribute("aria-label") == "동기화 대기 4초"
    page.clock.fast_forward(5000)
    assert button.is_enabled() and "지금 동기화" in button.inner_text()
    assert button.get_attribute("aria-label") == ("주문 즉시 동기화" if width > 400 else None)
    assert page.evaluate("calls") == 1


@pytest.mark.parametrize("path,width", [("/seller/orders", 1366), ("/seller/m?tab=orders", 390)])
def test_failed_market_links_follow_sync_and_reload(orders_mem, seller, saved, market, clock, page, path, width):
    from tests.test_seller_own_orders import NAVER
    saved["seller-7"]["smartstore"] = dict(NAVER)
    page.set_viewport_size({"width": width, "height": 844})
    page.clock.install()
    load_orders(page, seller.get(path).text)
    panel = page.locator("#orderSyncFailures")
    assert panel.count() == 1 and panel.is_hidden()
    page.evaluate("""() => {
        window.calls = [];
        window.showToast = () => {};
        window.fetch = async (url, opts) => {
            calls.push([url, opts.method]);
            return {json: async()=>window.receipt};
        };
    }""")
    for i, failed in enumerate([["coupang"], ["smartstore"], ["coupang", "smartstore"], []], 1):
        market["fail"] = set(failed)
        receipt = seller.post("/seller/orders/sync").json
        assert receipt["sync_failures"] == failed
        page.evaluate("data => {window.receipt = data; return syncNow();}", receipt)
        assert page.evaluate("calls") == [["/seller/orders/sync", "POST"]] * i
        assert panel.is_visible() == bool(failed)
        expected = ["/seller/markets/connect/" + name for name in failed]
        links = panel.locator("a:visible")
        assert links.evaluate_all("els => els.map(el => el.getAttribute('href'))") == expected
        html = seller.get(path).text
        page.evaluate("""html => {
            const doc = new DOMParser().parseFromString(html, 'text/html');
            document.querySelector('#orderSyncFailures').replaceWith(doc.querySelector('#orderSyncFailures'));
        }""", html)
        assert panel.is_visible() == bool(failed)
        assert links.evaluate_all("els => els.map(el => el.getAttribute('href'))") == expected
        if failed:
            clock.value += timedelta(seconds=61)
            page.clock.fast_forward(61000)
    assert len(market["calls"]) == 8
