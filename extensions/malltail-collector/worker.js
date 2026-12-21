'use strict';

let active;
async function collect() {
  const {runtime, offscreen, storage, action} = chrome;
  await action.setBadgeText({text:'…'});
  await storage.session.remove('snapshot');
  let data;
  try {
    if (!(await runtime.getContexts({contextTypes:['OFFSCREEN_DOCUMENT']})).length)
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
  await storage.session.set({snapshot});
  await action.setBadgeBackgroundColor({color:data.error ? '#a14312' : '#12675d'});
  await action.setBadgeText({text:data.error ? '!' : String(data.domestic.length)});
  return snapshot;
}
function refresh() {
  return active ??= collect().finally(() => { active = undefined; });
}
async function start() {
  await chrome.alarms.create('scan', {periodInMinutes:30});
  await refresh();
}
chrome.runtime.onInstalled.addListener(start);
chrome.runtime.onStartup.addListener(start);
chrome.alarms.onAlarm.addListener(a => { if (a.name === 'scan') refresh(); });
chrome.runtime.onMessage.addListener((msg, sender, respond) => {
  if (msg !== 'refresh' || sender.id !== chrome.runtime.id) return;
  refresh().then(respond, () => respond({error:'network'}));
  return true;
});
