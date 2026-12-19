"""tests/test_pricing_cron.py — 재가격 cron 라우트 테스트 (Phase 136)."""
from __future__ import annotations

import os
import sys
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


def _make_app():
    from src.utils import bg_job
    bg_job.reset()
    from flask import Flask
    from src.pricing.cron import cron_bp
    app = Flask(__name__)
    app.secret_key = "test-secret"
    app.register_blueprint(cron_bp)
    return app


class TestRepriceCronRoute:
    def test_reprice_dry_run(self, monkeypatch):
        monkeypatch.setenv("CRON_SECRET", "test")
        app = _make_app()

        mock_results = {
            "evaluated": 5,
            "changed": 2,
            "skipped": 0,
            "errors": [],
            "details": [
                {"sku": "A", "old": 100000, "new": 105000, "delta_pct": 5.0, "rules": ["test"]},
            ],
            "dry_run": True,
            "run_at": "2026-05-06T00:00:00+00:00",
        }

        with patch("src.pricing.engine.PricingEngine.evaluate", return_value=mock_results), \
             patch("src.pricing.cron._send_summary_notification"):
            client = app.test_client()
            resp = client.post("/cron/reprice?dry_run=1", headers={"X-Cron-Secret": "test"})
            # Z8: 엔진은 요청 밖 — 즉시 202, 결과는 작업 상태(/cron/jobs)에
            assert resp.status_code == 202 and resp.get_json()["started"] is True
            from src.utils import bg_job
            st = bg_job.join("reprice")

        assert st["state"] == "done"
        data = st["result"]
        assert data["ok"] is True
        assert data["results"]["evaluated"] == 5
        jobs = client.get("/cron/jobs", headers={"X-Cron-Secret": "test"}).get_json()["jobs"]
        assert jobs["reprice"]["result"]["results"]["evaluated"] == 5 and jobs["reprice"]["elapsed_ms"] is not None

    def test_reprice_unauthorized(self, monkeypatch):
        monkeypatch.setenv("CRON_SECRET", "supersecret")
        app = _make_app()

        client = app.test_client()
        resp = client.post("/cron/reprice")
        assert resp.status_code == 401

    def test_reprice_with_correct_secret(self, monkeypatch):
        monkeypatch.setenv("CRON_SECRET", "supersecret")
        app = _make_app()

        mock_results = {"evaluated": 0, "changed": 0, "skipped": 0,
                        "errors": [], "details": [], "dry_run": True, "run_at": ""}

        with patch("src.pricing.engine.PricingEngine.evaluate", return_value=mock_results), \
             patch("src.pricing.cron._send_summary_notification"):
            client = app.test_client()
            resp = client.post("/cron/reprice", headers={"X-Cron-Secret": "supersecret"})
            from src.utils import bg_job
            bg_job.join("reprice")

        assert resp.status_code == 202

    def test_reprice_engine_error_is_recorded_as_failed(self, monkeypatch):
        monkeypatch.setenv("CRON_SECRET", "test")
        """Z8: 응답은 이미 202로 나갔다 — 엔진 오류는 작업 상태에 failed + 사유로 남는다."""
        app = _make_app()

        with patch("src.pricing.engine.PricingEngine.evaluate", side_effect=RuntimeError("DB error")):
            client = app.test_client()
            resp = client.post("/cron/reprice", headers={"X-Cron-Secret": "test"})
            from src.utils import bg_job
            st = bg_job.join("reprice")

        assert resp.status_code == 202
        assert st["state"] == "failed" and st["result"]["ok"] is False and "DB error" in st["result"]["error"]


def _partial_result():
    return {"evaluated": 2, "changed": 0, "proposed": 1, "skipped": 0, "dry_run": True,
            "details": [{"sku": "A", "rules": ["<rule>"], "delta_pct": 2}],
            "errors": ["B 계산 실패"]}


def test_reprice_partial_failure_retains_results_and_reports_preview(monkeypatch):
    from src.utils import bg_job
    monkeypatch.setenv("CRON_SECRET", "test")
    client = _make_app().test_client()
    with patch("src.pricing.engine.PricingEngine.evaluate", return_value=_partial_result()), \
         patch("src.notifications.telegram.send_telegram") as telegram, \
         patch("src.notifications.email_resend.send_email") as email:
        assert client.post("/cron/reprice", headers={"X-Cron-Secret": "test"}).status_code == 202
        job = bg_job.join("reprice")
    assert job["state"] == "failed"
    assert job["result"]["ok"] is False and "B 계산 실패" in job["result"]["error"]
    assert job["result"]["results"]["proposed"] == 1
    for message in (telegram.call_args.args[0], email.call_args.kwargs["subject"]):
        assert "미리보기 오류" in message and "마켓 반영 없음" in message and "완료" not in message
    assert "&lt;rule&gt;" in email.call_args.kwargs["html"]


@pytest.mark.parametrize("path", ["simulate", "run-now", "fx-impact/reprice"])
def test_partial_preview_never_claims_success(monkeypatch, path):
    from src.order_webhook import app
    from src.seller_console import views
    monkeypatch.setattr(views, "_check_auth", lambda: True)
    analyzer = MagicMock()
    analyzer.impacted_products.return_value = [{"sku": "A"}, {"sku": "B"}]
    monkeypatch.setattr(views, "_get_fx_impact_analyzer", lambda: analyzer)
    with patch("src.pricing.engine.PricingEngine.evaluate", return_value=_partial_result()) as evaluate:
        response = app.test_client().post("/seller/pricing/" + path, json={"dry_run": True})
    assert evaluate.call_args.kwargs["dry_run"] is True
    data = response.get_json()
    assert data["ok"] is False and "B 계산 실패" in data["error"]
    assert data["results"]["details"][0]["sku"] == "A"
    if path == "fx-impact/reprice":
        assert evaluate.call_args.kwargs["product_filter"] == {"A", "B"}
        assert len(data["impacted"]) == 2


@pytest.mark.parametrize("secret", [None, "", "  "])
def test_reprice_requires_configured_secret(monkeypatch, secret):
    if secret is None:
        monkeypatch.delenv("CRON_SECRET", raising=False)
    else:
        monkeypatch.setenv("CRON_SECRET", secret)
    with patch("src.utils.bg_job.start") as start:
        client = _make_app().test_client()
        assert client.post("/cron/reprice").status_code == 401
        assert client.post("/cron/reprice", headers={"X-Cron-Secret": "test"}).status_code == 401
        start.assert_not_called()
