"""셀러 주문 자동 동기화 — 직접 한 번 가져온 셀러만, 자기 키로, 읽기만."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from tests.test_seller_own_orders import _find, _order, market, saved, seller  # noqa: F401
from tests.test_z7_orders_scope import env, orders_mem  # noqa: F401


@pytest.fixture()
def auto(monkeypatch, saved, market):  # noqa: F811
    from src.seller_console import market_credentials as mc
    from src.services import workers
    from src.seller_console.orders import sync_service as ss
    monkeypatch.setattr(mc, "linked_sellers", lambda markets: sorted(saved))
    monkeypatch.setattr(workers, "workers_enabled", lambda: True)
    monkeypatch.setattr(workers, "lease", lambda *a, **k: True)
    monkeypatch.setattr(workers, "release", lambda *a: None)
    monkeypatch.setattr(workers, "record_run", lambda *a, **k: None)
    monkeypatch.delenv("SELLER_ORDER_SYNC_ENABLED", raising=False)
    return ss


def _synced(owner, minutes, **extra):
    from src.db import image_translate_queue_pg as state
    from src.seller_console.orders.sync_service import _sync_key
    at = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
    state.state_set(_sync_key(owner), {"at": at, "tried": at, "auto": True, **extra})


def test_reads_with_the_sellers_own_keys(orders_mem, env, saved, market, auto):  # noqa: F811
    _synced("seller-7", 31)
    market["coupang"] = [_order("8001")]
    assert auto.own_sync_tick() == {"ok": True, "sellers": 1, "failed": 0, "left": 0}
    assert market["calls"] == [("coupang", ("ak-mine", "sk-mine", "A00MINE"))]
    assert _find(orders_mem, "8001")["user_id"] == "seller-7"
    assert auto.own_sync_tick()["sellers"] == 0                   # 방금 돌았으니 30분 뒤에


@pytest.mark.parametrize("minutes,extra,runs", [
    (None, {}, 0),                       # 한 번도 직접 누르지 않은 셀러의 주문은 먼저 가져오지 않는다
    (29, {}, 0), (31, {}, 1),
    (31, {"failed": True}, 0), (361, {"failed": True}, 1)])
def test_when_a_seller_is_due(orders_mem, env, saved, market, auto, minutes, extra, runs):  # noqa: F811
    if minutes is not None:
        _synced("seller-7", minutes, **extra)
    assert auto.own_sync_tick()["sellers"] == runs and len(market["calls"]) == runs


def test_owner_and_family_are_not_run_here(orders_mem, env, saved, market, auto, monkeypatch):  # noqa: F811
    for who in ("owner-1", "mom@example.com"):
        saved[who] = saved["seller-7"]
        _synced(who, 60)
    assert auto.own_sync_tick()["sellers"] == 0 and market["calls"] == []


def test_one_broken_seller_does_not_stop_the_next(orders_mem, env, saved, market, auto, monkeypatch):  # noqa: F811
    saved["seller-8"] = {"coupang": {"COUPANG_ACCESS_KEY": "ak8", "COUPANG_SECRET_KEY": "sk8", "COUPANG_VENDOR_ID": "A8"}}
    _synced("seller-7", 90)
    _synced("seller-8", 60)
    real = auto.OrderSyncService.sync_all

    def first_fails(self, since=None, **k):
        if self.own_seller == "seller-7":
            raise RuntimeError("boom")
        return real(self, since, **k)
    monkeypatch.setattr(auto.OrderSyncService, "sync_all", first_fails)
    assert auto.own_sync_tick() == {"ok": False, "sellers": 2, "failed": 1, "left": 0}
    assert market["calls"] == [("coupang", ("ak8", "sk8", "A8"))]


def test_only_the_broken_market_rests(orders_mem, env, saved, market, auto):  # noqa: F811
    from src.db import image_translate_queue_pg as state
    from tests.test_seller_own_orders import NAVER
    saved["seller-7"]["smartstore"] = dict(NAVER)
    market["fail"] = {"coupang"}
    _synced("seller-7", 31)
    auto.own_sync_tick()
    assert [m for m, _ in market["calls"]] == ["coupang", "smartstore"]
    later = lambda info: {**info, "tried": (datetime.now(timezone.utc) - timedelta(minutes=31)).isoformat()}   # noqa: E731
    state.state_update(auto._sync_key("seller-7"), later)
    auto.own_sync_tick()
    assert [m for m, _ in market["calls"]] == ["coupang", "smartstore", "smartstore"]
    assert "일부만 완료" in auto.last_sync_label("seller-7") and not auto.own_auto_on("seller-7")


def test_manual_press_tries_the_resting_market_again(orders_mem, saved, market, seller, auto):  # noqa: F811
    _synced("seller-7", 31, bad={"coupang": datetime.now(timezone.utc).isoformat()})
    assert seller.post("/seller/orders/sync").get_json()["ok"]
    assert len(market["calls"]) == 1 and auto.own_auto_on("seller-7") is False      # 자동 기록이 아직 없다
    auto.own_sync_tick()
    assert auto.own_auto_on("seller-7")


def test_deletion_request_and_unlink_stop_it(orders_mem, env, saved, market, auto, monkeypatch):  # noqa: F811
    from src.services import account_delete
    monkeypatch.setattr(account_delete, "rows", lambda: [{"user_id": "seller-7", "state": "requested"}])
    _synced("seller-7", 60)
    assert auto.own_sync_tick()["sellers"] == 0
    monkeypatch.setattr(account_delete, "rows", lambda: [])
    auto.stop_auto("seller-7")
    assert auto.own_sync_tick()["sellers"] == 0 and market["calls"] == []


def test_leftover_sellers_wait_for_the_next_run(orders_mem, env, saved, market, auto, monkeypatch):  # noqa: F811
    saved["seller-8"] = saved["seller-7"]
    _synced("seller-7", 60)
    _synced("seller-8", 90)
    monkeypatch.setattr(auto, "OWN_AUTO_BUDGET_SEC", -1)
    assert auto.own_sync_tick()["left"] == 1
    from src.seller_console.orders.sync_service import last_sync_label
    assert last_sync_label("seller-8") == "0분 전" and last_sync_label("seller-7") == "60분 전"


def test_can_be_switched_off(orders_mem, env, saved, market, auto, monkeypatch):  # noqa: F811
    _synced("seller-7", 60)
    monkeypatch.setenv("SELLER_ORDER_SYNC_ENABLED", "0")
    assert auto.own_sync_tick()["skipped"] and market["calls"] == []


def test_screen_promises_auto_only_while_it_runs(orders_mem, saved, market, seller, auto):  # noqa: F811
    for path in ("/seller/orders", "/seller/m?tab=orders"):
        assert "자동으로도" not in seller.get(path).get_data(as_text=True)
    auto.own_sync_tick()
    for path in ("/seller/orders", "/seller/m?tab=orders"):
        assert "자동으로도" in seller.get(path).get_data(as_text=True)


def test_linked_seller_list_reads_no_keys(monkeypatch):
    from contextlib import contextmanager
    from src.db import market_links_pg
    seen = []

    class Cur:
        def execute(self, sql, args):
            seen.append((sql, args))

        def fetchall(self):
            return [("a",), ("b",)]

    @contextmanager
    def query():
        yield Cur()
    monkeypatch.setattr(market_links_pg.pg, "query", query)
    assert market_links_pg.linked_sellers({"coupang": 1, "smartstore": 2}) == ["a", "b"]
    assert "enc_blob" not in seen[0][0] and "deleted_at IS NULL" in seen[0][0] and seen[0][1] == (["coupang", "smartstore"],)



def test_unlink_after_scheduling_cancels_queued_read(orders_mem, env, saved, market, auto, monkeypatch):  # noqa: F811
    _synced("seller-7", 60)
    original = auto._own_auto_due

    def scheduled(now):
        due = original(now)
        assert due == ["seller-7"]
        auto.stop_auto("seller-7")
        return due

    monkeypatch.setattr(auto, "_own_auto_due", scheduled)
    assert auto.own_sync_tick()["failed"] == 0
    assert market["calls"] == []


@pytest.mark.parametrize("background", [False, True])
def test_unlink_while_fetching_discards_response_and_stops_next_market(
        orders_mem, saved, market, seller, auto, monkeypatch, background):  # noqa: F811
    from src.db import image_translate_queue_pg as state
    from src.seller_console.market_adapters.coupang_adapter import CoupangAdapter
    from tests.test_seller_own_orders import NAVER

    saved["seller-7"]["smartstore"] = dict(NAVER)
    if background:
        _synced("seller-7", 60)
    original = CoupangAdapter.fetch_orders_unified
    market["coupang"] = [_order("8801")]

    def disconnect(self, **kwargs):
        orders = original(self, **kwargs)
        # 다른 요청에서 연결 해제. 첫 요청의 읽기 캐시는 그대로 남아 있다.
        from contextvars import Context
        Context().run(auto.stop_auto, "seller-7")
        return orders

    monkeypatch.setattr(CoupangAdapter, "fetch_orders_unified", disconnect)
    with state.read_scope():
        if background:
            assert not auto.own_sync_tick()["ok"]
        else:
            assert not seller.post("/seller/orders/sync").get_json()["ok"]
    assert [name for name, _ in market["calls"]] == ["coupang"]
    assert _find(orders_mem, "8801") is None
    info = state.state_get(auto._sync_key("seller-7"))
    assert info["auto"] is False and "active_sync" not in info and not info.get("bad")


@pytest.mark.parametrize("status", ["ok", "fail"])
def test_expired_sync_cannot_replace_later_result(saved, market, auto, status):  # noqa: F811
    from src.db import image_translate_queue_pg as state
    owner = "seller-7"
    first = auto._claim_own_sync(owner)
    assert first
    _synced(owner, 31)
    second = auto._claim_own_sync(owner)
    assert second and second != first
    before = state.state_get(auto._sync_key(owner))
    auto.record_sync({"coupang": {"status": status}}, owner, claim=first)
    assert state.state_get(auto._sync_key(owner)) == before
    auto.record_sync({"coupang": {"status": "ok"}}, owner, claim=second)
    assert "active_sync" not in state.state_get(auto._sync_key(owner))


@pytest.mark.parametrize("path", ["/seller/orders", "/seller/m?tab=orders"])
def test_paused_imports_resume_only_after_manual_read(orders_mem, saved, market, seller, auto, path):
    _synced("seller-7", 10)
    auto.stop_auto("seller-8")
    auto.own_sync_tick()
    page = seller.get(path).text
    assert "약 30분마다" in page and "orderAutoPause" not in page
    auto.stop_auto("seller-7")
    page = seller.get(path).text
    assert "orderAutoPause" in page and "자동으로도" not in page
    assert "연결된 가게" in page and 'id="ordersSyncButton"' in page
    assert not market["calls"]
    assert seller.post("/seller/orders/sync").json["ok"]
    page = seller.get(path).text
    assert "orderAutoPause" not in page and "약 30분마다" in page
    assert len(market["calls"]) == 1


def test_failed_resume_keeps_pause_and_disabled_worker_makes_no_promise(orders_mem, saved, market, seller, auto, monkeypatch):
    _synced("seller-7", 10)
    assert "최근 실행을 확인할 수 없어요" in seller.get("/seller/orders").text
    auto.stop_auto("seller-7")
    market["fail"] = {"coupang"}
    assert not seller.post("/seller/orders/sync").json["ok"]
    assert "orderAutoPause" in seller.get("/seller/orders").text
    monkeypatch.setenv("SELLER_ORDER_SYNC_ENABLED", "0")
    html = seller.get("/seller/orders").text
    assert "자동 불러오기를 사용할 수 없어요" in html and "자동으로도" not in html


def test_partial_resume_reports_market_failure(orders_mem, saved, market, seller, auto):
    from tests.test_seller_own_orders import NAVER
    saved["seller-7"]["smartstore"] = dict(NAVER)
    _synced("seller-7", 10)
    auto.stop_auto("seller-7")
    market["fail"] = {"coupang"}
    assert not seller.post("/seller/orders/sync").json["ok"]
    page = seller.get("/seller/orders").text
    assert "주문 동기화 실패" in page and "orderAutoPause" not in page
    assert "자동으로도" not in page


def test_never_enabled_imports_are_not_reported_as_paused(orders_mem, saved, market, seller, auto):
    market["fail"] = {"coupang"}
    assert not seller.post("/seller/orders/sync").json["ok"]
    auto.stop_auto("seller-7")
    assert "orderAutoPause" not in seller.get("/seller/orders").text


def test_failure_codes_are_scoped_and_cleared_on_store_switch(orders_mem, saved, market, seller, auto):
    _synced("seller-8", 10, bad={"smartstore": "x"})
    assert auto.own_sync_failures("seller-7") == []
    _synced("seller-7", 10, bad={"coupang": "x", "unknown-private-code": "private-value"})
    assert auto.own_sync_failures("seller-7") == ["coupang"]
    page = seller.get("/seller/orders").text
    assert "unknown-private-code" not in page and "private-value" not in page
    auto.stop_auto("seller-7")
    assert auto.own_sync_failures("seller-7") == []
    assert auto.own_sync_failures("seller-8") == ["smartstore"]
