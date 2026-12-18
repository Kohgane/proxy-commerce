"""fin:settings — 소싱처 발굴: 승인·거부 버튼이 실제 도메인을 싣고, 실패를 성공으로 말하지 않고, 예약 작업은 비밀값이 있어야 돈다."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

import src.discovery.scout as scout


@pytest.fixture
def client(monkeypatch):
    import src.order_webhook as wh
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    with wh.app.test_client() as c:
        yield c


def test_no_control_characters_in_any_template():
    bad = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]")
    hits = [str(p) for root in ("src/seller_console/templates", "src/templates", "src/dashboard/templates")
            for p in Path(root).rglob("*.html") if bad.search(p.read_bytes())]
    assert hits == []


def test_buttons_carry_domain_and_all_tab_shows_all(client, monkeypatch):
    rows = [{"domain": "a.com", "keyword": "k", "source": "reddit", "status": "pending", "discovered_at": "2026-12-01T00:00:00+00:00"},
            {"domain": "b.com", "keyword": "k", "source": "reddit", "status": "approved", "discovered_at": ""}]
    monkeypatch.setattr(scout, "_SHEET_ID", "x")
    monkeypatch.setattr(scout.DiscoveryScout, "get_candidates", lambda self, status="pending": [dict(r) for r in rows])
    h = client.get("/seller/discovery").get_data(as_text=True)
    for cls in ("approve-btn", "reject-btn"):
        assert re.search(r'<button type="button" class="[^"]*%s" data-domain="a\.com">' % cls, h), cls
    assert "b.com" not in h
    assert "b.com" in client.get("/seller/discovery?status=").get_data(as_text=True)


def test_run_never_reports_success_when_search_failed(client, monkeypatch):
    monkeypatch.setattr(scout, "_SHEET_ID", "")
    assert client.post("/seller/discovery/run").status_code == 409
    monkeypatch.setattr(scout, "_SHEET_ID", "x")
    monkeypatch.setattr(scout, "_get_keywords_from_sheets", lambda: ["bag"])
    monkeypatch.setattr(scout, "_get_registered_domains", lambda: set())

    def down(_kw):
        scout._search_errors.append("HTTP 403")
        return []
    monkeypatch.setattr(scout, "_search_reddit", down)
    r = client.post("/seller/discovery/run")
    assert r.status_code == 502 and r.get_json()["ok"] is False
    monkeypatch.setattr(scout, "_search_reddit", lambda _kw: [])
    assert client.post("/seller/discovery/run").get_json() == {"ok": True, "discovered": 0}


def test_writes_need_login(client, monkeypatch):
    from src.seller_console import views as V
    monkeypatch.setattr(V, "_check_auth", lambda: False)
    for p in ("run", "approve", "reject", "keywords/add", "keywords/remove"):
        assert client.post(f"/seller/discovery/{p}", json={"domain": "a.com", "keyword": "x"}).status_code == 401, p


def test_cron_needs_secret(client, monkeypatch):
    monkeypatch.setenv("ADAPTER_DRY_RUN", "0")
    ran = []
    monkeypatch.setattr(scout.DiscoveryScout, "run_once", lambda self: ran.append(1) or [])
    monkeypatch.delenv("CRON_SECRET", raising=False)
    assert client.post("/cron/discovery").status_code == 401            # 비밀값이 없으면 열어 두지 않는다
    monkeypatch.setenv("CRON_SECRET", "s3")
    assert client.get("/cron/discovery", headers={"X-Cron-Secret": "no"}).status_code == 401 and ran == []
    assert client.post("/cron/discovery", headers={"X-Cron-Secret": "s3"}).get_json()["ok"] is True and ran == [1]
