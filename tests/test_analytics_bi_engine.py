from datetime import datetime
from types import SimpleNamespace

import pytest

from src.analytics import bi_engine as bi
from src.seller_console.net_profit import order_net_profit


@pytest.fixture
def engine(monkeypatch, tmp_path):
    monkeypatch.setenv("ANALYTICS_FALLBACK_PATH", str(tmp_path / "analytics_cache.jsonl"))
    monkeypatch.setattr(bi, "_now", lambda: datetime(2026, 5, 1, 8, tzinfo=bi.KST))
    return bi.BIEngine()


def order(at, amount, status="paid", sku="A", qty=2):
    return dict(status=status, marketplace="coupang", placed_at=at, total_krw=amount,
                landed_cost_krw=5000, items=[dict(sku=sku, title="상품 " + sku, qty=qty)])


def test_order_source_kst_quantities_and_profit(engine, monkeypatch):
    rows = [
        order("2026-04-30T15:00:00Z", 20000),
        order("2026-04-30T14:59:59", 10000, qty=4),
        order("2026-04-25T00:00:00+09:00", 30000),
        order("2026-04-24T23:59:59+09:00", 40000),
        order("2026-05-01T00:30:00+09:00", 100, "returned"),
        order("2026-05-01T00:30:00+09:00", 200, "canceled"),
        order("2026-05-01T00:30:00+09:00", None, "split_hold"),
    ]
    def fetch(self, filters, limit, offset):
        assert limit > 50 and offset == 0 and filters == {"date_to": "2026-05-01"}
        return [SimpleNamespace(to_dict=lambda r=r: r) for r in rows]
    monkeypatch.setattr("src.seller_console.orders.sync_service.OrderSyncService.list_orders", fetch)
    data = engine.build_dashboard(force_refresh=True)
    assert data["sales_summary"] == dict(today_krw=20000, week_krw=60000, month_krw=20000,
                                         channel_share={"coupang": 100000})
    assert data["excluded"] == 3
    product, = data["top_products"]
    assert product["qty"] == 10 and product["title"] == "상품 A"
    assert product["net_krw"] == sum(order_net_profit(o)["net_krw"] for o in rows[:4])
    assert not {"quality", "ad_roi", "inventory_alerts"} & data.keys()
    assert engine.build_dashboard() == data


def test_multi_item_order_never_duplicates_revenue(engine, monkeypatch):
    row = order("2026-05-01", 50000)
    row["items"].append(dict(sku="B", title="가방", qty=3))
    monkeypatch.setattr(engine, "_load_orders", lambda: [row])
    data = engine.build_dashboard()
    assert data["sales_summary"]["today_krw"] == 50000
    assert [p["qty"] for p in data["top_products"]] == [3, 2]
    assert all(p["net_krw"] is None and p["revenue"] is None for p in data["top_products"])


def test_failed_read_is_not_cached_as_zero(engine, monkeypatch):
    from src.order_webhook import app
    def fail(self, **kwargs):
        self.list_failed = True
        return []
    monkeypatch.setattr("src.seller_console.orders.sync_service.OrderSyncService.list_orders", fail)
    with app.test_client() as client:
        response = client.get("/seller/analytics?force_refresh=1")
    html = response.get_data(as_text=True)
    assert response.status_code == 503 and "불러오지 못했어요" in html
    assert "오늘 매출" not in html and "ROAS" not in html
    assert not engine._fallback.exists()


def test_sales_render_real_totals_only(engine, monkeypatch):
    from src.order_webhook import app
    monkeypatch.setattr(bi.BIEngine, "_load_orders", lambda self: [order("2026-05-01", 23456)])
    with app.test_client() as client:
        html = client.get("/seller/analytics").get_data(as_text=True)
    assert "23,456원" in html and "예상 순이익" in html and "상품 A" in html
    assert "ROAS" not in html and "지연 0건" not in html and "환불 0%" not in html
    # 폰에서는 숫자마다 이름표(data-label)가 붙은 한 줄로 접힌다 — 개편(2026-12-23) 뒤 표 이름은 an-table
    assert 'data-label="예상 순이익"' in html and 'class="table pc-swiss-table an-table"' in html and "쿠팡" in html


def test_bad_date_never_counts_as_today(engine, monkeypatch):
    from src.seller_console.orders.sheets_adapter import OrderSheetsAdapter
    monkeypatch.setattr(OrderSheetsAdapter, "_visible_rows", staticmethod(lambda viewer: [
        dict(order_id="test", marketplace="coupang", placed_at="bad", total_krw="20000", status="paid")
    ]))
    assert engine._load_orders() == []
