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
from tests import _i18n_seeds as seeds
from tests._i18n_seeds import SENTINEL

SRC = Path(__file__).resolve().parents[1] / "src"
SELLER_JS = "seller_console/static/seller.js"

#: kt 밖에 남겨도 되는 JS 한글 글자 — 번역하면 안 되는 **데이터**(숫자 단위 억·만, 서버 문장을 알아보는 정규식 넷).
#: 개수가 아니라 **글자 그대로** 적는다: 하나를 지우고 새 한국어 문장을 넣어도 걸린다. 여기 없는 파일은 0개.
JS_BARE_ALLOWED = {
    SELLER_JS: (
        "억", "만",
        "failed to fetch|networkerror|load failed|네트워크|연결이 불안정",
        "\\b401\\b|\\b403\\b|unauthor|forbidden|로그인이 필요|token.*(missing|없|필요)",
        "가격[^.]{0,12}(못|실패|없|오류|확인\\s*필요|안\\s*읽|0\\s*입니다|0원)|price[^.]{0,12}(fail|error|missing|invalid|is\\s*0)",
        "이미지[^.]{0,14}(못|실패|없|오류|깨졌|안\\s*올라)|image[^.]{0,14}(fail|error|invalid)",
    ),
    # 패스키 스크립트(로그인 화면) — 「서버가 준 문장에 한글이 있나」를 보는 정규식 한 줄. 사람 화면에 나오는 글자가 아니다.
    "seller_console/static/passkey.js": ("[가-힣]",),
    # 주문 관리 스크립트 — 붙여 넣은 표의 머리글(「주문번호」 등 한국어 엑셀 머리글을 알아보는 상수·정규식). 사람 화면에 나오는 글자가 아니다.
    "seller_console/static/orders.js": (
        "주문번호",
        "해외|현지|international|overseas|origin|중국|미국|일본",
        "^(주문번호|마켓주문번호|쇼핑몰주문번호|원주문번호|orderid|orderno|ordernumber)$",
        "^(택배사|배송사|택배사명|택배사코드|국내택배사|courier|carrier|couriercode|deliverycompany)$",
        "^(운송장번호|송장번호|국내운송장|국내운송장번호|국내송장|국내송장번호|운송장|송장|trackingno|trackingnumber|invoiceno|waybill)$",
        "운송장|송장|tracking|waybill",
    ),
}
#: 껍데기 인라인 스크립트에 남겨도 되는 한글 글자(개발자 콘솔 로그 — 사람 화면에 안 나온다).
INLINE_BARE_ALLOWED = {"[SW] 등록 성공", "[SW] 등록 실패"}
#: 껍데기 몫의 `lang="ko"` 섬(`data-i18n-shell`) — 언어 고르기의 「한국어」 둘 + 「이번 업데이트」 제목 하나.
SHELL_ISLAND_BUDGET = 3
#: 껍데기 표식을 쓸 수 있는 템플릿 — 화면 템플릿이 이 표식으로 섬 예산을 피해 가지 못하게 한다.
SHELL_MARK_TEMPLATES = {"seller_console/templates/_base.html"}
#: 훑지 않는 스크립트 주소 — 남이 만든 라이브러리와 사전 자신.
_SKIP_SRC = ("/static/vendor/", "/seller/i18n/")


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    from src.order_webhook import app as flask_app
    flask_app.config["TESTING"] = True
    return flask_app


def _client(app, lang="en", admin=False, session=None):
    c = app.test_client()
    if lang:
        c.set_cookie("kgp_lang", lang)
    if admin or session:
        with c.session_transaction() as s:
            if admin:
                s.update(user_id="u1", user_email="demo@goga.kr", user_name="demo", user_role="admin")
            s.update(session or {})
    return c


def _seller_get_rules(app):
    return sorted((r for r in app.url_map.iter_rules()
                   if r.rule.startswith("/seller") and "GET" in r.methods and not r.arguments),
                  key=lambda r: r.rule)


def _script_file(src: str):
    """`<script src>` 주소 → 저장소의 파일. 남의 것·사전은 None, 우리 것인데 못 찾으면 "?"."""
    path = src.split("?", 1)[0].split("#", 1)[0]
    if re.match(r"^(?:[a-z][a-z0-9+.-]*:)?//", path) or path.startswith(_SKIP_SRC):
        return None
    for prefix, folder in (("/seller/static/", "seller_console/static"), ("/static/", "static")):
        if path.startswith(prefix):
            f = SRC / folder / path[len(prefix):]
            return f.relative_to(SRC).as_posix() if f.is_file() else "?"
    return "?"


def _bare_extra(found: list[str], allowed) -> list[str]:
    """허용 목록에 없는 kt 밖 한글 글자(같은 글자가 여러 번이면 허용한 횟수까지만)."""
    left = list(allowed)
    extra = []
    for lit in found:
        if lit in left:
            left.remove(lit)
        else:
            extra.append(lit)
    return extra


# ── 화면 하나를 재는 자 ───────────────────────────────────────────────────────
def check_english_screen(html: str, entry: dict, sentinels=()) -> list[str]:
    """영어로 등록한 화면이 지켜야 할 것 — 어긴 것을 문장으로 돌려준다(빈 목록 = 통과)."""
    problems = []
    w = G.walk(html, sentinels, entry.get("data_ok") or ())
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
    if w.shell_islands > SHELL_ISLAND_BUDGET:
        problems.append(f"껍데기 표식(data-i18n-shell)이 붙은 섬이 {w.shell_islands}개 — 껍데기 몫은 {SHELL_ISLAND_BUDGET}개")
    for s in sentinels:
        if s not in html:
            problems.append(f"사용자 데이터가 사라졌다: {s}")
    for text in w.styles:
        for lit in G.hangul_in_css(text):
            problems.append(f"스타일의 글자(content)에 한글: {lit}")
    dictionary = i18n.js_dictionary()

    def judge(src_text, where, allowed):
        rep = G.js_hangul_report(src_text, dictionary)
        for lit in rep["missing"]:
            problems.append(f"{where}: kt 문장이 사전에 없다: {lit}")
        for lit in _bare_extra([b for b in rep["bare"] if G.HANGUL.search(G._strip(b, sentinels))], allowed):
            problems.append(f"{where}: kt 밖 한글: {lit[:60]}")

    for script in w.inline_scripts:
        judge(script, "인라인 스크립트", INLINE_BARE_ALLOWED)
    for where, code in w.handlers:
        judge(code, f"이벤트 손잡이 {where}", ())
    for script in w.data_scripts:
        for lit in G.hangul_in_json(script["text"], sentinels):
            problems.append(f"데이터 스크립트(type={script['type']})에 한글: {lit}")
    files = [SELLER_JS, *(entry.get("scripts") or ())]
    for src in w.script_srcs:                               # 화면이 **실제로 싣는** 스크립트 — 등록부에 안 적어도 잰다
        rel = _script_file(src)
        if rel == "?":
            problems.append(f"싣는 스크립트를 저장소에서 못 찾았다(잴 수 없다): {src}")
        elif rel and rel not in files:
            files.append(rel)
    for rel in files:
        judge((SRC / rel).read_text(encoding="utf-8"), rel, JS_BARE_ALLOWED.get(rel, ()))
    return problems


def _path_of(app, endpoint, entry):
    if entry.get("path"):
        return entry["path"]
    rules = [r for r in app.url_map.iter_rules(endpoint) if not r.arguments]
    assert rules, f"{endpoint}: 인자 없는 주소가 없다 — 등록부에 path를 적어야 잴 수 있다"
    return rules[0].rule


def _seed_plan(app, monkeypatch, endpoint) -> dict:
    """등록한 영어 화면의 씨앗을 심고 그 표를 돌려준다. 씨앗이 없으면 — 등록부가 `no_data`라고 한 화면만 통과."""
    entry = i18n_screens.entry(endpoint)
    seed = seeds.SEEDS.get(endpoint)
    if seed is None:
        assert entry.get("no_data"), (
            f"{endpoint}: 씨앗이 없다 — 빈 계정으로 그리면 표·배지·상태 글자가 안 나와 한글을 못 본다. "
            "tests/_i18n_seeds.py 에 씨앗을 적거나, 데이터로 그려지는 자리가 정말 없으면 등록부에 no_data=True.")
        return {"sentinels": []}
    plan = dict(seed(app, monkeypatch) or {})
    plan.setdefault("sentinels", [])
    # 데이터로 그려지는 자리가 없는 화면(no_data — 로그인)은 씨앗이 JSON 호출만 정한다. 그 밖의 화면은 센티널이 꼭 있어야 한다.
    assert plan["sentinels"] or entry.get("no_data"), f"{endpoint}: 씨앗이 심은 사용자 데이터(sentinels)를 돌려줘야 한다"
    return plan


def measure_registered_screen(app, monkeypatch, endpoint) -> list[str]:
    """등록한 영어 화면 하나를 — 씨앗을 심고, 영어 모드로 그리고, 센티널과 함께 — 잰다."""
    entry = i18n_screens.entry(endpoint)
    plan = _seed_plan(app, monkeypatch, endpoint)
    c = _client(app, "en", admin=bool(plan.get("admin")), session=plan.get("session"))
    r = c.get(plan.get("path") or _path_of(app, endpoint, entry))
    assert r.status_code == 200, f"{endpoint}: {r.status_code}"
    return check_english_screen(r.get_data(as_text=True), entry, plan["sentinels"])


def measure_registered_apis(app, monkeypatch, endpoint) -> list[str]:
    """그 화면이 부르는 JSON 주소의 사람용 칸 — 씨앗이 오류 호출을 정해 두었으면 그것을, 아니면 등록부의 apis를 GET으로."""
    entry = i18n_screens.entry(endpoint)
    plan = _seed_plan(app, monkeypatch, endpoint)
    c = _client(app, "en", admin=bool(plan.get("admin")), session=plan.get("session"))
    referer = plan.get("path") or _path_of(app, endpoint, entry)
    calls = plan.get("api_calls") or [{"method": "GET", "path": api} for api in (entry.get("apis") or ())]
    problems = []
    for call in calls:
        kw = {k: v for k, v in call.items() if k not in ("method", "path")}
        kw.setdefault("headers", {"Referer": referer})
        r = c.open(call["path"], method=call.get("method", "GET"), **kw)
        payload = r.get_json(silent=True)
        if payload is None:
            problems.append(f"{call['path']}: JSON이 아니다({r.status_code})")
            continue
        for where, text in G.hangul_in_api(payload, sentinels=plan["sentinels"]):
            problems.append(f"{call['path']} {where}: {text}")
    return problems


# ── 등록된 영어 화면 전부 ─────────────────────────────────────────────────────
@pytest.mark.parametrize("endpoint", i18n_screens.english_screens())
def test_registered_english_screen_has_no_korean(app, monkeypatch, endpoint):
    problems = measure_registered_screen(app, monkeypatch, endpoint)
    assert not problems, f"{endpoint} — 영어 화면 가드 실패:\n  " + "\n  ".join(problems)


@pytest.mark.parametrize("endpoint", [ep for ep in i18n_screens.english_screens()
                                      if i18n_screens.entry(ep).get("apis") or ep in seeds.SEEDS])
def test_registered_screen_apis_speak_english(app, monkeypatch, endpoint):
    problems = measure_registered_apis(app, monkeypatch, endpoint)
    assert not problems, f"{endpoint} — 사람용 칸에 한글:\n  " + "\n  ".join(problems)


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


_EN_MARKS = ('data-role="i18n-notice"', "kgp-nav-ko", 'data-role="i18n-dict"', 'data-role="i18n-report"', "window.kt = ",
             "data-i18n-shell")


def test_every_seller_html_screen_is_registered_and_honest(app):
    """★ 거꾸로 보기 — 영어 모드에서 그려지는 모든 콘솔 화면은 등록부에 있고, 한국어 화면은 그렇다고 말한다.

    제 한국어 문서를 통째로 그리는 화면(`shell: "ko"`)은 따로 잰다 — 등록부에 그렇게 적혀 있어야 하고, 영어 흔적이 없어야 한다."""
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
            own = i18n_screens.shell(endpoint) == "ko"
            if own != (w.html_lang == "ko"):
                dishonest.append(f"{endpoint} ({path}) <html lang={w.html_lang!r}>인데 등록부 shell={i18n_screens.shell(endpoint)!r}")
                continue
            if own:                                        # 통째로 한국어 문서 — 영어 모드의 흔적이 하나도 없어야 한다
                marks = [m for m in _EN_MARKS if m in html]
                if marks:
                    dishonest.append(f"{endpoint} ({path}) 한국어 문서에 영어 모드 흔적 {marks}")
                continue
            notice = i18n_screens.NOTICES.get(i18n_screens.kind(endpoint), i18n_screens.NOTICES[""])
            if w.main_lang != "ko" or 'data-role="i18n-notice"' not in html or notice not in html:
                dishonest.append(f"{endpoint} ({path}) html={w.html_lang} main={w.main_lang!r}")
            if 'data-role="i18n-dict"' in html:
                dishonest.append(f"{endpoint} ({path}) 한국어 화면인데 영어 사전을 실었다")
    assert len(seen) >= 50, f"화면을 {len(seen)}개밖에 못 그렸다 — 훑기가 헛돌았다"
    assert not unregistered, "등록부(i18n_screens.SCREENS)에 없는 콘솔 화면:\n  " + "\n  ".join(unregistered)
    assert not dishonest, "영어 모드인데 「아직 한국어」라고 말하지 않는 화면:\n  " + "\n  ".join(dishonest)


@pytest.mark.parametrize("path", ["/seller/m?tab=orders", "/seller/bookmarklet/testpage"])
def test_own_korean_document_gets_nothing_from_the_catalogs(app, monkeypatch, path):
    """제 한국어 문서를 그리는 화면(북마클릿 시험 화면 · 폰 홈의 주문 칸)은 영어 모드에서도 사전의 글자를 한 자도 안 받는다.

    탭·버튼 이름만 영어로 바뀌면 안내 없는 반쪽 화면이 된다. 사전을 통째로 비우고 그린 것과 바이트가 같아야 한다.
    폰 홈(/seller/m)과 처음 안내(/seller/start)는 2단계에서 영어로 등록돼 여기서 빠졌다 — 폰 홈의 주문 칸만 아직 한국어다
    (등록부 `ko_query` — 주문 관리 화면은 영어가 됐고, 이 칸의 문장만 남았다). 계정 삭제(/seller/me/delete)도 영어로 등록돼 빠졌다."""
    with_catalogs = _client(app, "en").get(path)
    assert with_catalogs.status_code == 200
    monkeypatch.setattr(i18n, "lookup", lambda *a, **k: None)
    without = _client(app, "en").get(path)
    assert with_catalogs.get_data() == without.get_data()
    html = with_catalogs.get_data(as_text=True)
    w = G.walk(html)
    assert w.html_lang == "ko" and not w.main_lang and not [m for m in _EN_MARKS if m in html]
    for english in ('aria-label="Main menu"', 'aria-label="Back"', "<span>Collect</span>", "<span>More</span>"):
        assert english not in html, english


def test_shell_mark_is_only_in_shell_templates():
    """껍데기 표식(`data-i18n-shell`)은 껍데기 템플릿에만 — 화면 템플릿이 이 표식으로 섬 예산을 피해 가지 못한다."""
    users = {f.relative_to(SRC).as_posix() for f in SRC.rglob("*.html") if G.SHELL_MARK in f.read_text(encoding="utf-8")}
    assert users == SHELL_MARK_TEMPLATES, f"껍데기 표식을 쓰는 템플릿이 달라졌다: {sorted(users ^ SHELL_MARK_TEMPLATES)}"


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
    """영어 모드의 한국어 화면 — 껍데기는 영어, 본문은 한국어라고 표시, 한국어로 남은 메뉴 줄에는 KO 표.

    보기 화면 = 사업자 등록 가이드(오너 결정으로 계속 한국어인 안내). 첫 화면 · 주문 관리는 영어로 등록돼 보기에서 뺐다."""
    assert i18n_screens.status("seller_console.guide_business") == "ko" and i18n_screens.status("seller_console.orders") == "en"
    html = _client(app, "en").get("/seller/guide/business").get_data(as_text=True)
    w = G.walk(html)
    assert w.html_lang == "en" and w.main_lang == "ko"
    assert i18n_screens.NOTICES["guide"] in html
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


def test_dictionary_route_is_cacheable(app):
    """사전은 `<head>`에서 화면을 막고 받는 파일이다 — 배포 커밋(?v=)으로 부르면 1년 캐시, 쿠키로 가르지 않고, ETag로 재확인."""
    c = _client(app, "en", admin=True)
    r = c.get("/seller/i18n/en.js?v=abc1234")
    assert r.headers["Cache-Control"] == "public, max-age=31536000, immutable"
    assert r.headers.get("ETag") and "Cookie" not in (r.headers.get("Vary") or "")
    again = c.get("/seller/i18n/en.js?v=abc1234", headers={"If-None-Match": r.headers["ETag"]})
    assert again.status_code == 304 and not again.get_data()
    loose = _client(app, "").get("/seller/i18n/en.js")
    assert loose.headers["Cache-Control"] == "public, max-age=300" and loose.get_data() == r.get_data()


def test_public_dictionary_leaves_out_owner_tool_names(app):
    """로그인 없이 받는 사전에는 오너·운영자 도구 이름을 싣지 않는다 — 껍데기는 서버에서만 그 이름을 영어로 그린다."""
    owner = i18n.catalog(i18n.OWNER_SHELL_CATALOG)
    assert {"정체성 감사", "이미지 번역 채점", "이미지 저장소 진단", "비상 진입 (운영자)", "관리자"} <= set(owner)
    body = _client(app, "").get("/seller/i18n/en.js").get_data(as_text=True)
    for ko, val in owner.items():
        en = val["en"] if isinstance(val, dict) else val
        assert ko not in body and en not in body, f"공개 사전에 오너 도구 이름이 실렸다: {ko} / {en}"
    assert not set(owner) & set(i18n.js_dictionary())
    html = _client(app, "en", admin=True).get("/seller/dashboard").get_data(as_text=True)
    assert "Identity audit" in html and "정체성 감사" not in html


def test_language_change_forces_a_full_load(app):
    """한국어로 열어 둔 화면에서 쿠키만 영어로 바뀌면 — 본문 갈아 끼우기 요청에 화면을 주지 않는다(브라우저가 통째로 다시 연다).

    `_base.html`의 전환 코드는 「HTML이 아닌 응답」을 받으면 `location.assign`으로 물러선다. 한국어 모드는 그대로 화면을 준다."""
    nav = {"X-KGP-Nav": "1"}
    r = _client(app, "en").get("/seller/orders", headers=nav)
    assert r.status_code == 204 and "html" not in (r.mimetype or "") and not r.get_data()
    assert r.headers.get("Cache-Control") == "no-store"
    assert _client(app, "ko").get("/seller/orders?lang=en", headers=nav).status_code == 204
    for lang in ("ko", ""):
        ok = _client(app, lang).get("/seller/orders", headers=nav)
        assert ok.status_code == 200 and ok.mimetype == "text/html"
    assert _client(app, "en").get("/seller/orders").status_code == 200          # 통째로 여는 요청은 그대로


def test_shell_script_korean_is_all_behind_kt():
    """seller.js — 사람에게 보이는 한글 문장은 전부 kt(…) 안이고 사전에 있다. 밖에 남은 건 세어 둔 데이터뿐."""
    rep = G.js_hangul_report((SRC / SELLER_JS).read_text(encoding="utf-8"), i18n.js_dictionary())
    assert not rep["missing"], f"kt 문장이 사전에 없다: {rep['missing']}"
    assert len(rep["ok"]) >= 15
    assert sorted(rep["bare"]) == sorted(JS_BARE_ALLOWED[SELLER_JS]), f"kt 밖 한글 글자가 달라졌다: {rep['bare']}"


def test_bare_allowlist_is_by_text_not_by_count():
    """허용 목록은 글자 그대로다 — 허용된 글자 하나를 지우고 새 한국어 문장을 넣으면(개수는 같아도) 걸린다."""
    allowed = JS_BARE_ALLOWED[SELLER_JS]
    assert _bare_extra(list(allowed), allowed) == []
    swapped = [x for x in allowed if x != "억"] + ["새 한국어 문장"]
    assert len(swapped) == len(allowed) and _bare_extra(swapped, allowed) == ["새 한국어 문장"]
    assert _bare_extra(["만", "만"], allowed) == ["만"]


# ── 자(연장) 자체가 맞는가 ────────────────────────────────────────────────────
def test_html_walker_rules():
    html = ('<html lang="en"><body><main><p>가</p><p lang="ko">나<b>다</b></p><script>var a="라";</script>'
            '<style>.x{content:"마"}</style><!-- 바 --><input placeholder="사"><input type="hidden" name="h" value="아">'
            '<img alt="자"><span lang="ko" data-i18n-shell="1">차</span><p>' + SENTINEL + '</p>'
            '<button onclick="go(\'카\')" data-confirm="타">x</button><template><b>파</b></template>'
            '<script type="application/json">{"k": "하"}</script><script src="/seller/static/orders.js?v=1"></script>'
            '</main><div lang="ko">밖</div></body></html>')
    w = G.walk(html, [SENTINEL])
    assert sorted(t for _w, t in w.found) == ["가", "사", "아", "자", "타", "파"]
    assert w.islands == 2 and w.shell_islands == 1 and w.html_lang == "en" and w.main_lang == ""
    assert w.inline_scripts == ['var a="라";'] and w.handlers == [("<button onclick>", "go('카')")]
    assert [d["text"] for d in w.data_scripts] == ['{"k": "하"}'] and w.script_srcs == ["/seller/static/orders.js?v=1"]
    assert w.styles == ['.x{content:"마"}'] and G.hangul_in_css(w.styles[0]) == ["마"]
    assert G.hangul_in_css('/* "가" */ .a::before{content:"\\ac00"} .b{font-family:"Noto Sans KR"}') == ["가"]
    ok = G.walk(html, [SENTINEL], data_ok=("data-confirm", "hidden:h"))
    assert sorted(t for _w, t in ok.found) == ["가", "사", "자", "파"]


def test_data_mark_is_not_an_island_and_cannot_hide_our_own_sentences():
    """사용자 데이터 자리(`lang="ko" data-i18n-data`)는 섬 예산을 쓰지 않는다 — 그 대신 안의 글자는 그대로 잰다."""
    html = ('<main><span lang="ko" data-i18n-data>' + SENTINEL + ' 1</span><a lang="ko" data-i18n-data href="/x">' + SENTINEL + ' 2</a>'
            '<span lang="ko" data-i18n-data>우리 문장</span><span lang="ko">원문</span></main>')
    w = G.walk(html, [SENTINEL])
    assert w.data_marks == 3 and w.islands == 1 and [t for _w, t in w.found] == ["우리 문장"]


def test_ab_render_skips_only_the_english_dictionary(app):
    """한국어 견주기에서 빼는 주소는 브라우저 영어 사전 하나다 — 그리고 한국어 화면은 그 파일을 부르지 않는다(뺄 근거)."""
    from scripts import i18n_ab_render
    assert i18n_ab_render._EN_ONLY == frozenset({"/seller/i18n/en.js"})
    for path in ("/seller/dashboard", "/seller/markets", "/seller/m", "/seller/start", "/auth/login", "/no-such-page-ab"):
        c = app.test_client()
        c.set_cookie("kgp_lang", "ko")
        assert "/seller/i18n/en.js" not in c.get(path).get_data(as_text=True), path


def test_unclosed_island_does_not_swallow_siblings():
    """닫는 태그 없는 `<li lang="ko">`·`<td lang="ko">`가 뒤 형제까지 섬으로 삼키지 않는다."""
    html = ('<main><ul><li lang="ko">원문<li>번역 안 된 줄</ul>'
            '<table><tr><td lang="ko">원문<td>번역 안 된 칸<tr><td>다음 줄도</table><p lang="ko">원문<p>다음 문단</main>')
    w = G.walk(html)
    assert [t for _w, t in w.found] == ["번역 안 된 줄", "번역 안 된 칸", "다음 줄도", "다음 문단"] and w.islands == 3


def test_escaped_and_data_script_korean_is_seen():
    """서버가 `|tojson`으로 넣은 한글(`\\uXXXX`)과 데이터 스크립트의 한글도 잡는다."""
    rep = G.js_hangul_report('var L = {"shipped": "\\ubc30\\uc1a1\\uc911"}; el.textContent = kt("\\uc800\\uc7a5");', {"저장": "Save"})
    assert rep == {"ok": ["저장"], "missing": [], "bare": ["배송중"]}
    assert G.hangul_in_json('{"shipped": "\\ubc30\\uc1a1\\uc911", "n": 1, "rows": [{"품절": "x"}]}') == ["배송중", "품절"]
    assert G.hangul_in_json('{"t": "%s"}' % SENTINEL, [SENTINEL]) == [] and G.hangul_in_json("not json \\ubc30") == ["not json 배"]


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
    wide = {"msg": "가", "errors": ["나", {"detail": "다"}], "error": ["라"], "detail": "마", "data": {"label": "바", "name": "이름"},
            "hint": SENTINEL}
    assert G.hangul_in_api(wide, sentinels=[SENTINEL]) == [
        ("msg", "가"), ("errors[0]", "나"), ("errors[1].detail", "다"), ("error[0]", "라"), ("detail", "마"), ("data.label", "바")]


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
    ("<script>alert('kt 밖 문장');</script>", "인라인 스크립트: kt 밖 한글"),
    ("<script>alert(kt('사전에 없는 kt'));</script>", "인라인 스크립트: kt 문장이 사전에 없다"),
    # 화면이 실제로 싣는 스크립트 — 등록부 scripts에 안 적어도 잰다
    ('<script src="/seller/static/bulk-resume.js?v=1"></script>', "seller_console/static/bulk-resume.js: kt 밖 한글"),
    ('<script src="/seller/static/no-such-file.js"></script>', "싣는 스크립트를 저장소에서 못 찾았다"),
    # 파이썬에서 스크립트로 넘어온 한글 — tojson의 \\uXXXX, 데이터 스크립트
    ("<script>var LABELS = {{ {'shipped': '배송중'}|tojson }}; el.textContent = LABELS[s];</script>", "인라인 스크립트: kt 밖 한글: 배송중"),
    ('<script type="application/json">{"shipped": "배송중"}</script>', "데이터 스크립트(type=application/json)에 한글: 배송중"),
    # 그 밖의 새는 길
    ("<button onclick=\"if(!confirm('정말 삭제할까요?'))return false\">x</button>", "이벤트 손잡이 <button onclick>: kt 밖 한글"),
    ('<button data-confirm="정말 삭제할까요?">x</button>', "한글이 남았다 <button data-confirm>"),
    ("<template><tr><td>품절</td><td><button>삭제</button></td></tr></template>", "한글이 남았다 <td>: 품절"),
    ('<input type="hidden" name="toast" value="저장했어요">', "한글이 남았다 <input type=hidden name=toast> value"),
    ("<ul><li lang=\"ko\">원문<li>번역 안 된 줄</ul>", "한글이 남았다 <li>: 번역 안 된 줄"),
    ('<style>.fx::after{content:"품절"}</style>', "스타일의 글자(content)에 한글: 품절"),
    ('<span lang="ko" data-i18n-shell="1">a</span><span lang="ko" data-i18n-shell="1">b</span>'
     '<span lang="ko" data-i18n-shell="1">c</span>', "껍데기 표식(data-i18n-shell)이 붙은 섬"),
])
def test_guard_has_teeth(app, fixture_screen, extra, expect):
    """가드가 실제로 문다 — 한글 한 줄만 새어도 그 화면은 떨어진다."""
    entry = fixture_screen(True, extra=extra)
    problems = check_english_screen(_client(app, "en").get(FX_PATH).get_data(as_text=True), entry, [SENTINEL])
    assert any(expect in p for p in problems), problems


def test_island_outside_main_counts(app, fixture_screen):
    """`<main>` 밖(모달 등)에 둔 `lang="ko"` 블록도 섬으로 센다 — 본문 밖이라고 예산을 피하지 못한다."""
    entry = fixture_screen(True, extra="{% endblock %}{% block extra_js %}<div lang=\"ko\"><p>번역 안 한 모달</p></div>")
    html = _client(app, "en").get(FX_PATH).get_data(as_text=True)
    assert html.index("번역 안 한 모달") > html.index("</main>")
    assert any('lang="ko" 섬이 2개' in p for p in check_english_screen(html, entry, [SENTINEL]))


def test_registered_screen_is_measured_with_its_seed(app, monkeypatch, fixture_screen):
    """등록한 화면은 씨앗(데이터가 든 상태 + 센티널)으로 잰다 — 씨앗이 없으면 재기 전에 떨어진다."""
    fixture_screen(True)
    with pytest.raises(AssertionError, match="씨앗이 없다"):
        measure_registered_screen(app, monkeypatch, FX_ENDPOINT)
    monkeypatch.setitem(seeds.SEEDS, FX_ENDPOINT, lambda _app, _mp: {"sentinels": []})
    with pytest.raises(AssertionError, match="sentinels"):
        measure_registered_screen(app, monkeypatch, FX_ENDPOINT)
    seeded = []
    monkeypatch.setitem(seeds.SEEDS, FX_ENDPOINT, lambda _app, _mp: seeded.append(1) or {"sentinels": [SENTINEL], "path": FX_PATH})
    assert measure_registered_screen(app, monkeypatch, FX_ENDPOINT) == [] and seeded
    # 센티널이 화면에서 사라지면(번역·삭제) 떨어진다
    monkeypatch.setitem(seeds.SEEDS, FX_ENDPOINT, lambda _app, _mp: {"sentinels": [SENTINEL, "심었는데 안 나온 글자"]})
    assert "사용자 데이터가 사라졌다: 심었는데 안 나온 글자" in measure_registered_screen(app, monkeypatch, FX_ENDPOINT)
    # 데이터로 그려지는 자리가 없다고 등록부에 적은 화면만 씨앗 없이 잰다
    monkeypatch.delitem(seeds.SEEDS, FX_ENDPOINT)
    monkeypatch.setitem(i18n_screens.SCREENS, FX_ENDPOINT, dict(i18n_screens.SCREENS[FX_ENDPOINT], no_data=True))
    assert any("한글이 남았다" in p for p in measure_registered_screen(app, monkeypatch, FX_ENDPOINT))   # 센티널 없이는 그 글자도 한글이다


def test_registered_apis_are_called_as_seeded(app, monkeypatch, fixture_screen):
    fixture_screen(True)
    monkeypatch.setitem(app.view_functions, "seller_console.i18n_en_js",
                        lambda: {"ok": False, "msg": "저장 실패", "items": [{"title": SENTINEL, "label": SENTINEL}]})
    monkeypatch.setitem(seeds.SEEDS, FX_ENDPOINT, lambda _app, _mp: {
        "sentinels": [SENTINEL], "api_calls": [{"method": "GET", "path": "/seller/i18n/en.js"}]})
    assert measure_registered_apis(app, monkeypatch, FX_ENDPOINT) == ["/seller/i18n/en.js msg: 저장 실패"]


def test_guard_fails_a_real_korean_screen_if_registered_early(app, monkeypatch):
    """아직 안 옮긴 진짜 화면을 등록만 먼저 하면 가드가 막는다(등록 = 약속이 아니라 검사 대상).

    보기 화면 = 사업자 등록 가이드(계속 한국어인 안내). 예전 보기였던 첫 화면 · 주문 관리는 실제로 옮겨 등록했다."""
    ep = "seller_console.guide_business"
    assert i18n_screens.status(ep) == "ko"
    entry = dict(i18n_screens.SCREENS[ep], status="en")
    monkeypatch.setitem(i18n_screens.SCREENS, ep, entry)
    html = _client(app, "en").get("/seller/guide/business").get_data(as_text=True)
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


def test_helper_edge_cases(app, fixture_screen):
    """도우미의 모서리 — 금액의 음수·쉼표 글자, 「1」 글자의 단수, 값 이름(n·ctx·ko), 문장 속 다른 중괄호."""
    from flask import render_template_string
    fixture_screen(True)
    for lang, neg, comma in (("en", "-₩1,500", "₩12,000"), ("ko", "-1,500원", "12,000원")):
        with app.test_request_context(FX_PATH, headers={"Cookie": f"kgp_lang={lang}"}):
            assert i18n.won(-1500.4) == neg and i18n.won("12,000") == comma and i18n.won("12,000원") == comma
            assert i18n.won("모름") == "모름" and i18n.won("") == "" and i18n.won(float("nan")) == "nan"
            # 값 이름으로 n·ctx·ko를 써도 되고, 넘기지 않은 중괄호는 글자 그대로 남는다(양쪽 언어에서 화면이 안 죽는다)
            assert i18n.tr("{ko} {ctx}", ko=1, ctx=2) == "1 2" and i18n.tr("중괄호 {x", a=1) == "중괄호 {x"
            assert str(i18n.tx("중괄호 {x {a}", a="<b>")) == "중괄호 {x &lt;b&gt;" and str(i18n.tx("{y}", x=1)) == "{y}"
            out = render_template_string("{{ txn('상품 {n}개', '1') }}|{{ txn('상품 {n}개', 2, n=5) }}|{{ tx('{ctx}', ctx='c') }}")
            assert out == ("1 product|2 products|c" if lang == "en" else "상품 1개|상품 2개|c")
            assert i18n.trn("상품 {n}개", "1") == ("1 product" if lang == "en" else "상품 1개")


def test_helpers_reach_templates_outside_the_console(app):
    """도우미는 앱의 Jinja 환경 전역이다 — 콘솔 밖 템플릿에서도 불리고, 등록하지 않은 바깥 화면(요금 안내)에서는 한국어 그대로.

    로그인·가입·재설정·오류 화면은 3단계에서 등록부에 올라 영어다(`tests/test_i18n_auth_errors.py`가 잰다)."""
    for name in ("tx", "txn", "sx", "won", "EN", "screen_en", "i18n_notice"):
        assert name in app.jinja_env.globals, name
    assert "_" not in app.jinja_env.globals and "L" not in app.jinja_env.globals
    from flask import render_template_string
    with app.test_request_context("/pricing", headers={"Cookie": "kgp_lang=en"}):
        out = render_template_string("{{ tx('로그아웃') }}|{{ sx('로그아웃') }}|{{ won(1000) }}|{% if EN %}E{% endif %}{% if screen_en %}S{% endif %}")
    assert out == "로그아웃|로그아웃|1,000원|"
