'use strict';

// Keep only references still present in the current domestic list.
function newDomestic(previous, current) {
  if (!previous?.domestic || previous.error || current.error) return [];
  const known = new Set(previous.domestic);
  const marked = new Set(previous.fresh);
  return current.domestic.filter(ref => !known.has(ref) || marked.has(ref));
}

async function badge(snapshot) {
  const color = snapshot.error ? '#a14312' : snapshot.fresh.length ? '#1754b1' : '#12675d';
  await chrome.action.setBadgeBackgroundColor({color});
  await chrome.action.setBadgeText({text:snapshot.error ? '!' : String(snapshot.domestic.length)});
}

let active;
let clearing;
async function clearMarks(time) {
  const {snapshot} = await chrome.storage.session.get('snapshot');
  if (snapshot?.pending || !snapshot?.fresh?.length || snapshot.time !== time) return false;
  snapshot.fresh = [];
  await chrome.storage.session.set({snapshot});
  await badge(snapshot);
  return true;
}
async function collect() {
  const {runtime, offscreen, storage, action} = chrome;
  await action.setBadgeText({text:'…'});
  const {snapshot: previous} = await storage.session.get('snapshot');
  // Replace the visible list atomically, retaining only the comparison baseline.
  // A new worker can resume even if this one dies before the market replies.
  const pending = {pending:true, time:Date.now()};
  if (previous?.domestic && !previous.error) {
    pending.domestic = previous.domestic;
    pending.fresh = previous.fresh || [];
  }
  await storage.session.set({snapshot:pending});
  let data;
  try {
    if ((await runtime.getContexts({contextTypes:['OFFSCREEN_DOCUMENT']})).length)
      await offscreen.closeDocument();
    await offscreen.createDocument({url:'read.html', reasons:['DOM_PARSER'],
        justification:'로그인한 몰테일 출고 목록의 신청번호와 단계만 읽습니다.'});
    data = await runtime.sendMessage('readLists');
    if (!data) throw Error();
  } catch {
    data = {error:'network'};
  } finally {
    await offscreen.closeDocument().catch(() => {});
  }
  const snapshot = {...data, time:Date.now()};
  if (!data.error) {
    snapshot.fresh = newDomestic(previous, data);
    snapshot.baseline = !previous?.domestic;
  }
  await storage.session.set({snapshot});
  await badge(snapshot);
  return snapshot;
}
function refresh() {
  return active ??= Promise.resolve(clearing).catch(() => {}).then(collect).finally(() => { active = undefined; });
}
async function start() {
  await chrome.alarms.create('scan', {periodInMinutes:30});
  await refresh();
}
chrome.runtime.onInstalled.addListener(start);
chrome.runtime.onStartup.addListener(start);
chrome.alarms.onAlarm.addListener(a => { if (a.name === 'scan') refresh(); });
chrome.runtime.onMessage.addListener((msg, sender, respond) => {
  if (sender.id !== chrome.runtime.id) return;
  if (msg?.type === 'clearMarks') {
    // Never let an older popup overwrite an in-progress scan.
    if (active || clearing) { respond(false); return; }
    clearing = clearMarks(msg.time).finally(() => { clearing = undefined; });
    clearing.then(respond, () => respond(false));
    return true;
  }
  if (msg !== 'refresh') return;
  refresh().then(respond, () => respond({error:'network'}));
  return true;
});
