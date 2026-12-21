from unittest.mock import Mock

import pytest
from scripts import forwarder_sender as sender


REF = "D26121200001"
LINK = dict(malltail_id=REF, marketplace="shopify", order_id="42", sku="A", quantity="1")
OUT = dict(malltail_id=REF, sku="A", quantity="1", carrier="cj", tracking_number="001234567890",
           stage="domestic_in_transit")


@pytest.mark.parametrize("change", [dict(stage="warehouse"), dict(stage="USdelcomp"), dict(sku="B"),
                                     dict(quantity="2"), dict(tracking_number="FAKE"), dict(carrier="unknown")])
def test_wrong_leg_or_item(change):
    with pytest.raises(ValueError):
        sender.match([LINK], [dict(OUT, **change)], REF)


def test_unique_mapping_only():
    for mapping, events in [([LINK, LINK], [OUT]), ([LINK], [OUT, OUT]),
                            ([dict(LINK, marketplace="coupang")], [OUT]), ([], [OUT])]:
        with pytest.raises(ValueError):
            sender.match(mapping, events, REF)


@pytest.mark.parametrize("reply,expected", [
    (TimeoutError(), "unknown_do_not_resend"),
    ((200, {"ok": True}), "unknown_do_not_resend"),
    ((409, {"tracking_not_sent": True}), "not_sent_review"),
    ((200, dict(ok=True, shopify_updated=True, tracking_unknown=False, tracking_not_sent=False,
                status_saved=True, local_ok=True, notification_sent=True)), "approved"),
])
def test_no_replay(tmp_path, monkeypatch, reply, expected):
    post = Mock(side_effect=[reply])
    monkeypatch.setattr(sender, "post", post)
    payload = sender.match([LINK], [OUT], REF)
    assert payload["tracking_number"] == "001234567890"
    assert sender.dispatch(tmp_path, REF, payload) == expected
    assert sender.dispatch(tmp_path, REF, payload) == "blocked_previous_attempt"
    assert sender.dispatch(tmp_path, REF+"2", dict(payload, order_id="43")) == "blocked_previous_attempt"
    post.assert_called_once_with(payload)



def test_probe_and_send_use_pinned_routes(monkeypatch):
    monkeypatch.setenv("SystemRoot", "Windows")
    monkeypatch.setattr(sender.subprocess, "check_output", Mock(return_value=b"test"))
    https = Mock()
    monkeypatch.setattr(sender.http.client, "HTTPSConnection", https)
    conn = https.return_value
    conn.getresponse.return_value.status = 307
    conn.getresponse.return_value.read.return_value = b""
    assert sender.post({}, single=False) == (307, {})
    assert sender.post(sender.match([LINK], [OUT], REF)) == (307, {})
    assert https.call_count == conn.request.call_count == 2
    assert all(c.args == ("kohganeproxxxxy-singapore.onrender.com",) for c in https.call_args_list)
    probe, send = conn.request.call_args_list
    assert probe.args[:3] == ("POST", "/webhook/forwarder/tracking", b"{}")
    assert send.args[:2] == ("POST", "/webhook/forwarder/tracking/single")
    assert send.args[3]["Authorization"] == "Bearer test"
    assert b"malltail_id" not in send.args[2]
