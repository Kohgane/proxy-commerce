"""오너 12-19 「올려」 — 손해로 팔리는 줄 중 30%↑ 검증을 통과한 줄만 맞춘가로 올린다(손 탭과 같은 길)."""
import time

import pytest


@pytest.fixture
def state(monkeypatch):
    from src.db import image_translate_queue_pg as st
    s = {}
    monkeypatch.setattr(st, "state_get", lambda k: s.get(k))
    monkeypatch.setattr(st, "state_set", lambda k, v: s.__setitem__(k, v))
    monkeypatch.setattr(st, "state_update", None, raising=False)
    from src.utils import bg_job
    monkeypatch.setattr(bg_job, "start", lambda name, fn: (True, {}))
    return s


def _row(c, pct, **kw):
    r = {"origin_no": "o" + c, "channel_no": c, "name": "p" + c, "sale_price": 100, "fit_price": int(100 * (1 + pct / 100)), "fit_pct": pct,
         "margin": -5, "floor": 25, "cost_live": True, "below": True, "neg": True, "stock": 3, "odd": "", "check": "", "src_state": "",
         "dup_of": "", "rereg": False}
    r.update(kw)
    return r


def test_only_loss_rows_that_passed_big_check_are_raised(state, monkeypatch):
    from src.services import ss_sale_margin as SM
    state[SM.PLAN_KEY.format("gocosmos")] = {"rows": [
        _row("1", 50),                                   # 손해 · 검증 통과 → 올림
        _row("2", 60, margin=3, neg=False),              # 손해 아님(마진 미달) → 안 건드림
        _row("3", 70, check="실측 가격 이상"),            # 검증 못 통과 → 안 건드림
        _row("4", 20),                                   # 30% 이하는 매일 자동 길 몫 → 여기 아님
        _row("5", 55, url_by_name=True),                 # 이름으로만 찾은 주소 → 안 건드림(odd)
        _row("6", 52, odd="변형을 몰라 가장 비싼 변형 값으로 잼"),
    ]}
    sent = []
    monkeypatch.setitem(SM._RUNNER, "gocosmos", lambda t: sent.append(t["channel_no"]) or {"ok": True})
    out = SM.big_run("gocosmos")
    assert out["ok"] and out["n"] == 1
    key = SM.RUN_KEY.format("gocosmos")
    from src.services import durable_job as DJ
    SM._step(key, DJ.get(key), time.time() + 5)
    assert sent == ["1"]


def test_big_run_stops_when_locked_running_or_nothing_to_raise(state, monkeypatch):
    from src.services import ss_sale_margin as SM
    state[SM.PLAN_KEY.format("chezgoga")] = {"rows": [_row("1", 50)]}
    monkeypatch.setattr(SM, "authority", lambda s: {"locked": True, "line": "권한"})
    assert SM.big_run("chezgoga")["why"].startswith("권한 뒤")
    monkeypatch.setattr(SM, "authority", lambda s: {"locked": False})
    assert SM.big_run("nope")["ok"] is False
    state[SM.PLAN_KEY.format("chezgoga")] = {"rows": [_row("1", 20, margin=3, neg=False)]}
    assert SM.big_run("chezgoga")["why"] == "올릴 줄 없음"


def test_big_run_skips_rows_already_raised_today_and_respects_cap(state, monkeypatch):
    from src.services import ss_sale_margin as SM
    state[SM.PLAN_KEY.format("chezgoga")] = {"rows": [_row(str(i), 50 + i) for i in range(1, 6)]}
    state[SM.DONE_KEY.format("chezgoga")] = {"rows": [{"mode": "price_big", "channel_no": "1", "at": SM._now()}]}
    monkeypatch.setitem(SM._RUNNER, "chezgoga", lambda t: {"ok": True})
    out = SM.big_run("chezgoga", cap=2)
    assert out["ok"] and out["n"] == 2


def test_oneshot_op_is_registered_and_routes_to_big_run(monkeypatch):
    from src.services import oneshot_ops as O
    from src.services import ss_sale_margin as SM
    assert "sale_big_run" in O.OPS
    seen = {}
    monkeypatch.setattr(SM, "big_run", lambda store, cap=20, **k: seen.update(store=store, cap=cap) or {"ok": True})
    assert O._run({"op": "sale_big_run", "item_id": "x", "store": "gocosmos", "cap": 5})["ok"]
    assert seen == {"store": "gocosmos", "cap": 5}
