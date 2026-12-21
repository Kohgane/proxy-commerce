'use strict';
const statusLine = document.getElementById('status');
const results = document.getElementById('results');
const button = document.getElementById('refresh');
function show(data) {
  results.replaceChildren();
  if (!data) { statusLine.textContent = '조회 중 또는 기록 없음'; return; }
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
  for (const [label, refs] of [['국내배송중 · 송장 대조 필요',data.domestic],['출고완료 · 항공 선적 대기',data.waiting]]) {
    const heading = document.createElement('h2');
    heading.textContent = label + ' ' + refs.length + '건';
    const list = document.createElement('pre');
    list.textContent = refs.join('\n');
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
