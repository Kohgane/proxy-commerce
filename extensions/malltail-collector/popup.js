'use strict';
const statusLine = document.getElementById('status');
const results = document.getElementById('results');
const button = document.getElementById('refresh');
const changesBox = document.getElementById('changes');
const clearButton = document.getElementById('clear');
let shownTime;
let pendingTimer;
function show(data) {
  clearTimeout(pendingTimer);
  shownTime = data?.time;
  changesBox.hidden = true;
  results.replaceChildren();
  if (!data) { statusLine.textContent = '조회 중 또는 기록 없음'; return; }
  if (data.pending) {
    const remaining = Math.min(30000, data.time + 30000 - Date.now());
    const interrupted = () => { statusLine.textContent = '조회가 끝나지 않았습니다. 다시 조회하세요.'; };
    if (remaining > 0) {
      statusLine.textContent = '몰테일 목록 조회 중…';
      pendingTimer = setTimeout(interrupted, remaining);
    } else {
      interrupted();
    }
    return;
  }
  if (data.error) {
    statusLine.textContent = ({
      login:'몰테일 로그인 후 다시 조회하세요.',
      partial:'전체 건수를 대조하지 못했습니다. 몰테일에서 전체 목록을 확인하세요.',
      changed:'조회 중 배송 단계가 바뀌었습니다. 다시 조회하세요.',
      layout:'목록 형식을 확인할 수 없습니다. 몰테일에서 직접 확인하세요.'
    })[data.error] || '조회 실패 · 연결을 확인하세요.';
    return;
  }
  statusLine.textContent = new Date(data.time).toLocaleString('ko-KR') + ' 기준';
  if (data.baseline && data.domestic.length) {
    statusLine.textContent += ' · 비교할 이전 기록이 없어 국내배송중 전체를 확인해 주세요.';
  }
  const fresh = new Set(data.fresh);
  if (fresh.size) {
    changesBox.hidden = false;
    document.getElementById('count').textContent = '국내배송중 새로 확인 ' + fresh.size + '건';
  }
  for (const [label, refs] of [['국내배송중 · 송장 대조 필요',data.domestic],['출고완료 · 항공 선적 대기',data.waiting]]) {
    const heading = document.createElement('h2');
    heading.textContent = label + ' ' + refs.length + '건';
    const list = document.createElement('pre');
    if (refs === data.domestic && fresh.size) {
      const highlight = document.createElement('mark');
      highlight.textContent = refs.filter(ref => fresh.has(ref)).map(ref => '새로 확인  ' + ref).join('\n');
      list.append(highlight, '\n', refs.filter(ref => !fresh.has(ref)).join('\n'));
    } else {
      list.textContent = refs.join('\n');
    }
    results.append(heading, list);
  }
}
chrome.storage.onChanged.addListener((changes, area) => {
  if (area === 'session' && changes.snapshot) show(changes.snapshot.newValue);
});
chrome.storage.session.get('snapshot').then(({snapshot}) => show(snapshot));
button.onclick = async () => {
  button.disabled = true;
  show();
  try { show(await chrome.runtime.sendMessage('refresh')); }
  catch { show({error:'network'}); }
  finally { button.disabled = false; }
};
clearButton.onclick = async () => {
  clearButton.disabled = true;
  try {
    const ok = await chrome.runtime.sendMessage({type:'clearMarks', time:shownTime});
    if (!ok && !changesBox.hidden) statusLine.textContent = '조회가 끝난 뒤 다시 시도하세요.';
  } catch {
    statusLine.textContent = '표시를 지우지 못했습니다. 창을 다시 열어 주세요.';
  } finally { clearButton.disabled = false; }
};
