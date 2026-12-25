"""오너 브리프 2026-12-16 21:14 · 6 — 헬스체크 「키 만료 임박」: 아는 날짜만 · 모르면 「미확인」 · 키 값은 안 읽는다."""
import json
from datetime import date

import pytest


@pytest.fixture
def store(monkeypatch):
    from src.db import image_translate_queue_pg as st
    mem = {}
    monkeypatch.setattr(st, "state_get", lambda k: dict(mem.get(k) or {}))
    monkeypatch.setattr(st, "state_set", lambda k, v: mem.__setitem__(k, json.loads(json.dumps(v))))
    return mem


def test_levels_by_days_left_and_unknown_is_not_guessed(store):
    from src.services import key_expiry as KE
    s = KE.status(date(2026, 12, 16))
    by = {r["name"]: r for r in s["rows"]}
    assert by["coupang:gogane"]["level"] == "ok" and by["coupang:gogane"]["days_left"] == 161
    assert by["coupang:woojoo"]["level"] == "unknown" and by["coupang:woojoo"]["expires"] is None
    assert s["level"] == "ok" and s["unknown"] == ["coupang:woojoo"] and s["soon"] == []
    assert KE.status(date(2027, 5, 13))["level"] == "soon"
    assert KE.status(date(2027, 5, 24))["level"] == "urgent"
    late = KE.status(date(2027, 5, 27))
    assert late["level"] == "expired" and late["soon"] == ["coupang:gogane"]


def test_ops_row_and_env_override_the_table(store, monkeypatch):
    from src.services import key_expiry as KE, oneshot_ops as O
    out = O._run({"op": "key_expiry_set", "name": "coupang:woojoo", "expires": "2026-12-20", "why": "윙 화면"})
    assert out["ok"] and out["expires"] == "2026-12-20"
    s = KE.status(date(2026, 12, 16))
    assert s["level"] == "soon" and s["soon"] == ["coupang:woojoo"] and s["unknown"] == []
    assert not KE.set_expiry("coupang:woojoo", "곧")["ok"] and not KE.set_expiry("나쁜 이름!", "2027-01-01")["ok"]
    monkeypatch.setenv("KEY_EXPIRES_COUPANG_WOOJOO", "2027-06-01")
    assert {r["name"]: r for r in KE.status(date(2026, 12, 16))["rows"]}["coupang:woojoo"]["src"] == "env"
    assert KE.set_expiry("coupang:woojoo", "")["ok"]                    # 빈 날짜 = 모름으로 되돌림


def test_deep_health_carries_keys_line(store, monkeypatch):
    from src.order_webhook import app
    app.config["TESTING"] = True
    c = app.test_client()
    assert c.get("/health/deep").get_json()["keys"].keys() == {"level"}      # 로그인 없이는 임박 여부만(이름·날짜 0)
    with c.session_transaction() as s:
        s.update(user_id="health-admin", user_role="admin")
    d = c.get("/health/deep").get_json()
    assert "keys" in d and d["keys"]["level"] in ("ok", "soon", "urgent", "expired", "unknown")
    assert "coupang:gogane" in json.dumps(d["keys"])
