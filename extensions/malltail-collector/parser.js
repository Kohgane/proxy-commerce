'use strict';

function parsePage(text, stage) {
  const compact = text.replace(/\s+/g, '');
  if (!compact.includes('로그아웃')) throw Error('login');
  const counts = [...compact.matchAll(/구매하신총(\d{1,3}(?:,\d{3})*|\d+)건의구매내역/g)];
  if (counts.length !== 1 || !compact.includes(stage + '단계는')) throw Error('layout');
  const total = Number(counts[0][1].replaceAll(',', ''));
  const table = compact.slice(counts[0].index).split('배송신청번호/작성일상품정보/옵션배송방법신청분류진행상태');
  if (table.length !== 2) throw Error('layout');
  const entries = [...table[1].matchAll(/(?<![A-Za-z0-9])([A-Z]\d{8,20})\d{4}\.\d{2}\.\d{2}상세보기/g)];
  const refs = entries.map(m => m[1]);
  if (!Number.isSafeInteger(total) || refs.length > total || new Set(refs).size !== refs.length ||
      table[1].split('상세보기').length - 1 !== refs.length ||
      table[1].includes('조건에해당하는값이없습니다') !== (total === 0)) throw Error('partial');
  for (const [i, entry] of entries.entries()) {
    const row = table[1].slice(entry.index + entry[0].length, entries[i + 1]?.index).split('배송조회', 1)[0];
    if (!row.includes(stage) || row.includes(stage === '출고완료' ? '국내배송중' : '출고완료'))
      throw Error('layout');
  }
  return {total, refs};
}

function combine(lists) {
  const [waiting, domestic] = lists;
  if (waiting.some(ref => domestic.includes(ref))) throw Error('changed');
  return {waiting, domestic};
}

if (typeof module !== 'undefined') module.exports = {parsePage, combine};
