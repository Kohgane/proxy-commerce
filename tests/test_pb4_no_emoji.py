"""tests/test_pb4_no_emoji.py — 다듬기 4차: 화면에 닿는 그림 글자(이모지) 0.

디자인 규칙은 「이모지 없음」이다. `test_v33_emoji_sweep.py`가 콘솔 템플릿을 지키지만 두 군데가 비어 있었다.

1. **범위** — `src/seller_console/templates` · `src/templates`만 봤다. 옛 화면(`src/shop` · `src/dashboard` ·
   `src/channels`)과 화면 JS(`src/**/static/**/*.js` — 토스트 제목처럼 JS가 지어 붙이는 글)는 안 봤다.
2. **글자 집합** — U+2600~27BF · U+1F000~1FAFF만 봤다. `⏱`(U+23F1) · `⭐`(U+2B50) · `ℹ`(U+2139) 같은
   다른 구역의 그림 글자가 그 사이로 들어와 있었다.

여기는 **`src` 아래 모든 템플릿과 모든 static JS**를 본다(옛 화면 포함 — 빼는 디렉터리 없음).
`src/shop/templates`는 `ENABLE_INTERNAL_SHOP=1`일 때만 붙는 꺼진 화면이지만, 켜는 순간 손님이 보므로 같이 지킨다.

글로 읽히는 기호는 허용한다: 화살표 구역(→ ← ↑ ↓ ↔ ↗ ↻) · 도형 구역(▲ ▼ ● ○ ▾) · `✓` · 자판 기호 `⌘ ⌥`.
(화살표·도형도 U+FE0F가 붙으면 그림 글자로 그려지므로 U+FE0F 자체를 막는다.)

이 파일은 템플릿 · JS만 읽는다. 파이썬 소스는 글로 읽지 않는다 — 파이썬이 만드는 글은 함수를 불러서 본다.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"

# 글로 읽히는 기호 — 그림 글자 구역 안에 있지만 허용.
_TEXT_OK = {0x2713, 0x2318, 0x2325}          # ✓ ⌘ ⌥


def _is_pictograph(ch: str) -> bool:
    o = ord(ch)
    if o in _TEXT_OK:
        return False
    return (
        0x1F000 <= o <= 0x1FAFF              # 그림 글자 본체(국기 글자 포함)
        or 0x2600 <= o <= 0x27BF             # 잡기호 · 딩벳(✅ ❌ ⚠ ⚡ ✨ …)
        or 0x2B00 <= o <= 0x2BFF             # ⭐ ⬆ ⬇ …
        or 0x2300 <= o <= 0x23FF             # ⏱ ⏰ ⌛ ⏩ … (⌘ ⌥ 는 위에서 허용)
        or 0x25FB <= o <= 0x25FE             # ◻ ◼ ◽ ◾
        or o in (0xFE0F, 0x20E3, 0x2139, 0x203C, 0x2049, 0x3030, 0x303D, 0x3297, 0x3299, 0x24C2)
    )


def _pictographs(text: str) -> list[str]:
    return [c for c in text if _is_pictograph(c)]


_ENTITY = re.compile(r"&#(x[0-9a-fA-F]+|[0-9]+);")


def _entity_pictographs(text: str) -> list[str]:
    """`&#x1F6D2;`처럼 숫자 참조로 적은 그림 글자."""
    out = []
    for m in _ENTITY.finditer(text):
        raw = m.group(1)
        try:
            cp = int(raw[1:], 16) if raw[0] in "xX" else int(raw)
            ch = chr(cp)
        except (ValueError, OverflowError):
            continue
        if _is_pictograph(ch):
            out.append(m.group(0))
    return out


def _rel(p: Path) -> str:
    return p.relative_to(ROOT).as_posix()


TEMPLATES = sorted(_rel(p) for p in SRC.rglob("*.html"))
STATIC_JS = sorted(_rel(p) for p in SRC.rglob("*.js") if "static" in p.relative_to(SRC).parts)

# 오너 명시 예외(v53 STEP4 · test_v53_prerender_bookmarklet 이 고정): 북마클릿 「복사」 방식은 크롬이 아이콘을
#   안 붙이므로, **사용자가 직접 적는 북마크 이름** 앞에 ⚡을 붙인다(화면 장식이 아니라 적어 넣을 값).
#   이 파일 · 이 글자 · 이 횟수까지만. 늘어나면 실패한다.
_ALLOWED = {"src/seller_console/templates/bookmarklet.html": ("⚡", 2)}


def _scan(path: str) -> list[str]:
    text = (ROOT / path).read_text(encoding="utf-8")
    allow = _ALLOWED.get(path)
    if allow:
        ch, cap = allow
        assert text.count(ch) <= cap, f"{path}: 예외 글자 {ch}가 {text.count(ch)}번 — {cap}번까지만"
        text = text.replace(ch, "")
    return _pictographs(text) + _entity_pictographs(text)


def test_detector_catches_pictographs_and_passes_text_marks():
    for bad in ("✅", "❌", "⚠️", "⚠", "🔥", "🛒", "⏱", "ℹ️", "⭐", "✨", "🇰🇷", "💡", "🛍️", "↩️", "⬆", "1️⃣"):
        assert _pictographs(bad), f"{bad!r} 를 못 잡는다"
    for ok in ("→", "←", "↑", "↓", "↔", "↗", "↻", "✓", "·", "—", "▲", "▼", "●", "○", "▾", "⌘", "⌥", "₩", "×", "한글 abc 123"):
        assert not _pictographs(ok), f"{ok!r} 는 글로 읽히는 기호다"
    assert _entity_pictographs("a &#x1F6D2; b &#9989; c") == ["&#x1F6D2;", "&#9989;"]
    assert not _entity_pictographs("&#8594; &#x2192; &amp; &#10003;")


def test_scan_covers_console_and_legacy_screens():
    """옛 화면이 목록에서 빠지면 이 검사는 조용히 헛돈다."""
    assert len(TEMPLATES) > 100 and len(STATIC_JS) > 5
    for d in ("src/seller_console/templates/", "src/templates/", "src/auth/templates/", "src/public_site/templates/",
              "src/shop/templates/", "src/dashboard/templates/", "src/channels/templates/"):
        assert any(t.startswith(d) for t in TEMPLATES), f"{d} 가 검사 목록에 없다"
    for f in ("src/seller_console/static/seller.js", "src/seller_console/static/cs_mobile.js"):
        assert f in STATIC_JS


@pytest.mark.parametrize("path", TEMPLATES)
def test_template_has_no_pictograph(path):
    found = _scan(path)
    assert not found, f"{path}: 그림 글자 {found} — 지우거나 bi-* 아이콘 · 한글 낱말로"


@pytest.mark.parametrize("path", STATIC_JS)
def test_static_js_has_no_pictograph(path):
    found = _scan(path)
    assert not found, f"{path}: 그림 글자 {found} — JS가 화면에 붙이는 글도 같은 규칙"


@pytest.mark.parametrize("path", TEMPLATES + STATIC_JS)
def test_no_smiley_icons(path):
    """`bi-emoji-*`는 글자가 아니라 아이콘이지만 같은 말투(웃는 얼굴)다 — 화면에 두지 않는다."""
    text = (ROOT / path).read_text(encoding="utf-8")
    assert "bi-emoji-" not in text, f"{path}: bi-emoji-* 아이콘"


def test_start_screen_uses_restrained_icons():
    html = (SRC / "seller_console/templates/onboarding_wizard.html").read_text(encoding="utf-8")
    assert "bi-rocket-takeoff" not in html
    assert "icon: 'bi-shop'" in html                 # 첫 장 = 사이드바와 같은 가게 표시


def test_legacy_toast_title_is_plain_words():
    js = (SRC / "seller_console/static/seller.js").read_text(encoding="utf-8")
    i = js.index("function showToast")
    blk = js[i:i + 700]
    assert "'성공'" in blk and "'오류'" in blk and "'알림'" in blk


def test_python_built_screen_words_have_no_pictograph():
    """파이썬이 지어 화면에 넘기는 글 — 소스를 읽지 않고 함수를 불러 본다."""
    from src.seller_console.market_integration_diagnostics import _STATUS_BADGES
    from src.seller_console.onboarding import compute_onboarding_state

    for key, badge in _STATUS_BADGES.items():
        assert not _pictographs(badge["title"]), key
    state = compute_onboarding_state(0, 0, 0, collected_count=0)
    assert len(state.get("steps", [])) >= 4
    for step in state.get("steps", []):
        for field in ("title", "description", "cta_label"):
            assert not _pictographs(str(step.get(field, ""))), (step.get("key"), field)
