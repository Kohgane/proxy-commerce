# 고가브릿지 콘솔 변경 전후

예시 상품과 주문 26건으로 확인한 화면입니다. PC는 1440×900, 휴대폰은 390×844입니다. 마켓 호출 없이 외부 이미지 로딩을 막아 일부 썸네일은 비어 있습니다. 계산기는 변경 후 비교 계산까지 실행했습니다.

| 화면 | PC 이전 | PC 변경 | 휴대폰 이전 | 휴대폰 변경 |
|---|---|---|---|---|
| /seller/dashboard | [929px](before/pc-seller_dashboard.png) | [929px](after/pc-seller_dashboard.png) | [1,858px](before/m-seller_dashboard.png) | [1,858px](after/m-seller_dashboard.png) |
| /seller/m | [900px](before/pc-seller_m.png) | [900px](after/pc-seller_m.png) | [1,036px](before/m-seller_m.png) | [1,036px](after/m-seller_m.png) |
| /seller/collect/history | [1,345px](before/pc-seller_collect_history.png) | [1,345px](after/pc-seller_collect_history.png) | [1,648px](before/m-seller_collect_history.png) | [1,648px](after/m-seller_collect_history.png) |
| /seller/catalog | [2,905px](before/pc-seller_catalog.png) | [3,827px](after/pc-seller_catalog.png) | [8,751px](before/m-seller_catalog.png) | [9,946px](after/m-seller_catalog.png) |
| /seller/orders | [9,913px](before/pc-seller_orders.png) | [3,018px](after/pc-seller_orders.png) | [11,620px](before/m-seller_orders.png) | [7,936px](after/m-seller_orders.png) |
| /seller/settlement | [1,793px](before/pc-seller_settlement.png) | [1,833px](after/pc-seller_settlement.png) | [2,109px](before/m-seller_settlement.png) | [6,156px](after/m-seller_settlement.png) |
| /seller/pricing | [1,282px](before/pc-seller_pricing.png) | [1,298px](after/pc-seller_pricing.png) | [1,615px](before/m-seller_pricing.png) | [2,752px](after/m-seller_pricing.png) |
| /seller/pricing/rules | [900px](before/pc-seller_pricing_rules.png) | [900px](after/pc-seller_pricing_rules.png) | [960px](before/m-seller_pricing_rules.png) | [960px](after/m-seller_pricing_rules.png) |
| /seller/pricing/fx-impact | [900px](before/pc-seller_pricing_fx_impact.png) | [900px](after/pc-seller_pricing_fx_impact.png) | [960px](before/m-seller_pricing_fx_impact.png) | [960px](after/m-seller_pricing_fx_impact.png) |
| /seller/pricing/history | [900px](before/pc-seller_pricing_history.png) | [900px](after/pc-seller_pricing_history.png) | [960px](before/m-seller_pricing_history.png) | [960px](after/m-seller_pricing_history.png) |
| /seller/markets | [4,332px](before/pc-seller_markets.png) | [3,154px](after/pc-seller_markets.png) | [13,475px](before/m-seller_markets.png) | [13,129px](after/m-seller_markets.png) |
| /seller/listing/ai-create | [900px](before/pc-seller_listing_ai_create.png) | [900px](after/pc-seller_listing_ai_create.png) | [1,275px](before/m-seller_listing_ai_create.png) | [1,275px](after/m-seller_listing_ai_create.png) |
| /seller/listing/history | [900px](before/pc-seller_listing_history.png) | [1,306px](after/pc-seller_listing_history.png) | [960px](before/m-seller_listing_history.png) | [2,605px](after/m-seller_listing_history.png) |
| /seller/cs/inbox | [900px](before/pc-seller_cs_inbox.png) | [900px](after/pc-seller_cs_inbox.png) | [1,450px](before/m-seller_cs_inbox.png) | [1,344px](after/m-seller_cs_inbox.png) |
| /seller/discovery | [900px](before/pc-seller_discovery.png) | [900px](after/pc-seller_discovery.png) | [960px](before/m-seller_discovery.png) | [960px](after/m-seller_discovery.png) |
| /seller/discovery/keywords | [900px](before/pc-seller_discovery_keywords.png) | [900px](after/pc-seller_discovery_keywords.png) | [1,148px](before/m-seller_discovery_keywords.png) | [960px](after/m-seller_discovery_keywords.png) |
| /privacy | [3,353px](before/pc-privacy.png) | [3,353px](after/pc-privacy.png) | [7,152px](before/m-privacy.png) | [5,276px](after/m-privacy.png) |

## 주문 재동기화 후 보류

단일 주문이 분리배송으로 바뀌거나 다른 계정과 주문번호가 겹친 예시입니다. 주문 목록에서는 송장 입력과 일괄 선택을 막고, 정산에서는 매출과 순이익을 합산하지 않습니다.

| 화면 | PC 기본 | PC 보류 | 휴대폰 기본 | 휴대폰 보류 |
|---|---|---|---|---|
| 주문 | [기본](after/pc-seller_orders.png) | [보류](holds/pc-seller_orders.png) | [기본](after/m-seller_orders.png) | [보류](holds/m-seller_orders.png) |
| 정산 | [기본](after/pc-seller_settlement.png) | [보류](holds/pc-seller_settlement.png) | [기본](after/m-seller_settlement.png) | [보류](holds/m-seller_settlement.png) |

## CI 수정 후 재확인

예시 데이터로 화면 5곳을 PC와 휴대폰에서 다시 확인했습니다. 열 곳 모두 HTTP 200으로 열렸고 가로 넘침과 자바스크립트 오류는 없었습니다. 주문 화면에는 보류 상태 예시가 포함됩니다.

| 화면 | PC 이전 | PC 변경 | 휴대폰 이전 | 휴대폰 변경 |
|---|---|---|---|---|
| 대시보드 | [이전](after/pc-seller_dashboard.png) | [변경](ci/pc-seller_dashboard.png) | [이전](after/m-seller_dashboard.png) | [변경](ci/m-seller_dashboard.png) |
| 주문 | [이전](after/pc-seller_orders.png) | [변경](ci/pc-seller_orders.png) | [이전](after/m-seller_orders.png) | [변경](ci/m-seller_orders.png) |
| 마켓 연결 | [이전](ci/before-pc-seller_markets_connect.png) | [변경](ci/pc-seller_markets_connect.png) | [이전](ci/before-m-seller_markets_connect.png) | [변경](ci/m-seller_markets_connect.png) |
| 소싱 검수 | [이전](ci/before-pc-seller_sourcing_register_pipe.png) | [변경](ci/pc-seller_sourcing_register_pipe.png) | [이전](ci/before-m-seller_sourcing_register_pipe.png) | [변경](ci/m-seller_sourcing_register_pipe.png) |
| 문의 | [이전](after/pc-seller_cs_inbox.png) | [변경](ci/pc-seller_cs_inbox.png) | [이전](after/m-seller_cs_inbox.png) | [변경](ci/m-seller_cs_inbox.png) |

### 키 발급 안내

연결 화면에서 API 키를 입력하고, 마켓의 발급 페이지는 새 탭에서 엽니다.

| 화면 | 이전 | 변경 |
|---|---|---|
| PC | [이전](ci/pc-seller_markets_connect.png) | [변경](ci/keys-pc-seller_markets_connect.png) |
| 휴대폰 | [이전](ci/m-seller_markets_connect.png) | [변경](ci/keys-m-seller_markets_connect.png) |
