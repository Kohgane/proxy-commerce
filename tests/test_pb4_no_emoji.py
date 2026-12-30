r"""tests/test_pb4_no_emoji.py — 다듬기 4차: 화면에 닿는 그림 글자(이모지) 0.

디자인 규칙은 「이모지 없음」이다. `test_v33_emoji_sweep.py`가 콘솔 템플릿을 지키지만 두 군데가 비어 있었다.

1. **범위** — `src/seller_console/templates` · `src/templates`만 봤다. 옛 화면(`src/shop` · `src/dashboard` ·
   `src/channels`)과 화면 JS(`src/**/static/**/*.js` — 토스트 제목처럼 JS가 지어 붙이는 글)는 안 봤다.
2. **글자 집합** — U+2600~27BF · U+1F000~1FAFF만 봤다. `⏱`(U+23F1) · `⭐`(U+2B50) · `ℹ`(U+2139) 같은
   다른 구역의 그림 글자가 그 사이로 들어와 있었다.

여기는 **`src` 아래 모든 템플릿과 모든 static JS**를 본다(옛 화면 포함 — 빼는 디렉터리 없음).
`src/shop/templates`는 `ENABLE_INTERNAL_SHOP=1`일 때만 붙는 꺼진 화면이지만, 켜는 순간 손님이 보므로 같이 지킨다.

글로 읽히는 기호는 허용한다: 화살표 구역(→ ← ↑ ↓ ↔ ↗ ↻) · 도형 구역(▲ ▼ ● ○ ▾) · `✓` · 자판 기호 `⌘ ⌥`.
(화살표·도형도 U+FE0F가 붙으면 그림 글자로 그려지므로 U+FE0F 자체를 막는다.)

이 파일은 템플릿 · JS · CSS만 읽는다. 파이썬 소스는 글로 읽지 않는다 — 파이썬이 만드는 글은 함수를 부르거나
화면을 그려서 본다.

검수에서 드러난 구멍 둘(다듬기 4차 수리):

- **돌려 적은 그림 글자** — 글자 그대로와 `&#…;`만 봤다. JS 이스케이프(`\u2705` · `\ud83d\uded2` · `\u{1F6D2}`),
  이름 참조(`&starf;`), CSS 이스케이프(`content:"\2705"`)는 통과했다 → 이제 셋 다 풀어서 본다.
- **파이썬이 짓는 화면** — `/api/docs`(로그인 없이 열림) · `/admin/oauth-setup` · `/admin/jobs` · 반려 감시의
  「판매중→반려」 한 줄은 템플릿에 글이 없어 검사가 못 봤다 → 화면을 실제로 그려서 본다.

여전히 못 보는 것(정직): `String.fromCodePoint(0x1F6D2)`처럼 **계산해서** 만드는 글자, 그리고 아래에 이름을
적지 않은 파이썬 인라인 화면. `/admin/diagnostics` 본문(운영자 전용)의 상태 이모지는 아직 남아 있다.
"""
from __future__ import annotations

import html as _html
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


_ENTITY = re.compile(r"&(#[xX][0-9a-fA-F]+|#[0-9]+|[A-Za-z][A-Za-z0-9]{1,31});")


def _entity_pictographs(text: str) -> list[str]:
    """`&#x1F6D2;` · `&#9989;` · `&starf;`처럼 문자 참조로 적은 그림 글자."""
    out = []
    for m in _ENTITY.finditer(text):
        decoded = _html.unescape(m.group(0))
        if decoded != m.group(0) and _pictographs(decoded):
            out.append(m.group(0))
    return out


# JS · 파이썬식 이스케이프: \u{1F6D2} · \U0001F6D2 · \ud83d\uded2(대리 쌍) · \u2705
_ESC_BRACE = re.compile(r"\\u\{([0-9a-fA-F]{1,6})\}")
_ESC_LONG = re.compile(r"\\U([0-9a-fA-F]{8})")
_ESC_PAIR = re.compile(r"\\u([dD][89abAB][0-9a-fA-F]{2})\\u([dD][c-fC-F][0-9a-fA-F]{2})")
_ESC_BMP = re.compile(r"\\u([0-9a-fA-F]{4})")
# CSS 이스케이프: content:"\2705" · "\1F6D2 " (뒤에 16진 글자가 더 붙지 않을 때만)
_ESC_CSS = re.compile(r"\\([0-9a-fA-F]{4,6})(?![0-9a-fA-F])")


def _escaped_pictographs(text: str) -> list[str]:
    """이스케이프로 돌려 적은 그림 글자 — 적힌 모양 그대로 돌려준다."""
    out = []

    def _check(match, cp: int) -> None:
        try:
            ch = chr(cp)
        except (ValueError, OverflowError):
            return
        if _is_pictograph(ch):
            out.append(match.group(0))

    for m in _ESC_BRACE.finditer(text):
        _check(m, int(m.group(1), 16))
    for m in _ESC_LONG.finditer(text):
        _check(m, int(m.group(1), 16))
    for m in _ESC_PAIR.finditer(text):
        hi, lo = int(m.group(1), 16), int(m.group(2), 16)
        _check(m, 0x10000 + ((hi - 0xD800) << 10) + (lo - 0xDC00))
    for m in _ESC_BMP.finditer(text):
        _check(m, int(m.group(1), 16))
    for m in _ESC_CSS.finditer(text):
        _check(m, int(m.group(1), 16))
    return out


def _all_pictographs(text: str) -> list[str]:
    return _pictographs(text) + _entity_pictographs(text) + _escaped_pictographs(text)


def _rel(p: Path) -> str:
    return p.relative_to(ROOT).as_posix()


TEMPLATES = sorted(_rel(p) for p in SRC.rglob("*.html"))
STATIC_JS = sorted(_rel(p) for p in SRC.rglob("*.js") if "static" in p.relative_to(SRC).parts)
STATIC_CSS = sorted(_rel(p) for p in SRC.rglob("*.css") if "static" in p.relative_to(SRC).parts)

# 오너 명시 예외(v53 STEP4 · test_v53_prerender_bookmarklet 이 고정): 북마클릿 「복사」 방식은 크롬이 아이콘을
#   안 붙이므로, **사용자가 직접 적는 북마크 이름** 앞에 ⚡을 붙인다(화면 장식이 아니라 적어 넣을 값).
#   이 파일 · 이 글자 · 이 횟수까지만. 늘어나면 실패한다.
_ALLOWED = {"src/seller_console/templates/bookmarklet.html": ("⚡", 3)}   # 설명 1 + 적어 넣을 이름 2(안내 줄 · 복사한 뒤 안내)

# 이스케이프 예외: CS 모바일의 「추천 답변을 입력칸에 옮길 때 앞머리 표시를 떼는」 정규식 하나.
#   화면에 그리는 글이 아니라 **지우는** 패턴이다. 이 파일 · 이 모양 · 한 번까지만.
_ALLOWED_ESCAPES = {"src/seller_console/static/cs_mobile.js": ("\\u{1F4A1}", 1)}


def _scan(path: str) -> list[str]:
    text = (ROOT / path).read_text(encoding="utf-8")
    if path.endswith(".css"):
        text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)     # CSS 주석은 화면에 닿지 않는다(작업 메모의 ★ 등)
    allow = _ALLOWED.get(path)
    if allow:
        ch, cap = allow
        assert text.count(ch) <= cap, f"{path}: 예외 글자 {ch}가 {text.count(ch)}번 — {cap}번까지만"
        text = text.replace(ch, "")
    esc = _ALLOWED_ESCAPES.get(path)
    if esc:
        shape, cap = esc
        assert text.count(shape) <= cap, f"{path}: 예외 이스케이프 {shape}가 {text.count(shape)}번 — {cap}번까지만"
        text = text.replace(shape, "")
    return _all_pictographs(text)


def test_detector_catches_pictographs_and_passes_text_marks():
    for bad in ("✅", "❌", "⚠️", "⚠", "🔥", "🛒", "⏱", "ℹ️", "⭐", "✨", "🇰🇷", "💡", "🛍️", "↩️", "⬆", "1️⃣"):
        assert _pictographs(bad), f"{bad!r} 를 못 잡는다"
    for ok in ("→", "←", "↑", "↓", "↔", "↗", "↻", "✓", "·", "—", "▲", "▼", "●", "○", "▾", "⌘", "⌥", "₩", "×", "한글 abc 123"):
        assert not _pictographs(ok), f"{ok!r} 는 글로 읽히는 기호다"
    assert _entity_pictographs("a &#x1F6D2; b &#9989; c") == ["&#x1F6D2;", "&#9989;"]
    assert not _entity_pictographs("&#8594; &#x2192; &amp; &#10003;")


def test_detector_catches_escaped_pictographs():
    """검수가 통과시켰던 네 가지 — 이제 전부 잡는다."""
    assert _escaped_pictographs("title.textContent='\\u2705 성공'") == ["\\u2705"]
    assert _escaped_pictographs('"\\ud83d\\uded2 담기"') == ["\\ud83d\\uded2"]
    assert _escaped_pictographs("x = '\\u{1F4A1}' + '\\U0001F525'") == ["\\u{1F4A1}", "\\U0001F525"]
    assert _escaped_pictographs('content:"\\2705"') == ["\\2705"]
    assert _escaped_pictographs('content:"\\1F6D2 "') == ["\\1F6D2"]
    assert _entity_pictographs("&check; &starf; &phone;") == ["&starf;", "&phone;"]      # &check; = ✓ 는 글
    # 글로 읽히는 기호 · 그림 글자가 아닌 이스케이프는 그대로 둔다.
    for ok in ("'\\u2192'", "'\\u2713'", "'\\u00b7'", "'\\uac00'", 'content:"\\2014"', 'content:"\\f101"',
               "/\\d{4}-\\d{2}/", "\\b2700", "&rarr; &middot; &nbsp; &times; &mdash;", "C:\\data\\cafe"):
        assert not _escaped_pictographs(ok) and not _entity_pictographs(ok), ok


def test_scan_covers_console_and_legacy_screens():
    """옛 화면이 목록에서 빠지면 이 검사는 조용히 헛돈다."""
    assert len(TEMPLATES) > 100 and len(STATIC_JS) > 5
    for d in ("src/seller_console/templates/", "src/templates/", "src/auth/templates/", "src/public_site/templates/",
              "src/shop/templates/", "src/dashboard/templates/", "src/channels/templates/"):
        assert any(t.startswith(d) for t in TEMPLATES), f"{d} 가 검사 목록에 없다"
    for f in ("src/seller_console/static/seller.js", "src/seller_console/static/cs_mobile.js"):
        assert f in STATIC_JS
    assert "src/static/app.css" in STATIC_CSS


@pytest.mark.parametrize("path", TEMPLATES)
def test_template_has_no_pictograph(path):
    found = _scan(path)
    assert not found, f"{path}: 그림 글자 {found} — 지우거나 bi-* 아이콘 · 한글 낱말로"


@pytest.mark.parametrize("path", STATIC_JS)
def test_static_js_has_no_pictograph(path):
    found = _scan(path)
    assert not found, f"{path}: 그림 글자 {found} — JS가 화면에 붙이는 글도 같은 규칙"


@pytest.mark.parametrize("path", STATIC_CSS)
def test_static_css_has_no_pictograph(path):
    found = _scan(path)
    assert not found, f"{path}: 그림 글자 {found} — content:\"…\" 로 그리는 글자도 같은 규칙"


@pytest.mark.parametrize("path", TEMPLATES + STATIC_JS)
def test_no_smiley_icons(path):
    """`bi-emoji-*`는 글자가 아니라 아이콘이지만 같은 말투(웃는 얼굴)다 — 화면에 두지 않는다."""
    text = (ROOT / path).read_text(encoding="utf-8")
    assert "bi-emoji-" not in text, f"{path}: bi-emoji-* 아이콘"


def test_start_screen_uses_restrained_icons():
    html = (SRC / "seller_console/templates/onboarding_wizard.html").read_text(encoding="utf-8")
    assert "bi-rocket-takeoff" not in html
    assert "icon: 'bi-shop'" in html                 # 첫 장 = 사이드바와 같은 가게 표시


def test_legacy_toasts_use_the_shared_visible_toast():
    """없는 알림 상자를 찾다 조용히 끝나지 않는다 — 옛 이름도 pcToast로 간다."""
    js = (SRC / "seller_console/static/seller.js").read_text(encoding="utf-8")
    for name in ("showToast", "showGlobalToast"):
        i = js.index("function " + name)
        assert "pcToast(message, type);" in js[i:i + 120]
    assert "uploadToast" not in js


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


# ── 파이썬이 짓는 화면: 소스를 읽지 않고 **그려서** 본다 ─────────────────────────────────────────────
def _text_nodes_with_pictographs(page: str) -> list[str]:
    """그린 HTML에서 그림 글자가 든 조각(스크립트 · 스타일 안의 이스케이프까지)."""
    return [seg.strip()[:80] for seg in re.split(r"[<>\n]", page) if _all_pictographs(seg)]


def test_api_docs_group_names_are_plain_words():
    """`/api/docs`는 로그인 없이 열린다. 묶음 이름마다 이모지가 붙어 있었다(17개)."""
    from src.docs.doc_renderer import DocRenderer

    prefixes = ("/api/v1/payments/x", "/api/v1/cs/x", "/api/v1/products", "/api/v1/orders", "/api/v1/inventory",
                "/api/v1/shipping", "/api/v1/pricing", "/api/v1/analytics", "/api/v1/tenants", "/api/v1/auth",
                "/api/v1/other", "/api/docs/x", "/api/dashboard/x", "/admin/x", "/seller/x", "/webhook/x",
                "/health/x", "/elsewhere")
    spec = {"info": {"title": "t", "version": "1", "description": "d"},
            "paths": {p: {"get": {"summary": "s"}} for p in prefixes}}
    page = DocRenderer().render_html(spec)
    assert page.count('class="accordion-item"') == len(prefixes)        # 묶음 18개가 전부 그려졌다
    assert ">홈</a>" in page and "헬스체크" in page and "기타" in page
    assert not _text_nodes_with_pictographs(page)


def _app_client(monkeypatch, *, admin: bool = False):
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    from src.order_webhook import app

    client = app.test_client()
    if admin:
        with client.session_transaction() as sess:
            sess["user_id"] = "owner"
            sess["user_email"] = "admin@test.com"
            sess["email"] = "admin@test.com"
            sess["user_role"] = "admin"
    return client


def test_public_api_docs_page_has_no_pictograph(monkeypatch):
    resp = _app_client(monkeypatch).get("/api/docs/")
    page = resp.get_data(as_text=True)
    assert resp.status_code == 200 and "accordion" in page
    assert not _text_nodes_with_pictographs(page)


@pytest.mark.parametrize("url, mark", [("/admin/oauth-setup", "OAuth 설정 가이드"), ("/admin/jobs", "잡 큐 관리")])
def test_admin_inline_pages_have_no_pictograph(monkeypatch, url, mark):
    """운영자 전용이지만 화면이다 — 제목 · 배지 · 버튼의 이모지를 걷었다."""
    resp = _app_client(monkeypatch, admin=True).get(url)
    page = resp.get_data(as_text=True)
    assert resp.status_code == 200 and mark in page
    assert not _text_nodes_with_pictographs(page)


def _resale_history():
    """팔리던 상품이 반려로 내려간 이력(판매중 → 승인반려)."""
    return 200, {"data": [{"statusName": "승인완료", "createdAt": "2026-12-01T00:00:00"},
                          {"statusName": "판매중", "createdAt": "2026-12-02T00:00:00"},
                          {"statusName": "승인반려", "comment": "상품명 부적합", "createdAt": "2026-12-10T00:00:00"}]}


def test_reject_watch_screen_alert_keeps_meaning_without_mark():
    """알림 글(텔레그램)은 표시를 그대로 달고, 화면용 한 줄만 「주의:」로 읽힌다."""
    from src.pipeline import reject_watch as RW

    scan = RW.scan_rejections([{"sid": "16359486080", "title": "t", "account": "gogane"}],
                              history_fn=lambda sid, acct: _resale_history())
    assert scan["resale_rejections"] == 1 and _pictographs(scan["alert"])          # 알림 원문은 그대로
    shown = RW.screen_alert(scan["alert"])
    assert shown.startswith("주의: 판매중→반려 1건(우선) · 반려 1건")
    assert not _pictographs(shown)
    assert shown.replace("주의: ", "", 1) == "".join(c for c in scan["alert"] if not _is_pictograph(c)).strip()
    assert RW.screen_alert("반려 0건 — 없음") == "반려 0건 — 없음"                  # 표시가 없으면 손대지 않는다


def test_reject_watch_screen_shows_no_mark_for_resale_rejection(monkeypatch):
    """조회(POST) 뒤에만 뜨는 한 줄 — 쿠팡으로 나가는 호출 없이 화면을 그려 본다."""
    import src.pipeline.coupang_replicate as CR
    import src.uploaders.coupang_uploader as CU

    class _Uploader:
        def __init__(self, *args, **kwargs):
            pass

        def get_status_histories(self, sid):
            return _resale_history()

    monkeypatch.setattr(CR, "_account_creds", lambda account: ("ak", "sk", "A00"))
    monkeypatch.setattr(CU, "CoupangUploader", _Uploader)
    resp = _app_client(monkeypatch).post("/seller/sourcing/reject-watch",
                                         data={"sids": "16359486080", "account": "gogane"})
    page = resp.get_data(as_text=True)
    assert resp.status_code == 200
    tiles = re.findall(r'class="op-tile-sub">([^<]*)', page)
    assert any(t.startswith("주의: 판매중→반려 1건(우선)") for t in tiles), tiles
    assert not _text_nodes_with_pictographs(page)
