from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


def test_seller_analytics_view_renders(monkeypatch):
    from src.order_webhook import app

    app.config["TESTING"] = True
    # Z7: BI는 오너 풀(공유 마켓) 데이터 — 관리자·가족만 본다. 일반 가입자는 빈 상태(test_z7_orders_scope).
    # 순찰 57: 공유 판정 = 정체성 규칙(user_id) — 세션 role만으로는 아니다. 공유 목록에 그 계정 번호를 넣는다.
    monkeypatch.setenv("ADMIN_USER_IDS", "seller-1")
    with app.test_client() as client:
        with client.session_transaction() as sess:
            sess["user_id"] = "seller-1"
            sess["user_role"] = "admin"
        resp = client.get("/seller/analytics")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "매출 분석" in html
    assert "상품별 판매 수량 상위 20개" in html
    assert "마켓별 매출" in html

    monkeypatch.delenv("ADMIN_USER_IDS")
    with app.test_client() as client:
        with client.session_transaction() as sess:
            sess["user_id"] = "seller-1"
            sess["user_role"] = "seller"
        html = client.get("/seller/analytics").get_data(as_text=True)
    assert "매출 분석" in html
    assert "상품별 판매 수량 상위 20개" not in html
    assert "마켓별 매출" not in html
    assert "이 계정에는 아직 매출 분석을 제공하지 않습니다" in html
