"""오너 12-03 오후 감독 계약 — 30%↑ 이름으로 찾은 주소 · 장부 넣기 가드 · 요약 정정 한 줄 · 셰고가 판매중지 「지금」 ·
첫 1건 다시 읽어 대조 · 오늘 누를 것 한 번 누름 · 쿠팡 묶음 단위 · 운영 키 칸 진단(이름만)."""
import time

import pytest


@pytest.fixture
def state(monkeypatch):
    from src.db import image_translate_queue_pg as st
    s = {}
    monkeypatch.setattr(st, "state_get", lambda k: s.get(k))
    monkeypatch.setattr(st, "state_set", lambda k, v: s.__setitem__(k, v))
    monkeypatch.setattr(st, "state_update", None, raising=False)
    return s


@pytest.fixture
def no_bg(monkeypatch):
    from src.utils import bg_job
    monkeypatch.setattr(bg_job, "start", lambda name, fn: (True, {}))


# ── 2. 30%↑ — 실측 주소를 이름으로만 찾은 줄은 대조 전엔 뺀다 ─────────────────────────

def test_url_found_by_name_only_is_held_from_big_bundle():
    from src.services import relist_ledger as RL
    from src.services import ss_price_relist as PR
    idx = {"ch:1": {"소싱처 실측": {"src": "소싱처 실측", "cost": 71.25, "currency": "USD", "url": "https://shop/a"},
                    "볼트 소싱맵(이름으로 찾음)": {"src": "볼트 소싱맵(이름으로 찾음)", "cost": 95, "currency": "USD", "url": "https://shop/a"}}}
    L = RL.find(idx, {"channel_no": "1"})
    assert L["url_by_name"] is True
    assert "이름으로 찾음" in " ".join(PR.odd_reasons({"url_by_name": True}))
    idx["ch:1"]["이름+사진 일치(공식몰)"] = {"src": "이름+사진 일치(공식몰)", "cost": 95, "url": "https://shop/a"}   # 사진까지 맞으면 확인된 것
    assert RL.find(idx, {"channel_no": "1"})["url_by_name"] is False
    idx2 = {"ch:2": {"소싱처 실측": {"src": "소싱처 실측", "cost": 10, "currency": "USD", "url": "https://shop/b"},
                     "볼트 소싱맵": {"src": "볼트 소싱맵", "cost": 10, "url": "https://shop/b"}}}
    assert RL.find(idx2, {"channel_no": "2"})["url_by_name"] is False


# ── 5. 장부 넣기 — 조각을 모아 한 번에 · 반 넘게 줄면 안 바꿈 ────────────────────────

def _live(n, store="gocosmos"):
    return [{"channel_no": str(13000000000 + i), "cost": 10, "currency": "USD", "url": f"https://s/{i}", "updated": "2026-12-03"} for i in range(n)]


def test_ledger_parts_wait_then_swap_and_shrink_is_refused(state):
    from src.services import relist_ledger as RL
    assert RL.load_part("gocosmos", 1, 1, "source_live", _live(100))["applied"]
    out = RL.load_part("gocosmos", 1, 1, "source_live", _live(30))                     # 12-03 첫 회 사고 꼴(790 → 92)
    assert out["ok"] is False and out["refused"]["old"] == 100 and out["refused"]["new"] == 30
    assert sum(1 for v in RL.index("gocosmos").values() if "소싱처 실측" in v) == 100      # 옛 줄 그대로
    a = RL.load_part("gocosmos", 1, 2, "source_live", _live(60))
    assert a["ok"] and a["applied"] is False and a["waiting"] == [2]                    # 조각 1만 온 동안 장부는 그대로
    assert sum(1 for v in RL.index("gocosmos").values() if "소싱처 실측" in v) == 100
    b = RL.load_part("gocosmos", 2, 2, "source_live", _live(110)[60:])
    assert b["applied"] and b["rows"] == 110 and b["prev_rows"] == 100
    assert RL.load_part("gocosmos", 1, 1, "source_live", _live(10), allow_shrink=True)["applied"]   # 일부러 줄일 때만


def test_ledger_op_last_part_rebuild_only_when_applied(state, monkeypatch):
    from src.services import oneshot_ops as O
    from src.services import relist_ledger as RL
    from src.services import smartstore_relist as SR
    RL.load_part("gocosmos", 1, 1, "source_live", _live(100))
    calls = []
    monkeypatch.setattr(SR, "start_build", lambda s, by_uid="": calls.append(s) or {"ok": True})
    monkeypatch.setattr(SR, "_busy", lambda s: False)
    out = O._run({"op": "relist_ledger_load", "item_id": "g:1", "store": "gocosmos", "part": 1, "parts": 1, "src": "source_live",
                  "rows": _live(20), "rebuild": True})
    assert out["ok"] is False and calls == []                                           # 거절된 넣기는 목록을 다시 만들지 않는다


# ── 5. 하루 요약 — 틀린 값은 정정 한 통 대신 다음 요약 맨 위 한 줄 ─────────────────────

def test_daily_note_rides_next_summary_once(state, monkeypatch):
    from src.services import oneshot_ops as O
    from src.services import ss_sale_margin as SM
    sent = []
    monkeypatch.setattr(SM, "_push", lambda t, b, p: sent.append(b) or True)
    monkeypatch.setattr(SM, "daily_counts", lambda s, p=None: {"neg": 1, "soldout": 0, "gone": 0, "restock": 0})
    assert O._run({"op": "daily_note", "item_id": "n", "store": "chezgoga", "note": "어제(12-03) 요약 숫자는 틀렸어요"})["ok"]
    assert SM.daily_summary("chezgoga")["sent"]
    assert sent[0].startswith("어제(12-03) 요약 숫자는 틀렸어요")
    SM.daily_summary("chezgoga", force=True)
    assert "틀렸어요" not in sent[1]                                                     # 한 번만


# ── 6. 셰고가 — 판매중지는 권한에 안 걸린다(11-30 104건) · 값·재고는 1건 먼저가 판정 ──────────

def test_locked_store_free_is_now_but_price_and_stock_probe():
    from src.services import owner_today as OT
    v = {"plan": {"at": "t", "on": 0, "on_now": 0}, "auth": {"locked": True}, "sale": {"modes": {
        "free": {"n": 14}, "soldout": {"n": 8}, "suspect": {"n": 1}, "price": {"n": 42}, "price_big": {"n": 2}}, "run": {}, "auth": {}},
        "ship": {}, "catfix": {}, "price": {}, "rereg": {}}
    by = {s["key"]: s for s in OT.steps(v)["steps"]}
    assert by["free"]["when"] == "지금"
    assert by["soldout"]["when"] == by["price"]["when"] == "지금"                     # 12-04: 셰고가 가격 38/38 권한 없이 됨


# ── 4. 첫 1건 다시 읽어 대조 ────────────────────────────────────────────────────

def test_first_item_reread_mismatch_halts_sale_run(state, no_bg, monkeypatch):
    from src.services import durable_job as DJ
    from src.services import first_verify as FV
    from src.services import ss_sale_margin as SM
    rows = [{"origin_no": "o1", "channel_no": "1", "name": "a", "sale_price": 100, "fit_price": 120, "fit_pct": 20.0, "margin": 5, "floor": 25,
             "cost_live": True, "below": True, "neg": False, "stock": 3, "odd": "", "check": "", "src_state": "", "dup_of": "", "rereg": False},
            {"origin_no": "o2", "channel_no": "2", "name": "b", "sale_price": 100, "fit_price": 125, "fit_pct": 25.0, "margin": 5, "floor": 25,
             "cost_live": True, "below": True, "neg": False, "stock": 3, "odd": "", "check": "", "src_state": "", "dup_of": "", "rereg": False}]
    state[SM.PLAN_KEY.format("gocosmos")] = {"rows": rows}
    sent = []

    class Up:
        def _api_request(self, m, path, data=None):
            return {"originProduct": {"salePrice": 100, "statusType": "SALE"}}               # 보냈다는데 다시 읽으니 그대로
    monkeypatch.setitem(SM._RUNNER, "gocosmos", lambda t: sent.append(t["channel_no"]) or {"ok": True})
    monkeypatch.setitem(FV._READER, "gocosmos", lambda no: Up()._api_request("GET", no)["originProduct"])
    assert SM.start("gocosmos", "price", 2, "o")["ok"]
    key = SM.RUN_KEY.format("gocosmos")
    rec = SM._step(key, DJ.get(key), time.time() + 5)
    assert rec["state"] == "stopped" and rec["halt"] == "verify_fail" and sent == ["1"]  # 나머지는 안 보냄
    assert "120" in rec["halt_raw"] and rec["halt_why"] == FV.HALT_WHY
    monkeypatch.setitem(FV._READER, "gocosmos", lambda no: {"salePrice": 120 if no == "o1" else 125, "statusType": "SALE"})
    assert FV.check("gocosmos", "price", {"origin_no": "o1", "fit_price": 120})["ok"]
    assert not FV.check("gocosmos", "stock0", {"origin_no": "o1"}) is None


# ── 4. 오늘 누를 것 — 한 번 누름 ────────────────────────────────────────────────

def test_today_chain_runs_parts_in_order_and_stops_on_halt(state, monkeypatch):
    from src.services import today_chain as TC
    from src.services import ss_sale_margin as SM
    monkeypatch.setattr(SM, "targets", lambda s, m, p=None: [1] * {"soldout": 3, "suspect": 2}.get(m, 0))
    started, st = [], {"state": "running"}
    monkeypatch.setattr(SM, "start", lambda s, m, c, by, by_uid="": started.append((m, c)) or {"ok": True, "total": 1})
    monkeypatch.setattr(SM, "run_state", lambda s: dict(st))
    assert TC.start("gocosmos", "rereg", 1, "o")["ok"] is False                         # 다시 등록은 이어서 안 함
    assert TC.start("gocosmos", "soldout", 4, "o")["ok"] is False                       # 건수 바뀜
    assert TC.start("gocosmos", "soldout", 5, "o")["ok"] and started == [("soldout", None)]
    assert TC.tick("gocosmos") == {"waiting": True}
    st.update(state="done")
    assert TC.tick("gocosmos")["next"]["mode"] == "suspect" and started[-1] == ("suspect", None)
    st.update(state="stopped", halt="verify_fail", halt_why="대조 실패", halt_raw="가격이 100원")
    TC.tick("gocosmos")
    s = TC.state("gocosmos")
    assert s["state"] == "stopped" and s["halt"] == "verify_fail" and "100원" in s["halt_raw"]


def test_screen_data_puts_one_tap_count_on_auto_steps_only(monkeypatch):
    from src.services import owner_today as OT
    from src.services import today_chain as TC
    monkeypatch.setattr(TC, "parts", lambda s, k: [{"kind": "sale", "mode": k, "n": 7}])
    monkeypatch.setattr(TC, "state", lambda s: {"state": "stopped", "halt_why": "대조 실패"})
    v = {"plan": {"at": "t", "on": 0}, "auth": {"locked": False}, "sale": {"modes": {"free": {"n": 7}, "price_big": {"n": 3}}, "run": {}, "auth": {}},
         "ship": {}, "catfix": {}, "price": {}, "rereg": {"candidates": 4}}
    d = {"today": OT.steps(v)}
    for st_ in d["today"]["steps"]:                                      # screen_data와 같은 붙이기(이어서 = AUTO 단계만)
        if st_["key"] in TC.AUTO and st_["n"] and st_["when"] != "권한 뒤":
            st_["chain_n"] = sum(x["n"] for x in TC.parts("x", st_["key"]))
    by = {s_["key"]: s_ for s_ in d["today"]["steps"]}
    assert by["free"]["chain_n"] == 7 and "chain_n" not in by["rereg"]
    assert "rereg" not in TC.AUTO and "price_big" not in TC.AUTO


# ── 3. 쿠팡 — 묶음 단위(역마진 30% 이하 → 역마진 30%↑ → 마진 미달) ──────────────────────

def test_cp_bands_split_and_each_band_has_own_probe(state):
    from src.services import cp_sale_fix as CP
    rows = [{"vid": "11", "name": "a", "sale": 100000, "fit": 120000, "neg": False},
            {"vid": "12", "name": "b", "sale": 100000, "fit": 150000, "neg": True},
            {"vid": "13", "name": "c", "sale": 100000, "fit": 110000, "neg": True},
            {"vid": "14", "name": "d", "sale": 100000, "fit": 105000, "neg": False}]
    CP.load("gogane", 1, 1, rows)
    assert [t["vid"] for t in CP.targets("gogane", band="neg")] == ["13"]
    assert [t["vid"] for t in CP.targets("gogane", band="neg_big")] == ["12"]
    assert [t["vid"] for t in CP.targets("gogane", band="low")] == ["14", "11"]
    v = CP.view("gogane")
    assert [(b["band"], b["n"]) for b in v["bands"]] == [("neg", 1), ("neg_big", 1), ("low", 2)]
    assert CP.start("gogane", 1, "o", band="zzz")["ok"] is False


# ── 1·7. 운영 키 칸 진단 — 이름만 ───────────────────────────────────────────────

def test_envready_diag_reports_names_not_values(monkeypatch):
    from src.services import diag_export as D
    from src.uploaders import coupang_uploader as CU
    monkeypatch.setattr(CU.CoupangUploader, "_api_request", lambda self, m, p, data=None: {"code": "SUCCESS"})   # 네트워크 0
    monkeypatch.setenv("COUPANG_WOOJOO_ACCESS_KEY", "ce4f2dc6-secretish-access")
    monkeypatch.setenv("APNS_KEY_P8", "-----BEGIN PRIVATE KEY-----xyz")
    monkeypatch.delenv("IOS_APP_ID", raising=False)
    out = D._envready("")
    assert out["env"]["APNS_KEY_P8"] is True and out["env"]["IOS_APP_ID"] is False
    assert "BEGIN PRIVATE" not in str(out) and "secretish" not in str(out)
    assert "envready" in D.NAMES


# ── 긴급 3. 값 자동 올리기(오너 12-03 15:41) ─────────────────────────────────────

def _prow(c, pct, **kw):
    r = {"origin_no": "o" + c, "channel_no": c, "name": "p" + c, "sale_price": 100, "fit_price": int(100 * (1 + pct / 100)), "fit_pct": pct,
         "margin": 5, "floor": 25, "cost_live": True, "below": True, "neg": False, "stock": 3, "odd": "", "check": "", "src_state": "",
         "dup_of": "", "rereg": False}
    r.update(kw)
    return r


def test_auto_targets_skip_name_only_big_and_already_raised_today(state):
    from src.services import ss_sale_margin as SM
    state[SM.PLAN_KEY.format("gocosmos")] = {"rows": [_prow("1", 5), _prow("2", 10, url_by_name=True), _prow("3", 40), _prow("4", 8),
                                                       _prow("5", 12, odd="변형을 몰라 가장 비싼 변형 값으로 잼")]}
    state[SM.DONE_KEY.format("gocosmos")] = {"rows": [{"mode": "price", "channel_no": "4", "at": SM._now()}]}
    assert [x["channel_no"] for x in SM.auto_targets("gocosmos")] == ["1"]          # 이름으로만 찾은 주소 · 30%↑ · 원가 의심 · 오늘 올린 줄 뺌


def test_auto_run_caps_first_run_records_result_and_once_a_day(state, no_bg, monkeypatch):
    from src.services import durable_job as DJ
    from src.services import ss_sale_margin as SM
    state[SM.PLAN_KEY.format("gocosmos")] = {"rows": [_prow(str(i), 5 + i * 0.1) for i in range(60)]}
    monkeypatch.setitem(SM._RUNNER, "gocosmos", lambda t: {"ok": True})
    out = SM.auto_run("gocosmos")
    assert out["ok"] and out["n"] == 50 and out["cap"] == 50                          # 첫 회 50
    key = SM.RUN_KEY.format("gocosmos")
    rec = SM._step(key, DJ.get(key), time.time() + 5)
    assert rec["state"] == "done" and SM.auto_state("gocosmos")["last"]["ok"] == 50
    assert SM.auto_run("gocosmos")["why"] == "오늘 이미 띄움"
    assert "자동으로 올린 50건" in SM.auto_line("gocosmos")
    assert SM.set_auto_cap("gocosmos", 0)["cap"] == 0                                # 결과 보고 뒤 상한 풀기


def test_auto_run_waits_when_price_is_locked_by_authority(state, monkeypatch):
    from src.services import ss_sale_margin as SM
    state[SM.PLAN_KEY.format("chezgoga")] = {"rows": [_prow("1", 5)]}
    monkeypatch.setattr(SM, "authority", lambda s: {"locked": True, "line": "권한"})
    assert SM.auto_run("chezgoga")["why"].startswith("권한 뒤")


def test_daily_summary_carries_auto_lines_for_ss_and_coupang(state, monkeypatch):
    from src.services import cp_sale_fix as CP
    from src.services import oneshot_ops as O
    from src.services import ss_sale_margin as SM
    sent = []
    monkeypatch.setattr(SM, "_push", lambda t, b, p: sent.append(b) or True)
    monkeypatch.setattr(SM, "daily_counts", lambda s, p=None: {"neg": 1, "soldout": 0, "gone": 0, "restock": 0})
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    state[SM.AUTO_KEY.format("gocosmos")] = {"last": {"at": now, "ok": 7, "fail": 1, "halt": "same_reason", "halt_why": "같은 사유 5건"}}
    # 12-04 감독 2: 쿠팡 자동은 앱 길(cp_sale_fix.auto_run)의 결과로 한 줄 — 옛 오라클 보고(cp_auto_report)는 따로 남기고 줄은 안 바꿈
    state[CP.AUTO_KEY.format("gogane")] = {"last": {"at": now, "ok": 12, "skip": 3, "fail": 0, "halt": ""}}
    assert O._run({"op": "cp_auto_report", "item_id": "c", "acc": "gogane", "report": {"ok": 1, "halt": ""}})["ok"]
    SM.daily_summary("gocosmos")
    # 12-04 오후 감독 4: 첫 줄 = 「자동으로 올린 n건(쿠팡 고가네 a · 우주대행 b · 스스 c)」 + 실패·멈춤
    assert sent[0].startswith("자동으로 올린 19건(쿠팡 고가네 12 · 우주대행 0 · 스스 7) · 스스 실패 1 · 스스 멈춤: 같은 사유 5건")
    assert state[SM.DAILY_KEY.format("gocosmos")]["body"] == sent[0]
    assert CP.auto_line() == "쿠팡 고가네 자동으로 올린 12건(건너뜀 3 · 실패 0)"
    assert CP.auto_state("gogane")["pguard_report"]["ok"] == 1


def test_today_links_in_menu_app_shell_and_dashboard_admin_only(monkeypatch):
    """12-03 추가: 오너가 판매 재개 화면을 못 찾았다 — 왼쪽 메뉴·앱 더보기·대시보드 첫 화면에 「오늘 누를 것」(관리자만)."""
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    from src.order_webhook import app
    import src.seller_console.views as V
    from src.services import owner_today as OT
    # 감독 12-09 아침 1: 대시보드는 요청 안에서 세지 않는다 — 마지막으로 센 값(`today_card`)을 읽는다.
    from src.services import today_card as TC
    monkeypatch.setattr(OT, "screen_data", lambda store, p=None: (_ for _ in ()).throw(AssertionError("대시보드가 화면 재료를 통째로 계산했다")))
    monkeypatch.setattr(TC, "refresh_async", lambda stores: False)
    TC.put("chezgoga", {"todo_n": 3, "now_n": 2, "first": "품절 처리"})
    TC.put("gocosmos", {"todo_n": 0, "now_n": 0, "first": ""})
    c = app.test_client()
    monkeypatch.setattr(V, "_is_admin_user", lambda: True)
    with c.session_transaction() as s:
        s["user_role"] = "admin"; s["user_id"] = "u1"; s["email"] = "a@x"
    h = c.get("/seller/dashboard", headers={"Accept": "text/html"}).get_data(as_text=True)
    card = h[h.index('data-role="hb-owner-today"'):][:1500]
    assert "/seller/admin/smartstore-relist?store=chezgoga#rl-today" in card and "?store=gocosmos#rl-today" in card
    assert "<b>3</b>단계" in card and "첫 단계 품절 처리" in card and "/seller/admin/coupang-sale" in card
    for role in ("nav-today-chezgoga", "nav-today-gocosmos", "nav-coupang-sale"):
        assert f'data-role="{role}"' in h
    m = c.get("/seller/m?tab=more", headers={"Accept": "text/html"}).get_data(as_text=True)
    for role in ("m-today-chezgoga", "m-today-gocosmos", "m-coupang-sale"):
        assert role in m
    monkeypatch.undo()
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    monkeypatch.setattr(V, "_is_admin_user", lambda: True)
    r = c.get("/seller/admin/smartstore-relist?store=chezgoga", headers={"Accept": "text/html"}).get_data(as_text=True)
    assert 'id="rl-today"' in r                                  # 푸시·요약 링크의 #rl-today 가 실제로 그 묶음으로 간다
    monkeypatch.setattr(V, "_is_admin_user", lambda: False)
    with c.session_transaction() as s:
        s["user_role"] = "seller"
    h = c.get("/seller/dashboard", headers={"Accept": "text/html"}).get_data(as_text=True)
    assert "hb-owner-today" not in h and "nav-today-chezgoga" not in h
    m = c.get("/seller/m?tab=more", headers={"Accept": "text/html"}).get_data(as_text=True)
    assert "m-today-chezgoga" not in m


def test_sstoday_diag_carries_auto_state_and_last_run_raw(monkeypatch):
    """긴급 3: 자동 값 올리기 첫 회 원문을 CC가 진단으로 읽는다 — 상태·건별 전→후·원문(읽기만)."""
    from src.services import diag_export as DX
    from src.services import owner_today as OT
    from src.services import ss_sale_margin as SM
    monkeypatch.setattr(OT, "screen_data", lambda store, p=None: {"today": {"todo_n": 1, "now_n": 1, "first": "판매중 값 맞추기", "steps": []}})
    monkeypatch.setattr(SM, "auto_state", lambda store: {"cap": 50, "last": {"ok": 1, "fail": 0, "halt": ""}})
    monkeypatch.setattr(SM, "run_state", lambda store: {"state": "finished", "auto": True, "total": 1, "done": [
        {"channel_no": "1", "name": "x", "mode": "price", "ok": True, "before_price": 1000, "fit_price": 1200, "code": "", "raw": "ok" * 300}]})
    d = DX._sstoday("gocosmos")
    assert d["auto"]["last"]["ok"] == 1 and d["last_run"]["auto"] is True
    row = d["last_run"]["done"][0]
    assert row["before_price"] == 1000 and row["fit_price"] == 1200 and len(row["raw"]) == 200


class _PriceUp:
    """스스 원상품 가격만 흉내 — _modify_origin(origin_no, mutate)."""
    def __init__(self, price):
        self.price, self.sent = price, []

    def _modify_origin(self, origin_no, mutate):
        before = {"salePrice": self.price, "statusType": "SALE"}
        ch = mutate(dict(before))
        if ch is None:
            return {"unchanged": True, "before": before}
        self.price = ch["salePrice"]; self.sent.append(ch["salePrice"])
        return {"success": True, "before": before}


def test_raise_paths_never_lower_a_live_price_that_is_already_higher():
    """12-03 자동 첫 회 사고: 목록 뒤 58,700원이 된 줄을 맞춘가 54,000원으로 내렸다 — 올리기 길은 지금 값이 맞춘가 이상이면 안 보낸다."""
    from src.services import ss_price_relist as PR
    from src.services import ss_sale_margin as SM
    up = _PriceUp(58700)
    r = SM._go_one(up, "price", {"origin_no": "1", "fit_price": 54000})
    assert r["ok"] and r["skipped"] and up.sent == [] and up.price == 58700 and "안 내림" in r["raw"]
    up = _PriceUp(44500)
    r = SM._go_one(up, "price", {"origin_no": "1", "fit_price": 54000})
    assert r["ok"] and not r["skipped"] and up.sent == [54000]
    up = _PriceUp(90000)                                           # 값 올려 켜기도 같은 길
    assert PR._set_price(up, "1", 80000, up_only=True)["skipped"] and up.sent == []
    up = _PriceUp(54000)                                           # 되돌리기는 내려가도 된다(원래 값으로)
    assert PR._set_price(up, "1", 44500)["ok"] and up.sent == [44500]


def test_skipped_row_is_not_the_verified_first_and_not_in_undo(state, monkeypatch):
    from src.services import first_verify as FV
    called = []
    monkeypatch.setattr(FV, "check", lambda *a, **k: called.append(a) or {"ok": True, "line": "x"})
    dn = [{"ok": True, "skipped": True}]
    assert FV.first_halt("gocosmos", "price", {"origin_no": "1"}, dn) == "" and not called
    dn.append({"ok": True})
    assert FV.first_halt("gocosmos", "price", {"origin_no": "2"}, dn) == "" and len(called) == 1


def test_revert_one_row_only_touches_that_row(state, monkeypatch):
    from src.services import ss_sale_margin as SM
    from src.services import durable_job as DJ
    monkeypatch.setattr(SM, "authority", lambda store: {"locked": False})
    rows = [{"mode": "price", "channel_no": c, "origin_no": "o" + c, "before_price": 1000, "fit_price": 1200} for c in ("1", "2", "3")]
    monkeypatch.setattr(SM, "done_rows", lambda store: rows)
    seen = {}
    monkeypatch.setattr(DJ, "begin", lambda key, kind, rec, by_uid="": seen.update(rec))
    monkeypatch.setattr(DJ, "status", lambda key: {})
    out = SM.start("gocosmos", "price", None, "t", revert=True, only=[{"channel_no": "2"}])
    assert out["ok"] and out["total"] == 1 and [t["channel_no"] for t in seen["targets"]] == ["2"]


def test_revert_one_op_is_allowed_and_reaches_start(monkeypatch):
    """12-03: op를 OPS 허용 목록에 안 넣어 운영에서 「모르는 작업」으로 버려졌다 — 큐 길(_run)로 끝까지 닿는지."""
    from src.services import oneshot_ops as OO
    from src.services import ss_sale_margin as SM
    seen = {}
    monkeypatch.setattr(SM, "start", lambda store, mode, confirm, by, **kw: seen.update(store=store, mode=mode, **kw) or {"ok": True, "total": 1})
    out = OO._run({"op": "sale_fix_revert_one", "item_id": "gocosmos:sale_fix_revert_one:1", "store": "gocosmos", "mode": "price", "channel_no": "1"})
    assert out == {"ok": True, "total": 1} and seen["revert"] is True and seen["only"] == [{"channel_no": "1"}]


def test_ssaudit_diag_reports_today_rows_relist_fails_and_reread(monkeypatch):
    """12-04 감독 1·3: 오너가 누른 것·자동 결과 원문 — 오늘 줄(작업별) · 중복 표본 · 재개 실패 원문 · 다시 읽은 값."""
    from datetime import datetime, timezone
    from src.services import diag_export as DX
    from src.services import ss_sale_margin as SM
    from src.services import smartstore_relist as SR
    from src.services import first_verify as FV
    from src.services import ss_relist_watch as W
    from src.services import risk_gate as RG
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    monkeypatch.setattr(SM, "done_rows", lambda store: [
        {"mode": "free", "channel_no": "1", "origin_no": "o1", "name": "a", "at": now},
        {"mode": "price", "channel_no": "2", "origin_no": "o2", "name": "b", "fit_price": 1200, "before_price": 1000, "at": now},
        {"mode": "price", "channel_no": "3", "origin_no": "o3", "name": "c", "fit_price": 54000, "before_price": 58700, "reverted": True, "at": now}])
    monkeypatch.setattr(SM, "plan", lambda store: {"at": now, "n": 9, "rows": [{"channel_no": "1", "dup_of": "9"}, {"channel_no": "9", "name": "keep", "origin_no": "o9"}]})
    monkeypatch.setattr(SR, "run_state", lambda store: {"state": "done", "done": [{"channel_no": "5", "ok": False, "raw": "x" * 900}, {"channel_no": "6", "ok": True}]})
    monkeypatch.setattr(SR, "plan", lambda store: {"now_count": 900, "limit": 1000, "room": 100})
    monkeypatch.setattr(W, "rows", lambda: [])
    monkeypatch.setattr(RG, "rejected_products", lambda: [])
    prices = {"o2": 1200, "o3": 58700, "o9": 5000}
    monkeypatch.setitem(FV._READER, "gocosmos", lambda org: {"salePrice": prices.get(org), "statusType": "SALE"})
    d = DX._ssaudit("gocosmos|9")
    assert d["free_dup_sample"][0]["남긴"] == "9" and d["free_dup_sample"][0]["남긴_이름"] == "keep"
    assert len(d["relist_last_run"]["fail"]) == 1 and len(d["relist_last_run"]["fail"][0]["raw"]) == 400
    assert d["price_reread"]["same_as_fit"] == 2 and d["price_reread"]["differs"] == []          # 되돌린 줄은 원래 값과 대조
    assert d["picks"][0]["price"] == 5000
