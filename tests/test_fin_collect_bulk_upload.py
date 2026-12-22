"""collect-1·4 — 여러 개 등록은 낱개 등록과 같은 검사를 지나고 같은 기록을 남긴다(마켓 호출은 전부 가짜)."""
import json
import time

import pytest

from src.seller_console import collect_history_store as CH
from src.seller_console import views as V
from src.seller_console.upload_dispatcher import DispatchResult, UploadResult


class FakeDispatcher:
    """마켓에 보내는 자리 — `fail`에 든 마켓만 실패로 답한다."""

    def __init__(self, fail=()):
        self.calls, self.fail = [], set(fail)

    def dispatch(self, product, markets):
        self.calls.append((product, list(markets)))
        rs = [UploadResult(market=m, success=m not in self.fail, message="마켓이 거부했어요" if m in self.fail else "등록됨",
                           external_product_id=None if m in self.fail else f"no-{len(self.calls)}") for m in markets]
        ok = sum(r.success for r in rs)
        return DispatchResult(product_url="", results=rs, total=len(rs), succeeded=ok, failed=len(rs) - ok)


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    from src.db import image_translate_queue_pg as st
    from src.order_webhook import app
    monkeypatch.setattr(st, "_enabled", lambda: False)
    monkeypatch.setattr(st, "_MEM_STATE", {})
    monkeypatch.setattr(CH, "_pg_backend", lambda: None)
    monkeypatch.setattr(CH, "_in_memory", [])
    monkeypatch.setattr(V, "_shared_markets", lambda: True)
    monkeypatch.setattr(V, "_outbound_images", lambda pd, iid: (pd, [], {"ok": True, "bad": []}))
    fake = FakeDispatcher()
    monkeypatch.setattr(V, "_get_upload_dispatcher", lambda: fake)
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c, fake


def _seed(title, **extra):
    iid = CH.append(source="extension", url=f"https://shop.example/p/{title}", title=title, price="100", currency="CNY",
                    seller_id="default", extra={"title_ko": title, **extra})
    return iid[0] if isinstance(iid, tuple) else iid


def _uploaded(iid):
    return json.loads(CH.get(iid, seller_ids={"default"})["extra_json"]).get("uploaded") or []


def test_split_partial_keeps_success_and_reports_missing_part(env, monkeypatch):
    from src.channel_sync import smartstore_uploader as ss
    from src.seller_console.upload_dispatcher import UploadDispatcher

    c, fake = env
    iid = _seed("분할 의자")
    made = {"product_id": "123", "channel_product_no": "987", "sent": {"sale_price": 50000}}
    monkeypatch.setattr(ss, "upload", lambda _: {
        **made, "split_products": [made], "split_failed": [{"suffix": "구성 2", "error": "raw error"}]})

    def dispatch(product, markets):
        r = UploadDispatcher()._upload_smartstore(product)
        r.market = markets[0]
        return DispatchResult("", [r], total=1, succeeded=1)

    monkeypatch.setattr(fake, "dispatch", dispatch)
    market = "smartstore:gocosmos"
    d = c.post("/seller/collect/bulk-upload", json={"item_ids": [iid], "markets": [market]}).get_json()
    assert d["partial"] == 1 and d["succeeded"] == 0
    row = d["results"][0]
    assert row["state"] == row["lines"][0]["state"] == "partial" and not row["ok"]
    assert "1개 실패" in row["lines"][0]["message"]
    assert "일부 등록" in V.push_upload_text(d)[0]
    assert "6개 실패" in V.push_upload_text(dict(d, total=10, succeeded=3, failed=6))[0]
    assert V.push_upload_text(row)[0] == "일부만 등록됐어요"
    assert [u["product_id"] for u in _uploaded(iid)] == ["123"]
    extra = json.loads(CH.get(iid, seller_ids={"default"})["extra_json"])
    fail, = extra["upload_fails"]
    assert fail["market"] == market and "구성 2" in fail["reason"]
    assert "raw error" not in fail["reason"]


def test_unknown_bulk_stays_blocked_and_does_not_leak_confirmation(env, monkeypatch):
    c, fake = env
    market = "smartstore:gocosmos"
    payload = {"item_ids": [_seed("응답 끊김")], "markets": [market]}

    def dispatch(product, markets):
        fake.calls.append(markets)
        r = UploadResult(market=market, success=False, message="확인 필요", error_code="registration_unknown")
        return DispatchResult("", [r], total=1, failed=1)

    monkeypatch.setattr(fake, "dispatch", dispatch)
    for _ in range(2):
        d = c.post("/seller/collect/bulk-upload", json=payload).get_json()
        assert d["unknown"] == 1 and d["succeeded"] == 0
        assert d["results"][0]["lines"][0]["unknown"]
        assert "확인 필요" in V.push_upload_text(d)[0]
        assert "registration_checks" not in json.dumps(d)
    assert fake.calls == [[market]]
    d["results"].append({"state": "failed", "lines": [{"unknown": False}]})
    title, detail = V.push_upload_text(dict(d, total=2, failed=2))
    assert "1개 확인 필요" in title and "1개 실패" in detail


def test_bulk_success_is_recorded_like_a_single_registration(env):
    c, fake = env
    iid = _seed("컵")
    d = c.post("/seller/collect/bulk-upload", json={"item_ids": [iid], "markets": ["coupang:woojoo"]}).get_json()
    assert d["succeeded"] == 1 and d["results"][0]["state"] == "done"
    assert [u["market"] for u in _uploaded(iid)] == ["coupang:woojoo"]


def test_bulk_never_sends_a_market_that_already_has_the_product(env):
    c, fake = env
    iid = _seed("접시", uploaded=[{"market": "coupang:woojoo", "product_id": "777", "at": "2026-12-01T00:00:00+00:00"}])
    d = c.post("/seller/collect/bulk-upload", json={"item_ids": [iid], "markets": ["coupang:woojoo"]}).get_json()
    row = d["results"][0]
    assert fake.calls == [] and d["succeeded"] == 0 and row["state"] == "skipped"
    assert "이미 등록" in row["lines"][0]["message"] and "777" in row["lines"][0]["message"]
    # 다른 마켓을 같이 고르면 남은 마켓만 보낸다
    d = c.post("/seller/collect/bulk-upload",
               json={"item_ids": [iid], "markets": ["coupang:woojoo", "smartstore:gocosmos"]}).get_json()
    assert [m for _p, m in fake.calls] == [["smartstore:gocosmos"]]
    assert {x["market"]: x["state"] for x in d["results"][0]["lines"]} == {
        "coupang:woojoo": "skipped", "smartstore:gocosmos": "done"}


def test_bulk_stops_on_the_risk_gate_and_keeps_going_with_the_next(env, monkeypatch):
    from src.services import risk_gate
    c, fake = env
    risky, fine = _seed("전기주전자"), _seed("수건")
    monkeypatch.setattr(V, "_risk_scan_for", lambda iid, ex, pd: {"iid": iid})
    monkeypatch.setattr(risk_gate, "notice_kinds", lambda sc: [])
    monkeypatch.setattr(risk_gate, "holds", lambda sc: [{"short": "전기용품 인증"}] if sc["iid"] == risky else [])
    monkeypatch.setattr(risk_gate, "card", lambda sc: {"x": 1})
    d = c.post("/seller/collect/bulk-upload", json={"item_ids": [risky, fine], "markets": ["coupang:woojoo"]}).get_json()
    by = {r["id"]: r for r in d["results"]}
    assert by[risky]["state"] == "failed" and by[risky]["reason"] == "risk" and "전기용품 인증" in by[risky]["error"]
    assert by[fine]["state"] == "done" and len(fake.calls) == 1


def test_one_market_failing_is_partial_not_success(env):
    c, fake = env
    fake.fail = {"smartstore:gocosmos"}
    iid = _seed("의자")
    d = c.post("/seller/collect/bulk-upload",
               json={"item_ids": [iid], "markets": ["coupang:woojoo", "smartstore:gocosmos"]}).get_json()
    row = d["results"][0]
    assert d["succeeded"] == 0 and d["partial"] == 1 and row["ok"] is False and row["state"] == "partial"
    bad = next(x for x in row["lines"] if x["state"] == "failed")
    assert bad["message"] == "마켓이 거부했어요" and "고코스모스" in bad["market_label"]


def test_saved_margin_wins_over_the_one_picked_in_the_window(env):
    c, fake = env
    a, b = _seed("가", target_margin_pct=31), _seed("나")
    c.post("/seller/collect/bulk-upload", json={"item_ids": [a, b], "markets": ["coupang:woojoo"], "target_margin_pct": 25})
    assert [p["target_margin_pct"] for p, _m in fake.calls] == [31.0, 25.0]


def test_async_bulk_reports_each_finished_product(env):
    c, fake = env
    ids = [_seed("하나"), _seed("둘")]
    r = c.post("/seller/collect/bulk-upload", json={"item_ids": ids, "markets": ["coupang:woojoo"], "async": True})
    assert r.status_code == 202
    for _ in range(200):
        lookup = c.get(r.get_json()["poll"])
        assert lookup.cache_control.no_store
        j = lookup.get_json()
        assert j["item_ids"] == ids and j["markets"] == ["coupang:woojoo"]
        if j["state"] == "done":
            break
        time.sleep(0.05)
    assert j["state"] == "done" and j["total"] == 2 and [x["state"] for x in j["items"]] == ["done", "done"]
    assert j["body"]["succeeded"] == 2 and "result" not in j["items"][0]
    assert all(_uploaded(i) for i in ids)


def test_bulk_request_id_reserves_once_before_ack(env, monkeypatch):
    from threading import Event
    c, fake = env
    path = "/seller/collect/bulk-upload"
    payload = {"item_ids": [_seed("의자")], "markets": ["coupang:woojoo"], "async": True,
               "target_margin_pct": 35, "request_id": "a" * 32}
    started, release = Event(), Event()
    original = V._bulk_upload_run
    workers = []

    def pause(data, job_id):
        workers.append(job_id)
        started.set()
        assert release.wait(5)
        return original(data, job_id=job_id)

    monkeypatch.setattr(V, "_bulk_upload_run", pause)
    poll = "/seller/collect/upload/job/" + payload["request_id"]
    try:
        assert c.post(path, json=payload).status_code == 202
        assert started.wait(3)
        assert c.get(poll).get_json()["state"] == "running"
        assert c.post(path, json=payload).get_json()["poll"] == poll
        for field, value in [("target_margin_pct", 20), ("item_ids", ["other"]), ("markets", ["shopify"])]:
            assert c.post(path, json={**payload, field: value}).status_code == 409
        with monkeypatch.context() as mp:
            mp.setattr(V, "_seller_id", lambda: "other")
            assert c.get(poll).status_code == 404
            assert c.post(path, json=payload).status_code == 409
        assert c.post(path, json={**payload, "async": False}).status_code == 400
        for invalid in (None, "", "../job", "A" * 32, ["a"]):
            assert c.post(path, json={**payload, "request_id": invalid}).status_code == 400
    finally:
        release.set()
    for _ in range(100):
        if c.get(poll).get_json()["state"] == "done":
            break
        time.sleep(.05)
    assert c.post(path, json=payload).get_json()["poll"] == poll
    assert c.get(poll).get_json()["body"]["succeeded"] == 1
    assert workers == [payload["request_id"]] and len(fake.calls) == 1


def test_selection_is_receipt_only(env, monkeypatch):
    c, fake = env
    ids = [_seed("접수 상품"), _seed("남은 상품")]
    path = "/seller/collect/bulk-upload"
    payload = {"item_ids": ids[:1], "markets": ["coupang:woojoo"], "async": True,
               "request_id": "e" * 32, "selection_ids": ids}
    for bad in [ids[::-1], ids * 2, ids + [[]], ids + [" "], ids + ["x" * 129],
                ids + list(map(str, range(1000))), "invalid"]:
        assert c.post(path, json={**payload, "selection_ids": bad}).status_code == 400
    assert c.post(path, json=payload).status_code == 202
    assert c.post(path, json=payload).status_code == 202
    assert c.post(path, json={**payload, "selection_ids": ids[:1]}).status_code == 409
    poll = "/seller/collect/upload/job/" + payload["request_id"]
    for _ in range(100):
        job = c.get(poll).get_json()
        if job["state"] == "done":
            break
        time.sleep(.05)
    assert job["selection_ids"] == ids and job["item_ids"] == ids[:1]
    with c.application.test_request_context():
        headers = {"X-Bulk-Scope": V._bulk_resume_scope()}
    assert c.get(poll, headers=headers).status_code == 200
    assert job["total"] == job["body"]["succeeded"] == len(fake.calls) == 1
    monkeypatch.setattr(V, "_seller_id", lambda: "other")
    assert c.get(poll).status_code == 404
    assert c.get(poll, headers=headers).status_code == 403
    assert c.post(path, json={**payload, "request_id": "f" * 32}, headers=headers).status_code == 403
    assert len(fake.calls) == 1


def test_bulk_thread_start_failure_leaves_interrupted_receipt(env, monkeypatch):
    import threading
    c, fake = env
    payload = {"item_ids": [_seed("의자")], "markets": ["coupang:woojoo"], "async": True,
               "request_id": "b" * 32}

    def fail_start(self):
        raise RuntimeError("cannot start thread")

    with monkeypatch.context() as mp:
        mp.setattr(threading.Thread, "start", fail_start)
        assert c.post("/seller/collect/bulk-upload", json=payload).status_code == 503
    replay = c.post("/seller/collect/bulk-upload", json=payload)
    assert c.get(replay.get_json()["poll"]).get_json()["state"] == "interrupted"
    assert not fake.calls


def test_too_many_is_refused_out_loud(env):
    c, _ = env
    r = c.post("/seller/collect/bulk-upload", json={"item_ids": [str(i) for i in range(V.BULK_UPLOAD_MAX + 1)], "markets": ["coupang"]})
    assert r.status_code == 400 and "나눠서" in r.get_json()["error"]


def test_one_push_at_the_end_says_how_many():
    assert V.push_upload_text({"bulk": True, "total": 3, "succeeded": 2})[0] == "상품 3개 중 2개 등록했어요"
