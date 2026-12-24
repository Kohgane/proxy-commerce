"""판매자 상품 목록 · 편집기 회귀. 마켓과 외부 저장소에 연결하지 않는다."""
import json
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlsplit, parse_qs

import pytest

from src.seller_console import collect_history_store as store

BASE = "/seller/collect/history"
TPL = Path("src/seller_console/templates")
HISTORY = (TPL / "collect_history.html").read_text(encoding="utf-8")


@pytest.fixture
def client(monkeypatch):
    from src.order_webhook import app
    monkeypatch.setattr(store, "_pg_backend", lambda: None)
    monkeypatch.setattr(store, "_in_memory", [])
    return app.test_client()


def seed(name, seller="default"):
    return store.append(source="manual", url="https://shop.test/" + name, title=name, seller_id=seller)


def test_rows_keep_filters_and_escape_search(client):
    seed("컵 & 받침")
    archived = seed("컵 & 받침 보관")
    store.update(archived, seller_id="default", status="archived")
    args = dict(status="archived", q="컵 & 받침", sort="oldest", per_page="20", page="3", reg="none")
    html = client.get(BASE, query_string=args).text
    url = json.loads(re.search(r"var BASE = (.+?);", html)[1])
    assert parse_qs(urlsplit(url).query) == {k: [v] for k, v in dict(args, fmt="rows").items() if k != "page"}
    partial = client.get(url + "&offset=0").text
    assert partial.count("data-item-id=") == 1 and archived in partial
    assert "if (!n) { loaded = total; return 0; }" in html


def test_rows_page_then_refresh_by_id_with_seller_scope(client):
    ids = [seed("가방" + str(i)) for i in range(23)]
    store.update(ids[-1], seller_id="default", status="archived")
    other = seed("다른 판매자", "someone")
    html = client.get(BASE + "?per_page=20").text
    assert 'data-total="22"' in html and "보관한 상품 보기" in html and ids[-1] not in html
    tail = client.get(BASE + "?fmt=rows&offset=20&per_page=20").text
    assert tail.count("data-item-id=") == 2
    store.update(ids[0], seller_id="default", title="수정한 이름")
    result = client.get(BASE + "?fmt=rows&ids=" + ",".join([ids[0], ids[-1], other])).text
    assert result.count("data-item-id=") == 1 and "수정한 이름" in result
    assert HISTORY.count("await refreshCollectRows(ids)") >= 4


def test_selection_after_loading_and_mobile_targets(client):
    seed("컵")
    html = client.get(BASE).text
    assert "rows.addEventListener('change'" in html and "all.indeterminate" in html
    assert html.index('id="excelExportBtn"') < html.index('id="chToolbar"')
    assert html.count('class="ch-check"') == 2
    assert "openItemDrawer(cur.id, cur.title" in html
    css = Path("src/static/app.css").read_text(encoding="utf-8")
    assert "position: fixed" in css.split(".ch-page .ch-toolbar:not([hidden]) {")[1].split("}")[0]
    assert "min-height: 2.75rem" in css.split(".ch-page .ch-check,")[1].split("}")[0]


def test_new_items_use_creation_cursor_not_first_displayed_item(client):
    seed("가")
    seed("나")
    latest = store.latest_created(seller_ids={"default"})
    html = client.get(BASE + "?sort=title").text
    assert f'data-newest="{latest}"' in html and "var bannerOnly = true;" in html
    assert "if (bannerOnly || editing()" in html and "지금 보기" in html
    assert "var bannerOnly = false;" in client.get(BASE).text


@pytest.mark.parametrize("key", ["attn", "rej", "left", "photo", "discarded", "hygiene"])
def test_filtered_empty_and_hidden_fields(client, key):
    value = "cleanup" if key == "hygiene" else "1"
    html = client.get(BASE, query_string={key: value}).text
    assert "조건에 맞는 상품이 없어요" in html and "필터 풀기" in html
    assert html.count(f'type="hidden" name="{key}" value="{value}"') == 2


def test_search_all_time(client):
    seed("오래된 가방")
    store._in_memory[0].update(collected_at="2020-01-01", last_action_at="2020-01-01")
    assert "오래된 가방" not in client.get(BASE).text
    html = client.get(BASE + "?days=7&q=가방").text
    assert "오래된 가방" in html and "1년" in html and "전체 기간" in html


PREVIEW = (TPL / "collect_preview.html").read_text(encoding="utf-8")


def test_edits_must_save_before_upload_and_notify_parent(client):
    iid = seed("수정 전")
    html = client.get("/seller/collect/preview/" + iid).text
    upload = html.split("async function runUpload(", 1)[1].split("function _markRegistered", 1)[0]
    guard = upload.index("previewDirty() && !(await saveEdits())")
    assert guard < upload.index("return;", guard) < upload.index("kgpUploadJob")
    assert "data.result?.succeeded > 0 || data.result?.queued > 0" in upload
    assert "kgp: 'item-updated', id: _ITEM_ID" in upload
    assert client.post(f"/seller/collect/preview/{iid}/save", json={"title": "수정 후"}).json["ok"]
    assert "수정 후" in client.get(BASE + "?fmt=rows&ids=" + iid).text


def test_dirty_drawer_guards_close_and_navigation():
    assert "preview-dirty" in PREVIEW and "beforeunload" in PREVIEW
    assert "e.source !== frame.contentWindow" in HISTORY
    assert all(label in HISTORY for label in ("저장하고 닫기", "저장 안 함", "계속 편집"))
    assert "!(await editor.saveEdits())) return" in HISTORY
    assert "savedProduct = snapshot" in PREVIEW and "if (previewDirty())" in PREVIEW


def test_desktop_edit_actions_and_adjacent_items():
    assert "이전 상품" in HISTORY and "다음 상품" in HISTORY
    assert "closeItemDrawer(link.dataset)" in HISTORY
    css = Path("src/static/app.css").read_text(encoding="utf-8")
    assert "position: sticky" in css.split(".kgp-editor-page .kgp-action-bar {")[1].split("}")[0]


MANUAL = (TPL / "manual_collect.html").read_text(encoding="utf-8")
_TX = re.compile(r"""\{\{ tx\('((?:[^'\\]|\\.)*)'((?:, \w+=(?:'[^']*'|"[^"]*")(?:\|safe)?)*)\) \}\}""")


def _ko_script(js: str) -> str:
    """템플릿의 스크립트 조각을 한국어 화면에 나가는 그대로 — `{{ tx('문장', 이름='값') }}` 자리에 문장을 넣는다(node로 돌리려고)."""
    def said(m):
        text = m.group(1)
        for name, a, b in re.findall(r""", (\w+)=(?:'([^']*)'|"([^"]*)")""", m.group(2)):
            text = text.replace("{%s}" % name, a or b)
        return text
    return _TX.sub(said, js)


def run_node(script):
    if not shutil.which("node"):
        pytest.skip("Node.js 필요")
    return json.loads(subprocess.check_output(["node", "-"], input=script.encode()))


def test_confirm_chain_waits_for_hidden_and_does_not_share_approval():
    seller = (TPL.parent / "static/seller.js").read_text(encoding="utf-8")
    js = seller[seller.index("function pcConfirm("):seller.index("function setButtonLoading(")]
    result = run_node(js + """
    const modal = new EventTarget(), ok = new EventTarget(), answers = [];
    modal.dataset = {};
    const event = name => modal.dispatchEvent(new Event(name + '.bs.modal'));
    const document = {getElementById: id => ({pcConfirmModal:modal, pcConfirmOk:ok})[id]};
    const bootstrap = {Modal:{getOrCreateInstance: () => ({
      show: () => event('shown'), hide: () => event('hide')
    })}};
    (async () => {
      const chain = pcConfirm('duplicate').then(async value => {
        answers.push(value);
        answers.push(await pcConfirm('warning'));
      });
      const concurrent = await pcConfirm('other');
      ok.dispatchEvent(new Event('click'));
      await Promise.resolve();
      const early = answers.length;
      event('hidden');
      await Promise.resolve();
      event('hide');
      ok.dispatchEvent(new Event('click'));
      event('hidden');
      await chain;
      console.log(JSON.stringify([concurrent, early, answers]));
    })();
    """)
    assert result == [False, 0, [True, False]]


def test_bulk_account_choices_and_manual_registration(client, monkeypatch):
    from src.seller_console import views
    seed("자전거")
    monkeypatch.setattr(views, "_market_rows", lambda rows: ([
        {"code": "coupang:one", "label": "첫 계정", "connected": True},
        {"code": "coupang:two", "label": "둘째 계정", "connected": False},
    ], {}))
    from unittest.mock import Mock
    from src.seller_console import market_credentials
    lookup = Mock(return_value={})
    monkeypatch.setattr(market_credentials, "connected_markets", lookup)
    page = client.get(BASE).text
    lookup.assert_not_called()
    assert 'id="bulkMarketOptions"' in page and "첫 계정" not in page
    html = client.get(BASE + "/upload-markets").json["html"]
    lookup.assert_called_once()
    lookup.side_effect = RuntimeError("unavailable")
    assert client.get(BASE + "/upload-markets").status_code == 503
    assert 'value="coupang:one"' in html and 'value="coupang:two"' not in html
    assert "둘째 계정" in html and "마켓 연동을 확인해 주세요" in html
    assert "default_margin_pct" in HISTORY and 'value="22"' not in HISTORY
    assert "save: true" in MANUAL and "data.item_id || data.id" in MANUAL
    send = MANUAL.split("function uploadProduct()", 1)[1]
    assert send.index("if (!currentItemId)") < send.index("item_id: currentItemId") < send.index("window.kgpUploadJob")


def test_retry_excludes_success_pending_skipped_and_unconfirmed():
    js = HISTORY[HISTORY.index("function failedMarkets("):HISTORY.index("async function runBulkUpload(")]
    assert run_node(js + """
    const lines = ['done','waiting','skipped','partial','failed'].map(state => ({state, market:state}));
    lines.push({market:'uncertain',state:'failed',unknown:true});
    const requested = lines.map(l => l.market);
    for (const market of requested) lines.push({market,state:'failed'});
    lines.push({market:'other',state:'failed'});
    console.log(JSON.stringify(failedMarkets({lines}, requested)));
    """) == ["failed"]
    assert "retry.get(chunk[0])" in HISTORY and "line.market_label" in HISTORY
    assert "실패한 것만 다시" in HISTORY and "고치기" in HISTORY


def bulk_upload_harness():
    js = HISTORY[HISTORY.index("async function openBulkUploadModal("):].split("</script>")[0]
    return js + """
    const assert = require('node:assert/strict'), sent = [], fields = {};
    function element() {
      const classes = new Set(['d-none']);
      return {style:{}, children:[], classList:{contains:k=>classes.has(k),
        add:k=>classes.add(k), remove:k=>classes.delete(k)},
        append(...xs){this.children.push(...xs)},replaceChildren(...xs){this.children=xs},
        contains(x){return this.children.includes(x)},scrollIntoView(){},setAttribute(){}};
    }
    const document = {createElement:element,getElementById:k=>fields[k] ||= element(),
      querySelectorAll:()=>[{value:'cp:a'},{value:'cp:b'}]};
    fields.bulkMargin = {value:'35',reportValidity:()=>true};
    function selectedItemIds(){return ['a','b','c','d','e']}
    function kgpMarketMessage(x){return x}
    function setButtonLoading(){}
    function pcToast(){}
    function kgpFriendlyError(e){throw e}
    async function refreshCollectRows(){}
    const line=(market,state)=>({market,state});
    const row=(id,lines,state='failed')=>({id,title:'상품'+id,lines,state,ok:state==='done'});
    function read(n){return typeof n==='string'?n:[n.textContent,...n.children.map(read)].join(' ')}
    """


@pytest.mark.parametrize("phase", ["post", "poll", "second"])
def test_bulk_auth_denial_stops_remaining_chunks(phase):
    shared = (TPL.parent / "static/seller.js").read_text(encoding="utf8")
    job = shared[shared.index("window.kgpUploadJob = async function"):].split("\n};", 1)[0] + "\n};"
    result = run_node(bulk_upload_harness() + "const phase=" + json.dumps(phase) + ";" + "const window = {};" + job + """
    const setTimeout = cb=>cb(), id='a'.repeat(32), url='/seller/collect/upload/job/'+id;
    selectedItemIds = () => Array.from({length:12}, (_,i)=>String(i+1));
    fields.bulkResume = {dataset:{scope:'seller-a'}};
    const receipts = new Set();
    window.kgpBulkResume = {
      prepare(){const key=sent.length?'b'.repeat(32):id; receipts.add(key);return key},
      discard(key){receipts.delete(key)}, clear(){receipts.clear()}, blocked(){return false}
    };
    const results = selectedItemIds().slice(0,5).map(k=>row(k,[line('cp:a','done'),line('cp:b','done')],'done'));
    async function fetch(path, opts) {
      assert.equal(opts.headers['X-Bulk-Scope'],'seller-a');
      if(opts.method==='POST'){
        sent.push(path);
        if(phase==='post'||sent.length>1) return {status:403};
        return {status:202,json:async()=>({job_id:id,poll:url})};
      }
      assert.equal(path,url);
      if(phase==='poll' && !opts.method) return {status:401};
      return {ok:true,status:200,json:async()=>({ok:true,total:5,state:'done',http_status:200,body:{ok:true,results}})};
    }
    (async()=>{
      await runBulkUpload();
      const box=fields.bulkUploadResult;
      assert.ok(read(box).includes(phase==='post'?'미전송 12개':'미전송 7개'));
      assert.doesNotMatch(read(box),/상품1/);
      assert.equal(/결과가 확인된 상품 5개/.test(read(box)),phase==='second');
      assert.equal(fields.bulkUploadConfirm.disabled,true);
      assert.equal(fields.bulkRetry.hidden,true);
      assert.deepEqual([...receipts],phase==='post'?[]:[id]);
      await runBulkUpload();
      if(phase==='poll'){
        assert.match(read(box),/결과만 다시 조회/);
        await box.children[2].onclick();
        assert.match(read(box),/완료 5 · 미전송 7/);
        assert.equal(receipts.size,0);
      } else assert.match(read(box),/페이지 새로고침/);
      console.log(JSON.stringify(sent.length));
    })();
    """)
    assert result == (2 if phase == "second" else 1)


def test_filled_buttons_look_locked_when_disabled():
    css = Path("src/static/app.css").read_text(encoding="utf8")
    for name in ("danger", "success", "warning", "info", "cta", "gold"):
        assert f".btn-{name}:disabled:not(.pc-btn-loading)" in css


def test_bulk_recheck_reads_job_without_resending():
    shared = (TPL.parent / "static/seller.js").read_text(encoding="utf8")
    job = shared[shared.index("window.kgpUploadJob = async function"):].split("\n};", 1)[0] + "\n};"
    result = run_node(bulk_upload_harness() + "const window = {};" + job + """
    const setTimeout = cb=>cb(), jobId='a'.repeat(32), url='/seller/collect/upload/job/'+jobId;
    fields.bulkResume = {dataset:{scope:'seller-a'}};
    let opened = 0;
    const bootstrap = {Modal:{getOrCreateInstance:()=>({show(){opened++}})}};
    const done = row('a',[line('cp:a','done'),line('cp:b','done')],'done');
    let gets = 0;
    async function fetch(path, opts) {
      assert.equal(opts.headers['X-Bulk-Scope'],'seller-a');
      if(opts.method==='POST'){
        sent.push(path);
        return {status:202,json:async()=>({job_id:jobId,poll:url})};
      }
      assert.equal(path,url);
      if(!opts.method) throw Error('connection lost');
      assert.equal(opts.method,'GET');
      gets++;
      if(gets===2) throw Error('offline');
      const status = gets===1 ? {state:'running',items:[done]} :
        {state:'done',http_status:200,body:{ok:true,results:[done,
          row('b',[line('cp:a','done'),line('cp:b','failed')],'partial'),
          row('c',[line('other','done')],'done')]}};
      return {ok:true,json:async()=>({ok:true,total:5,...status})};
    }
    (async()=>{
      await runBulkUpload();
      const box=fields.bulkUploadResult, lookup=()=>box.children[1].onclick();
      assert.equal(fields.bulkUploadConfirm.disabled,true);
      await openBulkUploadModal();
      assert.equal(opened,1);
      await runBulkUpload();
      assert.equal(sent.length,1);
      assert.equal(fields.bulkUploadConfirm.disabled,true);
      assert.match(read(box),/결과만 다시 조회/);
      await Promise.all([lookup(),lookup()]);
      assert.equal(gets,1);
      assert.match(read(box),/아직 처리 중/);
      assert.match(read(box),/완료 1 · 확인 필요 4/);
      await lookup();
      assert.match(read(box),/결과 조회에 실패/);
      assert.match(read(box),/완료 1 · 확인 필요 4/);
      await lookup();
      assert.match(read(box),/완료 1 · 일부 등록 1 · 확인 필요 3/);
      assert.doesNotMatch(read(box),/other|결과만 다시 조회/);
      assert.equal(fields.bulkRetry.hidden,false);
      assert.equal(fields.bulkUploadConfirm.disabled,false);
      console.log(JSON.stringify(sent));
    })();
    """)
    assert result == ["/seller/collect/bulk-upload"]


def test_bulk_retry_keeps_receipts_and_checks_product_and_market():
    result = run_node(bulk_upload_harness() + """
    const window = {async kgpUploadJob(body){
      sent.push([body.item_ids,body.markets,body.target_margin_pct]);
      if(sent.length===1) return {ok:true,results:[
        row('b',[line('cp:a','failed'),line('cp:b','waiting')]),
        row('a',[line('cp:a','done'),line('cp:b','failed')],'partial'),
        row('c',[line('cp:a','failed')]),row('c',[line('cp:a','failed')]),
        row('d',[line('foreign','failed')]),row('e',[line('cp:a','done')],'done')
      ]};
      if(sent.length===2) return {ok:true,results:[row('a',[line('cp:b','done')],'done')]};
      throw Error('lost');
    }};
    (async()=>{
      await runBulkUpload();
      assert.match(read(fields.bulkUploadResult),/전체 5개 · 일부 등록 1 · 실패 1 · 확인 필요 3/);
      assert.match(read(fields.bulkUploadResult),/상품e.*cp:b · 확인 필요/);
      fields.bulkMargin.value='50';
      const retry=fields.bulkRetry.onclick;
      await Promise.all([retry(),retry()]);
      const text=read(fields.bulkUploadResult);
      assert.match(text,/이번 재시도 2개 · 완료 1 · 확인 필요 1/);
      assert.match(text,/이전 등록 결과.*상품a.*cp:a · 완료.*상품b.*cp:b · 대기.*상품e/);
      assert.doesNotMatch(text,/foreign|실패/);
      assert.equal(fields.bulkRetry.hidden,true);
      console.log(JSON.stringify(sent.slice(1)));
    })();
    """)
    assert result == [[["a"], ["cp:b"], 35], [["b"], ["cp:a"], 35]]


def test_bulk_collect_chunks_by_products_not_lines():
    js = _ko_script(MANUAL[MANUAL.index("function collectionBlocks("):MANUAL.index("function extractProduct(")])
    result = run_node(js + r"""
    const raw = Array.from({length:12}, (_,i) => 'https://shop.test/'+i+'\n상품 제목 '+i).join('\n');
    const calls = [], progress = [];
    const box = {classList:{add(){}, remove(){}}, setAttribute(){}, set textContent(v){progress.push(v)}};
    const document = {getElementById: id => id === 'bulkUrls' ? {value:raw} : box};
    const fetch = async (url,opts) => {
      const {urls} = JSON.parse(opts.body);
      calls.push(urls);
      return {ok:true,json:async()=>({ok:true,results:urls.map(url=>({ok:false,url,error:'실패'}))})};
    };
    const escapeHtml=String, kgpFriendlyError=String, showToast=()=>{};
    bulkCollect().then(()=>console.log(JSON.stringify({calls,progress})));
    """)
    assert [len(call) for call in result["calls"]] == [5, 5, 2]
    assert result["calls"][0][0].endswith("상품 제목 0")
    assert "12 / 12" in result["progress"][-1]


def test_margin_preview_requires_costs_and_uses_price_engine(client, monkeypatch):
    from src import price
    from unittest.mock import Mock
    calc = Mock(wraps=price.net_margin_pct)
    monkeypatch.setattr(price, "net_margin_pct", calc)
    path = "/seller/collect/margin-preview"
    data = dict(cost=10000, sell=20000, ship=3000, fee=10)
    for key in ("ship", "fee", "cost", "sell"):
        result = client.post(path, json={**data, key: ""})
        assert result.status_code == 400 and "rate" not in result.json
    assert not calc.called
    result = client.post(path, json=data)
    assert result.json == {"ok": True, "profit": 5000, "rate": 25}
    assert calc.call_count == 1
    assert client.post(path, json={**data, "ship": 0, "fee": 0}).json["rate"] == 50
    assert "cost * 1.5" not in PREVIEW and "수수료·배송비를 알 수 없어요" in PREVIEW
    for key in ("mcFee", "mcShip"):
        assert "value=" not in PREVIEW.split(f'id="{key}"', 1)[1].split(">", 1)[0]


def test_option_and_market_errors_are_actionable():
    js = PREVIEW[PREVIEW.index("function kgpCpFail"):PREVIEW.index("async function kgpLoadCoupangOptions")]
    start = PREVIEW.index("function kgpRenderCoupangOptions")
    js += PREVIEW[start:PREVIEW.index("  let h =", start)] + "}"
    shared = Path("src/seller_console/static/seller.js").read_text(encoding="utf-8")
    js += shared[shared.index("function kgpMarketMessage"):shared.index("function kgpFriendlyError")]
    actual = run_node(js + """
    const body = {}, document = {getElementById: () => body}, kgpEscapeForHtml = String;
    kgpRenderCoupangOptions({meta_unavailable:true, fields:[]});
    console.log(JSON.stringify([body.innerHTML,kgpMarketMessage("MARKET_COMMISSION_PCT_SMARTSTORE")]));
    """)
    assert "옵션을 불러오지 못했어요" in actual[0] and "없습니다" not in actual[0]
    assert "수수료" in actual[1] and "MARKET_" not in actual[1]
    for word in ("큐에 적재됨", "큐적재", "오류코드:", "페이로드 보기", "현지화 타깃 언어(locale)", "⏳"):
        assert word not in MANUAL + PREVIEW + HISTORY


def test_explicit_refresh_skips_pg_cache_and_applies_filters_before_limit(monkeypatch):
    from contextlib import nullcontext
    from unittest.mock import Mock
    from src.db import collect_history_pg as pg
    cur = Mock()
    cur.fetchall.return_value = []
    monkeypatch.setattr(pg.pg, "query", lambda: nullcontext(cur))
    for _ in range(2):
        pg.list_items(seller_ids={"viewer"}, item_ids={"item"}, limit=1, lean=True, exclude_archived=True)
    assert cur.execute.call_count == 2
    sql, args = cur.execute.call_args.args
    assert sql.index("status IS DISTINCT FROM 'archived'") < sql.index("LIMIT")
    assert "id::text = ANY(%s)" in sql and ["item"] in args and ["viewer"] in args


def editor_upload_js():
    validation = PREVIEW[PREVIEW.index("let _pvPollNo"):PREVIEW.index("async function runPrevalidate")]
    start = PREVIEW.index("async function runUpload(")
    return validation + PREVIEW[start:PREVIEW.index("let _lastUploadOk", start)]


def test_editor_save_failure_blocks_upload_and_waiting_refreshes_parent():
    js = editor_upload_js()
    result = run_node(js + """
    const calls = [], _ITEM_ID = 'owned';
    let _validatedMarkets = ['shopify'];
    function getSelectedMarkets(){ return ['shopify']; }
    validationSelection = {margin:27, markets:JSON.stringify(getSelectedMarkets())};
    let allowSave = false;
    const document = {getElementById: () => ({value: '27'})}, location = {origin:'https://shop.test'};
    const parent = {postMessage: payload => calls.push(payload.kgp)};
    const window = {kgpUploadJob: async data => {
      calls.push(data.product.title);
      return {ok:true, result:{queued:1}};
    }};
    function previewDirty(){ return true; }
    async function saveEdits(){ calls.push('save'); return allowSave; }
    function buildProductData(){ return {title:'새 제목'}; }
    function goToStep(){}
    function renderUploadResults(){}
    (async () => {
      await runUpload(false);
      allowSave = true;
      await runUpload(false);  // 저장 실패 후 이전 검증으로 전송 금지
      _validatedMarkets = getSelectedMarkets();
      validationSelection = {margin:27, markets:JSON.stringify(getSelectedMarkets())};
      await runUpload(false);
      console.log(JSON.stringify(calls));
    })();
    """)
    assert result == ["save", "save", "새 제목", "item-updated"]


def test_upload_freezes_markets_during_save_and_scopes_confirmations():
    result = run_node(editor_upload_js() + """
    const calls = [], _ITEM_ID = 'owned', product = {title: '원본'};
    let _validatedMarkets = ['coupang:a'], resume;
    function getSelectedMarkets(){ return _validatedMarkets.slice(); }
    validationSelection = {margin:27, markets:JSON.stringify(getSelectedMarkets())};
    const document = {getElementById: () => ({value: '27'})};
    const window = {kgpUploadJob: async data => {
      calls.push([data.markets, data.product.title, data.confirm_duplicate,
                  data.confirm_warn, data.registration_checks]);
      if (calls.length === 1) return {needs_dup_confirm:true, registration_checks:{'coupang:a':'proof'}};
      if (calls.length === 2) return {needs_confirm:true};
      return {ok:false};
    }};
    function previewDirty(){ return !calls.length; }
    function saveEdits(){ return new Promise(resolve => {resume = resolve;}); }
    function buildProductData(){ return product; }
    function goToStep(){}
    function renderUploadResults(){}
    function kgpWarnConfirmText(){ return '금칙어'; }
    async function pcConfirm(){
      product.title = '다른 제목';
      await runUpload();
      return true;
    }
    (async () => {
      const first = runUpload();
      _validatedMarkets.push('smartstore:b');
      await runUpload();
      resume(true);
      await first;
      _validatedMarkets = ['smartstore:b'];
      validationSelection = {margin:27, markets:JSON.stringify(getSelectedMarkets())};
      await runUpload();
      console.log(JSON.stringify(calls));
    })();
    """)
    assert result == [
        [["coupang:a"], "원본", False, False, {}],
        [["coupang:a"], "원본", True, False, {"coupang:a": "proof"}],
        [["coupang:a"], "원본", True, True, {"coupang:a": "proof"}],
        [["smartstore:b"], "다른 제목", False, False, {}],
    ]


def test_late_validation_start_cannot_replace_upload_or_canceled_warning():
    js = PREVIEW[PREVIEW.index("async function runPrevalidate"):PREVIEW.index("// F48-c/d")]
    result = run_node(editor_upload_js() + js + """
    const steps = [], _ITEM_ID = 'owned';
    let _validatedMarkets = ['shopify'];
    const button = {value: '27'}, document = {getElementById: () => button};
    const window = {kgpUploadJob: async () => ({needs_confirm:true})};
    let finish;
    function fetch(){ return new Promise(resolve => {finish = resolve;}); }
    function getSelectedMarkets(){ return ['shopify']; }
    function previewDirty(){ return false; }
    function buildProductData(){ return {title:'상품'}; }
    function goToStep(step){ steps.push(step); }
    function renderPrevalidateResults(){ steps.push('late'); }
    function kgpWarnConfirmText(){ return '주의'; }
    async function pcConfirm(){ return false; }
    (async () => {
      const validation = runPrevalidate();
      await runUpload();
      finish({ok:true, text:async () => JSON.stringify({ok:true,job_id:'old'})});
      await validation;
      console.log(JSON.stringify([steps, uploadInFlight, button.disabled]));
    })();
    """)
    assert result == [["stepUploading", "stepSelect"], False, False]


def test_editor_rejects_changed_margin_or_market_at_each_validation_stage():
    js = PREVIEW[PREVIEW.index("async function runPrevalidate"):PREVIEW.index("// F48-c/d")]
    result = run_node(editor_upload_js() + js + """
    const _ITEM_ID = 'owned', sent = [], steps = [];
    const fields = {uploadMarginPct:{value:'25'}, btnConfirmUpload:{}, btnPrevalidate:{}, uploadProgressLabel:{}};
    const document = {getElementById: key => fields[key]};
    let _validatedMarkets = [], selected = ['coupang:a'], poll;
    const window = {kgpUploadJob: async data => {
      sent.push([data.target_margin_pct, data.markets]); return {ok:false};
    }};
    function getSelectedMarkets(){ return selected.slice(); }
    function buildProductData(){ return {}; }
    function previewDirty(){ return false; }
    function pcToast(){}
    function goToStep(step){ steps.push(step); }
    function renderUploadResults(){}
    function setTimeout(fn){ poll = fn; }
    function fetch(url){
      const body = url === '/poll' ? {ok:true,state:'done',results:[{market:selected[0],ok:true}]}
                                   : {ok:true,job_id:'test',poll:'/poll'};
      return Promise.resolve({ok:true,text:async () => JSON.stringify(body)});
    }
    function renderPrevalidateResults(results){
      _validatedMarkets = results.map(r => r.market);
      fields.btnConfirmUpload.disabled = !_validatedMarkets.length;
    }
    function blocked(){
      return !validationSelection && !_validatedMarkets.length && fields.btnConfirmUpload.disabled &&
        !fields.btnPrevalidate.disabled && steps.at(-1)==='stepSelect';
    }
    (async () => {
      const start = runPrevalidate();
      fields.uploadMarginPct.value='35';
      await start;
      const early = blocked();
      await runPrevalidate();
      selected = ['coupang:b'];
      await poll();
      const late = blocked();
      await runPrevalidate();
      await poll();
      fields.uploadMarginPct.value='40';
      await runUpload();
      const last = blocked();
      await runPrevalidate();
      await poll();
      await runUpload();
      console.log(JSON.stringify([early,late,last,sent]));
    })();
    """)
    assert result == [True, True, True, [[40, ["coupang:b"]]]]


def test_retry_uses_only_unique_failed_accounts_and_original_product():
    retry = PREVIEW[PREVIEW.index("function retryFailedUpload"):PREVIEW.index("// U2·U1b", PREVIEW.index("function retryFailedUpload"))]
    receipt = PREVIEW[PREVIEW.index("function sentPriceLine"):PREVIEW.index("// 드로어 백지")]
    result = run_node(editor_upload_js() + retry + receipt + """
    const sent = [], _ITEM_ID = 'owned', product = {title:'상품',price:100};
    const fields = {uploadMarginPct:{value:'27'}, uploadResults:{}};
    const document = {getElementById: k => fields[k] ||= {}, querySelectorAll:()=>[]};
    const window = {kgpUploadJob: async body => {
      sent.push([body.markets,body.target_margin_pct,body.product.price]);
      if (sent.length > 1) return {ok:true,result:{total:1,succeeded:0,failed:1,queued:0,
        results:[{market:'coupang:b',retryable:true}]}};
      return {ok:true,result:{results:[
        {market:'coupang:a',success:true,external_product_id:'4321'},
        {market:'coupang:b',retryable:true},{market:'coupang:b',retryable:true},
        {market:'shopify',queued:true,retryable:true},
        {market:'smartstore:a',error_code:'registration_unknown',retryable:true},
        {market:'smartstore:b',retryable:true},{market:'smartstore:b',success:true},
        {market:'other',retryable:true}
      ]}};
    }};
    const parent = window;
    let _validatedMarkets = ['coupang:a','coupang:b','shopify','smartstore:a','smartstore:b'], _lastUploadOk;
    function getSelectedMarkets(){return _validatedMarkets.slice();}
    validationSelection = {margin:27,markets:JSON.stringify(getSelectedMarkets())};
    function previewDirty(){return false;}
    function buildProductData(){return product;}
    function goToStep(step){if(step==='stepSelect') resetValidation(false);}
    function pcToast(){}
    function _markRegistered(){}
    function kgpEscapeForHtml(v){return v || '';}
    function _cpEsc(v){return v;}
    function kgpFriendlyError(err){throw err;}
    function kgpMarketMessage(v){return v;}
    function renderDetailLines(){return '';}
    function renderActionLink(){return '';}
    (async()=>{
      await runUpload();
      const button = fields.uploadResults.innerHTML.includes('실패 1개 마켓 재시도') &&
        fields.uploadResults.innerHTML.includes('재시도에서 제외했습니다');
      await runUpload();
      await Promise.all([retryFailedUpload(['other']),retryFailedUpload()]);
      const html = fields.uploadResults.innerHTML;
      const assert = require('node:assert/strict');
      assert.match(html, /이번 재시도 결과.*마켓 1개 · 실패 1/s);
      assert.match(html, /이전 등록 결과.*상품번호: 4321.*shopify — 등록 대기.*smartstore:a — 등록 결과 확인 필요/s);
      assert.equal(html.split('이전 등록 결과')[1].includes('coupang:b'),false);
      assert.deepEqual(_lastUploadOk,['coupang:a','smartstore:b']);
      assert.deepEqual(failedUpload.markets,['coupang:b']);
      const retained = failedUpload.retained;
      renderUploadResults({ok:false,error_code:'registration_unknown'},['coupang:b'],retained);
      assert.match(fields.uploadResults.innerHTML, /확인 필요.*이전 등록 결과.*4321/s);
      assert.doesNotMatch(fields.uploadResults.innerHTML, /retry-failed/);
      product.price = 200;
      await retryFailedUpload();
      product.price = 100;
      await retryFailedUpload();
      console.log(JSON.stringify([button,sent]));
    })();
    """)
    assert result == [True, [
        [["coupang:a", "coupang:b", "shopify", "smartstore:a", "smartstore:b"], 27, 100],
        [["coupang:b"], 27, 100],
    ]]
