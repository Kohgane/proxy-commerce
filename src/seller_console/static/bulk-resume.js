// 탭에는 작업 번호만 남긴다. 결과와 요청 범위는 소유자 확인을 거친 서버에서 읽는다.
(() => {
  const panel = document.getElementById('bulkResume');
  if (!panel?.dataset.scope) return;
  const key = 'kgp.bulk.v1.' + panel.dataset.scope;
  const read = document.getElementById('bulkResumeRead');
  const close = document.getElementById('bulkResumeClose');
  const status = document.getElementById('bulkResumeStatus');
  const list = document.getElementById('bulkResumeRows');
  const jobs = new Set();
  try {
    const saved = JSON.parse(sessionStorage.getItem(key));
    if (Array.isArray(saved)) {
      for (const id of saved) {
        if (typeof id === 'string' && /^[a-f0-9]{32}$/.test(id)) jobs.add(id);
      }
    }
  } catch { /* 저장소를 사용할 수 없는 브라우저에서는 현재 화면의 조회만 사용 */ }

  function clear() {
    jobs.clear();
    try { sessionStorage.removeItem(key); } catch {}
  }
  window.kgpBulkResume = {
    prepare() {
      const bytes = crypto.getRandomValues(new Uint8Array(16));
      const id = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
      this.track(id);
      return id;
    },
    track(id, previous) {
      if (previous) jobs.delete(previous);
      jobs.add(id);
      try { sessionStorage.setItem(key, JSON.stringify([...jobs])); }
      catch { pcToast('이 탭에서는 새로고침하면 등록 결과를 복구할 수 없습니다.', 'warning'); }
    },
    discard(id) {
      jobs.delete(id);
      if (!jobs.size) return clear();
      try { sessionStorage.setItem(key, JSON.stringify([...jobs])); } catch {}
    },
    clear,
    blocked() {
      if (panel.hidden) return false;
      panel.scrollIntoView({block:'center'});
      (close.hidden ? read : close).focus();
      pcToast('이전 일괄 등록 결과를 먼저 확인해 주세요.', 'warning');
      return true;
    }
  };
  if (!jobs.size) return;
  panel.hidden = false;
  status.textContent = '확인할 작업 ' + jobs.size + '건';
  close.onclick = () => {
    if (close.hidden || read.disabled) return;
    clear();
    panel.hidden = true;
    list.replaceChildren();
  };

  const labels = {done:'완료', partial:'일부 등록', failed:'실패', waiting:'대기', skipped:'건너뜀', unknown:'확인 필요'};
  async function lookup(id, counts) {
    const response = await fetch('/seller/collect/upload/job/' + id, {
      method:'GET', credentials:'same-origin', cache:'no-store', redirect:'error',
      signal:AbortSignal.timeout(15000)
    });
    if (response.status === 401 || response.status === 403) return 'denied';
    if (response.status === 404) return 'missing';
    if (!response.ok) throw new Error();
    const job = await response.json();
    const ids = job.item_ids, markets = job.markets;
    if (job.ok !== true || !['running','done','interrupted'].includes(job.state) ||
        !Array.isArray(ids) || !ids.length || ids.length !== job.total || new Set(ids).size !== ids.length ||
        !Array.isArray(markets) || !markets.length ||
        ![...ids, ...markets].every(x => typeof x === 'string' && x)) throw new Error();
    const data = job.state === 'done' && job.http_status === 200 && job.body?.ok === true
      ? job.body : {ok:true, results:job.items};
    for (const row of bulkReceiptRows(data, ids, markets)) {
      const item = document.createElement('li');
      item.className = 'list-group-item text-break';
      const state = row.lines?.some(l => l.unknown) || !Object.hasOwn(labels, row.state) ? 'unknown' : row.state;
      counts[state] = (counts[state] || 0) + 1;
      const title = document.createElement('strong');
      title.textContent = (labels[state] || labels.unknown) + ' · ' + (row.title || row.id);
      item.append(title);
      for (const line of row.lines || []) item.append(bulkReceiptLine(line, labels));
      if (!row.lines?.length) item.append(' · ' + kgpMarketMessage(row.error || '판매자센터에서 확인해 주세요.'));
      list.append(item);
    }
    return job.state;
  }

  read.onclick = async () => {
    if (read.disabled || panel.hidden) return;
    read.disabled = true;
    close.hidden = true;
    list.replaceChildren();
    let running = 0, failed = 0, missing = 0, interrupted = 0, n = 0;
    const counts = {};
    try {
      for (const id of jobs) {
        status.textContent = '조회 중 ' + (++n) + ' / ' + jobs.size;
        try {
          const state = await lookup(id, counts);
          if (state === 'denied') {
            list.replaceChildren();
            status.textContent = '로그인과 상품 조회 권한을 확인해 주세요.';
            return;
          }
          if (state === 'running') running++;
          if (state === 'missing') missing++;
          if (state === 'interrupted') interrupted++;
        } catch { failed++; }
      }
      const parts = ['작업 ' + jobs.size + '건'];
      for (const [state, count] of Object.entries(counts)) parts.push(labels[state] + ' ' + count);
      if (running) parts.push('처리 중 ' + running);
      if (failed) parts.push('조회 실패 ' + failed);
      if (missing) parts.push('기록 없음 ' + missing);
      if (interrupted) parts.push('중단 ' + interrupted);
      status.textContent = parts.join(' · ') + (running || failed ? ' — 잠시 후 다시 조회해 주세요.'
        : missing || interrupted || counts.unknown ? ' — 접수 여부가 불확실합니다. 재등록 전 판매자센터에서 확인해 주세요.' : '');
      close.hidden = !!(running || failed);
    } finally { read.disabled = false; }
  };
})();
