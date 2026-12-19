"""콘솔 공통 스타일과 앱 셸의 갱신 계약."""
import re
from pathlib import Path

CSS = Path("src/static/app.css").read_text(encoding="utf-8")


def test_buttons_and_mobile_controls():
    button = CSS.split(".btn {", 1)[1].split("}")[0]
    for rule in ("display: inline-flex", "align-items: center", "justify-content: center", "word-break: keep-all"):
        assert rule in button
    assert "--touch-min: 44px" in CSS
    assert "body .btn.btn-sm, body .form-control, body .form-select { min-height: var(--touch-min)" in CSS
    console = Path("src/seller_console/static/console.css").read_text(encoding="utf-8")
    assert ".console-body .btn, .console-body .form-control, .console-body .form-select { min-height: var(--touch-min)" in console


def test_warning_text_contrasts_with_tinted_background():
    def luma(rgb):
        channels = (n / 255 for n in rgb)
        linear = [n / 12.92 if n <= .04045 else ((n + .055) / 1.055) ** 2.4 for n in channels]
        return sum(x * y for x, y in zip(linear, (.2126, .7152, .0722)))

    def rgb(name):
        return bytes.fromhex(re.search(r"--" + name + r": #([a-fA-F0-9]{6})", CSS)[1])

    assert ".pc-badge-off { color: var(--warning-text)" in CSS
    bg = [.14 * a + .86 * b for a, b in zip(rgb("orange"), rgb("cream"))]
    assert (luma(bg) + .05) / (luma(rgb("warning-text")) + .05) >= 4.5


def test_mobile_catalog_clips_only_title_and_reserves_rail_for_name_sort():
    title = CSS.split(".table-cards.pc-swiss-table > tbody > tr > td.cardcell-title {", 1)[1].split("}")[0]
    assert "overflow: hidden" in title and "-webkit-line-clamp: 2" in title
    assert "td[data-label]:not(.cardcell-title)" in CSS
    assert ':not(:has(#ctSort option[value="title_asc"][selected])) .kgp-fs-rail' in CSS


def test_home_tiles_and_diagnostics_reflow():
    assert ".hb-mcell { display: inline;" in CSS
    assert ".hb-e .hb-tile:nth-child(even)" in CSS and ".hb-c .hb-tile:nth-child(even)" in CSS
    assert ".op-tiles-4 { grid-template-columns: repeat(2," in CSS.split("@media (max-width: 1599.98px)")[1]
    assert ".op-tiles:not(.op-tiles-4) { grid-template-columns: minmax(0, 1fr)" in CSS
    assert ".op-tiles-4 .op-tile { aspect-ratio: auto" in CSS
    dash = Path("src/seller_console/templates/dashboard.html").read_text(encoding="utf-8")
    assert "c.now_n + '단계 바로 가능'" in dash


def test_worker_revalidates_static_assets_before_offline_fallback():
    sw = Path("src/seller_console/static/sw.js").read_text(encoding="utf-8")
    body = sw.split("async function loadStatic", 1)[1]
    assert body.index("fetch(request, { cache: 'no-cache' })") < body.index("caches.match(request)")
    assert body.index("STATIC_ASSETS.includes(url.pathname)") < body.index("cache.put(request, response.clone())")
    assert "OFFLINE_FALLBACK" not in body
