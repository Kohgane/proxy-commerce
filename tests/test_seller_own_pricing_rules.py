"""셀러마다 따로 두는 「가격 규칙」 — 저장소 격리 · 경쟁 가격 시트 차단 · 계정 삭제 정리 · 미리보기 계약."""
from __future__ import annotations

import copy
import socket

import pytest

_A = "u_rules_seller_a"
_B = "u_rules_seller_b"
_OWNER = "u_rules_owner"


@pytest.fixture
def env(monkeypatch):
    def _blocked(*_a, **_k):
        raise OSError("network blocked in test")

    monkeypatch.setattr(socket.socket, "connect", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.setattr(socket, "getaddrinfo", lambda h, *_a, **_k: (_ for _ in ()).throw(socket.gaierror(h)))

    from src.order_webhook import app
    from src.db import image_translate_queue_pg as st
    from src.pricing import rule as PR
    from src.seller_console import collect_history_store as chs, market_credentials as mc, views as V
    import src.utils.sheets as sheets_mod

    app.config["TESTING"] = True
    for k in ("ADMIN_EMAILS", "ADMIN_BOOTSTRAP_EMAIL", "FAMILY_EMAILS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("ADMIN_USER_IDS", _OWNER)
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

    owner_sheet_calls = []

    class _NoOwnerRules:
        def __init__(self, *a, **k):
            owner_sheet_calls.append("PricingRuleStore")
            raise AssertionError("비공유 셀러가 오너 PricingRuleStore에 닿았습니다")

    monkeypatch.setattr(PR, "PricingRuleStore", _NoOwnerRules)
    monkeypatch.setattr(
        sheets_mod,
        "get_worksheet",
        lambda name, *_a, **_k: (owner_sheet_calls.append(f"ws:{name}"), (_ for _ in ()).throw(AssertionError(f"ws:{name}")))[1],
    )
    chs._in_memory.clear()
    yield {"app": app, "data": data, "owner_calls": owner_sheet_calls, "chs": chs, "st": st}
    chs._in_memory.clear()
    mc._shared_cache.clear()


def _login(app, uid, role="seller"):
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = uid
        s["user_email"] = f"{uid}@example.test"
        s["user_role"] = role
    return c


def test_seller_crud_isolated_from_other_seller_and_owner_sheets(env):
    app = env["app"]
    a, b = _login(app, _A), _login(app, _B)

    r = a.post("/seller/pricing/rules", json={
        "name": "A 규칙",
        "priority": 10,
        "scope_type": "all",
        "action_kind": "multiply",
        "action_value": "1.1",
        "dry_run": False,
    })
    assert r.status_code == 201, r.get_json()
    rule = r.get_json()["rule"]
    assert rule["dry_run"] is True
    rid = rule["rule_id"]

    # B는 A의 규칙을 보거나 수정·삭제·토글할 수 없다.
    html_b = b.get("/seller/pricing/rules").get_data(as_text=True)
    assert "A 규칙" not in html_b
    assert b.post(f"/seller/pricing/rules/{rid}/edit", json={"name": "탈취"}).status_code == 404
    assert b.post(f"/seller/pricing/rules/{rid}/toggle").status_code == 404
    assert b.post(f"/seller/pricing/rules/{rid}/delete").status_code == 404

    # A 본인 CRUD
    assert "A 규칙" in a.get("/seller/pricing/rules").get_data(as_text=True)
    ed = a.post(f"/seller/pricing/rules/{rid}/edit", json={"name": "A 규칙 수정", "dry_run": False})
    assert ed.status_code == 200 and ed.get_json()["rule"]["name"] == "A 규칙 수정" and ed.get_json()["rule"]["dry_run"] is True
    tg = a.post(f"/seller/pricing/rules/{rid}/toggle")
    assert tg.status_code == 200 and tg.get_json()["enabled"] is False
    r2 = a.post("/seller/pricing/rules", json={"name": "A 규칙 2", "scope_type": "all", "action_kind": "add", "action_value": "1000"})
    rid2 = r2.get_json()["rule"]["rule_id"]
    ro = a.post("/seller/pricing/rules/reorder", json={"ordered_ids": [rid2, rid]})
    assert ro.status_code == 200 and ro.get_json()["ok"] is True
    assert env["owner_calls"] == []

    from src.seller_console.own_pricing_rules import OwnPricingRuleStore
    assert [x.rule_id for x in OwnPricingRuleStore(_A).list_all()] == [rid2, rid]
    assert a.post(f"/seller/pricing/rules/{rid}/delete").status_code == 200
    assert [x.rule_id for x in OwnPricingRuleStore(_A).list_all()] == [rid2]
    assert env["owner_calls"] == []


def test_page_hides_owner_admin_links_and_competitor_actions_for_invited_seller(env, monkeypatch):
    from src.pricing import rule as PR
    app = env["app"]
    seller_html = _login(app, _A).get("/seller/pricing/rules").get_data(as_text=True)
    for dead in (
        "/seller/admin/smartstore-relist",
        "/seller/admin/coupang-sale",
        "/seller/pricing/history",
        "fx_change_pct",
    ):
        assert dead not in seller_html, dead
    for keep_seller in (
        "/seller/pricing/competitors",
        "/seller/pricing/fx-impact",
        'value="match_competitor"',
        'value="competitor_minus_pct"',
    ):
        assert keep_seller in seller_html, keep_seller

    # 관리자(공유)는 기존 링크와 옵션을 모두 본다.
    class _EmptyStore:
        def list_all(self):
            return []

    monkeypatch.setattr(PR, "PricingRuleStore", _EmptyStore)
    owner_html = _login(app, _OWNER, role="admin").get("/seller/pricing/rules").get_data(as_text=True)
    for keep in (
        "/seller/admin/smartstore-relist",
        "/seller/admin/coupang-sale",
        "/seller/pricing/competitors",
        "/seller/pricing/fx-impact",
        "/seller/pricing/history",
        'value="match_competitor"',
        'value="competitor_minus_pct"',
        "fx_change_pct",
    ):
        assert keep in owner_html, keep


@pytest.mark.parametrize("payload", [
    {"name": "경쟁1", "scope_type": "all", "action_kind": "match_competitor", "action_value": "100"},
    {"name": "경쟁2", "scope_type": "all", "action_kind": "competitor_minus_pct", "action_value": "5"},
    {"name": "경쟁3", "scope_type": "all", "action_kind": "notify_only", "action_value": "0",
     "triggers": [{"kind": "competitor_min_lt_self", "margin_pct": 5}]},
])
def test_competitor_actions_and_triggers_work_with_sellers_own_monitor(env, payload):
    app = env["app"]
    a = _login(app, _A)
    r = a.post("/seller/pricing/rules", json=payload)
    assert r.status_code == 201, r.get_json()
    rid = r.get_json()["rule"]["rule_id"]
    ed = a.post(f"/seller/pricing/rules/{rid}/edit", json=payload)
    assert ed.status_code == 200, ed.get_json()
    assert env["owner_calls"] == []


def test_competitor_simulate_uses_only_own_monitor_without_sheets(env, monkeypatch):
    app, chs, st = env["app"], env["chs"], env["st"]
    monkeypatch.setattr("src.pricing.engine.PricingEngine._get_fx_rates", lambda self: {"USDKRW": 1400.0})

    chs.append(
        source="manual",
        url="https://shop-a.example/item1",
        title="A 상품",
        price="10",
        currency="USD",
        image="",
        seller_id=_A,
        extra={
            "landed_krw": 20000,
            "uploaded": [{"market": "coupang", "product_id": "A-100", "review": {"state": "approved", "price": 50000}}],
        },
    )
    st.state_set(f"own_competitors:{_A}", {
        "targets": [{"competitor_id": "ta1", "product_id": "coupang:A-100", "name": "A 경쟁", "url": "https://comp.example/a", "enabled": True, "site": "unknown"}],
        "history": {"ta1": [{"captured_at": "2026-12-26T00:00:00+00:00", "price_krw": 45000, "shipping_fee_krw": 0, "stock_status": "in"}]},
    })
    st.state_set(f"own_competitors:{_B}", {
        "targets": [{"competitor_id": "tb1", "product_id": "coupang:A-100", "name": "B 경쟁", "url": "https://comp.example/b", "enabled": True, "site": "unknown"}],
        "history": {"tb1": [{"captured_at": "2026-12-26T00:00:00+00:00", "price_krw": 12000, "shipping_fee_krw": 0, "stock_status": "in"}]},
    })
    a = _login(app, _A)
    assert a.post("/seller/pricing/rules", json={
        "name": "경쟁가 + 1000",
        "scope_type": "all",
        "action_kind": "match_competitor",
        "action_value": "1000",
    }).status_code == 201
    sim = a.post("/seller/pricing/simulate")
    assert sim.status_code == 200, sim.get_json()
    res = sim.get_json()["results"]
    assert res["evaluated"] == 1
    assert res["details"][0]["new"] == 46000
    assert env["owner_calls"] == []


def test_broken_rules_displayed_and_deletable(env):
    app, st = env["app"], env["st"]
    a = _login(app, _A)
    st.state_set(f"own_pricing_rules:{_A}", {
        "rows": [
            {"rule_id": "bad1", "name": "깨진 규칙", "action_value": "not-a-number"},
            {"name": "ID없는 깨진 규칙", "action_value": "bad"},
        ]
    })
    html = a.get("/seller/pricing/rules").get_data(as_text=True)
    assert 'data-role="broken-rules"' in html
    assert "깨진 규칙" in html and "ID없는 깨진 규칙" in html
    assert "__broken_1__" in html
    assert "삭제" in html
    assert "아직 만든 가격 규칙이 없어요" not in html
    assert a.post("/seller/pricing/rules/__broken_1__/delete").status_code == 200
    assert a.post("/seller/pricing/rules/bad1/delete").status_code == 200
    html_after = a.get("/seller/pricing/rules").get_data(as_text=True)
    assert 'data-role="broken-rules"' not in html_after
    assert "아직 만든 가격 규칙이 없어요" in html_after


def test_rule_limit_returns_400_with_limit_message(env):
    from src.pricing.rule import PricingRule
    from src.seller_console.own_pricing_rules import MAX_RULES, OwnPricingRuleStore
    app = env["app"]
    a = _login(app, _A)
    seen_ids = set()
    for i in range(MAX_RULES):
        r = a.post("/seller/pricing/rules", json={
            "rule_id": "client_fixed_id",
            "name": f"규칙 {i}",
            "scope_type": "all",
            "action_kind": "add",
            "action_value": "100",
        })
        assert r.status_code == 201, (i, r.get_json())
        seen_ids.add(r.get_json()["rule"]["rule_id"])
    assert "client_fixed_id" not in seen_ids
    assert len(seen_ids) == MAX_RULES
    over = a.post("/seller/pricing/rules", json={
        "rule_id": next(iter(seen_ids)),
        "name": "초과 규칙",
        "scope_type": "all",
        "action_kind": "add",
        "action_value": "100",
    })
    assert over.status_code == 400
    assert f"{MAX_RULES}개까지" in over.get_json()["error"]

    store = OwnPricingRuleStore(_A)
    dup = PricingRule.from_dict({
        "rule_id": next(iter(seen_ids)),
        "name": "중복 ID",
        "scope_type": "all",
        "action_kind": "add",
        "action_value": "100",
    })
    with pytest.raises(ValueError, match="같은 ID"):
        store.create(dup)


def test_fx_change_trigger_rejected_and_blocked_from_owner_sheet(env, monkeypatch):
    import src.fx.history as fx_hist_mod
    from src.pricing.engine import PricingEngine

    app = env["app"]
    a = _login(app, _A)
    payload = {
        "name": "환율 조건",
        "scope_type": "all",
        "action_kind": "notify_only",
        "action_value": "0",
        "triggers": [{"kind": "fx_change_pct", "currency": "USD", "op": ">=", "value": 3}],
    }
    r = a.post("/seller/pricing/rules", json=payload)
    assert r.status_code == 400 and "환율 변동 조건은 아직 준비 중" in r.get_json()["error"]

    ok = a.post("/seller/pricing/rules", json={"name": "기본", "scope_type": "all", "action_kind": "add", "action_value": "100"})
    rid = ok.get_json()["rule"]["rule_id"]
    ed = a.post(f"/seller/pricing/rules/{rid}/edit", json=payload)
    assert ed.status_code == 400 and "환율 변동 조건은 아직 준비 중" in ed.get_json()["error"]

    def _no_fx_history(*_a, **_k):
        raise AssertionError("FXHistory must not be called when allow_owner_sheets=False")

    monkeypatch.setattr(fx_hist_mod, "FXHistory", _no_fx_history)
    eng = PricingEngine(allow_competitors=False, allow_owner_sheets=False)
    assert eng._get_base_fx_rate("USD") is None


def test_edit_concurrent_delete_returns_404_and_corrupt_toggle_returns_400(env, monkeypatch):
    from src.seller_console.own_pricing_rules import OwnPricingRuleStore

    app, st = env["app"], env["st"]
    a = _login(app, _A)
    rid = a.post("/seller/pricing/rules", json={"name": "수정 대상", "scope_type": "all", "action_kind": "add", "action_value": "100"}).get_json()["rule"]["rule_id"]

    orig_update = OwnPricingRuleStore.update
    monkeypatch.setattr(OwnPricingRuleStore, "update", lambda self, rule: False)
    ed = a.post(f"/seller/pricing/rules/{rid}/edit", json={"name": "수정 시도"})
    assert ed.status_code == 404 and ed.get_json()["ok"] is False
    monkeypatch.setattr(OwnPricingRuleStore, "update", orig_update)

    st.state_set(f"own_pricing_rules:{_A}", {"rows": [{"rule_id": "bad1", "name": "깨짐", "action_value": "not-a-number"}]})
    tg = a.post("/seller/pricing/rules/bad1/toggle")
    assert tg.status_code == 400
    assert "삭제하고 다시 만들어" in tg.get_json()["error"]


def test_storage_failure_shows_load_error_and_returns_503_on_write(env, monkeypatch):
    app, st = env["app"], env["st"]
    a = _login(app, _A)
    rid = a.post("/seller/pricing/rules", json={"name": "유지", "scope_type": "all", "action_kind": "add", "action_value": "100"}).get_json()["rule"]["rule_id"]

    def _boom(*_a, **_k):
        raise RuntimeError("db down")

    monkeypatch.setattr(st, "state_get", _boom)
    monkeypatch.setattr(st, "state_update", _boom)

    html = a.get("/seller/pricing/rules").get_data(as_text=True)
    assert 'data-role="rules-load-error"' in html
    assert "아직 만든 가격 규칙이 없어요" not in html

    assert a.post("/seller/pricing/rules", json={"name": "새", "scope_type": "all", "action_kind": "add", "action_value": "100"}).status_code == 503
    assert a.post(f"/seller/pricing/rules/{rid}/edit", json={"name": "수정"}).status_code == 503
    assert a.post(f"/seller/pricing/rules/{rid}/toggle").status_code == 503
    assert a.post(f"/seller/pricing/rules/{rid}/delete").status_code == 503
    assert a.post("/seller/pricing/rules/reorder", json={"ordered_ids": [rid]}).status_code == 503


def test_simulate_evaluates_only_sellers_own_listed_items_without_sheets(env, monkeypatch):
    app, chs = env["app"], env["chs"]
    monkeypatch.setattr("src.pricing.engine.PricingEngine._get_fx_rates", lambda self: {"USDKRW": 1400.0})

    chs.append(
        source="manual",
        url="https://shop-a.example/item1",
        title="A 상품",
        price="10",
        currency="USD",
        image="",
        seller_id=_A,
        extra={
            "landed_krw": 20000,
            "uploaded": [{"market": "coupang", "product_id": "A-100", "review": {"state": "approved", "price": 50000}}],
        },
    )
    chs.append(
        source="manual",
        url="https://shop-b.example/item2",
        title="B 상품",
        price="10",
        currency="USD",
        image="",
        seller_id=_B,
        extra={
            "landed_krw": 20000,
            "uploaded": [{"market": "coupang", "product_id": "B-200", "review": {"state": "approved", "price": 40000}}],
        },
    )

    a = _login(app, _A)
    r = a.post("/seller/pricing/rules", json={
        "name": "A 10% 인상",
        "scope_type": "all",
        "action_kind": "multiply",
        "action_value": "1.1",
    })
    assert r.status_code == 201

    sim = a.post("/seller/pricing/simulate")
    assert sim.status_code == 200, sim.get_json()
    res = sim.get_json()["results"]
    assert res["evaluated"] == 1
    assert [d["sku"] for d in res["details"]] == ["coupang:A-100"]
    assert res["details"][0]["old"] == 50000 and res["details"][0]["new"] == 55000
    assert env["owner_calls"] == []


def test_account_delete_removes_only_that_sellers_pricing_rules(env, monkeypatch):
    from src.seller_console import market_credentials as mc
    from src.seller_console.own_pricing_rules import OwnPricingRuleStore
    from src.services import account_delete as AD

    monkeypatch.setattr(mc, "_load_all", lambda _sid: {})
    monkeypatch.setattr("src.auth.apple_tokens.revoke", lambda _uid: {"step": "해당 없음"})
    monkeypatch.setattr("src.auth.password_accounts.mark_deleted", lambda *_a, **_k: 0)

    a, b = _login(env["app"], _A), _login(env["app"], _B)
    a.post("/seller/pricing/rules", json={"name": "A 삭제 대상", "scope_type": "all", "action_kind": "add", "action_value": "100"})
    b.post("/seller/pricing/rules", json={"name": "B 유지 대상", "scope_type": "all", "action_kind": "add", "action_value": "200"})

    rec = AD.request(_A, f"{_A}@example.test")
    out = AD.execute(rec["id"], by="admin")
    assert out["steps"]["pricing_rules"] == "삭제 1"
    assert OwnPricingRuleStore(_A).list_all() == []
    assert [r.name for r in OwnPricingRuleStore(_B).list_all()] == ["B 유지 대상"]
