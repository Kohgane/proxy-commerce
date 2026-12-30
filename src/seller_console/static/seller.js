/* src/seller_console/static/seller.js — 셀러 콘솔 공통 스크립트 (Phase 122) */
/* 화면 단위 영어 — `kt('한국어')`는 영어 사전(`window.KGP_I18N`, 영어로 등록된 화면의 영어 모드에서만 실린다)에
 * 그 문장이 있으면 영어를, 없으면 받은 한국어를 그대로 돌려준다. 한국어 모드에선 사전이 없어 늘 그대로다.
 * `ktn('{n}개', n)`은 개수 문장(영어 one/other). 돌려주는 값은 평문이다 — innerHTML에 넣을 땐 끼우는 값을 따로 이스케이프한다.
 * 영어 모드에선 `<head>`가 같은 함수를 먼저 정의한다(본문 안 스크립트가 이 파일보다 먼저 돌아서). */
var kt = (typeof kt === 'function') ? kt : function (ko, vars) {
  var d = (typeof window !== 'undefined') ? window.KGP_I18N : null, s = (d && Object.prototype.hasOwnProperty.call(d, ko)) ? d[ko] : ko;
  if (s && typeof s === 'object') s = s.other || ko;
  return vars ? String(s).replace(/\{(\w+)\}/g, function (m, k) { return (k in vars) ? vars[k] : m; }) : s;
};
var ktn = (typeof ktn === 'function') ? ktn : function (ko, n, vars) {
  var d = (typeof window !== 'undefined') ? window.KGP_I18N : null, s = (d && Object.prototype.hasOwnProperty.call(d, ko)) ? d[ko] : ko, v = { n: n }, k;
  if (s && typeof s === 'object') s = (Number(n) === 1 ? s.one : s.other) || ko;
  if (vars) for (k in vars) v[k] = vars[k];
  return String(s).replace(/\{(\w+)\}/g, function (m, key) { return (key in v) ? v[key] : m; });
};

/**
 * 숫자를 한국식 단위로 포맷 (1234567 → "123.5만")
 */
function formatKRW(value) {
  if (value >= 100_000_000) return (value / 100_000_000).toFixed(1) + '억';
  if (value >= 10_000) return (value / 10_000).toFixed(1) + '만';
  return value.toLocaleString();
}

/**
 * 날짜 포맷 (ISO 8601 → 로컬 시간 "MM/DD HH:mm")
 */
function formatDate(isoStr) {
  if (!isoStr) return '';
  const d = new Date(isoStr);
  const mm = String(d.getMonth() + 1).padStart(2, '0');
  const dd = String(d.getDate()).padStart(2, '0');
  const hh = String(d.getHours()).padStart(2, '0');
  const min = String(d.getMinutes()).padStart(2, '0');
  return `${mm}/${dd} ${hh}:${min}`;
}

/**
 * 화면마다 따로 둔 알림 상자를 찾다가 없으면 조용히 끝나던 함수들 — 이제 늘 보이는 pcToast 하나로 모은다.
 * 주문 화면은 이 파일이 orders.js 뒤에 실려 이 정의가 쓰인다.
 */
function showToast(message, type = 'info') {
  pcToast(message, type);
}

function showGlobalToast(message, type = 'info') {
  pcToast(message, type);
}

/**
 * 전역 토스트 알림 (pcToast) — 페이지에 별도 토스트 엘리먼트가 없어도 동작한다.
 * `_base.html`의 #pcToastContainer에 동적으로 토스트를 생성/표시/제거한다.
 * 차단형 alert()를 대체하는 honest-UI 비차단 알림.
 * @param {string} message - 표시할 메시지 (텍스트로 안전하게 삽입)
 * @param {string} type - 'success' | 'error' | 'danger' | 'warning' | 'info'
 */
function pcToast(message, type = 'info') {
  var kt = (typeof window !== 'undefined' && window.kt) || function (s) { return s; };   // 이 함수만 떼어 돌려도(시험 하네스) 한국어 그대로
  let container = document.getElementById('pcToastContainer');
  if (!container) {
    container = document.createElement('div');
    container.id = 'pcToastContainer';
    container.className = 'toast-container position-fixed top-0 end-0 p-3';
    container.style.zIndex = '1090';
    container.setAttribute('aria-live', 'polite');
    container.setAttribute('aria-atomic', 'true');
    document.body.appendChild(container);
  }
  // v33 3-3: 네오-클래식 토스트 — 먹 배경·한지 텍스트·금 보더·유형 좌악센트·라인 아이콘(이모지 0).
  const toneMap = {success: 'success', error: 'danger', danger: 'danger', warning: 'warning', info: 'info'};
  const iconMap = {success: 'bi-check-circle', error: 'bi-x-circle', danger: 'bi-x-circle',
                   warning: 'bi-exclamation-triangle', info: 'bi-info-circle'};
  const tone = toneMap[type] || 'info';

  const toastEl = document.createElement('div');
  toastEl.className = `pc-toast pc-toast-${tone}`;
  toastEl.setAttribute('role', 'alert');
  toastEl.setAttribute('aria-live', tone === 'danger' ? 'assertive' : 'polite');
  toastEl.setAttribute('aria-atomic', 'true');

  const ic = document.createElement('i');
  ic.className = `bi ${iconMap[type] || 'bi-info-circle'} pc-toast-ic`;
  ic.setAttribute('aria-hidden', 'true');
  const msg = document.createElement('div');
  msg.className = 'pc-toast-msg';
  msg.textContent = String(message == null ? '' : message);
  // 12-31 라운드3(20): 「로그인이 풀렸어요」는 갈 곳을 같이 준다(문장만 있으면 어디서 로그인하는지 찾아야 한다).
  if (msg.textContent.indexOf(kt('로그인이 풀렸어요. 다시 로그인해 주세요.')) !== -1) {
    const go = document.createElement('a');
    go.className = 'pc-toast-link';
    go.href = '/auth/login?next=' + encodeURIComponent(window.location.pathname + window.location.search);
    go.textContent = kt('로그인');
    msg.appendChild(document.createTextNode(' '));
    msg.appendChild(go);
  }
  const closeBtn = document.createElement('button');
  closeBtn.type = 'button';
  closeBtn.className = 'pc-toast-x';
  closeBtn.setAttribute('aria-label', kt('닫기'));
  closeBtn.innerHTML = '<i class="bi bi-x-lg" aria-hidden="true"></i>';

  toastEl.appendChild(ic);
  toastEl.appendChild(msg);
  toastEl.appendChild(closeBtn);
  container.appendChild(toastEl);

  let timer = null;
  const dismiss = () => {
    if (timer) { clearTimeout(timer); timer = null; }
    toastEl.style.transition = 'opacity .2s, transform .2s';
    toastEl.style.opacity = '0';
    toastEl.style.transform = 'translateX(16px)';
    setTimeout(() => toastEl.remove(), 220);
  };
  closeBtn.addEventListener('click', dismiss);     // 수동 닫기
  const delay = (type === 'error' || type === 'danger') ? 6000 : 3500;
  timer = setTimeout(dismiss, delay);              // 자동 닫기
}

/**
 * v19 P0: 친절한 오류 안내 — 어떤 실패든 '사람이 알아듣는 말'로(무엇+왜+다음 행동).
 * 개발 메시지(undefined/스택트레이스/HTTP 날것/env 이름 등)는 화면에 노출하지 않는다(정직하되 친절).
 * @param {*} raw - 서버 응답 문자열 / {error|message} / Error
 * @returns {string} 사용자용 한 줄 안내
 */
/** HTML 삽입 시 안전 이스케이프(친절 메시지를 innerHTML에 넣을 때). */
function kgpEscapeForHtml(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

// 수수료·연동 설정 진단은 설정 이름과 값을 노출하지 않는다.
function kgpMarketMessage(value) {
  var kt = (typeof window !== 'undefined' && window.kt) || function (s) { return s; };   // 이 함수만 떼어 돌려도(시험 하네스) 한국어 그대로
  const text = String(value ?? '');
  if (/MARKET_COMMISSION_PCT_/i.test(text)) return kt('판매 수수료율을 확인할 수 없어요. 마켓 설정에서 수수료를 확인해 주세요.');
  if (/NAVER_COMMERCE_|COUPANG_(?:ACCESS|SECRET)_KEY/i.test(text)) return kt('마켓 연결을 확인해 주세요.');
  return text;
}

function kgpFriendlyError(raw) {
  var kt = (typeof window !== 'undefined' && window.kt) || function (s) { return s; };   // 이 함수만 떼어 돌려도(시험 하네스) 한국어 그대로
  // 선택: 어느 단계에서 실패했나(「사전검증 시작 실패」). `.map(kgpFriendlyError)`의 두 번째 인자(번호)는 단계가 아니다.
  const stage = (arguments.length > 1 && typeof arguments[1] === 'string') ? arguments[1] : '';
  // Y6-C C1(오너 2026-10-07): **숨기는 일반 문구 금지.** 「문제가 생겼어요 — 잠시 후 다시」만 띄우던 자리에
  //   HTTP 상태 + 서버가 준 사유코드·메시지 첫 120자를 같이 싣는다(예: 「사전검증 시작 실패 — 502 worker timeout」).
  //   실측(19:0x KST, 플리츠 세트): 사전검증 → 토스트가 원인 없이 이 문구뿐이었다. 쉬운 문장 규칙은 앞에 두되 원문을 지우지 않는다.
  const plain = function (s) {
    return String(s == null ? '' : s).replace(/<(head|script|style)[\s\S]*?<\/\1>/gi, ' ').replace(/<[^>]+>/g, ' ')
      .replace(/&nbsp;/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 120);
  };
  let status = (raw && typeof raw === 'object' && Number(raw.status) > 0) ? Number(raw.status) : 0;
  let httpText = '';
  try {                                           // 직전에 실패한 응답(감시가 적어 둔 것 — 15초 안)
    const L = (typeof window !== 'undefined') ? window._kgpLastHttp : null;
    if (L && Date.now() - L.at < 15000) { if (!status) status = L.status; httpText = L.text || ''; }
  } catch (e) { /* 감시 없음 */ }
  const prefix = stage ? (String(stage) + ' — ') : '';
  // F28: 서버가 **이미 셀러의 말로** 쓴 문장(user_message 표식)은 그대로.
  if (raw && typeof raw === 'object' && raw.user_message && (raw.error || raw.message)) {
    const s = String(raw.error || raw.message).trim();
    if (s && s.length <= 300 && !/<!doctype|<html|traceback|stacktrace|cannot read prop|is not defined/i.test(s)) return prefix + s;
  }
  let msg = '';
  if (raw == null) msg = '';
  else if (typeof raw === 'string') msg = raw;
  else if (raw.error) msg = String(raw.error);
  else if (raw.message) msg = String(raw.message);
  else if (raw.reason) msg = String(raw.reason);
  else if (Array.isArray(raw) || typeof raw === 'object') msg = '';
  else { try { msg = String(raw); } catch (e) { msg = ''; } }
  if (/^\[object \w+\]$/.test(msg)) msg = '';            // 6-j: [object Object]는 원문이 아니다
  msg = (msg || '').trim();
  // 스택트레이스는 통째로 싣지 않는다 — 마지막 줄(예외 종류·메시지)만 사유로.
  const wasTrace = /traceback|stacktrace/i.test(msg);
  if (wasTrace) {
    const lines = msg.split(/\n/).map(function (l) { return l.trim(); }).filter(Boolean);
    const last = lines[lines.length - 1] || '';
    msg = /traceback/i.test(last) ? last.replace(/^.*?(most recent call last\)\s*:?)/i, '').trim() : last;
  }
  // 12-31 라운드3(20): 답이 글(JSON)이 아니었는지 · 연결이 끊겼는지 — 아래에서 원문을 비우기 전에 적어 둔다.
  const parseFail = /unexpected token|json\.parse|not valid json|unexpected end of json/i.test(msg);
  const netFail = /failed to fetch|networkerror|load failed/i.test(msg);
  // 응답이 JSON이 아니었다(502 HTML 등) — 파서 오류 문장보다 감시가 적어 둔 **응답 본문**이 사유다.
  if (httpText && /unexpected token|json\.parse|not valid json|unexpected end of json/i.test(msg)) msg = '';
  const code = (raw && typeof raw === 'object' && raw.error_code) ? String(raw.error_code) : '';
  const reason = plain(msg) || plain(httpText);
  const statusTxt = (status && reason.indexOf(String(status)) !== 0) ? String(status) : '';   // 본문이 「502 …」로 시작하면 한 번만
  const detail = [statusTxt, code, reason].filter(Boolean).join(' ').slice(0, 160);
  const withDetail = function (lead) { return prefix + lead + (detail ? ' — ' + detail : ''); };
  // 쉬운 문장(무엇+다음 행동) — 앞에 두고, 원문은 뒤에 그대로.
  const rules = [
    [/failed to fetch|networkerror|load failed|네트워크|연결이 불안정/i, kt('인터넷 연결이 끊겼거나 서버가 답하지 않았어요')],
    [/\b401\b|\b403\b|unauthor|forbidden|로그인이 필요|token.*(missing|없|필요)/i,
      kt('로그인 또는 권한이 필요해요 — 다시 로그인하거나 ‘마켓 연결’에서 키를 확인해 주세요')],
    [/가격[^.]{0,12}(못|실패|없|오류|확인\s*필요|안\s*읽|0\s*입니다|0원)|price[^.]{0,12}(fail|error|missing|invalid|is\s*0)/i,
      kt('가격을 못 읽었어요 — 다시 수집하거나 가격을 직접 입력해 주세요')],
    // F28: 「이미지」 낱말만으로는 안 바꾼다 — 실패 어형일 때만.
    [/이미지[^.]{0,14}(못|실패|없|오류|깨졌|안\s*올라)|image[^.]{0,14}(fail|error|invalid)/i,
      kt('이미지 처리에 실패했어요 — 잠시 후 다시 시도해 주세요')],
  ];
  // 12-31 라운드3(20): **상태 번호·원문은 관리자에게만.** 판매자에게 「502 Unexpected token '<'」는 읽을 수 없는 말이다.
  //   화면(`<body data-kgp-admin="1">`)이 관리자라고 적어 준 때만 아래 예전 길(원문을 뒤에 붙인다 — Y6-C C1)로 간다.
  //   문서가 없으면(이 함수만 떼어 돌리는 시험) 예전 길 그대로다. 판매자에게는 원문을 콘솔에만 남긴다.
  let seller = false;
  try { seller = typeof document !== 'undefined' && !!document.body && document.body.getAttribute('data-kgp-admin') !== '1'; } catch (e) { seller = false; }
  if (seller) {
    try { if (detail && typeof console !== 'undefined') console.warn('[kgp]', stage || 'error', detail); } catch (e) { /* 콘솔 없음 */ }
    const calm = kt('잠시 문제가 생겼어요. 잠시 후 다시 눌러 주세요.');
    if (netFail) return prefix + kt('인터넷 연결을 확인하고 다시 눌러 주세요.');
    // 로그인 화면이 답으로 왔다(200인데 글이 아님) · 401 — 로그인이 풀린 것이다.
    if (status === 401 || (parseFail && status < 400)) return prefix + kt('로그인이 풀렸어요. 다시 로그인해 주세요.');
    if (parseFail || wasTrace) return prefix + calm;
    if (status === 403) return prefix + rules[1][1];
    // 서버가 사람 말로 준 짧은 문장은 그대로(번호·코드 없이). 개발자 말이 섞였으면 차분한 한 문장으로.
    //   **낱말 규칙보다 먼저 본다** — 서버 문장에 「로그인이 필요」가 들어 있다고 「마켓 연결에서 키를 확인」으로
    //   바꾸면 틀린 안내가 되고, 서버가 적어 준 다음 할 일이 사라진다. 규칙은 사람 말이 아닌 원문에만 쓴다.
    let en = false;
    try { en = document.documentElement.lang === 'en'; } catch (e) { en = false; }
    const C2 = String.fromCharCode;
    const hasKo = new RegExp('[' + C2(12593) + '-' + C2(12686) + C2(44032) + '-' + C2(55203) + ']').test(msg);
    const devWords = /^(undefined|null)$|<!doctype|<html|traceback|cannot read prop|is not defined|\b[A-Z][A-Z0-9]+_[A-Z0-9_]+\b|\bHTTP\s?\d{3}\b|\w+(Error|Exception)\b|worker timeout|bad gateway/i;
    // 브라우저·서버가 내는 날것(영문 연결 실패 · 번호 · 권한 낱말)은 사람 말이 아니다 — 아래 규칙으로 보낸다.
    const rawWords = /failed to fetch|networkerror|load failed|\b40[13]\b|unauthor|forbidden/i;
    if (msg && msg.length <= (en ? 400 : 140) && (hasKo || en) && !devWords.test(msg) && !rawWords.test(msg)) return prefix + msg;
    for (let i = 0; i < rules.length; i++) {
      if (rules[i][0].test(msg)) return prefix + (i === 0 ? kt('인터넷 연결을 확인하고 다시 눌러 주세요.') : rules[i][1]);
    }
    return prefix + calm;
  }
  if (status === 401 || status === 403) return withDetail(rules[1][1]);
  for (const [re, friendly] of rules) { if (re.test(msg)) return withDetail(friendly); }
  // 서버가 사람 말로 짧게 준 문장(코드·HTML 아님)은 그대로 — 상태만 붙인다.
  const devLike = wasTrace || !msg || /^(undefined|null)$/i.test(msg) || /<!doctype|<html|traceback|cannot read prop|is not defined/i.test(msg);
  // 영어 화면: 서버가 영어로 옮겨 준 문장은 같은 뜻의 한국어보다 길다 — 140자에서 자르면 「무엇을 하라」가 떨어져 나간다.
  //   한글이 없는 문장에 한해 영어 화면에서만 한도를 넓힌다(한국어 화면 · 한국어 문장은 예전 그대로 140자).
  let pass = 140;
  try {
    if (typeof document !== 'undefined' && document.documentElement.lang === 'en') {
      const C = String.fromCharCode;                                  // 한글 자모 · 음절 범위(글자를 적지 않고 번호로)
      if (!new RegExp('[' + C(12593) + '-' + C(12686) + C(44032) + '-' + C(55203) + ']').test(msg)) pass = 400;
    }
  } catch (e) { /* 문서 없음(시험 하네스) */ }
  if (!devLike && msg.length <= pass && !status && !code) return prefix + msg;
  if (!devLike && msg.length <= pass) return prefix + [status ? String(status) : '', code, msg].filter(Boolean).join(' ');
  return prefix + kt('문제가 생겼어요 — ') + (detail || kt('사유 원문 없음(서버가 상태·본문을 주지 않았어요)'));
}

/** Y6-C C1: 실패한 응답을 적어 둔다 — 호출부가 `resp.json()`에서 죽어도(502 HTML) 토스트가 상태·본문 첫 줄을 싣는다. */
(function () {
  if (typeof window === 'undefined' || !window.fetch || window._kgpFetchWatched) return;
  window._kgpFetchWatched = true;
  const orig = window.fetch.bind(window);
  window.fetch = function (input, init) {
    const url = (typeof input === 'string') ? input : ((input && input.url) || '');
    return orig(input, init).then(function (r) {
      if (!r.ok) {
        window._kgpLastHttp = {url: url, status: r.status, text: '', at: Date.now()};
        try { r.clone().text().then(function (t) { if (window._kgpLastHttp && window._kgpLastHttp.url === url) window._kgpLastHttp.text = t; }); } catch (e) { /* 본문 못 읽음 */ }
      }
      return r;
    }, function (e) {
      window._kgpLastHttp = {url: url, status: 0, text: String((e && e.message) || e), at: Date.now()};
      throw e;
    });
  };
})();

/**
 * v19 P0: 실패한 그 자리에 인라인 안내 + (선택)재시도 + 도움말. 토스트만으로 끝내지 않는다.
 * @param {HTMLElement|string} el - 표시 컨테이너(또는 id). 없으면 토스트로 폴백.
 * @param {*} raw - 원본 오류
 * @param {object} [opts] - { retry: fn, help: url, helpLabel: 그 링크가 실제로 여는 것의 이름(없으면 「도움말」) }
 */
function kgpInlineError(el, raw, opts) {
  var kt = (typeof window !== 'undefined' && window.kt) || function (s) { return s; };   // 이 함수만 떼어 돌려도(시험 하네스) 한국어 그대로
  opts = opts || {};
  if (typeof el === 'string') el = document.getElementById(el);
  const msg = kgpFriendlyError(raw);
  if (!el) { pcToast(msg, 'error'); return; }
  const wrap = document.createElement('div');
  wrap.className = 'alert alert-warning d-flex flex-wrap align-items-center gap-2 mb-0';
  wrap.setAttribute('role', 'alert');
  const ic = document.createElement('i'); ic.className = 'bi bi-exclamation-triangle';
  const span = document.createElement('span'); span.className = 'small flex-grow-1'; span.textContent = msg;
  wrap.appendChild(ic); wrap.appendChild(span);
  if (opts.retry) {
    const b = document.createElement('button');
    b.type = 'button'; b.className = 'btn btn-sm btn-outline-primary'; b.textContent = kt('다시 시도');
    b.addEventListener('click', opts.retry);
    wrap.appendChild(b);
  }
  const help = document.createElement('a');
  help.href = opts.help || '/seller/about'; help.className = 'small text-decoration-none'; help.textContent = opts.helpLabel || kt('도움말');
  wrap.appendChild(help);
  el.innerHTML = '';
  el.appendChild(wrap);
  el.classList.remove('d-none');
}

/**
 * 전역 확인 모달 (pcConfirm) — 차단형 네이티브 confirm()을 대체한다.
 * Promise<boolean>을 반환하므로 `if (!(await pcConfirm('...'))) return;` 형태로 사용.
 * `_base.html`의 #pcConfirmModal을 재사용하며, bootstrap/모달이 없으면 네이티브 confirm 폴백.
 * @param {string} message - 본문 메시지 (개행 \n 지원, textContent로 안전 삽입)
 * @param {object} [options] - {title, confirmLabel, cancelLabel, danger}
 * @returns {Promise<boolean>}
 */
function pcConfirm(message, options = {}) {
  var kt = (typeof window !== 'undefined' && window.kt) || function (s) { return s; };   // 이 함수만 떼어 돌려도(시험 하네스) 한국어 그대로
  return new Promise((resolve) => {
    const modalEl = document.getElementById('pcConfirmModal');
    if (!modalEl || typeof bootstrap === 'undefined' || !bootstrap.Modal) {
      resolve(window.confirm(message));
      return;
    }
    // 같은 확인 버튼으로 서로 다른 요청이 함께 승인되지 않게 한다.
    if (modalEl.dataset.confirmBusy) return resolve(false);
    modalEl.dataset.confirmBusy = '1';
    const titleEl = document.getElementById('pcConfirmTitle');
    const bodyEl = document.getElementById('pcConfirmBody');
    const okBtn = document.getElementById('pcConfirmOk');
    const cancelBtn = document.getElementById('pcConfirmCancel');

    if (titleEl) titleEl.textContent = options.title || kt('확인');
    // 개행을 보존하면서 XSS 없이 삽입
    if (bodyEl) {
      bodyEl.textContent = '';
      String(message).split('\n').forEach((line, idx) => {
        if (idx > 0) bodyEl.appendChild(document.createElement('br'));
        bodyEl.appendChild(document.createTextNode(line));
      });
    }
    if (okBtn) {
      okBtn.textContent = options.confirmLabel || kt('확인');
      okBtn.className = 'btn btn-' + (options.danger === false ? 'primary' : 'danger');
    }
    if (cancelBtn) cancelBtn.textContent = options.cancelLabel || kt('취소');

    const modal = bootstrap.Modal.getOrCreateInstance(modalEl);
    let approved = false;
    const onOk = () => { approved = true; modal.hide(); };
    // Bootstrap은 전환 중 show/hide를 무시한다. 닫힘이 끝나야 다음 확인창을 연다.
    if (okBtn) okBtn.disabled = true;
    modalEl.addEventListener('shown.bs.modal', () => {
      if (okBtn) {
        okBtn.disabled = false;
        okBtn.addEventListener('click', onOk);
      }
    }, {once: true});
    modalEl.addEventListener('hide.bs.modal', () => {
      if (okBtn) okBtn.removeEventListener('click', onOk);
    }, {once: true});
    modalEl.addEventListener('hidden.bs.modal', () => {
      delete modalEl.dataset.confirmBusy;
      resolve(approved);
    }, {once: true});
    modal.show();
  });
}

function setButtonLoading(button, isLoading, loadingText) {
  var kt = (typeof window !== 'undefined' && window.kt) || function (s) { return s; };   // 이 함수만 떼어 돌려도(시험 하네스) 한국어 그대로
  if (loadingText === undefined) loadingText = kt('처리 중…');
  if (!button) return;
  if (isLoading) {
    button.dataset.originalText = button.innerHTML;
    button.classList.add('pc-btn-loading');
    button.disabled = true;
    button.innerHTML = `<span class="spinner-border spinner-border-sm me-1" role="status" aria-hidden="true"></span>${loadingText}`;
    return;
  }
  if (button.dataset.originalText) {
    button.innerHTML = button.dataset.originalText;
    delete button.dataset.originalText;
  }
  button.classList.remove('pc-btn-loading');
  button.disabled = false;
}

/**
 * API 호출 래퍼 (fetch + JSON 파싱 + 오류 처리)
 */
async function apiPost(url, payload) {
  const resp = await fetch(url, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(payload),
  });
  if (!resp.ok) {
    throw new Error(`HTTP ${resp.status}`);
  }
  return resp.json();
}

/* 페이지 로드 완료 이벤트 */
document.addEventListener('DOMContentLoaded', function () {
  // 현재 페이지 사이드바 링크 강조 (fallback)
  const path = window.location.pathname;
  document.querySelectorAll('.sidebar .nav-link').forEach(link => {
    if (link.getAttribute('href') === path) {
      link.classList.remove('text-secondary');
      link.classList.add('text-white', 'fw-semibold');
    }
  });
});

// 순찰 77(오너 2026-10-24): 화면 「마켓 등록」 = 사전검증과 같은 잡 모양 — 즉시 202 + 잡 id → 3초마다 결과를 묻는다.
//   끝나면 예전 동기 응답과 **같은 JSON**(needs_dup_confirm·needs_confirm·result…)을 돌려줘서 결과 화면·배지·재시도는 그대로.
//   등록이 요청 스레드를 25~30초 붙잡지 않게(01:21~01:48 요청 0건 26분 — 순찰 73).
window.kgpUploadJob = async function (body, opts) {
  var kt = (typeof window !== 'undefined' && window.kt) || function (s) { return s; };   // 이 함수만 떼어 돌려도(시험 하네스) 한국어 그대로
  opts = opts || {};
  const unknown = () => ({ok: false, error_code: 'registration_unknown',
    error: kt('등록 결과를 아직 받지 못했어요 — 판매자센터에서 먼저 확인해 주세요(다시 누르면 중복될 수 있어요)')});
  const waitMs = (s) => new Promise((res) => setTimeout(res, s));
  const scopeHeaders = opts.bulk && opts.scope ? {'X-Bulk-Scope':opts.scope} : {};
  let r, d;
  try {
    const path = opts.bulk ? '/seller/collect/bulk-upload' : '/seller/collect/upload';
    r = await fetch(path, {method: 'POST', credentials: 'same-origin',
      headers: {'Content-Type': 'application/json', ...scopeHeaders}, body: JSON.stringify(Object.assign({}, body, {async: true}))});
    if (opts.bulk && (r.status === 401 || r.status === 403)) {
      return {ok:false, _status:r.status, bulkAccessDenied:true};
    }
    d = await r.json();
  } catch (e) {
    return unknown();
  }
  if (!d || typeof d !== 'object' || r.status >= 500 || (r.status === 202 && !d.job_id)) return unknown();
  d._status = r.status;
  if (r.status !== 202 || !d.job_id) return d;                 // 바로 막힌 경우(400 등)·예전 서버
  if (opts.bulk && typeof opts.onAccepted === 'function') opts.onAccepted(d.job_id);
  const until = Date.now() + (opts.maxMs || 10 * 60 * 1000);
  let misses = 0;
  while (Date.now() < until) {
    await waitMs((d.poll_sec || 3) * 1000);
    let j = null;
    try {
      const pr = await fetch(d.poll, {credentials: 'same-origin', headers: scopeHeaders});
      if (opts.bulk && (pr.status === 401 || pr.status === 403)) {
        return {...unknown(), bulkAccessDenied:true};
      }
      j = await pr.json();
    } catch (e) {
      if (++misses >= 20) break;                               // 1분 넘게 못 물으면 그만(결과는 마켓 상태로)
      continue;
    }
    misses = 0;
    if (j && (j.state === 'done' || j.state === 'interrupted')) {
      if (j.state === 'interrupted' || !j.body || typeof j.body !== 'object' || j.http_status >= 500) return unknown();
      const out = j.body;
      out._status = j.http_status;
      return out;
    }
    if (j && j.ok === false && !j.state) return unknown();
    if (typeof opts.onTick === 'function') { try { opts.onTick(j); } catch (e) { /* 진행 표시 실패는 무시 */ } }
  }
  return unknown();
};
