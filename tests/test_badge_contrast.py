"""tests/test_badge_contrast.py — 상태 뱃지·오버라인 글자는 종이 위에서 읽힌다(WCAG AA 4.5:1).

실측(/seller/markets): `pc-badge-on` 2.71~2.84:1, `pc-badge-danger` 3.59~3.76:1, 금 오버라인 4.39:1,
적색 오류 숫자 4.39:1. 원색을 옅은 색면 위 11~13px 글자로 그대로 쓰면 한지에서 못 읽는다.

고친 방식: **면·테두리는 원색 그대로, 글자만 먹을 섞어 내린다**(`--teal-ink` 등, 기존 토큰의 color-mix).
여기서는 브라우저 없이 CSS만 읽어 계산한다 — 변형마다 `color`와 `background`를 풀어
우리 종이 면(--bg·--paper·--surface-warm·--surface·--cream) 위에 얹은 뒤 대비를 잰다.
정체성도 같이 지킨다: 청록=상태 · 주황=할 일 · 적=실패 · 금=악센트 (글자 색상의 색상각이 제 계열에 남는다).
"""
from __future__ import annotations

import colorsys
import re
from pathlib import Path

import pytest

APP = Path("src/static/app.css").read_text(encoding="utf-8")
CONSOLE = Path("src/seller_console/static/console.css").read_text(encoding="utf-8")
TEMPLATES = Path("src/seller_console/templates")
LISTINGS = "".join(re.findall(r"<style>(.*?)</style>", (TEMPLATES / "_market_listings.html").read_text(encoding="utf-8"), re.S))

AA = 4.5
SURFACES = ("--bg", "--paper", "--surface-warm", "--surface", "--cream")


# ── CSS 읽기 ────────────────────────────────────────────────────────────────
def _strip(css: str) -> str:
    return re.sub(r"/\*.*?\*/", "", css, flags=re.S)


def _root_tokens(css: str) -> dict:
    css = _strip(css)
    tokens = {}
    for m in re.finditer(r":root\s*\{", css):
        i = m.end(); depth = 1
        while i < len(css) and depth:
            depth += {"{": 1, "}": -1}.get(css[i], 0)
            i += 1
        for name, value in re.findall(r"(--[\w-]+)\s*:\s*([^;{}]+);", css[m.end():i]):
            tokens[name] = value.strip()
    return tokens


TOKENS = _root_tokens(APP)


def _rules(css: str):
    """(선택자, 선언 dict) — @media 안쪽까지 가장 안쪽 블록만 편다."""
    for sel_list, body in re.findall(r"([^{}]+)\{([^{}]*)\}", _strip(css)):
        decl = {}
        for part in body.split(";"):
            if ":" in part:
                k, v = part.split(":", 1)
                decl[k.strip()] = v.strip()
        for sel in sel_list.split(","):
            yield " ".join(sel.split()), decl


def _decls(css: str, selector: str, prop: str) -> list:
    return [d[prop] for s, d in _rules(css) if s == selector and prop in d]


# ── 색 계산 ─────────────────────────────────────────────────────────────────
def _split_top(s: str) -> list:
    out, depth, cur = [], 0, ""
    for ch in s:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            out.append(cur.strip()); cur = ""
        else:
            cur += ch
    out.append(cur.strip())
    return out


def _color(value: str):
    """CSS 색 값 → (r, g, b, a) 0~1. 토큰·폴백·color-mix(in srgb)·hex·transparent만 안다."""
    v = value.strip()
    if v == "transparent":
        return (0.0, 0.0, 0.0, 0.0)
    m = re.fullmatch(r"#([0-9a-fA-F]{6})", v)
    if m:
        h = m.group(1)
        return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)) + (1.0,)
    if v.startswith("var(") and v.endswith(")"):
        args = _split_top(v[4:-1])
        if args[0] in TOKENS:
            return _color(TOKENS[args[0]])
        assert len(args) > 1, f"정의 없는 토큰 {args[0]} — 그 선언은 조용히 죽는다"
        return _color(",".join(args[1:]))
    if v.startswith("color-mix(") and v.endswith(")"):
        space, a, b = _split_top(v[len("color-mix("):-1])
        assert space == "in srgb", space

        def side(part):
            m = re.fullmatch(r"(.*?)\s+([\d.]+)%", part)
            return (_color(m.group(1)), float(m.group(2)) / 100) if m else (_color(part), None)

        (ca, pa), (cb, pb) = side(a), side(b)
        if pa is None and pb is None:
            pa = pb = 0.5
        elif pa is None:
            pa = 1 - pb
        elif pb is None:
            pb = 1 - pa
        alpha = ca[3] * pa + cb[3] * pb
        if alpha == 0:
            return (0.0, 0.0, 0.0, 0.0)
        rgb = tuple((ca[i] * ca[3] * pa + cb[i] * cb[3] * pb) / alpha for i in range(3))
        return rgb + (alpha,)
    raise AssertionError(f"풀 수 없는 색 값: {value!r}")


def _over(fg, bg):
    a = fg[3]
    return tuple(fg[i] * a + bg[i] * (1 - a) for i in range(3)) + (1.0,)


def _lum(c):
    def f(x):
        return x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4
    return 0.2126 * f(c[0]) + 0.7152 * f(c[1]) + 0.0722 * f(c[2])


def _ratio(a, b):
    x, y = _lum(a), _lum(b)
    return (max(x, y) + 0.05) / (min(x, y) + 0.05)


def _hue(c):
    return colorsys.rgb_to_hsv(*c[:3])[0] * 360


def _worst(ink: str, tint: str):
    """글자색을, 색면을 각 종이 위에 얹은 바탕과 견준 최저 대비."""
    worst = (99.0, "")
    for name in SURFACES:
        base = _color(TOKENS[name])
        bg = _over(_color(tint), base)
        r = _ratio(_over(_color(ink), bg), bg)
        worst = min(worst, (r, name))
    return worst


# ── 계산기 자체가 맞나(알려진 값) ───────────────────────────────────────────
def test_calculator_matches_known_values():
    assert round(_ratio(_color("#000000"), _color("#FFFFFF")), 1) == 21.0
    assert round(_ratio(_color("#777777"), _color("#FFFFFF")), 2) == 4.48      # AA 경계 바로 아래로 알려진 회색
    # 고치기 전 실측을 그대로 재현한다 — 원색 청록 글자 + 청록 13% 면, --bg 위 2.71:1
    old = _ratio(_color("var(--teal)"), _over(_color("color-mix(in srgb, var(--teal) 13%, transparent)"), _color("var(--bg)")))
    assert round(old, 2) == 2.71


# ── 뱃지 변형: (CSS, 선택자, 면을 물려주는 선택자, 계열 토큰) ────────────────
BADGES = [
    (APP, ".pc-badge-on", None, "--teal"),
    (APP, ".pc-badge-off", None, "--orange"),
    (APP, ".pc-badge-danger", None, "--danger"),
    (APP, ".pc-badge-caution", None, "--gold"),
    (APP, ".pc-badge-muted", None, None),
    (APP, ".pc-lc-progress", None, "--gold"),
    (APP, ".pc-lc-done", None, "--teal"),
    (APP, ".pc-lc-cancel", None, None),
    (APP, ".pc-lc-return", None, "--st-return"),
    (APP, ".kgp-cl-badge", None, "--teal"),
    (APP, ".kgp-cl-badge.is-latest", None, "--orange"),
    (APP, ".kgp-badge-quiet", None, None),
    (APP, ".ch-badge-warn", None, "--orange"),
    (APP, ".mc-badge", None, None),
    (APP, ".mc-badge.on", None, "--teal"),
    (APP, ".mk-chip", None, None),
    (APP, ".mk-chip.mk-chip-dup", None, "--orange"),
    (APP, ".mk-chip.mk-chip-left", None, None),
    (APP, ".mk-chip.tone-ok", None, "--success"),
    (APP, ".mk-chip.tone-bad", None, "--danger"),
    (APP, ".mk-chip.tone-fail", None, "--orange"),
    (APP, ".mk-badge.kind-bad", None, "--danger"),
    (APP, ".mk-badge.kind-fail", None, "--orange"),
    (APP, ".mk-badge.kind-done", None, None),          # 채운 원 — 흰 글자 대 채움색(폰·데스크톱 선언 둘 다)
    (LISTINGS, ".ml-tone-ok", None, "--success"),      # 마켓 등록 목록 조각의 <style> 안 규칙
    (LISTINGS, ".ml-tone-bad", None, "--danger"),
    (LISTINGS, ".ml-tone-fail", None, "--orange"),
]


@pytest.mark.parametrize("css,selector,bg_from,family", BADGES, ids=[b[1] for b in BADGES])
def test_badge_text_reads_on_every_paper_surface(css, selector, bg_from, family):
    inks = _decls(css, selector, "color")
    tints = _decls(css, bg_from or selector, "background") or ["transparent"]
    assert inks, f"{selector}: 글자색 선언이 없다"
    for ink in inks:                      # 미디어쿼리 안의 재선언까지 전부
        for tint in tints:
            ratio, where = _worst(ink, tint)
            assert ratio >= AA, f"{selector}: {ink} / {tint} — {where} 위 {ratio:.2f}:1 (< {AA})"
        if family:                        # 색은 계열에 남는다 — 먹만 섞였지 다른 색이 되지 않았다
            diff = abs(_hue(_color(ink)) - _hue(_color(TOKENS[family])))
            assert min(diff, 360 - diff) <= 12, f"{selector}: {ink} 색상각이 {family}에서 {diff:.0f}° 벗어났다"


# ── 면 없이 종이에 바로 놓이는 작은 글자: 금 오버라인 · 적색 오류 숫자 ────────
BARE = [
    (APP, ".pc-overline", "--gold"),
    (CONSOLE, ".console-kpi-label", "--gold"),
    (APP, ".kgp-cl-eyebrow", "--gold"),
    (APP, ".mc-step-n", "--gold"),
    (APP, ".mk-count-v.is-alert", "--danger"),
    (APP, ".mk-sum-v.is-alert", "--danger"),
    (APP, ".hb-mtable .is-bad", "--danger"),
    (CONSOLE, ".hb-mcard-sub .is-bad", "--danger"),
    (APP, ".hb-grid .console-kpi-label", None),        # 대시보드는 기본 규칙을 덮어쓴다 — 덮어쓴 쪽을 잰다
]


@pytest.mark.parametrize("css,selector,family", BARE, ids=[b[1] for b in BARE])
def test_bare_accent_text_reads_on_every_paper_surface(css, selector, family):
    inks = _decls(css, selector, "color")
    assert inks, f"{selector}: 글자색 선언이 없다"
    for ink in inks:
        ratio, where = _worst(ink, "transparent")
        assert ratio >= AA, f"{selector}: {ink} — {where} 위 {ratio:.2f}:1 (< {AA})"
        if family:
            diff = abs(_hue(_color(ink)) - _hue(_color(TOKENS[family])))
            assert min(diff, 360 - diff) <= 12, f"{selector}: 색상각이 {family}에서 {diff:.0f}° 벗어났다"


def test_filled_done_badge_stays_teal_or_green():
    """채움색을 짙게 했어도 계열은 남는다 — 등록됨 = 청록(폰 카드는 초록) 채움."""
    fills = _decls(APP, ".mk-badge.kind-done", "background")
    assert len(fills) == 2, fills
    for fill in fills:
        assert 150 <= _hue(_color(fill)) <= 180, (fill, _hue(_color(fill)))


# ── 먹색 표지(.bridge-cover) 위: 종이용 먹 글자는 묻힌다 — 표지 전용 글자색이 따로 있어야 한다 ──
def _badges_inside_covers() -> set:
    found = set()
    for tpl in TEMPLATES.rglob("*.html"):
        text = tpl.read_text(encoding="utf-8")
        for block in re.findall(r'<header class="[^"]*\bbridge-cover\b[^"]*">(.*?)</header>', text, re.S):
            found.update(re.findall(r"\bpc-badge-[a-z]+\b", block))
    return found


def test_cover_scan_finds_the_known_badges():
    assert {"pc-badge-muted", "pc-badge-off"} <= _badges_inside_covers()


def test_badges_on_the_ink_cover_read_on_ink():
    """수정됨(2.38:1)·목업(1.82:1)이 표지에서 안 읽혔다 — 표지 안에 쓰인 변형마다 표지용 글자색이 있고 먹 위에서 읽힌다."""
    (cover,) = _decls(APP, ".bridge-cover", "background")
    assert cover == "var(--ink)"
    base = _color(cover)
    for variant in sorted(_badges_inside_covers()):
        inks = _decls(APP, f".bridge-cover .{variant}", "color")
        assert inks, f".bridge-cover .{variant}: 표지용 글자색이 없다 — 종이용 먹 글자가 먹 바탕에 묻힌다"
        tints = _decls(APP, f".bridge-cover .{variant}", "background") or _decls(APP, f".{variant}", "background")
        for ink in inks:
            for tint in tints:
                bg = _over(_color(tint), base)
                ratio = _ratio(_over(_color(ink), bg), bg)
                assert ratio >= AA, f".bridge-cover .{variant}: {ink} — 먹 위 {ratio:.2f}:1 (< {AA})"


def test_link_inside_a_badge_takes_the_badge_ink():
    """뱃지 안 글자 링크(「빼기」)가 부트스트랩 파랑(3.51:1)으로 남지 않는다 — 뱃지 글자색을 물려받고 밑줄로 링크임을 보인다."""
    for selector in (".pc-badge .btn-link", ".pc-badge .btn-link:hover", ".pc-badge .btn-link:focus-visible"):
        assert _decls(APP, selector, "color") == ["inherit"], selector
        assert _decls(APP, selector, "text-decoration") == ["underline"], selector


# ── /dashboard/ 는 제 토큰 묶음을 가진 다른 셸 — 그려진 HTML의 <style>에서 오버라인을 잰다 ──
def test_admin_dashboard_overline_reads_on_its_paper(mock_env, monkeypatch):
    from unittest.mock import patch
    from flask import Flask
    monkeypatch.setenv("DASHBOARD_WEB_UI_ENABLED", "1")
    monkeypatch.setenv("GOOGLE_SHEET_ID", "test-sheet-id")
    from src.dashboard.web_ui import web_ui_bp
    app = Flask(__name__)
    app.secret_key = "test-secret-badge"
    app.config["TESTING"] = True
    app.register_blueprint(web_ui_bp)
    with app.test_client() as c:
        with c.session_transaction() as sess:
            sess.update(user_id="admin-test", user_role="admin", user_email="admin@example.com")
        with patch("src.dashboard.web_ui._load_orders", return_value=[]), \
             patch("src.dashboard.web_ui._load_collected_products", return_value=[]), \
             patch("src.dashboard.web_ui._get_fx_rates", return_value={}):
            resp = c.get("/dashboard/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'class="kgp-overline"' in html
    css = "".join(re.findall(r"<style>(.*?)</style>", html, re.S))
    shell = _root_tokens(css)
    (ink,) = _decls(css, ".kgp-overline", "color")
    saved = dict(TOKENS)
    TOKENS.clear(); TOKENS.update(shell)
    try:
        colour = _color(ink)
        gold = _color(shell["--gold"])
        for surface in ("--paper", "--hanji", "--surface"):
            ratio = _ratio(colour, _color(shell[surface]))
            assert ratio >= AA, f".kgp-overline: {ink} — {surface} 위 {ratio:.2f}:1 (< {AA})"
    finally:
        TOKENS.clear(); TOKENS.update(saved)
    diff = abs(_hue(colour) - _hue(gold))
    assert min(diff, 360 - diff) <= 12, f".kgp-overline 색상각이 금에서 {diff:.0f}° 벗어났다"


# ── 글자 먹 토큰은 기존 토큰에서만 나온다(새 색 발명 0) ──────────────────────
def test_ink_tokens_are_derived_from_existing_tokens_only():
    for tok, base in (("--teal-ink", "--teal-strong"), ("--danger-ink", "--danger"), ("--success-ink", "--success"),
                      ("--return-ink", "--st-return"), ("--muted-ink", "--text-muted")):
        value = TOKENS[tok]
        assert value.startswith("color-mix(in srgb, var(%s) " % base) and value.endswith(", var(--ink))"), (tok, value)
        assert "#" not in value, f"{tok}: 하드코딩 hex"


def test_badge_tints_keep_the_raw_brand_colour():
    """원색은 면·테두리에 남는다 — 글자만 내렸지 뱃지 색면을 바꾸지 않았다."""
    for selector, tok in ((".pc-badge-on", "--teal"), (".pc-badge-off", "--orange"),
                          (".pc-badge-danger", "--danger"), (".pc-badge-caution", "--gold"),
                          (".pc-lc-done", "--teal"), (".pc-lc-return", "--st-return")):
        (tint,) = _decls(APP, selector, "background")
        (edge,) = _decls(APP, selector, "border-color")
        assert f"var({tok}" in tint and f"var({tok}" in edge, selector
