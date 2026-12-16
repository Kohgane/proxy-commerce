# 아직 확장에 싣지 않은 것

여기 있는 파일은 **내려받는 확장(`chrome-collector`)에 들어가지 않는다.** 감독 확인 뒤에만 옮긴다.

## kgp-pocard.js — 주문 카드 모드 (오너 브리프 2026-12-16 · 4)
켜는 법(감독 확인 뒤 · PR 하나):
1. `git mv extensions/pending/kgp-pocard.js extensions/chrome-collector/`
2. `manifest.json` 의 `<all_urls>` · ISOLATED 묶음 `js` 끝에 `"kgp-pocard.js"` 한 줄
3. `manifest.json` `version` 올리기(버전 핀 테스트 같이)
4. `tests/test_owner1216_po_card_mode.py` 의 경로와 마지막 테스트(「아직 안 실림」)를 「실림」으로

쓰는 법: 고가브릿지 「결제 카드」 화면에서 「확장으로 채우기」 → 가게 결제 화면에 뜨는 패널에서 「배송지 채우기」.
결제 버튼은 누르지 않는다. 카드 번호 칸은 건드리지 않는다. 받은 값은 30분 뒤 브라우저에서 지운다.
