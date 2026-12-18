# 문의 저장소 장애와 재조회 안내

모의 자료로 기존 화면의 빈 로컬 목록과 변경 후 연결 실패, 미답변 확인 성공을 비교했다. 장애 화면은 HTTP 503, 나머지는 200을 반환했다. 세 상태 모두 가로 넘침이 없었다.

| 상태 | PC | 모바일 |
|---|---|---|
| 변경 전 · 시트 대신 빈 목록 | [PC](pc-before.png) | [모바일](m-before.png) |
| 변경 후 · 저장소 장애 | [PC](pc-outage.png) | [모바일](m-outage.png) |
| 변경 후 · 미답변 확인 성공 | [PC](pc-recovered.png) | [모바일](m-recovered.png) |

공통 스타일 적용 전의 [저장소 장애와 재조회 성공 화면](https://github.com/Kohgane/proxy-commerce/blob/f75334a535b43fa4178eee1aa403bb016afb18a7/docs/screens/cs-storage-1218/README.md)도 같은 자료로 비교할 수 있다.
