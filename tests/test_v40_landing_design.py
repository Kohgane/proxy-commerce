"""tests/test_v40_landing_design.py — 먹색 첫 화면 + 다리 시그니처.

2026-12-22 개편(오너 「뿌리는 놔두고 디자인을 확 바꿔라」): 카피·다리·한지/먹 교차·금 밴드는 v40 그대로,
얇은 선 그림은 금박 판화(bridge_print)로 바꾸고 첫 화면에 실제 제품 화면을 둔다. 토큰 단일소스(하드코딩 hex 0)·시그니처(다리/게이트/키스톤) 살림.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

TPL = Path("src/templates/landing.html").read_text(encoding="utf-8")
CSS = Path("src/static/app.css").read_text(encoding="utf-8")


@pytest.fixture
def client():
    os.environ["SELLER_CONSOLE_AUTH"] = "0"
    from src.order_webhook import app
    with app.test_client() as c:
        yield c


def test_dark_hero_copy(client):
    html = client.get("/").get_data(as_text=True)
    assert "건너세요" in html and "수집" in html and "판매" in html
    hero = TPL.split(".hero {", 1)[1].split("}", 1)[0]
    assert "background: var(--ink)" in hero


def test_bridge_signature_repeated(client):
    html = client.get("/").get_data(as_text=True)
    assert html.count('class="bridge-print"') == 2                # 첫 화면 + 마지막 금색 바탕
    assert 'class="steps5-wrap' in html and 'class="cable"' in html  # 다섯 걸음 = 다리 상판


def test_first_screen_has_one_orange_action_and_real_product(client):
    html = client.get("/").get_data(as_text=True)
    assert html.count('class="btn-go"') == 1                       # 첫 화면 주황 버튼은 하나
    cta = TPL.split(".btn-go {", 1)[1].split("}", 1)[0]
    assert "background: var(--orange)" in cta and "color: var(--ink)" in cta
    assert "var(--orange)" not in TPL.split(".lpnav .nav-cta {", 1)[1].split("}", 1)[0]
    assert html.index('class="hero"') < html.index('data-role="l1-shots"') < html.index('data-role="l1-summary"')
    assert "상품은 예시" in html                                     # 예시 자료임을 밝힌다


def test_motion_and_focus_are_guarded():
    assert ":focus-visible" in TPL and "outline:" in TPL
    motion = TPL.index("prefers-reduced-motion: no-preference")
    assert TPL.index("@keyframes lp-sun") > motion and TPL.index("stroke-dashoffset: 1") > motion
    assert "/static/vendor/noto-serif-kr/" in TPL and "var(--font-display)" in TPL


def test_gold_band_and_dark_section():
    band = TPL.split(".band {", 1)[1].split("}", 1)[0]
    assert "background: var(--gold-soft)" in band and "color: var(--ink)" in band
    assert "block dark" in TPL


def test_tokens_single_source_no_hardcoded_hex():
    style = TPL.split("<style>", 1)[1].split("</style>", 1)[0]
    for hexv in ("#1A1714", "#1a1714", "#F5EFE3", "#f5efe3", "#C9A24B", "#c9a24b",
                 "#119A8E", "#119a8e", "#F5821F", "#f5821f", "#D4AF57", "#d4af57", "#EFE7D6", "#efe7d6"):
        assert hexv not in style, f"하드코딩 hex 잔존: {hexv}"
    assert "--gold-bright:" in CSS and "--cream-on-dark:" in CSS   # v40 토큰 app.css 단일소스


def test_no_emoji_no_globe_iconset():
    bad = [c for c in TPL if ord(c) > 0x1F000 or (0x2600 <= ord(c) <= 0x27BF)
           or (0x1F300 <= ord(c) <= 0x1FAFF)]
    assert not bad, f"이모지 잔존: {bad}"
    for b in ("globe", "글러브", "코고가네", "KOHgogane"):
        assert b not in TPL


def test_preserves_hooks_and_real_data(client):
    html = client.get("/").get_data(as_text=True)
    for m in ("쿠팡", "스마트스토어", "Shopify", "WooCommerce"):   # L1: 지금 연동되는 마켓만(Amazon은 미연동)
        assert m in html
    assert "For Beginners" in html and "/privacy" in html and "/terms" in html and "/pricing" in html   # L1: 공개 /pricing
    assert 'href="/auth/login"' in html and "로그인" in html
