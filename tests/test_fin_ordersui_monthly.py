"""월별 장부, 주문 필터, 개인별 수동 원가의 회귀 시험."""
import csv
import io
from decimal import Decimal

import pytest

from src.seller_console import net_profit
from src.seller_console.orders import sheets_adapter as sa


@pytest.fixture
def store(monkeypatch):
    from src.order_webhook import app
    db = sa._InMemoryOrders()
    monkeypatch.setattr(sa, "_order_backend", lambda: db)
    monkeypatch.setattr(net_profit, "_default_find", lambda: lambda market, item: {})
    client = app.test_client()
    with client.session_transaction() as session:
        session.update(user_id="worker", user_email="worker@example.com", user_role="seller")
    return client, db


def row(oid, **kw):
    return dict({"order_id": oid, "marketplace": "coupang", "status": "paid", "user_id": "worker",
                 "placed_at": "2026-11-30T15:00:00Z", "total_krw": "50000",
                 "landed_cost_krw": "30000", "shipping_fee_krw": "8000"}, **kw)


def test_month_scope_totals_and_downloads(store):
    from openpyxl import load_workbook
    client, db = store
    db.rows = [row("before", placed_at="2026-11-30T14:59:59Z"), row("start"),
               row("end", placed_at="2026-12-31T23:59:59+09:00"),
               row("after", placed_at="2026-12-31T15:00:00Z"), row("refund", status="refund_requested"),
               row("canceled", status="canceled"), row("returned", status="returned"),
               row("stranger", user_id="other"), row("bad", placed_at="invalid")]
    url = "/seller/settlement"
    html = client.get(url + "?month=2026-12").get_data(as_text=True)
    assert "23,200" in html and "3건(150,000원)" in html
    assert client.get(url + "?month=2026-13").status_code == 400
    data = client.get(url + "/export.csv?month=2026-12").data.decode("utf-8-sig")
    records = list(csv.DictReader(io.StringIO(data)))
    assert {r["주문번호"] for r in records} == {"start", "end", "refund", "canceled", "returned"}
    assert sum(int(r["순이익"] or 0) for r in records) == 23200
    xlsx = client.get(url + "/export.xlsx?month=2026-12").data
    sheet = load_workbook(io.BytesIO(xlsx)).active
    assert sheet.max_row == 6 and sum(r[9] or 0 for r in list(sheet.values)[1:]) == 23200


def test_order_cost_permissions_and_local_preservation(store):
    client, db = store
    db.rows = [row("mine"), row("theirs", user_id="other")]
    data = {"url": "https://example.org/product", "cost": "42000"}
    url = "/seller/orders/coupang/{}/cost"
    assert client.post(url.format("theirs"), json=data).status_code == 404
    assert client.post(url.format("mine"), json=dict(data, url="javascript:void(0)")).status_code == 400
    assert client.post(url.format("mine"), json=data).json["ok"]
    db.upsert_rows([row("mine", source_url="", landed_cost_krw="")])
    assert db.rows[0]["landed_cost_krw"] == "42000" and db.rows[0]["source_url"] == data["url"]
    assert db.rows[1]["landed_cost_krw"] == "30000"


def test_order_filters_and_pagination(store):
    client, db = store
    db.rows = [row(f"shop{i}", marketplace="woocommerce", tracking_no="X456") for i in range(51)] + [row("other")]
    filters = "?marketplace=kohganemultishop&date_to=2026-12-01&search=X456"
    html = client.get("/seller/orders" + filters).get_data(as_text=True)
    assert "전체 51건 중 1–50건" in html and "offset=50" in html
    html = client.get("/seller/orders" + filters + "&offset=50").get_data(as_text=True)
    assert "전체 51건 중 51–51건" in html and "shop50" in html
    data = client.get("/seller/orders/export.csv" + filters).data.decode("utf-8-sig")
    assert len(list(csv.DictReader(io.StringIO(data)))) == 51


def test_all_items_or_no_estimate():
    from src.price import landed_cost_krw
    order = row("mixed", landed_cost_krw="", items=[{"sku": "a", "qty": 1}, {"sku": "b", "qty": 2}])
    rates = {"USDKRW": Decimal(1350), "JPYKRW": Decimal(9)}
    prices = {"a": {"buy_price": 10, "buy_currency": "USD"}, "b": {"buy_price": 50, "buy_currency": "USD"}}
    r = net_profit.order_net_profit(order, lookup_fn=prices.get, fx_rates=rates)
    assert r["landed_cost_krw"] == round(sum(landed_cost_krw(p, "USD", fx_rates=rates) for p in [10, 50, 50]))
    for cur in ("GBP", "KRW", ""):
        prices["b"]["buy_currency"] = cur
        assert net_profit.order_net_profit(order, lookup_fn=prices.get, fx_rates=rates)["net_krw"] is None


def test_no_fake_empty_report_on_storage_failure(store, monkeypatch):
    client, db = store
    def fail():
        raise RuntimeError("read failure")
    monkeypatch.setattr(db, "all_row_dicts", fail)
    assert client.get("/seller/settlement/export.csv").status_code == 503
    assert client.get("/seller/orders").status_code == 503
