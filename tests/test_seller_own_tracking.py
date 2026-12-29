"""셀러가 **자기 키로** 자기 주문의 송장을 보낸다. 기본은 닫혀 있고, 열어도 남의 주문·오너 키는 쓰지 않는다."""
from __future__ import annotations

import json
import time

import pytest

from tests.test_seller_own_orders import NAVER, _find, market, saved, seller  # noqa: F401
from tests.test_z7_orders_scope import OTHER_ROW, OWNER_ROW, _row, env, orders_mem  # noqa: F401

SEND = {"courier": "CJGLS", "tracking_no": "123456789012"}


def _own_row(order_id, market="coupang", *, user="seller-7", ident="A00MINE", status="preparing"):  # noqa: F811
    from src.seller_console.orders.accounts import tag
    row = _row(order_id, user, status=status, marketplace=market)
    row["items_json"] = json.dumps([{"sku": "S1", "title": "내 상품", "qty": 1, "order_account": tag(market, ident),
                                     "options": {"shipment_box_id": "222", "vendor_item_id": "333",
                                                 "cancel_count": 0, "hold_count_for_cancel": 0}}])
    return row


@pytest.fixture()
def sent(monkeypatch, market, orders_mem):  # noqa: F811
    """마켓 송장 호출 흉내 — 어떤 키로 나갔는지 남긴다."""
    box = {"calls": [], "answer": {"ok": True, "http_status": 200, "body": "", "error": ""}}
    from src.seller_console.market_adapters.coupang_adapter import CoupangAdapter
    from src.seller_console.market_adapters.smartstore_adapter import SmartStoreAdapter

    def cp(self, order_id, **kw):
        box["calls"].append(("coupang", self.order_credentials, order_id, kw))
        return box["answer"]

    def ss(self, order_id, **kw):
        store = self.order_store
        box["calls"].append(("smartstore", store and (store.client_id, store.client_secret), order_id, kw))
        return box["answer"]
    monkeypatch.setattr(CoupangAdapter, "update_tracking", cp)
    monkeypatch.setattr(SmartStoreAdapter, "update_tracking", ss)
    orders_mem.upsert_rows([_own_row("7101")])
    return box


@pytest.fixture()
def opened(monkeypatch):
    monkeypatch.setenv("SELLER_TRACKING_SEND_ENABLED", "1")


def _send(client, order_id, market="coupang", body=SEND):  # noqa: F811
    return client.post(f"/seller/orders/{market}/{order_id}/tracking", json=body)


@pytest.mark.parametrize("value", [None, "", "0", "true"])
def test_closed_by_default(orders_mem, saved, sent, seller, monkeypatch, value):  # noqa: F811
    monkeypatch.delenv("SELLER_TRACKING_SEND_ENABLED", raising=False)
    if value is not None:
        monkeypatch.setenv("SELLER_TRACKING_SEND_ENABLED", value)
    assert "준비 중" in _send(seller, "7101").get_json()["error"]
    page = seller.get("/seller/orders").get_data(as_text=True)
    assert "openTrackingModal(" not in page and 'id="bulkTrackingButton"' not in page and "송장 전송은 준비 중" in page
    assert "data-mobile-track" not in seller.get("/seller/m?tab=orders").get_data(as_text=True)
    item = {"marketplace": "coupang", "order_id": "7101", **SEND}
    assert seller.post("/seller/orders/bulk/tracking/preview", json={"items": [item]}).status_code == 403
    assert seller.post("/seller/orders/coupang/7101/tracking/recheck", json={}).status_code == 403
    assert seller.get("/seller/orders?tracking_hold=1").status_code == 403
    assert not seller.post("/seller/orders/bulk/tracking", json={"items": [item]}).get_json()["ok"]
    assert sent["calls"] == [] and _find(orders_mem, "7101")["tracking_no"] == ""


def test_sends_with_the_sellers_own_keys(orders_mem, saved, sent, opened, seller):  # noqa: F811
    page = seller.get("/seller/orders").get_data(as_text=True)
    assert "openTrackingModal(" in page and 'id="bulkTrackingButton"' in page and "송장 전송은 준비 중" not in page
    assert 'id="pendingPanel"' not in page                                  # 오너 두 가게 조회 도구는 그대로 오너만
    phone = seller.get("/seller/m?tab=orders").get_data(as_text=True)
    assert 'data-mobile-track="coupang"' in phone and 'id="mobileTracking"' in phone and "송장 전송은 준비 중" not in phone
    data = _send(seller, "7101").get_json()
    assert data["ok"] and data["local_ok"], data
    (code, keys, oid, kw), = sent["calls"]
    assert (code, keys, oid) == ("coupang", ("ak-mine", "sk-mine", "A00MINE"), "7101")
    assert kw["shipment_box_id"] == "222" and kw["tracking_no"] == SEND["tracking_no"]
    row = _find(orders_mem, "7101")
    assert row["tracking_no"] == SEND["tracking_no"] and row["status"] == "shipped" and row["user_id"] == "seller-7"
    _send(seller, "7101")
    assert len(sent["calls"]) == 1                                          # 이미 보낸 주문은 다시 보내지 않는다


def test_smartstore_pair(orders_mem, saved, sent, opened, seller):  # noqa: F811
    saved["seller-7"] = {"smartstore": dict(NAVER)}
    orders_mem.upsert_rows([_own_row("2026122600001", "smartstore", ident="nid-mine", status="paid")])
    assert _send(seller, "2026122600001", "smartstore", {"courier": "CJGLS", "tracking_no": "123456789012"}).get_json()["ok"]
    assert [c[:2] for c in sent["calls"]] == [("smartstore", ("nid-mine", "nsec-mine"))]
    assert "내 키" in _send(seller, "7101").get_json()["error"]               # 키를 뺀 마켓으로는 안 나간다
    assert len(sent["calls"]) == 1


def test_never_touches_other_peoples_orders(orders_mem, saved, sent, opened, seller):  # noqa: F811
    for oid in (OWNER_ROW, OTHER_ROW, "NOPE"):
        assert _send(seller, oid).status_code == 404
        item = {"marketplace": "coupang", "order_id": oid, **SEND}
        assert seller.post("/seller/orders/bulk/tracking/preview", json={"items": [item]}).status_code == 400
        assert not seller.post("/seller/orders/bulk/tracking", json={"items": [item]}).get_json()["ok"]
        assert seller.post(f"/seller/orders/coupang/{oid}/tracking/recheck", json={}).status_code == 409
    assert sent["calls"] == []


@pytest.mark.parametrize("market_code", ["shopify", "woocommerce", "11st"])
def test_other_markets_stay_closed(orders_mem, saved, sent, opened, seller, market_code):  # noqa: F811
    orders_mem.upsert_rows([_row("1001", "seller-7", marketplace=market_code)])
    assert not _send(seller, "1001", market_code).get_json()["ok"]
    assert sent["calls"] == []


def test_order_from_an_earlier_market_account_is_not_sent(orders_mem, saved, sent, opened, seller):  # noqa: F811
    saved["seller-7"]["coupang"]["COUPANG_VENDOR_ID"] = "A00NEW"
    assert "주문 계정" in _send(seller, "7101").get_json()["error"]
    saved["seller-7"]["coupang"].pop("COUPANG_SECRET_KEY")                  # 못 읽는 키 — 서버 키로 채우지 않는다
    assert "내 키를 확인" in _send(seller, "7101").get_json()["error"]
    page = seller.get("/seller/orders").get_data(as_text=True)
    assert "openTrackingModal(" not in page and "저장한 연결 정보를 확인해" in page and "준비 중이라" not in page
    assert sent["calls"] == [] and _find(orders_mem, "7101")["tracking_no"] == ""


def test_bulk_preview_and_send(orders_mem, saved, sent, opened, seller):  # noqa: F811
    items = [{"marketplace": "coupang", "order_id": "7101", "courier": "CJ대한통운", "tracking_no": SEND["tracking_no"]}]
    r = seller.post("/seller/orders/bulk/tracking/preview", json={"items": items}).get_json()
    assert r["ok"], r
    assert r["items"][0]["store"] == "내 가게" and r["items"][0]["courier"] == "CJGLS" and sent["calls"] == []
    assert seller.post("/seller/orders/bulk/tracking", json={"items": r["items"]}).get_json()["ok"]
    assert len(sent["calls"]) == 1


def test_unknown_answer_is_held_then_rechecked_with_own_keys(orders_mem, saved, sent, market, opened, seller, monkeypatch):  # noqa: F811
    sent["answer"] = {"ok": False, "http_status": 500, "body": "", "error": "?", "tracking_unknown": True}
    data = _send(seller, "7101").get_json()
    assert data["tracking_unknown"] and not data["ok"]
    assert not _send(seller, "7101").get_json()["ok"] and len(sent["calls"]) == 1      # 모르는 채로 두 번 보내지 않는다
    from src.db import image_translate_queue_pg as state
    from src.seller_console.orders import tracking_claim
    now = time.time() + 3600
    monkeypatch.setattr(tracking_claim.time, "time", lambda: now)
    page = seller.get("/seller/orders?tracking_hold=ready").get_data(as_text=True)
    assert "7101" in page and "data-tracking-recheck=" in page
    from src.seller_console.market_adapters.coupang_adapter import CoupangAdapter
    from tests.test_seller_own_orders import _order
    order = _order("7101")
    order.status, order.raw = "preparing", {"shipmentBoxId": "222"}
    order.items[0].options.update(cancel_count=0, hold_count_for_cancel=0)
    used = []

    def read(self, since=None, until=None):
        used.append(self.order_credentials)
        return [order]
    monkeypatch.setattr(CoupangAdapter, "fetch_orders_unified", read)
    r = seller.post("/seller/orders/coupang/7101/tracking/recheck", json={})
    assert r.status_code == 200 and "보류를 해제" in r.get_json()["message"], r.get_json()
    assert used == [("ak-mine", "sk-mine", "A00MINE")] and len(sent["calls"]) == 1
    assert not any(v.get("state") if isinstance(v, dict) else False for v in state._MEM_STATE.values())


def test_a_broken_identity_opens_nothing(orders_mem, sent, opened):  # noqa: F811
    """신원 판정이 깨져 주인을 모르는 보기 범위는 오너 길로도 셀러 길로도 새지 않는다."""
    from src.seller_console.orders.scope import OrderViewer
    from src.seller_console.orders.sync_service import OrderSyncService
    from src.seller_console.orders.tracking_recheck import ReviewRequired, recheck
    svc = OrderSyncService(viewer=OrderViewer(shared=False, ids=frozenset({"seller-7"})))
    assert svc.own_track_markets == ()
    assert not svc.update_tracking("7101", "coupang", **SEND)["ok"]
    with pytest.raises(ReviewRequired):
        recheck(svc, "coupang", "7101")
    assert sent["calls"] == []


@pytest.mark.parametrize("code,oid,ident,status", [
    ("coupang", "7101", "A00MINE", "preparing"),
    ("smartstore", "2026122600001", "nid-mine", "paid"),
])
def test_old_sync_cannot_reopen_sent_order(orders_mem, saved, sent, opened, seller, code, oid, ident, status):  # noqa: F811
    saved["seller-7"]["smartstore"] = dict(NAVER)
    old = _own_row(oid, code, ident=ident, status=status)
    orders_mem.upsert_rows([old])
    assert _send(seller, oid, code).get_json()["ok"]
    # 송장 등록 전에 조회한 주문이 등록 완료 뒤에 저장되는 순서.
    orders_mem.upsert_rows([old])
    _send(seller, oid, code)
    assert len(sent["calls"]) == 1
    assert _find(orders_mem, oid)["tracking_no"] == SEND["tracking_no"]
    assert _find(orders_mem, oid)["status"] == "shipped"


@pytest.mark.parametrize("bad", [
    {"cancel_count": 1}, {"hold_count_for_cancel": 1}, {"cancel_count": False},
    {"vendor_item_id": "0"}, {"shipment_box_id": ""}, "duplicate", "split", "malformed",
])
def test_invalid_box_blocks_preview_and_dispatch(orders_mem, saved, sent, opened, seller, bad):
    row = _find(orders_mem, "7101")
    lines = json.loads(row["items_json"])
    opts = lines[0]["options"]
    if isinstance(bad, dict):
        opts.update(bad)
    elif bad == "malformed":
        lines[0]["options"] = "invalid"
    else:
        other = dict(opts, vendor_item_id="0333") if bad == "duplicate" else dict(opts, shipment_box_id="444", vendor_item_id="555")
        lines.append(dict(lines[0], options=other))
    row["items_json"] = json.dumps(lines)
    item = dict(SEND, marketplace="coupang", order_id="7101")
    resp = seller.post("/seller/orders/bulk/tracking/preview", json={"items": [item]})
    assert resp.status_code == 400 and "윙" in resp.json["error"]
    assert not _send(seller, "7101").json["ok"]
    assert not sent["calls"]


@pytest.mark.parametrize("change", ["box", "cancel", "number", "subset", "token", "hold"])
def test_changed_batch_sends_nothing(orders_mem, saved, sent, opened, seller, change):
    orders_mem.upsert_rows([_own_row("7102")])
    path = "/seller/orders/bulk/tracking"
    items = [dict(marketplace="coupang", order_id=oid, courier="CJGLS", tracking_no="12345678" + oid)
             for oid in ("7101", "7102")]
    checked = seller.post(path + "/preview", json={"items": items}).json["items"]
    row = _find(orders_mem, "7102")
    if change in ("box", "cancel"):
        lines = json.loads(row["items_json"])
        lines[0]["options"].update({"shipment_box_id": "444"} if change == "box" else {"cancel_count": 1})
        row["items_json"] = json.dumps(lines)
    elif change == "number":
        checked[1]["tracking_no"] = "222222222222"
    elif change == "subset":
        checked.pop()
    elif change == "token":
        checked[1].pop("preview_token")
    else:
        row["status"] = "account_hold"
    response = seller.post(path, json={"items": checked})
    assert response.status_code == 409 and response.json["tracking_not_sent"]
    assert not sent["calls"]


@pytest.mark.parametrize("duplicate", [{"order_id": "7101", "tracking_no": "222222222222"}, {"order_id": "7102"}])
def test_raw_batch_duplicate_blocked_before_first_send(saved, sent, opened, seller, duplicate):
    item = dict(SEND, marketplace="coupang", order_id="7101")
    response = seller.post("/seller/orders/bulk/tracking", json={"items": [item, dict(item, **duplicate)]})
    assert response.status_code == 400 and response.json["tracking_not_sent"]
    assert not sent["calls"]


def test_batch_rechecks_box_after_first_market_call(orders_mem, saved, sent, opened, seller, monkeypatch):
    from src.seller_console.market_adapters.coupang_adapter import CoupangAdapter

    orders_mem.upsert_rows([_own_row("7102")])
    path = "/seller/orders/bulk/tracking"
    items = [dict(marketplace="coupang", order_id=oid, courier="CJGLS", tracking_no="12345678" + oid)
             for oid in ("7101", "7102")]
    checked = seller.post(path + "/preview", json={"items": items}).json["items"]
    original = CoupangAdapter.update_tracking

    def send(self, order_id, **kw):
        row = _find(orders_mem, "7102")
        lines = json.loads(row["items_json"])
        lines[0]["options"]["shipment_box_id"] = "999"
        row["items_json"] = json.dumps(lines)
        return original(self, order_id, **kw)

    monkeypatch.setattr(CoupangAdapter, "update_tracking", send)
    results = seller.post(path, json={"items": checked}).json["results"]
    assert results[0]["ok"] and not results[1]["ok"] and results[1]["tracking_not_sent"]
    assert [call[2] for call in sent["calls"]] == ["7101"]
