'use strict';

const MAX_PAGES = 20;
const FILTERS = 'search_type=&date_gb=&new_keyword=&date_from=&date_to=&search_kind=&';

function nextLink(doc, base, current, n) {
  // Never fetch an address supplied by page content. Only rebuild known list URLs.
  const links = new Set();
  for (const link of doc.querySelectorAll('a[href]')) {
    const label = link.textContent.trim() || link.querySelector('img')?.alt?.trim();
    if (label !== String(n) && !['다음', '다음페이지', '다음 페이지', '>', '›', '»'].includes(label)) continue;
    const href = link.getAttribute('href');
    if (href.includes('#')) continue;
    const url = new URL(href, current);
    for (const prefix of base.endsWith('/USdelcomp') ? [base, base + '/AL/A'] : [base]) {
      for (const filters of [FILTERS, '']) {
        const expected = prefix + '?' + filters + 'page=' + n;
        if (url.href === expected) links.add(expected);
      }
    }
  }
  if (links.size > 1) throw Error('partial');
  return [...links][0];
}

async function readPage(url, signal) {
  const response = await fetch(url, {
    credentials: 'include', redirect: 'manual', cache: 'no-store', signal
  });
  if (response.type === 'opaqueredirect') throw Error('login');
  if (!response.ok) throw Error('network');
  const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
  doc.querySelectorAll('script,style,noscript,template,select,[hidden],footer,#malltail-footer').forEach(el => el.remove());
  return doc;
}

async function readOnce(path, stage, signal) {
  const base = 'https://post.malltail.com/orders/index/' + path;
  let url = base;
  let expected;
  const seen = new Set();
  for (let page = 1; page <= MAX_PAGES; page++) {
    const doc = await readPage(url, signal);
    const {total, refs} = parsePage(doc.body.textContent, stage);
    expected ??= total;
    if (expected !== total) throw Error('changed');
    if (refs.length !== Math.min(10, total - seen.size)) throw Error('partial');
    for (const ref of refs) {
      if (seen.has(ref)) throw Error('changed');
      seen.add(ref);
    }
    url = nextLink(doc, base, url, page + 1);
    if (seen.size === total && !url) return [...seen];
    if (!url || seen.size === total) throw Error('partial');
  }
  throw Error('partial');
}

async function read(path, stage, signal) {
  const first = await readOnce(path, stage, signal);
  if (first.length <= 10) return first;
  // An insertion and removal between pages can leave the count unchanged.
  const second = await readOnce(path, stage, signal);
  if (first.length !== second.length || first.some((ref, i) => ref !== second[i]))
    throw Error('changed');
  return second;
}

async function scan() {
  const signal = AbortSignal.timeout(24000);
  const waiting = await read('USdelcomp', '출고완료', signal);
  const domestic = await read('KRdeliver/AL/A', '국내배송중', signal);
  return combine([waiting, domestic]);
}

chrome.runtime.onMessage.addListener((msg, sender, respond) => {
  if (msg !== 'readLists' || sender.id !== chrome.runtime.id) return;
  scan()
    .then(respond, e => respond({error:
      ['login','layout','partial','changed'].includes(e.message) ? e.message : 'network'}));
  return true;
});
