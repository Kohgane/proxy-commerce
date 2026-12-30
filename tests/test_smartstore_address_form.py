"""Exercise the rendered seller connection form with market requests stubbed."""
from tests.test_b4_orders import page  # noqa: F401
from tests.test_launch_server_settings import CONNECT, MY_KEYS, RET, SHIP, client, store  # noqa: F401


def test_store_switch_ignores_late_lookup_and_resets_fields(client, store, page):
    assert client.post(CONNECT, json={"values": {**MY_KEYS, SHIP: "901", RET: "902", "NAVER_CHANNEL_ID": "31"}}).json["ok"]
    _load_form(client, page)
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
    modal.locator("#pcConfirmOk:enabled").wait_for(state="visible")
    assert "모든 마켓의 주문 자동 불러오기" in modal.inner_text()
    modal.locator("#pcConfirmCancel").click()
    page.locator("#pcConfirmModal[data-confirm-busy]").wait_for(state="detached")
    assert page.evaluate("calls.length") == 1
    assert form.locator(f'[name={SHIP}]').input_value() == "901"
    save.click()
    page.wait_for_function("document.querySelector('#pcConfirmModal').contains(document.activeElement)")
    page.keyboard.press("Escape")
    page.locator("#pcConfirmModal[data-confirm-busy]").wait_for(state="detached")
    assert page.locator("#mcDrawer").get_attribute("aria-hidden") == "false"
    assert page.evaluate("calls.length") == 1
    assert form.locator(f'[name={SHIP}]').input_value() == "901"
    save.click()
    modal.locator("#pcConfirmOk").click()
    page.locator("#pcConfirmModal[data-confirm-busy]").wait_for(state="detached")
    page.wait_for_function("calls.length === 2")
    assert page.evaluate("calls[1][1].replace_store") is True
    for name in (SHIP, RET, "NAVER_CHANNEL_ID", "NAVER_CLIENT_SECRET"):
        assert form.locator(f'[name={name}]').input_value() == ""
    lookup.click()
    assert page.evaluate("calls[2][1].expected_client_id") == "second"
    page.evaluate("releaseLookup()")


def _load_form(client, page):
    import re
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


def test_coupang_switch_confirmation(client, store, page):
    from tests.test_launch_server_settings import CP_CONNECT, CP_ORIGINAL, CP_NEXT
    assert client.post(CP_CONNECT, json={"values": CP_ORIGINAL}).json["ok"]
    _load_form(client, page)
    page.evaluate("mcOpenDrawer('coupang')")
    form = page.locator('.market-connect-form[data-market="coupang"]')
    form.locator('[data-action="coupang-lookup"]').click()
    for name, value in CP_NEXT.items():
        form.locator(f'[name={name}]').fill(value)
    page.evaluate("releaseLookup()")
    page.wait_for_function("!document.querySelector('[data-action=coupang-lookup]').disabled")
    assert form.locator('[data-role="coupang-lookup-out"]').inner_text() == ""
    save = form.locator('[data-action=save]')
    save.click()
    modal = page.locator("#pcConfirmModal")
    modal.locator("#pcConfirmOk:enabled").wait_for(state="visible")
    assert "쿠팡 업체" in modal.inner_text()
    modal.locator("#pcConfirmCancel").click()
    page.locator("#pcConfirmModal[data-confirm-busy]").wait_for(state="detached")
    assert page.evaluate("calls.length") == 1
    assert form.locator('[name=COUPANG_RETURN_CENTER_CODE]').input_value() == "123"
    save.click()
    modal.locator("#pcConfirmOk").click()
    page.wait_for_function("calls.length === 2")
    assert page.evaluate("calls[1][1].expected_client_id") == "A100"
    assert page.evaluate("calls[1][1].replace_store") is True
    assert page.evaluate("calls[1][1].values") == CP_NEXT
    for name in CP_ORIGINAL:
        if name != "COUPANG_VENDOR_ID":
            assert form.locator(f'[name={name}]').input_value() == ""


def test_disconnect_confirmation_and_failure_recovery(client, store, page):
    from tests.test_launch_server_settings import CP_CONNECT, CP_ORIGINAL
    for market, route, keys, label, field in (
        ("coupang", CP_CONNECT, CP_ORIGINAL, "쿠팡", "COUPANG_VENDOR_ID"),
        ("smartstore", CONNECT, MY_KEYS, "스마트스토어", "NAVER_CLIENT_ID"),
    ):
        assert client.post(route, json={"values": keys}).json["ok"]
        _load_form(client, page)
        page.evaluate("market => mcOpenDrawer(market)", market)
        form = page.locator(f'.market-connect-form[data-market="{market}"]')
        dc = form.locator('[data-action=disconnect]')
        save = form.locator('[data-action=save]')
        modal = page.locator("#pcConfirmModal")
        dc.click()
        modal.locator("#pcConfirmOk:enabled").wait_for(state="visible")
        assert label in modal.inner_text() and "모든 마켓" in modal.inner_text()
        assert "한 번 동기화" in modal.inner_text()
        modal.locator("#pcConfirmCancel").click()
        page.wait_for_function("!document.querySelector('#pcConfirmModal[data-confirm-busy]')")
        assert page.evaluate("calls.length") == 0
        page.evaluate("""() => {
            window.fetch = async (url, opts) => {
                calls.push([url, JSON.parse(opts.body)]);
                await new Promise(resolve => { window.finishRequest = resolve; });
                if (calls.length === 1) throw new Error('offline');
                return {ok:true, text:async()=>JSON.stringify({ok:true, removed:true, status:{connected:false}})};
            };
        }""")
        for attempt in (1, 2):
            dc.click()
            modal.locator("#pcConfirmOk").click()
            page.wait_for_function("n => calls.length === n", arg=attempt)
            assert save.is_disabled() and dc.is_disabled()
            form.evaluate("form => form.requestSubmit()")
            assert page.evaluate("calls.length") == attempt
            assert page.evaluate("calls.at(-1)") == [route + "/disconnect", {"expected_client_id": keys[field]}]
            page.evaluate("finishRequest()")
            if attempt == 1:
                modal.locator("#pcConfirmOk:enabled").wait_for(state="visible")
                assert "이미 해제됐을 수 있어요" in modal.inner_text()
                assert save.is_disabled() and dc.is_disabled()
                modal.locator("#pcConfirmCancel").click()
                form.locator('[data-action=disconnect]:enabled').wait_for(state='visible')
                assert form.locator(f'[name={field}]').input_value() == keys[field]
        page.wait_for_function("document.querySelector('#mcDrawer').getAttribute('aria-hidden') === 'true'")
        assert dc.is_hidden() and form.locator(f'[name={field}]').input_value() == ""
        page.goto("about:blank")


def test_shared_disconnect_keeps_server_defaults(client, store, page, monkeypatch):
    from tests.test_launch_server_settings import CP_CONNECT, CP_ORIGINAL
    from src.db import image_translate_queue_pg as state
    monkeypatch.setattr(state, "_enabled", lambda: False)
    monkeypatch.setenv("ADMIN_USER_IDS", "u_launch_settings")
    monkeypatch.setenv("COUPANG_VENDOR_ID", "A900")
    monkeypatch.setenv("COUPANG_ACCESS_KEY", "server-access-private")
    monkeypatch.setenv("COUPANG_SECRET_KEY", "server-secret-private")
    assert store.seller_is_shared("u_launch_settings")
    store.save("u_launch_settings", "coupang", {k: v for k, v in CP_ORIGINAL.items() if k != "COUPANG_IMPORTER_NAME"})
    _load_form(client, page)
    page.expose_function("disconnectSeller", lambda data: client.post(CP_CONNECT + "/disconnect", json=data).json)
    page.evaluate("""() => {
        window.fetch = async (url, opts) => {
            const body = JSON.parse(opts.body);
            calls.push([url, body]);
            const data = await window.disconnectSeller(body);
            return {ok:true, text:async()=>JSON.stringify(data)};
        };
        mcOpenDrawer('coupang');
    }""")
    form = page.locator('.market-connect-form[data-market="coupang"]')
    form.locator('[data-action=disconnect]').click()
    modal = page.locator("#pcConfirmModal")
    modal.locator("#pcConfirmOk:enabled").wait_for(state="visible")
    assert "고가브릿지 기본값" in modal.inner_text() and "서버 기본값" not in modal.inner_text()
    modal.locator("#pcConfirmOk").click()
    page.wait_for_function("document.querySelector('#mcDrawer').getAttribute('aria-hidden') === 'true'")
    assert page.evaluate("calls") == [[CP_CONNECT + "/disconnect", {}]]
    assert store.get("u_launch_settings", "coupang") == {}
    assert form.locator("[name=COUPANG_VENDOR_ID]").input_value() == "A900"
    assert form.locator("[name=COUPANG_RETURN_CENTER_CODE]").input_value() == ""
    assert "server-secret-private" not in page.content()


def test_disconnect_unknown_refresh_only_reads(client, store, page):
    assert client.post(CONNECT, json={"values": MY_KEYS}).json["ok"]
    url = "https://seller.invalid/seller/markets/connect"
    reads = []

    def serve(route):
        reads.append(route.request.method)
        route.fulfill(content_type="text/html", body="<main>connection status</main>")

    page.route("https://seller.invalid/static/vendor/**/*.css", lambda route: route.fulfill(content_type="text/css", body=""))
    page.route(url, serve)
    page.goto(url)
    _load_form(client, page)
    page.evaluate("""() => {
        mcOpenDrawer('smartstore');
        window.fetch = async (url, opts) => {
            calls.push([url, opts.method]);
            if (calls.length === 1) return {ok:false,status:503,text:async()=> '{"ok":false}'};
            return {ok:true,status:200,text:async()=> 'invalid'};
        };
    }""")
    form = page.locator('.market-connect-form[data-market="smartstore"]')
    for attempt in (1, 2):
        form.locator('[data-action=disconnect]:enabled').click()
        page.locator("#pcConfirmOk:enabled").click()
        page.get_by_text("새로고침해 확인", exact=True).wait_for(state="visible")
        assert page.evaluate("calls") == [[CONNECT + "/disconnect", "POST"]] * attempt
        assert reads == ["GET"]
        if attempt == 1:
            page.locator("#pcConfirmCancel").click()
        else:
            page.locator("#pcConfirmOk:enabled").click()
    page.get_by_text("connection status", exact=True).wait_for(state="visible")
    assert reads == ["GET", "GET"]
