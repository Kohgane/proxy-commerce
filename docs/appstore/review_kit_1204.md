# 고가브릿지 아이폰 앱 — 심사까지 남은 것 (12-04 초안 · CC가 채움 · 오너는 확인만)

앱: **고가브릿지** · 번들 `org.kohgane.gogabridj` (공유 확장 `org.kohgane.gogabridj.share`) · 팀 `J6TH5PRA9L`(AASA에 공개된 값)
서버: `https://kohganepercentiii.com` · 이미 들어간 것 — 앱 로그인 교환(`/auth/app/exchange`) · 공유 수집 · 푸시(APNs 키 4칸 렌더에 있음) · AASA(applinks · webcredentials).

---

## 1. Apple로 로그인 — 오너가 애플 개발자 화면에서 할 일(칸별)

구글·카카오·네이버 로그인을 쓰는 앱은 심사 지침 4.8에 따라 「Apple로 로그인」도 있어야 한다. 서버 코드(`src/auth/providers/apple.py`)와 앱(12-04부터 앱 안 로그인 목록에 `apple` 포함)은 준비돼 있다. 비어 있는 것은 아래 키 4칸뿐이다.

| 순서 | 애플 개발자 화면 | 넣을 것 / 고를 것 | 나오는 값 → 렌더 env 이름 |
|---|---|---|---|
| 1 | Certificates, IDs & Profiles → Identifiers → 앱 ID `org.kohgane.gogabridj` | Capabilities에서 **Sign In with Apple** 체크 → Save | — |
| 2 | Identifiers → ＋ → **Services IDs** | Description: 고가브릿지 웹 로그인 · Identifier 예: `org.kohgane.gogabridj.web` | 이 Identifier → **`APPLE_CLIENT_ID`** |
| 3 | 방금 만든 Services ID → Sign In with Apple **Configure** | Primary App ID: `org.kohgane.gogabridj` · Domains: `kohganepercentiii.com` · **Return URLs: `https://kohganepercentiii.com/auth/apple/callback`** | — |
| 4 | Keys → ＋ | Key Name: 고가브릿지 Apple 로그인 · **Sign In with Apple** 체크 → Configure에서 Primary App ID `org.kohgane.gogabridj` → Register → **.p8 내려받기(한 번만 받을 수 있음)** | Key ID → **`APPLE_KEY_ID`** · .p8 파일 내용 전체 → **`APPLE_PRIVATE_KEY`** |
| 5 | 화면 오른쪽 위 계정 이름 아래 | Team ID(10자리) | → **`APPLE_TEAM_ID`** |

- 렌더(운영 앱 서비스) → Environment에 위 4칸을 넣고 저장 → 자동 재배포.
- **값은 채팅·outbox에 싣지 않는다.** .p8은 줄바꿈 그대로 붙여 넣어도 된다(코드가 `\n`을 줄바꿈으로 바꿈).
- `APPLE_CLIENT_SECRET`은 비워 둔다 — 코드가 Team ID·Key ID·.p8로 매번 만든다(6개월 만료 걱정 없음).

### 넣은 뒤 검증 순서(CC가 한다 — 오너는 3번만)
1. CC: 진단 `envready`로 4칸이 「있음」인지(이름만).
2. CC: `/auth/login?diag=1`(관리자 화면)에서 애플 줄이 「설정됨」인지 · `/auth/apple/start`가 appleid.apple.com으로 넘어가는지(브라우저 없이 302 주소만 확인).
3. 오너: 아이폰 앱 → 로그인 화면 → **「애플로 계속하기」** → Face ID → 대시보드가 뜨면 끝(처음 한 번은 이메일 가리기 선택 창이 뜸).
4. CC: 서버 로그에서 `/auth/apple/callback` 200 · `/auth/app/exchange` 성공 한 줄 확인 → 결과를 outbox에.

※ 앱 안 애플 로그인은 지금 **웹 로그인 창(ASWebAuthenticationSession)** 으로 연다 — 구글·카카오·네이버와 같은 길. 심사에서 「네이티브 Apple 버튼(AuthenticationServices)」을 요구하면 그때 앱 쪽 버튼을 바꾼다(서버는 같은 키를 쓴다).

---

## 2. 심사 제출 자료 초안

### 앱 이름 · 부제
- 이름: **고가브릿지**
- 부제(30자): 해외 상품 수집부터 마켓 등록까지
- 영어 부제: Collect overseas products, list them in Korea

### 설명 — 한국어
> 해외 쇼핑몰에서 본 상품을 휴대폰에서 바로 담아 두고, 번역·가격 계산·마켓 등록까지 이어서 하는 1인 셀러용 앱입니다.
>
> · 쇼핑 앱이나 사파리에서 **공유 → 고가브릿지**를 누르면 상품이 내 수집 목록에 들어갑니다.
> · 담은 상품은 사진·옵션·가격을 확인하고 고친 뒤 스마트스토어·쿠팡 등에 등록할 수 있습니다.
> · 마켓에서 반려되거나 주문이 들어오면 알림으로 알려 드립니다.
> · 처음 쓰는 분은 앱 안의 「시작 가이드」를 따라 마켓 연결부터 해 보세요.
>
> 고가브릿지 계정이 있어야 쓸 수 있습니다(구글·카카오·네이버·애플로 가입).

### Description — English
> A tool for solo cross-border sellers: save a product you find on an overseas store straight from your phone, then translate, price and list it on Korean marketplaces.
>
> · Tap **Share → gogabridj** in Safari or a shopping app to add the product to your collection.
> · Review photos, options and price, then list it on Naver Smart Store, Coupang and more.
> · Get a notification when a marketplace rejects a listing or an order comes in.
>
> A gogabridj account is required (sign up with Google, Kakao, Naver or Apple).

### 키워드(100자)
구매대행,해외직구,스마트스토어,쿠팡,상품수집,셀러,번역,마켓등록,위탁판매,소싱

### 주소
| 칸 | 주소 | 상태 |
|---|---|---|
| 지원 URL | `https://kohganepercentiii.com/contact` | 공개 페이지 있음(`public_site.views.contact`) |
| 개인정보처리방침 URL | `https://kohganepercentiii.com/privacy` | 있음 |
| 마케팅 URL(선택) | `https://kohganepercentiii.com/` | 있음 |

### 연령 등급 설문 답(전부 「없음」 → 4+)
만화·실사 폭력 없음 · 성적 콘텐츠 없음 · 욕설 없음 · 약물·음주·흡연 없음 · 공포 없음 · 도박 없음(모의 도박 포함) · 의료 정보 없음 · **제한 없는 웹 접근: 아니오**(앱은 우리 사이트만 열고, 바깥 링크는 사파리로 보냄 — `GogabridjApp.swift` 링크 처리) · 사용자 생성 콘텐츠 공개 공유 없음.

### 앱 개인정보(App Privacy) 답
- 수집함: **연락처 정보 — 이메일**(로그인 · 계정과 연결 · 추적 아님) · **식별자 — 사용자 ID**(계정과 연결) · **진단 — 크래시 없음**(수집 안 함).
- 광고·추적: 하지 않음(ATT 창 없음).
- 사진·카메라·마이크: 사용자가 고른 것만 올림(기기 밖으로 보낼 때만 · 권한 문구는 project.yml에 한국어로 있음).

### 심사 메모(Review Notes)
> This app is a companion to the gogabridj web console for cross-border sellers.
> Test account: **(오너가 만들어 적음 — 아래 「오너 손」)** / password: (오너가 적음)
> How to test: 1) Sign in. 2) Open Safari, go to any product page (e.g. an Amazon product), tap Share → gogabridj → "담았어요" appears. 3) In the app, open 수집한 상품 to see the item. Marketplace listing requires the seller's own marketplace API keys, so the test account has none connected; the listing screen will show that state honestly.
> Sign in with Apple is available on the login screen.

### 스크린샷 찍을 화면(6.7형 · 6.5형 각 5장 — 오너가 실기기에서 또는 CC가 시뮬레이터 캡처로)
1. 대시보드 첫 화면(「오늘 할 일」 · 상품 현황)
2. 사파리 공유 시트에 「고가브릿지」가 보이는 장면 → 「담았어요」
3. 수집한 상품 목록(썸네일 줄)
4. 상품 편집 드로어(사진 · 옵션 · 가격)
5. 알림 화면(반려·주문 알림 예 — 실제 데이터 아닌 시험 계정 것)

**12-04 오후 찍어 둔 것(`docs/appstore/screens/` · 시험 계정 자료 · 6.7형 1290×2796 · 6.5형 1242×2688):**

| # | 화면 | 6.7형 | 6.5형 | 비고 |
|---|---|---|---|---|
| 1 | 대시보드 첫 화면 | `appstore-6.7-1-dashboard.png` | `appstore-6.5-1-dashboard.png` | |
| 2 | 사파리 공유 시트 → 「담았어요」 | — | — | **오너 몫** — 공유 시트는 iOS 화면이라 웹 캡처로 못 찍음(실기기 · 시뮬레이터) |
| 3 | 수집한 상품 목록 | `appstore-6.7-3-collected.png` | `appstore-6.5-3-collected.png` | |
| 4 | 상품 편집 드로어 | `appstore-6.7-4-edit.png` | `appstore-6.5-4-edit.png` | |
| 5 | 알림 | `appstore-6.7-5-notifications.png` | `appstore-6.5-5-notifications.png` | 앱에 알림 「받은 함」 화면이 없어 **알림 설정** 화면 — 받은 알림 목록 장면이 필요하면 실기기 알림 센터 캡처(오너 몫) |

정직 메모: 위 4장은 앱 웹 화면을 그 크기 브라우저로 찍은 것(상단 상태 막대 없음). 애플은 앱 화면이면 받지만, 실기기 캡처로 바꾸면 더 자연스럽다.

---

## 3. 실기기 확인 — 오너가 한 번에 볼 체크 6줄

- [ ] 1. 앱 열기 → **애플로 계속하기**(키 넣은 뒤) 또는 기존 로그인 → 대시보드가 뜬다
- [ ] 2. 사파리에서 아마존 상품 → **공유 → 고가브릿지** → 「담았어요」가 뜨고 앱 「수집한 상품」 맨 위에 그 상품
- [ ] 3. 알리 **짧은 링크**(a.aliexpress.com/…)를 공유 → 같은 「담았어요」 · 목록에 원래 상품 이름으로 들어감
- [ ] 4. 아마존 **a.co 짧은 링크** 공유 → 같은 결과
- [ ] 5. 알림 한 통이 오면(반려·하루 요약) **알림 탭 → 그 화면**(하루 요약은 「오늘 누를 것」 묶음)이 바로 열린다
- [ ] 6. 앱을 완전히 닫았다 다시 열어도 로그인이 유지된다(공유 확장도 로그인 상태 — 키체인 공유)

결과는 줄 번호만 알려 주시면(「2·5 안 됨」) CC가 그 줄 서버 기록을 읽어 원인을 찾는다.
