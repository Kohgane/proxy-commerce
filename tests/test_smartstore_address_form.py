"""Exercise the rendered seller connection form with market requests stubbed."""
from tests.test_b4_orders import page  # noqa: F401
from tests.test_launch_server_settings import CONNECT, MY_KEYS, RET, SHIP, client, store  # noqa: F401


def test_store_switch_ignores_late_lookup_and_resets_fields(client, store, page):
    import re
    assert client.post(CONNECT, json={"values": {**MY_KEYS, SHIP: "901", RET: "902", "NAVER_CHANNEL_ID": "31"}}).json["ok"]
    html = client.get("/seller/markets/connect").text
    scripts = re.findall(r"<script[^>]*>(.*?)</script>", html, re.S)
    from pathlib import Path
    src = Path(__file__).resolve().parents[1] / "src"
    page.set_viewport_size({"width": 390, "height": 844})
    page.set_content(re.sub(r"<script[^>]*>.*?</script>", "", html, flags=re.S))
    for css in ("static/vendor/bootstrap-5.3.3/bootstrap.min.css", "static/app.css", "static/m_shell.css",
                "seller_console/static/seller.css", "seller_console/static/console.css"):
        page.add_style_tag(path=str(src / css))
    for js in ("static/vendor/bootstrap-5.3.3/bootstrap.bundle.min.js", "seller_console/static/seller.js"):
        page.add_script_tag(path=str(src / js))
    page.evaluate("""() => {
        window.calls = [];
        window.pcToast = () => {};
        window.setButtonLoading = (button, busy) => { button.disabled = busy; };
        window.kgpEscapeForHtml = String;
        window.fetch = async (url, opts) => {
          calls.push([url, JSON.parse(opts.body)]);
          if (url.endsWith('/lookup')) await new Promise(resolve => {window.releaseLookup = resolve;});
          return {ok:true, text:async()=>JSON.stringify({ok:true,status:{connected:true},
            rows:[{id:'101',type:'RELEASE',name:'Old store'}],ship:'101'})};
        };
    }""")
    page.add_script_tag(content=next(s for s in scripts if "function renderAddressBook(" in s))
    page.evaluate("mcOpenDrawer('smartstore')")
    form = page.locator('.market-connect-form[data-market="smartstore"]')
    lookup = form.locator('[data-action="smartstore-lookup"]')
    lookup.click()
    assert page.evaluate("calls[0][1].expected_client_id") == "my-id"
    form.locator('[name=NAVER_CLIENT_ID]').fill("second")
    page.evaluate("releaseLookup()")
    page.wait_for_function("!document.querySelector('[data-action=smartstore-lookup]').disabled")
    assert not form.locator('[data-fill]').count()
    lookup.click()
    form.locator('[name=NAVER_CLIENT_SECRET]').fill("second-secret")
    save = form.locator('[data-action=save]')
    save.click()
    modal = page.locator("#pcConfirmModal")
    modal.wait_for(state="visible")
    assert "모든 마켓의 주문 자동 불러오기" in modal.inner_text()
    modal.locator("#pcConfirmCancel").click()
    modal.wait_for(state="hidden")
    assert page.evaluate("calls.length") == 1
    assert form.locator(f'[name={SHIP}]').input_value() == "901"
    save.click()
    page.wait_for_function("document.querySelector('#pcConfirmModal').contains(document.activeElement)")
    page.keyboard.press("Escape")
    modal.wait_for(state="hidden")
    assert page.locator("#mcDrawer").get_attribute("aria-hidden") == "false"
    assert page.evaluate("calls.length") == 1
    assert form.locator(f'[name={SHIP}]').input_value() == "901"
    save.click()
    modal.locator("#pcConfirmOk").click()
    modal.wait_for(state="hidden")
    page.wait_for_function("calls.length === 2")
    assert page.evaluate("calls[1][1].replace_store") is True
    for name in (SHIP, RET, "NAVER_CHANNEL_ID", "NAVER_CLIENT_SECRET"):
        assert form.locator(f'[name={name}]').input_value() == ""
    lookup.click()
    assert page.evaluate("calls[2][1].expected_client_id") == "second"
    page.evaluate("releaseLookup()")
