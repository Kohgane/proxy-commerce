"""마켓에 문의가 남아 있는지 실발송 없이 확인한다."""
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from src.cs_bot.channels import deliver
from src.cs_bot.channels.base import InboundMessage
from src.cs_bot.channels.naver_qa import NaverQAAdapter
from src.cs_bot.inbox_store import CSMessage, InboxStore, make_message_id
from src.cs_bot.scheduler import _review_market_inquiries


def message(channel="naver_qa", account="chezgoga", ref="17", days=1):
    return CSMessage(make_message_id(channel, account, ref), channel, "inbound", "buyer", "고객",
                     raw_id=ref, account=account, body="배송일은요?",
                     received_at=(datetime.now(timezone.utc) - timedelta(days=days)).isoformat())


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.delenv("ADAPTER_DRY_RUN", raising=False)
    monkeypatch.setattr(InboxStore, "_open_ws", lambda self: None)


@pytest.mark.parametrize("case", ["same", "missing", "answered", "changed", "timeout", "duplicate", "old", "other", "comment", "forged"])
def test_naver_rechecks_exact_store_and_question(case):
    row = message(days=20 if case == "old" else 1)
    up, other = MagicMock(), MagicMock()
    item = {"questionId": 17, "answered": case == "answered",
            "question": "다른 질문" if case == "changed" else row.body}
    items = [] if case == "missing" else [item] * (2 if case == "duplicate" else 1)
    up._api_request.side_effect = TimeoutError() if case == "timeout" else [{"contents": items}, {}]
    if case == "comment":
        item.pop("answered")
        item["commentContent"] = "기존 답변"
    if case == "forged":
        row.message_id += "x"
    if case == "other":
        row.account = "gocosmos"
    with patch("src.cs_bot.channels.naver_qa._uploaders", return_value={"chezgoga": up, "gocosmos": other}):
        sent, why = deliver(row, "내일입니다")
    assert sent == (case == "same")
    assert bool(why) != sent
    other._api_request.assert_not_called()
    methods = [call.args[0] for call in up._api_request.call_args_list]
    assert methods == (["GET", "PUT"] if sent else [] if case in {"old", "other", "forged"} else ["GET"])


@pytest.mark.parametrize("case", ["same", "missing", "answered", "changed", "timeout", "invalid", "duplicate", "second", "truncated"])
def test_coupang_only_posts_after_unanswered_lookup(case):
    row = message("coupang_qa", "gogane")
    item = {"inquiryId": 17, "content": "다른 질문" if case == "changed" else row.body,
            "answeredType": "ANSWER" if case == "answered" else "NOANSWER"}
    items = [] if case == "missing" else [item] * (2 if case == "duplicate" else 1)
    lookup, reply = MagicMock(status_code=200), MagicMock(status_code=200)
    lookup.json.return_value = {"code": "ERROR" if case == "invalid" else "SUCCESS", "data": {"content": items}}
    reply.json.return_value = {"code": "SUCCESS"}
    with (patch("src.pipeline.coupang_replicate.ready_accounts", return_value=["gogane"]),
          patch("src.pipeline.coupang_replicate._account_creds", return_value=("a", "b", "vendor")),
          patch("src.uploaders.coupang_uploader.CoupangUploader") as uploader,
          patch("src.cs_bot.channels.coupang_qa._call") as request):
        uploader.return_value.vendor_user_id = "wing"
        first = MagicMock(status_code=200)
        first.json.return_value = {"code": "SUCCESS", "data": {
            "content": [], "pagination": {"totalPages": 2}}}
        if case == "second":
            lookup.json.return_value["data"]["pagination"] = {"totalPages": 2}
            request.side_effect = [first, lookup, reply]
        elif case == "truncated":
            lookup.json.return_value["data"]["pagination"] = {"totalPages": 6}
            request.side_effect = [lookup] * 5
        else:
            request.side_effect = TimeoutError() if case == "timeout" else [lookup, reply]
        sent, why = deliver(row, "내일입니다")
    assert sent == (case in {"same", "second"})
    assert bool(why) != sent
    reads = {"second": 2, "truncated": 5}.get(case, 1)
    assert [c.args[:2] for c in request.call_args_list] == (
        [("gogane", "GET")] * reads + ([("gogane", "POST")] if sent else []))
    assert request.call_args_list[0].args[3]["answeredType"] == "NOANSWER"


def test_only_complete_account_range_marks_missing_and_reopens_with_draft(tmp_path):
    store = InboxStore(str(tmp_path / "cs.jsonl"))
    now = datetime.now(timezone.utc)
    adapter = NaverQAAdapter()
    row = message()
    row.final_reply = "작성 중"
    row.status = "in_progress"
    done = message(ref="22")
    done.status = "sent"
    others = [message(account="gocosmos"), message(ref="18", days=30),
              message(ref="19", days=-1), message("coupang_qa", "gogane"), done]
    for msg in [row, *others]:
        store.upsert(msg)
    assert _review_market_inquiries(store, adapter, [], now) == 0
    adapter._complete[row.account] = (now - timedelta(days=14)).isoformat()
    assert _review_market_inquiries(store, adapter, [], now) == 1
    assert store.get(row.message_id).status == "market_check"
    assert not store.get(row.message_id).done
    assert all(store.get(m.message_id).status == m.status for m in others)
    assert _review_market_inquiries(store, adapter, [], now) == 0
    pending = InboundMessage(row.raw_id, "", "", row.body, row.received_at, {"account": row.account})
    assert _review_market_inquiries(store, adapter, [pending], now) == 1
    assert store.get(row.message_id).status == "in_progress"
    assert store.get(row.message_id).final_reply == "작성 중"


def test_truncated_snapshot_cannot_mark_other_questions():
    adapter = NaverQAAdapter()
    up = MagicMock()
    up._api_request.return_value = {"contents": [], "totalPages": 6}
    with patch("src.cs_bot.channels.naver_qa._uploaders", return_value={"chezgoga": up}):
        adapter.poll()
    assert not adapter.complete_since("chezgoga")
    assert "일부 문의" in adapter.last_error


def test_market_confirmation_is_not_a_send_and_stale_tabs_cannot_send(tmp_path):
    from src.order_webhook import app
    store = InboxStore(str(tmp_path / "cs.jsonl"))
    row = message()
    row.status = "market_check"
    row.final_reply = "임시 저장"
    store.upsert(row)
    with (patch("src.seller_console.views._check_auth", return_value=True),
          patch("src.seller_console.views._cs_role_allowed", return_value=True),
          patch("src.cs_bot.inbox_store.InboxStore", return_value=store),
          patch("src.cs_bot.channels.deliver") as send):
        client = app.test_client()
        for action in ("send", "hold", "elsewhere", "send"):
            response = client.post("/seller/cs/inbox/respond",
                                   data={"message_id": row.message_id, "action": action, "final_reply": "초안"})
            assert response.status_code == 302
            if action == "hold":
                assert store.get(row.message_id).status == "market_check"
        send.assert_not_called()
    saved = store.get(row.message_id)
    assert saved.status == "elsewhere" and saved.done and not saved.responded_at
    assert store.stats_24h()["responded"] == store.stats_24h()["unanswered"] == 0

@pytest.mark.parametrize("case", ["missing", "sent", "timeout", "truncated"])
def test_save_failure_keeps_claim_only_after_possible_write(case):
    from src.cs_bot.inbox_store import claim_message
    from src.order_webhook import app
    from src.seller_console.views import _respond_claimed

    row = message()
    store = MagicMock()
    store.get.return_value = row
    store.upsert.side_effect = OSError("storage offline")
    state = {}

    def update(key, change):
        state[key] = change(state.get(key, {}))
        return state[key]

    up = MagicMock()
    item = {"questionId": 17, "question": row.body}
    page = {"totalPages": 2, "contents": []}
    up._api_request.side_effect = [
        page, {"totalPages": 2, "contents": [] if case == "missing" else [item]},
        TimeoutError() if case == "timeout" else {}]
    if case == "truncated":
        up._api_request.side_effect = [{"totalPages": 6, "contents": [item]}] + [dict(page, totalPages=6)] * 4
    attempted = case in {"sent", "timeout"}
    with (app.test_request_context("/", method="POST", data={"final_reply": "내일입니다"}),
          patch("src.db.image_translate_queue_pg.state_update", update),
          patch("src.cs_bot.channels.naver_qa._uploaders", return_value={row.account: up})):
        with pytest.raises(OSError, match="storage offline"):
            with claim_message(row.message_id, sending=False) as claim:
                _respond_claimed(store, row.message_id, "send", claim)
        with claim_message(row.message_id, sending=False) as next_claim:
            assert bool(next_claim) == (not attempted)
    assert [c.args[0] for c in up._api_request.call_args_list] == (
        ["GET"] * (5 if case == "truncated" else 2) + (["PUT"] if attempted else []))


@pytest.mark.parametrize("found", [True, False])
def test_recheck_never_sends_and_keeps_draft(found):
    from src.order_webhook import app
    from src.seller_console.views import _respond_claimed

    row = message()
    row.status = "market_check"
    store = MagicMock()
    store.get.return_value = row
    up = MagicMock()
    up._api_request.return_value = {"contents": [{"questionId": 17, "question": row.body}] if found else []}
    with (app.test_request_context("/", method="POST", data={"final_reply": "초안"}),
          patch("src.cs_bot.channels.naver_qa._uploaders", return_value={row.account: up})):
        _respond_claimed(store, row.message_id, "recheck", MagicMock())
    assert [c.args[0] for c in up._api_request.call_args_list] == ["GET"]
    assert row.status == ("in_progress" if found else "market_check")
    assert row.final_reply == "초안" and not row.responded_at
    store.upsert.assert_called_once_with(row)
