"""셀러별 나머지 저장소 4종 격리 회귀 — 경쟁 가격 · 환율 영향 · 할인가 미리보기 · 소싱처 발굴."""
from __future__ import annotations

import copy
import socket
from datetime import datetime, timedelta, timezone

import pytest

_A = "u_rem_seller_a"
_B = "u_rem_seller_b"
_OWNER = "u_rem_owner"


@pytest.fixture
def env(monkeypatch):
    def _blocked(*_a, **_k):
        raise OSError("network blocked in test")

    monkeypatch.setattr(socket.socket, "connect", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.setattr(socket, "getaddrinfo", lambda h, *_a, **_k: (_ for _ in ()).throw(socket.gaierror(h)))

    from src.order_webhook import app
    from src.db import image_translate_queue_pg as st
    from src.seller_console import collect_history_store as chs, market_credentials as mc, views as V
    import src.fx.history as fx_hist_mod
    import src.inventory.inventory_sync as inv_mod
    import src.notifications.telegram as tg_mod
    import src.utils.sheets as sheets_mod

    app.config["TESTING"] = True
    for k in ("ADMIN_EMAILS", "ADMIN_BOOTSTRAP_EMAIL", "FAMILY_EMAILS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("ADMIN_USER_IDS", _OWNER)
    monkeypatch.setenv("ADAPTER_DRY_RUN", "0")
    monkeypatch.setattr(V, "_AUTH_ENABLED", True)
    mc._shared_cache.clear()

    data = {}

    def _get(k):
        v = data.get(k)
        return copy.deepcopy(v) if v is not None else None

    def _set(k, v):
        data[k] = copy.deepcopy(v)

    def _upd(k, fn):
        nxt = fn(_get(k) or {})
        data[k] = copy.deepcopy(nxt)
        return copy.deepcopy(nxt)

    def _del(k):
        return data.pop(k, None) is not None

    monkeypatch.setattr(st, "state_get", _get)
    monkeypatch.setattr(st, "state_set", _set)
    monkeypatch.setattr(st, "state_update", _upd)
    monkeypatch.setattr(st, "state_delete", _del)

    owner_calls = []

    monkeypatch.setattr(
        sheets_mod,
        "get_worksheet",
        lambda name, *_a, **_k: (owner_calls.append(f"ws:{name}"), (_ for _ in ()).throw(AssertionError(f"ws:{name}")))[1],
    )
    monkeypatch.setattr(
        sheets_mod,
        "open_sheet",
        lambda *_a, **_k: (owner_calls.append("open_sheet"), (_ for _ in ()).throw(AssertionError("open_sheet")))[1],
    )
    monkeypatch.setattr(
        fx_hist_mod,
        "FXHistory",
        lambda *_a, **_k: (owner_calls.append("FXHistory"), (_ for _ in ()).throw(AssertionError("FXHistory")))[1],
    )
    monkeypatch.setattr(
        inv_mod,
        "InventorySync",
        lambda *_a, **_k: (owner_calls.append("InventorySync"), (_ for _ in ()).throw(AssertionError("InventorySync")))[1],
    )
    monkeypatch.setattr(
        tg_mod,
        "send_telegram",
        lambda *_a, **_k: (owner_calls.append("telegram"), (_ for _ in ()).throw(AssertionError("telegram")))[1],
    )
    chs._in_memory.clear()
    yield {"app": app, "data": data, "owner_calls": owner_calls, "chs": chs, "st": st}
    chs._in_memory.clear()
    mc._shared_cache.clear()


def _login(app, uid, role="seller"):
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = uid
        s["user_email"] = f"{uid}@example.test"
        s["user_role"] = role
    return c


class _FakeResp:
    def __init__(self, status_code=200, body=b"", json_data=None, encoding="utf-8"):
        self.status_code = status_code
        self._body = body
        self._json = json_data
        self.encoding = encoding
        self.closed = False

    def iter_content(self, chunk_size=16384):
        for i in range(0, len(self._body), chunk_size):
            yield self._body[i:i + chunk_size]

    def json(self):
        return self._json

    def close(self):
        self.closed = True


# ── 경쟁 가격 (own_competitors) ──────────────────────────────────────────────

def test_competitors_crud_isolation_validation_and_limit(env):
    from src.seller_console.own_competitors import MAX_TARGETS
    app = env["app"]
    a, b = _login(app, _A), _login(app, _B)

    for bad_url in ("javascript:alert(1)", "http://127.0.0.1/admin", "http://169.254.169.254/latest/meta-data"):
        r = a.post("/seller/pricing/competitors", json={"product_id": "coupang:1", "name": "악성", "url": bad_url})
        assert r.status_code == 400, (bad_url, r.get_json())

    r = a.post("/seller/pricing/competitors", json={
        "competitor_id": "client_id_ignored",
        "product_id": "coupang:100",
        "name": "A 경쟁사",
        "url": "https://www.coupang.com/vp/products/1",
    })
    assert r.status_code == 201, r.get_json()
    target = r.get_json()["target"]
    cid = target["competitor_id"]
    assert cid != "client_id_ignored" and target["site"] == "coupang"

    # B는 A의 대상을 보거나 수정·삭제할 수 없다.
    assert "A 경쟁사" not in b.get("/seller/pricing/competitors").get_data(as_text=True)
    assert b.post(f"/seller/pricing/competitors/{cid}/edit", json={"name": "탈취"}).status_code == 404
    assert b.post(f"/seller/pricing/competitors/{cid}/delete").status_code == 404
    assert a.post(f"/seller/pricing/competitors/{cid}/edit", json={"url": "http://127.0.0.1/x"}).status_code == 400

    # 상한 초과 400
    for i in range(MAX_TARGETS - 1):
        rr = a.post("/seller/pricing/competitors", json={"name": f"t{i}", "url": f"https://shop.example/{i}"})
        assert rr.status_code == 201
    over = a.post("/seller/pricing/competitors", json={"name": "over", "url": "https://shop.example/over"})
    assert over.status_code == 400 and f"{MAX_TARGETS}개까지" in over.get_json()["error"]
    assert env["owner_calls"] == []


def test_competitors_monitor_now_respects_safe_fetch_and_out_of_stock(env, monkeypatch):
    from src.seller_console import own_competitors as oc
    from src.utils import safe_fetch
    import src.ai.budget as budget_mod

    monkeypatch.setattr(budget_mod, "BudgetGuard", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("BudgetGuard called")))
    seen_bytes = {}

    def _fake_guarded(fn, url, **kwargs):
        assert kwargs.get("stream") is True and kwargs.get("timeout") == 6
        seen_bytes["url"] = url
        html = (
            b'<meta property="product:price:amount" content="32000">'
            b'<span>out of stock</span>' + (b"x" * (oc.MAX_HTML_BYTES + 1000))
        )
        return _FakeResp(200, body=html)

    monkeypatch.setattr(safe_fetch, "guarded", _fake_guarded)
    a = _login(env["app"], _A)
    cid = a.post("/seller/pricing/competitors", json={
        "product_id": "coupang:A1",
        "name": "모니터 대상",
        "url": "https://shop.example/p1",
    }).get_json()["target"]["competitor_id"]

    res = a.post("/seller/pricing/competitors/monitor-now", json={"competitor_id": cid})
    assert res.status_code == 200, res.get_json()
    assert 0 < res.get_json()["retry_after"] <= 60
    assert res.get_json()["result"]["captured"] == 1
    assert res.get_json()["result"]["alerts"] == 0
    repeat = a.post("/seller/pricing/competitors/monitor-now", json={})
    assert repeat.status_code == 429
    assert 0 < int(repeat.headers["Retry-After"]) == repeat.get_json()["retry_after"] <= 60
    html = a.get("/seller/pricing/competitors").get_data(as_text=True)
    assert "32,000원" in html and "품절" in html
    assert env["owner_calls"] == []


def test_competitors_storage_error_is_honest(env, monkeypatch):
    app, st = env["app"], env["st"]
    a = _login(app, _A)
    cid = a.post("/seller/pricing/competitors", json={"name": "원래", "url": "https://shop.example/1"}).get_json()["target"]["competitor_id"]

    def _boom(*_a, **_k):
        raise RuntimeError("db down")

    monkeypatch.setattr(st, "state_get", _boom)
    monkeypatch.setattr(st, "state_update", _boom)

    html = a.get("/seller/pricing/competitors").get_data(as_text=True)
    assert 'data-role="competitors-load-error"' in html
    assert a.post("/seller/pricing/competitors", json={"name": "새", "url": "https://shop.example/2"}).status_code == 503
    assert a.post(f"/seller/pricing/competitors/{cid}/edit", json={"name": "수정"}).status_code == 503
    assert a.post(f"/seller/pricing/competitors/{cid}/delete").status_code == 503
    assert a.post("/seller/pricing/competitors/monitor-now", json={}).status_code == 503


# ── 환율 영향 (own_fx_impact) ────────────────────────────────────────────────

def test_fx_impact_baseline_and_seller_isolated_reprice(env, monkeypatch):
    from src.seller_console import own_fx_impact as ofx
    app, chs, st = env["app"], env["chs"], env["st"]

    # fallback 환율은 스냅샷에 저장되지 않아 기준 미충족 안내가 보인다.
    monkeypatch.setattr("src.price.sell_fx_rates", lambda: (
        {"USDKRW": 1400.0, "JPYKRW": 9.0, "CNYKRW": 195.0},
        {"USD": {"source": "fallback"}, "JPY": {"source": "fallback"}, "CNY": {"source": "fallback"}},
    ))
    a = _login(app, _A)
    html1 = a.get("/seller/pricing/fx-impact").get_data(as_text=True)
    assert "어제와 오늘 환율 기록이 쌓이면" in html1
    assert st.state_get(ofx.SNAPSHOT_KEY) is None

    # 이틀치 live 환율 변동(USD +5%) + 셀러 A/B 각자 상품
    yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")
    st.state_set(ofx.SNAPSHOT_KEY, {"days": {yesterday: {"USD": "1400.0", "JPY": "9.0"}}})
    monkeypatch.setattr("src.price.sell_fx_rates", lambda: (
        {"USDKRW": 1470.0, "JPYKRW": 9.0, "CNYKRW": 195.0},
        {"USD": {"source": "live"}, "JPY": {"source": "live"}, "CNY": {"source": "fallback"}},
    ))
    chs.append(
        source="manual", url="https://a.example/1", title="A USD", price="10", currency="USD", image="",
        seller_id=_A, extra={"landed_krw": 20000, "uploaded": [{"market": "coupang", "product_id": "A-USD", "review": {"state": "approved", "price": 50000}}]},
    )
    chs.append(
        source="manual", url="https://b.example/2", title="B USD", price="10", currency="USD", image="",
        seller_id=_B, extra={"landed_krw": 20000, "uploaded": [{"market": "coupang", "product_id": "B-USD", "review": {"state": "approved", "price": 50000}}]},
    )
    assert a.post("/seller/pricing/rules", json={"name": "A +10%", "scope_type": "all", "action_kind": "multiply", "action_value": "1.1"}).status_code == 201

    html2 = a.get("/seller/pricing/fx-impact").get_data(as_text=True)
    assert "coupang:A-USD" in html2 and "coupang:B-USD" not in html2
    assert "+5.00%" in html2
    rp = a.post("/seller/pricing/fx-impact/reprice?dry_run=1")
    assert rp.status_code == 200, rp.get_json()
    body = rp.get_json()
    assert [x["sku"] for x in body["impacted"]] == ["coupang:A-USD"]
    assert [d["sku"] for d in body["results"]["details"]] == ["coupang:A-USD"]
    assert env["owner_calls"] == []


def test_fx_impact_storage_failure_returns_error(env, monkeypatch):
    from src.seller_console import own_pricing_rules as opr
    a = _login(env["app"], _A)
    monkeypatch.setattr(opr, "catalog_rows_for_seller", lambda _ids: (_ for _ in ()).throw(RuntimeError("db down")))
    assert 'data-role="fx-load-error"' in a.get("/seller/pricing/fx-impact").get_data(as_text=True)
    assert a.post("/seller/pricing/fx-impact/reprice?dry_run=1").status_code == 503


def test_fx_impact_snapshot_storage_failure_returns_error_not_baseline_message(env, monkeypatch):
    app, st = env["app"], env["st"]
    monkeypatch.setattr("src.price.sell_fx_rates", lambda: (
        {"USDKRW": 1450.0, "JPYKRW": 9.2, "CNYKRW": 200.0},
        {"USD": {"source": "live"}, "JPY": {"source": "live"}, "CNY": {"source": "live"}},
    ))
    monkeypatch.setattr(st, "state_get", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("db down")))
    monkeypatch.setattr(st, "state_update", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("db down")))
    a = _login(app, _A)
    html = a.get("/seller/pricing/fx-impact").get_data(as_text=True)
    assert 'data-role="fx-load-error"' in html
    assert "어제와 오늘 환율 기록이 쌓이면" not in html
    assert a.post("/seller/pricing/fx-impact/reprice?dry_run=1").status_code == 503


def test_fx_impact_blocks_mixed_sources_and_stale_dates(env, monkeypatch):
    from src.seller_console import own_fx_impact as ofx
    app, st = env["app"], env["st"]

    # 어제 live, 오늘 env(고정값) → 서로 다른 소스끼리는 비교하지 않는다.
    yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")
    st.state_set(ofx.SNAPSHOT_KEY, {"days": {yesterday: {"USD": {"rate": "1400.0", "source": "live"}}}})
    monkeypatch.setattr("src.price.sell_fx_rates", lambda: (
        {"USDKRW": 1500.0},
        {"USD": {"source": "env"}},
    ))
    changes, ready = ofx.record_and_daily_changes()
    assert ready is False and changes["USD"] == 0

    # 10일 전·9일 전만 있고 오늘 조회 실패 → 오래된 기록을 전일 대비로 보이지 않는다.
    d1 = (datetime.now(timezone.utc) - timedelta(days=10)).strftime("%Y-%m-%d")
    d2 = (datetime.now(timezone.utc) - timedelta(days=9)).strftime("%Y-%m-%d")
    st.state_set(ofx.SNAPSHOT_KEY, {"days": {
        d1: {"USD": {"rate": "1400.0", "source": "live"}},
        d2: {"USD": {"rate": "1500.0", "source": "live"}},
    }})
    monkeypatch.setattr("src.price.sell_fx_rates", lambda: ({}, {}))
    changes, ready = ofx.record_and_daily_changes()
    assert ready is False and changes["USD"] == 0


def test_competitors_cache_and_sku_datalist(env, monkeypatch):
    from src.pricing.engine import PricingEngine
    from src.seller_console import own_competitors as oc
    app, chs, st = env["app"], env["chs"], env["st"]
    a = _login(app, _A)
    chs.append(
        source="manual", url="https://a.example/1", title="datalist 상품", price="10", currency="USD", image="",
        seller_id=_A, extra={"landed_krw": 20000, "uploaded": [{"market": "coupang", "product_id": "DL-1", "review": {"state": "approved", "price": 50000}}]},
    )
    html = a.get("/seller/pricing/competitors").get_data(as_text=True)
    assert '<datalist id="sellerSkuList">' in html and 'value="coupang:DL-1"' in html

    mon = oc.OwnCompetitorMonitor(_A)
    for sku in ("coupang:1", "coupang:2", "coupang:3"):
        mon.create_target({"product_id": sku, "name": sku, "url": f"https://shop.example/{sku}"})
    calls = []
    orig_get = st.state_get

    def _counting_get(k):
        if k == f"own_competitors:{_A}":
            calls.append(k)
        return orig_get(k)

    monkeypatch.setattr(st, "state_get", _counting_get)
    eng = PricingEngine(allow_competitors=True, competitor_monitor=mon, allow_owner_sheets=False)
    for sku in ("coupang:1", "coupang:2", "coupang:3"):
        eng._get_competitor_min_price(sku)
    assert len(calls) == 1


# ── 할인가 미리보기 (marketing_campaigns) ────────────────────────────────────

def test_marketing_campaigns_uses_only_sellers_own_items_and_no_alert_class(env, monkeypatch):
    monkeypatch.setenv("DISCOUNT_CAMPAIGN_ENABLED", "1")
    monkeypatch.setenv("DISCOUNT_CAMPAIGN_MAX_PCT", "20")
    monkeypatch.setenv("DISCOUNT_CAMPAIGN_MARGIN_FLOOR_PCT", "10")
    monkeypatch.setattr("src.price.sell_fx_rates", lambda: ({"USDKRW": 1400.0}, {"USD": {"source": "live"}}))
    chs = env["chs"]
    chs.append(
        source="manual", url="https://a.example/1", title="A 할인 상품", price="10", currency="USD", image="",
        seller_id=_A, extra={"landed_krw": 20000, "stock": 100, "uploaded": [{"market": "coupang", "product_id": "A-DC", "review": {"state": "approved", "price": 80000}}]},
    )
    chs.append(
        source="manual", url="https://b.example/2", title="B 비밀 상품", price="10", currency="USD", image="",
        seller_id=_B, extra={"landed_krw": 20000, "stock": 100, "uploaded": [{"market": "coupang", "product_id": "B-DC", "review": {"state": "approved", "price": 80000}}]},
    )
    a = _login(env["app"], _A)
    html = a.get("/seller/marketing/campaigns").get_data(as_text=True)
    assert "A-DC" in html and "A 할인 상품" in html
    assert "B-DC" not in html and "B 비밀 상품" not in html
    assert "alert-warning" not in html and "alert-info" not in html
    ap = a.post("/seller/marketing/campaigns/approve", json={"sku": "coupang:A-DC", "market": "coupang"})
    assert ap.status_code == 200 and ap.get_json()["ok"] is False
    assert env["owner_calls"] == []


# ── 소싱처 발굴 (own_discovery) ──────────────────────────────────────────────

def test_discovery_isolation_limits_run_and_sourcing_hub(env, monkeypatch):
    from src.seller_console import own_discovery as od, own_sources
    from src.utils import safe_fetch
    app, chs = env["app"], env["chs"]
    a, b = _login(app, _A), _login(app, _B)

    assert a.post("/seller/discovery/keywords/add", json={"keyword": "vintage watch"}).status_code == 200
    assert "vintage watch" not in b.get("/seller/discovery/keywords").get_data(as_text=True)
    assert a.post("/seller/discovery/keywords/remove", json={"keyword": "yoga wear brand"}).status_code == 409

    for i in range(od.MAX_KEYWORDS - 1):
        assert a.post("/seller/discovery/keywords/add", json={"keyword": f"kw-{i}"}).status_code == 200
    over = a.post("/seller/discovery/keywords/add", json={"keyword": "kw-over"})
    assert over.status_code == 400 and f"{od.MAX_KEYWORDS}개까지" in over.get_json()["error"]

    # 이미 등록된 own_sources 도메인과 플랫폼 도메인은 후보에 안 들어간다.
    own_sources.add(_A, "owned-shop.example", label="내 소싱")
    scout_a = od.OwnDiscoveryScout(_A)
    assert scout_a.add_candidate("https://owned-shop.example/p") is False
    assert scout_a.add_candidate("https://amazon.com/dp/1") is False

    monkeypatch.setattr(
        safe_fetch,
        "guarded",
        lambda fn, url, **kw: _FakeResp(200, json_data={"data": {"children": [
            {"data": {"url": "https://brand-new-a.example/item"}},
            {"data": {"url": "https://www.reddit.com/r/Bags/comments/1"}},
        ]}}),
    )
    run = a.post("/seller/discovery/run")
    assert run.status_code == 200 and run.get_json()["discovered"] == 1
    assert 0 < run.get_json()["retry_after"] <= 60
    repeat = a.post("/seller/discovery/run", json={})
    assert repeat.status_code == 429
    assert 0 < int(repeat.headers["Retry-After"]) == repeat.get_json()["retry_after"] <= 60
    assert "brand-new-a.example" in a.get("/seller/discovery").get_data(as_text=True)
    assert "brand-new-a.example" not in b.get("/seller/discovery").get_data(as_text=True)
    assert b.post("/seller/discovery/approve", json={"domain": "brand-new-a.example"}).status_code == 409
    assert a.post("/seller/discovery/approve", json={"domain": "brand-new-a.example"}).status_code == 200
    assert env["owner_calls"] == []


def test_discovery_storage_error_is_honest(env, monkeypatch):
    app, st = env["app"], env["st"]
    a = _login(app, _A)
    monkeypatch.setattr(st, "state_get", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("db down")))
    monkeypatch.setattr(st, "state_update", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("db down")))
    assert 'data-role="disc-load-failed"' in a.get("/seller/discovery").get_data(as_text=True)
    assert 'data-role="kw-load-failed"' in a.get("/seller/discovery/keywords").get_data(as_text=True)
    assert a.post("/seller/discovery/keywords/add", json={"keyword": "x"}).status_code == 503
    assert a.post("/seller/discovery/keywords/remove", json={"keyword": "x"}).status_code == 503
    assert a.post("/seller/discovery/approve", json={"domain": "x.example"}).status_code == 503
    assert a.post("/seller/discovery/reject", json={"domain": "x.example"}).status_code == 503
    assert a.post("/seller/discovery/run").status_code == 503


def test_discovery_run_returns_409_when_candidate_list_is_full(env, monkeypatch):
    from src.seller_console import own_discovery as od
    from src.utils import safe_fetch
    app, st = env["app"], env["st"]
    a = _login(app, _A)
    st.state_set(f"own_discovery:{_A}", {
        "keywords": ["bags"],
        "candidates": [
            {"domain": f"old-{i}.example", "keyword": "bags", "source": "reddit", "status": "pending", "discovered_at": "2026-12-01T00:00:00+00:00"}
            for i in range(od.MAX_CANDIDATES)
        ],
    })
    monkeypatch.setattr(
        safe_fetch,
        "guarded",
        lambda fn, url, **kw: _FakeResp(200, json_data={"data": {"children": [
            {"data": {"url": "https://brand-new-full.example/item"}},
        ]}}),
    )
    res = a.post("/seller/discovery/run")
    assert res.status_code == 409
    body = res.get_json()
    assert body["ok"] is False and "가득 차" in body["error"]
    saved = st.state_get(f"own_discovery:{_A}")["candidates"]
    assert len(saved) == od.MAX_CANDIDATES
    assert not any(c["domain"] == "brand-new-full.example" for c in saved)


# ── 계정 삭제 정리 ───────────────────────────────────────────────────────────

def test_account_delete_cleans_competitors_and_discovery_only_for_target_seller(env, monkeypatch):
    from src.seller_console import market_credentials as mc, own_competitors as oc, own_discovery as od
    from src.services import account_delete as AD

    monkeypatch.setattr(mc, "_load_all", lambda _sid: {})
    monkeypatch.setattr("src.auth.apple_tokens.revoke", lambda _uid: {"step": "해당 없음"})
    monkeypatch.setattr("src.auth.password_accounts.mark_deleted", lambda *_a, **_k: 0)

    a, b = _login(env["app"], _A), _login(env["app"], _B)
    a.post("/seller/pricing/competitors", json={"name": "A", "url": "https://a.example/1"})
    b.post("/seller/pricing/competitors", json={"name": "B", "url": "https://b.example/1"})
    a.post("/seller/discovery/keywords/add", json={"keyword": "kw-a"})
    b.post("/seller/discovery/keywords/add", json={"keyword": "kw-b"})

    rec = AD.request(_A, f"{_A}@example.test")
    out = AD.execute(rec["id"], by="admin")
    assert out["steps"]["competitors"] == "삭제 1"
    assert out["steps"]["discovery"] == "삭제 1"
    assert oc.OwnCompetitorMonitor(_A).list_targets() == []
    assert [t.name for t in oc.OwnCompetitorMonitor(_B).list_targets()] == ["B"]
    assert od.OwnDiscoveryScout(_A).own_keywords() == []
    assert od.OwnDiscoveryScout(_B).own_keywords() == ["kw-b"]


def test_scan_guard_isolated_and_expires(env, monkeypatch):
    from types import SimpleNamespace
    from src.seller_console import scan_guard

    now = [1000]
    monkeypatch.setattr(scan_guard, "time", SimpleNamespace(time=lambda: now[0]))
    key = f"own_discovery:{_A}"
    env["st"].state_set(key, {"keywords": ["watch"]})
    scan_guard.reserve(key)
    scan_guard.reserve(f"own_discovery:{_B}")
    scan_guard.reserve(f"own_competitors:{_A}")
    now[0] += 59.5
    with pytest.raises(scan_guard.ScanCooldown) as caught:
        scan_guard.reserve(key)
    assert caught.value.seconds == 1
    now[0] += 0.5
    scan_guard.reserve(key)
    assert env["st"].state_get(key)["keywords"] == ["watch"]


def test_sourcing_discovery_error_is_not_empty(env, monkeypatch):
    a = _login(env["app"], _A)
    get = env["st"].state_get

    def read(key, *args, **kwargs):
        if key == f"own_discovery:{_A}":
            raise RuntimeError("private-db-error")
        return get(key, *args, **kwargs)

    monkeypatch.setattr(env["st"], "state_get", read)
    response = a.get("/seller/sourcing")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert 'data-role="candidate-load-failed"' in html and "발굴 목록을" in html
    assert "아직 보여 드릴 추천" not in html and "private-db-error" not in html


def test_scan_wait_visible_only_for_matching_seller_and_feature(env, monkeypatch):
    from types import SimpleNamespace
    from src.seller_console import scan_guard

    monkeypatch.setattr(scan_guard, "time", SimpleNamespace(time=lambda: 1000))
    a, b = _login(env["app"], _A), _login(env["app"], _B)
    for feature, route in (("own_discovery", "discovery"), ("own_competitors", "pricing/competitors")):
        env["st"].state_set(f"{feature}:{_A}", {"scan_until": 1023.1})
        assert 'data-seconds="24"' in a.get(f"/seller/{route}").get_data(as_text=True)
        assert 'data-seconds="0"' in b.get(f"/seller/{route}").get_data(as_text=True)
        env["st"].state_set(f"{feature}:{_A}", {"scan_until": 999})
        assert 'data-seconds="0"' in a.get(f"/seller/{route}").get_data(as_text=True)


@pytest.fixture
def scan_browser():
    # Playwright의 로컬 이벤트 루프는 env의 네트워크 차단 전에 만든다.
    from pathlib import Path
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as playwright:
        exe = Path("/opt/pw-browsers/chromium")
        browser = playwright.chromium.launch(executable_path=str(exe) if exe.exists() else None)
        yield browser
        browser.close()


def test_scan_buttons_wait_and_recover_without_auto_post(scan_browser, env):
    browser = scan_browser
    a = _login(env["app"], _A)
    assert a.post("/seller/pricing/competitors", json={
        "name": "가격 비교", "url": "https://shop.example/p1",
    }).status_code == 201
    for route, count in (("discovery", 1), ("pricing/competitors", 2)):
        page = browser.new_page()
        page.route("**/*", lambda r: r.abort())
        page.clock.install()
        page.set_content(a.get(f"/seller/{route}").get_data(as_text=True))
        page.evaluate("""() => {
            window.pcToast = () => {};
            window.calls = [];
            window.fetch = url => {
                calls.push(url);
                return new Promise(resolve => window.finishScan = () => resolve(
                    new Response(JSON.stringify({ok:false, retry_after:4}), {status:429})));
            };
        }""")
        buttons = page.locator("[data-scan]")
        assert buttons.count() == count
        buttons.last.click()
        assert page.locator("[data-scan]:disabled").count() == count
        page.evaluate("finishScan()")
        page.wait_for_function("document.getElementById('scanClock').textContent === '4초'")
        assert page.locator("[data-scan]:disabled").count() == count
        page.clock.fast_forward(5000)
        assert page.locator("#scanWait").is_hidden()
        assert page.locator("[data-scan]:enabled").count() == count
        assert page.evaluate("calls.length") == 1
        page.evaluate("""() => { window.fetch = () => Promise.reject(new Error("offline")); }""")
        buttons.first.click()
        page.wait_for_function("!document.querySelector('[data-scan]:disabled')")
        assert page.locator("#scanWait").is_hidden()
        page.close()
