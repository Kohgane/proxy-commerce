"""영어 화면 가드의 씨앗 — 등록한 영어 화면을 **데이터가 든 상태로** 그리기 위한 준비.

빈 계정으로 그리면 표의 줄·상태 배지·버튼 글자가 아예 안 나와서, 거기 남은 한글을 가드가 못 본다.
그래서 영어로 등록한 화면은 여기에 씨앗이 있어야 한다(등록부에 `no_data: True`라고 적은 화면만 빼고).

    def _orders(app, monkeypatch):
        ...저장소에 주문 한 줄을 심는다(제목에 SENTINEL)...
        return {"sentinels": [SENTINEL], "path": "/seller/orders", "admin": False,
                "api_calls": [{"method": "POST", "path": "/seller/orders/sync", "json": {}}]}

    SEEDS["seller_console.orders"] = _orders

돌려주는 표:
  sentinels  심은 사용자 데이터 글자들 — 화면에 **그대로** 남아야 하고(번역·삭제 금지), 한글이어도 번역 누락으로 세지 않는다. 꼭 있어야 한다.
  path       그릴 주소(없으면 등록부의 path, 그것도 없으면 인자 없는 주소).
  admin      관리자 세션으로 그릴지. session = 세션에 더 넣을 값.
  api_calls  오류가 나게 심어 둔 JSON 호출들(없으면 등록부의 apis를 GET으로 부른다).
"""
from __future__ import annotations

SENTINEL = "센티널상품 가나다라"                       # 심어 둔 사용자 데이터 — 번역도 삭제도 되면 안 된다

#: 엔드포인트 → 씨앗 함수(app, monkeypatch) → 위의 표. 화면을 영어로 등록하는 PR이 여기에 한 줄 보탠다.
SEEDS: dict = {}
