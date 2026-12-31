import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from src.seller_console.orders import accounts, sheets_adapter, sync_service


@pytest.fixture
def console(monkeypatch):
    from src.db import image_translate_queue_pg as state
    from src.order_webhook import app
    from src.seller_console import net_profit
    db = sheets_adapter._InMemoryOrders()
    monkeypatch.setattr(sheets_adapter, "_order_backend", lambda: db)
    monkeypatch.setattr(net_profit, "_default_find", lambda: lambda market, item: {})
    monkeypatch.setattr(accounts, "linked", lambda m: [(name, f"private-{name}", None)
                                                      for name in accounts.LABELS[m]])
    ago = datetime.now(timezone.utc) - timedelta(minutes=7)
    original = state.state_get
    monkeypatch.setattr(state, "state_get", lambda k: {"at": ago.isoformat(), "partial": True}
                        if k == sync_service._SYNC_KEY else original(k))
    for market, names in accounts.LABELS.items():
        for name in names:
            db.rows.append(dict(order_id="0" + str(len(db.rows)), marketplace=market, status="preparing",
                                placed_at="2026-12-18T16:01:00", total_krw="30000",
                                items_json=json.dumps([{"title": "가방", "order_account": "private-" + name}])))
    return app.test_client(), db


def test_store_names_filters_and_sync_time(console):
    client, db = console
    html = client.get("/seller/orders").get_data(as_text=True)
    for name in ("고가네", "우주대행", "셰고가", "고코스모스"):
        assert f'data-store="{name}"' in html and f'<option value="{name}"' in html
    assert "마지막 동기화 7분 전 · 일부만 완료" in html and "private-" not in html
    assert "엑셀에서 붙여넣기" in html and "검증 및 미리보기" in html
    from datetime import datetime, timedelta, timezone
    year = datetime.now(timezone(timedelta(hours=9))).year
    stamp = ("2026-" if year != 2026 else "") + "12-19 01:01"
    assert "상품준비중" in html and stamp in html and stamp + " KST" not in html
    one = client.get("/seller/orders?store=셰고가").get_data(as_text=True)
    assert 'data-order-id="02"' in one and 'data-order-id="03"' not in one
    db.rows[2]["items_json"] = "[]"
    assert 'data-order-id="02"' not in client.get("/seller/orders?store=셰고가").get_data(as_text=True)


def test_mobile_tracking_and_permissions(console):
    client, db = console
    db.rows[0]["status"] = "shipped"
    html = client.get("/seller/m?tab=orders").get_data(as_text=True)
    assert 'id="ordersSyncButton"' in html and 'id="mobileTracking"' in html
    assert "스마트스토어 · 셰고가 · 02" in html and "상품준비중" in html
    assert "/seller/orders/smartstore/02/tracking" in html and "/seller/orders/coupang/00/tracking" not in html
    assert '1</div><div class="small text-muted">배송중' in html
    assert "private-" not in html
    with client.session_transaction() as session:
        session.update(user_id="different", user_role="seller")
    for url in ("/seller/m?tab=orders", "/seller/orders"):
        page = client.get(url).get_data(as_text=True)
        assert 'id="ordersSyncButton"' not in page and 'id="mobileTracking"' not in page
        assert 'data-store="셰고가"' not in page and 'value="셰고가"' not in page


def test_bulk_preview_checks_each_market_without_sending(console, monkeypatch):
    client, db = console
    send = MagicMock()
    monkeypatch.setattr(sync_service.OrderSyncService, "update_tracking", send)
    path = "/seller/orders/bulk/tracking/preview"
    lines = json.loads(db.rows[0]["items_json"])
    lines[0]["options"] = dict(shipment_box_id="222", vendor_item_id="333", cancel_count=0, hold_count_for_cancel=0)
    db.rows[0].update(order_id="10", items_json=json.dumps(lines))
    cp = dict(order_id="10", marketplace="coupang", courier="CJ대한통운", tracking_no="0123456789")
    ss = dict(order_id="02", marketplace="smartstore", courier="한진택배", tracking_no="0123456780")
    data = client.post(path, json={"items": [cp, ss]}).get_json()
    assert data["ok"] and [i["courier"] for i in data["items"]] == ["CJGLS", "HANJIN"]
    assert data["items"][0]["tracking_no"] == "0123456789"
    for bad in (dict(cp, tracking_no="123"), dict(ss, courier="경동택배"), dict(ss, order_id="unknown"),
                dict(ss, tracking_no="1.2E+11"), dict(ss, tracking_no="")):
        assert client.post(path, json={"items": [bad]}).status_code == 400
    assert client.post(path, json={"items": [ss, ss]}).status_code == 400
    db.rows[2]["tracking_no"] = "already"
    assert client.post(path, json={"items": [ss]}).status_code == 400
    send.assert_not_called()


def test_periodic_sync_is_opt_in_and_calls_only_order_readers(monkeypatch):
    from src.services import workers
    service = MagicMock()
    service.return_value.sync_one.return_value = {"status": "ok", "upserted": 2}
    monkeypatch.setattr(sync_service, "OrderSyncService", service)
    monkeypatch.setattr(sync_service, "record_sync", MagicMock())
    monkeypatch.setattr(workers, "workers_enabled", lambda: True)
    for name in ("lease", "release", "record_run"):
        monkeypatch.setattr(workers, name, MagicMock(return_value=True))
    monkeypatch.delenv("ORDER_SYNC_ENABLED", raising=False)
    assert sync_service.order_sync_tick()["skipped"]
    service.assert_not_called()
    monkeypatch.setenv("ORDER_SYNC_ENABLED", "1")
    assert sync_service.order_sync_tick() == {"ok": True, "upserted": 4}
    calls = service.return_value.method_calls
    assert [(name, args) for name, args, _ in calls] == [("sync_one", ("coupang",)), ("sync_one", ("smartstore",))]
    workers.release.assert_called_once_with("order-sync")


def test_auto_order_queue_page_is_retired_and_redirects_to_orders(console):
    # B1에서 연결되지 않은 자동 처리 화면을 걷어냈다. 직접 주소로 와도 실제 주문 화면으로 보낸다.
    client, _ = console
    resp = client.get("/seller/orders/auto")
    assert resp.status_code in (301, 302)
    assert resp.headers["Location"].endswith("/seller/orders")


@pytest.fixture
def page():
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as api:
        hits = list(Path("/opt/pw-browsers").glob("chromium-*/chrome-linux*/chrome"))
        opts = {"executable_path": str(hits[0])} if hits else {}
        if Path("C:/Program Files/Google/Chrome/Application/chrome.exe").exists():
            opts = {"channel": "chrome"}
        with api.chromium.launch(**opts) as browser:
            pg = browser.new_page()
            pg.set_default_timeout(3500)
            pg.route("**/*", lambda route: route.abort())
            yield pg


def load_orders(page, html):
    # Flask 렌더 결과에서 같은 주문 화면과 스크립트만 로드한다. 네트워크 요청은 전부 차단.
    import re
    html = re.sub(r"<script(?![^>]*application/json).*?</script>", "", html, flags=re.S)
    page.set_content(html)
    page.add_style_tag(path="src/static/vendor/bootstrap-5.3.3/bootstrap.min.css")
    page.add_script_tag(path="src/static/vendor/bootstrap-5.3.3/bootstrap.bundle.min.js")
    page.add_script_tag(path="src/seller_console/static/orders.js")


def test_preflight_block_shows_reason_without_market_retry_hint(console, page, monkeypatch):
    client, _ = console
    reason = "송장을 보내지 않았습니다. 주문 상태가 바뀌었습니다."
    blocked = dict(ok=False, tracking_not_sent=True, error=reason)
    monkeypatch.setattr(sync_service.OrderSyncService, "update_tracking", lambda *a, **kw: blocked)
    payload = {"courier": "CJGLS", "tracking_no": "0123456789"}
    single = client.post("/seller/orders/coupang/00/tracking", json=payload).json
    assert single["tracking_not_sent"] and not single["tracking_unknown"]
    batch = client.post("/seller/orders/bulk/tracking", json={
        "items": [dict(payload, marketplace="coupang", order_id="00")]}).json
    assert batch["results"][0]["tracking_not_sent"] and batch["results"][0]["error"] == reason
    load_orders(page, client.get("/seller/orders").text)
    page.evaluate("""async result => {
        window.fetch = async () => ({ok:true, json:async () => result});
        document.querySelector("#tm-marketplace").value = "coupang";
        document.querySelector("#tm-order-id").value = "00";
        document.querySelector("#tm-courier").value = "CJGLS";
        document.querySelector("#tm-tracking-no").value = "0123456789";
        await saveTracking();
    }""", single)
    assert page.locator("#trackingModalFeedback").text_content().strip() == reason


@pytest.mark.parametrize("mobile", [False, True])
def test_shopify_preflight_block_from_console_to_market(console, page, monkeypatch, mobile):
    from src.db import image_translate_queue_pg as state
    from src.markets.adapters.shopify import ShopifyAdapter as Market

    client, db = console
    monkeypatch.setattr(state, "_enabled", lambda: False)
    monkeypatch.setattr(state, "_MEM_STATE", {})
    monkeypatch.setenv("SHOPIFY_SHOP", "testshop.myshopify.com")
    monkeypatch.setenv("SHOPIFY_CLIENT_ID", "cid_test")
    monkeypatch.setenv("SHOPIFY_CLIENT_SECRET", "shpss_test")
    monkeypatch.delenv("ADAPTER_DRY_RUN", raising=False)
    db.rows.append(dict(db.rows[0], order_id="42", marketplace="shopify", items_json="[]"))
    query = MagicMock(return_value=MagicMock(status_code=401))
    monkeypatch.setattr(Market, "graphql", query)
    paths = []

    def post(url, body):
        paths.append(url)
        response = client.post(url, json=json.loads(body))
        return dict(ok=response.status_code < 400, data=response.get_json())

    if mobile:
        page.set_viewport_size({"width": 390, "height": 840})
    load_orders(page, client.get("/seller/m?tab=orders" if mobile else "/seller/orders").text)
    page.expose_function("consolePost", post)
    page.evaluate("""() => {
        window.showToast = message => window.lastToast = message;
        window.fetch = async (url, init) => {
            const result = await consolePost(url, init.body);
            return {ok:result.ok, json:async()=>result.data};
        };
    }""")
    if mobile:
        page.locator('[data-endpoint="/seller/orders/shopify/42/tracking"]').click()
        sheet = page.locator("#mobileTracking")
        sheet.locator("select").select_option(index=1)
        sheet.locator("input").fill("0123456789")
        sheet.locator("button[type=submit]").click()
        feedback = sheet.locator("[role=status]")
        page.wait_for_function("() => document.body.innerText.includes('쇼피파이 인증')")
        assert sheet.is_visible() and sheet.locator("input").input_value() == "0123456789"
        assert paths == ["/seller/orders/shopify/42/tracking"]
    else:
        page.locator('input[data-order-id="42"]').check()
        page.locator("#bulkTrackingButton").click()
        page.locator("#btm-paste").fill("42,CJ대한통운,0123456789")
        page.locator("#bulkTrackingSaveButton").click()
        page.wait_for_function("() => document.querySelector('#bulkTrackingPreview').innerText.includes('42')")
        query.assert_not_called()
        page.locator("#bulkTrackingSaveButton").click()
        feedback = page.locator('[data-order-feedback="shopify::42"]')
        page.wait_for_function("() => document.body.innerText.includes('쇼피파이 인증')")
        assert "1건은 전송 전에 중단" in page.evaluate("lastToast")
        assert paths == ["/seller/orders/bulk/tracking/preview", "/seller/orders/bulk/tracking"]
    assert feedback.inner_text().strip() == "송장을 보내지 않았습니다. 쇼피파이 인증에 실패했습니다. 마켓 연결을 확인하세요."
    query.assert_called_once()
    assert "fulfillmentOrders" in query.call_args.args[0] and "mutation" not in query.call_args.args[0]
    assert db.rows[-1]["status"] == "preparing" and not db.rows[-1].get("tracking_no")


def test_paste_preview_requires_second_click_and_rechecks_edits(console, page):
    client, _ = console
    load_orders(page, client.get("/seller/orders").get_data(as_text=True))
    page.evaluate("""() => {
        window.sent = [];
        window.fetch = async (url, init) => {
          const items = JSON.parse(init.body).items;
          window.sent.push(url);
          if (!url.endsWith("/preview")) {
            return {ok:false, status:409, json:async()=>({tracking_not_sent:true,error:"한 건도 보내지 않았습니다."})};
          }
          return {ok:true, json:async()=>({ok:true, success_count:items.length, failed_count:0, items:items.map(i=>({...i,store:"가게",preview_token:"batch"})), results:items.map(row=>({...row,ok:true,local_ok:true}))})};
        };
    }""")
    for oid in ("00", "02"):
        page.locator(f'input[data-order-id="{oid}"]').check()
    assert "상품준비중" not in page.locator("#bulkActionHint").inner_text()
    assert "배송중" in page.locator("#bulkActionHint").inner_text()
    page.locator("#bulkTrackingButton").click()
    paste = page.locator("#btm-paste")
    submit = page.locator("#bulkTrackingSaveButton")
    for invalid in ("00,CJGLS,0123", "00,CJGLS,0123\n00,CJGLS,0456", "wrong,CJGLS,123"):
        paste.fill(invalid)
        submit.click()
        assert page.evaluate("sent") == []
    rows = "주문번호\t택배사\t운송장번호\n02\tHANJIN\t0123456780\n00\tCJGLS\t0123456789"
    paste.fill(rows)
    submit.click()
    assert "스마트스토어 · 가게 · 02 · HANJIN · 0123456780" in page.locator("#bulkTrackingPreview").inner_text()
    paste.fill(rows.replace("6780", "6781"))
    assert not page.locator("#bulkTrackingPreview").inner_text()
    submit.click()
    assert page.evaluate("sent") == ["/seller/orders/bulk/tracking/preview"] * 2
    submit.click()
    assert page.evaluate("sent").count("/seller/orders/bulk/tracking") == 1
    feedback = page.locator("#bulkTrackingModalFeedback").inner_text()
    assert "한 건도 보내지 않았습니다" in feedback and "재전송" not in feedback
    submit.click()
    assert page.evaluate("sent")[-1].endswith("/preview")


@pytest.mark.parametrize("unknown", [False, True])
def test_mobile_sheet_posts_to_selected_order_and_warns_on_local_failure(console, page, unknown):
    client, _ = console
    page.set_viewport_size({"width": 390, "height": 840})
    load_orders(page, client.get("/seller/m?tab=orders").get_data(as_text=True))
    page.evaluate("""unknown => {
        window.fetch = async (url, init) => {
          window.sent = [url, JSON.parse(init.body)];
          return {ok:true, json:async()=>unknown ? {ok:false, tracking_unknown:true, error:"판매자센터 확인 필요"}
                                               : {ok:true, local_ok:false}};
        };
    }""", unknown)
    button = page.locator('[data-endpoint="/seller/orders/smartstore/02/tracking"]')
    button.click()
    assert page.locator("#mobileTracking").is_visible()
    assert page.locator("#mobileTracking option:disabled").count() > 0
    page.locator("#mobileTracking select").select_option("CJGLS")
    page.locator("#mobileTracking input").fill("0123456789")
    page.locator("#mobileTracking button[type=submit]").click()
    assert page.evaluate("sent") == ["/seller/orders/smartstore/02/tracking", {"courier": "CJGLS", "tracking_no": "0123456789"}]
    assert button.is_disabled()
    assert page.locator("[data-tracking-review]").get_attribute("href") == (
        "/seller/orders?marketplace=smartstore&search=02"
    )
    if unknown:
        assert "송장 확인 필요" in button.inner_text()
        assert "판매자센터 확인 필요" in page.locator("#mobileOrderNotice").inner_text()
    else:
        assert "다시 보내지 말고" in page.locator("#mobileOrderNotice").inner_text()


def test_sync_time_only_records_successful_reads(monkeypatch):
    from src.db import image_translate_queue_pg as state
    previous = {"at": datetime.now(timezone.utc).isoformat(), "partial": False}
    original_time = previous["at"]
    monkeypatch.setattr(state, "state_update", lambda key, fn: previous.update(fn(previous)))
    monkeypatch.setattr(state, "state_get", lambda key: previous)
    save = MagicMock()
    monkeypatch.setattr(state, "state_set", save)
    sync_service.record_sync({"coupang": {"status": "fail"}})
    save.assert_not_called()
    assert previous["at"] == original_time and sync_service.last_sync_label() == "0분 전 · 최근 동기화 실패"
    sync_service.record_sync({"coupang": {"status": "ok", "fetched": 0}, "smartstore": {"status": "fail"}})
    record = save.call_args.args[1]
    assert set(record) == {"at", "partial"} and record["partial"]
    monkeypatch.setattr(state, "state_get", lambda key: record)
    assert sync_service.last_sync_label() == "0분 전 · 일부만 완료"


def test_live_pending_scan_on_mobile_keeps_partial_results_read_only(console, page):
    client, _ = console
    page.set_viewport_size({"width": 390, "height": 844})
    load_orders(page, client.get("/seller/orders").get_data(as_text=True))
    page.evaluate("""() => {
        Object.hasOwn = undefined; // Older mobile browsers still need partial results.
        window.queries = [];
        window.fetch = async (url, init) => {
            const data = JSON.parse(init.body);
            window.queries.push([url, data.index, data.anchor]);
            if (data.index === 2) throw Error("timeout");
            const row = {id: String(100 + data.index), date: "2026-12-0" + (4-data.index),
                         title: "<img src=x> 지갑", quantity: 1, status: "결제완료"};
            return {ok:true,json:async()=>({
                ok:data.index===0, unchecked:data.index===3?["고가네"]:[], anchor:"2026-12-04", first:"2026-11-07", last:"2026-12-04",
                stores:data.index===1?{"고가네":[row]}:{"고가네":[row],"우주대행":[]},
                failed:data.index===1?["우주대행"]:[]
            })};
        };
    }""")
    page.locator("details:has(#pendingScan) summary").click()
    page.locator("#pendingScan").click()
    page.wait_for_selector("#pendingRows li")
    assert page.evaluate("window.queries") == [
        ["/seller/orders/coupang-pending", i, "2026-12-04" if i else None] for i in range(4)]
    assert "조회 미완료" in page.inner_text("#pendingProgress")
    assert "우주대행" in page.inner_text("#pendingErrors")
    assert "57~84일" in page.inner_text("#pendingErrors")
    assert "고가네 출고 이력 미확인" in page.inner_text("#pendingErrors")
    assert page.locator("#pendingRows li").count() == 3
    assert "103" in page.locator("#pendingRows li").first.inner_text()
    assert page.locator("#pendingRows img, #pendingRows button, #pendingRows input").count() == 0
    assert page.locator("#pendingScan").is_enabled()


def test_pending_retry_replaces_only_incomplete_period_and_clears_on_auth_loss(console, page):
    client, _ = console
    page.set_viewport_size({"width": 390, "height": 844})
    load_orders(page, client.get("/seller/orders").get_data(as_text=True))
    page.evaluate("""() => {
        window.calls = [];
        window.fetch = async (url, init) => {
            const {index, anchor} = JSON.parse(init.body);
            window.calls.push([index, anchor]);
            const n = window.calls.length;
            if (n === 5) throw Error("timeout");
            if (n === 8) return {ok:false,status:403};
            const row = {id:"500"+index,date:"2026-12-04",title:"Wallet",quantity:1,status:"상품준비중"};
            const data = {ok:true,anchor:"2026-12-04",first:"2026-11-07",last:"2026-12-04",
                          stores:{"고가네":[row],"우주대행":[]},failed:[]};
            if (index === 1 && n < 7) {
                data.ok = false;
                const missing = n === 6 ? "고가네" : "우주대행";
                delete data.stores[missing];
                data.failed = [missing];
            }
            if (n === 7) data.stores["고가네"] = [];
            return {ok:true,json:async()=>data};
        };
    }""")
    page.locator("details:has(#pendingScan) summary").click()
    page.click("#pendingScan")
    page.fill("#pendingSearch", "001")
    assert page.locator("#pendingRows li").count() == 1
    page.click("#pendingRetry")
    assert "이전 조회 결과" in page.inner_text("#pendingRows")
    page.click("#pendingRetry")
    assert "이전 조회 결과" in page.inner_text("#pendingRows")
    assert "고가네 조회 실패" in page.inner_text("#pendingErrors")
    page.fill("#pendingSearch", "WALLET")
    page.check("#pendingReview")
    assert page.locator("#pendingRows li").count() == 1
    page.click("#pendingRetry")
    assert page.evaluate("window.calls.slice(4)") == [[1, "2026-12-04"]] * 3
    assert page.locator("#pendingRetry").is_hidden()
    assert page.locator("#pendingRows li").count() == 0
    page.uncheck("#pendingReview")
    assert page.locator("#pendingRows li").count() == 3
    assert "5001" not in page.inner_text("#pendingRows")
    page.click("#pendingScan")
    assert "권한" in page.inner_text("#pendingProgress")
    assert page.locator("#pendingRows li").count() == 0
    assert page.locator("#pendingTools").is_hidden()
    assert page.locator("#pendingRetry").is_hidden()

def test_pending_scan_protects_results_from_auto_reload(console, page):
    client, _ = console
    page.evaluate("""() => {
        const timer = window.setInterval;
        window.setInterval = (callback, ms, ...args) => {
            if (ms === 300000) window.pollOrders = callback;
            else return timer(callback, ms, ...args);
        };
    }""")
    load_orders(page, client.get("/seller/orders").get_data(as_text=True))
    page.evaluate("""() => {
        window.reloads = 0;
        window.refreshOrders = () => window.reloads++;
        window.fetch = () => new Promise(resolve => {
            window.finishScan = () => resolve({status:403,ok:false});
        });
    }""")
    page.click("#pendingPanel summary")
    page.click("#pendingScan")
    page.click("#pendingPanel summary")
    page.evaluate("window.pollOrders()")
    assert page.evaluate("window.reloads") == 0
    page.evaluate("window.finishScan()")
    page.wait_for_selector("#pendingScan:enabled", state="attached")
    page.click("#pendingPanel summary")
    page.evaluate("window.pollOrders()")
    assert page.evaluate("window.reloads") == 1  # No results left after a 403.
    page.evaluate("""() => {
        window.fetch = async () => ({ok:true, json:async()=>({
            ok:true, anchor:"2026-12-04", first:"2026-11-07", last:"2026-12-04",
            failed:[], stores:{"고가네":[{id:"101",title:"Wallet",status:"결제완료",
                                      date:"2026-12-04",quantity:1}],"우주대행":[]}
        })});
    }""")
    page.click("#pendingScan")
    page.wait_for_selector("#pendingTools")
    page.evaluate("window.pollOrders()")
    assert page.evaluate("window.reloads") == 1
    page.click("#pendingPanel summary")
    page.evaluate("window.pollOrders()")
    assert page.evaluate("window.reloads") == 2


def test_pending_age_filters_use_server_dates_and_keep_retry_state(console, page):
    client, _ = console
    page.set_viewport_size({"width": 375, "height": 812})
    load_orders(page, client.get("/seller/orders").get_data(as_text=True))
    page.evaluate("""() => {
        window.calls = 0;
        window.fetch = async (_, init) => {
            const index = JSON.parse(init.body).index;
            window.calls++;
            if (index === 1 && window.calls === 2) throw Error("timeout");
            const dates = [
                ["2024-03-10", "2024-03-04", "2024-03-03", "2024-02-26", "2024-02-25"],
                ["2024-02-10", "2024-02-09"], [], ["2023-11-20"]
            ][index];
            return {ok:true, json:async()=>({
                anchor:"2024-03-10",first:"2023-11-20",last:"2024-03-10",ok:true,failed:[],
                stores:{"고가네":dates.map(date=>({
                    id:date.replace(/-/g,""),title:"예약 발송 지갑",quantity:1,date,
                    review:date==="2024-02-09",status:"상품준비중"
                })), "우주대행":[]}
            })};
        };
    }""")
    page.click("#pendingPanel summary")
    page.click("#pendingScan")
    page.wait_for_selector("#pendingRetry")
    assert "2024-03-10 기준" in page.inner_text("#pendingProgress")
    assert page.locator("#pendingRows .bg-warning").count() == 0
    assert "당일 주문" in page.inner_text("#pendingRows")
    assert "주문 후 111일" in page.inner_text("#pendingRows")
    assert "지연" not in page.inner_text("#pendingRows")
    for days, size in [(7, 4), (14, 2), (30, 1)]:
        button = page.locator(f"#pendingAge [data-days='{days}']")
        button.click()
        assert button.get_attribute("aria-pressed") == "true"
        assert f"{size}건" in button.inner_text()
        assert page.locator("#pendingRows li").count() == size
    page.click("#pendingRetry")
    assert page.locator("#pendingRows li").count() == 2
    assert "주문 후 30일" in page.inner_text("#pendingRows")
    page.check("#pendingReview")
    assert page.locator("#pendingRows li").count() == 1
    page.fill("#pendingSearch", "우주대행")
    assert page.locator("#pendingRows li").count() == 0
    page.click("#pendingClear")
    assert page.locator("#pendingRows li").count() == 8
    assert page.locator("#pendingAge [aria-pressed=true]").get_attribute("data-days") == "0"
    assert page.evaluate("window.calls") == 5
    assert page.locator("#pendingAge").evaluate("el => el.scrollWidth <= el.clientWidth")
    assert page.locator("#pendingAge button").evaluate_all(
        "els => new Set(els.map(el => el.offsetTop)).size") == 2
    page.set_viewport_size({"width": 1280, "height": 800})
    assert page.locator("#pendingAge button").evaluate_all(
        "els => new Set(els.map(el => el.offsetTop)).size") == 1


@pytest.fixture
def tracking_state(monkeypatch):
    from src.db import image_translate_queue_pg as state
    from src.seller_console.orders import tracking_claim as tc
    monkeypatch.setattr(state, "_enabled", lambda: False)
    monkeypatch.setattr(state, "_MEM_STATE", {})
    return tc


def test_tracking_hold_visible_after_reload_and_bulk_preview(console, tracking_state, monkeypatch):
    client, db = console
    db.rows[2]["source_url"] = "https://example.com/source"
    tc = tracking_state
    clock = MagicMock()
    clock.time.return_value = 1000
    monkeypatch.setattr(tc, "time", clock)
    read = MagicMock(wraps=tc._fetch_many_text)
    monkeypatch.setattr(tc, "_fetch_many_text", read)
    with tc.claim_tracking("smartstore", "02", identity={"account": "private-셰고가"},
                           result={"tracking_unknown": True}) as blocked:
        assert not blocked
        desktop = client.get("/seller/orders").text
        assert "송장 처리 중" in desktop
        assert 'href="https://example.com/source"' in desktop
    with tc.claim_tracking("smartstore", "03", result={"ok": True, "local_ok": False}):
        pass
    for url in ("/seller/orders", "/seller/m?tab=orders"):
        read.reset_mock()
        html = client.get(url).text
        read.assert_called_once()
        assert "판매자센터에서 송장번호를 대조" in html and "마켓 등록 완료 · 다시 보내지 말고" in html
        assert 'data-endpoint="/seller/orders/smartstore/02/tracking"' not in html
        assert "tracking:send:" not in html
    path = "/seller/orders/bulk/tracking/preview"
    item = dict(order_id="02", marketplace="smartstore", courier="한진택배", tracking_no="0123456780")
    resp = client.post(path, json={"items": [item]})
    assert resp.status_code == 400 and "02 · 송장 확인 필요" in resp.json["error"]
    clock.time.return_value += tc._LEASE_SECONDS
    assert not client.post(path, json={"items": [item]}).json["ok"]
    for url in ("/seller/orders", "/seller/m?tab=orders"):
        html = client.get(url).text
        assert "/seller/orders/smartstore/02/tracking/recheck" in html
        assert 'data-endpoint="/seller/orders/smartstore/02/tracking"' not in html


def test_recheck_ready_filter_respects_leases_and_identity(console, tracking_state, monkeypatch):
    client, _ = console
    tc = tracking_state
    clock = MagicMock()
    clock.time.return_value = 1000
    monkeypatch.setattr(tc, "time", clock)
    for market, oid, extra in [
        ("coupang", "00", {}),  # 전송 상자 기록 없음
        ("coupang", "01", {"box": "box", "checking_until": 1001}),
        ("smartstore", "02", {}),
        ("smartstore", "03", {"until": 1000.1}),
    ]:
        account = "private-" + accounts.LABELS[market][int(oid) % 2]
        tc.state_update(tc._key(market, oid), lambda cur: {
            "token": "secret-token", "state": "unknown", "account": account, "until": 1000, **extra})
    path = "/seller/orders?tracking_hold=ready"
    for url in ("/seller/orders?tracking_hold=1", "/seller/m?tab=orders"):
        html = client.get(url).text
        assert "마켓 재조회 중" in html and "전송 기록이 부족" in html
        assert "01/01 09:16:41 KST" in html and "secret-token" not in html
        assert html.count("data-tracking-recheck=") == 1
    html = client.get(path).text
    assert "전체 1건" in html and 'data-order-id="02"' in html and "보류 전체 보기" in html
    csv = client.get("/seller/orders/export.csv?tracking_hold=ready")
    assert len(csv.text.splitlines()) == 2 and "02" in csv.text.splitlines()[1]
    assert "바로 재조회할 송장이 없습니다" in client.get(path + "&marketplace=coupang").text
    clock.time.return_value = 1001
    assert "전체 3건" in client.get(path).text


@pytest.mark.parametrize("case", ["owner", "missing", "changed"])
def test_recheck_account_must_match(console, tracking_state, monkeypatch, case):
    client, db = console
    tc = tracking_state
    if case == "owner":
        db.rows[2]["user_id"] = "seller"
    elif case == "missing":
        monkeypatch.setattr(accounts, "linked", lambda m: [("셰고가", "private-셰고가", None)])
    account = "private-고코스모스" if case == "changed" else "private-셰고가"
    tc.state_update(tc._key("smartstore", "02"), lambda cur: {
        "token": "token", "state": "unknown", "account": account, "until": 1})
    for url in ("/seller/orders?tracking_hold=1", "/seller/m?tab=orders"):
        html = client.get(url).text
        assert "주문 소유자와 마켓 계정 연결" in html and "private-" not in html
        assert "data-tracking-recheck=" not in html
    assert "바로 재조회할 송장이 없습니다" in client.get("/seller/orders?tracking_hold=ready").text


def test_shopify_synced_without_tracking_shows_recovery_only(console, tracking_state, monkeypatch):
    client, db = console
    monkeypatch.setenv("SHOPIFY_SHOP", "testshop.myshopify.com")
    monkeypatch.setenv("SHOPIFY_AUTO_TOKEN", "test-token")
    account = accounts.shopify_account()
    assert account
    db.rows.append(dict(db.rows[0], marketplace="shopify", order_id="42", status="delivered", items_json="[]"))
    tc = tracking_state
    tc.state_update(tc._key("shopify", "42"), lambda cur: {
        "token": "private-token", "state": "unknown", "account": account, "until": 1,
        "number_tag": accounts.tag(account, "1234567890")})
    for path in ("/seller/orders?tracking_hold=ready", "/seller/m?tab=orders"):
        html = client.get(path).text
        assert "/seller/orders/shopify/42/tracking/recheck" in html
        assert 'data-endpoint="/seller/orders/shopify/42/tracking"' not in html
        assert account not in html and "private-token" not in html
    csv = client.get("/seller/orders/export.csv?tracking_hold=ready")
    assert csv.status_code == 200 and len(csv.text.splitlines()) == 2 and "shopify" in csv.text.lower()
    tc.state_update(tc._key("shopify", "42"), lambda cur: {"state": "unknown", "until": 1, "token": "old"})
    for path in ("/seller/orders?tracking_hold=1", "/seller/m?tab=orders"):
        html = client.get(path).text
        assert "쇼피파이 관리자에서 출고 내역을 직접 확인하세요" in html
        assert "/seller/orders/shopify/42/tracking/recheck" not in html
    db.rows[-1]["tracking_no"] = "1234567890"
    assert "바로 재조회할 송장이 없습니다" in client.get("/seller/orders?tracking_hold=ready").text


def test_tracking_filter_before_paging_and_export(console, tracking_state, monkeypatch):
    client, db = console
    tc = tracking_state
    for i in range(55):
        db.rows.append(dict(db.rows[2], order_id=f"new{i}", placed_at="2026-12-19T00:00:00"))
    with tc.claim_tracking("smartstore", "02", result={"tracking_unknown": True}):
        pass
    with tc.claim_tracking("smartstore", "03", result={"ok": True, "local_ok": False}):
        pass
    read = MagicMock(wraps=tc._fetch_many_text)
    monkeypatch.setattr(tc, "_fetch_many_text", read)
    path = "/seller/orders?tracking_hold=1&store=셰고가"
    html = client.get(path).text
    read.assert_called_once()
    assert "전체 1건" in html and 'data-order-id="02"' in html
    assert 'data-order-id="03"' not in html and "판매자센터에서 송장번호를 대조" in html
    assert "보류 필터 해제" in html and "export.csv?tracking_hold=1" in html
    assert "송장 전송 보류 모아보기" in client.get("/seller/m?tab=orders").text
    csv = client.get(path.replace("orders?", "orders/export.csv?"))
    assert csv.status_code == 200 and len(csv.text.splitlines()) == 2 and "new" not in csv.text
    db.rows[2]["tracking_no"] = "123456789"
    assert "송장 전송이 보류된 주문이 없습니다" in client.get(path).text


def test_tracking_filter_navigation(console, tracking_state, page):
    from urllib.parse import parse_qs, urlsplit
    client, db = console
    for i in range(51):
        oid = f"held{i}"
        db.rows.append(dict(db.rows[2], order_id=oid))
        with tracking_state.claim_tracking("smartstore", oid, result={"tracking_unknown": True}):
            pass
    load_orders(page, client.get("/seller/orders?tracking_hold=1&marketplace=smartstore&limit=50").text)
    assert page.locator('select[name="tracking_hold"]').input_value() == "1"
    next_url = page.get_by_role("link", name="다음", exact=True).get_attribute("href")
    assert parse_qs(urlsplit(next_url).query) == dict(
        limit=["50"], offset=["50"], tracking_hold=["1"], marketplace=["smartstore"])
    load_orders(page, client.get(next_url).text)
    assert "전체 51건 중 51–51건" in page.locator("body").inner_text()
    clear = page.get_by_role("link", name="보류 필터 해제").get_attribute("href")
    assert parse_qs(urlsplit(clear).query) == dict(limit=["50"], marketplace=["smartstore"])


def test_tracking_filter_unavailable_and_private(console, tracking_state, monkeypatch):
    client, _ = console
    read = MagicMock(side_effect=RuntimeError("private details"))
    monkeypatch.setattr(tracking_state, "_fetch_many_text", read)
    urls = ["/seller/orders?tracking_hold=1", "/seller/orders/export.csv?tracking_hold=1"]
    for url in urls:
        resp = client.get(url)
        assert resp.status_code == 503 and "송장 보류 상태" in resp.text and "private details" not in resp.text
    read.reset_mock()
    with client.session_transaction() as session:
        session.update(user_id="different", user_role="seller")
    assert 'name="tracking_hold"' not in client.get("/seller/orders").text
    for url in urls:
        assert client.get(url).status_code == 403
    read.assert_not_called()


def test_tracking_state_failure_and_no_access(console, tracking_state, monkeypatch):
    client, _ = console
    read = MagicMock(side_effect=RuntimeError("private details"))
    monkeypatch.setattr(tracking_state, "_fetch_many_text", read)
    html = client.get("/seller/orders").text
    assert "송장 상태 조회 불가" in html and "private details" not in html
    read.reset_mock()
    with client.session_transaction() as session:
        session.update(user_id="different", user_role="seller")
    for url in ("/seller/orders", "/seller/m?tab=orders"):
        assert "송장 상태 조회 불가" not in client.get(url).text
    read.assert_not_called()


def test_bulk_exclude_held_order_restores_action(console, tracking_state, page):
    client, _ = console
    with tracking_state.claim_tracking("smartstore", "02", result={"tracking_unknown": True}):
        pass
    load_orders(page, client.get("/seller/orders").text)
    held = page.locator('[data-order-row="smartstore::02"]')
    assert held.locator("[data-tracking-hold]").is_visible()
    assert held.locator('button[onclick*="openTrackingModal"]').count() == 0
    page.locator('[data-order-row="smartstore::03"] .order-row-chk').check()
    box = held.locator(".order-row-chk")
    box.check()
    assert page.locator("#bulkTrackingButton").is_disabled()
    assert "보류 1건" in page.locator("#bulkActionHint").inner_text()
    box.uncheck()
    assert page.locator("#bulkTrackingButton").is_enabled()


@pytest.mark.parametrize("case", [
    "ready", "approved", "shipped", "missing", "collision", "split", "wrong_account", "store_down",
    "canceled", "changed", "expired", "concurrent", "wrong_box", "coupang", "no_access", "interrupted", "legacy", "legacy_box",
])
def test_recheck_requires_one_fresh_matching_order(console, tracking_state, monkeypatch, case):
    from src.seller_console.orders.models import UnifiedOrder, OrderStatus, OrderLineItem
    client, db = console
    tc = tracking_state
    clock = MagicMock()
    clock.time.return_value = 1000
    monkeypatch.setattr(tc, "time", clock)
    monkeypatch.setattr("src.seller_console.orders.tracking_recheck.time", clock)
    cp = case in ("wrong_box", "coupang", "legacy_box")
    row = db.rows[0 if cp else 2]
    row["placed_at"] = "2026-01-03T12:00:00"
    market, oid = row["marketplace"], row["order_id"]
    owner = accounts.saved_account(row)
    path = f"/seller/orders/{market}/{oid}/tracking/recheck"
    a, b = MagicMock(), MagicMock()
    a.split_ids = {oid} if case == "split" else set()
    b.split_ids = set()
    opts = dict(shipment_box_id="100", cancel_count=0, hold_count_for_cancel=0)
    row["items_json"] = json.dumps([dict(order_account=owner, options=opts)])
    order = UnifiedOrder(order_id=oid, marketplace=market, placed_at=datetime(2026, 1, 3, 12),
                         status=OrderStatus.PREPARING, items=[OrderLineItem("sku", "상품", 1, 20, opts)],
                         raw={"shipmentBoxId": "101" if case == "wrong_box" else "100"})
    labels = accounts.LABELS[market]
    monkeypatch.setattr(accounts, "linked", lambda m: [(labels[0], owner, a), (labels[1], "other", b)])
    a.fetch_orders_unified.return_value = [] if case in ("missing", "wrong_account") else [order]
    b.fetch_orders_unified.return_value = [order] if case in ("collision", "wrong_account") else []
    if case == "store_down":
        b.fetch_orders_unified.side_effect = RuntimeError("private")
    if case == "no_access":
        with client.session_transaction() as session:
            session.update(user_id="different", user_role="seller")
    if case == "shipped":
        order.status, order.tracking_no, order.courier = OrderStatus.SHIPPED, "00123", "CJGLS"
    if case == "canceled":
        order.status = OrderStatus.CANCELED

    def fetch(**kwargs):
        assert kwargs["since"] == datetime(2026, 1, 3)
        assert kwargs["until"] == datetime(2026, 1, 4)
        if case == "changed":
            row["status"] = "canceled"
        if case == "expired":
            clock.time.return_value += 301
        if case == "concurrent" and a.fetch_orders_unified.call_count == 1:
            # Nested requests on one thread share Flask g and the in-flight counter guard.
            from concurrent.futures import ThreadPoolExecutor

            def another_request():
                return client.application.test_client().post(path, json={}).status_code

            with ThreadPoolExecutor(max_workers=1) as pool:
                assert pool.submit(another_request).result(timeout=10) == 409
        return a.fetch_orders_unified.return_value

    a.fetch_orders_unified.side_effect = fetch
    outcome = {"ok": True, "local_ok": False} if case == "approved" else {"tracking_unknown": True}
    with tc.claim_tracking(market, oid, result=outcome, identity={"account": owner, "box": "100"}):
        pass
    if case in ("legacy", "legacy_box"):
        field = "box" if cp else "account"
        tc.state_update(tc._key(market, oid), lambda cur: {k: v for k, v in cur.items() if k != field})
    if case == "interrupted":
        tc.state_update(tc._key(market, oid), lambda cur: {**cur, "state": "sending"})
    assert client.post(path, json={}).status_code in (403, 409)
    a.fetch_orders_unified.assert_not_called()
    clock.time.return_value += 601
    with tc.claim_tracking(market, oid) as blocked:
        assert blocked
    from src.services import perf_log
    before = perf_log.inflight()
    response = client.post(path, json={})
    assert perf_log.inflight() == before
    if case == "concurrent":
        a.fetch_orders_unified.assert_called_once()
        b.fetch_orders_unified.assert_called_once()
    assert "private" not in response.text
    if case == "no_access":
        assert response.status_code == 403
        a.fetch_orders_unified.assert_not_called()
    if case in ("ready", "concurrent", "coupang", "interrupted"):
        assert response.json["ok"]
        assert not tc.tracking_holds([(market, oid)])
    elif case == "shipped":
        assert response.json["ok"] and row["tracking_no"] == "00123" and row["status"] == "shipped"
    else:
        assert not response.json["ok"] and tc.tracking_holds([(market, oid)])
    a.update_tracking.assert_not_called()
    b.update_tracking.assert_not_called()


@pytest.mark.parametrize("mobile", [False, True])
@pytest.mark.parametrize("approved", [False, True])
def test_recheck_button_never_sends_tracking(console, tracking_state, page, mobile, approved):
    client, _ = console
    tc = tracking_state
    with tc.claim_tracking("smartstore", "02", identity={"account": "private-셰고가"},
                           result={"tracking_unknown": True}):
        pass
    tc.state_update(tc._key("smartstore", "02"), lambda cur: {**cur, "until": 1})
    if mobile:
        page.set_viewport_size({"width": 390, "height": 840})
    page.clock.install()
    load_orders(page, client.get("/seller/m?tab=orders" if mobile else "/seller/orders").text)
    page.evaluate("""approved => {
        window.reloads = 0;
        window.refreshOrders = () => window.reloads++;
        window.calls = [];
        window.fetch = async (url, init) => {
          window.calls.push([url, init.body]);
          if (approved) return {ok:true, json:async()=>({ok:true, message:"조회 완료"})};
          return {ok:false, json:async()=>({ok:false, error:"보류 유지"})};
        };
    }""", approved)
    button = page.locator("[data-tracking-recheck]")
    button.click()
    assert page.evaluate("calls") == [["/seller/orders/smartstore/02/tracking/recheck", "{}"]]
    page.clock.fast_forward(1500)
    assert page.evaluate("reloads") == int(approved)
    if approved:
        assert button.is_disabled()
    else:
        assert button.is_enabled() and page.get_by_text("보류 유지").is_visible()


@pytest.mark.parametrize("during", [False, True])
def test_shopify_store_switch_blocks_batch(console, monkeypatch, during):
    from src.markets.adapters.shopify import ShopifyAdapter
    client, db = console
    monkeypatch.delenv("ADAPTER_DRY_RUN", raising=False)
    db.rows.append(dict(db.rows[0], marketplace="shopify", order_id="42", items_json="[]"))
    query = MagicMock()
    monkeypatch.setattr(ShopifyAdapter, "graphql", query)
    current = MagicMock(side_effect=["shop-a", "shop-a" if during else "shop-b", "shop-b"])
    monkeypatch.setattr(accounts, "shopify_account", current)
    path = "/seller/orders/bulk/tracking"
    item = dict(order_id="42", marketplace="shopify", courier="CJ", tracking_no="0123456789")
    preview = client.post(path + "/preview", json={"items": [item]})
    assert preview.json["ok"] and "shop-a" not in preview.text
    response = client.post(path, json={"items": preview.json["items"]})
    if during:
        assert response.json["results"][0]["tracking_not_sent"]
    else:
        assert response.status_code == 409 and response.json["tracking_not_sent"]
    query.assert_not_called()


@pytest.mark.parametrize("path,width", [("/seller/orders", 1366), ("/seller/m?tab=orders", 390)])
def test_sync_refresh_preserves_work_started_during_delay(console, page, path, width):
    client, _ = console
    page.set_viewport_size({"width": width, "height": 844})
    page.clock.install()
    load_orders(page, client.get(path).text)
    assert page.locator("#orderRefreshNotice").is_hidden()
    page.evaluate("""() => {
        window.reloads = 0;
        window.refreshOrders = () => window.reloads++;
        window.showToast = () => {};
        window.fetch = async () => ({json:async()=>({ok:true,results:{coupang:{status:'ok'}}})});
        return syncNow();
    }""")
    if width == 390:
        page.evaluate("""() => {
            document.querySelector('#mobileTracking').showModal();
            document.querySelector('#mobileTracking input').value='001234';
        }""")
    else:
        page.locator(".order-row-chk").first.check()
    page.clock.fast_forward(4000)
    assert page.evaluate("reloads") == 0
    if width == 390:
        assert page.locator("#mobileTracking input").input_value() == "001234"
        page.evaluate("document.querySelector('#mobileTracking').close()")
        assert page.locator("#orderRefreshNotice").is_visible()
    else:
        assert page.locator(".order-row-chk").first.is_checked()
        page.locator(".order-row-chk").first.uncheck()
        assert page.locator("#orderRefreshNotice").is_visible()
        page.locator("#ordersSearch").fill("보존할 검색어")
        page.locator("#ordersSearch").blur()
        page.evaluate("autoRefreshOrders(false)")
        assert page.evaluate("reloads") == 0
        page.evaluate("document.querySelector('.od-find').reset()")
        page.evaluate("document.querySelector('#ordersStatus').selectedIndex=1")
        page.evaluate("autoRefreshOrders(false)")
        assert page.evaluate("reloads") == 0
        page.evaluate("document.querySelector('.od-find').reset()")
    page.evaluate("syncNow()")
    page.clock.fast_forward(4000)
    assert page.evaluate("reloads") == 1


@pytest.mark.parametrize("mobile", [False, True])
@pytest.mark.parametrize("busy", [False, True])
def test_saved_order_refresh_respects_next_task(console, page, mobile, busy):
    client, _ = console
    page.set_viewport_size({"width": 390 if mobile else 1366, "height": 844})
    page.clock.install()
    load_orders(page, client.get("/seller/m?tab=orders" if mobile else "/seller/orders").text)
    page.evaluate("""() => {
        window.calls = [];
        window.reloads = 0;
        window.refreshOrders = () => window.reloads++;
        window.fetch = async (url, opts) => {
            calls.push([url, opts.method]);
            return {ok:true, json:async()=>({ok:true, local_ok:true})};
        };
    }""")
    if mobile:
        page.locator('[data-endpoint="/seller/orders/smartstore/02/tracking"]').click()
        page.locator("#mobileTracking select").select_option("CJGLS")
        page.locator("#mobileTracking input").fill("0123456789")
        page.locator("#mobileTracking button[type=submit]").click()
        page.locator("#mobileTracking").wait_for(state="hidden")
        if busy:
            page.locator('[data-endpoint="/seller/orders/smartstore/03/tracking"]').click()
            page.locator("#mobileTracking input").fill("000456")
    else:
        assert page.evaluate("updateOrderStatus('coupang','00','shipped','')")
        if busy:
            page.locator('input[data-order-id="02"]').check()
    page.clock.fast_forward(1500)
    assert page.evaluate("reloads") == int(not busy)
    assert page.evaluate("calls") == [[
        "/seller/orders/smartstore/02/tracking" if mobile else "/seller/orders/coupang/00/status", "POST"
    ]]
    if busy:
        if mobile:
            assert page.locator("#mobileTracking input").input_value() == "000456"
            page.evaluate("document.querySelector('#mobileTracking').close()")
        else:
            assert page.locator('input[data-order-id="02"]').is_checked()
        assert page.locator("#orderRefreshNotice").is_visible()
        page.locator("#orderRefreshNotice button").click()
        assert page.evaluate("reloads") == 1 and page.evaluate("calls.length") == 1


@pytest.mark.parametrize("changed", [True, False])
def test_batch_refresh_only_discards_completed_selection(console, page, changed):
    client, _ = console
    page.clock.install()
    load_orders(page, client.get("/seller/orders").text)
    page.evaluate("""() => {
        window.reloads = 0;
        window.calls = [];
        window.refreshOrders = () => window.reloads++;
        window.fetch = async (url, opts) => {
            calls.push(url);
            const items = JSON.parse(opts.body).items;
            return {ok:true,json:async()=>({ok:true, success_count:items.length, failed_count:0, items:items.map(i=>({...i,store:"가게",preview_token:"batch"})), results:items.map(row=>({...row,ok:true,local_ok:true}))})};
        };
    }""")
    page.locator('input[data-order-id="02"]').check()
    page.locator("#bulkTrackingButton").click()
    page.locator("#btm-paste").fill("02,HANJIN,0123456780")
    page.locator("#bulkTrackingSaveButton").click()
    page.locator("#bulkTrackingSaveButton").click()
    page.clock.run_for(400)
    if changed:
        page.evaluate("""() => {
            document.querySelector('input[data-order-id="02"]').checked=false;
            document.querySelector('input[data-order-id="00"]').checked=true;
        }""")
    page.clock.run_for(1000)
    assert page.evaluate("calls") == ["/seller/orders/bulk/tracking/preview", "/seller/orders/bulk/tracking"]
    assert page.evaluate("reloads") == int(not changed)
    assert page.locator("#orderRefreshNotice").is_visible() == changed


def test_cost_result_does_not_close_next_order(console, page):
    client, _ = console
    page.clock.install()
    load_orders(page, client.get("/seller/orders").text)
    page.evaluate("""() => {
        window.reloads = 0;
        window.refreshOrders = () => window.reloads++;
        window.fetch = () => new Promise(resolve => {
            window.finishCost = () => resolve({ok:true,json:async()=>({ok:true})});
        });
        const buttons = document.querySelectorAll('[data-cost]');
        editOrderCost(buttons[0]);
        const form = document.querySelector('#order-cost-form');
        form.elements.cost.value='12000';
        form.requestSubmit();
        document.querySelector('#order-cost-dialog').close();
        editOrderCost(buttons[1]);
        form.elements.cost.value='31000';
        finishCost();
    }""")
    page.clock.fast_forward(2600)
    assert page.locator("#order-cost-dialog").is_visible()
    assert page.locator("#order-cost-form [name=cost]").input_value() == "31000"
    assert page.locator("#orderRefreshNotice").is_hidden() and page.evaluate("reloads") == 0


@pytest.mark.parametrize("outcome", ["saved", "unknown", "blocked", "rejected", "offline", "local_error", "conflict"])
def test_late_tracking_reply_stays_with_original_order(console, page, outcome):
    client, _ = console
    page.clock.install()
    load_orders(page, client.get("/seller/orders").text)
    page.add_script_tag(path="src/seller_console/static/seller.js")
    page.evaluate("""() => {
        window.calls = [];
        window.reloads = 0;
        window.refreshOrders = () => window.reloads++;
        window.fetch = (url, opts) => new Promise((resolve, reject) => {
            calls.push([url, JSON.parse(opts.body)]);
            window.reply = data => data === null ? reject(new TypeError("Failed to fetch")) :
              resolve({ok:data.ok, status:data.ok ? 200 : 409, json:async()=>data});
        });
        openTrackingModal("coupang", "00");
    }""")
    page.clock.run_for(600)
    page.evaluate("""() => {
        document.querySelector('#tm-courier').value='CJGLS';
        document.querySelector('#tm-tracking-no').value='000123';
        window.first = saveTracking();
        bootstrap.Modal.getInstance(document.querySelector('#trackingModal')).hide();
    }""")
    page.clock.run_for(600)
    page.evaluate("openTrackingModal('smartstore','02')")
    page.clock.run_for(600)
    page.locator("#tm-courier").fill("HANJIN")
    page.locator("#tm-tracking-no").fill("000456")
    assert "02" in page.locator("#trackingModal .modal-title").inner_text()
    assert page.locator("#trackingSaveButton").is_disabled()
    page.evaluate("saveTracking()")
    result = {
        "saved": dict(ok=True, local_ok=True),
        "unknown": dict(ok=False, tracking_unknown=True, error="첫 주문 결과 미확인"),
        "blocked": dict(ok=False, tracking_not_sent=True, error="첫 주문 전송 중단"),
        "rejected": dict(ok=False, error="첫 주문 거절"),
        "offline": None,
        "local_error": dict(ok=True, local_ok=False, error="첫 주문 저장 확인 필요"),
        "conflict": dict(ok=True, local_ok="false", error="잘못된 완료"),
    }[outcome]
    page.evaluate("data => {reply(data); return first}", result)
    page.clock.run_for(1500)
    assert page.locator("#trackingModal").is_visible() and page.evaluate("reloads") == 0
    assert page.locator("#trackingModalFeedback").is_hidden()
    assert page.locator("#tm-tracking-no").input_value() == "000456"
    assert page.locator("#tm-courier").input_value() == "HANJIN"
    assert page.locator("#trackingSaveButton").is_enabled()
    assert page.locator('[data-order-feedback="coupang::00"]').text_content().strip()
    assert not page.locator('[data-order-feedback="smartstore::02"]').text_content().strip()
    assert page.evaluate("calls") == [["/seller/orders/coupang/00/tracking",
                                        {"courier": "CJGLS", "tracking_no": "000123"}]]
    notice = page.locator(".pc-toast-msg", has_text="쿠팡 · 00 · ")
    assert notice.first.is_visible()
    if outcome == "conflict":
        assert "다시 보내기 전에" in notice.first.inner_text()
        assert "잘못된 완료" not in notice.first.inner_text()
    if outcome == "offline":
        assert "마켓에서 송장 등록 여부" in notice.first.inner_text()
        assert "다시 눌러" not in notice.first.inner_text()
    if outcome == "saved":
        page.evaluate("() => { window.second = saveTracking(); }")
        page.evaluate("() => { reply({ok:true,local_ok:true}); return second; }")
        page.clock.run_for(1500)
        assert page.locator("#trackingModal").is_hidden()
        assert page.evaluate("calls[1]") == ["/seller/orders/smartstore/02/tracking",
                                             {"courier": "HANJIN", "tracking_no": "000456"}]
        assert page.evaluate("reloads") == 1


def test_tracking_double_submit_and_same_number_on_another_market(console, page):
    client, _ = console
    page.clock.install()
    load_orders(page, client.get("/seller/orders").text)
    page.evaluate("""() => {
        window.calls = [];
        window.fetch = url => new Promise(resolve => {
            calls.push(url);
            window.finish = () => resolve({ok:false, status:409,
                json:async()=>({tracking_not_sent:true, error:"전송 전 차단"})});
        });
        openTrackingModal("coupang", "00");
    }""")
    page.clock.run_for(600)
    page.evaluate("""() => {
        document.querySelector("#tm-courier").value = "CJGLS";
        document.querySelector("#tm-tracking-no").value = "000123";
        window.first = saveTracking();
        saveTracking();
        openTrackingModal("coupang", "00");
    }""")
    assert page.locator("#tm-tracking-no").is_disabled()
    assert page.locator("#tm-tracking-no").input_value() == "000123"
    assert page.evaluate("calls") == ["/seller/orders/coupang/00/tracking"]
    page.evaluate("bootstrap.Modal.getInstance(document.querySelector('#trackingModal')).hide()")
    page.clock.run_for(600)
    page.evaluate("openTrackingModal('smartstore','00')")
    page.clock.run_for(600)
    page.evaluate("() => { finish(); return first; }")
    assert page.locator("#tm-marketplace").input_value() == "smartstore"
    assert page.locator("#trackingModalFeedback").is_hidden()
    assert page.locator("#trackingSaveButton").is_enabled()
    assert page.locator("#trackingSaveButton").inner_text() == "마켓에 송장 전송"

@pytest.mark.parametrize("outcome", ["preview", "offline", "saved", "unknown", "blocked", "lost"])
def test_late_bulk_tracking_reply(console, page, outcome):
    client, _ = console
    page.clock.install()
    load_orders(page, client.get("/seller/orders").text)
    page.add_script_tag(path="src/seller_console/static/seller.js")
    page.evaluate("""outcome => {
        window.sent = []; window.messages = []; window.reloads = 0;
        window.refreshOrders = () => reloads++;
        window.showGlobalToast = msg => messages.push(msg);
        window.fetch = (url, init) => {
            const items = JSON.parse(init.body).items;
            sent.push([url, items]);
            const preview = url.endsWith('/preview');
            const result = {ok:outcome !== 'blocked' || preview, json:async () => preview
                ? {ok:true, items:items.map(i=>({...i,store:"가게",preview_token:"batch"}))}
                : {ok:outcome !== 'blocked', success_count:items.length, failed_count:0,
                   ...(outcome === 'blocked' ? {error:'전송 중단', tracking_not_sent:true} : {}),
                   results:outcome === 'unknown' ? [] : items.map(i=>({...i,ok:true,local_ok:true}))}};
            if (preview && !['preview','offline'].includes(outcome)) return Promise.resolve(result);
            return new Promise((resolve,reject) => {
                window.reply = () => ['offline','lost'].includes(outcome) ? reject(new TypeError('Failed to fetch')) : resolve(result);
            });
        };
    }""", outcome)
    first = page.locator('.order-row-chk[data-order-id="00"]')
    first.check()
    page.evaluate("openBulkTrackingModal()")
    page.clock.run_for(600)
    paste = page.locator("#btm-paste")
    paste.fill("00,CJGLS,0123456789")
    preview_only = outcome in ("preview", "offline")
    if not preview_only:
        page.evaluate("saveBulkTracking()")
    page.evaluate("() => { saveBulkTracking(); saveBulkTracking(); }")
    page.evaluate("bootstrap.Modal.getInstance(document.querySelector('#bulkTrackingModal')).hide()")
    page.clock.run_for(600)
    if outcome != "preview":
        first.uncheck()
        page.locator('.order-row-chk[data-order-id="02"]').check()
    page.evaluate("openBulkTrackingModal()")
    page.clock.run_for(600)
    draft = "00,CJGLS,0123456789" if outcome == "preview" else "02,HANJIN,9876543210"
    paste.fill(draft)
    page.evaluate("() => { saveBulkTracking(); reply(); }")
    page.clock.run_for(2000)
    assert page.locator("#bulkTrackingModal").is_visible()
    assert paste.input_value() == draft
    assert not page.locator("#bulkTrackingPreview").inner_text()
    assert page.locator("#bulkTrackingModalFeedback").is_hidden()
    assert page.locator("#bulkTrackingSaveButton").is_enabled()
    assert page.evaluate("sent.length") == (1 if preview_only else 2)
    assert page.evaluate("reloads") == 0
    if not preview_only:
        assert "쿠팡 · 00" in page.evaluate("messages.at(-1)")
        if outcome == "lost":
            assert "마켓에서 송장 등록 여부" in page.evaluate("messages.at(-1)")
            assert "다시 눌러" not in page.evaluate("messages.at(-1)")
        assert page.locator('[data-order-feedback="coupang::00"]').text_content().strip()
        assert page.locator('[data-order-feedback="smartstore::02"]').is_hidden()


@pytest.mark.parametrize("case", ["conflict", "count", "flag", "missing", "unknown", "not_sent", "local", "partial"])
def test_bulk_tracking_receipt_consistency(console, page, case):
    client, _ = console
    page.clock.install()
    load_orders(page, client.get("/seller/orders").text)
    for oid in ("00", "02"):
        page.locator(f'.order-row-chk[data-order-id="{oid}"]').check()
    page.evaluate("openBulkTrackingModal()")
    page.clock.run_for(600)
    draft = "00,CJGLS,0123456789\n02,HANJIN,9876543210"
    paste = page.locator("#btm-paste")
    paste.fill(draft)
    page.evaluate("""async scenario => {
        window.sent = []; window.reloads = 0;
        window.refreshOrders = () => reloads++;
        window.showGlobalToast = m => window.message = m;
        window.fetch = async (url, init) => {
            sent.push(url);
            const items = JSON.parse(init.body).items;
            if (url.endsWith('/preview')) return {ok:true,json:async()=>({
                ok:true,items:items.map(i=>({...i,store:'가게',preview_token:'batch'}))})};
            const results = items.map(i=>({...i,ok:true,local_ok:true}));
            const data = {ok:true, success_count:2, failed_count:0, results};
            const last = results[1];
            if (scenario === 'conflict') data.ok = false;
            if (scenario === 'count') data.success_count = 1;
            if (scenario === 'flag') last.ok = 'false';
            if (scenario === 'missing') delete last.local_ok;
            if (scenario === 'unknown') last.tracking_unknown = true;
            if (scenario === 'not_sent') last.tracking_not_sent = true;
            if (scenario === 'local') last.local_ok = false;
            if (scenario === 'partial') {
                Object.assign(data,{ok:false,success_count:1,failed_count:1});
                Object.assign(last,{ok:false,local_ok:false,tracking_not_sent:true,error:'전송 전 차단'});
            }
            return {ok:true,json:async()=>data};
        };
        await saveBulkTracking();
        await saveBulkTracking();
    }""", case)
    page.clock.run_for(5000)
    first = page.locator('[data-order-feedback="coupang::00"]').text_content()
    second = page.locator('[data-order-feedback="smartstore::02"]').text_content()
    if case in ("local", "partial"):
        assert "저장 완료" in first
        assert ("동기화" if case == "local" else "전송 전 차단") in second
    else:
        assert page.locator("#bulkTrackingModal").is_visible()
        assert "마켓" in first and first == second and "완료" not in first
        assert paste.input_value() == draft and not page.locator("#bulkTrackingPreview").inner_text()
        assert page.locator("#bulkTrackingSaveButton").is_enabled()
    assert "등록 완료" not in page.evaluate("message")
    assert page.evaluate("reloads") == 0
    assert page.evaluate("sent") == ["/seller/orders/bulk/tracking/preview", "/seller/orders/bulk/tracking"]


def test_bulk_preview_must_match_draft(console, page):
    client, _ = console
    load_orders(page, client.get("/seller/orders").text)
    page.locator('.order-row-chk[data-order-id="00"]').check()
    page.evaluate("openBulkTrackingModal()")
    page.locator("#btm-paste").fill("00,CJGLS,0123456789")
    page.evaluate("""() => {
        window.sent = [];
        window.fetch = async (url, init) => {
            sent.push(url);
            const items = JSON.parse(init.body).items;
            Object.assign(items[0], {store:"가게", preview_token:"batch"});
            items[0][window.field] = ['store','courier','preview_token'].includes(window.field) ? ' ' : 'different';
            return {ok:true, json:async()=>({ok:true,items})};
        };
    }""")
    for field in ("order_id", "marketplace", "tracking_no", "preview_token", "store", "courier"):
        page.evaluate("field => { window.field = field; return saveBulkTracking(); }", field)
        assert not page.locator("#bulkTrackingPreview").inner_text()
        assert page.locator("#bulkTrackingModalFeedback").is_visible()
    assert page.evaluate("sent") == ["/seller/orders/bulk/tracking/preview"] * 6


def test_bulk_preview_timeout_and_inconsistent_receipt(console, page):
    client, _ = console
    page.clock.install()
    load_orders(page, client.get("/seller/orders").text)
    for oid in ("00", "02"):
        page.locator(f'.order-row-chk[data-order-id="{oid}"]').check()
    page.evaluate("openBulkTrackingModal()")
    page.clock.run_for(600)
    draft = "00,CJGLS,0123456789\n02,HANJIN,9876543210"
    paste = page.locator("#btm-paste")
    paste.fill(draft)
    page.evaluate("""() => {
        window.sent = [];
        window.fetch = async (url, init) => {
            sent.push(url);
            if (sent.length === 1) return new Promise((_, reject) =>
                init.signal?.addEventListener("abort", () => reject(new Error("timeout"))));
            const items = JSON.parse(init.body).items.map((item, i) =>
                ({...item, store:"가게", preview_token:sent.length === 2 ? String(i) : "same"}));
            return {ok:true, json:async()=>({ok:true, items})};
        };
        saveBulkTracking();
    }""")
    button = page.locator("#bulkTrackingSaveButton")
    assert button.is_disabled()
    page.clock.run_for(16000)
    assert button.is_enabled() and paste.input_value() == draft
    assert page.locator("#bulkTrackingModalFeedback").is_visible()
    assert page.evaluate("sent.length") == 1
    page.evaluate("saveBulkTracking()")
    assert not page.locator("#bulkTrackingPreview").inner_text()
    page.evaluate("saveBulkTracking()")
    assert "9876543210" in page.locator("#bulkTrackingPreview").inner_text()
    assert page.evaluate("sent") == ["/seller/orders/bulk/tracking/preview"] * 3


@pytest.mark.parametrize("case", ["changed", "cancel", "saved", "blocked", "wrong", "partial", "string", "count", "null", "summary"])
def test_bulk_status_confirm_is_bound_to_selection(console, page, case):
    client, _ = console
    page.clock.install()
    load_orders(page, client.get("/seller/orders").text)
    page.add_script_tag(path="src/seller_console/static/seller.js")
    page.evaluate("""() => {
        window.sent = []; window.messages = []; window.reloads = 0;
        window.refreshOrders = () => reloads++;
        window.showToast = window.showGlobalToast = msg => messages.push(msg);
        window.fetch = (url, init) => new Promise(resolve => {
            sent.push(JSON.parse(init.body));
            window.reply = data => resolve({ok: !data.error, json:async()=>data});
        });
        window.choose = id => document.querySelectorAll('.order-row-chk').forEach(
            c => c.checked = c.dataset.orderId === id);
        choose('00');
    }""")
    if case in ("changed", "cancel"):
        page.evaluate("bulkUpdateSelectedStatus('shipped')")
    else:
        page.evaluate("openBulkStatusModal()")
        page.clock.run_for(600)
        page.locator("#bsm-reason").fill("첫 주문")
        page.evaluate("submitBulkStatusChange()")
    page.clock.run_for(600)
    assert page.locator("#bulkActionConfirmModal").is_visible()
    if case == "cancel":
        page.evaluate("bootstrap.Modal.getInstance(document.querySelector('#bulkActionConfirmModal')).hide()")
        page.clock.run_for(600)
    if case in ("changed", "cancel"):
        if case == "changed":
            page.evaluate("choose('02')")
        page.evaluate("() => { confirmBulkAction(); }")
        assert page.evaluate("sent.length") == 0
        assert page.evaluate("messages.length") == (1 if case == "changed" else 0)
        assert case == "cancel" or "쿠팡 · 00" in page.evaluate("messages[0]")
        return
    page.evaluate("() => { window.done = confirmBulkAction(); confirmBulkAction(); }")
    page.clock.run_for(600)
    assert page.evaluate("sent[0].items") == [{"order_id": "00", "marketplace": "coupang"}]
    assert page.evaluate("sent[0].reason") == "첫 주문"
    page.evaluate("bootstrap.Modal.getInstance(document.querySelector('#bulkStatusModal')).hide()")
    page.clock.run_for(600)
    page.evaluate("() => { choose('02'); openBulkStatusModal(); }")
    page.clock.run_for(600)
    page.locator("#bsm-reason").fill("다음 주문 입력 중")
    page.evaluate("bulkUpdateSelectedStatus('shipped')")
    page.clock.run_for(600)
    assert "쿠팡 · 00" in page.evaluate("messages.at(-1)")
    result = dict(order_id="00", marketplace="coupang", ok=True)
    data = {
        "saved": dict(results=[result], success_count=1, failed_count=0, ok=True),
        "string": dict(results=[dict(result, ok="false")], success_count=1, failed_count=0, ok=True),
        "count": dict(results=[result], success_count=0, failed_count=1, ok=True),
        "null": dict(results=[None], success_count=1, failed_count=0, ok=True),
        "summary": dict(results=[result], success_count=1, failed_count=0, ok=False),
        "wrong": dict(results=[dict(result, marketplace="smartstore", order_id="02")],
                      success_count=1, failed_count=0, ok=True),
        "blocked": dict(error="첫 주문 처리 불가"),
        "partial": dict(ok=False, results=[dict(result, ok=False, error="상태 변경 불가")],
                        success_count=0, failed_count=1),
    }[case]
    page.evaluate("data => { reply(data); return done; }", data)
    page.clock.run_for(2000)
    assert page.locator("#bulkStatusModal").is_visible()
    assert page.locator("#bulkActionConfirmModal").is_hidden()
    assert page.locator("#bsm-reason").input_value() == "다음 주문 입력 중"
    assert page.locator("#bulkStatusModalFeedback").is_hidden()
    assert page.locator("#bulkStatusSaveButton").is_enabled()
    assert page.locator('[data-order-feedback="smartstore::02"]').is_hidden()
    assert "쿠팡 · 00" in page.evaluate("messages.at(-1)")
    if case == "saved":
        assert "1건 처리" in page.evaluate("messages.at(-1)")
    if case == "partial":
        assert "1건 상태 변경에 실패" in page.evaluate("messages.at(-1)")
    if case in ("wrong", "string", "count", "null", "summary"):
        assert "저장 결과를 확인하지 못했습니다" in page.evaluate("messages.at(-1)")
        assert page.locator('[data-order-feedback="coupang::00"]').is_hidden()
    assert page.evaluate("sent.length === 1 && reloads === 0")


@pytest.mark.parametrize("width", [1200, 390])
def test_order_notices_are_visible_on_the_real_page(console, page, width):
    """진짜 화면 순서(orders.js 다음 seller.js)로 실어도 안내가 눈에 보여야 한다."""
    client, _ = console

    def serve(route):
        path = route.request.url.removeprefix("https://kgp.test")
        if route.request.method != "GET" or not path.startswith("/"):
            route.abort()
            return
        answer = client.get(path)
        route.fulfill(status=answer.status_code, body=answer.data,
                      headers={"content-type": answer.headers.get("content-type", "text/html")})

    page.set_viewport_size({"width": width, "height": 900})
    page.route("**/*", serve)
    page.goto("https://kgp.test/seller/orders", wait_until="domcontentloaded")
    page.evaluate("""() => {
        window.choose = id => document.querySelectorAll('.order-row-chk').forEach(
            c => c.checked = c.dataset.orderId === id);
        choose('00'); bulkUpdateSelectedStatus('shipped'); choose('02'); confirmBulkAction();
    }""")
    notice = page.locator(".pc-toast-msg")
    notice.wait_for(state="visible", timeout=5000)
    assert "쿠팡 · 00" in notice.inner_text()
    box = notice.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= width and box["y"] >= 0
    page.evaluate("trackingToast('송장 안내', 'warning')")
    page.get_by_text("송장 안내").wait_for(state="visible", timeout=5000)


@pytest.mark.parametrize("offline", [False, True, "html"])
def test_mobile_tracking_pending_locks_draft(console, page, offline):
    client, _ = console
    page.set_viewport_size({"width": 390, "height": 844})
    load_orders(page, client.get("/seller/m?tab=orders").text)
    page.evaluate("""() => {
        window.sent = [];
        window.fetch = (url, opts) => new Promise((resolve, reject) => {
            sent.push([url, opts.method, JSON.parse(opts.body)]);
            window.reply = offline => offline === "html" ? resolve(new Response("<html>")) :
                offline ? reject(new Error("offline")) :
                resolve({ok:false, json:async()=>({ok:false, tracking_not_sent:true, error:"전송 전 차단"})});
        });
    }""")
    endpoint = "/seller/orders/smartstore/02/tracking"
    page.locator(f'[data-endpoint="{endpoint}"]').click()
    sheet = page.locator("#mobileTracking")
    courier, number = sheet.locator("select"), sheet.locator("input")
    courier.select_option("CJGLS")
    number.fill("0123456789")
    submit = sheet.locator("button[type=submit]")
    submit.click()
    assert courier.is_disabled() and number.is_disabled() and submit.is_disabled()
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    assert sheet.is_visible()
    sheet.locator("form").dispatch_event("submit")
    if offline:
        sheet.evaluate("dialog => dialog.close()")
    page.evaluate("offline => window.reply(offline)", offline)
    sheet.get_by_text("응답을 받지 못했어요" if offline else "전송 전 차단").wait_for()
    assert courier.is_enabled() and number.is_enabled() and submit.is_enabled()
    assert courier.input_value() == "CJGLS" and number.input_value() == "0123456789"
    if offline:
        assert submit.is_hidden()
        assert sheet.locator("[data-tracking-review]").get_attribute("href") == "/seller/orders?marketplace=smartstore&search=02"
        sheet.locator("form").dispatch_event("submit")
    else:
        assert submit.is_visible() and not page.locator("[data-tracking-review]").count()
    assert page.evaluate("sent") == [[endpoint, "POST", {"courier": "CJGLS", "tracking_no": "0123456789"}]]
    page.keyboard.press("Escape")
    sheet.wait_for(state="hidden")
    if offline:
        assert page.locator(f'[data-endpoint="{endpoint}"]').is_disabled()
        page.locator('[data-endpoint="/seller/orders/smartstore/03/tracking"]').click()
        assert submit.is_visible() and submit.is_enabled() and not number.input_value()
        assert not sheet.locator("[data-tracking-review]").count()


@pytest.mark.parametrize("receipt", [
    {"ok": True, "local_ok": True, "tracking_not_sent": True},
    {"ok": True, "local_ok": "false"},
    {"ok": True},
    {"ok": False, "tracking_unknown": True, "tracking_not_sent": True},
    None,
])
def test_mobile_invalid_tracking_receipt_links_only_submitted_order(console, page, receipt):
    client, _ = console
    page.set_viewport_size({"width": 390, "height": 844})
    page.clock.install()
    load_orders(page, client.get("/seller/m?tab=orders").text)
    page.evaluate("""receipt => {
        window.calls = [];
        window.reloads = 0;
        window.refreshOrders = () => window.reloads++;
        window.fetch = async url => {
            calls.push(url);
            return {ok:true, json:async()=>receipt};
        };
    }""", receipt)
    endpoint = "/seller/orders/smartstore/02/tracking"
    button = page.locator(f'[data-endpoint="{endpoint}"]')
    button.click()
    page.locator("#mobileTracking select").select_option("CJGLS")
    page.locator("#mobileTracking input").fill("0123456789")
    page.locator("#mobileTracking button[type=submit]").click()
    page.clock.fast_forward(5000)
    assert button.is_disabled() and "확인 필요" in button.inner_text()
    assert page.locator('[data-endpoint="/seller/orders/smartstore/03/tracking"]').is_enabled()
    link = page.locator("[data-tracking-review]")
    assert link.is_visible() and link.get_attribute("href") == "/seller/orders?marketplace=smartstore&search=02"
    assert page.evaluate("calls") == [endpoint] and page.evaluate("reloads") == 0


@pytest.mark.parametrize("outcome", ["offline", "html", "unknown", "blocked", "saved"])
def test_single_tracking_lock_blocks_prepared_batch(console, page, outcome):
    client, _ = console
    page.clock.install()
    load_orders(page, client.get("/seller/orders").text)
    page.locator('.order-row-chk[data-order-id="00"]').check()
    page.evaluate("""() => {
        window.sent = [];
        window.fetch = async (url, init) => {
            sent.push(url);
            if (url.endsWith("/preview")) {
                const items = JSON.parse(init.body).items.map(i=>({...i,store:"가게",preview_token:"batch"}));
                return {ok:true,json:async()=>({ok:true,items})};
            }
            return new Promise((resolve,reject) => {
                window.finish = result => result === "offline" ? reject(new Error("offline")) :
                    resolve(result === "html" ? new Response("<html>") : Response.json(result));
            });
        };
        openBulkTrackingModal();
    }""")
    page.clock.run_for(500)
    page.locator("#btm-paste").fill("00,CJGLS,0123456789")
    page.evaluate("saveBulkTracking()")
    page.evaluate("bootstrap.Modal.getInstance(document.querySelector('#bulkTrackingModal')).hide()")
    page.clock.run_for(500)
    page.evaluate("openTrackingModal('coupang','00')")
    page.clock.run_for(500)
    page.locator("#tm-courier").fill("CJGLS")
    page.locator("#tm-tracking-no").fill("0123456789")
    page.evaluate("() => { window.saving = saveTracking(); }")
    result = {"saved": {"ok": True, "local_ok": True},
              "blocked": {"ok": False, "tracking_not_sent": True, "error": "전송 전 차단"},
              "unknown": {"ok": False, "tracking_unknown": True, "error": "미확인"}}.get(outcome, outcome)
    page.evaluate("result => { finish(result); return saving; }", result)
    if outcome in ("offline", "html", "unknown"):
        assert page.locator("#trackingSaveButton").is_hidden()
        assert page.locator("#tm-tracking-no").input_value() == "0123456789"
        assert page.locator("#trackingModalFeedback a").get_attribute("href") == "/seller/orders?marketplace=coupang&search=00"
    if outcome == "blocked":
        assert page.locator("#trackingSaveButton").is_visible()
        page.evaluate("() => { window.retry = saveTracking(); }")
        assert page.evaluate("sent.length") == 3
        return
    page.evaluate("saveTracking()")
    page.evaluate("saveBulkTracking()")
    assert page.locator("#bulkTrackingModalFeedback a").get_attribute("href") == "/seller/orders?marketplace=coupang&search=00"
    assert page.evaluate("sent") == ["/seller/orders/bulk/tracking/preview", "/seller/orders/coupang/00/tracking"]


def test_bulk_tracking_pending_and_partial_lock_only_accepted_order(console, page):
    client, _ = console
    page.clock.install()
    load_orders(page, client.get("/seller/orders").text)
    for oid in ("00", "02"):
        page.locator(f'.order-row-chk[data-order-id="{oid}"]').check()
    page.evaluate("openBulkTrackingModal()")
    page.clock.run_for(500)
    page.locator("#btm-paste").fill("00,CJGLS,0123456789\n02,HANJIN,9876543210")
    page.evaluate("""async () => {
        window.sent = [];
        window.fetch = async (url, init) => {
            sent.push(url);
            const items = JSON.parse(init.body).items.map(i=>({...i,store:"가게",preview_token:"batch"}));
            if (url.endsWith("/preview")) return Response.json({ok:true,items});
            return new Promise(resolve => {
                window.finish = () => resolve(Response.json({ok:false,success_count:1,failed_count:1,
                    results:[{...items[0],ok:true,local_ok:true},{...items[1],ok:false,tracking_not_sent:true}]}));
            });
        };
        await saveBulkTracking();
        window.saving = saveBulkTracking();
        openTrackingModal("smartstore","02");
    }""")
    assert page.locator("#trackingModal").is_hidden()
    page.evaluate("() => {finish(); return saving;}")
    page.clock.run_for(500)
    page.evaluate("openTrackingModal('coupang','00')")
    assert page.locator("#trackingModal").is_hidden()
    page.evaluate("openTrackingModal('smartstore','02')")
    page.clock.run_for(500)
    assert page.locator("#trackingModal").is_visible()
    assert page.evaluate("sent") == ["/seller/orders/bulk/tracking/preview", "/seller/orders/bulk/tracking"]


@pytest.mark.parametrize("mode", ["paste", "direct", "selection", "edited", "unknown", "rejected", "hold"])
def test_review_unsent_tracking_uses_only_untouched_blocked_drafts(console, page, mode):
    client, _ = console
    page.clock.install()
    load_orders(page, client.get("/seller/orders").text)
    for oid in ("00", "02", "03"):
        page.locator(f'.order-row-chk[data-order-id="{oid}"]').check()
    page.evaluate("openBulkTrackingModal()")
    page.clock.run_for(500)
    paste = page.locator("#btm-paste")
    if mode == "direct":
        page.locator("#btm-courier").fill("CJGLS")
        for oid in ("00", "02", "03"):
            page.locator(f'.bulk-tracking-no[data-order-id="{oid}"]').fill("00012345" + oid)
    else:
        paste.fill("03,HANJIN,0001234503\n00,CJGLS,0001234500\n02,CJ대한통운,0001234502")
    page.evaluate("""async mode => {
        window.calls = [];
        window.fetch = async (url, init) => {
            const items = JSON.parse(init.body).items;
            calls.push({url,items});
            if (url.endsWith("/preview")) return Response.json({ok:true,items:items.map(i=>({
                ...i,store:"가게",courier:"CJGLS",preview_token:"token"+calls.length
            }))});
            return new Promise(resolve => {
                window.finish = () => resolve(Response.json({ok:false,success_count:1,failed_count:2,
                    results:items.map(i=>({...i,ok:i.order_id==="00",local_ok:i.order_id==="00",
                        tracking_unknown:i.order_id==="03" || (mode==="unknown" && i.order_id==="02"),
                        tracking_not_sent:mode!=="unknown" && mode!=="rejected" && i.order_id==="02"}))}));
            });
        };
        await saveBulkTracking();
        window.saving = saveBulkTracking();
    }""", mode)
    if mode == "edited":
        paste.fill("다음 입력")
    page.evaluate("() => { finish(); return saving; }")
    page.clock.run_for(500)
    review = page.locator("#reviewUnsentTracking")
    assert page.evaluate("calls.length") == 2
    if mode in ("unknown", "edited", "rejected"):
        assert not review.count()
        if mode == "edited":
            assert paste.input_value() == "다음 입력"
        return
    assert review.is_visible() and "1건" in review.inner_text()
    assert page.locator(".order-row-chk:checked").count() == 3
    if mode == "selection":
        page.locator('.order-row-chk[data-order-id="00"]').uncheck()
        assert not review.count() and page.evaluate("calls.length") == 2
        return
    if mode == "hold":
        page.locator('.order-row-chk[data-order-id="02"]').evaluate("box => box.dataset.trackingBlocked = '1'")
        review.click()
        assert page.locator("#bulkTrackingModal").is_hidden()
        assert page.locator(".order-row-chk:checked").count() == 3
        assert page.evaluate("calls.length") == 2
        return
    review.click()
    page.clock.run_for(500)
    assert page.locator(".order-row-chk:checked").get_attribute("data-order-id") == "02"
    assert page.locator("#bulkTrackingPreview").inner_text() == ""
    assert page.evaluate("calls.length") == 2
    page.evaluate("saveBulkTracking()")
    assert page.evaluate("calls[2]") == {
        "url": "/seller/orders/bulk/tracking/preview",
        "items": [{"marketplace": "smartstore", "order_id": "02", "tracking_no": "0001234502",
                   "courier": "CJGLS" if mode == "direct" else "CJ대한통운"}],
    }
    assert page.evaluate("calls.length") == 3


@pytest.mark.parametrize("outcome", ["saved", "rejected", "html", "mismatch", "unchanged_mismatch", "null_status", "empty_status", "offline"])
def test_late_single_status_reply_and_bulk_status_lock(console, page, outcome):
    client, _ = console
    page.clock.install()
    load_orders(page, client.get("/seller/orders").text)
    page.add_script_tag(path="src/seller_console/static/seller.js")
    page.evaluate("""() => {
        window.sent = []; window.messages = []; window.reloads = 0;
        window.refreshOrders = () => reloads++;
        window.showToast = window.showGlobalToast = (msg, tone) => messages.push([tone, msg]);
        window.fetch = (url, init) => new Promise((resolve, reject) => {
            sent.push({url, body: JSON.parse(init.body)});
            window.reply = kind => {
                if (kind === "offline") return reject(new TypeError("Failed to fetch"));
                if (kind === "html") return resolve(new Response("<html>bad</html>", {status: 200}));
                if (kind === "rejected") return resolve(Response.json({ok: false, error: "변경 거절"}, {status: 400}));
                if (kind === "mismatch") return resolve(Response.json({ok: true, status: "canceled"}));
                if (kind === "unchanged_mismatch") return resolve(Response.json({ok: true, status: "canceled", unchanged: true}));
                if (kind === "null_status") return resolve(Response.json({ok: true, status: null}));
                if (kind === "empty_status") return resolve(Response.json({ok: true, status: ""}));
                return resolve(Response.json({ok: true, status: "shipped", adapter: {applied: false, simulated: true}}));
            };
        });
        openStatusPrompt("coupang", "00", "preparing");
    }""")
    page.clock.run_for(500)
    assert "쿠팡 · 00" in page.locator("#statusModalLabel").inner_text()
    page.locator("#sm-next-status").select_option("shipped")
    page.locator("#sm-reason").fill("첫째 메모")
    page.evaluate("() => { window.saving = submitStatusChange(); }")
    assert page.locator("#sm-next-status").is_disabled()
    assert page.locator("#sm-reason").is_disabled()
    assert page.locator("#statusSaveButton").is_disabled()
    page.evaluate("""() => {
        openStatusPrompt("coupang", "00", "preparing");
        document.querySelector('.order-row-chk[data-order-id="00"]').checked = true;
        bulkUpdateSelectedStatus("shipped");
    }""")
    assert page.locator("#sm-reason").input_value() == "첫째 메모"
    assert page.locator("#bulkActionConfirmModal").is_hidden()
    assert len(page.evaluate("messages")) == 2
    page.evaluate("bootstrap.Modal.getInstance(document.querySelector('#statusModal')).hide()")
    page.clock.run_for(500)
    page.evaluate("openStatusPrompt('smartstore', '02', 'preparing')")
    page.clock.run_for(500)
    assert "스마트스토어 · 02" in page.locator("#statusModalLabel").inner_text()
    assert page.locator("#sm-next-status").is_enabled()
    assert page.locator("#sm-reason").is_enabled()
    assert page.locator("#statusSaveButton").is_disabled()
    assert "이전 주문 처리 중" in page.locator("#statusSaveButton").inner_text()
    page.locator("#sm-reason").fill("둘째 메모")
    page.evaluate("submitStatusChange()")
    assert page.evaluate("sent.length") == 1
    page.evaluate("kind => { reply(kind); return saving; }", outcome)
    page.clock.run_for(1500)
    assert page.locator("#statusModal").is_visible()
    assert page.locator("#statusModalFeedback").is_hidden()
    assert page.locator("#sm-reason").input_value() == "둘째 메모"
    assert page.locator("#statusSaveButton").is_enabled()
    assert page.locator("#statusSaveButton").inner_text().strip() == "저장"
    assert page.evaluate("sent.length") == 1 and page.evaluate("reloads") == 0
    row_fb = page.locator('[data-order-feedback="coupang::00"]').inner_text().strip()
    assert row_fb
    assert page.locator('[data-order-feedback="smartstore::02"]').is_hidden()
    chk_00 = page.locator('.order-row-chk[data-order-id="00"]')
    if outcome == "saved":
        assert chk_00.get_attribute("data-status") == "shipped"
        badge = page.locator('tr[data-order-row="coupang::00"] td[data-label="상태"] .pc-lc')
        assert badge.get_attribute("data-st") == "shipped"
        assert badge.get_attribute("data-step") == "4"
        assert "배송중" in badge.inner_text()
        assert "쿠팡 · 00" in page.evaluate("messages.at(-1)[1]")
    else:
        assert chk_00.get_attribute("data-status") == "preparing"
        if outcome in ("html", "mismatch", "unchanged_mismatch", "null_status", "empty_status"):
            assert "확인하지 못했어요" in row_fb
        # Reverse lock: bulk status in flight on order 02 blocks single status prompt for 02.
        page.evaluate("""() => {
            bootstrap.Modal.getInstance(document.querySelector('#statusModal')).hide();
            document.querySelectorAll('.order-row-chk').forEach(c => c.checked = c.dataset.orderId === '02');
            bulkUpdateSelectedStatus('shipped');
        }""")
        page.clock.run_for(500)
        page.evaluate("() => { window.bulkSaving = confirmBulkAction(); }")
        page.clock.run_for(500)
        page.evaluate("openStatusPrompt('smartstore', '02', 'preparing')")
        assert page.locator("#statusModal").is_hidden()
        assert "저장하고 있어요" in page.evaluate("messages.at(-1)[1]")
        page.evaluate("() => { reply('saved'); return bulkSaving; }")
        page.clock.run_for(500)


@pytest.mark.parametrize("mode", ["retry_failed", "manual_selection", "all_failed", "terminal_cancel"])
def test_partial_bulk_status_syncs_succeeded_rows_and_selects_failed_only(console, page, mode):
    client, _ = console
    page.clock.install()
    load_orders(page, client.get("/seller/orders").text)
    page.add_script_tag(path="src/seller_console/static/seller.js")
    target_status = "canceled" if mode == "terminal_cancel" else "shipped"
    for oid in ("00", "02", "03"):
        page.locator(f'.order-row-chk[data-order-id="{oid}"]').check()
    page.evaluate("""mode => {
        window.sent = []; window.reloads = 0; window.messages = [];
        window.refreshOrders = () => reloads++;
        window.showToast = window.showGlobalToast = (msg, tone) => messages.push([tone, msg]);
        window.fetch = async (url, init) => {
            const payload = JSON.parse(init.body);
            sent.push(payload);
            const results = payload.items.map(item => {
                const ok = mode !== "all_failed" && item.order_id !== "03";
                return ok
                    ? {order_id: item.order_id, marketplace: item.marketplace, ok: true, status: payload.next_status}
                    : {order_id: item.order_id, marketplace: item.marketplace, ok: false, error: "변경 불가", allowed: ["delivered", "returned", "exchanged"]};
            });
            const failed = results.filter(r => !r.ok).length;
            return Response.json({ok: failed === 0, success_count: results.length - failed, failed_count: failed, results});
        };
    }""", mode)
    page.evaluate("status => bulkUpdateSelectedStatus(status)", target_status)
    page.clock.run_for(500)
    page.evaluate("() => confirmBulkAction()")
    page.clock.run_for(1500)
    assert page.evaluate("sent.length") == 1 and page.evaluate("reloads") == 0
    if mode == "all_failed":
        assert page.locator("#selectFailedStatus").count() == 0
        assert page.locator('.order-row-chk[data-order-id="00"]').get_attribute("data-status") == "preparing"
        return
    for oid, market in (("00", "coupang"), ("02", "smartstore")):
        assert page.locator(f'.order-row-chk[data-order-id="{oid}"]').get_attribute("data-status") == target_status
        badge = page.locator(f'tr[data-order-row="{market}::{oid}"] td[data-label="상태"] .pc-lc')
        assert badge.get_attribute("data-st") == target_status
        if mode == "terminal_cancel":
            row = page.locator(f'tr[data-order-row="{market}::{oid}"]')
            assert "취소" in badge.inner_text()
            assert row.locator('[data-role="order-done"]').is_visible()
            assert row.locator('[data-role="order-source-alternative"]').count() == 0
            assert row.locator('.od-menu button[onclick*="openStatusPrompt("]').count() == 0
        else:
            assert "배송중" in badge.inner_text()
            alt = page.locator(f'tr[data-order-row="{market}::{oid}"] [data-role="order-source-alternative"]')
            assert alt.inner_text().strip() == "상태 관리"
    assert page.locator('.order-row-chk[data-order-id="03"]').get_attribute("data-status") == "preparing"
    assert "변경 불가" in page.locator('[data-order-feedback="smartstore::03"]').inner_text()
    btn = page.locator("#selectFailedStatus")
    assert btn.is_visible() and "실패 1건만 선택" in btn.inner_text()
    if mode == "manual_selection":
        page.locator('.order-row-chk[data-order-id="00"]').uncheck()
        assert page.locator("#selectFailedStatus").count() == 0
        return
    # Unrelated single-order status update must keep #selectFailedStatus intact while selection is unchanged.
    page.evaluate("""async () => {
        const origFetch = window.fetch;
        window.fetch = async () => Response.json({ok: true, status: "shipped", adapter: {applied: false, simulated: true}});
        await updateOrderStatus("coupang", "01", "shipped", "");
        window.fetch = origFetch;
    }""")
    assert page.locator('.order-row-chk[data-order-id="01"]').get_attribute("data-status") == "shipped"
    assert btn.is_visible() and "실패 1건만 선택" in btn.inner_text()
    btn.click()
    checked = page.evaluate("[...document.querySelectorAll('.order-row-chk:checked')].map(c => c.dataset.orderId)")
    assert checked == ["03"]
    assert page.locator("#bulkSelectionCount").inner_text().strip() == "1건 선택"
    assert page.locator("#selectFailedStatus").count() == 0


@pytest.mark.parametrize("bad_receipt", [
    {"ok": True, "status": "canceled", "unchanged": True},
    {"ok": True, "status": None},
    {"ok": True, "status": ""},
    {"ok": False, "unchanged": True},
])
def test_bulk_status_rejects_contradictory_receipts(console, page, bad_receipt):
    client, _ = console
    page.clock.install()
    load_orders(page, client.get("/seller/orders").text)
    page.add_script_tag(path="src/seller_console/static/seller.js")
    page.locator('.order-row-chk[data-order-id="00"]').check()
    page.evaluate("""receipt => {
        window.messages = [];
        window.showToast = window.showGlobalToast = (msg, tone) => messages.push([tone, msg]);
        window.fetch = async () => Response.json({
            ok: receipt.ok,
            success_count: receipt.ok ? 1 : 0,
            failed_count: receipt.ok ? 0 : 1,
            results: [{order_id: "00", marketplace: "coupang", ...receipt}],
        });
    }""", bad_receipt)
    page.evaluate("bulkUpdateSelectedStatus('shipped')")
    page.clock.run_for(500)
    page.evaluate("() => confirmBulkAction()")
    page.clock.run_for(500)
    assert page.locator('.order-row-chk[data-order-id="00"]').get_attribute("data-status") == "preparing"
    assert "확인하지 못했습니다" in page.evaluate("messages.at(-1)[1]")


def test_new_to_paid_status_sync_enables_inline_tracking_then_restores_status_manage(console, page):
    client, db = console
    db.rows[0]["status"] = "new"
    load_orders(page, client.get("/seller/orders").text)
    page.add_script_tag(path="src/seller_console/static/seller.js")
    row = page.locator('tr[data-order-row="coupang::00"]')
    alt = row.locator('[data-role="order-source-alternative"]')
    assert alt.inner_text().strip() == "상태 관리"
    page.evaluate("""async () => {
        window.fetch = async (url, init) => Response.json({ok: true, status: JSON.parse(init.body).next_status});
        await updateOrderStatus("coupang", "00", "paid", "");
    }""")
    assert alt.inner_text().strip() == "운송장 입력"
    assert "openTrackingModal(" in (alt.get_attribute("onclick") or "")
    page.evaluate("() => updateOrderStatus('coupang', '00', 'shipped', '')")
    assert alt.inner_text().strip() == "상태 관리"
    assert "openStatusPrompt(" in (alt.get_attribute("onclick") or "")


@pytest.mark.parametrize("bad_reply", [None, "html", "missing_bool", "http_500"])
def test_sourced_toggle_hides_duplicate_source_cta_across_cost_save(console, page, bad_reply):
    client, db = console
    db.rows[0]["source_url"] = "https://shop.example.com/item/1"
    load_orders(page, client.get("/seller/orders").text)
    page.add_style_tag(path="src/static/app.css")
    page.add_script_tag(path="src/seller_console/static/seller.js")
    row = page.locator('tr[data-order-row="coupang::00"]')
    inline_link = row.locator('[data-role="order-inline-source"]')
    alt_btn = row.locator('[data-role="order-source-alternative"]')
    toggle_btn = row.locator('[data-sourced]')
    assert inline_link.is_visible() and inline_link.get_attribute("href") == "https://shop.example.com/item/1"
    assert alt_btn.is_hidden()
    assert toggle_btn.get_attribute("data-sourced") == "0"
    page.evaluate("""bad => {
        window.alerts = 0; window.toasts = [];
        window.alert = () => alerts++;
        window.pcToast = (msg, tone) => toasts.push([tone, msg]);
        window.fetch = async (url) => {
            if (url.endsWith('/sourced')) {
                if (bad === "html") return new Response("<html>err</html>", {status: 200});
                if (bad === "missing_bool") return Response.json({ok: true, sourced: "yes"});
                if (bad === "http_500") return Response.json({ok: false, error: "server boom"}, {status: 500});
                window.__sourced = !window.__sourced;
                return Response.json({ok: true, sourced: window.__sourced});
            }
            return Response.json({ok: true});
        };
    }""", bad_reply)
    page.locator("button[popovertarget='od-actions-1']:not([popovertargetaction])").click()
    toggle_btn.click()
    page.wait_for_function("() => !document.querySelector('tr[data-order-row=\"coupang::00\"] [data-sourced]').disabled")
    assert page.evaluate("alerts") == 0
    if bad_reply is not None:
        assert toggle_btn.get_attribute("data-sourced") == "0"
        assert not toggle_btn.evaluate("el => el.classList.contains('is-done')")
        assert inline_link.is_visible() and alt_btn.is_hidden()
        assert page.evaluate("toasts.at(-1)[0]") == "danger"
        if bad_reply in ("html", "missing_bool"):
            assert "확인하지 못했어요" in page.evaluate("toasts.at(-1)[1]")
        else:
            assert "server boom" not in page.evaluate("toasts.at(-1)[1]")
        return
    assert toggle_btn.get_attribute("data-sourced") == "1"
    assert toggle_btn.evaluate("el => el.classList.contains('is-done') && !el.classList.contains('btn-success')")
    assert "소싱 주문 완료" in toggle_btn.inner_text()
    assert inline_link.is_hidden() and alt_btn.is_visible()

    # Save landed cost + new purchase URL on the already-sourced order: CTA must stay hidden.
    row.locator("button[onclick='editOrderCost(this)']").click()
    page.locator("#order-cost-dialog input[name='url']").fill("https://shop.example.com/item/2")
    page.locator("#order-cost-dialog input[name='cost']").fill("23000")
    page.locator("#order-cost-dialog [type='submit']").click()
    page.locator("#order-cost-dialog").wait_for(state="hidden")
    assert "원가 23,000원" in row.locator('[data-role="order-cost"]').inner_text()
    assert row.locator('[data-role="order-source-link"]').get_attribute("href") == "https://shop.example.com/item/2"
    assert inline_link.is_hidden() and alt_btn.is_visible()

    # Unmark sourced: duplicate-purchase guard lifts and restores CTA pointing at updated URL.
    page.locator("button[popovertarget='od-actions-1']:not([popovertargetaction])").click()
    toggle_btn.click()
    page.wait_for_function("() => !document.querySelector('tr[data-order-row=\"coupang::00\"] [data-sourced]').disabled")
    assert toggle_btn.get_attribute("data-sourced") == "0"
    assert not toggle_btn.evaluate("el => el.classList.contains('is-done') || el.classList.contains('btn-outline-success')")
    assert inline_link.is_visible() and inline_link.get_attribute("href") == "https://shop.example.com/item/2"
    assert alt_btn.is_hidden()
