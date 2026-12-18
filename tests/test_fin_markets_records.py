"""마켓 현황은 등록 기록에 근거하며 조회자와 마켓의 경계를 지킨다."""
from src.db import market_registrations_pg as ledger
from src.seller_console import collect_history_store as store, my_listings as ml


def test_store_scope_and_market_deduplication(monkeypatch):
    monkeypatch.setattr(ledger, "enabled", lambda: False)
    monkeypatch.setattr(ledger, "_MEM", {})
    ledger.record("77", title="쿠팡 대장", owner_seller_id="seller")
    ledger.record("78", title="다른 사람", owner_seller_id="other")
    marks = [{"market": "smartstore", "product_id": "77", "review": {"state": "approved", "status_raw": "OUTOFSTOCK"}}]
    monkeypatch.setattr(store, "registered_rows", lambda **kw: [{"id": "a", "title": "가방", "extra": {"uploaded": marks}}])
    rows = ml.load({"seller"}, shared=False, sheet=False)
    assert len(rows) == 2
    assert [r["title"] for r in ml.pick(rows, state="soldout")] == ["가방"]
    assert [r["title"] for r in ml.pick(rows, store="coupang")] == ["쿠팡 대장"]
    marks.append({"market": "coupang", "product_id": "77"})
    rows = ml.load({"seller"}, shared=False, sheet=False)
    assert len(rows) == 2 and len(ml.products(rows)) == 1


def test_catalog_pagination_keeps_search_and_market(monkeypatch):
    from src.order_webhook import app
    from src.seller_console import views
    monkeypatch.setattr(views, "_check_auth", lambda: True)
    monkeypatch.setattr(ledger, "list_rows", lambda **kw: [])
    monkeypatch.setattr(ml, "sheet_items", lambda: [])
    monkeypatch.setattr(ml, "stores", lambda *a, **kw: [])
    rows = [{"id": str(i), "title": f"A&B {i:02}", "extra": {"uploaded": [
        {"market": "coupang", "product_id": str(i)},
        {"market": "smartstore", "product_id": str(i)},
    ]}} for i in range(25)]
    monkeypatch.setattr(store, "registered_rows", lambda **kw: rows)
    with app.test_client() as client:
        url = "/seller/catalog?search=A%26B&marketplace=coupang&sort=title_asc&per_page=20"
        html = client.get(url).get_data(as_text=True)
        assert "search=A%26B" in html and "store=coupang" in html
        tail = client.get(url + "&fmt=rows&offset=20").get_data(as_text=True)
        assert tail.count("data-fs-key") == 5 and "A&amp;B 24" in tail
        assert "스마트스토어" not in tail and "A&amp;B 19" not in tail


def test_shared_ledger_excludes_unrelated_sellers(monkeypatch):
    monkeypatch.setattr(ledger, "enabled", lambda: False)
    monkeypatch.setattr(ledger, "_MEM", {})
    monkeypatch.setattr("src.seller_console.market_credentials.seller_shared_reason",
                        lambda owner: "server" if owner in {"", "family"} else "")
    for key, owner in enumerate(["", "family", "me", "outsider"], start=1):
        ledger.record(str(key), title=owner or "서버", owner_seller_id=owner)
    rows = ml._ledger_rows({"me"}, True, set())
    assert {r["title"] for r in rows} == {"서버", "family", "me"}
