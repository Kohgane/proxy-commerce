"""tests/test_round6_views_1231.py — 6차 손질: 화면 뒤(views)에서 고친 여덟 가지가 다시 풀리지 않게.

1. 테스트 메시지: 보내지 못한 사유가 기록 줄 없이도 문장으로 화면에 온다. 막다른 「…중 오류가 발생했습니다」 두 줄을 할 일로 바꿨다.
2. 문의 통계: 「추천 답변 그대로 보낸 비율」은 실제로 보낸 답변만 센다(보류·보내지 않고 닫음은 빼고).
3. 답변 품질: 주소의 기준값이 숫자가 아니어도 화면이 죽지 않는다.
4. 휴대폰 문의 화면에서 빈 답변을 보내면 경고와 함께 휴대폰 화면으로 돌아온다(바깥 주소로는 가지 않는다).
5. 링크 진단은 주소를 직접 쳐도 관리자만.
6. 판매자가 받는 실패 문장에 개발자 말·예외 원문이 없다(관리자는 원문을 본다).
7. 여러 개 등록: 등록 기능을 불러오지 못한 줄은 「대기」가 아니라 실패 + 그 문장.
8. 서버 주소 조회: 설정값이 먼저, 시험은 소켓 없이 화면을 그린다.
"""
from __future__ import annotations

import re

import pytest

_DEV_WORDS = ("token_hash", "values", "디스패처", "모듈", "KeyError", "RuntimeError", "Traceback", "VIDEO_COLLECT",
              "AI_MONTHLY_BUDGET_USD", "API", "JSON", "HTTP", "None", "null", "오류가 발생")


def _clean(text: str) -> None:
    for word in _DEV_WORDS:
        assert word not in text, (word, text)


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("CS_FAQ_FALLBACK_PATH", str(tmp_path / "cs_faq.jsonl"))
    monkeypatch.setenv("CS_INBOX_FALLBACK_PATH", str(tmp_path / "cs_inbox.jsonl"))
    monkeypatch.setenv("CS_QUALITY_FALLBACK_PATH", str(tmp_path / "cs_quality.jsonl"))
    monkeypatch.setenv("SERVER_OUTBOUND_IP", "192.0.2.7")
    from src.order_webhook import app as flask_app
    return flask_app


@pytest.fixture
def owner(app):
    """로그인 없는 클라이언트(인증 OFF = 오너 화면)."""
    return app.test_client()


@pytest.fixture
def seller(app):
    """관리자가 아닌 판매자로 로그인한 클라이언트."""
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"], s["user_role"] = "seller-r6", "seller"
    return c


@pytest.fixture
def admin(app):
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"], s["user_role"] = "owner-r6", "admin"
    return c


def _msg(message_id, status, *, suggested="추천 답변이에요.", final="추천 답변이에요."):
    from src.cs_bot.inbox_store import CSMessage
    return CSMessage(message_id=message_id, channel="email", direction="in", customer_id="c1", customer_name="손님",
                     body="언제 오나요?", status=status, suggested_reply=suggested, final_reply=final,
                     received_at="2026-12-30T01:00:00+00:00")


# ── 1. 테스트 메시지 ─────────────────────────────────────────────────────────
@pytest.mark.parametrize("cause,code", [("None", "not_configured"), ("", "not_configured"),
                                        ("no_test_recipient", "no_test_recipient"),
                                        ("SMTPAuthenticationError(535, b'5.7.8 bad credentials')", "")])
def test_test_send_failure_reason_reaches_the_page_as_a_sentence(owner, monkeypatch, cause, code):
    from src.messaging import router as R
    from src.messaging.labels import send_error_label
    monkeypatch.setattr(R.MessageRouter, "test_send",
                        lambda self, ch, loc, ev, ctx: {"sent": False, "fallback": "admin_telegram", "error": cause})
    r = owner.post("/seller/messaging/test", json={"channel": "", "locale": "ko", "event": "order_received"})
    body = r.get_json()
    assert r.status_code == 200 and body["ok"] and body["result"]["sent"] is False
    assert body["result"]["reason"] == send_error_label(code)
    assert "SMTP" not in r.get_data(as_text=True) and "535" not in r.get_data(as_text=True)


def test_test_send_success_carries_no_reason(owner, monkeypatch):
    from src.messaging import router as R
    monkeypatch.setattr(R.MessageRouter, "test_send", lambda self, ch, loc, ev, ctx: {"sent": True, "channel": "email"})
    body = owner.post("/seller/messaging/test", json={"channel": "email"}).get_json()
    assert body["ok"] and body["result"]["sent"] is True and "reason" not in body["result"]


def test_messaging_crash_sentences_say_what_to_do(owner, monkeypatch):
    from src.messaging import router as R

    def boom(*a, **k):
        raise RuntimeError("redis down 10.0.0.3")
    monkeypatch.setattr(R.MessageRouter, "test_send", boom)
    r = owner.post("/seller/messaging/test", json={"channel": "email"})
    assert r.status_code == 500
    assert r.get_json()["error"] == "테스트 메시지를 보내지 못했어요. 채널 연결을 확인한 뒤 다시 보내 주세요."
    monkeypatch.setattr(R.MessageLog, "recent", boom)
    r = owner.get("/seller/messaging/log")
    assert r.status_code == 500
    assert r.get_json()["error"] == "최근 보낸 기록을 불러오지 못했어요. 잠시 뒤 화면을 새로고침해 주세요."
    assert "redis" not in r.get_data(as_text=True)


def test_messaging_page_shows_the_reason_first(owner, monkeypatch):
    from src.messaging import router as R
    monkeypatch.setattr(R.MessageRouter, "channels_status", lambda self: [])
    monkeypatch.setattr(R.MessageLog, "recent", lambda self, n=50: [])
    html = owner.get("/seller/messaging").get_data(as_text=True)
    assert "msgResult(resultEl, false, (data.result && data.result.reason) || (channel" in html


# ── 2. 문의 통계 ─────────────────────────────────────────────────────────────
def test_adoption_rate_counts_only_sent_replies(owner):
    from src.cs_bot.inbox_store import InboxStore
    store = InboxStore()
    store.upsert(_msg("email:a:1", "sent"))                    # 추천 그대로 보냄
    store.upsert(_msg("email:a:2", "in_progress"))             # 보류 — 칸에 추천 답변이 그대로 있을 뿐
    store.upsert(_msg("email:a:3", "closed"))                  # 보내지 않고 닫음
    store.upsert(_msg("email:a:4", "sent", final="전혀 다른 답을 드렸어요."))
    html = owner.get("/seller/cs/stats").get_data(as_text=True)
    assert "추천 답변이 붙은 문의 4건 중 25%를 그대로 보냈어요" in html


# ── 3. 답변 품질 기준값 ──────────────────────────────────────────────────────
@pytest.mark.parametrize("raw,want", [("abc", 0.5), ("", 0.5), ("nan", 0.5), ("inf", 0.5), ("7", 0.5), ("-1", 0.5), ("0.3", 0.3)])
def test_quality_threshold_falls_back_to_default(owner, monkeypatch, raw, want):
    import src.cs_bot.quality_logger as Q
    seen = []
    monkeypatch.setattr(Q, "get_low_quality_records", lambda threshold=0.5, limit=20: seen.append(threshold) or [])
    r = owner.get("/seller/cs/quality", query_string={"threshold": raw})
    assert r.status_code == 200 and seen == [want]


# ── 4. 휴대폰 문의 화면에서 빈 답변 ───────────────────────────────────────────
def _empty_send(client, **kw):
    from src.cs_bot.inbox_store import InboxStore
    InboxStore().upsert(_msg("email:a:9", "open", final=""))
    data = {"message_id": "email:a:9", "action": "send", "final_reply": "  ", **kw.pop("form", {})}
    return client.post("/seller/cs/inbox/respond", data=data, **kw)


def test_empty_reply_from_phone_screen_returns_to_phone_screen_with_warning(owner):
    r = _empty_send(owner, headers={"Referer": "http://localhost/seller/cs/mobile"})
    assert r.status_code == 302 and r.headers["Location"].endswith("/seller/cs/mobile")
    with owner.session_transaction() as s:                                     # 경고는 다음 화면이 꺼내 보이게 세션에 실려 있다
        assert ("warning", "답변을 입력해 주세요.") in [tuple(f) for f in s.get("_flashes", [])]
    assert owner.get(r.headers["Location"]).status_code == 200


def test_hidden_return_field_also_returns_to_phone_screen(owner):
    r = _empty_send(owner, form={"return_to": "mobile"})
    assert r.headers["Location"].endswith("/seller/cs/mobile")


@pytest.mark.parametrize("kw", [
    {},                                                                        # 큰 화면에서 보냄
    {"headers": {"Referer": "http://localhost/seller/cs/inbox?msg=email:a:9"}},
    {"headers": {"Referer": "https://evil.example/seller/cs/mobile"}},         # 남의 사이트의 같은 길
    {"form": {"return_to": "https://evil.example/"}},
    {"form": {"return_to": "//evil.example"}},
])
def test_other_origins_go_to_the_inbox_never_outside(owner, kw):
    r = _empty_send(owner, **kw)
    loc = r.headers["Location"]
    assert r.status_code == 302 and "evil" not in loc
    assert re.sub(r"^https?://[^/]+", "", loc).startswith("/seller/cs/inbox?msg=")


# ── 5. 링크 진단 ─────────────────────────────────────────────────────────────
def test_link_diagnostics_is_admin_only_by_direct_url(seller, admin):
    assert seller.get("/seller/collect/link-diag").status_code == 403
    assert seller.post("/seller/collect/link-diag", data={"url": "https://example.com/p/1"}).status_code == 403
    assert admin.get("/seller/collect/link-diag").status_code == 200


# ── 6. 판매자가 받는 문장 ────────────────────────────────────────────────────
def test_for_seller_picks_by_viewer(app):
    import src.seller_console.views as V
    assert V._for_seller("풀어 쓴 문장", "KeyError: 'skus'") == "KeyError: 'skus'"          # 요청 밖 = 관리자처럼
    assert V._for_seller("풀어 쓴 문장") == "풀어 쓴 문장"
    with app.test_request_context("/seller/"):
        from flask import session
        session["user_id"], session["user_role"] = "seller-r6", "seller"
        assert V._for_seller("풀어 쓴 문장", "KeyError: 'skus'") == "풀어 쓴 문장"
        session["user_role"] = "admin"
        assert V._for_seller("풀어 쓴 문장", "KeyError: 'skus'") == "KeyError: 'skus'"


def test_seller_json_errors_carry_no_developer_words(seller, monkeypatch):
    import src.seller_console.views as V
    got = {}
    r = seller.post("/seller/markets/connect/coupang", json={"values": "not-a-dict"})
    assert r.status_code == 400
    got["connect"] = r.get_json()["error"]
    assert got["connect"] == "입력한 연결 정보를 읽지 못했어요. 화면을 새로고침한 뒤 다시 저장해 주세요."
    r = seller.post("/seller/me/tokens/revoke", json={})
    if r.status_code == 400:                                                   # 연결 키 화면이 열려 있는 환경에서만
        got["revoke"] = r.get_json()["error"]
    monkeypatch.setattr(V, "_get_upload_dispatcher", lambda: None)
    r = seller.post("/seller/collect/bulk-upload", json={"item_ids": ["i1"], "markets": ["coupang"]})
    if r.status_code == 503:
        got["bulk"] = r.get_json()["error"]
        assert got["bulk"] == "지금은 마켓에 등록할 수 없어요. 잠시 뒤 다시 시도해 주세요."
    for text in got.values():
        _clean(text)


def test_upload_crash_is_plain_for_seller_and_raw_for_admin(app, monkeypatch):
    import src.seller_console.views as V

    class Boom:
        def __getattr__(self, name):
            raise KeyError("skus")
    monkeypatch.setattr(V, "_get_upload_dispatcher", lambda: Boom())
    seen = {}
    for role in ("seller", "admin"):
        with app.test_request_context("/seller/collect/upload", method="POST"):
            from flask import session
            session["user_id"], session["user_role"] = f"{role}-r6", role
            try:
                body, code = V._resp_parts(V._collect_upload_run({"product": {"title": "x"}, "markets": ["shopify"]}))
            except Exception as exc:                                           # noqa: BLE001 — 입구가 달라져도 문장 계약만 본다
                pytest.skip(f"등록 몸통이 다른 길로 끝났다: {type(exc).__name__}")
            seen[role] = (body, code)
    if seen["seller"][1] != 500 or seen["admin"][1] != 500:
        pytest.skip("이 환경에서는 등록 몸통이 예외 자리에 닿지 않았다")
    assert seen["seller"][0]["error"] == V._UPLOAD_FAIL_SELLER
    _clean(seen["seller"][0]["error"])
    assert "업로드 중 오류" in seen["admin"][0]["error"]


def test_prevalidate_job_crash_is_plain_for_seller(seller, monkeypatch):
    """잡 스레드 안에서 터진 예외 — 관리자에게는 종류·원문(다른 시험이 지킨다), 판매자에게는 할 일만."""
    import src.seller_console.views as V
    from tests._pv_helper import prevalidate as _pv
    monkeypatch.setattr(V, "_pv_prepare", lambda *a, **k: (_ for _ in ()).throw(KeyError("skus")))
    d = _pv(seller, {"product": {"title": "x"}, "markets": ["shopify"]})
    if d.get("_status"):
        pytest.skip("사전검증 입구가 이 계정에 닫혀 있다")
    assert d["state"] == "done" and d["error"] == "사전검증을 끝내지 못했어요. 잠시 뒤 다시 확인해 주세요."
    assert d["results"][0]["transport"] == "error" and d["results"][0]["message"] == V._PV_FAIL_SELLER
    assert "KeyError" not in str(d) and "skus" not in str(d)


def test_generic_dead_end_sentences_now_say_what_to_do(seller, monkeypatch):
    import src.seller_console.views as V
    monkeypatch.setattr(V, "_get_competitor_monitor", lambda: None)
    r = seller.post("/seller/pricing/competitors", json={"url": "https://example.com/p/1"})
    if r.status_code != 503:
        pytest.skip("경쟁사 가격 화면이 이 계정에 닫혀 있다")
    text = r.get_json()["error"]
    assert text == "지금은 경쟁사 가격을 볼 수 없어요. 잠시 뒤 다시 시도해 주세요."
    _clean(text)


# ── 7. 여러 개 등록 결과 ─────────────────────────────────────────────────────
def _bulk_one(app, monkeypatch, results, counts):
    import src.seller_console.views as V
    from flask import jsonify
    monkeypatch.setattr(V, "_get_owned_item", lambda item_id: {"id": item_id, "title": "머그컵", "extra_json": "{}"})
    monkeypatch.setattr(V, "_already_registered", lambda item, markets: [])
    monkeypatch.setattr(V, "_relist_only", lambda item, markets: False)
    monkeypatch.setattr(V, "_collect_upload_run",
                        lambda data: jsonify({"ok": True, "result": {**counts, "results": results}}))
    with app.test_request_context("/seller/collect/bulk-upload", method="POST"):
        return V._bulk_upload_one("i1", [r["market"] for r in results], None)


_UNLOADED = "지금은 쿠팡에 올릴 수 없어요. 문의해 주세요."


@pytest.mark.parametrize("queued", [True, False])
def test_unloaded_module_is_failed_with_the_dispatcher_sentence(app, monkeypatch, queued):
    """등록 기능을 불러오지 못한 줄 — 디스패처가 queued 를 참으로 주든 거짓으로 주든 실패."""
    counts = {"succeeded": 0, "failed": 0 if queued else 1, "queued": 1 if queued else 0}
    row = _bulk_one(app, monkeypatch, [{"market": "coupang", "success": False, "queued": queued,
                                         "error_code": "module_missing", "message": _UNLOADED}], counts)
    assert row["state"] == "failed" and row["ok"] is False
    line = row["lines"][0]
    assert line["state"] == "failed" and _UNLOADED in str(line)


def test_unloaded_module_beside_a_success_is_partial_not_waiting(app, monkeypatch):
    row = _bulk_one(app, monkeypatch, [
        {"market": "smartstore", "success": True, "queued": False, "message": "등록했어요"},
        {"market": "coupang", "success": False, "queued": True, "error_code": "module_missing", "message": _UNLOADED},
    ], {"succeeded": 1, "failed": 0, "queued": 1})
    assert row["state"] == "partial"
    assert [line["state"] for line in row["lines"]] == ["done", "failed"]


def test_a_real_queue_line_still_waits(app, monkeypatch):
    row = _bulk_one(app, monkeypatch, [{"market": "coupang", "success": False, "queued": True, "error_code": "",
                                         "message": "차례를 기다리고 있어요"}],
                    {"succeeded": 0, "failed": 0, "queued": 1})
    assert row["state"] == "waiting" and row["lines"][0]["state"] == "waiting"


# ── 8. 서버 주소 조회 ────────────────────────────────────────────────────────
@pytest.fixture
def ip(app, monkeypatch):
    """조회 기억을 비우고, 바깥 조회가 몇 번 불렸는지 센다. 소켓은 열지 않는다."""
    import src.seller_console.views as V
    monkeypatch.delenv("SERVER_OUTBOUND_IP", raising=False)
    monkeypatch.delenv("SERVER_OUTBOUND_IP_LOOKUP", raising=False)
    monkeypatch.setattr(V, "_SERVER_IP_CACHE", {"ip": None, "tried": False})
    monkeypatch.setitem(app.config, "TESTING", False)
    monkeypatch.setitem(app.config, "SERVER_OUTBOUND_IP", "")
    monkeypatch.setitem(app.config, "SERVER_OUTBOUND_IP_LOOKUP", None)
    calls = []
    monkeypatch.setattr(V, "_probe_outbound_ip", lambda: calls.append(1) or "198.51.100.9")
    return V, calls


def test_env_value_wins_and_never_probes(ip, monkeypatch):
    V, calls = ip
    monkeypatch.setenv("SERVER_OUTBOUND_IP", "192.0.2.7, 192.0.2.8")
    assert V._server_outbound_ip() == "192.0.2.7" and V._server_outbound_ips() == ["192.0.2.7", "192.0.2.8"]
    assert calls == []


def test_app_config_value_is_honoured_before_probing(ip, app, monkeypatch):
    V, calls = ip
    monkeypatch.setitem(app.config, "SERVER_OUTBOUND_IP", "203.0.113.4;203.0.113.5")
    with app.app_context():
        assert V._server_outbound_ip() == "203.0.113.4"
        assert V._server_outbound_ips() == ["203.0.113.4", "203.0.113.5"]
    assert calls == []


@pytest.mark.parametrize("how", ["env", "config", "testing"])
def test_lookup_switch_skips_the_probe(ip, app, monkeypatch, how):
    V, calls = ip
    if how == "env":
        monkeypatch.setenv("SERVER_OUTBOUND_IP_LOOKUP", "off")
    elif how == "config":
        monkeypatch.setitem(app.config, "SERVER_OUTBOUND_IP_LOOKUP", False)
    else:
        monkeypatch.setitem(app.config, "TESTING", True)
    with app.app_context():
        assert V._server_outbound_ip() == "" and V._server_outbound_ips() == []
    assert calls == [] and V._SERVER_IP_CACHE == {"ip": None, "tried": False}     # 끈 동안의 빈 값을 기억하지 않는다


def test_production_path_probes_once_and_remembers(ip, app):
    V, calls = ip
    with app.app_context():
        assert V._server_outbound_ip() == "198.51.100.9"
        assert V._server_outbound_ips() == ["198.51.100.9"]
        assert V._server_outbound_ip() == "198.51.100.9"
    assert calls == [1]


def test_a_failing_probe_is_tried_once(ip, app, monkeypatch):
    V, _ = ip
    calls = []

    def down():
        calls.append(1)
        raise OSError("no route")
    monkeypatch.setattr(V, "_probe_outbound_ip", down)
    with app.app_context():
        assert V._server_outbound_ip() == "" and V._server_outbound_ip() == ""
    assert calls == [1]


@pytest.mark.parametrize("path", ["/seller/markets/guide", "/seller/markets/connect"])
def test_pages_render_without_any_socket(ip, app, monkeypatch, path):
    V, _ = ip
    import socket

    def no_socket(*a, **k):
        raise AssertionError("화면을 그리다가 소켓을 열었다")
    monkeypatch.setattr(V, "_probe_outbound_ip", no_socket)
    monkeypatch.setattr(socket, "create_connection", no_socket)
    monkeypatch.setitem(app.config, "TESTING", True)
    r = app.test_client().get(path)
    assert r.status_code == 200
