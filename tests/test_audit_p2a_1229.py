"""tests/test_audit_p2a_1229.py — 12-29 화면 점검 P2 Batch 2A (33건: 주문·가격 13 + 공개·인증·모바일 20)."""
from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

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
    assert re.search(r"\.pc-rule-on\s*\{[^}]*border-color: var\(--teal\);\s*color: var\(--teal-ink\)", CSS)
    assert "경쟁사 가격 비교</a>" in html
    pccc = (TPL / "pccc.html").read_text(encoding="utf-8")
    assert re.search(r"<h1[^>]*>(?:<i[^>]*></i>)?\s*통관고유부호 관리</h1>", pccc)
    assert "아직 올린 상품이 없어요" in html and 'href="/seller/collect/history"' in html


def test_orders_plain_language_and_cost_save_toast():
    html = (TPL / "orders.html").read_text(encoding="utf-8")
    js = (STATIC / "orders.js").read_text(encoding="utf-8")
    assert "액션" not in js and "가능 값:" not in js
    assert "함께 바꿀 수 있는 상태:" in js and "바꿀 수 있는 상태:" in js
    assert "저장했어요 — 순이익은 장부·정산에서 볼 수 있어요" in js and "scheduleOrderRefresh(2500)" not in js
    assert "구매 주소·원가 적기" in html and "반품·환불·교환" in html
    assert "<div class=\"od-stat-k\">{{ tx('배송중') }}</div>" in html and "발송중" not in html and "반품/교환" not in html
    assert "공통 상태 흐름" not in html and "공통 상태 흐름" not in js
    assert "<label class=\"form-label\" for=\"tm-courier\">{{ tx('택배사') }}</label>" in html
    assert "택배사 이름을 치고 목록에서 고르세요." in html and "마켓 코드를 선택하거나 입력하세요" not in html
    assert "쿠팡이나 스마트스토어를 연결한 뒤 「지금 동기화」를 누르면 최근 7일 주문을 가져와요." in html
    assert "주문 목록 내려받기 (서비스 준비 중)" in html


def test_pricing_console_and_competitors_plain_copy():
    pc = (TPL / "pricing_console.html").read_text(encoding="utf-8")
    assert "쇼피파이" in pc and "내 수수료율을 아직 몰라요" in pc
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
    assert ".btn-ghost" not in md and ".ad-btn:disabled" not in md          # 화면 안 <style>이 아니라 app.css에
    assert re.search(r"\.ad-pane \.btn-ghost\s*\{[^}]*border-color: var\(--border\)[^}]*color: var\(--pc-color-text\)", CSS)
    assert re.search(r"\.btn-ghost:disabled[^{]*\{[^}]*opacity: \.5", CSS)     # 잠긴 보조 단추는 흐리게
    off = (STATIC / "offline.html").read_text(encoding="utf-8")
    assert "자동으로 최신 화면이 표시됩니다" not in off and "다시 시도" in off
    wm = (STATIC / "manifest.webmanifest").read_bytes()
    assert wm == (STATIC / "manifest.json").read_bytes()
    m = json.loads(wm.decode("utf-8"))
    names = [s["name"] for s in m["shortcuts"]]
    assert "옴니채널" not in m["description"] and "수집한 상품" in names
    assert "반품·환불·교환" in names and "반품·환불" not in names               # 메뉴 이름과 같게
    assert '"analytics_bi": "매출 분석"' in (TPL / "api_status.html").read_text(encoding="utf-8")
    for pf in ("privacy.html", "privacy_en.html"):
        assert "chat_id" not in (PUB_TPL / pf).read_text(encoding="utf-8")


def test_coupang_image_check_and_m5_hide_env_and_jargon(monkeypatch):
    from src.services import coupang_image_check as cic
    monkeypatch.setenv("COUPANG_IMAGE_CHECK", "0")
    for out in (cic.check_url("https://img.example/a.jpg"), cic.start_check("https://img.example/a.jpg")):
        assert out["state"] == "unknown" and out["why"]
        assert "COUPANG_IMAGE_CHECK" not in out["why"] and "=" not in out["why"]
    m5 = (TPL / "_m5_flow.html").read_text(encoding="utf-8")
    assert "'쿠팡 카테고리 기준을 확인하지 못했어요'" in m5               # 셀러가 보는 바꿔 쓴 말
    assert "번역 안 된 값 " in m5 and "미해석 값 " not in m5 and "확인 필요한 값 " not in m5


def test_mobile_home_desktop_escape_and_touch_targets():
    mh = (TPL / "mobile_home.html").read_text(encoding="utf-8")
    assert 'href="/seller/dashboard" class="btn btn-ghost d-none d-md-inline-flex mb-3"' in mh
    assert 'class="small text-muted mt-3 mb-0 kgp-link-row" data-role="more-legal"' in mh
    assert 'href="/seller/markets/connect" class="btn btn-ghost mt-2"' in mh
    sr = (TPL / "collect_share_result.html").read_text(encoding="utf-8")
    assert "{{ 'btn-ghost' if (out.ok and m5 is defined) else 'btn-primary' }} sd-reinstall" in sr
    # 옛 단축어 안내가 뜨면 채운 단추는 「단축어 다시 설치」 하나 — 「목록 보기」는 보조로 내려간다.
    assert "{{ 'btn-ghost' if ((out.ok and m5 is defined) or (old_shortcut is defined and old_shortcut)) else 'btn-primary' }} sd-btn" in sr


def test_lane_and_landing_copy_no_dev_jargon():
    lane = (ROOT / "src/templates/lane_gate.html").read_text(encoding="utf-8")
    assert "판매 방식 고르기" in lane and "Lanes" not in lane and "레인 고르기" not in lane
    assert "{% block title %}판매 방식 고르기{% endblock %}" in lane
    assert "원화" in lane and "달러" in lane
    landing = (ROOT / "src/templates/landing.html").read_text(encoding="utf-8")
    assert "요금제 보기 (Pricing)" not in landing and "멀티마켓 SaaS" not in landing
    mk = (PUB_TPL / "_l1_markets.html").read_text(encoding="utf-8")
    assert "각 마켓은 내 판매자 계정으로 직접 연결합니다." in mk


# ── 화면을 실제로 그려 확인 (파이썬 쪽 수정은 글자 읽기가 아니라 테스트 클라이언트로) ──────────────────
@pytest.fixture
def seller(monkeypatch):
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    monkeypatch.setenv("APP_ENV", "test")
    from src.order_webhook import app

    app.config["TESTING"] = True
    with app.test_client() as client:
        yield client


_REC = {"sku": "SKU-1", "title": "테스트 상품", "market": "coupang", "original_price_krw": 20000,
        "discount_pct": 10.0, "discounted_price_krw": 18000, "margin_pct_after": 15.0}


@pytest.mark.parametrize("flag, recs, notice, empty, table", [
    ("0", [], True, False, False),      # 준비 중 + 추천 없음: 안내만. 「재고·원가 확인」은 봐도 달라지지 않으니 숨김
    ("0", [_REC], False, False, True),  # 준비 중이어도 추천이 있으면 표를 그대로 — 숫자 칸(1건)과 목록이 어긋나지 않게
    ("1", [], False, True, False),
    ("1", [_REC], False, False, True),
])
def test_campaigns_tile_count_matches_list(seller, monkeypatch, flag, recs, notice, empty, table):
    from src.marketing.discount_campaign import DiscountCampaignEngine
    monkeypatch.setenv("DISCOUNT_CAMPAIGN_ENABLED", flag)
    monkeypatch.setattr(DiscountCampaignEngine, "get_recommendations", lambda self: list(recs))
    r = seller.get("/seller/marketing/campaigns")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "DISCOUNT_CAMPAIGN" not in html and "꺼져 있어요" not in html
    assert f"<div class='pc-kpi-tile-v'>{len(recs)}건</div>" in html
    assert ("할인 추천은 아직 준비 중이에요. 열리면 이 화면에 추천 목록이 나타나요." in html) is notice
    assert ("추천할 수 있는 상품이 없어요." in html) is empty
    assert ("<td>SKU-1</td>" in html and "추천 할인 목록 (1건)" in html) is table


def test_competitor_without_address_says_what_to_fill(seller):
    r = seller.post("/seller/pricing/competitors", json={"url": ""})
    if r.status_code == 503:
        pytest.skip("경쟁사 모니터 모듈 없음")
    assert r.status_code == 400
    assert r.get_json()["error"] == "경쟁사 상품 주소를 적어 주세요."


@pytest.mark.parametrize("path", ["/seller/shipping/tracking", "/seller/returns/inbox"])
def test_status_list_market_badges_use_market_names(seller, monkeypatch, path):
    from src.seller_console import views
    status = "shipped" if "shipping" in path else "returned"
    rows = [SimpleNamespace(marketplace=m, order_id=f"O-{i}", status=status, placed_at=None, items=[],
                            courier="", tracking_no="")
            for i, m in enumerate(("11st", "shopify", "internal-code-x"))]
    monkeypatch.setattr(views, "_get_order_sync_service", lambda: object())
    monkeypatch.setattr(views, "_filtered_orders", lambda svc, filters: rows)
    r = seller.get(path)
    assert r.status_code == 200
    badges = re.findall(r'<span class="pc-badge pc-badge-muted">([^<]*)</span>', r.get_data(as_text=True))
    assert badges[:3] == ["11번가", "쇼피파이", "기타 마켓"]


def test_account_delete_scope_has_no_developer_words():
    from src.services.account_delete import SCOPE_DELETE
    assert len(SCOPE_DELETE) == 4
    assert not any(w in line for line in SCOPE_DELETE for w in ("API", "토큰"))


def test_empty_share_stage_line_is_plain(seller):
    with seller.session_transaction() as s:  # 경로·처리 단계는 관리자 진단 칸이다(6차 손질)
        s["user_id"], s["user_role"] = "u-p2a-admin", "admin"
    html = seller.get("/seller/collect/share?v=1&text=&clip=").get_data(as_text=True)
    m = re.search(r'<li data-stage="recv" data-ok="no">(.*?)</li>', html, re.S)
    assert m, "빈 공유는 「받은 글」 단계에서 멈춘다"
    line = re.sub(r"\s+", " ", re.sub("<[^>]+>", "", m.group(1)))
    assert "받은 글이 비어 있어요 (단축어 0자 · 클립보드 0자" in line
    assert "서버" not in line and "text 0자" not in line and "clip 0자" not in line


def test_need_api_note_and_quick_collect_message_match_the_menu():
    from src.seller_console import i18n
    assert "API" not in i18n.STRINGS["pub.market.need_api_note"]["ko"]
    cat = json.loads((ROOT / "src/seller_console/locale/en/mobile_home.json").read_text(encoding="utf-8"))
    assert "상품을 담았어요. ‘수집한 상품’에서 확인하고 고칠 수 있어요." in cat
    assert not any("‘수집 이력’" in k for k in cat)
    err = json.loads((ROOT / "src/seller_console/locale/en/errors.json").read_text(encoding="utf-8"))
    assert err["잠시 문제가 생겼어요"] == "Something went wrong"
    assert ".nf-code" not in CSS
