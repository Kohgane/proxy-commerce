"""카탈로그 마켓 열 한 줄 · 마켓 현황 연결 확인 뒤 초점 · 한지 바탕 보조 글씨 대비.

템플릿과 CSS만 읽는다(소스 .py는 읽지 않는다).
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CSS = (ROOT / "src/static/app.css").read_text(encoding="utf-8")
TPL = ROOT / "src/seller_console/templates"
ROWS = (TPL / "catalog_rows.html").read_text(encoding="utf-8")
MARKETS = (TPL / "markets.html").read_text(encoding="utf-8")


def _rule(selector):
    i = CSS.index(selector + " {")
    return CSS[i:CSS.index("}", i)]


def _lum(hex_):
    ch = [int(hex_[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    ch = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in ch]
    return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2]


def _ratio(a, b):
    hi, lo = sorted((_lum(a), _lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _token(name):
    return re.search(r"%s:\s*(#[0-9A-Fa-f]{6})" % re.escape(name), CSS).group(1)


def test_catalog_market_name_stays_on_one_line():
    # 줄여 보일 때도 전체 이름을 잃지 않는다(title)
    assert '<div class="ct-mk" title="{{ row.store_name }}">{{ row.store_name }}</div>' in ROWS
    # 한 줄 말줄임은 표 문법 한 곳에서 받는다(화면 슬라이스가 다시 정하지 않는다)
    grammar = CSS[CSS.index(".pc-swiss-table > tbody > tr > td.cardcell-title,"):][:400]
    head, body = grammar.split("{", 1)
    assert ".ct-mk" in head and "white-space: nowrap" in body.split("}")[0] and "text-overflow: ellipsis" in body.split("}")[0]
    # 상한은 길이 값 그대로 — %가 섞이면 칸 폭 계산에서 상한이 빠져 긴 이름이 열을 넓힌다
    assert "\n.ct-mk { max-width: 11rem; }" in CSS
    assert "max-width: min(11rem, 100%)" not in CSS
    # 폰 카드에선 묶지 않는다 — 긴 이름은 카드 안에서 낱말 단위로 접힌다
    assert "@media (max-width: 767.98px) { .ct-mk { max-width: none; white-space: normal; word-break: keep-all; } }" in CSS
    assert "4.5rem" not in _rule(".ct-col-mk")          # '스마트스토어'를 두 줄로 꺾던 고정 폭


def test_tablet_rules_are_scoped_to_catalog_table_and_headers_break_between_words():
    scope = ".ct-page .pc-swiss-table:has(> #catalogRows)"
    th = _rule(scope + " > thead th")
    assert "white-space: normal" in th and "word-break: keep-all" in th     # '상품/번호'로 끊기지 않게
    assert "min-width: 7rem" in _rule(scope + " > tbody > tr > td.cardcell-title")
    # 등록 이력도 .ct-page다 — 범위 없는 규칙이 그 표의 제목 줄까지 건드렸다
    assert ".ct-page .pc-swiss-table > thead th {" not in CSS
    assert ".ct-page .pc-swiss-table > tbody > tr > td.cardcell-title {" not in CSS
    assert 'id="catalogRows"' in (TPL / "catalog.html").read_text(encoding="utf-8")
    assert "catalogRows" not in (TPL / "listing_history.html").read_text(encoding="utf-8")


def test_catalog_price_line_does_not_stack_per_character():
    assert '.ct-page .pc-swiss-table > tbody > tr > td[data-label="가격"] > div { white-space: nowrap; }' in CSS
    assert 'data-label="가격"' in ROWS


def test_diagnostics_moves_focus_to_result_and_announces():
    assert 'id="marketDiagnosticsResult"' in MARKETS
    grid = MARKETS[MARKETS.index('id="marketDiagnosticsResult"'):][:200]
    assert 'tabindex="-1"' in grid and 'role="group"' in grid and "aria-label=" in grid
    card = MARKETS[MARKETS.index('data-market-card="{{ hub.marketplace }}"'):][:160]
    assert 'tabindex="-1"' in card
    assert 'id="marketDiagnosticsDetail" role="status" aria-live="polite"' in MARKETS
    run = MARKETS[MARKETS.index("async function runMarketDiagnostic"):]
    assert "focusMarketDiagnosticResult(market, origin);" in run[:run.index("function focusMarketDiagnosticResult")]
    fn = MARKETS[MARKETS.index("function focusMarketDiagnosticResult"):][:900]
    assert ".focus()" in fn
    # 점검 중 다른 곳으로 옮겨 간 초점은 빼앗지 않는다
    assert "const origin = document.activeElement;" in run[:400]
    assert "if (!lost && active !== origin) return;" in fn and fn.index("return;") < fn.index(".focus()")
    # 초점이 간 자리는 보여야 한다
    assert ".mk-diag .mk-grid:focus-visible, .mk-diag .mk-tile:focus-visible { outline: 2px solid var(--teal);" in CSS


def test_muted_text_on_hanji_meets_aa_only_on_this_screen():
    bg, muted = _token("--bg"), _token("--text-muted")
    assert _ratio(muted, bg) < 4.5                       # 토큰 그대로는 한지 바탕에서 모자란다(그래서 고친다)
    assert muted.upper() == "#7A726A"                    # 토큰 값은 그대로 — 다른 화면이 물고 있다
    assert '<div class="mk-page mk-page-status">' in MARKETS
    rule = _rule(".mk-page-status")
    m = re.search(r"--text-muted:\s*color-mix\(in srgb, var\(--text\) (\d+)%, var\(--muted\)\)", rule)
    assert m, "이 화면의 보조 글씨는 있는 토큰 둘을 섞어 쓴다"
    k = int(m.group(1)) / 100
    a, b = _token("--text"), _token("--muted")
    mixed = "#" + "".join("%02X" % round(int(a[i:i + 2], 16) * k + int(b[i:i + 2], 16) * (1 - k)) for i in (1, 3, 5))
    for surface in (bg, _token("--surface-warm")):
        assert _ratio(mixed, surface) >= 4.5
    assert "--pc-color-text-muted: var(--text-muted)" in rule and "--bs-code-color: var(--text-muted)" in rule
