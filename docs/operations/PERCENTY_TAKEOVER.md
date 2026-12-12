# 외부 등록 상품 인수 — 구현 및 검증 범위

기존 판매 상품을 새로 등록하지 않고 관리코드로 원본과 연결한다. 기본 동작은 미리보기다.
실제 상품·소싱맵·계정 자료와 실행 저널은 비공개 운영 저장소에 둔다. 공개 저장소에 복사하지 않는다.

## 구현

- `src/services/percenty_takeover.py`: 정확한 퍼센티 ID 연결, 마켓/계정/상품별 키, 기존 매핑 충돌 보류. 이름 유사도 연결 없음.
- 현재가 증거와 통화가 맞는 환율·카드·배송·과세 기준이 모두 있어야 계산. 보관된 등록 당시 가격이나 가격 크기로 통화를 추정하지 않는다.
- 손해인 경우에만 수수료 뒤 매출 대비 마진 27%로 100원 올림. 수수료는 오너 정책(쿠팡 10.8%, 네이버 6%, G마켓/옥션 잠정 13%). 목표 실결제액 또는 네이버 전송 판매가가 이전 값 4배를 넘으면 보류.
- 150/200 USD 기준과 18% 충당액은 이 작업의 오너 가격 정책이다. 개별 상품의 법정 세금 확정값으로 표시하지 않는다. 적용 경로 근거, 과세 운임, 국내/국제 배송을 명시한다.
- 원본 상품 페이지의 확인된 404만 판매중지 계획. JS 끝점 오류·리다이렉트·403·429·5xx·통신 실패는 판매중지 근거가 아니다.
- 네이버는 기존 `NaverSmartStoreUploader(account=...)`의 계정별 키와 `market_relay`를 재사용한다. 전체 페이지 건수 대조, 전송 직전 재조회, 즉시할인 보존, 전송 후 재조회까지 수행한다.
- 전송 전 변경 전후 값을 디스크에 fsync. 타임아웃/중단은 결과 미확인으로 남기고 자동 재전송하지 않는다. 재조회로 판정하며, 다른 작업자가 바꾼 값은 되돌리지 않는다.
- Shopify 정규화는 동일 세션의 `product.js`와 `cart.js` 통화 및 정확한 변형을 사용한다. 가장 싼 변형을 임의 선택하지 않는다.
- Shopify HTTP 조회는 명시한 호스트의 HTTPS 공개 주소만 접속한다. DNS 결과를 연결에 고정하고 원래 호스트로 TLS를 검증한다. 리다이렉트·재시도 없음, 응답 크기 제한, 401/403/429를 받은 호스트는 이번 실행에서 더 호출하지 않는다. 상품 조회 전후 통화가 바뀌면 보류한다.
- 실제 자료에 쓰이는 `tb`와 국가별 `amz_*` 코드를 정규화한다. 자료에 있는 그 밖의 미연결 소스는 보류하며 임의로 다른 수집기에 넘기지 않는다.

## 실행 순서

`python scripts/percenty_takeover.py --help`

1. `naver-inventory --account <스토어> --output <새 파일>`: 기존 키·릴레이로 판매 목록 전체 조회.
2. `link --listings <목록> --percenty <percenty_src_1123.json> --existing <기존 인수맵> --output <새 파일>`: `{map,held,added}` 출력. 기존 파일을 덮어쓰지 않는다. 기존 인수맵은 `map` 객체 또는 이전 명령의 전체 결과 파일을 입력한다. 원본 주소가 없는 행은 계정·상품·퍼센티 ID를 남겨 복구한다.
3. 연결된 대상만 `naver-detail --account <스토어> --listings <대상> --output <새 파일>`로 상세 확인. 옵션이 있으면 현재 구현은 보류한다.
4. Shopify 대상은 `source-quotes --mapping ... --allow-host <호스트> --output <새 파일>`로 읽는다. 호스트는 반복 지정 가능하다. 결과의 quotes와 held를 구분하며 미연결 소스를 성공으로 세지 않는다. 다른 소스의 최신 증거·변형·통화와 운임/환율 근거를 준비하고 `plan --listings ... --mapping ... --quotes ... --costs ... --output ...`. quotes/costs는 `listing_key()`의 계정별 키로 연결한다.
5. 검토한 계획 한 건을 별도 JSON으로 선택한다. `apply --account ... --plan ... --journal ...`은 미리보기. `--execute`에서만 전송한다. 계정당 같은 영속 저널을 사용한다.
6. 결과 미확인은 `reconcile --account ... --plan-id ... --journal ...`. 원복은 `rollback --account ... --plan-id ... --journal ...` 미리보기 후 `--execute`.

계획은 1시간, 원가·환율 증거는 24시간을 넘으면 재확인한다. 형식 및 필요한 필드는 `tests/test_percenty_takeover.py`의 격리 시험 자료로 확인한다. 시험 자료를 운영 가격으로 쓰지 않는다.

## 아직 완료하지 않은 범위

- 운영 상품 목록과 퍼센티 원본의 실제 전체 대조·기존 운영 sourcing_map 반영. 새 인수맵 형식은 기존 레거시 sourcing_map 파일을 자동 대체하지 않는다.
- 옵션별 원가가 필요한 네이버 상품 처리, ESM 현행 엑셀 양식 확보/수정/업로드/결과 재조회 또는 승인된 판매자 API.
- 타오바오·1688·테무·알리·아마존의 자동 현재가 수집. 정규화된 증거 입력은 지원하지만 이 PR은 해당 사이트의 실시간 수집 성공을 보장하지 않는다.
- Shopify HTTP 조회의 운영 상품별 검증, 환율/운임 자동 공급.
- 운영 마켓 전송·404 중지·실제 되돌리기 증거, 이후 신규 등록·재고 동기화와 스케줄 연결.
- 전체 테스트 및 필수 CI, 볼트 최신 결과 기록, 병합·배포.

부분 구현을 전체 이전 완료로 표시하지 않는다. 운영 실증 전 세션편지에 `✅ 처리`를 달지 않는다.

## 참조

- 기존 운영 도구 `price_audit_1130`, `price_fix_1211`, `restop_1212`, `unkfix_1212`, `nv_m27_1212`, `nv_list_1212`의 ID 연결·마진식·릴레이 방식 검토. top-level 실행 코드가 있는 도구는 import/exec하지 않는다.
- [네이버 상품 목록](https://apicenter.commerce.naver.com/docs/commerce-api/current/search-product)
- [네이버 상품 수정](https://apicenter.commerce.naver.com/docs/commerce-api/current/update-channel-product-product)
- [Shopify Ajax 상품](https://shopify.dev/docs/api/ajax/reference/product)
- [ESM 가격 API](https://etapi.gmarket.com/186): 마스터 상품번호의 가격 전용 GET/PUT. 승인된 계정 인증과 실제 응답 계약 확인 전 전송하지 않는다.
- [ESM 가격 Excel](https://cs.esmplus.com/cs/content/212): 현재 계정에서 내려받은 양식의 첫 5행 보존, 사이트 상품번호 사용(마스터 번호 금지), 6행부터 최대 500개. 양식을 임의 생성하거나 업로드 결과만으로 실제 반영을 단정하지 않는다.

### 운영 줄 결과
없음. 이 문서는 코드 검증 범위이며 운영 반영 보고가 아니다.
