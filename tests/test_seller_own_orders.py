"""셀러가 자기 쿠팡·스마트스토어 키로 **자기 주문만** 읽어 온다(읽기 전용 · 송장 전송 없음).

- 셀러가 저장한 키만 쓴다. 서버(오너) 환경변수로 채우지 않는다.
- 가져온 행에는 셀러의 신원이 적히고, 다른 사람의 행은 덮지도 잠그지도 않는다.
- 송장·상태 변경이 마켓으로 나가지 않는다.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest

from tests.test_z7_orders_scope import OWNER_ROW, _client, _row, env, orders_mem  # noqa: F401

COUPANG = {"COUPANG_ACCESS_KEY": "ak-mine", "COUPANG_SECRET_KEY": "sk-mine", "COUPANG_VENDOR_ID": "A00MINE"}
NAVER = {"NAVER_CLIENT_ID": "nid-mine", "NAVER_CLIENT_SECRET": "nsec-mine"}


def _order(order_id, market="coupang", box="1"):
    from src.seller_console.orders.models import OrderLineItem, OrderStatus, UnifiedOrder
    return UnifiedOrder(
        order_id=order_id, marketplace=market, status=OrderStatus.PAID, placed_at=datetime.utcnow(),
        buyer_name_masked="김*수", total_krw=Decimal(12000), shipping_fee_krw=Decimal(0),
        items=[OrderLineItem(sku="S9", title="내 상품", qty=1, unit_price_krw=Decimal(12000),
                             options={"shipment_box_id": box})], raw={})


@pytest.fixture()
def saved(monkeypatch):
    """마켓 연결에 저장된 키 — 신원별."""
    keys = {"seller-7": {"coupang": dict(COUPANG)}}
    from src.seller_console import market_credentials as mc
    monkeypatch.setattr(mc, "saved_links", lambda sid: {m: dict(v) for m, v in keys.get(sid, {}).items()})
    return keys


@pytest.fixture()
def market(monkeypatch):
    """마켓 응답 흉내 — 어떤 키로 불렀는지 남긴다. 송장 전송은 부르면 실패."""
    box = {"calls": [], "coupang": [], "smartstore": [], "split": set(), "fail": set()}
    from src.seller_console.market_adapters.coupang_adapter import CoupangAdapter
    from src.seller_console.market_adapters.smartstore_adapter import SmartStoreAdapter

    def cp(self, since=None, until=None):
        box["calls"].append(("coupang", self.order_credentials))
        if "coupang" in box["fail"]:
            raise RuntimeError("boom")
        self.split_ids = set(box["split"])
        return list(box["coupang"])

    def ss(self, since=None, until=None):
        store = self.order_store
        box["calls"].append(("smartstore", store and (store.client_id, store.client_secret)))
        if "smartstore" in box["fail"]:
            raise RuntimeError("boom")
        return list(box["smartstore"])

    def never(self, *a, **k):
        raise AssertionError("송장이 마켓으로 나갔다")
    monkeypatch.setattr(CoupangAdapter, "fetch_orders_unified", cp)
    monkeypatch.setattr(SmartStoreAdapter, "fetch_orders_unified", ss)
    monkeypatch.setattr(CoupangAdapter, "update_tracking", never)
    monkeypatch.setattr(SmartStoreAdapter, "update_tracking", never)
    monkeypatch.delenv("ADAPTER_DRY_RUN", raising=False)
    # 서버(오너) 키가 있어도 셀러 길에는 쓰이지 않아야 한다
    for name in (*COUPANG, "NAVER_COMMERCE_CLIENT_ID", "NAVER_COMMERCE_CLIENT_SECRET"):
        monkeypatch.setenv(name, "OWNER-" + name)
    from src.db import image_translate_queue_pg as state
    monkeypatch.setattr(state, "_enabled", lambda: False)
    state._MEM_STATE.clear()
    yield box
    state._MEM_STATE.clear()


@pytest.fixture()
def seller(env):  # noqa: F811
    return _client("seller-7", "seller7@example.com")


def _find(mem, order_id):
    return next((r for r in mem.rows if r["order_id"] == order_id), None)


def test_reads_own_orders_with_own_keys_only(orders_mem, saved, market, seller):  # noqa: F811
    market["coupang"] = [_order("7001")]
    r = seller.post("/seller/orders/sync")
    assert r.status_code == 200 and r.get_json()["ok"], r.get_json()
    assert market["calls"] == [("coupang", ("ak-mine", "sk-mine", "A00MINE"))]      # 연동 안 한 마켓·오너 키는 안 부른다
    assert _find(orders_mem, "7001")["user_id"] == "seller-7"
    page = seller.get("/seller/orders").get_data(as_text=True)
    assert "7001" in page and OWNER_ROW not in page and 'id="ordersSyncButton"' in page
    assert 'onclick=\'openTrackingModal(' not in page and 'id="bulkTrackingButton"' not in page      # 못 하는 일의 버튼은 두지 않는다
    assert "기록 없음" not in page
    phone = seller.get("/seller/m?tab=orders").get_data(as_text=True)
    assert "7001" in phone and 'id="ordersSyncButton"' in phone and "orders.js" in phone and "data-mobile-track" not in phone


def test_smartstore_uses_saved_pair(orders_mem, saved, market, seller):  # noqa: F811
    saved["seller-7"] = {"smartstore": dict(NAVER)}
    market["smartstore"] = [_order("2026122500001", "smartstore")]
    assert seller.post("/seller/orders/sync").get_json()["ok"]
    assert market["calls"] == [("smartstore", ("nid-mine", "nsec-mine"))]
    assert _find(orders_mem, "2026122500001")["user_id"] == "seller-7"


@pytest.mark.parametrize("missing", sorted(COUPANG))
def test_incomplete_keys_are_not_filled_from_server(orders_mem, saved, market, seller, missing):  # noqa: F811
    saved["seller-7"]["coupang"].pop(missing)
    data = seller.post("/seller/orders/sync").get_json()
    assert not data["ok"] and "다시 저장" in data["results"]["coupang"]["error"] and market["calls"] == []


@pytest.mark.parametrize("links", [{}, {"coupang": {"COUPANG_RETURN_ZIP_CODE": "12345"}}])
def test_without_keys_there_is_no_button(orders_mem, saved, market, seller, links):  # noqa: F811
    saved["seller-7"] = links
    assert seller.post("/seller/orders/sync").status_code == 403 and market["calls"] == []
    page = seller.get("/seller/orders").get_data(as_text=True)
    assert 'id="ordersSyncButton"' not in page and "마켓을 연결하면 내 주문을 볼 수 있어요" in page


def test_never_overwrites_or_locks_someone_elses_row(orders_mem, saved, market, seller):  # noqa: F811
    before = [dict(r) for r in orders_mem.rows]
    market["coupang"] = [_order(OWNER_ROW), _order("OTHER-1"), _order("7002")]
    market["split"] = {OWNER_ROW + "x", "OTHER-1"}
    data = seller.post("/seller/orders/sync").get_json()
    assert not data["ok"] and "보류" in data["results"]["coupang · 내 가게"]["error"]      # 못 가져온 건을 숨기지 않는다
    assert data["sync_failures"] == []  # 주문 보류는 마켓 조회 실패가 아니다.
    for old in before:
        assert _find(orders_mem, old["order_id"]) == old
    assert _find(orders_mem, "7002")["user_id"] == "seller-7"
    page = seller.get("/seller/orders").get_data(as_text=True)
    assert OWNER_ROW not in page and "OTHER-1" not in page


def test_own_row_that_became_split_is_held_then_released(orders_mem, saved, market, seller, monkeypatch):  # noqa: F811
    from src.seller_console.orders import sync_service as ss
    monkeypatch.setattr(ss, "OWN_SYNC_GAP_SEC", 0)
    market["coupang"] = [_order("7003")]
    seller.post("/seller/orders/sync")
    market["coupang"], market["split"] = [], {"7003"}
    seller.post("/seller/orders/sync")
    assert _find(orders_mem, "7003")["status"] == "split_hold"
    market["coupang"], market["split"] = [_order("7003")], set()
    seller.post("/seller/orders/sync")
    assert _find(orders_mem, "7003")["status"] == "paid" and _find(orders_mem, "7003")["user_id"] == "seller-7"


def test_changed_market_account_does_not_overwrite_old_orders(orders_mem, saved, market, seller, monkeypatch):  # noqa: F811
    from src.seller_console.orders import sync_service as ss
    monkeypatch.setattr(ss, "OWN_SYNC_GAP_SEC", 0)
    market["coupang"] = [_order("7004", box="1")]
    seller.post("/seller/orders/sync")
    first = _find(orders_mem, "7004")["items_json"]
    saved["seller-7"]["coupang"]["COUPANG_VENDOR_ID"] = "A00NEW"
    market["coupang"] = [_order("7004", box="2")]
    assert not seller.post("/seller/orders/sync").get_json()["ok"]
    assert _find(orders_mem, "7004")["items_json"] == first and _find(orders_mem, "7004")["status"] == "account_hold"


def test_unreadable_market_is_reported_not_skipped(orders_mem, saved, market, seller):  # noqa: F811
    saved["seller-7"]["smartstore"] = {}                     # 저장은 돼 있는데 풀지 못함
    market["coupang"] = [_order("7006")]
    data = seller.post("/seller/orders/sync").get_json()
    assert not data["ok"] and data["results"]["coupang · 내 가게"]["status"] == "ok"
    assert "다시 저장" in data["results"]["smartstore"]["error"]


def test_new_naver_app_for_the_same_store_keeps_working(orders_mem, saved, market, seller, monkeypatch):  # noqa: F811
    from src.seller_console.orders import sync_service as ss
    monkeypatch.setattr(ss, "OWN_SYNC_GAP_SEC", 0)
    saved["seller-7"] = {"smartstore": dict(NAVER)}
    market["smartstore"] = [_order("2026122500002", "smartstore")]
    seller.post("/seller/orders/sync")
    saved["seller-7"]["smartstore"]["NAVER_CLIENT_ID"] = "nid-new"
    assert seller.post("/seller/orders/sync").get_json()["ok"]
    assert _find(orders_mem, "2026122500002")["status"] == "paid"


@pytest.mark.parametrize("code,keys", [("coupang", COUPANG), ("smartstore", NAVER)])
def test_store_already_read_by_someone_else_is_refused(orders_mem, saved, market, seller, code, keys):  # noqa: F811
    """같은 가게를 두 계정이 연동해도 먼저 가져온 쪽(오너 포함)의 새 주문을 가로채지 않는다."""
    import json
    from src.seller_console.orders.accounts import tag
    saved["seller-7"] = {code: dict(keys)}
    row = _row("OLD-1", "", marketplace=code)
    if code == "coupang":
        row["items_json"] = json.dumps([{"sku": "S1", "order_account": tag("coupang", "A00MINE")}])
    orders_mem.rows[:] = [row]
    market[code] = [_order("NEW-1", code), _order("OLD-1", code)]
    data = seller.post("/seller/orders/sync").get_json()
    assert not data["ok"] and "다른 고가브릿지 계정" in data["results"][code]["error"]
    assert orders_mem.rows == [row]


def test_storage_failure_is_not_called_too_soon(orders_mem, saved, market, seller, monkeypatch):  # noqa: F811
    from src.db import image_translate_queue_pg as state

    def broken(*a, **k):
        raise RuntimeError("db")
    monkeypatch.setattr(state, "state_update", broken)
    r = seller.post("/seller/orders/sync")
    assert r.status_code == 503 and "잠시 뒤" in r.get_json()["error"] and market["calls"] == []


def test_backup_keeps_the_owner_of_each_order():
    from src.db import backup
    tables = next(v for v in vars(backup).values() if isinstance(v, dict) and "orders" in v)
    assert "user_id" in tables["orders"]


def test_one_minute_gap_and_failure_message(orders_mem, saved, market, seller):  # noqa: F811
    market["fail"] = {"coupang"}
    first = seller.post("/seller/orders/sync").get_json()
    assert not first["ok"] and "연결 정보와 허용 주소를 확인해 주세요" in first["results"]["coupang · 내 가게"]["error"]
    again = seller.post("/seller/orders/sync")
    assert 0 < first["retry_after"] <= 60
    assert again.status_code == 429
    wait = again.get_json()["retry_after"]
    assert 0 < wait <= first["retry_after"]
    assert again.headers["Retry-After"] == str(wait)
    assert f"{wait}초 뒤" in again.get_json()["error"]
    assert len(market["calls"]) == 1


def test_tracking_and_status_never_reach_a_market(orders_mem, saved, market, seller):  # noqa: F811
    market["coupang"] = [_order("7005")]
    seller.post("/seller/orders/sync")
    calls = len(market["calls"])
    r = seller.post("/seller/orders/coupang/7005/tracking", json={"courier": "CJGLS", "tracking_no": "123456789012"})
    assert not r.get_json().get("ok") and _find(orders_mem, "7005")["tracking_no"] == ""
    assert seller.post("/seller/orders/coupang/7005/status", json={"next_status": "preparing"}).get_json()["ok"]
    assert len(market["calls"]) == calls


def test_sync_time_is_per_seller(orders_mem, saved, market, seller):  # noqa: F811
    from src.seller_console.orders.sync_service import last_sync_label
    seller.post("/seller/orders/sync")
    assert last_sync_label("seller-7") == "0분 전"
    assert last_sync_label() == last_sync_label("someone-else") == "기록 없음"


def test_owner_tools_do_not_count_other_sellers_sales(orders_mem):  # noqa: F811
    from src.services.smartstore_relist import _sales_index
    orders_mem.rows[:] = [_row("A", "", marketplace="smartstore"), _row("B", "seller-7", marketplace="smartstore")]
    assert _sales_index({})["S1"]["ss"] == 1


def test_hold_update_is_limited_to_the_rows_owner(monkeypatch):
    from contextlib import contextmanager
    from src.db import orders_pg
    seen = []

    class Cur:
        def execute(self, sql, args):
            seen.append((sql, args))

        def fetchone(self):
            return (1,)

    @contextmanager
    def tx():
        yield Cur()
    monkeypatch.setattr(orders_pg.pg, "tx", tx)
    row = {"order_id": "1", "marketplace": "coupang", "items_json": "[]"}
    orders_pg.mark_sync_hold({**row, "user_id": "seller-7"}, "split_hold")
    orders_pg.mark_sync_hold(row, "split_hold")
    assert [a[1][3] for a in seen] == ["seller-7", ""] and all("COALESCE(user_id, '')=%s" in s for s, _ in seen)
