from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from src.cs_bot import scheduler
from src.cs_bot.channels.base import InboundMessage
from src.cs_bot.inbox_store import CSMessage, InboxStore, InboxStorageError


@pytest.fixture(autouse=True)
def offline(tmp_path, monkeypatch):
    monkeypatch.delenv("GOOGLE_SHEET_ID", raising=False)
    monkeypatch.setenv("CS_INBOX_FALLBACK_PATH", str(tmp_path / "messages.jsonl"))
    monkeypatch.delenv("CS_TELEGRAM_WEBHOOK_SECRET", raising=False)
    monkeypatch.setenv("CS_SCHEDULER_ENABLED", "1")
    monkeypatch.setenv("CS_POLL_INTERVAL_MINUTES", "5")


def test_market_tick_only_collects_once_and_never_sends():
    item = InboundMessage("77", "buyer", "고객", "배송일", datetime.now(timezone.utc).isoformat(),
                          {"account": "shop"})
    state = {}
    with (patch("src.services.workers.lease", return_value=True),
          patch("src.services.workers.release") as release,
          patch("src.db.image_translate_queue_pg.state_get", return_value=state),
          patch("src.db.image_translate_queue_pg.state_set", side_effect=lambda key, data: state.update(data)),
          patch("src.cs_bot.channels.email_imap.EmailImapAdapter") as email,
          patch("src.cs_bot.channels.coupang_qa.CoupangQAAdapter.is_active", return_value=False),
          patch("src.cs_bot.channels.NaverQAAdapter.is_active", return_value=True),
          patch("src.cs_bot.channels.NaverQAAdapter.poll", return_value=[item, item]) as poll,
          patch("src.cs_bot.channels.deliver") as send,
          patch("src.notifications.telegram.send_telegram") as notify,
          patch("src.cs_bot.replier.suggest_reply_details") as ai):
        first = scheduler.market_poll_tick()
        assert first["ok"] and first["total_new"] == 1
        assert scheduler.market_poll_tick() == {"skipped": "interval"}
        state["started"] = 0
        assert scheduler.market_poll_tick()["total_new"] == 0
        assert poll.call_count == 2
        assert release.call_count == 3
        for mock in (email, send, notify, ai):
            mock.assert_not_called()
    assert InboxStore().get("naver_qa:shop:77").status == "open"


def test_market_tick_disabled_busy_or_store_failure(monkeypatch):
    with (patch("src.services.workers.lease", return_value=False) as lease,
          patch("src.services.workers.release") as release,
          patch("src.db.image_translate_queue_pg.state_get", side_effect=OSError),
          patch.object(scheduler, "poll_all_channels") as poll):
        monkeypatch.delenv("CS_SCHEDULER_ENABLED")
        assert scheduler.market_poll_tick()["skipped"] == "disabled"
        lease.assert_not_called()
        monkeypatch.setenv("CS_SCHEDULER_ENABLED", "1")
        assert scheduler.market_poll_tick()["skipped"] == "busy"
        release.assert_not_called()
        lease.return_value = True
        with pytest.raises(OSError):
            scheduler.market_poll_tick()
        release.assert_called_once()
        poll.assert_not_called()


def test_sheet_failure_never_switches_to_local_copy(tmp_path):
    store = InboxStore()
    row = CSMessage("test", "telegram", "inbound", "0007", "name", body="=1+2")
    ws = MagicMock()
    ws.get_all_records.return_value = [row.to_dict()]
    with patch.object(store, "_open_ws", return_value=ws):
        store.upsert(row)
        ws.update.assert_called_once_with(range_name="A2:Q2", values=[store._message_to_row(row)], raw=True)
        ws.update_cell.assert_not_called()
        ws.update.side_effect = OSError()
        with pytest.raises(InboxStorageError):
            store.upsert(row)
        ws.get_all_records.side_effect = TimeoutError()
        with pytest.raises(InboxStorageError):
            store.get("test")
    assert not (tmp_path / "messages.jsonl").exists()


def test_telegram_retry_and_same_number_other_chat():
    from src.order_webhook import app
    with (app.test_client() as client,
          patch("src.cs_bot.inbound_telegram.suggest_reply_details", return_value=("reply", 1, None)),
          patch("src.cs_bot.inbound_telegram.should_auto_send", return_value=(True, "")),
          patch("src.cs_bot.inbound_telegram.send_telegram"),
          patch("src.cs_bot.inbound_telegram._send_customer_reply", return_value=True) as send):
        for chat in (111, 111, 222):
            result = client.post("/webhooks/telegram/cs", json={
                "message": {"message_id": 17, "chat": {"id": chat}, "text": "배송일"}})
            assert result.status_code == 200
        assert [c.kwargs["chat_id"] for c in send.call_args_list] == ["111", "222"]
        assert all(row.status == "auto_handled" for row in InboxStore().list_messages())


@pytest.mark.parametrize("page", ["inbox", "quality", "sla", "stats", "mobile"])
def test_outage_is_not_an_empty_inbox(page):
    from src.order_webhook import app

    with (app.test_client() as client,
          patch("src.seller_console.views._check_auth", return_value=True),
          patch("src.seller_console.views._cs_role_allowed", return_value=True),
          patch.object(InboxStore, "list_messages", side_effect=InboxStorageError)):
        res = client.get(f"/seller/cs/{page}?msg=abc")
        assert res.status_code == 503
        body = res.get_data(as_text=True)
        assert "다시 불러오기" in body and "24시간 신규" not in body
        assert f'href="/seller/cs/{page}?msg=abc"' in body
        assert 'action="/seller/cs/inbox/respond"' not in body


def test_unreadable_local_record_cannot_be_overwritten(tmp_path):
    path = tmp_path / "messages.jsonl"
    path.write_text("{broken", encoding="utf8")
    with pytest.raises(InboxStorageError):
        InboxStore().upsert(CSMessage("x", "telegram", "inbound", "7", "name"))
    assert path.read_text(encoding="utf8") == "{broken"


def test_sheet_write_failure_after_reply_blocks_second_click():
    from src.order_webhook import app
    state = {}

    def update(key, change):
        state[key] = change(state.get(key, {}))
        return state[key]

    ws = MagicMock()
    row = CSMessage("tg_111_1", "telegram", "inbound", "111", "고객")
    ws.get_all_records.return_value = [row.to_dict()]
    ws.update.side_effect = TimeoutError()
    with (app.test_client() as client,
          patch("src.seller_console.views._check_auth", return_value=True),
          patch("src.seller_console.views._cs_role_allowed", return_value=True),
          patch.object(InboxStore, "_open_ws", return_value=ws),
          patch("src.db.image_translate_queue_pg.state_update", update),
          patch("src.cs_bot.channels.deliver", return_value=(True, "")) as deliver):
        for _ in range(2):
            response = client.post("/seller/cs/inbox/respond", data={
                "action": "send", "message_id": row.message_id, "final_reply": "답변"})
            assert response.status_code == 302
        deliver.assert_called_once()
        ws.update.assert_called_once()


@pytest.mark.parametrize("media, expected", [
    ({"photo": [{"file_id": "photo"}], "caption": "파손 확인"}, "[사진] 파손 확인"),
    ({"sticker": {"file_id": "sticker"}}, "[스티커]"),
])
def test_telegram_attachments_stay_open_for_manual_review(media, expected):
    from src.order_webhook import app

    with (app.test_client() as client,
          patch("src.cs_bot.inbound_telegram.send_telegram") as notify,
          patch("src.cs_bot.inbound_telegram.should_auto_send") as auto,
          patch("src.cs_bot.inbound_telegram._send_customer_reply") as send):
        for _ in range(2):
            res = client.post("/webhooks/telegram/cs", json={
                "message": {"message_id": 5, "chat": {"id": 123}, **media}})
            assert res.status_code == 200
        notify.assert_called_once()
        auto.assert_not_called()
        send.assert_not_called()
    row = InboxStore().get("tg_123_5")
    assert row.body == expected and row.status == "open"


@pytest.mark.parametrize("left,right,ok", [
    ("ok", "ok", True), ("ok", "skipped", True), ("skipped", "skipped", False),
    ("error", "ok", False), ("error", "skipped", False),
])
def test_tick_stores_only_public_channel_states(left, right, ok):
    data = {"ok": {"new": 0}, "error": {"error": "sensitive"}, "skipped": {"skipped": True}}
    result = {"by_channel": {"coupang_qa": data[left], "naver_qa": data[right]}, "total_new": 0}
    with (patch("src.services.workers.lease", return_value=True),
          patch("src.services.workers.release"),
          patch("src.db.image_translate_queue_pg.state_get", return_value={}) as read,
          patch("src.db.image_translate_queue_pg.state_set") as write,
          patch.object(scheduler, "poll_all_channels", return_value=result)):
        assert scheduler.market_poll_tick()["ok"] is ok
        record = write.call_args.args[1]
        assert record["channels"] == {"coupang_qa": left, "naver_qa": right}
        assert "sensitive" not in str(record)
        read.return_value = record
        display = scheduler.market_poll_status()
        assert "KST" in display["label"] and "sensitive" not in str(display)
        assert [d["state"] for d in display["details"]] == [left, right]


def test_poll_status_no_false_success(monkeypatch):
    import time
    now = time.time()
    with patch("src.db.image_translate_queue_pg.state_get") as read:
        monkeypatch.delenv("CS_SCHEDULER_ENABLED")
        assert "꺼짐" in scheduler.market_poll_status()["label"]
        read.assert_not_called()
        monkeypatch.setenv("CS_SCHEDULER_ENABLED", "1")
        for value, label in [({}, "첫 수집"), ({"started": now}, "결과 대기"),
                             ({"started": now-1000}, "완료 기록 없음"),
                             ({"started": now+1000}, "확인 불가")]:
            read.return_value = value
            assert label in scheduler.market_poll_status()["label"]
        read.return_value = {"started": now-60, "finished": now, "ok": True}
        assert all("미확인" in d["label"] for d in scheduler.market_poll_status()["details"])
        read.side_effect = OSError()
        assert "확인 불가" in scheduler.market_poll_status()["label"]
