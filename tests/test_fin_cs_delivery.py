from unittest.mock import patch

import pytest

from src.cs_bot.inbox_store import CSMessage, make_message_id


@pytest.mark.parametrize("action,ok,status", [
    ("send", False, "in_progress"), ("send", True, "sent"),
    ("multi_send", False, "open"), ("resolve", False, "closed"),
])
def test_reply_requires_acknowledgement(action, ok, status):
    from src.order_webhook import app
    row = CSMessage("msg_1", "telegram", "inbound", "123", "고객")
    with patch("src.seller_console.views._check_auth", return_value=True), \
         patch("src.seller_console.views._cs_role_allowed", return_value=True), \
         patch("src.cs_bot.inbox_store.InboxStore.get", return_value=row), \
         patch("src.cs_bot.inbox_store.InboxStore.upsert") as save, \
         patch("src.cs_bot.channels.deliver", return_value=(ok, "거절")) as deliver, \
         patch("src.cs_bot.quality_logger.log_reply_quality") as log:
        client = app.test_client()
        data = dict(message_id=row.message_id, action=action, final_reply="안녕하세요")
        assert client.post("/seller/cs/inbox/respond", data=data).status_code == 302
        assert row.status == status
        assert bool(row.responded_at) == ok
        assert log.called == ok
        assert save.called == (action != "multi_send")
        if row.done:
            client.post("/seller/cs/inbox/respond", data=data)
        assert deliver.call_count == int(action == "send")


def test_market_inquiry_key_includes_account():
    first = make_message_id("coupang_qa", "one", "17")
    assert first != make_message_id("coupang_qa", "two", "17")
    row = CSMessage.from_dict({"message_id": first, "channel": "coupang_qa"})
    assert (row.raw_id, row.account) == ("17", "one")


def test_same_message_cannot_be_sent_from_two_tabs():
    from src.cs_bot.inbox_store import claim_message
    with claim_message("concurrent") as first:
        assert first
        with claim_message("concurrent") as second:
            assert not second
    with claim_message("concurrent") as next_attempt:
        assert next_attempt


def test_unread_backlog_does_not_hide_new_mail():
    from src.cs_bot.channels.email_imap import EmailImapAdapter
    with patch("imaplib.IMAP4_SSL") as imap, patch.object(EmailImapAdapter, "is_active", return_value=True):
        conn = imap.return_value
        conn.search.return_value = ("OK", [b" ".join(str(i).encode() for i in range(1, 52))])
        conn.fetch.return_value = ("OK", [])
        adapter = EmailImapAdapter()
        adapter.poll()
        assert conn.fetch.call_count == 50
        conn.fetch.assert_called_with(b"51", "(BODY.PEEK[])")
        assert "50" in adapter.last_error
