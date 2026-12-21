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


@pytest.mark.parametrize("left,right,reason", [
    ([], [OUT], "missing_mapping"), ([LINK], [], "missing_outbound"),
    ([LINK, LINK], [OUT], "duplicate_reference"),
    ([LINK, dict(LINK, malltail_id=REF+"2")], [OUT], "duplicate_order"),
    ([LINK], [OUT, dict(OUT, malltail_id=REF+"2")], "duplicate_tracking"),
    ([LINK], [dict(OUT, sku="other")], "sku_mismatch"),
    ([LINK], [dict(OUT, stage="USdelcomp")], "handoff_unconfirmed"),
    ([LINK], [dict(OUT, quantity="2")], "invalid_or_unsupported"),
    ([LINK], [OUT], "history_unavailable"),
])
def test_audit_no_history(tmp_path, left, right, reason, capsys):
    assert sender.audit(tmp_path, left, right) == "review_no_send"
    assert reason in capsys.readouterr().out
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("collision", ["order", "package", "number"])
def test_audit_matches_dispatch_claims(tmp_path, monkeypatch, capsys, collision):
    post = Mock(side_effect=TimeoutError())
    monkeypatch.setattr(sender, "post", post)
    old = sender.match([LINK], [OUT], REF)
    assert sender.dispatch(tmp_path, REF, old) == "unknown_do_not_resend"
    db = tmp_path / "sent.sqlite3"
    before = db.read_bytes()
    ref = REF if collision == "package" else REF+"3"
    order = dict(LINK, malltail_id=ref, order_id="42" if collision == "order" else "77")
    parcel = dict(OUT, malltail_id=ref, tracking_number=OUT["tracking_number"] if collision == "number" else "000012345678")
    assert sender.audit(tmp_path, [order], [parcel]) == "review_no_send"
    assert "blocked_previous_attempt" in capsys.readouterr().out
    assert sender.audit(tmp_path, [dict(LINK, order_id="99", malltail_id=REF+"4")],
                        [dict(OUT, tracking_number="000000000011", malltail_id=REF+"4")]) == "matched_no_send"
    assert "total=1 matched=1 review=0" in capsys.readouterr().out
    assert db.read_bytes() == before
    post.assert_called_once()


def test_audit_cli_masks_values_and_accepts_header_only(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(sender, "post", lambda *a, **kw: pytest.fail("network"))
    monkeypatch.setattr(sender, "dispatch", lambda *a: pytest.fail("dispatch"))
    left, right = tmp_path / "a.csv", tmp_path / "b.csv"
    left.write_text(",".join(sender.MAP) + "\n", encoding="utf-8-sig")
    right.write_text(",".join(sender.OUT) + "\n" + ",".join(OUT.values()), encoding="utf8")
    monkeypatch.setattr(sender.sys, "argv", ["sender", "audit", "--mapping", str(left), "--outbound", str(right)])
    assert sender.main() == "review_no_send"
    assert capsys.readouterr().out.splitlines() == [
        "mapping=- outbound=1 missing_mapping", "total=1 matched=0 review=1"]
    assert not (tmp_path / "GogaBridge").exists()


def test_audit_damaged_ledger(tmp_path, capsys):
    db = tmp_path / "sent.sqlite3"
    db.write_bytes(b"broken")
    assert sender.audit(tmp_path, [LINK], [OUT]) == "review_no_send"
    assert "history_unavailable" in capsys.readouterr().out
    assert db.read_bytes() == b"broken"


def test_audit_mixed_batch(tmp_path, capsys):
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(tmp_path / "sent.sqlite3")) as db:
        db.execute("CREATE TABLE claims (key TEXT PRIMARY KEY)")
    orders = [dict(LINK, malltail_id=f"G{i:011}", order_id=str(i)) for i in range(1, 201)]
    parcels = [dict(OUT, malltail_id=row["malltail_id"], tracking_number=f"{i:012}")
               for i, row in enumerate(orders, 1)]
    parcels.reverse()
    parcels[0]["stage"] = "warehouse"
    parcels[1]["sku"] = "other"
    assert sender.audit(tmp_path, orders, parcels) == "review_no_send"
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "mapping=1 outbound=200 matched_no_send"
    assert lines[-3:] == ["mapping=199 outbound=2 sku_mismatch",
                          "mapping=200 outbound=1 handoff_unconfirmed",
                          "total=200 matched=198 review=2"]
