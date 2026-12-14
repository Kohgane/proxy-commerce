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
- 쿠팡은 기존 계정별 키·릴레이를 재사용한다. `sellerProductId`의 소유 업체, 정확한 `vendorItemId`, `externalVendorSku`, 옵션명·속성·승인 상태를 대조한다. 가격/판매중지는 옵션 하나에 한 번만 전송하고 재조회가 맞아야 성공이다. 동일 저널로 결과 확인·원복을 처리하며 재고는 바꾸지 않는다.
- 쿠팡 재고 API의 판매가는 판매자 쿠폰 적용 후 구매자가가 아니다. 쿠폰 미적용을 확인한 계정·옵션별 1시간 이내 증거가 없으면 가격 계산을 보류한다. 활성 쿠폰 상품의 가격 조정은 아직 지원하지 않는다. 쿠폰 증거는 운영자가 확인한 입력이며 쿠폰 API 자동 재확인은 미구현이다.
- 네이버·쿠팡 인수 호출의 `max_attempts=1`은 업로더뿐 아니라 릴레이/스로틀의 내부 재시도도 끈다. 타임아웃·429·5xx 뒤에는 재전송 없이 저널 재조회로 판정한다. 기존 호출의 재시도 기본값은 유지한다.
- 전송 전 변경 전후 값을 디스크에 fsync. 타임아웃/중단은 결과 미확인으로 남기고 자동 재전송하지 않는다. 재조회로 판정하며, 다른 작업자가 바꾼 값은 되돌리지 않는다.
- 결과 미확인·충돌은 계획 번호가 바뀌어도 같은 마켓/계정/상품의 다음 전송과 원복을 막는다. `reconcile`로 이전 결과를 확인한 뒤 새 계획을 만든다. 계정·상품이 다른 작업은 독립적으로 처리한다. 잘린 마지막 줄·필수 필드 누락 등 저널 손상도 전송 전에 보류한다.
- 연결 충돌 때 기존 맵은 복구용으로 보존하지만 `held` 사유를 가격 계획까지 전달한다. 같은 상품의 목록 값이 서로 다르면 보류하고, 완전히 같은 중복 행은 계획 한 건으로 합친다.
- Shopify 정규화는 동일 세션의 `product.js`와 `cart.js` 통화 및 정확한 변형을 사용한다. 가장 싼 변형을 임의 선택하지 않는다.
- Shopify HTTP 조회는 명시한 호스트의 HTTPS 공개 주소만 접속한다. DNS 결과를 연결에 고정하고 원래 호스트로 TLS를 검증한다. 리다이렉트·재시도 없음, 응답 크기 제한, 401/403/429를 받은 호스트는 이번 실행에서 더 호출하지 않는다. 상품 조회 전후 통화가 바뀌면 보류한다.
- 실제 자료에 쓰이는 `tb`와 국가별 `amz_*` 코드를 정규화한다. 자료에 있는 그 밖의 미연결 소스는 보류하며 임의로 다른 수집기에 넘기지 않는다.

## 실행 순서

`python scripts/percenty_takeover.py --help`

1. `naver-inventory --account <스토어> --output <새 파일>`: 기존 키·릴레이로 판매 목록 전체 조회.
2. `link --listings <목록> --percenty <percenty_src_1123.json> --existing <기존 인수맵> --output <새 파일>`: `{map,held,added}` 출력. 기존 파일을 덮어쓰지 않는다. 기존 인수맵은 `map` 객체 또는 이전 명령의 전체 결과 파일을 입력한다. 원본 주소가 없는 행은 계정·상품·퍼센티 ID를 남겨 복구한다.
3. 연결된 대상만 `naver-detail --account <스토어> --listings <대상> --output <새 파일>`로 상세 확인. 옵션이 있으면 현재 구현은 보류한다.
4. Shopify 대상은 `source-quotes --mapping ... --allow-host <호스트> --output <새 파일>`로 읽는다. 호스트는 반복 지정 가능하다. 결과의 quotes와 held를 구분하며 미연결 소스를 성공으로 세지 않는다. 다른 소스의 최신 증거·변형·통화와 운임/환율 근거를 준비하고 `plan --listings ... --mapping ... --quotes ... --costs ... --output ...`. `--mapping`에는 `link`의 전체 결과(`map`과 `held`)를 그대로 준다. 보류 사유를 없애려고 `map`만 추출하지 않는다. quotes/costs는 `listing_key()`의 계정별 키로 연결한다.
5. 검토한 계획 한 건을 별도 JSON으로 선택한다. `apply --account ... --plan ...`은 미리보기. `--execute`에서만 전송한다. 기본 저널은 계정별 PostgreSQL이며 계정당 같은 영속 저널을 사용한다.
6. 결과 미확인은 `reconcile --account ... --plan-id ...`. 원복은 `rollback --account ... --plan-id ...` 미리보기 후 `--execute`. 로컬 파일 저널을 사용했다면 모든 후속 명령에 동일한 `--journal`을 유지한다.

### 쿠팡 기존 옵션

`coupang-detail --account gogane|woojoo --listings <정확한 대상 목록> --coupon-evidence <선택적 증거 파일> --output <새 파일>`로 현재 정보를 읽는다. 각 대상은 `market=coupang`, `account`, `listing_id=vendorItemId`, `seller_product_id=sellerProductId`, `seller_code=externalVendorSku`를 가져야 한다. 다중 옵션은 원본의 정확한 `source_variant_id`도 필요하다. 전체 상품 자동 탐색은 이 명령의 범위가 아니다.

쿠폰 증거 파일은 `listing_key()`를 키로 하며 값은 `{account, vendor_item_id, observed_at, seller_coupon_active: false, evidence}`이다. `evidence`에는 실제 확인 출처를 기록한다. 쿠폰 유무를 모를 때 false를 채우지 않는다. 근거가 없으면 `buyer_price=null`과 `pricing_hold`가 출력된다.

이후 `link`와 `plan`을 사용하고 `apply|reconcile|rollback --market coupang --account gogane|woojoo ...`로 실행한다. 기본 preview이며 `--execute`만 전송한다. 계정마다 같은 영속 저널을 사용한다. 사용자·다른 자동화가 가격·상태·옵션 식별자를 바꾼 경우 보류한다. 가격 또는 상태 한 필드만 바꾸며 변경 후 재조회가 다르면 미확인 상태로 남긴다.

### ESM 양식 관측

실제 로그인 계정의 `상품 조회/수정 > 판매가 설정 > 엑셀 일괄 수정 > 양식 다운로드`에서 기존 상품 가격 수정용 양식을 확보했다. `Sheet1`의 1~5행을 보존하고 6행부터 B열에 사이트 상품번호, C열에 판매가를 넣는다. 10원 단위, 최대 500개. 신규 일반배송 등록 양식(8행부터)과 다르다. 원본 파일·계정별 목록은 비공개 저장 파일로 보관한다. 이 PR은 업로드나 실제 반영을 수행하지 않았다.

계획은 1시간, 원가·환율 증거는 24시간을 넘으면 재확인한다. 형식 및 필요한 필드는 `tests/test_percenty_takeover.py`의 격리 시험 자료로 확인한다. 시험 자료를 운영 가격으로 쓰지 않는다.

## 아직 완료하지 않은 범위

- 운영 상품 목록과 퍼센티 원본의 실제 전체 대조·기존 운영 sourcing_map 반영. 새 인수맵 형식은 기존 레거시 sourcing_map 파일을 자동 대체하지 않는다.
- 옵션별 원가가 필요한 네이버 상품 처리, 쿠팡 전체 목록 탐색·활성 쿠폰 처리/자동 재검증, ESM 목록 전체 내보내기/정확 연결/가격 양식 작성·업로드·결과 재조회 또는 승인된 판매자 API.
- 타오바오·1688·테무·알리·아마존의 자동 현재가 수집. 정규화된 증거 입력은 지원하지만 이 PR은 해당 사이트의 실시간 수집 성공을 보장하지 않는다.
- Shopify HTTP 조회의 운영 상품별 검증, 환율/운임 자동 공급.
- 운영 마켓 전송·404 중지·실제 되돌리기 증거, 이후 신규 등록·재고 동기화와 스케줄 연결.
- 전체 테스트 및 필수 CI, 볼트 최신 결과 기록, 병합·배포.

부분 구현을 전체 이전 완료로 표시하지 않는다. 운영 실증 전 세션편지에 `✅ 처리`를 달지 않는다.

## 모닝 브리핑 전달 확인

기존 브리핑은 Telegram 응답을 검사하지 않아 HTTP 오류도 작업 성공으로 끝날 수
있었다. 브리핑 전용 `telegram_receipt.send_checked`는 HTTP200, `ok=true`,
정수 message_id, 요청한 수신방 일치를 확인한 뒤에만 accepted 영수증을 출력한다.
누락 자격·거절·손상 응답·타임아웃은 CLI와 예약 작업을 실패로 종료한다.
리다이렉트나 자동 재전송은 하지 않으며 오류문에 토큰/응답본문/수신방을 싣지 않는다.
accepted는 Telegram 서버 접수이며 사용자의 열람을 뜻하지 않는다.
기존 07:00 KST 일정과 수신 대상은 변경하지 않았다. 수동 확인 발송도 하지 않는다.

## 참조

- 기존 운영 도구 `price_audit_1130`, `price_fix_1211`, `restop_1212`, `unkfix_1212`, `nv_m27_1212`, `nv_list_1212`의 ID 연결·마진식·릴레이 방식 검토. top-level 실행 코드가 있는 도구는 import/exec하지 않는다.
- [네이버 상품 목록](https://apicenter.commerce.naver.com/docs/commerce-api/current/search-product)
- [네이버 상품 수정](https://apicenter.commerce.naver.com/docs/commerce-api/current/update-channel-product-product)
- [Shopify Ajax 상품](https://shopify.dev/docs/api/ajax/reference/product)
- [쿠팡 옵션 재고/가격/상태](https://developers.coupang.com/ko/api/products/query-quantitypricestatus-by-product-items), [옵션 가격 변경](https://developers.coupang.com/ko/api/products/changing-price-of-each-item-of-a-product), [상품 조회](https://developers.coupang.com/en/api/products/querying-product).
- [ESM 가격 API](https://etapi.gmarket.com/186): 마스터 상품번호의 가격 전용 GET/PUT. 승인된 계정 인증과 실제 응답 계약 확인 전 전송하지 않는다.
- [ESM 가격 Excel](https://cs.esmplus.com/cs/content/212): 현재 계정에서 내려받은 양식의 첫 5행 보존, 사이트 상품번호 사용(마스터 번호 금지), 6행부터 최대 500개. 양식을 임의 생성하거나 업로드 결과만으로 실제 반영을 단정하지 않는다.

### 운영 줄 결과
없음. 이 문서는 코드 검증 범위이며 운영 반영 보고가 아니다.

## 쿠팡 목록 탐색 추가

`coupang-inventory --account gogane|woojoo --output <새 파일>`은 공식 페이징 API를 끝까지 조회한 뒤 상품 상세의 옵션 ID와 판매자 관리코드를 연결한다. 반환 파일에는 listings와 held를 함께 보존한다. 페이지 오류·순환·중복 상품/옵션은 전체 실행 실패, 개별 상세 오류나 미발급 옵션은 held로 기록한다. held가 남은 스냅샷을 link/detail/plan에 넣으면 거부한다. 목록 완주는 거래 시점 일관성을 보장하지 않으며 가격 계산 전 새 상세 조회와 쿠폰 증거가 여전히 필요하다. 자동 원본 옵션 추정이나 가격/재고 전송은 하지 않는다.

계약 출처: https://developers.coupang.com/ko/api/products/product-list-paging-query (공식 이전 문서의 응답 nextToken 빈 문자열 종료 계약도 대조). 운영 계정 전체 조회 실증은 아직 미완료.

### 중단 지점부터 상품 목록 이어받기

`coupang-discover --account gogane|woojoo --pages 10`은 기존 PostgreSQL의
`percenty:discovery:v1:coupang:<account>`에 부모 상품 페이지와 다음 토큰을
매번 커밋한다. 같은 명령을 다시 실행하면 저장된 페이지 다음부터 진행한다.
한 번에 1~100페이지, 페이지당 최대100행, 성공 응답 이후 최소2.5초 간격이다.
별도 계정 자격을 사용하며 마켓 GET 외의 요청은 보내지 않는다.

같은 DB를 쓰는 이 명령의 동시 실행은 계정별 세션 advisory lock으로 막는다.
연결은 앱의 `DATABASE_URL`(없으면 기존 `SUPABASE_DB_URL`)을 사용하며 세션 연결이
필요하다. 6543 트랜잭션 풀러 및 알려진 transaction pooler 주소는 거부한다.
별도 `DATABASE_URL_DIRECT`로 폴백하거나 포트를 추측해 바꾸지 않는다.
운영에서 DIRECT와 런타임 DB가 달랐으므로 조회 체크포인트를 런타임 저장소에
명시적으로 고정했다. 기존 가격 변경 저널의 저장 위치는 이번 수정으로 옮기지 않는다.
요청 직전 in_flight를 커밋하여 DB 저장 실패 때 호출하지 않고, 프로세스 중단
후에는 마지막 요청 시각부터 최소30분 대기한다. API 오류(429 포함)는 그 자리에서
중단하고 30분 대기를 영속 저장한다. 자동 재시도·대기 예약·백그라운드 반복은 없다.
다음 실행에서도 대기 중이면 마켓 호출 없이 상태만 출력한다. 이 대기는 회복 보장이
아니며 여러 DB·기존 작업·다른 서버의 전체 호출량 제한을 대체하지 않는다.

계정/업체 불일치·중복 ID·토큰 순환·손상된 페이지·24시간 초과 미완성 조회는
차단한다. 잘못된 새 페이지는 저장하지 않고 앞서 검증한 페이지를 보존한다.
완료된 조회는 같은 결과를 반환하며 자동으로 새 조회를 시작하거나 덮어쓰지 않는다.
운영 원본 페이지는 DB에만 보관하며 공개 저장소/CLI 출력에 포함하지 않는다.

결과는 `scope=seller_products_only`다. 부모 페이지가 끝나도 옵션 상세/관리코드
전수 대조는 수행하지 않아 `details_complete=false`와 보류 사유를 유지한다.
기존 `link/detail/plan` 입력으로 쓰면 거부된다. API가 원자적 스냅샷을 제공하지
않으므로 조회 중 상품 추가/삭제에 따른 누락 부재까지 증명하지 않는다.
실제 가격 작업에는 새 옵션 조회와 원본·쿠폰·원가 근거가 계속 필요하다.

## 쿠팡 적용 즉시할인 쿠폰 전수 조회

`coupang-coupons --account gogane|woojoo --output <새 파일>`은 적용 중인 즉시할인 쿠폰과 각 쿠폰의 적용 옵션을 GET으로만 조회한다. 쿠폰 목록은 1페이지부터, 옵션 목록은 0페이지부터 조회하며 모든 페이지의 수량·총건수·정체성·상태를 검증한다. 누락·중복·페이지 수 변경·API 오류는 실패 처리하고 완성 파일을 만들지 않는다. 마지막에 쿠폰 목록을 다시 대조한다. 출력 파일은 0600 권한이며 기존 파일을 덮어쓰지 않는다.

이 조회는 `APPLIED` 즉시할인 쿠폰만 포함한다. 다운로드 쿠폰·대기 쿠폰·다른 판촉까지 부재를 증명하지 않으며, `seller_coupon_absence_proven`은 항상 false다. 가격 변경용 `coupon_evidence`로 사용할 수 없다. 조회 도중 옵션이 바뀔 수 있어 원자적 스냅샷도 보장하지 않는다. 할인 적용 상품을 확인하기 위한 운영 자료이며 자동 가격 전송을 추가하지 않는다.

계약 출처: 쿠팡 OpenAPI 「즉시할인쿠폰 목록 조회(status)」 및 「즉시할인쿠폰 아이템 조회(status)」. 전자는 `/v2/providers/fms/apis/api/v2/vendors/{vendorId}/coupons`, 후자는 `/v2/providers/fms/apis/api/v1/vendors/{vendorId}/coupons/{couponId}/items`다.

쿠팡 호출 기본값은 과거 7/s에서 1/s로 낮췄다. [2026-03-17 공식 정책](https://developers.coupang.com/ko/notices/optimization-and-adjustment-of-open-api-rate-limiteffective-march-17th2026?market=KR)은 일부 API의 10/s→5/s 조정을 안내한다. 기존 MARKET_RPS_COUPANG 오버라이드는 유지되므로 운영 실제 설정을 따로 확인한다. 프로세스별 제한이어서 다른 서버의 동시 호출까지 합산하지 않으며 429 무발생을 보장하지 않는다. 이번 조회 명령은 429에서 재전송 없이 중단하며, 부분 결과를 완전한 파일로 저장하지 않는다.

## ESM 가격 파일 준비

`scripts/esm_price_export.py --template <공식 기존가격양식.xlsx> --plans <선별한 가격계획 배열.json> --audits <사이트 확인증거.json> --output <새파일.xlsx>`는 파일만 작성한다. 업로드·운영 반영 기능은 아니다.

실제 확보한 기존 수정 양식의 SHA256을 대조한다. 1~5행을 보존하고 B6부터 사이트 상품번호, C6부터 가격을 기록한다. 신규등록 양식·변경된 미확인 양식은 거부한다. 한 계정/한 사이트별 최대 500개, 기존 파일 덮어쓰기 금지. 계획 변조·시간 만료·중복·현재 가격 불일치·할인 미확인은 중단한다.

`audits`는 plan key별 `{market, account, site_product_id, id_kind: "site_product_id", seller_code, sale_price, observed_at, seller_discount_active: false, evidence}`이다. 사이트에서 실제 확인한 증거만 넣는다. 마스터 번호를 사이트 번호로 추측하지 않는다. 활성 할인 상품의 역산은 미지원이다. 이 증거는 운영자 입력이며 ESM API 자동 검증은 아니다. 실제 업로드 직전 재조회와 업로드 후 반영 확인은 여전히 별도 필수다.

로컬 검사: 관련 unittest 77개 통과. 보존한 실제 양식에 격리된 시험값을 넣어 첫 5행과 출력 열을 대조했고 시험 출력은 폐기했다. 실제 상품 파일 작성·업로드 실증은 아직 없다.

## 재배포를 견디는 변경 기록

운영 CLI는 기본적으로 기존 PostgreSQL `app_state`의 `percenty_takeover:journal:v1:<market>:<account>`에 기록한다. 세션 연결 `DATABASE_URL_DIRECT`가 필요하며 트랜잭션 풀러 6543 포트·미설정·DB 오류는 차단한다. 메모리나 임시 파일로 폴백하지 않는다. 새 테이블/DDL은 없다.

계정별 전용 세션의 PostgreSQL advisory lock으로 여러 인스턴스의 인수 작업을 직렬화한다. 각 prepared/결과 이벤트는 별도로 커밋한 뒤 다음 단계로 진행한다. 프로세스 중단 뒤에도 prepared가 남아 같은 상품의 재전송을 막고, 다시 연결해 reconcile한다. 잠금 경합은 기다리거나 자동 재전송하지 않고 journal_busy로 종료한다. 계정이 다른 기록이나 손상된 기록은 사용하지 않는다.

Render에서는 `--journal /tmp/...` 같은 로컬 파일 경로를 거부한다. Render 외부의 영속 호스트에서는 명시적 `--journal`을 계속 지원한다. 기존 파일 저널의 미확인 작업을 버리고 새 PG 저널로 바꾸면 안 된다. 먼저 기존 저널에서 결과를 해소하고 보존해야 한다. PG 저널은 별도 기존 가격 자동화의 전송 잠금까지 대체하지 않으므로 마켓 전송 직전 값 대조도 유지한다.

실제 PG 계약은 CI pg-suite의 `test_percenty_takeover_pg_live.py`에서 격리 스키마로 검사한다. 두 세션의 경합, 외부 세션에서 prepared 커밋 관측, 중단 후 재접속·기록 보존을 확인한다. 시장 상품 전송은 테스트하지 않는다. 근거: https://www.postgresql.org/docs/current/explicit-locking.html#ADVISORY-LOCKS
