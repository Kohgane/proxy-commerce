"""tests/test_redesign_sourcing_layout.py — AI 소싱·등록 화면 개편(2026-12-23)의 배치 계약.

들어오면 「무슨 상품을 팔까요?」가 먼저고, 결과는 한 줄씩, 가끔 쓰는 것(내 소싱처 · 주소 수집 · 쓰는 법)은
접어 둔 줄이다. 로직은 그대로라 여기서는 **배치와 문법**만 못 박는다.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

TPL = Path("src/seller_console/templates/sourcing.html")
CSS = Path("src/static/app.css")
MARK = "AI 소싱·등록 화면 —"


def _body() -> str:
    return re.sub(r"\{#.*?#\}|<!--.*?-->", "", TPL.read_text(encoding="utf-8"), flags=re.S)


def _block() -> str:
    """이 화면의 CSS 구획만, 주석은 뺀다(설명문이 계약을 통과시키면 안 된다)."""
    css = CSS.read_text(encoding="utf-8")
    assert css.count(MARK) == 1, "소싱 화면 CSS 구획 표식이 하나가 아니다"
    return re.sub(r"/\*.*?\*/", "", "/*" + css.split(MARK, 1)[1], flags=re.S)


@pytest.fixture
def client():
    os.environ["SELLER_CONSOLE_AUTH"] = "0"
    from src.order_webhook import app
    with app.test_client() as c:
        yield c


def test_every_new_class_has_a_rule():
    used = {t for attr in re.findall(r'class="([^"]*)"', TPL.read_text(encoding="utf-8"))
            for t in attr.split() if t.startswith("sh-")}
    defined = set(re.findall(r"\.(sh-[\w-]+)", _block()))
    assert len(used) > 40
    assert not used - defined, f"규칙 없는 이름: {sorted(used - defined)}"


def test_new_block_keeps_the_css_contract():
    block = _block()
    for banned in ("border-radius: 50%", "clip-path", "polygon(", "tabular-nums", "!important"):
        assert banned not in block, f"금지 선언: {banned}"
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", block), "색을 토큰이 아니라 값으로 적었다"
    assert "var(--line)" not in block, "--line은 줄 높이다. 가는 줄은 var(--border)"
    assert "prefers-reduced-motion: no-preference" in block
    outside = block.split("@media (prefers-reduced-motion: no-preference)")[0]
    assert "transition" not in outside, "움직임 줄이기 설정 밖에 전환이 있다"


def test_page_title_is_a_serif_h1_in_the_standard_size():
    b = _body()
    assert b.count("<h1") == 1 and '<h1 class="h4 mb-0 fw-bold">' in b
    # 제목 크기는 주문 · 마켓 · 정산과 같은 한 줄(`.ch-head .h4`)에서 받는다 — 이 화면에서만 줄이지 않는다.
    assert not re.search(r"\.sh-page \.ch-head \.h4[^{}]*\{[^}]*font-size", _block())


def test_korean_words_do_not_break_in_the_middle():
    """320px에서 제목이 「데이터 / 로」로, 등록한 소싱처 이름이 「온라인 스토 / 어 본점」으로 꺾였다(실측)."""
    rule = re.search(r"([^{}]*)\{\s*word-break: keep-all; overflow-wrap: anywhere; \}", _block()).group(1)
    for sel in (".sh-page .ch-head .h4", ".sh-reg-t", ".sh-ask", ".sh-fold-t", ".sh-row-main", ".sh-empty"):
        assert sel in rule, f"낱말 가운데서 꺾이는 자리: {sel}"


def test_standalone_links_are_wide_enough_to_tap():
    """「1688」·「테무」처럼 짧은 링크는 높이만 44px이고 폭은 28~31px이었다(실측)."""
    rule = re.search(r"\.sh-deep-links \.sh-link,[^{}]*\{([^}]*)\}", _block()).group(1)
    assert "min-width: var(--touch-min)" in rule and "min-height: var(--touch-min)" in rule


def test_search_is_the_hero_with_the_only_orange_button():
    b = _body()
    hero = b[b.index('<form class="sh-hero"'):b.index("</form>")]
    assert 'action="/seller/sourcing"' in hero and 'method="get"' in hero
    assert 'name="keyword"' in hero and 'for="keywordInput"' in hero and "무슨 상품을 팔까요?" in hero
    assert "btn-cta" in hero and b.count("btn-cta") == 1
    markup = b.split("{% block extra_js %}")[0]
    assert "btn-primary" not in markup, "채운 청록 버튼이 주황 옆에서 강조를 나눠 가진다"


def test_secondary_things_are_folded_and_reachable():
    b = _body()
    assert b.count('<details class="sh-fold"') == 3
    for name in ("내 소싱처", "상품 주소로 바로 수집", "이 화면 쓰는 법"):
        assert f'<strong class="sh-fold-t">{name}</strong>' in b
    # 주소 수집은 「상품 수집」 화면과 같은 일이다 — 그 화면으로 가는 길을 함께 둔다.
    assert 'href="/seller/manual-collect"' in b and 'href="/seller/extension"' in b and 'href="/seller/bookmarklet"' in b
    # `?url=`로 들어오면 자동 수집이 시작되므로 그때는 펼쳐서 보여 준다. 등록·삭제 직후(안내가 있을 때)도 같다.
    assert '<details class="sh-fold" id="shQuick"{% if collect_url %} open{% endif %}>' in b
    assert '<details class="sh-fold" id="shSources"{% if notice %} open{% endif %}>' in b
    # 옆 메뉴 「소싱처 등록」은 #registryDomainInput으로 들어온다 — 접힌 줄을 펼쳐 주는 훅이 있어야 닿는다.
    js = TPL.read_text(encoding="utf-8").split("{% block extra_js %}")[1]
    assert "closest('details.sh-fold')" in js and "hashchange" in js
    # 본문만 갈아 끼우는 이동은 스크립트를 주소가 바뀌기 전에 돌리고 hashchange도 내지 않는다 — 이동 끝 신호에서도 연다.
    assert "kgp:navigated" in js and "kgpInitOnce('sourcing-fold-hash')" in js
    # 그 이동은 이 스크립트를 다시 실행한다 — 최상위 const가 있으면 두 번째에 죽는다. 전부 함수 안에 둔다.
    body = js.split("<script>", 1)[1].split("</script>", 1)[0]
    code = re.sub(r"^\s*//.*$", "", body, flags=re.M).strip()
    assert code.startswith("(function () {") and code.endswith("})();"), "최상위 선언 — 다시 실행되면 「이미 선언됨」으로 죽는다"
    assert 'onclick="quickResult.' not in js, "함수 안 변수를 인라인 핸들러가 부른다"


def test_no_jargon_or_glyph_only_buttons():
    raw = TPL.read_text(encoding="utf-8")
    for bad in ("collector:", "{{ adapter }}", "OG/JSON-LD", "'↺'", "'…'", ">open<", ">partial<", ">restricted "):
        assert bad not in raw, f"사용자에게 보이는 내부 용어·기호: {bad}"
    assert 'style="' not in _body().split("{% block extra_js %}")[0].replace("this.style.display='none'", "")


def test_text_buttons_announce_their_state():
    """보이는 글자(자세히/접기 · 수집 중… · 저장됨)가 상태다 — 고정 aria-label이 그 글자를 덮으면 안 들린다."""
    raw = TPL.read_text(encoding="utf-8")
    row = raw[raw.index('class="sh-reg-act"'):raw.index("{% endfor %}", raw.index('class="sh-reg-act"'))]
    assert "aria-label" not in row and row.count("visually-hidden") == 4
    assert 'registry-detail-btn" aria-expanded="false"' in row and row.count("data-act-text") == 3
    js = raw.split("{% block extra_js %}")[1]
    assert "setAttribute('aria-expanded'" in js
    assert ".registry-detail-btn')?.click()" not in js, "재수집 결과를 펼치고 곧바로 도로 접는다"


def test_view_strings_on_this_screen_are_plain_korean(client, monkeypatch):
    """템플릿만 훑으면 뷰가 넣는 글(추천 줄 · 등록 안내)은 빠진다 — 그려진 화면과 뷰 원문을 본다."""
    from src.discovery.scout import DiscoveryScout
    from src.sourcing import pipeline

    class _Item:
        product_name, status, estimated_margin_pct, platform, product_url = "요가 매트", "pending", 31.5, "taobao", ""

    class _Queue:
        def list_all(self, status=None):
            return [_Item()]

    monkeypatch.setattr(DiscoveryScout, "get_candidates",
                        lambda self, status="pending": [{"domain": "brandmall.example", "status": "pending", "keyword": "요가"}])
    monkeypatch.setattr(pipeline, "get_candidate_queue", lambda: _Queue())
    html = client.get("/seller/sourcing").get_data(as_text=True)
    rows = html[html.index('<ul class="sh-rows">'):html.index("</ul>", html.index('<ul class="sh-rows">'))]
    rows = re.sub(r"<[^>]+>", " ", rows)          # 보이는 글만(주소 속 ?status=pending은 사용자가 읽는 글이 아니다)
    assert "brandmall.example" in rows and "요가 매트" in rows
    for bad in ("Discovery", "pending", "후보 큐", "My Sources"):
        assert bad not in rows, f"추천 줄에 내부 용어: {bad}"
    assert "새 소싱처 후보" in rows and "(검토 전)" in rows
    src = Path("src/seller_console/views.py").read_text(encoding="utf-8")
    for bad in ("OG/JSON-LD 미확인)", '"소스를 제거했습니다."', '"My Sources 처리 중', '"Discovery 관리"', '"source": "Discovery"'):
        assert bad not in src, f"화면에 나가는 뷰 문자열에 내부 용어: {bad}"


def test_promises_only_what_is_connected(client, monkeypatch):
    """국내 판매 데이터가 연결되지 않았으면 「찾아 보여 드립니다」라고 약속하지 않는다."""
    from src.seller_console import views as V
    from src.sourcing import naver_shopping
    monkeypatch.setattr(naver_shopping, "is_configured", lambda: False)
    monkeypatch.setattr(V, "_keyword_context", lambda *a, **k: {"rows": [], "ads_connected": False, "query_text": ""})
    for url in ("/seller/sourcing", "/seller/sourcing?keyword=텀블러"):
        html = client.get(url).get_data(as_text=True)
        assert "실제로 팔리는 상품과 월 검색량을 찾아 보여 드립니다" not in html
        assert "찾은 후보가 이 자리에 한 줄씩 나옵니다" not in html
        assert "아직 연결되지 않아" in html
    monkeypatch.setattr(naver_shopping, "is_configured", lambda: True)
    monkeypatch.setattr(naver_shopping, "search_domestic", lambda *a, **k: {"items": [], "total": None}, raising=False)
    monkeypatch.setattr(V, "_keyword_context", lambda *a, **k: {"rows": [], "ads_connected": True, "query_text": ""})
    html = client.get("/seller/sourcing").get_data(as_text=True)
    assert "실제로 팔리는 상품과 월 검색량을 찾아 보여 드립니다" in html
    assert "찾은 후보가 이 자리에 한 줄씩 나옵니다" in html


def test_empty_screen_tells_what_to_do(client):
    html = client.get("/seller/sourcing").get_data(as_text=True)
    assert "아직 보여 드릴 추천이 없어요." in html
    assert "위 칸에 팔고 싶은 상품 이름을 적고" in html
    assert "데이터 없음" not in html, "키워드도 없는데 빈 숫자 칸을 그렸다"
    assert html.count("<details class=\"sh-fold\"") == 3 and "sh-fold\" id=\"shSources\" open" not in html


def test_fold_opens_when_there_is_something_to_show(client):
    html = client.get("/seller/sourcing?url=https://example.com/p/1").get_data(as_text=True)
    assert '<details class="sh-fold" id="shQuick" open>' in html
    html = client.get("/seller/sourcing?notice=소싱처로+저장했습니다.").get_data(as_text=True)
    assert '<details class="sh-fold" id="shSources" open>' in html and "소싱처로 저장했습니다." in html


# ── 실제 브라우저: 접어 둔 줄로 들어오는 길 ─────────────────────────────────────
def _pw_ok():
    try:
        import playwright.sync_api  # noqa: F401
    except Exception:
        return False
    import glob
    if glob.glob("/opt/pw-browsers/chromium-*/chrome-linux*/chrome"):
        return True
    cache = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or (Path.home() / ".cache" / "ms-playwright"))
    return cache.is_dir() and any(cache.glob("chromium-*"))


_SOURCE = {"domain": "brandmall.example", "label": "온라인 스토어 본점", "openness_status": "open",
           "adapter_name": "generic_og", "created_at": "2026-12-01"}
HASH_URL = "/seller/sourcing#registryDomainInput"
STATE = """() => { const f = document.getElementById('shSources'), i = document.getElementById('registryDomainInput');
  const r = i.getBoundingClientRect(), at = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
  return {open: f.open, focus: document.activeElement === i, hit: at === i, top: r.top, bottom: r.bottom,
          vh: innerHeight, hash: location.hash}; }"""


@pytest.fixture(scope="module")
def live():
    """앱을 진짜로 띄운다 — 본문만 갈아 끼우는 이동은 서버와 브라우저가 둘 다 있어야 재현된다. 바깥 네트워크는 막는다."""
    import threading

    from werkzeug.serving import make_server

    os.environ["SELLER_CONSOLE_AUTH"] = "0"
    from src.order_webhook import app
    from src.seller_console import my_sources_store
    keep = my_sources_store.list_sources
    my_sources_store.list_sources = lambda *a, **k: [dict(_SOURCE)]
    srv = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_port}"
    finally:
        srv.shutdown()
        my_sources_store.list_sources = keep


def _open(pw, base, *, width, height, reduced, mobile=False):
    import glob
    exe = (glob.glob("/opt/pw-browsers/chromium-*/chrome-linux*/chrome") or [None])[0]
    br = pw.chromium.launch(**({"executable_path": exe} if exe else {}))
    cx = br.new_context(viewport={"width": width, "height": height}, is_mobile=mobile, has_touch=mobile,
                        reduced_motion="reduce" if reduced else "no-preference", locale="ko-KR",
                        bypass_csp=True)   # 기다리는 조건식(wait_for_function)이 앱의 CSP에 막히지 않게 — 앱 스크립트는 그대로 돈다
    pg = cx.new_page()
    pg.set_default_timeout(15000)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.route("**/*", lambda r: r.continue_() if r.request.url.startswith(base) else r.abort())
    return br, pg, errors


@pytest.mark.skipif(not _pw_ok(), reason="크로미움 없음 — 정직하게 skip")
@pytest.mark.parametrize("reduced", [True, False])
def test_link_from_another_screen_opens_the_fold(live, reduced):
    """★ 「소싱처 추가」를 누르면 접힌 「내 소싱처」가 펼쳐지고 주소 칸에 커서가 있다.

    움직임 줄이기를 켠 브라우저(=화면 전환 효과 없이 바로 끼우는 길)에서는 접힌 채로 도착했다(실측).
    """
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        br, pg, errors = _open(pw, live, width=1440, height=900, reduced=reduced)
        pg.goto(live + "/seller/manual-collect", wait_until="load")
        pg.evaluate("window.__same = 1")
        pg.evaluate("""document.querySelector('main a[href="/seller/sourcing#registryDomainInput"]').click()""")
        pg.wait_for_function("location.hash === '#registryDomainInput' && !!document.getElementById('shSources')")
        pg.wait_for_function("document.getElementById('shSources').open")
        pg.wait_for_timeout(500)
        st, same = pg.evaluate(STATE), pg.evaluate("window.__same === 1")
        br.close()
    assert same, "통째로 다시 받았다 — 본문만 갈아 끼우는 길을 재지 못했다"
    assert st["open"] and st["focus"] and st["hit"], st
    assert not errors, errors


@pytest.mark.skipif(not _pw_ok(), reason="크로미움 없음 — 정직하게 skip")
@pytest.mark.parametrize("reduced", [True, False])
def test_same_link_on_the_sourcing_screen_keeps_the_page_alive(live, reduced):
    """★ 이 화면에서 옆 메뉴 「소싱처 등록」을 눌러도 스크립트가 죽지 않고, 접힌 줄이 펼쳐진다.

    스크립트가 다시 실행되면서 「Identifier 'quickBtn' has already been declared」로 죽었고
    그 뒤로 자세히 · 재수집 · 즉시 수집이 전부 먹지 않았다(실측).
    """
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        br, pg, errors = _open(pw, live, width=1440, height=900, reduced=reduced)
        pg.route("**/recollect", lambda r: r.fulfill(status=200, content_type="application/json",
                                                     body='{"ok": true, "summary": "제목 · 가격 확인"}'))
        pg.goto(live + "/seller/sourcing", wait_until="load")
        assert not pg.evaluate("document.getElementById('shSources').open")
        pg.evaluate("window.__same = 1")
        for _ in range(2):          # 두 번 눌러도(=스크립트가 세 번 실행돼도) 같다
            pg.evaluate("""document.querySelector('a[href="/seller/sourcing#registryDomainInput"]').click()""")
            pg.wait_for_function("location.hash === '#registryDomainInput' && document.getElementById('shSources').open")
            pg.wait_for_timeout(400)
        st = pg.evaluate(STATE)
        btn = pg.locator(".registry-detail-btn").first
        btn.click()
        opened = pg.evaluate("""() => { const b = document.querySelector('.registry-detail-btn');
          return [b.querySelector('[data-act-text]').textContent, b.getAttribute('aria-expanded'),
                  document.querySelector('.registry-detail').classList.contains('d-none')]; }""")
        btn.click()
        pg.locator(".registry-recollect-btn").first.click()
        pg.wait_for_function("!!document.querySelector('.last-collect-info')")
        after = pg.evaluate("""() => { const b = document.querySelector('.registry-detail-btn');
          return [b.getAttribute('aria-expanded'), document.querySelector('.registry-detail').classList.contains('d-none'),
                  document.querySelector('.last-collect-info').getBoundingClientRect().height > 0]; }""")
        same = pg.evaluate("window.__same === 1")
        br.close()
    assert same and not errors, errors
    assert st["open"] and st["focus"] and st["hit"], st
    assert opened == ["접기", "true", False], opened
    assert after == ["true", False, True], f"재수집 결과가 안 보인다: {after}"


@pytest.mark.skipif(not _pw_ok(), reason="크로미움 없음 — 정직하게 skip")
@pytest.mark.parametrize("target", ["registryDomainInput", "shSources"])
def test_phone_lands_below_the_fixed_top_bar(live, target):
    """★ 폰에서 #로 바로 들어오면 그 자리가 위에 붙은 머리띠 밑에 깔리지 않는다(주소 칸이 y=0에 있었다 — 실측)."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        br, pg, errors = _open(pw, live, width=390, height=844, reduced=False, mobile=True)
        pg.goto(f"{live}/seller/sourcing#{target}", wait_until="load")
        pg.wait_for_timeout(600)
        st = pg.evaluate(STATE)
        bar = pg.evaluate("""() => { const b = document.querySelector('.kgp-mtop'); if (!b) return 0;
          const r = b.getBoundingClientRect(); return getComputedStyle(b).display === 'none' ? 0 : r.bottom; }""")
        top = pg.evaluate(f"document.getElementById('{target}').getBoundingClientRect().top")
        br.close()
    assert st["open"] and not errors, (st, errors)
    assert top >= bar - 1, f"#{target}가 머리띠(아래 끝 {bar}) 밑에 깔렸다: top={top}"
    if target == "registryDomainInput":
        assert st["hit"] and st["focus"] and st["bottom"] <= st["vh"], st


@pytest.mark.skipif(not _pw_ok(), reason="크로미움 없음 — 정직하게 skip")
@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])
def test_collect_result_is_brought_into_view(live, width, height):
    """★ `?url=`로 들어오면 수집이 바로 시작된다 — 결과는 접어 둔 줄 안(화면 아래)에 나오므로 그 자리로 데려간다."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        br, pg, errors = _open(pw, live, width=width, height=height, reduced=False, mobile=width < 500)
        pg.route("**/seller/collect/preview", lambda r: r.fulfill(
            status=200, content_type="application/json", body='{"ok": false, "error": "상품 정보를 찾지 못했습니다."}'))
        pg.goto(live + "/seller/sourcing?keyword=텀블러&url=https://shop.example/p/1", wait_until="load")
        pg.wait_for_function("!!document.querySelector('#quickCollectResult .si-result-box')")
        pg.wait_for_timeout(400)
        r = pg.evaluate("""() => { const b = document.querySelector('#quickCollectResult').getBoundingClientRect();
          return {top: b.top, vh: innerHeight, open: document.getElementById('shQuick').open}; }""")
        pg.locator("#quickCollectResult button", has_text="닫기").click()
        hidden = pg.evaluate("document.getElementById('quickCollectResult').classList.contains('d-none')")
        br.close()
    assert r["open"] and 0 <= r["top"] < r["vh"] - 40, f"결과가 화면 밖에 있다: {r}"
    assert hidden and not errors, errors
