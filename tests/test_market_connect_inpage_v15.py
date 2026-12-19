"""tests/test_market_connect_inpage_v15.py — v15 P0-2 마켓 연결 인페이지 클릭플로우 가드."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

HTML = Path("src/seller_console/templates/markets_connect.html").read_text(encoding="utf-8")


def test_no_app_popup_windows():
    # 우리 앱은 새 창/팝업을 띄우지 않는다(발급 외부링크만 새 탭).
    assert "window.open" not in HTML


def test_inpage_three_step_flow():
    for s in ("① 키 발급 방법 확인", "② 발급받은 키 붙여넣기", "③ 연결 확인"):   # v40-C 드로어 3단계
        assert s in HTML
    assert "발급 페이지는 새 탭에서 열립니다." in HTML
    assert 'href="{{ _g.official_url }}" target="_blank" rel="noopener noreferrer"' in HTML
    assert "모두 이 화면에서 진행돼요" not in HTML


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    from src.order_webhook import app
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def test_issuance_link_only_new_tab(client):
    html = client.get("/seller/markets/connect").get_data(as_text=True)
    assert "버튼만 마켓 사이트가 새 탭" in html       # 발급 링크만 새 탭임을 명시
    assert "window.open" not in html

def test_credentials_use_labels_hints_and_drawer_focus(client):
    import re
    html = client.get("/seller/markets/connect").get_data(as_text=True)
    fields = re.findall(r'<input[^>]*id="(mc-[^"]+)" name="([^"]+)"[^>]*placeholder="([^"]*)"', html)
    assert fields and any(name == "COUPANG_VENDOR_ID" and hint == "예: A01234567" for _, name, hint in fields)
    for field_id, name, hint in fields:
        assert f'for="{field_id}"' in html and name not in hint
    assert "form?.querySelector('input[name]:not([disabled])')?.focus()" in html
    assert "mcReturnFocus?.focus()" in html
    assert "AGENT_BUY" not in html and "SEQUENCIAL" not in html and "인증하기" not in html
