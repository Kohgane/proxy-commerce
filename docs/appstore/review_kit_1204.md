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

### 앱 개인정보(App Privacy) 답 — 12-04 코드·DB 전수로 확정(감독이 이 표대로 App Store Connect에 넣음 · 게시 전 오너 확인)

**전제(코드로 확인):** 아이폰 앱(`mobile/ios`)은 셀러 콘솔 웹(`/seller/m`)을 감싼 셸 + 공유 확장이다. 외부 SDK 0개(`project.yml`에 패키지 없음 — 분석·광고·크래시 도구 없음). 앱 안에서 보이는 웹 화면이 모으는 것도 「앱이 수집」으로 본다. 앱 안 결제 없음(앱에서는 결제 화면 `/seller/billing` 대신 결제 버튼이 없는 「요금제와 사용 한도」 `/seller/usage`가 열린다 · `src/utils/app_shell.py`).
**추적(Tracking): 전부 「아니요」** — IDFA·ATT 없음 · 다른 회사 데이터와 엮지 않음 · 데이터 브로커 없음. **용도: 전부 「앱 기능」**(분석·광고·개인화 마케팅 용도 없음).

| # | 애플 분류 › 유형 | 우리 데이터 | 용도 | 계정과 연결 | 추적 | 근거(파일·테이블) |
|---|---|---|---|---|---|---|
| 1 | 연락처 정보 › 이메일 주소 | 가입·로그인 이메일(소셜 로그인 제공자가 준 이메일 포함) · 확인/재설정 메일 받는 곳 | 앱 기능 | 예 | 아니요 | `user_identities.email` · `password_accounts.email` · 메일 발송 Resend(`api.resend.com`) |
| 2 | 연락처 정보 › 이름 | 소셜 로그인 표시 이름(구글 name · 카카오 nickname · 네이버 name · 애플 name) | 앱 기능 | 예 | 아니요 | `user_identities.display_name` · `src/auth/providers/{google,kakao,naver,apple}.py` |
| 3 | 연락처 정보 › 이름 · 전화번호 · 물리적 주소 | **셀러의 고객** 정보 — 주문 구매자 이름·전화·주소(가린 값만 저장) · 「통관고유부호」 화면에 셀러가 입력한 고객 이름·전화(원값) · 구매대행 주문 고객 이메일 | 앱 기능 | 예(그 셀러 계정 아래) | 아니요 | `orders.buyer_*_masked` · `pccc_store`(`name·phone·pccc`) · `proxy_orders.email` |
| 4 | 식별자 › 사용자 ID | 계정 ID(`user_id`) · 소셜 로그인 제공자 식별값 · 텔레그램 chat_id(봇 연결한 셀러만) | 앱 기능 | 예 | 아니요 | `user_identities` · `password_accounts.user_id` · `telegram_links.chat_id` |
| 5 | 식별자 › 기기 ID | 아이폰 알림 기기 토큰(APNs) | 앱 기능 | 예 | 아니요 | 앱 `GogabridjApp.swift` `sharePushToken` → `POST /api/push/apns/register` → `src/notifications/apns.py`(`app_state` 사용자별) |
| 6 | 사용자 콘텐츠 › 사진 또는 비디오 | 셀러가 앨범·카메라로 고른 상품 사진 | 앱 기능 | 예 | 아니요 | `views.py` 사진 올리기(`request.files["photos"]`) → `image_pipeline.upload_bytes`(Cloudinary) |
| 7 | 사용자 콘텐츠 › 기타 사용자 콘텐츠 | 담은 상품 자료(링크·제목·가격·옵션·상세·사진 주소) · 공유 시트로 보낸 글/링크/제목 · 「담기」를 누른 클립보드 링크 | 앱 기능 | 예 | 아니요 | `collect_history`(user_id) · 공유 확장 `ShareViewController.swift` → `POST /seller/collect/share` · 클립보드는 `detectPatterns`로 링크인지만 보고 「담기」 때 읽음 |
| 8 | 검색 기록 | 소싱 검색어(네이버 쇼핑 검색에 보냄 · 요청 기록에 남음) · 저장한 소싱 키워드(Watch) | 앱 기능 | **아니요**(검색어·Watch 모두 사용자 ID 없이 저장 — Watch 저장소에 셀러 칸 없음) | 아니요 | `sourcing/naver_shopping.search_domestic` · `sourcing/pipeline.get_watch_store().add`(platform·keyword·가격대만) |
| 9 | 사용 데이터 › 제품 상호 작용 | 기능 사용 횟수(번역·사전검증 무료 한도) | 앱 기능 | 예 | 아니요 | `usage_meter.py`(`usage:*` 셀러·월별) |
| 10 | 진단 › 기타 진단 데이터 | 요청 기록(IP·User-Agent·요청 경로·상태·응답 시간 — 쿠키·키·토큰은 가림) | 앱 기능(오류 확인·보안) | **아니요**(사용자 ID 안 남김) | 아니요 | `src/middleware/request_logger.py`(`remote_addr`·`request_headers` 가림 → 호스팅 로그) |
| 11 | 기타 데이터 | 마켓 API 키(암호문) · 개인 API 토큰(해시) · 비밀번호(해시) · 패스키 공개키 | 앱 기능 | 예 | 아니요 | `market_links.enc_blob` · `user_tokens` · `password_accounts.password_hash` · `passkey_store` |

**신고 안 함(수집하지 않음 · 근거):**
- 위치(정밀·대략) — 위치 권한·API 없음. IP로 위치를 뽑지 않음.
- 연락처(주소록) · 건강·피트니스 · 금융 정보 · 민감 정보 · 메시지(이메일·SMS 본문) · 오디오 · 게임 플레이 — 해당 코드 없음. (마이크 권한 문구는 웹 영상 올리기 대비 · 녹음 저장 없음)
- 구매 항목 › 구매 내역 — 앱 안 결제 없음(앱에서는 결제 화면 대신 「요금제와 사용 한도」만 열린다).
- 진단 › 크래시 데이터 · 성능 데이터 — 크래시·성능 수집 SDK 없음.
- 광고 데이터 · 기기 광고 식별자(IDFA) — 없음(ATT 창 없음).
- 브라우징 기록 — 다른 사이트 방문 기록을 모으지 않음(공유로 보낸 링크 1개만 = 7번).

**App Store Connect에 넣는 순서:** 「데이터를 수집합니까」 예 → 위 11줄의 유형 체크(연락처 정보: 이메일·이름·전화번호·물리적 주소 / 식별자: 사용자 ID·기기 ID / 사용자 콘텐츠: 사진 또는 비디오·기타 사용자 콘텐츠 / 검색 기록 / 사용 데이터: 제품 상호 작용 / 진단: 기타 진단 데이터 / 기타 데이터) → 각 유형 용도 「앱 기능」만 → 「사용자 신원과 연결」 = 8번(검색 기록)·10번(진단)은 아니요 · 나머지 예 → 「추적에 사용」 전부 아니요.
**감독·오너 판단 1곳:** 3번(셀러의 고객 정보)을 「연락처 정보」로 신고하면 스토어 라벨에 「이름·전화번호·주소」가 뜬다 — 앱 사용자 본인 것이 아니라 셀러가 처리하는 고객 정보지만, 애플은 앱이 모으는 다른 사람 정보도 신고하라고 해서 **신고 권장**(빼면 과소 신고).
- 계정 삭제: 앱 안 `/seller/me/delete`(심사 5.1.1(v)) · 개인정보처리방침 `/privacy` 12-04 보완판(위 표와 같은 항목 · 받는 곳 · 국외 이전).
- 사진·카메라·마이크·Face ID 권한 문구: `project.yml` 한국어(사용자가 고른 것만 올림).

### 심사 메모(Review Notes)
> This app is a companion to the gogabridj web console for cross-border sellers.
> Test account: **(오너가 만들어 적음 — 아래 「오너 손」)** / password: (오너가 적음)
> How to test: 1) Sign in. 2) Open Safari, go to any product page (e.g. an Amazon product), tap Share → gogabridj → "담았어요" appears. 3) In the app, open 수집한 상품 to see the item. Marketplace listing requires the seller's own marketplace API keys, so the test account has none connected; the listing screen will show that state honestly.
> Sign in with Apple is available on the login screen.

### 스크린샷 크기 — 12-05 바로잡음(App Store Connect가 지금 받는 칸)

| 칸 | 받는 크기(세로) | 우리 파일 | 비고 |
|---|---|---|---|
| iPhone | **1179×2556** 또는 **1206×2622** | `appstore-iphone1179-1~4-*.png`(1179×2556) | 12-04의 6.7형 1290×2796은 이 칸에 안 맞았다 — 감독이 1179×2556으로 줄여 올림. 같은 비율(0.4613)이라 같은 화면을 줄인 것 |
| ~~iPad 13형~~ | ~~2064×2752~~ | `screens/superseded_1205_ipad/appstore-ipad13-1~4-*.png`(보관) | **12-05 오후 3: 아이폰 전용(빌드 106)으로 감 — 이 칸 없음.** 4장은 superseded로 옮김 |
| (예전) 6.7형 1290×2796 · 6.5형 1242×2688 | — | `appstore-6.7-*` · `appstore-6.5-*` | 원본 보관(줄인 파일의 원본) |

#### (superseded) 아이패드 13형 4장 — 12-05 오후 · 12-05 오후 3 아이폰 전용 결정으로 안 씀(`screens/superseded_1205_ipad/`)
| # | 화면 | 파일 | 보이는 것 |
|---|---|---|---|
| 1 | 대시보드 | `appstore-ipad13-1-dashboard.png` | 왼쪽 메뉴 · 수집 6 · 등록 완료 5 · 미등록 1 · 마켓별 현황 「내 스토어」 쿠팡 3 · 스마트스토어 2 |
| 2 | 수집한 상품 | `appstore-ipad13-2-collected.png` | 상품 6 · 사진 썸네일 · 쿠/스 뱃지 |
| 3 | 편집(썸네일 탭) | `appstore-ipad13-3-edit-photos.png` | 대표 사진 · 마켓 등록본 「내 스토어」 승인완료/판매대기 |
| 4 | 번역 전후 | `appstore-ipad13-4-translate.png` | 「빈티지 가죽 브리프케이스 그레이」 · 원문 「ヴィンテージ レザー ブリーフケース グレー」 · 영문 상품명 |

노출 확인(아이폰과 같은 방법 — 보이는 글자 전부 + 마크업): 4장 모두 **가게 이름 0 · 전화 0 · 이메일 0 · 보이는 주소 0**. 마크업에만 바닥글 「상호 고가네」(사업자 표기 · 화면 밖)·상품 링크 `shop.example.com`(href).
찍기 전에 바로잡은 두 가지: ① 위 줄에 「OAuth 로그인 · 이메일 로그인」 → 로그인 상태로 찍음(심사관은 로그인 뒤 본다) ② 「오션」(수출 레인 이름) → 찍는 브라우저가 영어여서 레인이 수출로 잡힘 · 한국어(로드)로 찍음. 이름 칸은 비워 「나 · 계정」.

#### 아이패드에서 — 화면·동작(심사관이 아이패드로 열어 본다)
- 화면: 넓은 화면에선 **왼쪽 메뉴가 있는 넓은 배치**(폰 배치가 늘어나지 않음 · 하단 탭 없음). 앱 설정이 세로 고정 · 전체 화면(`UIRequiresFullScreen`)이라 가로·분할 화면 없음.
- 공유 확장: 같은 빌드에 들어 있고 기기 대상도 겸용으로 잡힘 → 아이패드 공유 시트에 나옴(**실기기 확인 못 함** — 아이패드 없음).
- 로그인: 아이폰과 같은 웹 로그인 화면(애플·구글·카카오·네이버·이메일) — 화면 폭만 다름(**실기기 확인 못 함**).
- 수집한 상품: 위 2번 그대로 열림(브라우저 1032pt 폭 · 아이패드 앱 꼴로 확인).
- 보이는 흠(막지는 않음): 사진 칸 안내 「마우스 올리면 삭제·대표지정」(터치 기기 문구) · 왼쪽 메뉴 「고가수집기 다운로드」(크롬 확장 — 아이패드에선 못 깜) · 목록 제목이 넓은 화면에서도 짧게 잘림.

#### 기기 대상 — 12-05 오후 3 결정: 아이폰 전용(빌드 106)
- 두 타깃(앱·공유 확장) `settings.base`에 `TARGETED_DEVICE_FAMILY: "1"` → 빌드 **106** 업로드(볼트 실행 #6 · 2026-12-05 17:43 KST 「Uploaded Gogabridj · EXPORT SUCCEEDED」).
- UIDeviceFamily 확인: 106을 만든 커밋(볼트 `394ec378`)을 서명 없이 다시 빌드해 Info.plist를 읽음(실행 `gogabridj-device-check` #1) — 앱 `[1]` · 공유 확장 `[1]` · 빌드 설정 두 타깃 `TARGETED_DEVICE_FAMILY = 1`. ※올라간 ipa 자체를 읽은 건 아님(내보내기가 바로 업로드라 로컬에 안 남음) — 다음 빌드부터는 업로드 잡이 같은 묶음(xcarchive)에서 읽어 요약에 남긴다.
- ASC에서 버전의 빌드를 **106**으로 바꾸면 아이패드 스크린샷 칸이 없어진다(아이패드에선 아이폰 앱 호환 모드로 열림).

#### (이전) 기기 대상 — 아이패드 지원을 유지할지(감독 결정)
- `project.yml`(볼트 `apps/gogabridj-ios` · 레포 `mobile/ios` 같음)의 프로젝트 칸은 `TARGETED_DEVICE_FAMILY: "1"`(아이폰만)이다. 그런데 XcodeGen이 **타깃 칸에 iOS 기본값 `TARGETED_DEVICE_FAMILY: '1,2'`를 넣고**(XcodeGen `SettingPresets/Platforms/iOS.yml`), 타깃 칸이 프로젝트 칸을 이긴다 → 104·105는 **아이폰·아이패드 겸용**으로 올라갔다. 그래서 13형 아이패드 스크린샷이 필수가 됐다.
- 아이폰 전용으로 바꾸려면: 두 타깃(앱·공유 확장)의 `settings.base`에 `TARGETED_DEVICE_FAMILY: "1"` → **새 빌드(106)**가 필요하고 감독이 ASC에서 106으로 바꿔야 한다. 그러면 아이패드 칸이 없어진다(아이패드에선 아이폰 앱 호환 모드로 열림).
- 유지하면: 105 그대로 + 위 아이패드 4장 올리기.

### 스크린샷 — 12-04 저녁 다시 찍음(`docs/appstore/screens/` · 6.7형 1290×2796 · 6.5형 1242×2688 — 원본 · ASC엔 1179×2556으로 줄여 올림)

12-04 오후 4장은 대시보드 「마켓별 현황」에 오너 가게 이름(고가네·우주대행·셰고가·고코스모스)이 찍혀 못 씀 → `screens/superseded_1204pm/`로 옮김.
**원인(한 줄):** 대시보드 「마켓별 현황」 칸과 목록 뱃지 자리(고·우·셰·코)가 오너 서버 공유 계정 4개로 **고정**돼 로그인한 누구에게나 그려졌고, 연결 점도 오너 서버 키로 판정됐다 — 새로 가입한 남의 계정에도 떴다(버그, 고침).

시험 계정 자료(공유 아닌 가입자 화면): 상품 6개(실사 사진 · 한국어 제목 · 원문 제목 · 값) · 마켓 「내 스토어」 쿠팡·스마트스토어(시험 키) · 판매중 3·2 · 승인대기 1·1 · 소싱처 주소는 `shop.example.com` · 손님·주문 없음.
상단 상태 막대 자리(6.7형 54pt · 6.5형 44pt)에 9:41·신호·와이파이·배터리.

| # | 화면 | 6.7형 | 6.5형 | 보이는 것 |
|---|---|---|---|---|
| 1 | 대시보드 | `appstore-6.7-1-dashboard.png` | `appstore-6.5-1-dashboard.png` | 수집 6 · 등록 완료 5 · 미등록 1 · 마켓별 현황 「내 스토어」 쿠팡 판매중 3 · 스마트스토어 판매중 2 |
| 2 | 수집한 상품 | `appstore-6.7-2-collected.png` | `appstore-6.5-2-collected.png` | 상품 6 · 사진 썸네일 · 쿠/스 뱃지 |
| 3 | 편집(썸네일 탭) | `appstore-6.7-3-edit-photos.png` | `appstore-6.5-3-edit-photos.png` | 대표 사진 · 마켓 등록본 「내 스토어」 승인완료/판매대기 |
| 4 | 번역 전후 | `appstore-6.7-4-translate.png` | `appstore-6.5-4-translate.png` | 제목 「빈티지 가죽 브리프케이스 그레이」 · 원문 「ヴィンテージ レザー ブリーフケース グレー」 · 영문 상품명 |

정직 메모: 대시보드 맨 위 「0건 — 오늘은 손댈 게 없어요」는 시험 계정에 손댈 게 없어서 그대로 둠(반려 같은 가짜 할 일을 만들지 않음). 숫자 칸(6·5·3·2)은 같은 화면에 있다.
사파리 공유 시트 장면은 iOS 화면이라 웹 캡처로 못 찍는다 — 넣고 싶으면 실기기 캡처(오너 몫, 선택).

#### 장마다 노출 확인(가게 이름 · 손님 정보 · 소싱처 주소)

확인 방법: 찍을 때 그 화면의 **보이는 글자 전부**(`innerText`)와 **마크업**(스크립트·주석 밖)을 저장해 찾음 — 가게 이름 10개 낱말(고가네·우주대행·셰고가·고코스모스·코가네·kohgane·gogane·woojoo·chezgoga·gocosmos) · 전화번호 꼴 · 이메일 꼴 · `http` 주소.

| 장 | 가게 이름(보이는 글자) | 손님 정보(전화·이메일·이름) | 소싱처 주소(보이는 글자) | 마크업에만 있는 것 |
|---|---|---|---|---|
| 6.7-1 대시보드 | 0 | 0 | 0 | 바닥글 「상호 고가네」(사업자 표기 · 앱 화면에선 숨김 · 화면 밖) |
| 6.7-2 수집한 상품 | 0 | 0 | 0 | 같음 · 상품 링크 `shop.example.com`(href, 안 보임) |
| 6.7-3 편집(사진) | 0 | 0 | 0 | 같음 |
| 6.7-4 번역 전후 | 0 | 0 | 0 | 같음 |
| 6.5-1~4 | 0 | 0 | 0 | 6.7형과 같음 |

같은 유형으로 함께 고친 곳(공개 가입자 화면 — before/after `docs/screens/v1204e/`): 대시보드 「최근 동작」 「고가네 등록 · 고가네 상태 조회」 → 「쿠팡 …」 · 목록 뱃지 고·우·셰·코 빈 자리 → 쿠·스 · 등록 창·가격·정산·등록 결과 「코가네멀티샵」 → 「WooCommerce」. 오너·가족(공유 사용자)과 배치·요약은 예전 이름 그대로.

### 빌드 104로 심사 가도 되나 (#1087 「앱 애플 로그인」)

- 빌드 104 = 볼트 `gogabridj-testflight` 4회차(빌드 번호 = 100 + 회차) · 2026-11-25 23:27Z(11-26 08:27 KST) · 볼트 커밋 `e4775d8` 사본(`apps/gogabridj-ios`).
- #1087이 `mobile/ios`를 건드림: **1줄** — `App/GogabridjApp.swift` `oauthProvider` 목록에 `"apple"` 추가. 빌드 104 사본엔 이 줄이 **없다**(그 뒤 사본 갱신 0 · 다른 파일 차이 0).
- 104에서 그 줄이 없으면: 로그인 화면 「애플로 계속하기」가 시스템 로그인 창(ASWebAuthenticationSession) 대신 **앱 웹뷰 안에서** 애플 웹 로그인으로 넘어간다. 서버 세션 쿠키가 운영에서 `SameSite=None`이라 웹뷰 안 form_post 복귀는 될 것으로 보이나 **실기기로 확인 안 됨**.
- 엔타이틀먼트·프로파일: 앱은 애플 웹 로그인(서비스 ID)만 쓰고 `com.apple.developer.applesignin`을 넣지 않는다 → 앱 ID에 Sign in with Apple을 켠 뒤 프로파일을 새로 만들 **필요 없음**.
- 판정: **새 빌드(105)를 권함** — 심사관이 애플 로그인을 누를 가능성이 높고, 104는 그 길이 다른 로그인(구글·카카오·네이버)과 다르게 웹뷰 안에서 돈다. 올리는 법: 볼트 `apps/gogabridj-ios`를 `mobile/ios`로 맞춰 푸시하면 워크플로가 105로 TestFlight에 올린다(이번엔 안 올림 — 감독 판단 뒤).

### 심사 4.2(웹을 감싼 앱) 대비 — 심사 메모에 넣을 영어

> Beyond the web console, the app uses native iOS features: a Share Extension sends a product link from Safari or any shopping app straight into the seller's collection list (links are held in the Keychain when offline and resent when the app opens), and a clipboard prompt offers to collect a product link the seller has just copied.
> Push notifications (APNs) tell the seller when a marketplace listing, a pre-listing check or a collection job has finished, and product photos can be taken with the camera or picked from the photo library in the product editor.
> Google, Kakao, Naver and Apple sign-in run in the system authentication sheet (ASWebAuthenticationSession), and the session is shared with the Share Extension through the Keychain.

(셋째 줄의 Apple은 빌드 105부터 사실 — 104로 내면 셋째 줄에서 「and Apple」을 뺀다.)

---

## 3. 실기기 확인 — 오너가 한 번에 볼 체크 6줄

- [ ] 1. 앱 열기 → **애플로 계속하기**(키 넣은 뒤) 또는 기존 로그인 → 대시보드가 뜬다
- [ ] 2. 사파리에서 아마존 상품 → **공유 → 고가브릿지** → 「담았어요」가 뜨고 앱 「수집한 상품」 맨 위에 그 상품
- [ ] 3. 알리 **짧은 링크**(a.aliexpress.com/…)를 공유 → 같은 「담았어요」 · 목록에 원래 상품 이름으로 들어감
- [ ] 4. 아마존 **a.co 짧은 링크** 공유 → 같은 결과
- [ ] 5. 알림 한 통이 오면(반려·하루 요약) **알림 탭 → 그 화면**(하루 요약은 「오늘 누를 것」 묶음)이 바로 열린다
- [ ] 6. 앱을 완전히 닫았다 다시 열어도 로그인이 유지된다(공유 확장도 로그인 상태 — 키체인 공유)

결과는 줄 번호만 알려 주시면(「2·5 안 됨」) CC가 그 줄 서버 기록을 읽어 원인을 찾는다.
