"""감독 12-08 오후 — 셰고가 실행 후속(8~13).

8.  값 올려 켜기 카드에 실패 줄 사유 원문이 없었다 → 모든 실행 카드에 「실패 | 네이버 응답 원문」 표 + 어느 단계에서 막혔는지.
9.  카테고리 묶음의 「지금 가능 0 · 권한 뒤 2」는 목록 만든 때 판정 — 권한이 풀리면 지금 판정으로.
10. 판매 재개·값 올려 켜기가 끝나면 출고지 목록을 저절로 다시(전수 집계 → 목록).
12. 실행이 끝나면 요약의 상태별 수를 다시 읽는다(+ 켠 줄 지켜보기 틱마다).
13. 품절이라 수정을 못 보낸 줄을 「다른 손이 바꿈」이라고 쓰지 않는다 — 상태 값이 보이게.
"""
import os


def _mem(monkeypatch, mem):
    from src.db import image_translate_queue_pg as st
    monkeypatch.setattr(st, "state_get", lambda k: dict(mem.get(k) or {}))
    monkeypatch.setattr(st, "state_set", lambda k, v: mem.__setitem__(k, dict(v)))


# ── 13. 품절 줄 문구 ────────────────────────────────────────────────────────

class _UpStatus:
    """`_modify_origin`이 판매 상태 때문에 안 보낸 꼴."""
    def __init__(self, st):
        self.st = st

    def _modify_origin(self, origin_no, mutate, dry=False):
        return {"success": False, "status_type": self.st, "before": {"statusType": self.st, "deliveryInfo": {"claimDeliveryInfo": {"shippingAddressId": 1}}},
                "error": "판매 상태가 맞지 않아 보내지 않음"}


def test_sold_out_row_is_not_blamed_on_another_hand():
    from src.services import ss_ship_switch as SW
    r = SW._switch_one(_UpStatus("OUTOFSTOCK"), "1", {"shippingAddressId": 9})
    assert r["ok"] and r["skipped"]
    assert "다른 손" not in r["raw"] and "품절(OUTOFSTOCK)" in r["raw"] and "재입고 대기" in r["raw"]
    r2 = SW._switch_one(_UpStatus("PROHIBITION"), "1", {"shippingAddressId": 9})
    assert "다른 손" not in r2["raw"] and "「PROHIBITION」" in r2["raw"]       # 「…」 자리에 상태 값이 들어간다


def test_new_wording_still_marks_the_row_as_waiting_for_restock(monkeypatch):
    from src.services import ss_ship_switch as SW
    mem = {}
    _mem(monkeypatch, mem)
    SW._remember_held("gocosmos", {"finished_at": "T", "done": [{"origin_no": "o1", "channel_no": "c1", "ok": True, "skipped": True,
                                                                 "raw": SW.status_skip_text("OUTOFSTOCK")}]})
    assert SW.held_origins("gocosmos") == {"o1"}


def test_old_records_are_read_with_the_new_wording_and_the_status_stays_visible():
    from src.services.run_age import run_skips
    old = "다른 손이 바꿈 — 건너뜀(판매 상태 「OUTOFSTOCK」 — 수정은 판매중·판매중지일 때만)"
    k = run_skips({"done": [{"ok": True, "skipped": True, "name": f"n{i}", "channel_no": str(i), "raw": old} for i in range(9)]})
    assert k["n"] == 9 and all("다른 손" not in r["raw"] and "OUTOFSTOCK" in r["raw"] for r in k["rows"])
    assert len(k["groups"]) == 1 and "OUTOFSTOCK" in k["groups"][0]["why"] and "「…」" not in k["groups"][0]["why"]
    real = "다른 손이 바꿈 — 건너뜀(판매가 목록 65,300 → 지금 167,500)"         # 진짜 「다른 손」 줄은 그대로
    assert run_skips({"done": [{"ok": True, "skipped": True, "raw": real}]})["rows"][0]["raw"] == real


# ── 8. 실패 줄마다 원문 + 단계 ─────────────────────────────────────────────

PRICE_RUN = {"state": "done", "revert": False, "total": 370, "finished_at": "2026-12-08T07:28:53+00:00", "tally": "370건 보냄 · 성공 360 · 실패 10 · 안 보냄 0",
             "done": [{"ok": True, "skipped": False, "name": "켠 줄", "channel_no": "1"},
                      {"ok": False, "name": "캔들 디퓨저 Eclipse", "channel_no": "13743017576", "origin_no": "13682371425", "before_price": 136700,
                       "raw": "가격 바꾸기 실패 — 네이버가 수정을 거부했어요 — originProduct.detailAttribute.productCertificationInfos — 값 확인(생활화학/살생물제 인증대상 인증 종류를 선택하셔야 합니다.)"},
                      {"ok": False, "name": "만년필", "channel_no": "13529040053", "origin_no": "13469736025",
                       "raw": "가격 바꾸기 실패 — 네이버가 수정을 거부했어요 — (필드 이름 없음) — 값 확인(태그로 등록할 수 없는 단어가 포함되었습니다. (태그명: extra))"},
                      {"ok": False, "name": "재개 막힌 줄", "channel_no": "3", "raw": "판매 재개 실패 — 네이버 거부", "price_restored": True},
                      {"ok": False, "name": "값도 못 되돌린 줄", "channel_no": "4", "raw": "판매 재개 실패 — 네이버 거부 · 가격 되돌리기도 실패(확인 필요)", "price_restored": False}]}


def test_run_fails_lists_every_failed_row_with_raw_and_stage():
    from src.services.run_age import run_fails
    f = run_fails(PRICE_RUN)
    assert f["n"] == 4 and f["more"] == 0
    assert f["rows"][0]["channel_no"] == "13743017576" and "생활화학/살생물제 인증대상" in f["rows"][0]["raw"]
    assert "값 바꾸기 단계" in f["rows"][0]["note"] and "값·판매 상태 그대로" in f["rows"][0]["note"]
    assert "원래대로 되돌림" in f["rows"][2]["note"] and "되돌리지 못함(확인 필요)" in f["rows"][3]["note"]
    assert run_fails({"done": [{"ok": True}]})["n"] == 0 and run_fails({})["n"] == 0


def _screen(monkeypatch, extra=None, locked=False):
    os.environ["SELLER_CONSOLE_AUTH"] = "0"
    from src.order_webhook import app
    from src.seller_console import views as V
    from src.services import durable_job as DJ, smartstore_relist as SR, ss_price_relist as PR, ss_category_fix as CF
    mem = {"smartstore_relist:plan:chezgoga": {"ok": True, "at": "2026-12-08T05:54:29+00:00", "rows": [], "room": 388, "on": 0, "skip": 0, "limit": 1000,
                                               "now_count": 379, "by_reason": {"resumed": 233},
                                               "status_counts": {"SALE": 370, "WAIT": 0, "OUTOFSTOCK": 9, "SUSPENSION": 1796}},
           PR.RUN_KEY.format("chezgoga"): dict(PRICE_RUN),
           CF.PLAN_KEY.format("chezgoga"): {"ok": True, "at": "2026-12-01T17:40:30+00:00", "fix_n": 2, "redo_n": 0, "none_n": 0, "scan_ok": True,
                                            "groups": [{"key": "접시 → 식기", "now": "생활/건강>주방용품>식기>접시", "to_path": "생활/건강>반려동물>식기/급수기>식기/식탁",
                                                        "to_id": "5", "n": 2, "now_n": 0,
                                                        "rows": [{"origin_no": "o1", "channel_no": "c1", "name": "접시 A", "why": "반려 단서", "when": "권한 뒤"},
                                                                 {"origin_no": "o2", "channel_no": "c2", "name": "접시 B", "why": "반려 단서", "when": "권한 뒤"}]}]},
           **(extra or {})}
    _mem(monkeypatch, mem)
    monkeypatch.setattr(DJ, "status", lambda key: dict(mem.get(key) or {}))
    monkeypatch.setattr(V, "_is_admin_user", lambda: True)
    monkeypatch.setattr(SR, "authority", lambda store: {"locked": locked, "line": "권한 뒤"})
    with app.test_client() as c:
        return c.get("/seller/admin/smartstore-relist?store=chezgoga", headers={"Accept": "text/html"}).get_data(as_text=True)


def test_price_on_card_shows_the_failed_rows_like_the_resume_card(monkeypatch):
    h = _screen(monkeypatch)
    card = h.split('data-role="rl-price-state"', 1)[1].split("</section>", 1)[0]
    assert 'data-role="run-fails" data-n="4"' in card and card.count('data-role="run-fail-row"') == 4
    assert "네이버 응답 원문" in card and "태그로 등록할 수 없는 단어가 포함되었습니다. (태그명: extra)" in card
    assert "13743017576" in card and "값 바꾸기 단계에서 거부" in card


# ── 9. 카테고리 「지금 가능」은 지금 권한으로 ───────────────────────────────

def test_category_group_counts_follow_the_authority_now_not_the_old_list(monkeypatch):
    h = _screen(monkeypatch, locked=False)
    g = h.split('data-role="rl-cat-group"', 1)[1].split("</div>", 1)[0]
    assert "지금 가능 2" in g and 'data-role="rl-cat-unlocked"' in g and "권한 뒤 2건이었고" in g
    assert 'data-count="2"' in h.split('data-role="rl-cat-go"', 1)[1][:200]
    h2 = _screen(monkeypatch, locked=True)
    g2 = h2.split('data-role="rl-cat-group"', 1)[1].split("</div>", 1)[0]
    assert "지금 가능 0 · 권한 뒤 2" in g2 and "rl-cat-unlocked" not in g2          # 잠겨 있으면 예전 그대로


# ── 12. 상태별 수 다시 읽기 ────────────────────────────────────────────────

class _UpCount:
    def __init__(self, n):
        self.n, self.calls = dict(n), []

    def count_products(self, statuses=None):
        self.calls.append(tuple(statuses or ()))
        return self.n.get((statuses or [""])[0])


def test_refresh_counts_writes_and_summary_uses_it_only_when_newer_than_the_list(monkeypatch):
    from src.services import smartstore_relist as SR
    mem = {SR._PLAN_KEY.format("chezgoga"): {"at": "2026-12-08T05:54:29+00:00", "limit": 1000, "rows": []}}
    monkeypatch.setattr(SR, "_state_get", lambda k: dict(mem.get(k) or {}))
    monkeypatch.setattr(SR, "_state_set", lambda k, v: mem.__setitem__(k, dict(v)))
    assert SR.counts_live("chezgoga") == {}                                # 아직 다시 읽은 게 없다
    up = _UpCount({"SALE": 963, "WAIT": 0, "OUTOFSTOCK": 9, "SUSPENSION": 1203, "CLOSE": 0, "PROHIBITION": 1})
    monkeypatch.setattr(SR, "_now", lambda: "2026-12-08T07:29:00+00:00")
    out = SR.refresh_counts("chezgoga", up, "값 올려 켜기 끝")
    assert out["counts"]["SALE"] == 963 and len(up.calls) == 6
    cl = SR.counts_live("chezgoga")
    assert cl["counts"]["SALE"] == 963 and cl["in_limit"] == 972 and cl["room"] == 28 and cl["why"] == "값 올려 켜기 끝"
    mem[SR._PLAN_KEY.format("chezgoga")]["at"] = "2026-12-08T15:01:00+00:00"    # 그 뒤 목록을 다시 만들면 목록 값이 최신이다
    assert SR.counts_live("chezgoga") == {}


def test_refresh_counts_never_invents_and_never_overwrites_with_nothing(monkeypatch):
    from src.services import smartstore_relist as SR
    mem = {}
    monkeypatch.setattr(SR, "_state_get", lambda k: dict(mem.get(k) or {}))
    monkeypatch.setattr(SR, "_state_set", lambda k, v: mem.__setitem__(k, dict(v)))
    out = SR.refresh_counts("chezgoga", _UpCount({}), "x")                 # 전부 못 셈
    assert set(out["counts"].values()) == {None} and mem == {}
    SR.refresh_counts("chezgoga", _UpCount({"SALE": 5}), "x")
    assert SR.counts_live("chezgoga", {"at": "", "limit": 1000})["room"] is None   # 품절·대기를 못 셌으면 빈자리를 계산하지 않는다


def test_summary_shows_fresh_counts_above_the_list_time_counts(monkeypatch):
    from src.services import smartstore_relist as SR
    h = _screen(monkeypatch, extra={SR.COUNTS_KEY.format("chezgoga"): {"at": "2026-12-08T07:29:00+00:00", "why": "값 올려 켜기 끝",
                                                                      "counts": {"SALE": 963, "WAIT": 0, "OUTOFSTOCK": 9, "SUSPENSION": 1203}}})
    row = h.split('data-role="rl-counts"', 1)[1].split("</tr>", 1)[0]
    from datetime import datetime, timedelta, timezone
    year = datetime.now(timezone(timedelta(hours=9))).year
    stamp = ("2026-" if year != 2026 else "") + "12-08 16:29"
    assert 'data-role="rl-counts-live"' in row and "판매중 963" in row and f"{stamp}에 다시 읽음(값 올려 켜기 끝)" in row
    assert "빈자리 28" in row and "목록 만든 때:" in row and "판매중 370" in row
    v = h.split('data-role="rl-verdict"', 1)[1].split("</div>", 1)[0]
    assert "판매중·판매대기·품절 379" in v and "이 목록으로 켠 233" in v            # 388 = 1,000 − 379 − 233
    assert v.strip().split("빈자리", 2)[1].strip().startswith("28칸") and 'data-role="rl-room-live"' in v   # 머리 줄의 빈자리는 다시 읽은 값이 먼저


def test_resume_finish_and_price_on_finish_both_refresh_counts_and_ask_for_a_new_ship_list(monkeypatch):
    from src.services import smartstore_relist as SR, ss_price_relist as PR, ss_ship_switch as SW, ss_relist_watch as W
    mem, asked, counted = {}, [], []
    _mem(monkeypatch, mem)
    monkeypatch.setattr(SR, "_state_get", lambda k: dict(mem.get(k) or {}))
    monkeypatch.setattr(SR, "_state_set", lambda k, v: mem.__setitem__(k, dict(v)))
    monkeypatch.setattr(W, "add", lambda store, oks: None)
    monkeypatch.setattr(SW, "request_rebuild", lambda store, why="", rows=None: asked.append((store, why)) or {})
    real = SR.refresh_counts
    monkeypatch.setattr(SR, "refresh_counts", lambda store, up=None, why="": counted.append(why) or real(store, up or _UpCount({"SALE": 603, "WAIT": 0, "OUTOFSTOCK": 9, "SUSPENSION": 1563}), why))
    rec = SR._finish("chezgoga", {"store": "chezgoga", "state": "finished", "plan_at": "A", "total": 1, "probe": False,
                                  "done": [{"channel_no": "c1", "name": "n", "ok": True, "skipped": False}]}, _UpCount({"SALE": 603, "WAIT": 0, "OUTOFSTOCK": 9, "SUSPENSION": 1563}))
    assert rec["after_counts"] == {"SALE": 603, "WAIT": 0, "OUTOFSTOCK": 9, "SUSPENSION": 1563}
    PR._finish({"store": "chezgoga", "state": "done", "revert": False, "done": [{"origin_no": "o1", "channel_no": "c1", "ok": True, "skipped": False}]})
    assert counted == ["판매 재개 끝", "값 올려 켜기 끝"]
    assert asked == [("chezgoga", "판매 재개 끝"), ("chezgoga", "값 올려 켜기 끝")]
    asked.clear(); counted.clear()
    PR._finish({"store": "chezgoga", "state": "done", "revert": False, "done": [{"origin_no": "o2", "channel_no": "c2", "ok": False, "raw": "거부"}]})
    assert asked == [] and counted == []                                   # 켠 줄이 없으면 다시 읽을 것도 없다


def test_watch_tick_reads_the_counts_again_for_stores_it_touched(monkeypatch):
    from src.services import ss_relist_watch as W, smartstore_relist as SR
    from datetime import datetime, timedelta, timezone
    mem = {W.KEY: {"rows": [{"store": "chezgoga", "channel_no": "c1", "name": "n", "checks": 0,
                             "until": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(timespec="seconds")}]}}
    _mem(monkeypatch, mem)
    seen = []
    monkeypatch.setattr(SR, "refresh_counts", lambda store, up=None, why="": seen.append((store, why)) or {})

    class Up:
        def _api_request(self, m, path, data=None):
            return {"originProduct": {"statusType": "SALE"}}
    out = W.tick(up_for=lambda store: Up())
    assert out["checked"] == 1 and seen == [("chezgoga", "켠 줄 지켜보기")]
    mem[W.KEY] = {"rows": []}
    seen.clear()
    W.tick(up_for=lambda store: Up())
    assert seen == []                                                      # 지켜볼 줄이 없으면 읽지 않는다


# ── 10. 켠 뒤 출고지 목록 다시 ─────────────────────────────────────────────

def _ship_env(monkeypatch, census_state, run_state="", finished_at="2026-12-01T13:58:31+00:00", targets=None):
    from src.services import ss_ship_switch as SW, ss_address_audit as A, durable_job as DJ
    mem, started, built = {}, [], []
    _mem(monkeypatch, mem)
    mem[A.census_key("chezgoga")] = {"state": census_state, "finished_at": finished_at, "targets": targets or []}
    monkeypatch.setattr(DJ, "status", lambda key: dict(mem.get(key) or {}) if key == A.census_key("chezgoga") else {"state": run_state})
    monkeypatch.setattr(A, "start_census", lambda store, by_uid="", force=False: started.append((store, force)) or {"ok": True, "started": True})
    monkeypatch.setattr(SW, "build_plan", lambda store, cr=None: built.append(store) or {"ok": True, "n": 12, "keep_n": 1})
    return SW, mem, started, built


def test_request_starts_a_fresh_census_and_the_list_is_rebuilt_when_it_ends(monkeypatch):
    SW, mem, started, built = _ship_env(monkeypatch, "done")
    due = SW.request_rebuild("chezgoga", "판매 재개 끝")
    assert started == [("chezgoga", True)] and due["redo"] is False and SW.rebuild_due("chezgoga")["why"] == "판매 재개 끝"
    assert built == []                                                     # 집계가 끝나기 전에는 옛 집계로 목록을 만들지 않는다
    r = SW.census_done("chezgoga")
    assert r == {"ok": True, "n": 12, "error": None} and built == ["chezgoga"] and SW.rebuild_due("chezgoga") == {}


def test_request_while_a_census_is_running_runs_it_once_more_after(monkeypatch):
    SW, mem, started, built = _ship_env(monkeypatch, "running")
    assert SW.request_rebuild("chezgoga", "값 올려 켜기 끝")["redo"] is True and started == []
    assert SW.census_done("chezgoga") == {"ok": True, "again": True}       # 도는 중에 켠 줄은 그 집계가 못 봤을 수 있다
    assert started == [("chezgoga", True)] and built == []
    assert SW.census_done("chezgoga")["ok"] is True and built == ["chezgoga"]


def test_census_done_does_nothing_without_a_request_and_never_swaps_a_running_list(monkeypatch):
    SW, mem, started, built = _ship_env(monkeypatch, "done")
    assert SW.census_done("chezgoga") == {"ok": False, "why": "요청 없음"} and built == []
    SW2, mem2, started2, built2 = _ship_env(monkeypatch, "done", run_state="running")
    SW2.request_rebuild("chezgoga", "판매 재개 끝")
    r = SW2.census_done("chezgoga")
    assert r["ok"] is False and "도는 중" in r["why"] and built2 == [] and SW2.rebuild_due("chezgoga").get("at")   # 요청은 남는다


def test_durable_job_calls_the_after_hook_only_when_the_census_is_done(monkeypatch):
    from src.services import durable_job as DJ, ss_ship_switch as SW
    seen = []
    monkeypatch.setattr(SW, "census_done", lambda store: seen.append(store) or {})
    DJ._after({"kind": "ss_addr_census", "state": "done", "store": "chezgoga"})
    DJ._after({"kind": "ss_addr_census", "state": "failed", "store": "chezgoga"})
    DJ._after({"kind": "relist_run", "state": "done", "store": "chezgoga"})
    assert seen == ["chezgoga"]
    monkeypatch.setattr(SW, "census_done", lambda store: (_ for _ in ()).throw(RuntimeError("x")))
    DJ._after({"kind": "ss_addr_census", "state": "done", "store": "chezgoga"})     # 뒷일 실패가 끝난 줄을 망치지 않는다


def test_ship_card_says_the_list_is_being_rebuilt(monkeypatch):
    from src.services import ss_ship_switch as SW
    h = _screen(monkeypatch, extra={SW.REBUILD_KEY.format("chezgoga"): {"at": "2026-12-08T07:29:00+00:00", "why": "값 올려 켜기 끝", "redo": False}})
    assert 'data-role="rl-ship-rebuild"' in h and "값 올려 켜기 끝" in h and "1건 시험부터 다시" in h
    assert 'data-role="rl-ship-rebuild"' not in _screen(monkeypatch)


def test_fresh_census_is_patched_with_the_rows_just_turned_on_and_the_list_is_rebuilt_at_once(monkeypatch):
    """집계가 하루 안쪽이면 전수 조회를 또 돌리지 않는다 — 방금 켠 줄만 집계에 반영하고(조회 0) 바로 목록을 다시 만든다."""
    from datetime import datetime, timezone
    from src.services import ss_address_audit as A
    tg = [{"s": "SUSPENSION", "c": "c1", "o": "o1", "sh": "111"}, {"s": "SUSPENSION", "c": "c2", "o": "o2", "sh": "111"}, {"s": "SUSPENSION", "c": "c3", "o": "o3", "sh": "111"}]
    SW, mem, started, built = _ship_env(monkeypatch, "done", finished_at=datetime.now(timezone.utc).isoformat(timespec="seconds"), targets=tg)
    out = SW.request_rebuild("chezgoga", "판매 재개 끝", [{"channel_no": "c1", "switch_to": "999"}, {"channel_no": "c2", "switch_to": ""}])
    rows = {t["c"]: t for t in mem[A.census_key("chezgoga")]["targets"]}
    assert rows["c1"]["s"] == "SALE" and rows["c1"]["sh"] == "999"          # 켤 때 해외로 맞춘 줄
    assert rows["c2"]["s"] == "SALE" and rows["c2"]["sh"] == "111"          # 출고지는 안 건드린 줄
    assert rows["c3"]["s"] == "SUSPENSION"
    assert out["patched"] == 2 and started == [] and built == ["chezgoga"] and SW.rebuild_due("chezgoga") == {}


def test_stale_census_is_not_patched_into_a_list_it_is_run_again(monkeypatch):
    SW, mem, started, built = _ship_env(monkeypatch, "done", targets=[{"s": "SUSPENSION", "c": "c1", "o": "o1", "sh": "111"}])   # 12-01 집계
    out = SW.request_rebuild("chezgoga", "값 올려 켜기 끝", [{"channel_no": "c1", "switch_to": ""}])
    assert out["patched"] == 1 and started == [("chezgoga", True)] and built == []
