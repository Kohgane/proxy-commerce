"""tests/test_audit_p2a_1229.py — 12-29 화면 점검 P2 Batch 2A (33건: 주문·가격 13 + 공개·인증·모바일 20)."""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TPL = ROOT / "src/seller_console/templates"
PUB_TPL = ROOT / "src/public_site/templates/public"
ERR_TPL = ROOT / "src/templates/errors"
STATIC = ROOT / "src/seller_console/static"
CSS = (ROOT / "src/static/app.css").read_text(encoding="utf-8")


def test_pricing_rules_uses_hanji_outline_token_not_bootstrap_blue():
    html = (TPL / "pricing_rules.html").read_text(encoding="utf-8")
    assert "pc-rule-on" in html
    assert "btn-outline-primary" not in html
    assert re.search(r"\.pc-rule-on\s*\{[^}]*var\(--teal\)", CSS)
    assert "아직 확인할 상품이 없어요." in html and 'href="/seller/collect/history"' in html


def test_orders_plain_language_and_cost_save_toast():
    html = (TPL / "orders.html").read_text(encoding="utf-8")
    js = (STATIC / "orders.js").read_text(encoding="utf-8")
    assert "액션" not in js and "가능 값:" not in js
    assert "함께 바꿀 수 있는 상태:" in js and "바꿀 수 있는 상태:" in js
    assert "구매 주소와 원가를 저장했어요." in js and "scheduleOrderRefresh(2500)" in js
    assert "구매 주소·원가 적기" in html and "배송중" in html and "반품·환불·교환" in html
    assert "쿠팡이나 스마트스토어를 연결한 뒤 「지금 동기화」를 누르면 최근 7일 주문을 가져와요." in html
    assert "주문 목록 내려받기 (서비스 준비 중)" in html


def test_pricing_console_and_competitors_plain_copy():
    pc = (TPL / "pricing_console.html").read_text(encoding="utf-8")
    assert "쇼피파이" in pc and "수수료율이 아직 준비되지 않아" in pc
    assert "마켓을 연결하면 계산해 드려요" not in pc
    comp = (TPL / "pricing_competitors.html").read_text(encoding="utf-8")
    assert "가격 규칙 미리보기 표에 나온 상품 번호" in comp
    assert "예: https://www.coupang.com/vp/products/…" in comp


def test_errors_and_auth_hide_developer_internals():
    e500 = (ERR_TPL / "500.html").read_text(encoding="utf-8")
    assert "/health/deep" not in e500 and "시스템 상태 확인" not in e500
    assert "display-1" not in e500 and "잠시 문제가 생겼어요" in e500
    e404 = (ERR_TPL / "404.html").read_text(encoding="utf-8")
    assert "nf-code" not in e404
    for auth_tpl in ("src/auth/templates/auth/login.html", "src/auth/templates/auth/signup.html"):
        text = (ROOT / auth_tpl).read_text(encoding="utf-8")
        assert "data-code=" in text and "코드 {code}" not in text


def test_me_delete_offline_manifest_and_privacy_clean():
    md = (TPL / "me_delete.html").read_text(encoding="utf-8")
    assert ".ad-pane .btn-ghost" in md and "border-color: var(--pc-color-border);" in md and ".ad-btn:disabled { opacity: .45; }" in md
    off = (STATIC / "offline.html").read_text(encoding="utf-8")
    assert "자동으로 최신 화면이 표시됩니다" not in off and "다시 시도" in off
    wm = (STATIC / "manifest.webmanifest").read_bytes()
    assert wm == (STATIC / "manifest.json").read_bytes()
    m = json.loads(wm.decode("utf-8"))
    assert "옴니채널" not in m["description"] and "수집한 상품" in [s["name"] for s in m["shortcuts"]]
    for pf in ("privacy.html", "privacy_en.html"):
        assert "chat_id" not in (PUB_TPL / pf).read_text(encoding="utf-8")


def test_coupang_image_check_and_m5_hide_env_and_jargon():
    src = (ROOT / "src/services/coupang_image_check.py").read_text(encoding="utf-8")
    assert '"판정 꺼짐(COUPANG_IMAGE_CHECK=0)"' not in src
    m5 = (TPL / "_m5_flow.html").read_text(encoding="utf-8")
    assert "쿠팡 카테고리 메타 확인 못 함" in m5  # regex mapping in KO_REASON
    assert "확인 필요한 값 " in m5 and "미해석 값 " not in m5


def test_mobile_home_desktop_escape_and_touch_targets():
    mh = (TPL / "mobile_home.html").read_text(encoding="utf-8")
    assert 'href="/seller/dashboard" class="btn btn-ghost d-none d-md-inline-flex mb-3"' in mh
    assert 'class="small text-muted mt-3 mb-0 kgp-link-row" data-role="more-legal"' in mh
    assert 'href="/seller/markets/connect" class="btn btn-ghost mt-2"' in mh
    sr = (TPL / "collect_share_result.html").read_text(encoding="utf-8")
    assert "{{ 'btn-ghost' if (out.ok and m5 is defined) else 'btn-primary' }} sd-btn" in sr


def test_lane_and_landing_copy_no_dev_jargon():
    lane = (ROOT / "src/templates/lane_gate.html").read_text(encoding="utf-8")
    assert "판매 방식 고르기" in lane and "Lanes" not in lane
    assert "원화" in lane and "달러" in lane
    landing = (ROOT / "src/templates/landing.html").read_text(encoding="utf-8")
    assert "요금제 보기 (Pricing)" not in landing and "멀티마켓 SaaS" not in landing
    mk = (PUB_TPL / "_l1_markets.html").read_text(encoding="utf-8")
    assert "각 마켓은 내 판매자 계정으로 직접 연결합니다." in mk
