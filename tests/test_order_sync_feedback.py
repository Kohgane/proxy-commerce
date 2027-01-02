"""Execute the actual browser sync handler against partial/error API receipts."""
import subprocess
from pathlib import Path


def test_sync_feedback_does_not_claim_partial_success():
    source = Path('src/seller_console/static/orders.js').read_text(encoding='utf-8')
    handler = source[source.index('async function syncNow()'):source.index('/** 운송장 모달 열기 */')]
    harness = r'''
const assert = require('node:assert/strict');
const vm = require('node:vm');
const cases = [
 [{ok:false,results:{coupang:{status:'partial'}}},true,0,true],
 [{ok:false,results:{coupang:{status:'fail'},smartstore:{status:'ok'}}},true,0,true],
 [{ok:true,results:{coupang:{status:'ok',fetched:3,protected:1}}},false,1],
 [{ok:true,results:{coupang:{status:'ok',fetched:2}}},false,1],
 [{ok:true,results:{coupang:{status:'fail',error:'조회 실패'},smartstore:{status:'ok',fetched:1}}},true,1],
 [{ok:false,results:{coupang:{status:'fail',error:'조회 실패'}}},true,0],
 [{ok:true,results:{}},true,0],
 [{ok:false,error:'로그인이 필요합니다.'},true,0],
];
(async () => {
 for (const [data,failed,refreshes,partial=false] of cases) {
  const notices=[]; const pause={replaceChildren:(msg,btn)=>pause.btn=btn}; const button={disabled:false}; let scheduled=0;
  const ctx={window:{},document:{getElementById:id=>id==='ordersSyncButton'?button:id==='orderAutoPause'?pause:null,createElement:()=>({})},
   fetch:async()=>({json:async()=>data}),showToast:(...x)=>notices.push(x),
   kt:(s,v)=>v?String(s).replace(/\{(\w+)\}/g,(m,k)=>(k in v)?v[k]:m):s,ktn:(s,n,v)=>ctx.kt(s,Object.assign({n:n},v)),
   setTimeout:()=>scheduled++,refreshOrders:()=>{}};
  vm.createContext(ctx);vm.runInContext(HANDLER,ctx);await ctx.syncNow();
  assert.equal(!!pause.btn,partial);
  if(partial) assert.equal(pause.btn.onclick,ctx.refreshOrders);
  assert.equal(notices.length,1);
  if (data.results?.coupang?.protected) assert.match(notices[0][0],/3건 중 기존 발송 유지 1건/);
  assert.equal(notices[0][1]==='danger',failed);
  assert.equal(notices[0][0].includes('동기화 완료'),!failed);
  assert.equal(scheduled,refreshes);assert.equal(button.disabled,false);
 }
})().catch(e=>{console.error(e);process.exit(1)});
'''
    import json
    subprocess.run(['node', '-e', 'const HANDLER='+json.dumps(handler)+';'+harness], check=True, timeout=10)
