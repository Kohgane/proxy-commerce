"""감독 12-09 아침 1·2 (후속) — 운영 실측에서 나온 「요청마다 바깥 1.3초」.

12-09 09:40 KST 운영 실측(#1126 배포 뒤): `/seller/m` 1.5초 중 바깥 호출 1.33초, DB는 0~1번. 대시보드 8.2초 중 바깥 5.96초 · DB 17번.
원인: 모든 로그인 화면의 공통 머리줄이 요금제를 보이려고 **구글 시트를 통째로** 읽었다. 대시보드는 소싱처 수(시트) · 환율(API)이 더 붙었다.

1. 화면 머리줄의 요금제는 기억한 값으로 — 시트는 프로세스가 뜬 뒤 처음 한 번, 그 뒤로는 묵었을 때 뒤에서.
2. 저장하면 그 셀러의 기억이 지워진다 · 돈·한도 자리는 원본을 읽는다.
3. 대시보드의 소싱처 수 · 환율도 화면이 기다리지 않는다.
4. 대시보드의 상태 칸은 한 번에 읽는다(칸마다 DB 왕복 금지).
5. 바깥 호출이 어디로 나갔는지 운영에서 읽을 수 있다.
"""
import os
import time

import pytest


@pytest.fixture(autouse=True)
def _clean():
    from src.utils import swr
    swr.clear()
    yield
    swr.clear()


# ── 작은 기억 ──────────────────────────────────────────────────────────────

def test_fresh_value_is_served_without_calling_outside():
    from src.utils import swr
    calls = []
    load = lambda: calls.append(1) or {"v": len(calls)}            # noqa: E731
    assert swr.get("k", load, ttl=60) == {"v": 1}
    assert swr.get("k", load, ttl=60) == {"v": 1} and calls == [1]


def test_stale_value_is_served_at_once_and_refreshed_behind_one_at_a_time(monkeypatch):
    from src.utils import swr
    calls, spawned = [], []
    load = lambda: calls.append(1) or len(calls)                   # noqa: E731
    monkeypatch.setattr(swr, "_spawn", lambda key, loader: spawned.append((key, loader)))
    assert swr.get("k", load, ttl=0) == 1                          # 처음 = 그 자리에서 읽는다
    assert swr.get("k", load, ttl=0) == 1 and swr.get("k", load, ttl=0) == 1      # 묵었어도 기다리지 않고 묵은 값
    assert calls == [1] and len(spawned) == 1                      # 뒤에서 읽기는 하나만
    swr._work(*spawned[0])                                         # 뒤에서 읽기가 끝나면
    assert swr.get("k", load, ttl=60) == 2 and calls == [1, 1]     # 새 값


def test_failed_refresh_keeps_the_old_value_and_first_failure_is_not_retried_per_page(monkeypatch):
    from src.utils import swr
    swr.get("k", lambda: "옛값", ttl=0)
    swr._work("k", lambda: (_ for _ in ()).throw(RuntimeError("시트 죽음")))
    assert swr.peek("k") == "옛값"                                  # 실패는 값으로 기억하지 않는다
    n = []
    bad = lambda: n.append(1) or (_ for _ in ()).throw(RuntimeError("시트 죽음"))      # noqa: E731
    with pytest.raises(RuntimeError):
        swr.get("new", bad)
    with pytest.raises(swr.RecentFailure):
        swr.get("new", bad)                                        # 값이 없는데 방금 실패 = 화면마다 다시 기다리지 않는다
    assert n == [1]
    swr.drop("new")
    with pytest.raises(RuntimeError):
        swr.get("new", bad)
    assert n == [1, 1]


# ── 요금제(시트) ───────────────────────────────────────────────────────────

class _WS:
    def __init__(self, rows):
        self.rows, self.reads = rows, 0

    def get_all_records(self):
        self.reads += 1
        return [dict(r) for r in self.rows]


def _billing(monkeypatch, rows):
    from src.seller_console import billing_store as B
    ws = _WS(rows)
    monkeypatch.setattr(B, "_SHEET_ID", "sheet-1")
    monkeypatch.setattr(B, "_get_worksheet", lambda: ws)
    return B, ws


def test_header_plan_reads_the_sheet_once_not_on_every_page(monkeypatch):
    B, ws = _billing(monkeypatch, [{"seller_id": "u1", "plan": "plus", "token_balance": 7}])
    for _ in range(5):
        assert B.get_account_view("u1") == {"plan": "plus", "token_balance": 7}
    assert ws.reads == 1
    assert B.get_account_view("u2")["plan"] == "free" and ws.reads == 1      # 시트 한 번 = 모든 셀러(없는 셀러는 free)
    assert B.get_account("u1")["plan"] == "plus" and ws.reads == 2           # 돈·한도 자리는 원본(매번 읽는다)


def test_returned_view_is_a_copy_and_save_forgets_that_seller(monkeypatch):
    B, ws = _billing(monkeypatch, [{"seller_id": "u1", "plan": "free", "token_balance": 0}])
    a = B.get_account_view("u1"); a["plan"] = "pro"                # 받은 값을 고쳐도
    assert B.get_account_view("u1")["plan"] == "free"              # 기억은 그대로
    from src.utils import swr
    assert swr.peek(B.VIEW_KEY) is not None
    ws.get_all_values = lambda: [["seller_id", "plan", "token_balance"], ["u1", "free", "0"]]
    ws.update_cell = lambda r, c, v: ws.rows[0].update({("plan" if c == 2 else "token_balance"): v})
    B.set_plan("u1", "plus")
    assert swr.peek(B.VIEW_KEY) is None                            # 저장 = 화면용 기억을 지운다
    assert B.get_account_view("u1")["plan"] == "plus"              # 다음 화면은 새 값


def test_sheet_failure_falls_back_like_before_and_is_not_remembered_as_a_plan(monkeypatch):
    from src.seller_console import billing_store as B
    from src.utils import swr
    monkeypatch.setattr(B, "_SHEET_ID", "sheet-1")
    tries = []
    monkeypatch.setattr(B, "_get_worksheet", lambda: tries.append(1) or (_ for _ in ()).throw(RuntimeError("429")))
    assert B.get_account_view("u1") == {"plan": "free", "token_balance": 0}
    assert B.get_account_view("u1") == {"plan": "free", "token_balance": 0}
    assert tries == [1] and swr.peek(B.VIEW_KEY) is None    # 실패한 읽기를 「free」로 기억하지 않는다 · 30초 안엔 다시 안 기다린다


def test_without_a_sheet_the_view_reads_memory_directly(monkeypatch):
    from src.seller_console import billing_store as B
    monkeypatch.setattr(B, "_SHEET_ID", None)
    monkeypatch.setitem(B._in_memory, "u9", {"plan": "pro", "token_balance": 3})
    assert B.get_account_view("u9") == {"plan": "pro", "token_balance": 3}
    B._in_memory["u9"]["plan"] = "free"
    assert B.get_account_view("u9")["plan"] == "free"              # 시트가 없으면 기억하지 않는다(테스트·개발)


def test_every_console_page_header_uses_the_view_not_the_sheet():
    import src.seller_console.views as V
    from tests._ast_probe import calls_in
    called = calls_in(V.inject_seller_template_flags)
    assert "get_account_view" in called and "get_account" not in called


# ── 소싱처 수 · 환율 ────────────────────────────────────────────────────────

def test_source_count_is_remembered_and_forgotten_on_change(monkeypatch):
    from src.seller_console import my_sources_store as M
    ws = _WS([{"domain": "a.com"}, {"domain": "b.com"}, {"domain": ""}])
    monkeypatch.setattr(M, "_SHEET_ID", "sheet-1")
    monkeypatch.setattr(M, "_sheet", lambda: ws)
    assert M.count_view() == 2 and M.count_view() == 2 and ws.reads == 1
    M._count_forget()
    ws.rows.append({"domain": "c.com"})
    assert M.count_view() == 3 and ws.reads == 2
    from tests._ast_probe import calls_in
    assert "_count_forget" in calls_in(M.add_source) and "_count_forget" in calls_in(M.remove_source)


def test_dashboard_context_does_not_read_the_sources_sheet_directly():
    import src.seller_console.views as V
    from tests._ast_probe import calls_in
    called = calls_in(V._build_dashboard_home_context)
    assert "count_view" in called and "list_sources" not in called


def test_stale_fx_is_served_at_once_and_fetched_behind(monkeypatch):
    from src.seller_console import data_aggregator as DA
    started = []

    class _T:
        def __init__(self, target=None, **k):
            self.target = target

        def start(self):
            started.append(self.target)
    import threading
    monkeypatch.setattr(threading, "Thread", _T)
    monkeypatch.setattr(DA, "_compute_fx_rates", lambda: {"USD": 1500.0, "source": "새값"})
    monkeypatch.setattr(DA, "_FX_CACHE", {"data": {"USD": 1400.0, "source": "옛값"}, "ts": time.time() - DA._FX_TTL - 5})
    monkeypatch.setattr(DA, "_FX_BUSY", {"on": False})
    assert DA.get_fx_rates()["source"] == "옛값" and DA.get_fx_rates()["source"] == "옛값"
    assert len(started) == 1                                       # 묵었으면 기다리지 않고 · 뒤에서 한 번만
    started[0]()
    assert DA.get_fx_rates()["source"] == "새값" and DA._FX_BUSY["on"] is False
    monkeypatch.setattr(DA, "_FX_CACHE", {"data": None, "ts": 0.0})
    assert DA.get_fx_rates()["source"] == "새값"                    # 값이 아예 없을 때만 그 자리에서


def test_boot_warms_fx_behind():
    import src.order_webhook as OW
    from tests._ast_probe import calls_in
    assert "warm_fx_async" in calls_in(OW._boot_chores)


# ── 대시보드: 상태 칸 한 번에 ───────────────────────────────────────────────

def test_dashboard_reads_its_state_keys_in_one_query(monkeypatch):
    os.environ["SELLER_CONSOLE_AUTH"] = "0"
    from src.db import image_translate_queue_pg as st
    from src.services import today_card as TC
    st.reset_for_tests()
    singles, manys = [], []
    real1, realn = st._fetch_text, st._fetch_many_text
    monkeypatch.setattr(st, "_fetch_text", lambda k: (singles.append(k) or real1(k)))
    monkeypatch.setattr(st, "_fetch_many_text", lambda ks: (manys.append(list(ks)) or realn(ks)))
    monkeypatch.setattr(TC, "refresh_async", lambda stores: False)
    from src.order_webhook import app
    import src.seller_console.views as V
    monkeypatch.setattr(V, "_is_admin_user", lambda: True)
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_role"] = "admin"; s["user_id"] = "u1"
    assert c.get("/seller/dashboard", headers={"Accept": "text/html"}).status_code == 200
    assert len(manys) == 1, manys                                  # 미리 읽기 한 번
    got = set(manys[0])
    for k in ("coupang_detail_refresh:queue", "naver_detail_refresh:queue", "workers:runs", "ext_beat:u1",
              "owner_today:card:chezgoga", "owner_today:card:gocosmos"):
        assert k in got, k
    assert any(k.startswith("imgko_auto:day:") for k in got) and any(k.startswith("imgpolish:day:") for k in got)
    assert [k for k in singles if k in got] == []                  # 미리 읽은 칸은 다시 읽지 않는다
    st.reset_for_tests()


# ── 바깥 호출이 어디로 나갔는지 ─────────────────────────────────────────────

def test_perf_row_and_pagetime_carry_outside_hosts_without_urls():
    from src.services import perf_log as PL
    perf = {"db": 10.0, "external": 1300.0, "external_ms_by_host": {"sheets.googleapis.com": [1298.4, 3]}}
    row = PL.make_row(path="/seller/m", method="GET", status=200, elapsed_ms=1500, perf=perf, counts={"external_call": 3}, inflight_at_start=0, who="user")
    assert row["hosts"] == {"sheets.googleapis.com": [1298.4, 3]} and row["ext"] == 3
    assert "hosts" not in PL.make_row(path="/x", method="GET", status=200, elapsed_ms=1, perf={}, counts={}, inflight_at_start=0, who="anon")
    PL.remember_hosts("/seller/m", perf)
    assert PL.last_hosts("/seller/m") == {"sheets.googleapis.com": [1298.4, 3]} and PL.last_hosts("/없음") == {}
    from src.services import diag_export as DX
    from src.middleware import request_logger as RL
    from tests._ast_probe import calls_in
    assert "last_hosts" in calls_in(DX._pagetime)
    assert "remember_hosts" in calls_in(RL.RequestLogger._after_request)


def test_pagetime_can_list_who_called_the_db_without_query_text(monkeypatch):
    from src.services import diag_export as DX, today_card as TC
    from src.db import pg
    monkeypatch.setattr(TC, "refresh_async", lambda stores: False)
    monkeypatch.setenv("ADMIN_USER_IDS", "owner-1")
    orig = pg._perf_mark
    log = []
    with DX._query_callers(log):
        pg._perf_mark("db_read")                                   # 이 스레드의 조회 = 부른 자리가 적힌다
    assert len(log) == 1 and "test_" not in log[0] and "SELECT" not in log[0].upper()
    assert pg._perf_mark is orig                                   # 끝나면 원래대로
    from src.utils import perf
    orig_ext, log2 = perf.perf_note_external, []
    with DX._query_callers(log2):
        perf.perf_note_external("sheets.googleapis.com", 400.0)    # 바깥 호출 = 호스트와 부른 자리(주소·쿼리 없음)
    assert len(log2) == 1 and log2[0].startswith("HTTP sheets.googleapis.com ← ") and "?" not in log2[0]
    assert perf.perf_note_external is orig_ext
    with DX._query_callers(None):
        assert pg._perf_mark is orig                               # 켜지 않으면 손대지 않는다
    assert DX._tally(["a", "b", "a"]) == ["2× a", "1× b"]
    out = DX.build("pagetime", "admin|m|1|q")
    assert out["pages"]["m"][0]["status"] == 200 and isinstance(out["pages"]["m"][0]["queries"], list)
    assert "queries" not in DX.build("pagetime", "admin|m|1")["pages"]["m"][0]


# ── 대시보드: 마켓 상품 현황(catalog 시트) ──────────────────────────────────

class _Adapter:
    reads = 0
    source = "sheets"

    def __init__(self, sheet_id=None):
        self.sheet_id = "sheet-1"

    def fetch_all(self):
        from src.seller_console.market_status import AllMarketStatus
        type(self).reads += 1
        return AllMarketStatus(summaries=[], items=[], source=type(self).source)

    def _mock_fallback(self, reason=""):
        from src.seller_console.market_status import AllMarketStatus
        return AllMarketStatus(summaries=[], items=[], source="mock")


def test_market_status_widget_reads_the_catalog_sheet_once_not_per_dashboard(monkeypatch):
    """운영 실측(#1127 뒤 · 심사 계정): 대시보드 3.2초 중 시트 4번 2.0초 = 이 위젯. 서비스의 5분 캐시는 인스턴스 안이라 화면마다 헛돌았다."""
    from src.seller_console import market_status_service as MS, widgets as W
    monkeypatch.setattr(MS, "MarketStatusSheetsAdapter", _Adapter)
    _Adapter.reads, _Adapter.source = 0, "sheets"
    for _ in range(4):
        assert W.build_market_status_widget()["type"] == "market_status"
    assert _Adapter.reads == 1


def test_market_status_fallback_is_not_remembered_and_not_retried_per_page(monkeypatch):
    from src.seller_console import market_status_service as MS, widgets as W
    from src.utils import swr
    monkeypatch.setattr(MS, "MarketStatusSheetsAdapter", _Adapter)
    _Adapter.reads, _Adapter.source = 0, "mock"                    # 시트 읽기 실패·빈 시트 = 폴백
    assert W.market_status_view().source == "mock" and W.market_status_view().source == "mock"
    assert swr.peek(W.MARKET_STATUS_KEY) is None and _Adapter.reads == 1      # 폴백은 기억하지 않는다 · 30초 안엔 다시 안 기다린다
    swr.drop(W.MARKET_STATUS_KEY)
    _Adapter.source = "sheets"
    assert W.market_status_view().source == "sheets" and swr.peek(W.MARKET_STATUS_KEY) is not None


def test_writing_the_catalog_sheet_forgets_the_view():
    from src.seller_console import market_status_sheets as S, widgets as W
    from src.utils import swr
    swr.get(W.MARKET_STATUS_KEY, lambda: "옛값", ttl=60)
    S.MarketStatusSheetsAdapter(sheet_id="").bulk_upsert([])
    assert swr.peek(W.MARKET_STATUS_KEY) is None
    from tests._ast_probe import calls_in
    assert "_forget_view" in calls_in(S.MarketStatusSheetsAdapter.upsert_item)


# ── 배포 뒤 첫 화면: 서버가 뜰 때 미리 읽어 둔다 ────────────────────────────

def test_boot_warm_fills_screen_values_so_the_first_page_does_not_wait(monkeypatch):
    """운영 실측(#1128 뒤 · 심사 계정): 대시보드 첫 열기 9.2초(시트 12번 7.1초) · 둘째 0.9초."""
    import src.order_webhook as OW
    from src.seller_console import billing_store as B, my_sources_store as M, market_status_service as MS, widgets as W
    B2, ws_b = _billing(monkeypatch, [{"seller_id": "u1", "plan": "plus", "token_balance": 0}])
    ws_m = _WS([{"domain": "a.com"}])
    monkeypatch.setattr(M, "_SHEET_ID", "sheet-1")
    monkeypatch.setattr(M, "_sheet", lambda: ws_m)
    monkeypatch.setattr(MS, "MarketStatusSheetsAdapter", _Adapter)
    _Adapter.reads, _Adapter.source = 0, "sheets"
    out = OW._warm_screen_values()
    assert (out["billing"], out["sources"], out["market_status"]) == (True, True, True)
    assert (ws_b.reads, ws_m.reads, _Adapter.reads) == (1, 1, 1)
    # 그 뒤 첫 화면은 시트를 부르지 않는다
    assert B.get_account_view("u1")["plan"] == "plus" and M.count_view() == 1 and W.market_status_view().source == "sheets"
    assert (ws_b.reads, ws_m.reads, _Adapter.reads) == (1, 1, 1)
    from tests._ast_probe import calls_in
    assert "_warm_screen_values" in calls_in(OW._boot_chores)


def test_boot_warm_survives_one_failure_and_does_nothing_without_a_sheet(monkeypatch):
    import src.order_webhook as OW
    from src.seller_console import billing_store as B, my_sources_store as M, market_status_service as MS
    monkeypatch.setattr(B, "_SHEET_ID", "sheet-1")
    monkeypatch.setattr(B, "_get_worksheet", lambda: (_ for _ in ()).throw(RuntimeError("429")))
    ws_m = _WS([{"domain": "a.com"}])
    monkeypatch.setattr(M, "_SHEET_ID", "sheet-1")
    monkeypatch.setattr(M, "_sheet", lambda: ws_m)
    monkeypatch.setattr(MS, "MarketStatusSheetsAdapter", _Adapter)
    _Adapter.reads, _Adapter.source = 0, "mock"
    out = OW._warm_screen_values()
    assert (out["billing"], out["sources"], out["market_status"]) == (False, True, False)
    monkeypatch.setattr(B, "_SHEET_ID", None)
    monkeypatch.setattr(M, "_SHEET_ID", None)
    assert OW._warm_screen_values()["billing"] is False and OW._warm_screen_values()["sources"] is False


# ── 주문 화면: 소싱처·원가 표시용 카탈로그 ─────────────────────────────────

def test_order_screen_catalog_lookup_reads_the_sheet_once_across_orders(monkeypatch):
    """운영 실측(#1128 뒤 · 관리자): 주문 화면 1.9초 중 시트 3번 1.5초 = `_order_source_info`가 주문마다 새 `CatalogLookup`을 만들었다."""
    from src.orders import catalog_lookup as CL
    reads = []
    monkeypatch.setenv("GOOGLE_SHEET_ID", "sheet-1")
    _rows = lambda sid, ws: reads.append((sid, ws)) or [{"sku": "A-1", "src_url": "https://shop.example/a"}]      # noqa: E731
    monkeypatch.setattr(CL, "_read_sheet", _rows)                  # 주문 처리 길(원본)
    monkeypatch.setattr(CL, "_read_sheet_view", _rows)             # 화면용(머리줄이 겹쳐도 읽는 길)
    for _ in range(5):                                             # 주문 다섯 줄 = 객체 다섯 개
        assert CL.CatalogLookup(for_view=True).lookup_by_sku("A-1")["src_url"] == "https://shop.example/a"
    assert reads == [("sheet-1", "catalog")]
    assert CL.CatalogLookup().lookup_by_sku("A-1") and len(reads) == 2            # 주문 처리 길(기본값)은 원본을 읽는다
    assert CL.CatalogLookup(sheet_id="other", for_view=True).lookup_by_sku("A-1") and len(reads) == 3      # 다른 시트는 기억과 섞지 않는다
    # 화면이 쓰는 두 길(주문 줄의 소싱처 · 순이익 원가)도 같은 기억을 쓴다
    import src.seller_console.views as V
    from src.seller_console import net_profit as NP
    n0 = len(reads)
    for _ in range(3):
        assert V._order_source_info({"items": [{"sku": "A-1", "title": "상품", "qty": 1}]}).get("source_url") == "https://shop.example/a"
        assert NP._default_lookup_fn()("A-1")["src_url"] == "https://shop.example/a"
    assert len(reads) == n0


def test_pagetime_says_which_process_ran_and_how_old_the_remembered_values_are(monkeypatch):
    """12-09: 잴 때마다 첫 화면이 식어 있었다 — 기억이 이어지는지 운영에서 숫자로 볼 수 있어야 한다."""
    from src.services import diag_export as DX, today_card as TC
    from src.utils import swr
    monkeypatch.setattr(TC, "refresh_async", lambda stores: False)
    monkeypatch.setenv("ADMIN_USER_IDS", "owner-1")
    swr.get("billing:all", lambda: {"seller-XYZ": {"plan": "PLANMARK"}}, ttl=60)
    out = DX.build("pagetime", "admin|m,health|1")
    assert out["order"] == ["m", "health"]
    p = out["proc"]
    assert p["pid"] > 0 and p["module_age_sec"] >= 0 and "billing:all" in p["swr_ages"] and p["swr_ages"]["billing:all"] >= 0
    assert "PLANMARK" not in str(out) and "seller-XYZ" not in str(out)      # 값·계정은 싣지 않는다(열쇠 이름과 나이만)
    assert set(out["proc_after"]) == {"swr_ages", "swr_stats", "swr_errors"} and p["swr_errors"] == {}


# ── 실패한 화면용 읽기는 다시 그 자리에서 기다리지 않는다 ───────────────────

def test_fail_behind_never_waits_again_and_recovers_from_the_background(monkeypatch):
    """12-09 운영(#1129 뒤): 소싱처 수·마켓 상품 현황 읽기가 매번 실패·빈 시트로 끝나 기억되지 않았다 —
    30초 안에 다시 열 때만 빨랐고, 그 뒤로는 열 때마다 시트 8번(4.7초)을 다시 기다렸다."""
    from src.utils import swr
    spawned, n = [], []
    monkeypatch.setattr(swr, "_spawn", lambda key, loader: spawned.append((key, loader)))
    state = {"ok": False}

    def load():
        n.append(1)
        if not state["ok"]:
            raise RuntimeError("시트 죽음")
        return 7
    with pytest.raises(RuntimeError):
        swr.get("k", load, fail_ttl=0, fail_behind=True)           # 처음 한 번만 그 자리에서(부팅 때 미리 읽기가 맡는다)
    assert swr.errors() == {"k": "RuntimeError: 시트 죽음"}
    for _ in range(3):
        with pytest.raises(swr.RecentFailure):
            swr.get("k", load, fail_ttl=0, fail_behind=True)       # 실패 창이 지나도 기다리지 않는다 — 뒤에서 한 번만 다시 읽는다
    assert n == [1] and len(spawned) == 1
    state["ok"] = True
    swr._work(*spawned[0])
    assert swr.get("k", load, fail_ttl=0, fail_behind=True) == 7 and swr.errors() == {}
    # 기본값(fail_behind=False)은 예전 그대로: 실패 창이 지나면 그 자리에서 다시 읽는다
    m = []
    bad = lambda: m.append(1) or (_ for _ in ()).throw(RuntimeError("x"))     # noqa: E731
    for _ in range(2):
        with pytest.raises(RuntimeError):
            swr.get("k2", bad, fail_ttl=0)
    assert m == [1, 1]


def test_empty_catalog_sheet_is_an_answer_and_is_remembered(monkeypatch):
    from src.seller_console import market_status_service as MS, widgets as W
    from src.utils import swr

    class _Empty(_Adapter):
        def fetch_all(self):
            type(self).reads += 1
            self.last_fallback_reason = W.EMPTY_SHEET              # 읽기는 됐고 줄이 없다
            return self._mock_fallback()
    monkeypatch.setattr(MS, "MarketStatusSheetsAdapter", _Empty)
    _Empty.reads = 0
    for _ in range(4):
        assert W.market_status_view().source == "mock"
    assert _Empty.reads == 1 and swr.peek(W.MARKET_STATUS_KEY) is not None
    assert W.warm_market_status() is True


def test_real_adapter_tells_empty_from_failure(monkeypatch):
    from src.seller_console import market_status_sheets as S, widgets as W
    import src.utils.sheets as SH
    a = S.MarketStatusSheetsAdapter(sheet_id="sheet-1")
    monkeypatch.setattr(SH, "open_sheet_object", lambda sid: object())
    monkeypatch.setattr(SH, "get_or_create_worksheet", lambda sh, name, headers=None: object())
    monkeypatch.setattr(SH, "get_all_records_safe", lambda ws, expected_headers=None: [])
    assert a.fetch_all().source == "mock" and a.last_fallback_reason == W.EMPTY_SHEET
    monkeypatch.setattr(SH, "open_sheet_object", lambda sid: (_ for _ in ()).throw(RuntimeError("403")))
    assert a.fetch_all().source == "mock" and a.last_fallback_reason == "403"


def test_source_count_survives_a_broken_header_row(monkeypatch):
    from src.seller_console import my_sources_store as M

    class _Dup:
        def get_all_records(self, **k):
            raise ValueError("the header row in the worksheet is not unique")

        def get_all_values(self):
            return [["domain", "label", "label"], ["a.com", "A", ""], ["", "", ""], ["b.com", "B", ""]]
    monkeypatch.setattr(M, "_SHEET_ID", "sheet-1")
    monkeypatch.setattr(M, "_sheet", lambda: _Dup())
    assert M.count_view() == 2


def test_view_reads_do_not_wait_again_after_a_failure(monkeypatch):
    from src.seller_console import billing_store as B, my_sources_store as M
    from src.orders import catalog_lookup as CL
    from src.utils import swr
    spawned = []
    monkeypatch.setattr(swr, "_spawn", lambda key, loader: spawned.append(key))
    monkeypatch.setattr(B, "VIEW_TTL", 0.0)
    monkeypatch.setattr(B, "_SHEET_ID", "sheet-1")
    tries = []
    monkeypatch.setattr(B, "_get_worksheet", lambda: tries.append("b") or (_ for _ in ()).throw(RuntimeError("429")))
    for _ in range(3):
        assert B.get_account_view("u1") == {"plan": "free", "token_balance": 0}
    assert tries == ["b"] and spawned.count(B.VIEW_KEY) == 1        # 처음 한 번만 그 자리에서 · 그 뒤로는 뒤에서
    monkeypatch.setenv("GOOGLE_SHEET_ID", "sheet-1")
    monkeypatch.setattr(CL, "VIEW_TTL", 0.0)
    reads = []
    monkeypatch.setattr(CL, "_read_sheet_view", lambda sid, ws: reads.append(1) or (_ for _ in ()).throw(RuntimeError("header")))
    import src.seller_console.views as V
    for _ in range(3):
        assert V._order_source_info({"items": [{"sku": "A-1", "title": "t", "qty": 1}]})["source_url"] == ""      # 예전처럼 「원본 미연결」
    assert reads == [1]
