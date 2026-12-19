"""판매자 등록 결과창의 실제 렌더 함수를 모의 응답으로 실행한다."""
from pathlib import Path
import shutil
import subprocess

import pytest


def test_market_receipt_prices_partial_and_no_duplicate_retry():
    if not shutil.which("node"):
        pytest.skip("Node.js 필요")
    root = Path("src/seller_console")
    tpl = (root / "templates/collect_preview.html").read_text(encoding="utf-8")
    js = tpl[tpl.index("function sentPriceLine"):].split("// 드로어 백지")[0]
    shared = (root / "static/seller.js").read_text(encoding="utf-8")
    esc = shared[shared.index("function kgpEscapeForHtml"):].split("function kgpFriendlyError")[0]
    harness = """
const assert = require('node:assert/strict');
let _lastUploadOk, marked;
const el = {}, document = {getElementById: () => el};
function _markRegistered(keys) {marked = keys;}
const part = {channel_product_no: '100', url:'https://smartstore.naver.com/shop/products/100',
              sent:{name:'의자 <img>', sale_price:240000}};
const r = {market:'smartstore:shop', success:true, split_products:[part,
           {channel_product_no:'200',url:'javascript:foo',sent:{name:'구성 2'}}],
           split_failures:['구성 3 등록 실패'], details:['구성 3 등록 실패 — 옵션명 확인 <img>'], price:{sell_krw:251570},retryable:true};
function show() {
  renderUploadResults({ok:true,result:{total:1,succeeded:1,failed:0,queued:0,results:[r]}});
  return el.innerHTML;
}
let h = show();
assert.match(h, /pc-badge-caution/);
assert.deepEqual(marked, ['smartstore:shop']);
for (const text of ['일부 등록','240,000원','판매가 기록 없음','구성 3 등록 실패 — 옵션명 확인','채널 상품번호 200',part.url])
  assert.ok(h.includes(text), text);
assert.doesNotMatch(h, /등록 성공|retry-failed|251,570|<img>|javascript:/);
r.split_failures = [];
assert.match(show(), /pc-badge-on[^>]*>등록 완료/);
r.split_products = [];
r.sent = {sale_price:300000,price_how:'option'};
assert.match(show(), /옵션 기준가.*300,000원/);
assert.match(sentPriceLine({items:2,sale_price:273200},'coupang:shop'), /최저 옵션가.*273,200원/);
assert.equal(sentPriceLine({},'coupang'), '');
"""
    subprocess.run(["node", "-"], input=(esc + js + harness).encode(), check=True)


def test_coupang_options_use_latest_margin_even_when_responses_arrive_in_reverse():
    if not shutil.which("node"):
        pytest.skip("Node.js 필요")
    tpl = Path("src/seller_console/templates/collect_preview.html").read_text(encoding="utf-8")
    js = tpl[tpl.index("async function kgpLoadCoupangOptions"):tpl.index("function kgpRenderCoupangOptions")]
    js += tpl[tpl.index("function _kgpMarginPct"):tpl.index("async function runPrevalidate")]
    harness = """
const assert = require('node:assert/strict');
const elements = {uploadMarginPct:{value:25}, coupangOptionsBody:{dataset:{}},btnCoupangOptions:{}};
const document = {getElementById:id=>elements[id]}, pending=[], shown=[];
function buildProductData(){return {skus:[{sell_price_krw:240000}]};}
function kgpRenderCoupangOptions(d){shown.push(d.margin);}
function fetch(url, opts){
  const pd = JSON.parse(opts.body).product;
  assert.equal(pd.skus[0].sell_price_krw,240000);
  return new Promise(resolve=>pending.push(()=>resolve({text:async()=>JSON.stringify({ok:true,margin:pd.target_margin_pct})})));
}
(async()=>{
  const old = kgpLoadCoupangOptions();
  elements.uploadMarginPct.value=35;
  const latest = kgpLoadCoupangOptions();
  pending[1](); await latest;
  pending[0](); await old;
  assert.deepEqual(shown,[35]);
  assert.equal(elements.btnCoupangOptions.disabled,false);
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
    subprocess.run(["node", "-"], input=(js + harness).encode(), check=True)
