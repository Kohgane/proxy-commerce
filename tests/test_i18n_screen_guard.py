"""영어 화면 가드 — 「영어로 등록한 화면」은 실제로 그려서 한글이 남지 않았는지 본다.

화면이 영어가 되는 조건은 둘이다: 등록부(`i18n_screens.SCREENS`)에 "en"으로 올라 있고 **이 가드를 통과**한다.
그 밖의 화면은 영어 모드에서 영어 껍데기 + `<main lang="ko">` + 한 줄 알림으로 「아직 한국어」라고 정직하게 말한다.

전부 테스트 클라이언트로 그린 응답과 JS·사전 파일을 읽는다(파이썬 소스 글자는 안 읽는다).
등록된 화면이 아직 없어도 기계가 도는지는 맨 아래 「시험 화면」이 본다 — 있는 주소 하나의 뷰를 잠깐 바꿔 끼워서.
"""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from src.seller_console import i18n, i18n_screens
from tests import _i18n_guard as G

SRC = Path(__file__).resolve().parents[1] / "src"
SELLER_JS = "seller_console/static/seller.js"

#: kt 밖에 남겨도 되는 JS 한글 글자 수 — 번역하면 안 되는 **데이터**(숫자 단위 억·만, 서버 문장을 알아보는 정규식 넷).
JS_BARE_ALLOWED = {SELLER_JS: 6}
#: 껍데기 인라인 스크립트에 남겨도 되는 한글 글자(개발자 콘솔 로그 — 사람 화면에 안 나온다).
INLINE_BARE_ALLOWED = {"[SW] 등록 성공", "[SW] 등록 실패"}

SENTINEL = "센티널상품 가나다라"                       # 심어 둔 사용자 데이터 — 번역도 삭제도 되면 안 된다


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    from src.order_webhook import app as flask_app
    flask_app.config["TESTING"] = True
    return flask_app


def _client(app, lang="en", admin=False):
    c = app.test_client()
    if lang:
        c.set_cookie("kgp_lang", lang)
    if admin:
        with c.session_transaction() as s:
            s.update(user_id="u1", user_email="demo@goga.kr", user_name="demo", user_role="admin")
    return c


def _seller_get_rules(app):
    return sorted((r for r in app.url_map.iter_rules()
                   if r.rule.startswith("/seller") and "GET" in r.methods and not r.arguments),
                  key=lambda r: r.rule)


# ── 화면 하나를 재는 자 ───────────────────────────────────────────────────────
def check_english_screen(html: str, entry: dict, sentinels=()) -> list[str]:
    """영어로 등록한 화면이 지켜야 할 것 — 어긴 것을 문장으로 돌려준다(빈 목록 = 통과)."""
    problems = []
    w = G.walk(html, sentinels)
    if w.html_lang != "en":
        problems.append(f"<html lang>이 en이 아니다: {w.html_lang!r}")
    if w.main_lang:
        problems.append(f"영어 화면인데 <main lang={w.main_lang!r}>")
    if 'data-role="i18n-notice"' in html:
        problems.append("영어 화면에 「아직 한국어」 알림이 떴다")
    if 'data-role="i18n-dict"' not in html:
        problems.append("브라우저 사전(/seller/i18n/en.js)을 싣지 않았다")
    for where, text in w.found:
        problems.append(f"한글이 남았다 {where}: {text}")
    budget = int(entry.get("islands") or 0)
    if w.islands > budget:
        problems.append(f'lang="ko" 섬이 {w.islands}개 — 등록부가 허락한 건 {budget}개')
    for s in sentinels:
        if s not in html:
            problems.append(f"사용자 데이터가 사라졌다: {s}")
    dictionary = i18n.js_dictionary()
    for script in w.inline_scripts:
        rep = G.js_hangul_report(script, dictionary)
        for lit in rep["missing"]:
            problems.append(f"인라인 스크립트의 kt 문장이 사전에 없다: {lit}")
        for lit in rep["bare"]:
            if lit not in INLINE_BARE_ALLOWED and not any(s in lit for s in sentinels):
                problems.append(f"인라인 스크립트에 kt 밖 한글: {lit[:60]}")
    for rel in [SELLER_JS, *(entry.get("scripts") or ())]:
        rep = G.js_hangul_report((SRC / rel).read_text(encoding="utf-8"), dictionary)
        for lit in rep["missing"]:
            problems.append(f"{rel}: kt 문장이 사전에 없다: {lit}")
        allowed = JS_BARE_ALLOWED.get(rel, 0)
        if len(rep["bare"]) > allowed:
            problems.append(f"{rel}: kt 밖 한글 글자 {len(rep['bare'])}개(허용 {allowed}) — {rep['bare'][:5]}")
    return problems


def _path_of(app, endpoint, entry):
    if entry.get("path"):
        return entry["path"]
    rules = [r for r in app.url_map.iter_rules(endpoint) if not r.arguments]
    assert rules, f"{endpoint}: 인자 없는 주소가 없다 — 등록부에 path를 적어야 잴 수 있다"
    return rules[0].rule


# ── 등록된 영어 화면 전부 ─────────────────────────────────────────────────────
@pytest.mark.parametrize("endpoint", i18n_screens.english_screens())
def test_registered_english_screen_has_no_korean(app, endpoint):
    entry = i18n_screens.entry(endpoint)
    r = _client(app, "en").get(_path_of(app, endpoint, entry))
    assert r.status_code == 200, f"{endpoint}: {r.status_code}"
    problems = check_english_screen(r.get_data(as_text=True), entry)
    assert not problems, f"{endpoint} — 영어 화면 가드 실패:\n  " + "\n  ".join(problems)


@pytest.mark.parametrize("endpoint,api", [(ep, api) for ep in i18n_screens.english_screens()
                                         for api in (i18n_screens.entry(ep).get("apis") or ())])
def test_registered_screen_apis_speak_english(app, endpoint, api):
    r = _client(app, "en").get(api, headers={"Referer": _path_of(app, endpoint, i18n_screens.entry(endpoint))})
    payload = r.get_json(silent=True)
    assert payload is not None, f"{api}: JSON이 아니다({r.status_code})"
    found = G.hangul_in_api(payload)
    assert not found, f"{endpoint} 의 {api} — 사람용 칸에 한글: {found}"


# ── 등록부가 실제와 맞는가 ────────────────────────────────────────────────────
def test_registry_names_are_real_endpoints(app):
    known = {r.endpoint for r in app.url_map.iter_rules()}
    ghosts = sorted(set(i18n_screens.SCREENS) - known)
    assert not ghosts, f"등록부에 없는 화면 이름이 있다: {ghosts}"
    for ep, e in i18n_screens.SCREENS.items():
        assert e.get("status") in ("en", "ko"), ep
        assert e.get("reason"), f"{ep}: 왜 그 상태인지 적어야 한다"
        for name in e.get("catalogs") or ():
            assert name in i18n.catalog_names(), f"{ep}: 사전 {name}.json 이 없다"
        for rel in e.get("scripts") or ():
            assert (SRC / rel).is_file(), f"{ep}: 스크립트 {rel} 가 없다"


def _sweep(app, admin):
    """영어 모드로 /seller 의 인자 없는 GET 주소를 전부 그려, 200 HTML인 것만 (rule, endpoint, html)로."""
    c = _client(app, "en", admin=admin)
    for rule in _seller_get_rules(app):
        r = c.get(rule.rule)
        if r.status_code == 200 and (r.mimetype or "") == "text/html":
            yield rule.rule, rule.endpoint, r.get_data(as_text=True)


def test_every_seller_html_screen_is_registered_and_honest(app):
    """★ 거꾸로 보기 — 영어 모드에서 그려지는 모든 콘솔 화면은 등록부에 있고, 한국어 화면은 그렇다고 말한다."""
    seen, unregistered, dishonest = set(), [], []
    for admin in (False, True):
        for path, endpoint, html in _sweep(app, admin):
            if endpoint in seen:
                continue
            seen.add(endpoint)
            if endpoint not in i18n_screens.SCREENS:
                unregistered.append(f"{endpoint} ({path})")
                continue
            if i18n_screens.status(endpoint) == "en":
                continue                                   # 영어 화면은 위 가드가 잰다
            w = G.walk(html)
            if w.html_lang == "ko":
                continue                                   # 통째로 한국어 문서(자체 껍데기) — 거짓말이 아니다
            notice = i18n_screens.NOTICES.get(i18n_screens.kind(endpoint), i18n_screens.NOTICES[""])
            if w.main_lang != "ko" or 'data-role="i18n-notice"' not in html or notice not in html:
                dishonest.append(f"{endpoint} ({path}) html={w.html_lang} main={w.main_lang!r}")
            if 'data-role="i18n-dict"' in html:
                dishonest.append(f"{endpoint} ({path}) 한국어 화면인데 영어 사전을 실었다")
    assert len(seen) >= 50, f"화면을 {len(seen)}개밖에 못 그렸다 — 훑기가 헛돌았다"
    assert not unregistered, "등록부(i18n_screens.SCREENS)에 없는 콘솔 화면:\n  " + "\n  ".join(unregistered)
    assert not dishonest, "영어 모드인데 「아직 한국어」라고 말하지 않는 화면:\n  " + "\n  ".join(dishonest)


def test_korean_mode_has_no_english_mode_marks(app):
    """한국어 모드에는 영어 모드의 흔적(알림·KO 표·사전·main lang·신고 줄)이 하나도 없다."""
    for lang in ("ko", ""):
        html = _client(app, lang).get("/seller/dashboard").get_data(as_text=True)
        for mark in ('data-role="i18n-notice"', "kgp-nav-ko", 'data-role="i18n-dict"', 'data-role="i18n-report"',
                     "window.kt = "):
            assert mark not in html, f"한국어 모드({lang or '쿠키 없음'})에 {mark} 가 나왔다"
        w = G.walk(html)
        assert w.html_lang == "ko" and not w.main_lang


def test_english_shell_on_korean_screen(app):
    """영어 모드의 한국어 화면 — 껍데기는 영어, 본문은 한국어라고 표시, 한국어로 남은 메뉴 줄에는 KO 표."""
    html = _client(app, "en").get("/seller/dashboard").get_data(as_text=True)
    w = G.walk(html)
    assert w.html_lang == "en" and w.main_lang == "ko"
    assert i18n_screens.NOTICES[""] in html
    assert html.count('class="kgp-nav-ko"') >= 5
    assert re.search(r'<a href="/contact\?lang=en"[^>]*data-role="i18n-report"[^>]*>Report a translation issue</a>', html)
    assert "window.kt = " in html and 'data-role="i18n-dict"' not in html
    # 껍데기(본문 <main> 밖)에는 한글이 안 남는다 — 한국어 표시(lang="ko")가 붙은 자리와 사업자 표기(상호·대표자 이름)는 뺀다
    shell = re.sub(r"<main\b.*?</main>", "", html, flags=re.S)
    left = [f for f in G.hangul_in_html(shell) if f[0] != "<title>"]
    assert not left, f"영어 껍데기에 한글이 남았다: {left[:8]}"


def test_notice_wording_by_kind(app):
    c = _client(app, "en", admin=True)
    by_kind = {}
    for ep, e in i18n_screens.SCREENS.items():
        by_kind.setdefault(e.get("kind", ""), ep)
    for kind, ep in by_kind.items():
        rules = [r for r in app.url_map.iter_rules(ep) if not r.arguments]
        r = c.get(rules[0].rule)
        if r.status_code != 200:
            continue
        assert i18n_screens.NOTICES[kind] in r.get_data(as_text=True), f"{ep}: {kind or '기본'} 알림 문장이 다르다"
    assert set(by_kind) == set(i18n_screens.NOTICES)


def test_dictionary_route_serves_merged_catalog(app):
    r = _client(app, "en").get("/seller/i18n/en.js?v=x")
    assert r.status_code == 200 and "javascript" in r.mimetype
    body = r.get_data(as_text=True)
    assert body.startswith("window.KGP_I18N=") and body.rstrip().endswith(";")
    data = json.loads(body[len("window.KGP_I18N="):].rstrip().rstrip(";"))
    assert data == i18n.js_dictionary() and data.get("다시 시도")


def test_shell_script_korean_is_all_behind_kt():
    """seller.js — 사람에게 보이는 한글 문장은 전부 kt(…) 안이고 사전에 있다. 밖에 남은 건 세어 둔 데이터뿐."""
    rep = G.js_hangul_report((SRC / SELLER_JS).read_text(encoding="utf-8"), i18n.js_dictionary())
    assert not rep["missing"], f"kt 문장이 사전에 없다: {rep['missing']}"
    assert len(rep["ok"]) >= 15
    assert len(rep["bare"]) == JS_BARE_ALLOWED[SELLER_JS], f"kt 밖 한글 글자가 달라졌다: {rep['bare']}"


# ── 자(연장) 자체가 맞는가 ────────────────────────────────────────────────────
def test_html_walker_rules():
    html = ('<html lang="en"><body><main><p>가</p><p lang="ko">나<b>다</b></p><script>var a="라";</script>'
            '<style>.x{content:"마"}</style><!-- 바 --><input placeholder="사"><input type="hidden" value="아">'
            '<img alt="자"><span lang="ko" data-i18n-shell="1">차</span><p>' + SENTINEL + "</p></main></body></html>")
    w = G.walk(html, [SENTINEL])
    assert sorted(t for _w, t in w.found) == ["가", "사", "자"]
    assert w.islands == 1 and w.html_lang == "en" and w.main_lang == ""
    assert w.inline_scripts == ['var a="라";']


def test_js_scanner_rules():
    src = ("// 주석 '가'\n/* '나' */ var a = kt('다'), b = ktn( \"라 {n}\", 2), c = '마'; d = /바[/]사/.test(x);\n"
           "var e = 4 / 2 / 1; var f = `아 ${x}`; g = kt(h + '자');")
    lits = {(l["text"], l["kind"], l["kt"]) for l in G.js_literals(src) if G.HANGUL.search(l["text"])}
    assert lits == {("다", "string", True), ("라 {n}", "string", True), ("마", "string", False),
                    ("바[/]사", "regex", False), ("아 ${x}", "string", False), ("자", "string", False)}
    rep = G.js_hangul_report(src, {"다": "D"})
    assert rep["ok"] == ["다"] and rep["missing"] == ["라 {n}"] and len(rep["bare"]) == 4


def test_api_field_rule():
    payload = {"ok": False, "message": "저장 실패", "items": [{"title": "한글 상품명", "reason": "품절"}], "error": "bad"}
    assert G.hangul_in_api(payload) == [("message", "저장 실패"), ("items[0].reason", "품절")]


# ── 시험 화면 — 등록된 화면이 0개여도 기계 전체를 돌려 본다 ────────────────────
FX_ENDPOINT = "seller_console.about_page"
FX_PATH = "/seller/about"
_FX_BODY = """
<h1 data-role="fx-h">{h}</h1>
<p data-role="fx-greet">{greet}</p>
<p data-role="fx-count">{count}</p>
<p data-role="fx-money">{money}</p>
<p data-role="fx-user">{{{{ item_title }}}}</p>
<span lang="ko" data-role="fx-island">원문 그대로 두는 줄</span>
<input placeholder="{ph}">
{extra}
<script>window.fxMsg = kt('저장했어요');</script>
"""
_FX_HEAD = '{% extends "_base.html" %}{% block title %}' + "{title}" + "{% endblock %}{% block content %}"
_FX_TAIL = "{% endblock %}"


def _fx_template(helpers: bool, extra: str = "") -> str:
    if helpers:
        parts = dict(title="{{ tx('시험 화면') }}", h="{{ tx('시험 화면') }}",
                     greet="{{ tx('<b>{name}</b> 님, 안녕하세요', name=who) }}",
                     count="{{ txn('상품 {n}개', n_items) }}", money="{{ won(12000) }}", ph="{{ tx('상품 찾기') }}")
    else:                                                  # 도우미 없이 손으로 적은 같은 화면(한국어 원본)
        parts = dict(title="시험 화면", h="시험 화면", greet="<b>{{ who }}</b> 님, 안녕하세요",
                     count="상품 {{ n_items }}개", money="12,000원", ph="상품 찾기")
    return _FX_HEAD.replace("{title}", parts["title"]) + _FX_BODY.format(extra=extra, **parts) + _FX_TAIL


_FX_CATALOG = {
    "시험 화면": "Test screen",
    "<b>{name}</b> 님, 안녕하세요": "Hello, <b>{name}</b>",
    "상품 {n}개": {"one": "{n} product", "other": "{n} products"},
    "상품 찾기": "Find a product",
    "저장했어요": "Saved",
}


@pytest.fixture
def fixture_screen(app, monkeypatch, tmp_path):
    """있는 주소(/seller/about) 하나의 뷰를 시험 화면으로 바꿔 끼운다. 돌려주는 함수로 등록 상태·템플릿을 고른다."""
    from flask import render_template_string

    locale = tmp_path / "en"
    shutil.copytree(SRC / "seller_console" / "locale" / "en", locale)
    (locale / "_fx.json").write_text(json.dumps(_FX_CATALOG, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(i18n, "_LOCALE_DIR", str(locale))
    monkeypatch.setattr(i18n, "_catalog_cache", {})
    state = {"tpl": _fx_template(True), "n": 3}
    monkeypatch.setitem(app.view_functions, FX_ENDPOINT, lambda: render_template_string(
        state["tpl"], who="<i>Kim</i>", n_items=state["n"], item_title=SENTINEL))

    def use(registered: bool, helpers: bool = True, extra: str = "", n: int = 3):
        entry = dict(i18n_screens.SCREENS[FX_ENDPOINT])
        entry.update(status="en" if registered else "ko", catalogs=["_fx"] if registered else [], islands=1)
        monkeypatch.setitem(i18n_screens.SCREENS, FX_ENDPOINT, entry)
        state.update(tpl=_fx_template(helpers, extra), n=n)
        return entry
    return use


def _role(html, role):
    return re.search(r'data-role="%s"[^>]*>(.*?)</(?:p|h1|span)>' % role, html, re.S).group(1)


def test_fixture_registered_screen_is_english_and_passes_guard(app, fixture_screen):
    entry = fixture_screen(True)
    html = _client(app, "en").get(FX_PATH).get_data(as_text=True)
    assert _role(html, "fx-h") == "Test screen"
    assert _role(html, "fx-greet") == "Hello, <b>&lt;i&gt;Kim&lt;/i&gt;</b>"      # 끼워 넣는 값만 이스케이프
    assert _role(html, "fx-count") == "3 products" and _role(html, "fx-money") == "₩12,000"
    assert 'placeholder="Find a product"' in html
    assert re.search(r'<script src="/seller/i18n/en\.js\?v=[^"]+" data-role="i18n-dict">', html)
    problems = check_english_screen(html, entry, [SENTINEL])
    assert not problems, "\n".join(problems)


def test_fixture_plural_one(app, fixture_screen):
    fixture_screen(True, n=1)
    assert _role(_client(app, "en").get(FX_PATH).get_data(as_text=True), "fx-count") == "1 product"


def test_fixture_unregistered_screen_stays_korean_in_english_mode(app, fixture_screen):
    """등록 안 한 화면은 영어 모드여도 본문이 한 글자도 안 바뀐다 — 반쪽 영어 화면은 없다."""
    fixture_screen(False)
    en = _client(app, "en").get(FX_PATH).get_data(as_text=True)
    ko = _client(app, "ko").get(FX_PATH).get_data(as_text=True)
    for role in ("fx-h", "fx-greet", "fx-count", "fx-money", "fx-user", "fx-island"):
        assert _role(en, role) == _role(ko, role), role
    assert _role(en, "fx-h") == "시험 화면" and _role(en, "fx-money") == "12,000원"
    w = G.walk(en)
    assert w.main_lang == "ko" and i18n_screens.NOTICES[""] in en and 'data-role="i18n-dict"' not in en


@pytest.mark.parametrize("registered", [True, False])
def test_fixture_korean_mode_is_byte_identical_to_hand_written(app, fixture_screen, registered):
    """★ 한국어 모드 — 도우미로 적은 화면과 손으로 적은 화면의 응답이 바이트까지 같다(등록 여부와 무관)."""
    fixture_screen(registered, helpers=True)
    with_helpers = _client(app, "ko").get(FX_PATH).get_data()
    fixture_screen(registered, helpers=False)
    by_hand = _client(app, "ko").get(FX_PATH).get_data()
    assert with_helpers == by_hand
    assert "시험 화면".encode() in by_hand and b"&lt;i&gt;Kim&lt;/i&gt;" in by_hand


@pytest.mark.parametrize("extra,expect", [
    ("<p>{{ tx('사전에 없는 문장') }}</p>", "한글이 남았다 <p>: 사전에 없는 문장"),
    ("<button title=\"손으로 적은 한글\">x</button>", "한글이 남았다 <button title>"),
    ("<i lang=\"ko\">섬 하나 더</i>", 'lang="ko" 섬이 2개'),
    ("<script>alert('kt 밖 문장');</script>", "인라인 스크립트에 kt 밖 한글"),
    ("<script>alert(kt('사전에 없는 kt'));</script>", "인라인 스크립트의 kt 문장이 사전에 없다"),
])
def test_guard_has_teeth(app, fixture_screen, extra, expect):
    """가드가 실제로 문다 — 한글 한 줄만 새어도 그 화면은 떨어진다."""
    entry = fixture_screen(True, extra=extra)
    problems = check_english_screen(_client(app, "en").get(FX_PATH).get_data(as_text=True), entry, [SENTINEL])
    assert any(expect in p for p in problems), problems


def test_guard_fails_a_real_korean_screen_if_registered_early(app, monkeypatch):
    """아직 안 옮긴 진짜 화면을 등록만 먼저 하면 가드가 막는다(등록 = 약속이 아니라 검사 대상)."""
    ep = "seller_console.dashboard"
    assert i18n_screens.status(ep) == "ko"
    entry = dict(i18n_screens.SCREENS[ep], status="en")
    monkeypatch.setitem(i18n_screens.SCREENS, ep, entry)
    html = _client(app, "en").get("/seller/dashboard").get_data(as_text=True)
    assert len(check_english_screen(html, entry)) >= 5


def test_request_time_strings_follow_the_screen(app, fixture_screen):
    """파이썬에서 만드는 문장(tr·trn)도 같은 조건 — 등록된 화면의 영어 모드에서만 영어."""
    fixture_screen(True)
    with app.test_request_context(FX_PATH, headers={"Cookie": "kgp_lang=en"}):
        assert i18n.tr("시험 화면") == "Test screen"
        assert i18n.trn("상품 {n}개", 1) == "1 product" and i18n.trn("상품 {n}개", 5) == "5 products"
        assert i18n.tr("사전에 없는 문장") == "사전에 없는 문장" and i18n.won(1500) == "₩1,500"
    with app.test_request_context(FX_PATH, headers={"Cookie": "kgp_lang=ko"}):
        assert i18n.tr("시험 화면") == "시험 화면" and i18n.trn("상품 {n}개", 1) == "상품 1개" and i18n.won(1500) == "1,500원"
    fixture_screen(False)
    with app.test_request_context(FX_PATH, headers={"Cookie": "kgp_lang=en"}):
        assert i18n.tr("시험 화면") == "시험 화면" and i18n.won(1500) == "1,500원"
        assert str(i18n.sx("로그아웃")) == "Log out"            # 껍데기 문장은 화면 등록과 무관하게 영어
    assert i18n.tr("시험 화면") == "시험 화면" and i18n.won(None) == "" and i18n.won("모름") == "모름"   # 요청 밖


def test_helpers_reach_templates_outside_the_console(app):
    """도우미는 앱의 Jinja 환경 전역이다 — 로그인·오류 템플릿에서도 불리고, 콘솔 밖에서는 한국어 그대로."""
    for name in ("tx", "txn", "sx", "won", "EN", "screen_en", "i18n_notice"):
        assert name in app.jinja_env.globals, name
    assert "_" not in app.jinja_env.globals and "L" not in app.jinja_env.globals
    from flask import render_template_string
    with app.test_request_context("/auth/login", headers={"Cookie": "kgp_lang=en"}):
        out = render_template_string("{{ tx('로그아웃') }}|{{ sx('로그아웃') }}|{{ won(1000) }}|{% if EN %}E{% endif %}{% if screen_en %}S{% endif %}")
    assert out == "로그아웃|로그아웃|1,000원|"
