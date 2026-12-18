# 문의 저장소 장애와 재조회 안내

모의 자료로 기존 화면의 빈 로컬 목록과 변경 후 연결 실패, 미답변 확인 성공을 비교했다. 장애 화면은 HTTP 503, 나머지는 200을 반환했다. 세 상태 모두 가로 넘침이 없었다.

| 상태 | PC | 모바일 |
|---|---|---|
| 변경 전 · 시트 대신 빈 목록 | [PC](pc-before.png) | [모바일](m-before.png) |
| 변경 후 · 저장소 장애 | [PC](pc-outage.png) | [모바일](m-outage.png) |
| 변경 후 · 미답변 확인 성공 | [PC](pc-recovered.png) | [모바일](m-recovered.png) |

공통 스타일 적용 전의 [저장소 장애와 재조회 성공 화면](https://github.com/Kohgane/proxy-commerce/blob/f75334a535b43fa4178eee1aa403bb016afb18a7/docs/screens/cs-storage-1218/README.md)도 같은 자료로 비교할 수 있다.

## 문의 저장소를 함께 쓰는 화면

같은 연결 장애를 모의로 발생시켰다. 변경 전에는 HTTP 500 오류가 표시됐다. 변경 후에는 HTTP 503 안내와 현재 주소를 GET으로 다시 여는 링크가 표시된다. 네 화면 모두 PC와 모바일에서 가로 넘침이 없었다.

| 화면 | PC 변경 전 | PC 변경 후 | 모바일 변경 전 | 모바일 변경 후 |
|---|---|---|---|---|
| 모바일 문의함 | [변경 전](pc-mobile-old.png) | [변경 후](pc-mobile-new.png) | [변경 전](m-mobile-old.png) | [변경 후](m-mobile-new.png) |
| 답변 기한 | [변경 전](pc-sla-old.png) | [변경 후](pc-sla-new.png) | [변경 전](m-sla-old.png) | [변경 후](m-sla-new.png) |
| 답변 품질 | [변경 전](pc-quality-old.png) | [변경 후](pc-quality-new.png) | [변경 전](m-quality-old.png) | [변경 후](m-quality-new.png) |
| 통계 | [변경 전](pc-stats-old.png) | [변경 후](pc-stats-new.png) | [변경 전](m-stats-old.png) | [변경 후](m-stats-new.png) |
