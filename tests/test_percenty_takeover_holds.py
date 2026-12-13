import json

import pytest

from src.services.percenty_takeover import Hold, fingerprint, plan_one
from src.services.percenty_takeover_coupang import CoupangTakeover
from src.services.percenty_takeover_holds import MAX_AGE, require_allowed, snapshot, validate
from src.services.percenty_takeover_journal import Journal, apply, reconcile, rollback
from tests.test_percenty_takeover import NOW, inputs
from tests.test_percenty_takeover_coupang import Transport


@pytest.fixture
def flow(tmp_path):
    path = tmp_path / "holds.json"
    def save(rows, at=NOW):
        data = snapshot(json.dumps(rows), observed_at=at)
        path.write_text(json.dumps(data), encoding="utf-8")
        return data
    save({})
    up = Transport()
    driver = CoupangTakeover(up, clock=lambda: NOW, price_holds=path)
    row, mapping, quote, costs = inputs("coupang")
    row["seller_product_id"] = "456"
    row = driver.detail(row, now=NOW)
    plan = plan_one(row, mapping, quote, costs, now=NOW)
    up.calls.clear()
    return path, save, up, driver, plan, Journal(str(tmp_path / "journal.jsonl"))


def test_account_and_parent_id_hold_not_vendor_item_id(flow):
    path, save, up, driver, plan, journal = flow
    save({"456": {"acc": "gogane", "until": "2000-01-01"}})
    with pytest.raises(Hold, match="operator_fixed_price_hold"):
        apply(plan, driver, journal, now=NOW, execute=True)
    assert up.calls == []
    assert not (path.parent / "journal.jsonl").exists()
    # Historical 'until' is not permission to clear an operator's hold.
    save({"456": {"acc": "woojoo"}, "123": {"acc": "gogane"}})
    assert apply(plan, driver, journal, now=NOW, execute=True)["state"] == "verified"


@pytest.mark.parametrize("mode", ["missing", "unreadable", "corrupt", "stale", "future", "tampered"])
def test_bad_evidence_never_reads_or_sends(flow, monkeypatch, mode):
    path, save, up, driver, plan, journal = flow
    monkeypatch.delenv("PERCENTY_PRICE_HOLD_PATH", raising=False)
    monkeypatch.delenv("PERCENTY_PRICE_HOLD_B64", raising=False)
    if mode == "missing": driver.price_holds = None
    elif mode == "unreadable": path.unlink()
    elif mode == "corrupt": path.write_text("{")
    elif mode == "stale": save({}, NOW - MAX_AGE - 1)
    elif mode == "future": save({}, NOW + 1)
    else:
        data = save({"456": {"acc": "gogane"}})
        data["accounts"]["gogane"] = []
        path.write_text(json.dumps(data))
    with pytest.raises(Hold, match="operator_holds"):
        apply(plan, driver, journal, now=NOW, execute=True)
    assert up.calls == []


def test_hold_added_during_market_read_blocks_direct_send(flow):
    path, save, up, driver, plan, journal = flow
    before, after = driver.prepare(plan)
    original = up._api_request
    def concurrent_hold(method, url, *args, **kwargs):
        result = original(method, url, *args, **kwargs)
        if url.endswith("/inventories"):
            save({"456": {"acc": "gogane"}})
        return result
    up._api_request = concurrent_hold
    with pytest.raises(Hold, match="operator_fixed_price_hold"):
        driver.change(plan["listing"], before, after)
    assert not any(m == "PUT" for m, _, _ in up.calls)


def test_new_hold_blocks_rollback_and_reconcile_still_reads(flow):
    path, save, up, driver, plan, journal = flow
    apply(plan, driver, journal, now=NOW, execute=True)
    save({"456": {"acc": "gogane"}})
    writes = sum(m == "PUT" for m, _, _ in up.calls)
    with pytest.raises(Hold, match="rollback_outcome_unknown"):
        rollback(plan["plan_id"], driver, journal, now=NOW, execute=True)
    assert sum(m == "PUT" for m, _, _ in up.calls) == writes
    assert reconcile(plan["plan_id"], driver, journal, now=NOW)["state"] == "rollback_not_applied"


def test_snapshot_expiration_boundary_and_env_path(flow, monkeypatch):
    path, save, _, _, plan, _ = flow
    data = save({}, NOW - MAX_AGE)
    monkeypatch.setenv("PERCENTY_PRICE_HOLD_PATH", str(path))
    assert require_allowed(plan["listing"], now=NOW)["source_blob_sha"] == data["source_blob_sha"]
    with pytest.raises(Hold, match="stale"):
        require_allowed(plan["listing"], now=NOW + 1)


@pytest.mark.parametrize("source", ["[]", '{"456": {"acc": "unknown"}}', '{"bad": {"acc": "gogane"}}', '{"456": null}',
                                    '{"456": {"acc": "gogane"}, "456": {"acc": "woojoo"}}',
                                    '{"456": {"acc": "gogane", "acc": "woojoo"}}'])
def test_incomplete_export_cannot_silently_drop_holds(source):
    with pytest.raises(Hold, match="export_invalid"):
        snapshot(source, observed_at=NOW)


@pytest.mark.parametrize("change", ["account", "duplicate", "id", "version", "source"])
def test_schema_rejected_even_with_recomputed_checksum(change):
    data = snapshot("{}", observed_at=NOW)
    if change == "account": del data["accounts"]["woojoo"]
    elif change == "duplicate": data["accounts"]["gogane"] = ["456", "456"]
    elif change == "id": data["accounts"]["gogane"] = [True]
    elif change == "version": data["version"] = True
    else: data["source"] = "unverified"
    data.pop("digest")
    data["digest"] = fingerprint(data)
    with pytest.raises(Hold, match="snapshot_invalid"):
        validate(data, now=NOW)


def test_preview_requires_policy_but_inventory_does_not(flow):
    path, save, up, driver, plan, journal = flow
    path.unlink()
    assert driver.read(plan["listing"])[1]["list_price"] == 10000
    with pytest.raises(Hold, match="unreadable"):
        apply(plan, driver, journal, now=NOW)
    assert not any(m == "PUT" for m, _, _ in up.calls)


def test_snapshot_cli_preserves_blob_identity_and_refuses_overwrite(tmp_path, monkeypatch, capsys):
    import hashlib
    from scripts import percenty_takeover as cli
    monkeypatch.setattr(cli.time, "time", lambda: NOW)
    source, output = tmp_path / "source.json", tmp_path / "snapshot.json"
    raw = b'{"456":{"acc":"gogane","price":500000}}\n'
    source.write_bytes(raw)
    args = ["price-hold-snapshot", "--source", str(source), "--observed-at", str(NOW), "--output", str(output)]
    assert cli.main(args) == 0
    data = validate(json.loads(output.read_text()), now=NOW)
    assert data["source_blob_sha"] == hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
    assert data["accounts"] == {"gogane": ["456"], "woojoo": []}
    assert "500000" not in output.read_text()
    assert json.loads(capsys.readouterr().out)["counts"]["gogane"] == 1
    with pytest.raises(FileExistsError):
        cli.main(args)


def test_render_environment_snapshot_and_explicit_file_precedence(flow, monkeypatch):
    import base64, gzip
    path, save, _, _, plan, _ = flow
    data = save({"456": {"acc": "gogane"}})
    monkeypatch.delenv("PERCENTY_PRICE_HOLD_PATH", raising=False)
    monkeypatch.setenv("PERCENTY_PRICE_HOLD_B64", base64.b64encode(gzip.compress(json.dumps(data).encode())).decode())
    with pytest.raises(Hold, match="operator_fixed_price_hold"):
        require_allowed(plan["listing"], now=NOW)
    save({})
    assert require_allowed(plan["listing"], now=NOW, path=path)
    path.unlink()
    with pytest.raises(Hold, match="unreadable"):
        require_allowed(plan["listing"], now=NOW, path=path)


@pytest.mark.parametrize("mode", ["invalid_base64", "invalid_gzip", "truncated_gzip", "oversized"])
def test_invalid_environment_snapshot_never_allows_send(flow, monkeypatch, mode):
    import base64, gzip
    from src.services.percenty_takeover_holds import MAX_SNAPSHOT_BYTES
    _, _, _, _, plan, _ = flow
    monkeypatch.delenv("PERCENTY_PRICE_HOLD_PATH", raising=False)
    raw = gzip.compress(b"{}")
    if mode == "invalid_gzip": raw = b"bad"
    elif mode == "truncated_gzip": raw = raw[:8]
    elif mode == "oversized": raw = gzip.compress(b" " * (MAX_SNAPSHOT_BYTES + 1))
    value = "!invalid" if mode == "invalid_base64" else base64.b64encode(raw).decode()
    monkeypatch.setenv("PERCENTY_PRICE_HOLD_B64", value)
    with pytest.raises(Hold, match="unreadable"):
        require_allowed(plan["listing"], now=NOW)
