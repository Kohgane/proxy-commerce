"""tests/test_sourcing_monitor.py — 수집상품 소싱처 변화 모니터링 (가격/품절/옵션)."""
from __future__ import annotations

import os
import sys
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


@pytest.fixture
def client():
    from src.order_webhook import app
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def _sp(price=None, in_stock=None, options=None, currency="USD", method="jsonld"):
    return SimpleNamespace(price=price, in_stock=in_stock, options=options or {},
                           currency=currency, extraction_method=method)


def _item(price="100", url="https://brand.example/p/1", options=None):
    extra = {"price_original": price, "options": options or {}}
    return {"id": "it1", "url": url, "price": price, "currency": "USD",
            "title": "샘플", "extra_json": json.dumps(extra)}


def test_change_price_up_detected():
    from src.seller_console import views
    with patch("src.collectors.universal_scraper.UniversalScraper") as M:
        M.return_value.fetch.return_value = _sp(price=130, in_stock=True)
        mon = views._check_source_change(_item(price="100"))
    assert mon["change"] == "price"
    assert "가격" in mon["summary"] and "▲" in mon["summary"]


def test_change_out_of_stock_detected():
    from src.seller_console import views
    with patch("src.collectors.universal_scraper.UniversalScraper") as M:
        M.return_value.fetch.return_value = _sp(price=100, in_stock=False)
        mon = views._check_source_change(_item(price="100"))
    assert mon["change"] == "out_of_stock"
    assert "품절" in mon["summary"]


def test_change_none_when_same():
    from src.seller_console import views
    with patch("src.collectors.universal_scraper.UniversalScraper") as M:
        M.return_value.fetch.return_value = _sp(price=100, in_stock=True)
        mon = views._check_source_change(_item(price="100"))
    assert mon["change"] == "none"
    assert mon["summary"] == "변화 없음"


def test_unfetchable_is_honest_not_fake():
    from src.seller_console import views
    with patch("src.collectors.universal_scraper.UniversalScraper") as M:
        M.return_value.fetch.return_value = _sp(price=None, in_stock=None)
        mon = views._check_source_change(_item(price="100"))
    assert mon["change"] == "unknown"
    assert "확인 불가" in mon["summary"]


def test_option_size_change_detected():
    from src.seller_console import views
    with patch("src.collectors.universal_scraper.UniversalScraper") as M:
        M.return_value.fetch.return_value = _sp(price=100, in_stock=True, options={"size": ["S", "M"]})
        mon = views._check_source_change(_item(price="100", options={"size": ["S", "M", "L"]}))
    assert mon["change"] in ("options", "changed")
    assert "옵션" in mon["summary"] or "사이즈" in mon["summary"]


def test_monitor_check_endpoint(client):
    from src.seller_console import views
    item = _item(price="100")
    with patch("src.seller_console.collect_history_store.get", return_value=item), \
         patch("src.seller_console.collect_history_store.update", return_value=True), \
         patch.object(views, "_check_source_change", return_value={"change": "price", "summary": "가격 ▲", "checked_at": "2026-06-17T00:00:00"}):
        resp = client.post("/seller/sourcing/monitor/check", json={"item_id": "it1"})
    data = resp.get_json()
    assert data["ok"] is True
    assert data["results"][0]["change"] == "price"


def test_monitor_page_renders(client):
    with patch("src.seller_console.collect_history_store.list_items", return_value=[_item(price="100")]):
        resp = client.get("/seller/sourcing/monitor")
    assert resp.status_code == 200
    assert "소싱처 가격·품절 변동" in resp.get_data(as_text=True)


# 12-03 감독 3: `/cron/sourcing-monitor`·`run_auto_source_monitor`는 지웠다(부르는 곳 0) — 매일 실측은 장부 「소싱처 실측」 길 하나.
def test_cron_sourcing_monitor_route_is_gone(client):
    from src.seller_console import views
    assert not hasattr(views, "run_auto_source_monitor")
    assert client.post("/cron/sourcing-monitor").status_code in (404, 405)


@pytest.mark.parametrize("change", ["out_of_stock", "none"])
def test_stop_only_for_out_of_stock_registered_market(client, change):
    item = _item()
    item["extra_json"] = json.dumps({"monitor": {"change": change, "checked_at": "2026-12-18T18:30:00Z"},
                                     "uploaded": [{"market": "coupang:woojoo", "product_id": "14"},
                                                  {"market": "shopify", "product_id": "15"}]})
    with patch("src.seller_console.collect_history_store.list_items", return_value=[item]):
        html = client.get("/seller/sourcing/monitor").get_data(as_text=True)
    from datetime import datetime, timedelta, timezone
    year = datetime.now(timezone(timedelta(hours=9))).year
    stamp = ("2026-" if year != 2026 else "") + "12-19 03:30"
    assert stamp in html and stamp + " KST" not in html
    assert ('class="mon-stop" hidden' in html) == (change != "out_of_stock")
    assert 'data-market="coupang:woojoo"' in html and 'data-market="shopify"' not in html
    assert "쿠팡 우주대행 · 14 판매중지" in html
    assert "await pcConfirm" in html and "/seller/collect/it1/take-down" in html
    assert "confirm: true" in html and "result.ok !== true" in html


def test_monitor_cannot_stop_a_replaced_listing(client):
    item = _item()
    item["extra_json"] = json.dumps({"uploaded": [{"market": "coupang", "product_id": "99"}]})
    with patch("src.seller_console.views._get_owned_item", return_value=item), patch("src.services.market_takedown.take_down") as stop:
        response = client.post("/seller/collect/it1/take-down",
                               json={"market": "coupang", "target": ["", "14", ""], "confirm": True})
    assert response.status_code == 409
    stop.assert_not_called()
