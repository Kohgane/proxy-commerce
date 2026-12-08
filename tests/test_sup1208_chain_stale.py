"""감독 12-08 오전 4 — 「오늘 누를 것」 위 「이어서 멈춤」 줄: 12-05에 멈춘 기록이 그 뒤 실행(350 성공)이 끝난 뒤에도 그대로 떠 있었다.

옛 실패 카드와 같은 규칙: 멈춘 시각을 찍고, 그 뒤에 같은 일이 새로 돌아 멈춤 없이 끝났으면 흐리게 + 「그 뒤 … 실행이 끝났어요」.
지금 멈춰 있는 줄(뒤 실행 없음)은 그대로 또렷하게 — 시각만 붙는다. 상태 기록은 고치지 않는다(읽기만).
"""
import os

from src.services import today_chain as TC

STOP = {"store": "gocosmos", "key": "ship", "label": "해외 출고지 맞추기", "state": "stopped", "idx": 1,
        "parts": [{"kind": "ship_probe", "n": 1}, {"kind": "ship_go", "n": 463}],
        "stopped_at": "2026-12-05T03:10:00+00:00", "halt": "same_reason", "halt_why": "같은 사유 실패 연속 5건", "halt_raw": "OUTOFSTOCK"}


def _mem(monkeypatch, mem):
    from src.db import image_translate_queue_pg as st
    monkeypatch.setattr(st, "state_get", lambda k: dict(mem.get(k) or {}))
    monkeypatch.setattr(st, "state_set", lambda k, v: mem.__setitem__(k, dict(v)))


def test_later_finished_run_marks_old_stop(monkeypatch):
    mem = {TC.KEY.format("gocosmos"): dict(STOP)}
    _mem(monkeypatch, mem)
    later = {"state": "done", "started_at": "2026-12-05T05:54:00+00:00", "finished_at": "2026-12-05T06:15:00+00:00",
             "tally": "350건 보냄 · 성공 350 · 실패 0 · 건너뜀 114"}
    monkeypatch.setattr(TC, "_part_state", lambda store, part: dict(later))
    v = TC.view("gocosmos")
    assert v["stopped_kst"] == "12-05 12:10 KST"
    assert v["later"] == {"at": "12-05 15:15 KST", "tally": "350건 보냄 · 성공 350 · 실패 0 · 건너뜀 114"}
    assert "later" not in mem[TC.KEY.format("gocosmos")]                 # 읽기만 — 기록은 그대로


def test_same_or_halted_run_is_not_a_later_run(monkeypatch):
    mem = {TC.KEY.format("gocosmos"): dict(STOP)}
    _mem(monkeypatch, mem)
    for s in ({"state": "done", "started_at": "2026-12-05T02:50:00+00:00", "finished_at": "2026-12-05T03:09:00+00:00"},     # 멈추게 한 그 실행
              {"state": "done", "started_at": "2026-12-05T05:54:00+00:00", "halt": "same_reason"},                          # 뒤에 돌았지만 또 멈춤
              {"state": "running", "started_at": "2026-12-05T05:54:00+00:00"},                                              # 아직 도는 중
              {}):
        monkeypatch.setattr(TC, "_part_state", lambda store, part, _s=s: dict(_s))
        v = TC.view("gocosmos")
        assert "later" not in v and v["stopped_kst"] == "12-05 12:10 KST", s


def test_running_and_done_states_pass_through(monkeypatch):
    for stt in ("running", "done"):
        mem = {TC.KEY.format("gocosmos"): {**STOP, "state": stt}}
        _mem(monkeypatch, mem)
        monkeypatch.setattr(TC, "_part_state", lambda store, part: (_ for _ in ()).throw(AssertionError("읽지 않는다")))
        assert "stopped_kst" not in TC.view("gocosmos")


def _screen(monkeypatch, later):
    os.environ["SELLER_CONSOLE_AUTH"] = "0"
    from src.order_webhook import app
    from src.seller_console import views as V
    from src.services import ss_sale_margin as SM
    row = {"origin_no": "o1", "channel_no": "13517946084", "name": "견본", "stock": 99, "sale_price": 89400, "list_price": 89400, "below": True,
           "cost_live": True, "fit_price": 90700, "fit_up": 1300, "fit_pct": 1.5, "margin": 23.9, "floor": 25.0, "cost": 52.0, "currency": "USD",
           "odd": "", "check": "", "src_state": "", "dup_of": "", "rereg": False, "neg": False, "conflict": ""}
    mem = {SM.PLAN_KEY.format("gocosmos"): {"ok": True, "at": "2026-12-07T15:01:00+00:00", "rows": [row], "total": 1, "read": 1},
           "smartstore_relist:plan:gocosmos": {"ok": True, "at": "A", "rows": [], "room": None, "on": 0, "skip": 0, "limit": 1000, "now_count": 1, "by_reason": {}},
           TC.KEY.format("gocosmos"): dict(STOP)}
    _mem(monkeypatch, mem)
    monkeypatch.setattr(V, "_is_admin_user", lambda: True)
    monkeypatch.setattr(TC, "_part_state", lambda store, part: dict(later))
    with app.test_client() as c:
        return c.get("/seller/admin/smartstore-relist?store=gocosmos", headers={"Accept": "text/html"}).get_data(as_text=True)


def test_screen_dims_old_stop_and_says_later_run_finished(monkeypatch):
    h = _screen(monkeypatch, {"state": "done", "started_at": "2026-12-05T05:54:00+00:00", "finished_at": "2026-12-05T06:15:00+00:00",
                              "tally": "350건 보냄 · 성공 350 · 실패 0 · 건너뜀 114"})
    line = h.split('data-role="rl-today-chain"', 1)[0].rsplit("<p", 1)[1] + h.split('data-role="rl-today-chain"', 1)[1].split("</p>", 1)[0]
    assert "run-stale" in line and 'data-later="1"' in line
    assert "12-05 12:10 KST 기록" in line and "그 뒤 12-05 15:15 KST 실행이 끝났어요" in line and "성공 350" in line
    assert "같은 사유 실패 연속 5건" in line and "지금 멈춰 있는 게 아니에요" in line          # 원문은 지우지 않는다


def test_screen_keeps_current_stop_sharp(monkeypatch):
    from src.services import run_age as RA
    monkeypatch.setattr(RA, "build_since", lambda: {})                   # 「지금 배포 전 기록」 규칙은 따로 있다 — 여기선 뒤 실행 유무만 본다
    h = _screen(monkeypatch, {})
    line = h.split('data-role="rl-today-chain"', 1)[0].rsplit("<p", 1)[1] + h.split('data-role="rl-today-chain"', 1)[1].split("</p>", 1)[0]
    assert "run-stale" not in line and "data-later" not in line
    assert "12-05 12:10 KST 기록" in line and "같은 사유 실패 연속 5건" in line and "실행이 끝났어요" not in line
