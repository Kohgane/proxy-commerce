"""감독 12-08 「오늘 누를 것」 다섯 단계 실행 후속.

1. 해외 출고지 맞추기 — 화면 건수(#1115)만 재입고 대기 줄을 뺐고 **실제 보내는 목록은 그대로**였다.
   화면 · 이어서 누르기(today_chain) · 실행(SW.start)이 같은 목록(`SW.sendable`)을 쓴다.
3. 실행 기록 카드에 「건너뜀 2」 숫자만 있고 사유가 없었다 — 줄마다 사유 원문.
4. 판매 재개가 끝난 뒤에도 「판매 재개 4건」이 남았다(목록 미갱신) — 실제로 켠 줄은 「켤 것」에서 뺀다.
"""
import os

from src.services import today_chain as TC


def _mem(monkeypatch, mem):
    from src.db import image_translate_queue_pg as st
    monkeypatch.setattr(st, "state_get", lambda k: dict(mem.get(k) or {}))
    monkeypatch.setattr(st, "state_set", lambda k, v: mem.__setitem__(k, dict(v)))


# ── 1. 재입고 대기 줄은 싣지 않는다 ─────────────────────────────────────────

def _ship_mem(held=("o2", "o3"), switched=()):
    from src.services import ss_ship_switch as SW
    want = {"shippingAddressId": 9, "deliveryType": "DELIVERY"}
    return {SW.PLAN_KEY.format("gocosmos"): {"ok": True, "at": "A", "want": want, "probe": {"ok": True, "plan_at": "A"},
                                            "targets": [{"origin_no": f"o{i}", "channel_no": f"c{i}", "name": f"상품{i}", "before": "1"} for i in (1, 2, 3, 4)]},
            SW.HELD_KEY.format("gocosmos"): {"rows": {o: {"raw": "판매 상태 「OUTOFSTOCK」"} for o in held}, "seeded": True},
            SW.DONE_KEY.format("gocosmos"): {"rows": [{"origin_no": o} for o in switched]}}


def test_sendable_leaves_out_held_and_already_switched_rows(monkeypatch):
    from src.services import ss_ship_switch as SW
    _mem(monkeypatch, _ship_mem())
    monkeypatch.setattr(SW, "switched", lambda store: [{"origin_no": "o4"}])
    assert [r["origin_no"] for r in SW.sendable("gocosmos")] == ["o1"]


def test_start_sends_only_sendable_rows_and_count_matches_the_screen(monkeypatch):
    """★ #1115 뒤 화면 버튼의 건수는 재입고 대기를 뺀 수다 — 실행이 그 줄을 다시 실으면 「건수가 바뀌었어요」로 막히거나 전부 건너뛴다."""
    from src.services import ss_ship_switch as SW, durable_job as DJ
    _mem(monkeypatch, _ship_mem())
    begun = {}
    monkeypatch.setattr(SW, "switched", lambda store: [])
    monkeypatch.setattr(SW, "locked", lambda store: {"locked": False})
    monkeypatch.setattr(DJ, "status", lambda key: {})
    monkeypatch.setattr(DJ, "begin", lambda key, kind, rec, by_uid="": begun.update(rec) or {"started": True})
    r = SW.start("gocosmos", 2, "오너")                                   # 화면이 센 수 = 2(o1 · o4)
    assert r["ok"] and r["total"] == 2
    assert [t["origin_no"] for t in begun["targets"]] == ["o1", "o4"]
    assert SW.start("gocosmos", 4, "오너")["ok"] is False                 # 옛 수(재입고 대기 포함)로는 안 나간다


def test_start_has_nothing_to_send_when_every_row_waits_for_restock(monkeypatch):
    from src.services import ss_ship_switch as SW, durable_job as DJ
    _mem(monkeypatch, _ship_mem(held=("o1", "o2", "o3", "o4")))
    monkeypatch.setattr(SW, "switched", lambda store: [])
    monkeypatch.setattr(SW, "locked", lambda store: {"locked": False})
    monkeypatch.setattr(DJ, "status", lambda key: {})
    monkeypatch.setattr(DJ, "begin", lambda *a, **k: (_ for _ in ()).throw(AssertionError("보내면 안 된다")))
    assert SW.start("gocosmos", None, "오너")["ok"] is False


def test_chain_ship_step_counts_and_carries_only_sendable_rows(monkeypatch):
    from src.services import ss_ship_switch as SW
    _mem(monkeypatch, _ship_mem())
    monkeypatch.setattr(SW, "switched", lambda store: [])
    assert TC.parts("gocosmos", "ship") == [{"kind": "ship_go", "n": 2}]
    _mem(monkeypatch, _ship_mem(held=("o1", "o2", "o3", "o4")))
    assert TC.parts("gocosmos", "ship") == []                             # 전부 재입고 대기면 이어서 누를 것이 없다(전엔 114건을 싣고 5건째에 멈췄다)


def test_restock_path_still_sends_held_rows_that_came_back(monkeypatch):
    """재입고 대기 줄은 버려지는 게 아니다 — 판매중으로 돌아오면 매일 실측 뒤 자동으로 맞추는 길은 그대로."""
    from src.services import ss_ship_switch as SW, durable_job as DJ
    _mem(monkeypatch, _ship_mem())
    begun = {}
    monkeypatch.setattr(SW, "switched", lambda store: [])
    monkeypatch.setattr(SW, "locked", lambda store: {"locked": False})
    monkeypatch.setattr(DJ, "status", lambda key: {})
    monkeypatch.setattr(DJ, "begin", lambda key, kind, rec, by_uid="": begun.update(rec) or {"started": True})
    r = SW.restock_switch("gocosmos", ["c2"])
    assert r["ok"] and [t["origin_no"] for t in begun["targets"]] == ["o2"]


# ── 4. 방금 켠 줄은 「켤 것」이 아니다 ──────────────────────────────────────

def _plan(room=10):
    rows = [{"origin_no": f"o{i}", "channel_no": f"c{i}", "name": f"상품{i}", "action": "on", "tier": 1, "ship": "domestic",
             "exclude": [], "exclude_detail": []} for i in (1, 2, 3, 4)]
    rows.append({"origin_no": "o9", "channel_no": "c9", "name": "뺀 줄", "action": "skip", "tier": 1, "ship": "domestic",
                 "exclude": ["margin_low"], "exclude_detail": [""]})
    return {"ok": True, "at": "A", "rows": rows, "on": 4, "skip": 1, "on_now": 4, "on_after_auth": 0, "room": room, "by_reason": {"margin_low": 1}}


def _run(done, **kw):
    return {"state": "finished", "plan_at": "A", "probe": False, "finished_at": "2026-12-08T02:49:32+00:00", "done": done, **kw}


def test_rows_actually_turned_on_leave_the_to_turn_on_list():
    from src.services import smartstore_relist as SR
    p = _plan()
    n = SR._apply_resumed(p, _run([{"channel_no": "c1", "ok": True, "skipped": False}, {"channel_no": "c2", "ok": True, "status_only": True},
                                   {"channel_no": "c3", "ok": True, "skipped": True, "raw": "다른 손이 바꿈 — 건너뜀"},
                                   {"channel_no": "c4", "ok": False, "raw": "네이버 거부"}]))
    by = {x["channel_no"]: x for x in p["rows"]}
    assert n == 2
    assert by["c1"]["action"] == by["c2"]["action"] == "skip" and by["c1"]["exclude"] == ["resumed"]
    assert "12-08 02:49 UTC 실행에서 켬" in by["c1"]["exclude_detail"][0]
    assert by["c3"]["action"] == by["c4"]["action"] == "on"               # 건너뜀·실패 줄은 다시 보낼 수 있어야 한다
    assert p["on"] == 2 and p["on_now"] == 2 and p["skip"] == 3 and p["by_reason"]["resumed"] == 2
    assert p["room"] == 8                                                  # 켠 만큼 빈자리가 줄었다
    assert SR._apply_resumed(p, _run([{"channel_no": "c1", "ok": True}])) == 0   # 두 번 적용해도 그대로


def test_other_runs_do_not_touch_the_list():
    from src.services import smartstore_relist as SR
    ok = [{"channel_no": "c1", "ok": True}]
    for rec in (_run(ok, probe=True), _run(ok, state="running"), _run(ok, plan_at="B"), _run(ok, plan_at=""), {}):
        p = _plan()
        assert SR._apply_resumed(p, rec) == 0 and p["on"] == 4, rec


def test_resumed_rows_cannot_be_moved_back_by_hand():
    from src.services import smartstore_relist as SR
    assert "resumed" in SR.LOCKED and "resumed" in SR.REASON_KO


def test_plan_read_and_start_and_chain_all_see_the_same_shorter_list(monkeypatch):
    """★ 오늘(12-08 11:49) 고코스모스 — 4건 성공 뒤에도 「판매 재개 4건」이 남았다. 끝난 실행 기록만 있어도 읽을 때 빠진다."""
    from src.services import smartstore_relist as SR, durable_job as DJ
    mem = {SR._PLAN_KEY.format("gocosmos"): _plan(),
           SR._RUN_KEY.format("gocosmos"): _run([{"channel_no": f"c{i}", "ok": True} for i in (1, 2, 3, 4)])}
    _mem(monkeypatch, mem)
    monkeypatch.setattr(SR, "_state_get", lambda k: dict(mem.get(k) or {}))
    monkeypatch.setattr(SR, "authority", lambda store: {"locked": False})
    assert SR.plan("gocosmos")["on"] == 0
    assert TC.parts("gocosmos", "relist") == []
    monkeypatch.setattr(DJ, "begin", lambda *a, **k: (_ for _ in ()).throw(AssertionError("같은 줄을 또 보내면 안 된다")))
    r = SR.start("gocosmos", 4, "오너")
    assert r["ok"] is False and "켤 상품이 없어요" in r["error"]


def test_finish_writes_the_marks_into_the_list_so_a_later_run_cannot_forget_them(monkeypatch):
    from src.services import smartstore_relist as SR
    mem = {SR._PLAN_KEY.format("gocosmos"): _plan()}
    monkeypatch.setattr(SR, "_state_get", lambda k: dict(mem.get(k) or {}))
    monkeypatch.setattr(SR, "_state_set", lambda k, v: mem.__setitem__(k, dict(v)))

    class Up:
        def count_products(self, s):
            return 0
    rec = {"store": "gocosmos", "state": "finished", "plan_at": "A", "total": 2, "probe": False,
           "done": [{"channel_no": "c1", "name": "상품1", "ok": True, "skipped": False}, {"channel_no": "c2", "name": "상품2", "ok": False, "raw": "거부"}]}
    import src.services.ss_relist_watch as W
    monkeypatch.setattr(W, "add", lambda store, oks: None)
    SR._finish("gocosmos", rec, Up())
    saved = {x["channel_no"]: x["action"] for x in mem[SR._PLAN_KEY.format("gocosmos")]["rows"]}
    assert saved["c1"] == "skip" and saved["c2"] == "on"
    mem[SR._RUN_KEY.format("gocosmos")] = _run([{"channel_no": "c3", "ok": True}])      # 다음 실행이 기록을 덮어써도
    assert {x["channel_no"]: x["action"] for x in SR.plan("gocosmos")["rows"]}["c1"] == "skip"


# ── 3. 건너뜀 줄마다 사유 원문 ──────────────────────────────────────────────

SKIP_RUN = {"state": "done", "mode": "price", "finished_at": "2026-12-08T02:15:15+00:00", "tally": "6건 보냄 · 성공 6 · 실패 0 · 건너뜀 2 · 안 보냄 0",
            "done": [{"ok": True, "skipped": False, "name": "보낸 줄", "channel_no": "100"},
                     {"ok": True, "skipped": True, "name": "링홀더", "channel_no": "13469185607", "raw": "다른 손이 바꿈 — 건너뜀(판매가 목록 65,300 → 지금 167,500)"},
                     {"ok": True, "skipped": True, "name": "테이블 훅", "channel_no": "13469111281", "raw": "다른 손이 바꿈 — 건너뜀(판매가 목록 90,200 → 지금 176,500)"}]}


def test_run_skips_gives_every_skipped_row_with_its_reason_verbatim():
    from src.services.run_age import run_skips
    k = run_skips(SKIP_RUN)
    assert k["n"] == 2 and k["more"] == 0
    assert [r["channel_no"] for r in k["rows"]] == ["13469185607", "13469111281"]
    assert k["rows"][0]["raw"] == "다른 손이 바꿈 — 건너뜀(판매가 목록 65,300 → 지금 167,500)"       # 원문 그대로
    assert k["groups"] == [{"why": "다른 손이 바꿈 — 건너뜀(판매가 목록 # → 지금 #)", "n": 2}]          # 묶음은 숫자만 지운 원문
    assert run_skips({})["n"] == 0 and run_skips({"done": [{"ok": True}]})["n"] == 0


def test_run_skips_caps_rows_but_counts_all_and_never_invents_a_reason():
    from src.services.run_age import run_skips
    done = [{"ok": True, "skipped": True, "name": f"n{i}", "channel_no": str(i), "raw": "다른 손이 바꿈 — 건너뜀(판매 상태 「OUTOFSTOCK」 — 수정은 판매중·판매중지일 때만)"}
            for i in range(114)] + [{"ok": True, "skipped": True, "name": "빈 사유", "vid": "v1"}]
    k = run_skips({"done": done})
    assert k["n"] == 115 and len(k["rows"]) == 20 and k["more"] == 95
    assert k["groups"][0]["n"] == 114 and "OUTOFSTOCK" in k["groups"][0]["why"]        # 12-08 오후 13: 상태 값은 가리지 않는다
    assert {"why": "사유 기록 없음", "n": 1} in k["groups"]
    assert run_skips({"done": done[-1:]})["rows"][0] == {"name": "빈 사유", "channel_no": "v1", "raw": "사유 기록 없음"}


def test_today_step_counts_skips_apart_from_successes():
    """전에는 「성공 8 · 실패 0」 — 건너뛴 2건이 성공에 섞였다."""
    from src.services import owner_today as OT
    assert OT._tally_nums(SKIP_RUN) == {"ok": 1, "skip": 2, "fail": 0}
    d = {"sale": {"modes": {"price": {"n": 2}}, "run": dict(SKIP_RUN)}}
    s = next(x for x in OT.steps(d)["steps"] if x["key"] == "price")
    assert s["skip"] == 2 and s["ok"] == 1
    assert s["skip_why"] == ["다른 손이 바꿈 — 건너뜀(판매가 목록 # → 지금 #) 2"]


def _screen(monkeypatch, sale_run, cat_run):
    os.environ["SELLER_CONSOLE_AUTH"] = "0"
    from src.order_webhook import app
    from src.seller_console import views as V
    from src.services import ss_sale_margin as SM, ss_category_fix as CF, durable_job as DJ
    row = {"origin_no": "o1", "channel_no": "13469185607", "name": "링홀더", "stock": 99, "sale_price": 52400, "list_price": 65300, "below": True,
           "cost_live": True, "fit_price": 65500, "fit_up": 13100, "fit_pct": 25.0, "margin": 10.1, "floor": 25.0, "cost": 15.97, "currency": "USD",
           "odd": "", "check": "", "src_state": "", "dup_of": "", "rereg": False, "neg": False, "conflict": ""}
    mem = {SM.PLAN_KEY.format("gocosmos"): {"ok": True, "at": "2026-12-07T15:01:00+00:00", "rows": [row], "total": 1, "read": 1},
           "smartstore_relist:plan:gocosmos": {"ok": True, "at": "A", "rows": [], "room": None, "on": 0, "skip": 0, "limit": 1000, "now_count": 1, "by_reason": {}},
           SM.RUN_KEY.format("gocosmos"): dict(sale_run), CF.RUN_KEY.format("gocosmos"): dict(cat_run)}
    _mem(monkeypatch, mem)
    monkeypatch.setattr(DJ, "status", lambda key: dict(mem.get(key) or {}))
    monkeypatch.setattr(V, "_is_admin_user", lambda: True)
    with app.test_client() as c:
        return c.get("/seller/admin/smartstore-relist?store=gocosmos", headers={"Accept": "text/html"}).get_data(as_text=True)


CAT_RUN = {"state": "done", "finished_at": "2026-12-08T02:32:31+00:00", "tally": "0건 보냄 · 성공 0 · 실패 0 · 건너뜀 2 · 안 보냄 0",
           "done": [{"ok": True, "skipped": True, "name": "리드줄 A", "channel_no": "13747283366",
                     "raw": "다른 손이 바꿈 — 건너뜀(카테고리 목록 생활/건강>주방용품>주방잡화>쟁반 → 지금 50004828)"},
                    {"ok": True, "skipped": True, "name": "리드줄 B", "channel_no": "13747283155",
                     "raw": "다른 손이 바꿈 — 건너뜀(카테고리 목록 생활/건강>주방용품>주방잡화>쟁반 → 지금 50004828)"}]}


def test_screen_shows_each_skipped_row_and_why_on_the_run_cards(monkeypatch):
    h = _screen(monkeypatch, SKIP_RUN, CAT_RUN)
    sale = h.split('data-role="rl-sale-state"', 1)[1].split("</section>", 1)[0]
    assert 'data-role="run-skips" data-n="2"' in sale and sale.count('data-role="run-skip-row"') == 2
    assert "링홀더" in sale and "13469111281" in sale and "판매가 목록 65,300 → 지금 167,500" in sale
    cat = h.split('data-role="rl-cat-state"', 1)[1].split("</section>", 1)[0]
    assert cat.count('data-role="run-skip-row"') == 2 and "카테고리 목록 생활/건강&gt;주방용품&gt;주방잡화&gt;쟁반 → 지금 50004828" in cat
    today = h.split('data-role="rl-today"', 1)[1].split("</section>", 1)[0] if 'data-role="rl-today"' in h else h
    assert 'data-role="rl-today-skip"' in today and "건너뜀 2" in today


def test_screen_has_no_skip_block_when_nothing_was_skipped(monkeypatch):
    clean = {"state": "done", "mode": "price", "tally": "1건 보냄 · 성공 1", "done": [{"ok": True, "skipped": False, "name": "보낸 줄", "channel_no": "1"}]}
    h = _screen(monkeypatch, clean, {})
    assert 'data-role="run-skips"' not in h and 'data-role="rl-today-skip"' not in h


# ── 3-b. 카테고리 건너뜀 2건의 진짜 사유 — 이름과 번호를 그대로 비교했다 ───────────

class _Op:
    """`_modify_origin` 흉내 — mutate가 None이면 안 보냄."""
    def __init__(self, **op):
        self.op, self.sent = op, []

    def _modify_origin(self, origin_no, mutate):
        ch = mutate(dict(self.op))
        if ch is None:
            return {"unchanged": True, "before": dict(self.op)}
        self.sent.append(ch)
        return {"success": True, "before": dict(self.op)}

    def _api_request(self, m, path, data=None):
        return {"originProduct": dict(self.op)}


TRAY = "생활/건강>주방용품>주방잡화>쟁반"


def test_category_fix_is_not_skipped_when_the_plan_name_matches_the_live_id(monkeypatch):
    """★ 12-08 11:32 고코스모스 — 「카테고리 목록 생활/건강>주방용품>주방잡화>쟁반 → 지금 50004828」로 2건이 두 번 연속 건너뜀.
    목록의 「지금」은 이름, 네이버가 주는 건 번호 — 글자 그대로 비교하면 늘 다르다. 번호의 이름이 목록과 같으면 보낸다."""
    from src.services import ss_category_fix as CF, live_guard as LG
    monkeypatch.setattr(LG, "_cat_name", lambda cid: {"50004828": TRAY, "50015781": "생활/건강>반려동물>외출용품>리드줄"}.get(str(cid), ""))
    up = _Op(leafCategoryId="50004828", salePrice=1000, statusType="SALE")
    r = CF._fix_one(up, "13686606347", "50015781", {"leafCategoryId": TRAY})
    assert r["ok"] and not r.get("skipped") and up.sent == [{"leafCategoryId": "50015781"}]
    assert r["before"] == "50004828"


def test_category_fix_still_skips_when_another_hand_really_changed_it(monkeypatch):
    from src.services import ss_category_fix as CF, live_guard as LG
    monkeypatch.setattr(LG, "_cat_name", lambda cid: {"50009999": "생활/건강>반려동물>외출용품>목줄"}.get(str(cid), ""))
    up = _Op(leafCategoryId="50009999")
    r = CF._fix_one(up, "1", "50015781", {"leafCategoryId": TRAY})
    assert r["skipped"] and up.sent == []
    assert r["raw"] == f"다른 손이 바꿈 — 건너뜀(카테고리 목록 {TRAY} → 지금 생활/건강>반려동물>외출용품>목줄)"     # 번호가 아니라 이름으로 보여 준다


def test_category_fix_does_not_send_and_does_not_blame_another_hand_when_the_name_is_unknown(monkeypatch):
    from src.services import ss_category_fix as CF, live_guard as LG
    monkeypatch.setattr(LG, "_cat_name", lambda cid: "")                  # 카테고리 표를 아직 못 받음
    up = _Op(leafCategoryId="50004828")
    r = CF._fix_one(up, "1", "50015781", {"leafCategoryId": TRAY})
    assert r["skipped"] and up.sent == []
    assert r["raw"].startswith("확인 못 함") and "다른 손" not in r["raw"] and "50004828" in r["raw"]


def test_reregister_guard_compares_names_too(monkeypatch):
    """같은 유형 — 「다시 등록」도 목록의 이름과 네이버 번호를 그대로 비교했다(누르면 전부 건너뛰었을 길)."""
    from src.services import live_guard as LG
    monkeypatch.setattr(LG, "_cat_name", lambda cid: {"50004828": TRAY}.get(str(cid), ""))
    up = _Op(leafCategoryId="50004828", statusType="SUSPENSION")
    assert LG.check(up, "1", {"statusType": "SUSPENSION", "leafCategoryId": TRAY})["changed"] == ""
    assert "판매 상태" in LG.check(up, "1", {"statusType": "SALE", "leafCategoryId": TRAY})["changed"]
    assert LG.changed({"leafCategoryId": "5"}, {"leafCategoryId": "6"}) == "카테고리 목록 6 → 지금 5"      # 번호끼리는 예전 그대로(되돌리기 길)
    assert LG.changed({"leafCategoryId": "50004828"}, {"leafCategoryId": " 생활/건강 > 주방용품>주방잡화>쟁반 "}) == ""   # 띄어쓰기 차이는 같은 것
