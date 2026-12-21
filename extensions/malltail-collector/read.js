'use strict';

async function read(path, stage) {
  const response = await fetch('https://post.malltail.com/orders/index/' + path, {
    credentials: 'include', redirect: 'manual', cache: 'no-store', signal: AbortSignal.timeout(12000)
  });
  if (response.type === 'opaqueredirect') throw Error('login');
  if (!response.ok) throw Error('network');
  const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
  doc.querySelectorAll('script,style,noscript,template,select,[hidden],footer,#malltail-footer').forEach(el => el.remove());
  return parseList(doc.body.textContent, stage);
}

async function scan() {
  const waiting = await read('USdelcomp', '출고완료');
  const domestic = await read('KRdeliver/AL/A', '국내배송중');
  return combine([waiting, domestic]);
}

chrome.runtime.onMessage.addListener((msg, sender, respond) => {
  if (msg !== 'readLists' || sender.id !== chrome.runtime.id) return;
  scan()
    .then(respond, e => respond({error:
      ['login','layout','partial','changed'].includes(e.message) ? e.message : 'network'}));
  return true;
});
