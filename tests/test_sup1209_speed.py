"""감독 12-09 아침 1·2·3 — 「너무 느리다」: 대시보드 17~18초 · 앱 껍데기 탭마다 1.8초.

1. 대시보드 「오늘 누를 것」 카드는 요청 안에서 세지 않는다 — 마지막 값 + 「n분 전」 · 묵었으면 뒤에서 · 없으면 「세는 중」.
2. 화면 한 번의 상태 읽기는 한 묶음(칸마다 한 번 · 미리 읽기 한 조회).
3. 앱 껍데기는 보이는 칸에 필요한 것만 읽고, 수집 ↔ 더보기는 서버 왕복 없이 바뀐다.
4. 느린 요청은 운영에서 읽을 수 있게 남는다(계정 식별자 없이).
"""
import collections
import os

import pytest


@pytest.fixture()
def mem():
    from src.db import image_translate_queue_pg as st
    st.reset_for_tests()
    yield st._MEM_STATE
    st.reset_for_tests()


# ── 읽기 묶음 ──────────────────────────────────────────────────────────────

def test_read_scope_reads_each_key_once_and_hands_out_fresh_objects(mem, monkeypatch):
    from src.db import image_translate_queue_pg as st
    mem["k"] = {"rows": [{"a": 1}]}
    calls = collections.Counter()
    real = st._fetch_text
    monkeypatch.setattr(st, "_fetch_text", lambda k: (calls.update([k]) or real(k)))
    with st.read_scope():
        a = st.state_get("k"); a["rows"][0]["a"] = 99              # 받은 값을 고쳐 써도
        b = st.state_get("k")
        assert b == {"rows": [{"a": 1}]} and calls["k"] == 1       # 다음 읽기에 번지지 않는다 · DB는 한 번
        st.state_set("k", {"rows": []})
        assert st.state_get("k") == {"rows": []} and calls["k"] == 2      # 묶음 안에서 쓴 칸은 다시 읽는다
        assert st.state_get("없는칸") == {} and st.state_get("없는칸") == {} and calls["없는칸"] == 1
    assert st.state_get("k") == {"rows": []}                       # 묶음 밖은 전과 같다


def test_prefetch_fetches_all_keys_in_one_query(mem, monkeypatch):
    from src.db import image_translate_queue_pg as st
    mem.update({"a": {"v": 1}, "b": {"v": 2}})
    singles, manys = [], []
    real1, realn = st._fetch_text, st._fetch_many_text
    monkeypatch.setattr(st, "_fetch_text", lambda k: (singles.append(k) or real1(k)))
    monkeypatch.setattr(st, "_fetch_many_text", lambda ks: (manys.append(list(ks)) or realn(ks)))
    with st.read_scope(prefetch=["a", "b", "c"]):
        assert st.state_get("a") == {"v": 1} and st.state_get("b") == {"v": 2} and st.state_get("c") == {}
        with st.read_scope(prefetch=["a", "d"]):                   # 겹친 묶음은 바깥 것을 쓰고 모자란 칸만 더 읽는다
            assert st.state_get("d") == {}
    assert singles == [] and manys == [["a", "b", "c"], ["d"]]


def test_screen_data_reads_state_in_one_bundle(mem, monkeypatch):
    """★ 12-09 실측: 화면 한 번 = 상태 읽기 약 70번(서로 다른 칸 26개) → 미리 읽기 한 번 + 목록에 없는 칸만 따로."""
    from src.db import image_translate_queue_pg as st
    from src.services import owner_today as OT, smartstore_relist as SR
    mem["smartstore_relist:plan:chezgoga"] = {"ok": True, "at": "2026-12-08T05:54:29+00:00", "room": 5, "on": 1, "limit": 1000, "rows": [
        {"origin_no": "o1", "channel_no": "c1", "name": "상품", "action": "on", "tier": 1, "ship": "overseas", "exclude": [], "exclude_detail": []}]}
    monkeypatch.setattr(SR, "authority", lambda store: {"locked": False})
    singles, manys = [], []
    real1, realn = st._fetch_text, st._fetch_many_text
    monkeypatch.setattr(st, "_fetch_text", lambda k: (singles.append(k) or real1(k)))
    monkeypatch.setattr(st, "_fetch_many_text", lambda ks: (manys.append(len(list(ks))) or realn(ks)))
    d = OT.screen_data("chezgoga")
    assert d["today"]["todo_n"] >= 1 and len(manys) == 1
    assert singles == [], f"미리 읽는 목록(owner_today.STATE_KEYS)에 없는 칸을 따로 읽었다: {sorted(set(singles))}"
    card = st.state_get("owner_today:card:chezgoga")               # 끝나면 대시보드 카드에 막 센 값이 적힌다
    assert card["todo_n"] == d["today"]["todo_n"] and card["first"] == d["today"]["first"] and card["at"] and "ms" in card


# ── 대시보드 카드 ──────────────────────────────────────────────────────────

def _dash(monkeypatch, admin=True):
    os.environ["SELLER_CONSOLE_AUTH"] = "0"
    from src.order_webhook import app
    import src.seller_console.views as V
    monkeypatch.setattr(V, "_is_admin_user", lambda: admin)
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_role"] = "admin" if admin else "seller"; s["user_id"] = "u1"
    return c


def test_dashboard_never_computes_the_screen_and_shows_last_value_with_age(mem, monkeypatch):
    from src.services import owner_today as OT, today_card as TC
    monkeypatch.setattr(OT, "screen_data", lambda *a, **k: (_ for _ in ()).throw(AssertionError("요청 안에서 셌다")))
    kicked = []
    monkeypatch.setattr(TC, "refresh_async", lambda stores: kicked.append(list(stores)) or True)
    mem[TC.KEY.format("chezgoga")] = {"at": TC._now(), "todo_n": 3, "now_n": 2, "first": "품절 처리"}
    h = _dash(monkeypatch).get("/seller/dashboard", headers={"Accept": "text/html"}).get_data(as_text=True)
    card = h[h.index('data-role="hb-owner-today"'):h.index("</section>", h.index('data-role="hb-owner-today"'))]
    assert "<b>3</b>단계 중 2단계 바로 가능" in card and "첫 단계 품절 처리 · 방금 기준" in card
    assert "세는 중" in card and 'data-store="gocosmos" data-wait="1"' in card      # 센 적 없는 스토어 = 「세는 중」
    assert kicked == [["gocosmos"]]                                                  # 그 스토어만 뒤에서 센다


def test_stale_card_shows_its_age_and_is_refreshed_behind(mem, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from src.services import today_card as TC
    kicked = []
    monkeypatch.setattr(TC, "refresh_async", lambda stores: kicked.append(list(stores)) or True)
    old = (datetime.now(timezone.utc) - timedelta(minutes=47)).isoformat(timespec="seconds")
    for s in ("chezgoga", "gocosmos"):
        mem[TC.KEY.format(s)] = {"at": old, "todo_n": 1, "now_n": 1, "first": "값 올려 켜기"}
    c = _dash(monkeypatch)
    h = c.get("/seller/dashboard", headers={"Accept": "text/html"}).get_data(as_text=True)
    assert "47분 전 기준 · 다시 세는 중" in h and kicked == [["chezgoga", "gocosmos"]]
    j = c.get("/seller/admin/today-cards.json").get_json()
    assert j["ok"] and [x["store"] for x in j["cards"]] == ["chezgoga", "gocosmos"] and j["cards"][0]["stale"] is True


def test_cards_endpoint_is_admin_only_and_non_admin_dashboard_has_no_card(mem, monkeypatch):
    from src.services import today_card as TC
    monkeypatch.setattr(TC, "cards", lambda *a, **k: (_ for _ in ()).throw(AssertionError("관리자가 아닌데 카드를 읽었다")))
    c = _dash(monkeypatch, admin=False)
    h = c.get("/seller/dashboard", headers={"Accept": "text/html"}).get_data(as_text=True)
    assert "hb-owner-today" not in h
    assert c.get("/seller/admin/today-cards.json").status_code == 403


def test_refresh_async_runs_one_at_a_time_and_writes_the_card(mem, monkeypatch):
    import threading
    from src.services import owner_today as OT, today_card as TC
    gate, seen = threading.Event(), []

    def fake(store):
        seen.append(store); gate.wait(2)
        TC.put(store, {"todo_n": 4, "now_n": 1, "first": "자리 비우기"})
        return {}
    monkeypatch.setattr(OT, "screen_data", fake)
    assert TC.refresh_async(["chezgoga"]) is True
    assert TC.refresh_async(["gocosmos"]) is False                 # 세는 중이면 또 띄우지 않는다
    gate.set()
    for _ in range(100):
        if not TC.refreshing():
            break
        threading.Event().wait(0.02)
    assert seen == ["chezgoga"] and TC.get("chezgoga")["todo_n"] == 4 and not TC.refreshing()


def test_age_words():
    from datetime import datetime, timedelta, timezone
    from src.services import today_card as TC
    now = datetime.now(timezone.utc)
    f = lambda **kw: TC.age_words((now - timedelta(**kw)).isoformat())
    assert f(seconds=5) == "방금" and f(minutes=7) == "7분 전" and f(hours=3) == "3시간 전" and f(days=2) == "2일 전"
    assert TC.age_words("") == "" and TC.age_words("이상한 값") == ""


# ── 앱 껍데기 ──────────────────────────────────────────────────────────────

def test_app_shell_reads_only_what_the_visible_pane_needs(mem, monkeypatch):
    import src.seller_console.views as V
    calls = []
    monkeypatch.setattr(V, "_mobile_recent", lambda: calls.append("recent") or [])
    monkeypatch.setattr(V, "_mobile_orders", lambda kpi: calls.append("orders") or (kpi, [], True, "", ()))
    c = _dash(monkeypatch, admin=False)
    for q, want in (("", ["recent"]), ("?tab=more", ["recent"]), ("?tab=orders", ["orders"])):
        calls.clear()
        assert c.get("/seller/m" + q).status_code == 200 and calls == want, (q, calls)


def test_collect_and_more_panes_ship_together_so_switching_needs_no_server(mem, monkeypatch):
    c = _dash(monkeypatch, admin=False)
    h = c.get("/seller/m").get_data(as_text=True)
    assert 'id="pane-collect" data-pane="collect" data-title="상품 수집">' in h and 'id="pane-more" data-pane="more" data-title="더보기" hidden>' in h
    m = c.get("/seller/m?tab=more").get_data(as_text=True)
    assert 'data-title="상품 수집" hidden>' in m and 'id="pane-more" data-pane="more" data-title="더보기">' in m
    for page in (h, m):
        assert "history.pushState({pane: key}" in page and 'data-icon="bi-plus-circle" data-icon-on="bi-plus-circle-fill"' in page
        assert 'id="pane-orders"' not in page
    o = c.get("/seller/m?tab=orders").get_data(as_text=True)
    assert 'id="pane-orders"' in o and 'id="pane-collect"' not in o and "history.pushState({pane: key}" in o   # 스크립트는 칸이 없으면 아무것도 안 한다


@pytest.mark.skipif(not os.environ.get("KGP_REQUIRE_BROWSER") and not __import__("importlib").util.find_spec("playwright"), reason="playwright 없음")
def test_tab_switch_between_collect_and_more_makes_no_request():
    """실브라우저(390px): 수집 → 더보기 → 수집을 눌러도 문서 요청이 더 나가지 않고 칸·제목·주소·탭 표시가 바뀐다."""
    import glob
    import threading
    import time
    from playwright.sync_api import sync_playwright
    os.environ["SELLER_CONSOLE_AUTH"] = "0"
    from src.order_webhook import app
    from werkzeug.serving import make_server
    srv = make_server("127.0.0.1", 0, app, threaded=True)
    port = srv.server_port
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as pw:
            exe = glob.glob("/opt/pw-browsers/chromium-*/chrome-linux*/chrome")
            b = pw.chromium.launch(**({"executable_path": exe[0]} if exe else {}))
            p = b.new_page(viewport={"width": 390, "height": 844})
            docs = []
            p.on("request", lambda r: docs.append(r.url) if r.resource_type == "document" else None)
            p.route("**/*", lambda r: r.continue_() if r.request.url.startswith("http://127.0.0.1") else r.abort())
            p.goto(f"http://127.0.0.1:{port}/seller/m", wait_until="domcontentloaded")
            p.wait_for_selector('[data-role="m-tabbar"]')
            n0 = len(docs)
            p.click('.kgp-mtab-item[data-tab="more"]')
            time.sleep(0.3)
            assert p.is_hidden("#pane-collect") and p.is_visible("#pane-more") and p.inner_text('[data-role="m-title"]') == "더보기"
            assert p.url.endswith("/seller/m?tab=more") and "active" in (p.get_attribute('.kgp-mtab-item[data-tab="more"]', "class") or "")
            assert p.is_hidden('[data-role="m-skeleton"]')
            p.click('.kgp-mtab-item[data-tab="collect"]')
            time.sleep(0.3)
            assert p.is_visible("#pane-collect") and p.is_hidden("#pane-more") and p.inner_text('[data-role="m-title"]') == "상품 수집"
            assert p.url.endswith("/seller/m") and "bi-plus-circle-fill" in (p.get_attribute('.kgp-mtab-item[data-tab="collect"] i', "class") or "")
            p.go_back()
            time.sleep(0.3)
            assert p.is_visible("#pane-more")                      # 뒤로 = 앞 칸
            assert len(docs) == n0, f"탭을 넘기는데 문서 요청이 나갔다: {docs[n0:]}"
            b.close()
    finally:
        srv.shutdown()


# ── 느린 요청 기록 ─────────────────────────────────────────────────────────

def test_slow_and_watched_requests_are_noted_without_account_ids(mem, monkeypatch):
    from src.services import perf_log as PL
    PL._BUF.clear()
    monkeypatch.setenv("PERF_LOG", "1")
    monkeypatch.setattr(PL, "_spawn", lambda: None)                # 뒤에서 쓰는 스레드는 끈다 — 아래에서 손으로 쓴다
    PL._THREAD["t"] = None
    c = _dash(monkeypatch, admin=False)
    c.get("/seller/m?tab=more&secret=abc")
    c.get("/seller/static/m_shell.js")
    c.get("/health")
    rows = list(PL._BUF)
    assert [r["path"] for r in rows] == ["/seller/m"]              # 지켜보는 화면만(정적 파일·빠른 요청은 안 남긴다) · 쿼리 글자 없음
    r = rows[0]
    assert r["who"] == "user" and r["st"] == 200 and r["ms"] > 0 and "m_recent" in r["seg"] and r["inflight"] == 0
    assert "u1" not in str(r) and "secret" not in str(r)
    assert PL.flush() == 1 and PL.rows()[-1]["path"] == "/seller/m" and PL.inflight() == 0
    assert PL.wanted("/x", 1500) and not PL.wanted("/x", 200) and not PL.wanted("/static/app.css", 5000)
    monkeypatch.setenv("PERF_LOG", "0")
    assert not PL.wanted("/seller/m", 5000)


def test_inflight_counter_returns_to_zero_even_when_a_request_raises(mem, monkeypatch):
    from src.order_webhook import app
    from src.services import perf_log as PL
    c = app.test_client()
    assert PL.inflight() == 0
    assert c.get("/seller/does-not-exist-" + "x" * 5).status_code in (200, 302, 404)
    assert PL.inflight() == 0


# ── 진단 ──────────────────────────────────────────────────────────────────

def test_pagetime_diag_times_pages_without_logging_in(mem, monkeypatch):
    from src.services import diag_export as DX, today_card as TC
    monkeypatch.setattr(TC, "refresh_async", lambda stores: False)
    monkeypatch.setenv("ADMIN_USER_IDS", "owner-1")
    out = DX.build("pagetime", "admin|dash,m,없는화면|1")
    assert out["who"] == "admin" and out["reps"] == 1
    assert out["pages"]["dash"][0]["status"] == 200 and out["pages"]["dash"][0]["ms"] > 0 and "total;dur=" in out["pages"]["dash"][0]["server_timing"]
    assert out["pages"]["m"][0]["status"] == 200 and out["pages"]["없는화면"] == [{"error": "모르는 화면 이름"}]
    anon = DX.build("pagetime", "anon|login|1")
    assert anon["pages"]["login"][0]["status"] == 200
    assert "owner-1" not in str(out)                               # 계정 식별자는 결과에 없다
    assert "pagetime" in DX.NAMES and "perflog" in DX.NAMES
