# amazon-share — 사파리 공유 값 읽기 픽스처 (감독 2026-12-05 밤 2)

실제 amazon.com 상품 화면 6개(오라클 수집 2026-12-05 · 아이폰 사파리 UA · 배송지 미국 우편번호 95014 = 심사관이 보는 화면).
크기를 줄이려고 **스크립트·스타일·주석만** 뺐다(마크업은 그대로 · JSON-LD 는 남김). 원본 전체는 볼트 `ora_snap/in/amzn_1205us/`.
`expected.json` 의 값은 그 화면의 「지금 내는 값」 칸을 사람이 읽은 것. 빈칸("") = 값 칸이 없는 화면(대표 판매 없음) — 읽지 않는 것이 맞다.
쓰는 곳: `tests/test_owner1205n_share_page.py` (공유 확장 `mobile/ios/Share/Preprocess.js` + 서버 `src/collectors/page_hint.py`).
