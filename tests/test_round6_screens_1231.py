"""tests/test_round6_screens_1231.py — 6차 손질: 소싱처 변동·폰 공유 결과·마켓·상품 목록·고가수집기 화면에 남아 있던
개발자 말(사유 원문·잰 값·나라 부호·브라우저 오류 원문)을 걷어낸 것이 다시 돌아오지 않게.

화면은 실제로 그려서(Flask 테스트 클라이언트) 보고, 문구를 만드는 함수는 직접 부른다. 통신은 하지 않는다.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TPL = ROOT / "src" / "seller_console" / "templates"
LOCALE = ROOT / "src" / "seller_console" / "locale" / "en"
EXT = ROOT / "extensions" / "chrome-collector"

NO_URL = "원본 주소가 없어 확인하지 못했어요. 상품에 원본 주소를 넣어 주세요."
BLOCKED = "쇼핑몰이 자동 확인을 막았거나 연결이 끊겼어요. 잠시 뒤 다시 확인해 주세요."


def _client(uid, role="seller"):
    from src.order_webhook import app
    c = app.test_client()
    with c.session_transaction() as s:
        s.update(user_id=uid, user_email=f"{uid}@example.com", user_role=role)
    return c


def _tpl(name):
    return (TPL / name).read_text(encoding="utf-8")


def _text(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


# ── 1. 소싱처 가격·품절 변동: 확인하지 못한 줄은 할 일을 말한다 ─────────────────────────────
@pytest.fixture
def monitor_rows():
    from src.seller_console import collect_history_store as ch
    uid = "r6-monitor"
    at = "2026-12-30T10:00:00+00:00"
    seeds = (("", {"summary": "URL 없음 — 확인 불가", "change": "unknown", "checked_at": at}),
             ("https://shop.example/p/1", {"summary": "확인 불가 (쇼핑몰이 자동 확인을 막았거나 연결이 끊겼어요)",
                                           "change": "unknown", "checked_at": at}),
             ("https://shop.example/p/2", {"summary": "가격 ▲ 10→12 (+20%)", "change": "price", "checked_at": at}),
             ("https://shop.example/p/3", {}))
    ids = []
    for n, (url, mon) in enumerate(seeds):
        got = ch.append(source="extension", url=url, title=f"여섯째 손질 상품 {n}", image="", price="10", currency="USD",
                        seller_id=uid, extra={"monitor": mon} if mon else {})
        ids.append(got if isinstance(got, str) else got["id"])
    yield uid
    ch.delete(ids, seller_id=uid)


def _change_cells(html):
    return [_text(c) for c in re.findall(r'<td class="mon-change"[^>]*>(.*?)</td>', html, re.S)]


def test_monitor_tells_the_seller_what_to_do_instead_of_the_stored_cause(monitor_rows):
    r = _client(monitor_rows).get("/seller/sourcing/monitor")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    cells = _change_cells(html)
    assert sorted(cells) == sorted([NO_URL, BLOCKED, "가격 ▲ 10→12 (+20%)", "미확인"]), cells
    body = html.split("<script>")[0]
    for raw in ("URL 없음", "확인 불가", "확인 실패"):
        assert raw not in body, raw
    # 주소가 없는 줄은 줄에 표시가 있다 — 「변화 확인」을 다시 눌러도 같은 안내가 나온다
    assert html.count('data-has-url="0"') == 1 and html.count('data-has-url="1"') == 3
    assert html.count('data-role="mon-todo"') == 2


def test_monitor_script_never_prints_server_or_browser_text_for_a_failed_check():
    src = _tpl("sourcing_monitor.html")
    script = src.split("{% block extra_js %}", 1)[1]
    for raw in ("확인 불가", "확인 실패", "URL 없음", "e.message", "err.message"):
        assert raw not in script, raw
    assert "mon.summary || '확인" not in script
    # 모르는 상태에는 서버 문장이 아니라 정해 둔 네 문장 가운데 하나를 쓴다
    assert f"noUrl: '{NO_URL}'" in script and f"blocked: '{BLOCKED}'" in script
    assert "gone: '이 상품을 찾지 못했어요. 화면을 새로 고친 뒤 다시 확인해 주세요.'" in script
    assert "offline: '확인하지 못했어요. 인터넷 연결을 확인하고 다시 눌러 주세요.'" in script
    assert "console.warn('monitor:', e)" in script                     # 원문은 기록에 남긴다
    assert 'style="' not in src and "this.style" not in src


def test_monitor_server_still_keeps_the_raw_cause_for_the_record():
    """화면이 문장을 바꿔 적는 것이지 판정을 바꾸는 게 아니다 — 주소가 없으면 여전히 「모름」이고 가짜 변화는 없다."""
    from src.seller_console import views
    mon = views._check_source_change({"url": "", "price": "10"})
    assert mon["change"] == "unknown" and mon["current_price"] is None and mon["in_stock"] is None


# ── 2. 폰 공유 결과: 어느 길·어느 단계는 관리자 진단이다 ─────────────────────────────────
def _main(html):
    """화면 본문만 — 공유 결과는 콘솔 틀 안에 그려진다(제 <style>은 app.css로 옮겼다)."""
    return html.split("<main", 1)[1].split("</main>", 1)[0]


def _share(role, query="/seller/collect/share?src=share&text="):
    r = _client(f"r6-share-{role}", role).get(query)
    assert r.status_code == 200
    return r.get_data(as_text=True)


def test_share_result_gives_the_seller_one_line_with_the_next_step():
    html = _share("seller")
    assert 'data-state="failed"' in html and "담지 못했어요" in html
    line = _text(re.search(r'<p class="sd-line" data-role="share-error">(.*?)</p>', html, re.S).group(1))
    assert line.startswith("공유 시트로 왔는데 내용이 비어 있어요") and "눌러 주세요" in line
    body = _main(html)
    for diag in ('data-role="share-src"', 'data-role="share-stages"', "경로:", "처리 단계", "받은 글", "링크 찾기",
                 "알 수 없음(옛 단축어)", "둘 다 비어 있음", "0자"):
        assert diag not in body, diag
    assert 'data-role="btn-list"' in body and 'data-role="btn-more"' in body


def test_share_result_keeps_the_route_and_stages_for_admins():
    html = _share("admin")
    assert 'data-role="share-src">경로: 공유 시트<' in html
    stages = html.split('data-role="share-stages"', 1)[1]
    assert "처리 단계" in stages and 'data-stage="recv" data-ok="no"' in stages and "0자" in stages


def test_share_result_old_shortcut_route_is_admin_only():
    q = "/seller/collect/share?text="
    assert "알 수 없음(옛 단축어)" not in _main(_share("seller", q))
    assert "경로: 둘 다 비어 있음" in _share("admin", q)


def test_share_result_has_a_fallback_line_when_no_cause_came():
    from src.order_webhook import app
    with app.test_request_context("/seller/collect/share"):
        from flask import render_template
        html = render_template("collect_share_result.html", out={"ok": False, "error": ""})
    assert "상품 주소를 읽지 못했어요. 앱에서 「링크 복사」를 누른 뒤 다시 공유해 주세요." in html
    assert "None" not in _text(_main(html))


# ── 3. 빠진 항목 이름: 상품 사진 칸은 어디서나 「사진」 ──────────────────────────────────
def test_missing_item_names_say_photos_not_gallery():
    from src.collectors import collect_status as cs
    assert [(k, label) for k, label, _core in cs.FIELDS] == [
        ("price", "가격"), ("images", "사진"), ("options", "옵션"), ("detail", "상세"), ("reviews", "리뷰·평점")]
    both = cs.compute_collect_status({"title": "t"})
    assert both["status"] == "실패" and both["core_missing"] == ["가격", "사진"]
    assert both["cause"] == "가격과 사진을 읽지 못했어요. 상품 상세 화면에서 다시 수집해 주세요."
    one = cs.compute_collect_status({"title": "t", "price": "12"})
    assert one["status"] == "부분" and one["core_missing"] == ["사진"] and one["missing_short"] == ["사진"]
    assert cs.status_summary(one) == "부분 수집 — 사진 누락"
    # 읽는 쪽(목록 줄·고가수집기 알림·상태 JSON)은 키로 가른다 — 키는 그대로다
    assert [f["key"] for f in one["fields"]] == ["title", "price", "images", "options", "detail", "reviews"]
    for st in (both, one):
        assert "갤러리" not in json.dumps(st, ensure_ascii=False)


def test_editor_missing_sentence_uses_the_same_word(monkeypatch):
    from src.seller_console import views as v
    extra = {"title": "随行盾", "price": "24", "currency": "CNY"}
    row = {"id": "r6-1", "url": "https://detail.tmall.com/item.htm?id=1", "title": "随行盾",
           "extra_json": json.dumps(extra, ensure_ascii=False), "seller_id": "r6-editor",
           "created_at": "2026-12-30T00:00:00+00:00", "price": "24", "currency": "CNY",
           "status": "ok", "source": "extension", "domain": "detail.tmall.com"}
    monkeypatch.setattr(v, "_get_owned_item", lambda _id: dict(row), raising=False)
    r = _client("r6-editor").get("/seller/collect/preview/r6-1")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert "일부만 가져왔어요 — 사진 정보가 없어요." in html and "갤러리 정보가 없어요" not in html


def test_english_catalog_follows_the_renamed_label():
    cat = json.loads((LOCALE / "manual_collect.json").read_text(encoding="utf-8"))
    assert cat["사진"]["en"] == "Photos" and cat["사진"]["ctx"] and "갤러리" not in cat


# ── 4. 마켓·상품 목록·고가수집기 화면 ───────────────────────────────────────────────
def test_markets_country_filter_shows_names_not_codes(monkeypatch):
    from src.order_webhook import app
    from src.seller_console import views
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    monkeypatch.setattr(views, "_my_listings", lambda *a, **k: [])
    c = app.test_client()
    try:
        ko = c.get("/seller/markets?lang=ko").get_data(as_text=True)
        sel = re.search(r'<select[^>]*id="filterCountry".*?</select>', ko, re.S).group(0)
        opts = dict(re.findall(r'<option value="([^"]*)"[^>]*>([^<]*)</option>', sel))
        assert opts == {"": "전체 국가", "KR": "한국", "US": "미국", "GB": "영국", "SG": "싱가포르"}
        en = c.get("/seller/markets?lang=en").get_data(as_text=True)
        sel_en = re.search(r'<select[^>]*id="filterCountry".*?</select>', en, re.S).group(0)
        assert dict(re.findall(r'<option value="([^"]*)"[^>]*>([^<]*)</option>', sel_en)) == {
            "": "All countries", "KR": "South Korea", "US": "United States", "GB": "United Kingdom", "SG": "Singapore"}
    finally:
        c.get("/seller/markets?lang=ko")


def test_markets_and_catalog_never_show_the_browser_error_text():
    for name in ("markets.html", "catalog.html"):
        src = _tpl(name)
        assert "err.message" not in src and "error.message" not in src, name
        assert ">{{ country }}<" not in src, name
    m = _tpl("markets.html")
    assert "failure.said = response.status < 500 && typeof data.error === 'string' ? data.error : '';" in m
    assert '{{ tx("마켓 상태를 확인하지 못했어요. 잠시 뒤 다시 눌러 주세요.") }}' in m and '{{ tx("조회 오류") }}' not in m
    c = _tpl("catalog.html")
    for gone in ("동기화 요청 실패", "동기화에 실패했습니다", "카탈로그를 불러오지", "인덱스 레일"):
        assert gone not in c, gone
    assert "상태를 확인하지 못했어요. 인터넷 연결을 확인하고 다시 눌러 주세요." in c
    assert "상품 목록을 불러오지 못했어요" in c and "오른쪽 <strong>글자 줄</strong>(ㄱ~ㅎ·A~Z·#)" in c


def test_markets_catalog_keys_match_the_screen():
    cat = json.loads((LOCALE / "markets.json").read_text(encoding="utf-8"))
    assert "조회 오류" not in cat
    for ko, en in (("한국", "South Korea"), ("미국", "United States"), ("영국", "United Kingdom"), ("싱가포르", "Singapore")):
        assert (cat[ko]["en"] if isinstance(cat[ko], dict) else cat[ko]) == en
    assert "마켓 상태를 확인하지 못했어요. 잠시 뒤 다시 눌러 주세요." in cat
    # 이 화면이 함께 읽는 사전과 겹치지 않는다
    for other in ("market_names", "_shell"):
        dup = set(json.loads((LOCALE / f"{other}.json").read_text(encoding="utf-8"))) & {"한국", "미국", "영국", "싱가포르"}
        assert not dup, (other, dup)


def test_catalog_country_filter_shows_names(monkeypatch):
    from src.order_webhook import app
    with app.test_request_context("/seller/catalog"):
        from flask import render_template_string
        out = render_template_string(
            "{% set _country_names = {'KR': '한국', 'US': '미국', 'GB': '영국', 'SG': '싱가포르'} %}"
            "{% for country in ['KR', 'US', 'XX'] %}[{{ _country_names.get(country, country) }}]{% endfor %}")
    assert out == "[한국][미국][XX]"
    assert "{% set _country_names = {'KR': '한국', 'US': '미국', 'GB': '영국', 'SG': '싱가포르'} %}" in _tpl("catalog.html")
    assert ">{{ _country_names.get(country, country) }}</option>" in _tpl("catalog.html")


def _style_and_body(name):
    html = (EXT / name).read_text(encoding="utf-8")
    style = re.search(r"<style>(.*?)</style>", html, re.S).group(1)
    return html, style, html.split("</head>", 1)[1]


@pytest.mark.parametrize("name", ["popup.html", "options.html"])
def test_extension_pages_have_no_inline_styles_and_every_class_has_a_rule(name):
    html, style, body = _style_and_body(name)
    assert 'style="' not in html
    used = {c for group in re.findall(r'class="([^"]+)"', body) for c in group.split()}
    assert used
    for cls in sorted(used):
        assert re.search(r"\." + re.escape(cls) + r"(?![\w-])", style), cls


def test_extension_popup_says_screen_not_dom_and_keeps_tap_sizes():
    html, style, body = _style_and_body("popup.html")
    visible = _text(re.sub(r"<!--.*?-->", "", body, flags=re.S))
    for word in ("DOM", "JSON", "API", "토큰"):
        assert word not in visible, word
    assert "진단 스냅샷 저장 (현재 화면)" in visible
    for rule in (".btn-collect { min-height: 44px; }", ".pop-row {", ".pop-select { min-height: 44px;",
                 ".pop-btn { min-height: 44px;", ".pop-mini { min-height: 44px;", ".pop-fold-sum { min-height: 44px;",
                 ".footer a { display: inline-flex; align-items: center; gap: 4px; min-height: 44px; }"):
        assert rule in style, rule
    assert "min-height: 44px" in style.split(".pop-row {", 1)[1].split("}", 1)[0]
    # 스크립트가 잡는 자리(id)는 그대로다
    for dom_id in ("updBanner", "translateToggle", "fabToggle", "hoverAnchor", "enrichMode", "enrichPause1h", "enrichPauseNote",
                   "advDiagFold", "diagToggle", "btnSnapshot", "btnDiagBundle", "snapshotNote", "detectBody", "enrichPanel",
                   "enrichCount", "enrichPause", "enrichStop", "enrichNote", "status", "manageLink", "optionsLink"):
        assert f'id="{dom_id}"' in body, dom_id
    # 처음에는 감춰 두는 두 자리(새 버전 알림·보강 진행)는 이름으로 감춘다 — 스크립트가 켤 때만 보인다
    assert ".upd-banner { display: none;" in style and ".pop-box-hidden { display: none; }" in style


def test_extension_options_keeps_names_and_tap_sizes():
    html, style, body = _style_and_body("options.html")
    visible = _text(re.sub(r"<!--.*?-->", "", body, flags=re.S))
    assert "연결 키" in visible and "토큰" not in visible and "token" not in visible.lower().replace("kgp_", "")
    assert '.btn, .rm-btn, input[type="text"], input[type="url"], input[type="password"] { min-height: 44px; }' in style
    assert ".conn-status { display: none;" in style and 'id="connStatus" class="conn-status"' in body


# ── 5. 관리자 화면의 판매자 메뉴 점검표 ─────────────────────────────────────────────
def test_admin_menu_check_table_drops_the_removed_screen_and_the_pictures():
    from src.dashboard import admin_views
    links = admin_views.SELLER_SIDEBAR_LINKS
    urls = [u for u, _ in links]
    assert "/seller/cs/autoreply" not in urls and len(urls) == len(set(urls)) and len(urls) >= 30
    for url, label in links:
        assert label and re.match(r"[0-9A-Za-z가-힣]", label), (url, label)
        assert not re.search(r"[\u2190-\u2BFF\u3000-\u303F\uFE0F\U0001F000-\U0001FAFF]", label), (url, label)
    assert dict(links)["/seller/dashboard"] == "대시보드" and dict(links)["/seller/returns/inbox"] == "반품/환불"


# ── 6. 북마클릿 안내: 그 문단의 하나뿐인 행동은 손가락으로 누를 수 있게 ─────────────────────────
def test_bookmarklet_sole_action_links_are_tap_sized_and_sentence_links_stay():
    src = _tpl("bookmarklet.html")
    assert '<div>결과는 <a class="kgp-tap" href="/seller/collect/history">수집한 상품</a>에서 확인·편집하세요.' in src
    assert '그때는 <a class="kgp-tap" href="/seller/extension">고가수집기</a>를 쓰세요.</div>' in src
    # 목록 항목 안의 문장 속 링크는 그대로 둔다(위아래 줄과 누르는 자리가 겹친다)
    assert src.count('그럴 땐 <a href="/seller/extension">고가수집기</a>를 쓰세요') == 1
    assert src.count('여러 개는 <a href="/seller/extension">고가수집기</a>로') == 1
    css = (ROOT / "src" / "static" / "app.css").read_text(encoding="utf-8")
    rule = re.search(r"\.kgp-tap \{([^}]*)\}", css).group(1)
    assert "min-height: var(--touch-min)" in rule
