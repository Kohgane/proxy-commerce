"""Exercise the rendered seller connection form with market requests stubbed."""
from tests.test_b4_orders import page  # noqa: F401
from tests.test_launch_server_settings import CONNECT, MY_KEYS, RET, SHIP, client, store  # noqa: F401


def test_store_switch_ignores_late_lookup_and_resets_fields(client, store, page):
    import re
    assert client.post(CONNECT, json={"values": {**MY_KEYS, SHIP: "901", RET: "902", "NAVER_CHANNEL_ID": "31"}}).json["ok"]
    html = client.get("/seller/markets/connect").text
    scripts = re.findall(r"<script[^>]*>(.*?)</script>", html, re.S)
    page.set_content(re.sub(r"<script[^>]*>.*?</script>", "", html, flags=re.S))
    page.evaluate("""() => {
        window.calls = [];
        window.pcConfirm = async () => window.agree;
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
    assert page.evaluate("calls.length") == 1
    assert form.locator(f'[name={SHIP}]').input_value() == "901"
    page.evaluate("window.agree=true")
    save.click()
    assert page.evaluate("calls[1][1].replace_store") is True
    for name in (SHIP, RET, "NAVER_CHANNEL_ID", "NAVER_CLIENT_SECRET"):
        assert form.locator(f'[name={name}]').input_value() == ""
    lookup.click()
    assert page.evaluate("calls[2][1].expected_client_id") == "second"
    page.evaluate("releaseLookup()")
