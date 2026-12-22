// 탭에는 작업 번호와 선택 수만 남긴다. 상품별 정보는 소유자 확인 후 서버에서 읽는다.
(() => {
  const panel = document.getElementById('bulkResume');
  if (!panel?.dataset.scope) return;
  const key = 'kgp.bulk.v1.' + panel.dataset.scope;
  const read = document.getElementById('bulkResumeRead');
  const close = document.getElementById('bulkResumeClose');
  const forceNote = document.getElementById('bulkResumeForceNote');
  const forceClose = document.getElementById('bulkResumeForceClose');
  const loginLink = document.getElementById('bulkResumeLogin');
  const status = document.getElementById('bulkResumeStatus');
  const gap = document.getElementById('bulkResumeGap');
  const list = document.getElementById('bulkResumeRows');
  const missingItems = document.getElementById('bulkResumeMissing');
  const tools = document.getElementById('bulkResumeTools');
  const search = document.getElementById('bulkResumeSearch');
  const filter = document.getElementById('bulkResumeFilter');
  const count = document.getElementById('bulkResumeCount');
  const reset = document.getElementById('bulkResumeReset');
  const jobs = new Set();
  const FORCE_CLOSE_AFTER = 2;
  let selected = null;
  let failedAttempts = 0;
  let lastFailedJobs = 0;
  let lastMismatch = false;
  try {
    const saved = JSON.parse(sessionStorage.getItem(key));
    const ids = Array.isArray(saved) ? saved : saved?.jobs;
    if (Array.isArray(ids)) {
      if (Number.isSafeInteger(saved.selected) && saved.selected > 0) selected = saved.selected;
      for (const id of ids) {
        if (typeof id === 'string' && /^[a-f0-9]{32}$/.test(id)) jobs.add(id);
      }
    }
  } catch { /* 저장소를 사용할 수 없는 브라우저에서는 현재 화면의 조회만 사용 */ }

  function hideRecoveryActions() {
    if (forceNote) { forceNote.hidden = true; forceNote.textContent = ''; }
    if (forceClose) forceClose.hidden = true;
    if (loginLink) loginLink.hidden = true;
  }
  function clear() {
    jobs.clear();
    selected = null;
    failedAttempts = 0;
    lastFailedJobs = 0;
    lastMismatch = false;
    hideRecoveryActions();
    try { sessionStorage.removeItem(key); } catch {}
  }
  function save() {
    try { sessionStorage.setItem(key, JSON.stringify({jobs:[...jobs], selected})); }
    catch { pcToast('이 탭에서는 새로고침하면 등록 결과를 복구할 수 없습니다.', 'warning'); }
  }
  window.kgpBulkResume = {
    prepare(total) {
      selected = total;
      const bytes = crypto.getRandomValues(new Uint8Array(16));
      const id = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
      this.track(id);
      return id;
    },
    track(id, previous) {
      if (previous) jobs.delete(previous);
      jobs.add(id);
      save();
    },
    discard(id) {
      jobs.delete(id);
      if (!jobs.size) return clear();
      save();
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
  status.textContent = (selected ? '선택 ' + selected + '개 · ' : '') + '확인할 작업 ' + jobs.size + '건';
  async function confirmSafe(message, options) {
    if (typeof pcConfirm !== 'function') {
      if (typeof pcToast === 'function') pcToast('확인창을 열 수 없어 기록을 닫지 않았습니다. 화면을 새로고침해 주세요.', 'warning');
      return false;
    }
    try {
      return (await pcConfirm(message, options)) === true;
    } catch {
      if (typeof pcToast === 'function') pcToast('확인창을 열 수 없어 기록을 닫지 않았습니다. 화면을 새로고침해 주세요.', 'warning');
      return false;
    }
  }
  close.onclick = async () => {
    if (close.hidden || read.disabled) return;
    if (!gap.hidden) {
      read.disabled = close.disabled = true;
      if (forceClose) forceClose.disabled = true;
      try {
        if (!await confirmSafe('접수 내역과 선택 수가 다릅니다. 닫으면 이 탭의 조회 기록이 지워집니다. 판매자센터에서 등록 여부를 확인하셨나요?')) return;
      } finally {
        read.disabled = close.disabled = false;
        if (forceClose) forceClose.disabled = false;
      }
    }
    clear();
    panel.hidden = true;
    clearRows(true);
  };
  if (forceClose) {
    forceClose.onclick = async () => {
      if (forceClose.hidden || read.disabled) return;
      read.disabled = close.disabled = forceClose.disabled = true;
      try {
        const msg = '조회 실패 작업 ' + lastFailedJobs + '건의 결과를 끝내 확인하지 못했습니다.'
          + (lastMismatch ? '\n접수 내역과 선택 수도 일치하지 않습니다.' : '')
          + '\n닫으면 이 탭의 조회 기록만 지워지며 자동 재전송은 하지 않습니다. 판매자센터에서 등록 여부를 확인하셨나요?';
        if (!await confirmSafe(msg, {title:'조회 불가 기록 닫기', confirmLabel:'확인 후 닫기', cancelLabel:'취소', danger:true})) return;
      } finally {
        read.disabled = close.disabled = forceClose.disabled = false;
      }
      clear();
      panel.hidden = true;
      clearRows(true);
    };
  }

  function clearRows(resetFilters) {
    list.replaceChildren();
    missingItems.hidden = true;
    missingItems.open = false;
    missingItems.querySelector('ul').replaceChildren();
    tools.hidden = true;
    count.textContent = '';
    if (resetFilters) {
      search.value = '';
      filter.value = 'all';
    }
  }

  function applyFilters() {
    const query = search.value.trim().toLowerCase();
    const mode = filter.value;
    let shown = 0;
    for (const item of list.children) {
      const state = item.dataset.state;
      const matches = mode === 'all' || mode === state ||
        (mode === 'problem' && (state === 'failed' || state === 'partial'));
      item.hidden = !matches || !item.dataset.search.includes(query);
      if (!item.hidden) shown++;
    }
    reset.hidden = !search.value && mode === 'all';
    count.textContent = shown ? '전체 ' + list.children.length + '개 중 ' + shown + '개 표시'
      : '조건에 맞는 상품이 없습니다.';
  }
  search.oninput = filter.onchange = applyFilters;
  reset.onclick = () => {
    search.value = '';
    filter.value = 'all';
    applyFilters();
    search.focus();
  };

  const labels = {done:'완료', partial:'일부 등록', failed:'실패', waiting:'대기', skipped:'건너뜀', unknown:'확인 필요'};
  async function lookup(id, products, selections) {
    const response = await fetch('/seller/collect/upload/job/' + id, {
      headers:{'X-Bulk-Scope':panel.dataset.scope},
      method:'GET', credentials:'same-origin', cache:'no-store', redirect:'error',
      signal:AbortSignal.timeout(15000)
    });
    if (response.status === 401 || response.status === 403) return 'denied';
    if (response.status === 404) return 'missing';
    if (!response.ok) throw new Error();
    const job = await response.json();
    const knownRunning = job?.state === 'running';
    const ids = job?.item_ids, markets = job?.markets;
    const valid = job?.ok === true && ['running','done','interrupted'].includes(job.state) &&
        Array.isArray(ids) && ids.length > 0 && ids.length === job.total && new Set(ids).size === ids.length &&
        Array.isArray(markets) && markets.length > 0 &&
        [...ids, ...markets].every(x => typeof x === 'string' && x);
    if (!valid) {
      if (knownRunning) return 'running_invalid';
      throw new Error();
    }
    const data = job.state === 'done' && job.http_status === 200 && job.body?.ok === true
      ? job.body : {ok:true, results:job.items};
    for (const row of bulkReceiptRows(data, ids, markets)) {
      products.set(row.id, products.has(row.id)
        ? {id:row.id, state:'unknown', error:'여러 작업에 포함된 상품입니다. 판매자센터에서 확인해 주세요.'}
        : row);
    }
    if (job.selection_ids != null) selections.push(job.selection_ids);
    return job.state;
  }

  function showMissing(products, selections) {
    if (selections.length !== 1) return;
    const ids = selections[0];
    if (!Array.isArray(ids) || ids.length !== selected || ids.length > 1000 ||
        !ids.every(id => typeof id === 'string' && id.trim() && id.length <= 128)) return;
    const chosen = new Set(ids);
    if (chosen.size !== selected || [...products.keys()].some(id => !chosen.has(id))) return;
    const titles = new Map(Array.from(document.querySelectorAll('.row-chk[data-title]'),
      input => [input.value, input.dataset.title]));
    const rows = missingItems.querySelector('ul');
    for (const id of ids) {
      if (products.has(id)) continue;
      const item = document.createElement('li');
      item.className = 'list-group-item text-break';
      item.textContent = [titles.get(id), '상품 ID ' + id].filter(Boolean).join(' · ');
      rows.append(item);
    }
    missingItems.hidden = !rows.children.length;
  }

  function showProducts(products, counts) {
    for (const row of products.values()) {
      const item = document.createElement('li');
      item.className = 'list-group-item text-break';
      const state = row.lines?.some(l => l.unknown) || !Object.hasOwn(labels, row.state) ? 'unknown' : row.state;
      item.dataset.state = state;
      item.dataset.search = [row.title, row.id, ...(row.lines || []).flatMap(line =>
        [line.market, line.market_label])].join(' ').toLowerCase();
      counts[state] = (counts[state] || 0) + 1;
      const title = document.createElement('strong');
      title.textContent = (labels[state] || labels.unknown) + ' · ' + (row.title || row.id);
      item.append(title);
      for (const line of row.lines || []) item.append(bulkReceiptLine(line, labels));
      if (!row.lines?.length) item.append(' · ' + kgpMarketMessage(row.error || '판매자센터에서 확인해 주세요.'));
      list.append(item);
    }
  }

  read.onclick = async () => {
    if (read.disabled || panel.hidden) return;
    read.disabled = true;
    close.hidden = true;
    hideRecoveryActions();
    gap.hidden = true;
    gap.textContent = '';
    clearRows(false);
    const products = new Map();
    const selections = [];
    let running = 0, failed = 0, missing = 0, interrupted = 0, n = 0;
    const counts = {};
    try {
      for (const id of jobs) {
        status.textContent = '조회 중 ' + (++n) + ' / ' + jobs.size;
        try {
          const state = await lookup(id, products, selections);
          if (state === 'denied') {
            failedAttempts = 0;
            lastFailedJobs = 0;
            lastMismatch = false;
            clearRows(true);
            status.textContent = '로그인과 상품 조회 권한을 확인해 주세요. 같은 계정으로 다시 로그인한 뒤 조회하면 이 탭의 기록이 유지됩니다. 다른 계정으로 바꿨다면 화면을 새로고침해 주세요.';
            if (loginLink) loginLink.hidden = false;
            return;
          }
          if (state === 'running') running++;
          if (state === 'running_invalid') { running++; failed++; }
          if (state === 'missing') missing++;
          if (state === 'interrupted') interrupted++;
        } catch { failed++; }
      }
      showProducts(products, counts);
      if (products.size) {
        tools.hidden = false;
        applyFilters();
      }
      const parts = selected ? ['선택 ' + selected + '개'] : ['선택 수 기록 없음'];
      parts.push('접수 확인 ' + products.size + '개');
      lastMismatch = !!(selected && selected !== products.size);
      if (lastMismatch) {
        gap.hidden = false;
        if (selected > products.size) showMissing(products, selections);
        gap.textContent = selected > products.size
          ? (selected - products.size) + '개는 접수 여부를 확인하지 못했습니다. 다시 등록하기 전에 판매자센터에서 확인해 주세요.'
          : '선택 수보다 접수 기록이 많습니다. 판매자센터에서 확인해 주세요.';
      }
      for (const [state, count] of Object.entries(counts)) parts.push(labels[state] + ' ' + count);
      if (running) parts.push('처리 중인 작업 ' + running + '건');
      if (failed) parts.push('조회 실패 작업 ' + failed + '건');
      if (missing) parts.push('기록 없는 작업 ' + missing + '건');
      if (interrupted) parts.push('중단된 작업 ' + interrupted + '건');
      if (failed && !running) {
        failedAttempts++;
        lastFailedJobs = failed;
      } else {
        failedAttempts = 0;
        lastFailedJobs = 0;
      }
      const canForceClose = !!(failed && !running && failedAttempts >= FORCE_CLOSE_AFTER);
      if (canForceClose && forceNote && forceClose) {
        forceNote.hidden = false;
        forceNote.textContent = '조회가 연속으로 실패했습니다. 판매자센터에서 등록 여부를 확인한 뒤에만 이 탭의 조회 기록을 닫아 주세요. 자동 재전송은 하지 않습니다.';
        forceClose.hidden = false;
      }
      status.textContent = parts.join(' · ') + (running || failed ? ' — 잠시 후 다시 조회해 주세요.'
        : gap.hidden && (missing || interrupted || counts.unknown) ? ' — 재등록 전 판매자센터에서 확인해 주세요.' : '');
      close.hidden = !!(running || failed);
    } finally { read.disabled = false; }
  };
})();
