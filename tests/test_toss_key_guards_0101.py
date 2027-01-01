"""Toss configuration must be validated before simulated approvals and refunds."""

from unittest.mock import patch

import pytest

from src.payments import toss


@pytest.mark.parametrize("dry_run", ["0", "1"])
@pytest.mark.parametrize(
    "client,secret",
    [
        ("live_ck__ _", "live_sk_ok"),
        ("live_gck_ok", "live_gsk__\t_"),
        ("test_ck_ok", "test_sk_a b"),
        ("live_ck_ok ", "live_sk_ok"),
        ("live_ck_ok", "test_sk_ok"),
        ("live_sk_bad", "live_ck_bad"),
        ("live_ck_ok", ""),
        ("", "live_sk_ok"),
        (" ", " "),
    ],
)
def test_invalid_configuration_blocks_confirm_and_cancel(monkeypatch, dry_run, client, secret):
    monkeypatch.setenv("ADAPTER_DRY_RUN", dry_run)
    monkeypatch.setenv("TOSS_CLIENT_KEY", client)
    monkeypatch.setenv("TOSS_SECRET_KEY", secret)
    assert toss.validate_toss_keys() == (False, False)
    with patch("requests.post") as post:
        for result in (toss.confirm_payment("pk", "order", 100), toss.cancel_payment("pk")):
            assert result["ok"] is False
            assert result["error"] == "invalid_toss_keys"
            assert result["status"] == "FAILED"
            assert result["sandbox"] is True
        post.assert_not_called()


@pytest.mark.parametrize("configured", [False, True])
def test_dry_run_simulates_missing_or_valid_keys(monkeypatch, configured):
    monkeypatch.setenv("ADAPTER_DRY_RUN", "1")
    if configured:
        monkeypatch.setenv("TOSS_CLIENT_KEY", "live_ck_ok")
        monkeypatch.setenv("TOSS_SECRET_KEY", "live_sk_ok")
    else:
        monkeypatch.delenv("TOSS_CLIENT_KEY", raising=False)
        monkeypatch.delenv("TOSS_SECRET_KEY", raising=False)
    with patch("requests.post") as post:
        confirm = toss.confirm_payment("pk", "order", 100)
        cancel = toss.cancel_payment("pk")
        post.assert_not_called()
    assert confirm["ok"] and confirm["sandbox"] and confirm["reason"] == "dry_run"
    assert cancel["ok"] and cancel["sandbox"] and cancel["status"] == "CANCELED"
