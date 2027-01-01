import re

import pytest


@pytest.mark.parametrize("client_key,secret_key", [(False, False), (True, False), (False, True), (True, True)])
def test_toss_script_and_csp_only_for_ready_billing(monkeypatch, client_key, secret_key):
    from src.order_webhook import app
    from src.seller_console import billing_store

    monkeypatch.setattr(billing_store, "get_account", lambda *a, **kw: {"plan": "free", "token_balance": 0})
    monkeypatch.setenv("TOSS_CLIENT_KEY", "test_client_key" if client_key else "")
    monkeypatch.setenv("TOSS_SECRET_KEY", "test_private_key" if secret_key else "")
    client = app.test_client()
    response = client.get("/seller/billing")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "test_private" not in html
    csp = response.headers["Content-Security-Policy"]
    assert "frame-ancestors 'none'" in csp
    assert "await pcConfirm(" in html and "!confirm(" not in html
    assert "a.pathname === '/seller/billing' || location.pathname === '/seller/billing'" in html
    if client_key and secret_key:
        assert 'src="https://js.tosspayments.com/v1/payment"' in html
        assert "selectPlan('plus')" in html and "selectPlan('pro')" in html
        assert "script-src 'self' 'unsafe-inline' https://js.tosspayments.com;" in csp
        assert "frame-src 'self' https://*.tosspayments.com;" in csp
        assert "connect-src 'self' https://*.tosspayments.com;" in csp
    else:
        assert "tosspayments.com" not in csp and "js.tosspayments.com" not in html
        assert len(re.findall('<button [^>]*disabled>[^<]*준비 중</button>', html)) == 2
        assert 'onclick="selectPlan(' not in html
    other = client.get("/seller/settings")
    assert "tosspayments.com" not in other.headers["Content-Security-Policy"]
