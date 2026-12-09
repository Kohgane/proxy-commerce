"""감독 12-09 아침 6 — 공유 수집: 서버는 1초 안에 받아 적고 답한다 · 내용 읽기는 뒤에서 · 결과는 목록·푸시.

운영 실측(아마존 공유 10건): 도착 → 저장 8~13초. 그동안 공유 확장은 「담는 중…」만 보였다.
"""
import os
import time

import pytest

H = {"Accept": "application/json", "X-KG-Source": "ios-share"}


@pytest.fixture()
def env(monkeypatch):
    os.environ["SELLER_CONSOLE_AUTH"] = "0"
    from src.db import image_translate_queue_pg as st
    from src.services import share_inbox as SI
    import src.seller_console.views as V
    st.reset_for_tests()
    kicked, pushed = [], []
    monkeypatch.setattr(SI, "kick", lambda job_id: kicked.append(job_id) or True)       # 뒤에서 담기는 테스트가 손으로 돌린다
    import src.notifications.apns as AP
    monkeypatch.setattr(AP, "notify", lambda uid, title, body, path="": pushed.append((uid, title, body, path)))
    monkeypatch.setattr(V, "_share_wants_json", lambda: True)
    from src.order_webhook import app
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = "u1"
    yield {"c": c, "st": st, "SI": SI, "V": V, "kicked": kicked, "pushed": pushed, "mp": monkeypatch}
    st.reset_for_tests()


def _slow_core(calls, out=None, sleep=0.0):
    def core(raw, *, url, seller_id, seller_ids, final_url="", source="mobile", page=None):
        calls.append({"raw": raw, "url": url, "seller_id": seller_id, "page": page})
        if sleep:
            time.sleep(sleep)
        return (out or {"ok": True, "duplicate": False, "item_id": "it-1", "title": "핸드드립 커피 원두"}), {"ok": True}
    return core


def test_app_share_is_answered_before_the_product_page_is_read(env):
    import src.api.extension_api as X
    calls = []
    env["mp"].setattr(X, "share_collect_core", _slow_core(calls, sleep=5))            # 읽기가 5초 걸려도
    t0 = time.perf_counter()
    r = env["c"].post("/seller/collect/share", data={"url": "https://www.amazon.com/dp/B0TESTTEST", "page_price": "14.99", "page_currency": "USD"}, headers=H)
    took = time.perf_counter() - t0
    j = r.get_json()
    assert r.status_code == 200 and took < 1.0, f"{took:.2f}s"
    assert j["ok"] and j["pending"] and j["headline"] == "받았어요 ✓" and "읽는 중" in j["sub"] and j["path"] == "/seller/collect/history"
    assert calls == [] and env["kicked"] == [j["job"]]                                 # 읽기는 요청 안에서 안 했다 · 뒤에서 담기를 띄웠다
    job = env["SI"].get(j["job"])
    assert job["state"] == "queued" and job["url"].startswith("https://www.amazon.com/dp/") and job["seller_id"]
    assert env["st"].state_get("help:share_arrivals")["rows"][0]["stage"] == "queued"


def test_background_uses_the_same_core_and_records_time_result_and_push(env):
    import src.api.extension_api as X
    calls = []
    env["mp"].setattr(X, "share_collect_core", _slow_core(calls, sleep=0.05))
    j = env["c"].post("/seller/collect/share", data={"url": "https://www.amazon.com/dp/B0TESTTEST", "page_price": "14.99"}, headers=H).get_json()
    done = env["SI"].process(j["job"])
    assert calls and calls[0]["url"].startswith("https://www.amazon.com/dp/") and (calls[0]["page"] or {}).get("price") in ("14.99", 14.99)
    assert done["state"] == "done" and done["item_id"] == "it-1" and done["ms"] >= 50 and done["raw"] == "" and done["page"] == {}
    assert env["pushed"] and env["pushed"][0][1] == "담았어요" and env["pushed"][0][3] == "/seller/m/item/it-1"
    assert env["SI"].process(j["job"]) == {}                                          # 같은 줄을 두 번 담지 않는다
    assert len(calls) == 1


def test_failure_is_kept_with_its_reason_and_shown_until_dismissed(env):
    import src.api.extension_api as X
    env["mp"].setattr(X, "share_collect_core", _slow_core([], out={"ok": False, "error": "알리익스프레스는 서버에서 상품 페이지를 읽을 수 없어요(봇 차단)"}))
    c = env["c"]
    j = c.post("/seller/collect/share", data={"url": "https://a.aliexpress.com/_abc"}, headers=H).get_json()
    assert c.get("/seller/collect/share/inbox.json").get_json()["pending"][0]["id"] == j["job"]
    env["SI"].process(j["job"])
    box = c.get("/seller/collect/share/inbox.json").get_json()
    assert box["pending"] == [] and box["failed"][0]["error"].startswith("알리익스프레스는") and box["failed"][0]["host"] == "a.aliexpress.com"
    assert env["pushed"][0][1] == "담지 못했어요"
    assert c.post(f"/seller/collect/share/inbox/{j['job']}/dismiss").get_json()["ok"]
    assert c.get("/seller/collect/share/inbox.json").get_json()["failed"] == []
    with c.session_transaction() as s:
        s["user_id"] = "someone-else"
    assert c.get("/seller/collect/share/inbox.json").get_json() == {"ok": True, "pending": [], "failed": [], "recent_done": 0}   # 남의 줄은 안 보인다


def test_known_product_is_answered_as_duplicate_right_away(env):
    import src.api.extension_api as X
    import src.seller_console.collect_history_store as CH
    env["mp"].setattr(CH, "find_by_product_key", lambda url, seller_ids=None: {"id": "old-1", "title": "이미 담은 것"})
    env["mp"].setattr(X, "share_collect_core", lambda *a, **k: (_ for _ in ()).throw(AssertionError("이미 담은 상품인데 다시 읽었다")))
    env["mp"].setattr(env["V"], "_get_owned_item", lambda iid: {"id": iid, "title": "이미 담은 것"})
    j = env["c"].post("/seller/collect/share", data={"url": "https://www.amazon.com/dp/B0TESTTEST"}, headers=H).get_json()
    assert j["ok"] and j["dup"] and j["item_id"] == "old-1" and not j.get("pending") and env["kicked"] == []


def test_if_the_line_cannot_be_written_the_old_waiting_path_answers(env):
    import src.api.extension_api as X
    calls = []
    env["mp"].setattr(X, "share_collect_core", _slow_core(calls))
    env["mp"].setattr(env["SI"], "accept", lambda **k: (_ for _ in ()).throw(RuntimeError("db down")))
    env["mp"].setattr(env["V"], "_get_owned_item", lambda iid: {"id": iid, "title": "핸드드립 커피 원두"})
    j = env["c"].post("/seller/collect/share", data={"url": "https://www.amazon.com/dp/B0TESTTEST"}, headers=H).get_json()
    assert j["ok"] and not j.get("pending") and j["item_id"] == "it-1" and len(calls) == 1   # 받아 적지 못했으면 「받았어요」라고 하지 않는다


def test_switch_off_keeps_the_old_behaviour(env):
    import src.api.extension_api as X
    calls = []
    env["mp"].setattr(X, "share_collect_core", _slow_core(calls))
    env["mp"].setattr(env["V"], "_get_owned_item", lambda iid: {"id": iid, "title": "핸드드립 커피 원두"})
    env["mp"].setenv("SHARE_FAST_ACCEPT", "0")
    j = env["c"].post("/seller/collect/share", data={"url": "https://www.amazon.com/dp/B0TESTTEST"}, headers=H).get_json()
    assert not j.get("pending") and j["item_id"] == "it-1" and len(calls) == 1 and env["kicked"] == []


def test_sweep_picks_up_lines_left_behind_by_a_restart(env):
    from datetime import datetime, timedelta, timezone
    import src.api.extension_api as X
    calls = []
    env["mp"].setattr(X, "share_collect_core", _slow_core(calls))
    SI = env["SI"]
    job = SI.accept(seller_id="u1", seller_ids={"u1"}, raw="x", url="https://www.amazon.com/dp/B0TESTTEST")
    assert SI.sweep() == {"picked": 0, "ok": 0, "failed": 0}                           # 방금 받은 줄은 스레드가 담는 중일 수 있다 — 안 건드린다
    old = (datetime.now(timezone.utc) - timedelta(seconds=200)).isoformat()
    SI._patch(job["id"], at=old)
    assert SI.sweep() == {"picked": 1, "ok": 1, "failed": 0} and SI.get(job["id"])["state"] == "done" and len(calls) == 1
    stuck = SI.accept(seller_id="u1", seller_ids={"u1"}, raw="x", url="https://www.amazon.com/dp/B0TESTTES2")
    SI._patch(stuck["id"], at=old, tries=3)
    r = SI.sweep()
    assert r["failed"] == 1 and SI.get(stuck["id"])["state"] == "failed" and "세 번" in SI.get(stuck["id"])["error"]


def test_list_screens_carry_the_strip_and_web_share_still_waits(env):
    c = env["c"]
    for path in ("/seller/m", "/seller/collect/history"):
        h = c.get(path).get_data(as_text=True)
        assert 'data-role="share-inbox"' in h and "/seller/collect/share/inbox.json" in h, path
    env["mp"].setattr(env["V"], "_share_wants_json", lambda: False)                    # 단축어·PWA 공유(결과 화면)는 예전처럼 기다렸다 보인다
    import src.api.extension_api as X
    calls = []
    env["mp"].setattr(X, "share_collect_core", _slow_core(calls))
    r = c.get("/seller/collect/share?text=https://www.amazon.com/dp/B0TESTTEST")
    assert r.status_code == 200 and len(calls) == 1 and env["kicked"] == []
