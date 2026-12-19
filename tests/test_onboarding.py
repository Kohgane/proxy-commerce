from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


def test_onboarding_redirects_to_login_without_diagnostic_access():
    from src.order_webhook import app

    with app.test_client() as client:
        resp = client.get("/onboarding")
        assert resp.status_code == 302 and resp.location == "/auth/login"
        html = client.get(resp.location).get_data(as_text=True)
    assert "로그인" in html
    assert "비상 진입" not in html and "/admin/diagnostics" not in html
    assert "/auth/diagnostic-token/issue" not in html
