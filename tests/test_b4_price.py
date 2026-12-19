import shutil
import subprocess
from pathlib import Path

import pytest


def test_price_confirm_switch_and_deadline():
    if not shutil.which("node"):
        pytest.skip("node required")
    subprocess.run(["node", "-e", """
        const assert = require("node:assert/strict");
        global.window = global;
        global.document = {addEventListener(){}};
        let now = 0, expire;
        Date.now = () => now;
        global.setTimeout = (fn, ms) => { assert.equal(ms, 8000); expire = fn; };
        require("./src/seller_console/static/price_confirm.js");
        const send = {textContent:"send"}, undo = {textContent:"undo"};
        assert.equal(priceConfirm(send, "check"), false);
        assert.equal(priceConfirm(undo, "check"), false);
        assert.equal(send.textContent, "send");
        assert.equal(priceConfirm(send, "check"), false);
        now = 8001;
        assert.equal(priceConfirm(send, "check"), false);
        expire();
        assert.equal(send.textContent, "send");
        assert.equal(priceConfirm(undo, "check"), false);
        assert.equal(priceConfirm(undo, "check"), true);
        assert.equal(priceConfirm(undo, "check"), false);
    """], check=True)


def test_relist_all_send_buttons_use_timed_confirmation():
    page = Path("src/seller_console/templates/admin_relist.html").read_text(encoding="utf8")
    assert page.count("priceConfirm(") == 3 and "armed" not in page
    assert page.count("btn-primary") == 1
    assert all("><details>" in line for line in page.splitlines() if '<section class="rl-card"' in line)


def test_cp_profit_without_break_even_does_not_guess():
    from src.seller_console.views import _cp_profit
    assert _cp_profit({"sale": 10000, "fit": 15000}) == "계산 자료 부족"
