"""7차 손질 — 폰 공유 결과 · 폰 등록(M5) · 네이버 카테고리 지정도 콘솔 틀에서 그린다.

전에는 이 세 화면만 옛 틀(`_base_app.html`: 검은 상단 줄 + 로마자 로고 + 「셀러 콘솔」, 옆 메뉴 없음)을 썼다.
지금은 다른 판매자 화면과 같은 틀(`_base.html`)이다 — 폰은 위 얇은 줄(뒤로·제목) + 아래 탭, PC는 옆 메뉴 + 한글 워드마크.

여기서 지키는 것:
- 세 화면이 한국어·영어 모드 모두 콘솔 틀로 나가고, 옛 틀의 표식이 없다.
- 폼 · id · data-role · 스크립트 걸이가 그대로다(등록 흐름은 `_m5_flow.html` 그대로).
- 영어 모드: 세 화면은 아직 옮기지 않은 화면이다 — 껍데기는 영어, 본문은 `<main lang="ko">` + 한 줄 안내.
- 「이 마켓은 아직 준비 중」은 판매수수료율이 정해지지 않은 마켓에만 붙는다(오너 11-25 ④) — 정해진 마켓에는 안 붙는다.
- 템플릿 안 `<style>`은 app.css 로 옮겼다 — 클래스마다 규칙이 있고, 새 규칙은 토큰만 쓴다.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TPL = ROOT / "src" / "seller_console" / "templates"
SCREENS = ("collect_share_result.html", "mobile_list_flow.html", "naver_category_pick.html")
UID = "r7-shell"
SOURCE_URL = "https://item.taobao.com/item.htm?id=70101"
#: 콘솔 틀에만 있는 것(폰 위 줄 · 아래 탭 · PC 옆 메뉴 · 콘솔 본문 칸).
SHELL = ('data-testid="seller-console-shell"', 'data-testid="seller-sidebar"', 'data-role="console-brand"',
         'data-role="m-topbar"', 'data-role="m-back"', 'data-role="m-tabbar"', '<main class="console-content"',
         'class="console-body"', "console.css")
#: 옛 틀에만 있던 것(검은 상단 줄과 그 안의 것들).
OLD_SHELL = ("navbar-dark", "bg-dark", 'id="topNav"', "bi-bag-check-fill", '<div class="kgp-pc-only">', 'class="bg-light"',
             "navbar-brand")
LEAVES = [{"id": "50000810", "name": "가구/인테리어 > 서재/사무용가구 > 책상"},
          {"id": "50000811", "name": "가구/인테리어 > 서재/사무용가구 > 책상의자세트"},
          {"id": "50000812", "name": "가구/인테리어 > 아동/주니어가구 > 책상"}]


def _css(name="src/static/app.css"):
    return (ROOT / name).read_text(encoding="utf-8").replace("\r\n", "\n")


def _tpl(name):
    return (TPL / name).read_text(encoding="utf-8").replace("\r\n", "\n")


def _main(html):
    return html.split('<main class="console-content"', 1)[1].split("</main>", 1)[0]


def _text(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


@pytest.fixture
def item(monkeypatch):
    """판매자 한 사람과 그 사람이 담아 둔 상품 하나. 네이버 목록·짧은 링크 펴기는 통신 없이 정해 둔 값으로."""
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "1")
    monkeypatch.setenv("FX_DISABLE_NETWORK", "1")          # 환율은 바깥에 묻지 않고 정해 둔 값으로(시험은 통신하지 않는다)
    from src.order_webhook import app  # noqa: F401
    from src.collectors import link_diag
    from src.seller_console import collect_history_store as ch
    from src.uploaders import naver_categories as nc
    monkeypatch.setattr(link_diag, "resolve_short_link", lambda url: {"ok": False, "reason": "offline"})
    names = {leaf["id"]: leaf["name"] for leaf in LEAVES}
    monkeypatch.setattr(nc, "tree", lambda **_k: {"leaves": names})
    monkeypatch.setattr(nc, "search", lambda q, limit=30: [leaf for leaf in LEAVES if q in leaf["name"]])
    monkeypatch.setattr(nc, "leaf_state", lambda cid, **_k: "leaf" if cid in names else "unknown_id")
    monkeypatch.setattr(nc, "name_of", lambda cid: names.get(cid, ""))
    monkeypatch.setattr(nc, "learn", lambda *a, **k: None)
    monkeypatch.setattr(nc, "describe", lambda product: {"candidates": LEAVES, "coupang": "가구 > 책상"})
    got = ch.append(source="extension", url=SOURCE_URL, title="원목 2인용 책상", image="", price="199", currency="CNY",
                    seller_id=UID, extra={})
    iid = got if isinstance(got, str) else got["id"]
    yield iid
    ch.delete([iid], seller_id=UID)


def _client(lang="ko", role="seller"):
    from src.order_webhook import app
    c = app.test_client()
    c.set_cookie("kgp_lang", lang)
    with c.session_transaction() as s:
        s.update(user_id=UID, user_email=f"{UID}@example.com", user_role=role)
    return c


def _paths(iid):
    return {"share-failed": "/seller/collect/share?src=share&text=",
            "share-saved": "/seller/collect/share?text=" + SOURCE_URL,
            "m5": f"/seller/m/item/{iid}",
            "naver-category": f"/seller/collect/{iid}/naver-category?q=책상"}


def _get(iid, name, lang="ko"):
    r = _client(lang).get(_paths(iid)[name])
    assert r.status_code == 200, (name, lang, r.status_code)
    return r.get_data(as_text=True)


# ── 1. 틀: 세 화면 모두 콘솔 틀, 옛 틀은 흔적 없음 ───────────────────────────────────────
@pytest.mark.parametrize("name", SCREENS)
def test_templates_extend_the_console_base_and_carry_no_style_of_their_own(name):
    src = _tpl(name)
    assert src.startswith('{% extends "_base.html" %}\n'), name
    assert "_base_app.html" not in src and "<style" not in src and 'style="' not in src, name
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", src.replace("#m5Markets", "").replace("#m5Check", "")), name
    assert not re.search(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", src), name
    title = re.search(r"{% block title %}(.*?){% endblock %}", src, re.S).group(1)
    assert "고가브릿지" not in title and "gogabridj" not in title            # 브랜드는 틀이 붙인다(탭 제목 · 위 줄)


@pytest.mark.parametrize("name", ["share-failed", "share-saved", "m5", "naver-category"])
@pytest.mark.parametrize("lang", ["ko", "en"])
def test_three_screens_render_inside_the_console_shell(item, name, lang):
    html = _get(item, name, lang)
    for mark in SHELL:
        assert mark in html, (name, lang, mark)
    for mark in OLD_SHELL:
        assert mark not in html, (name, lang, mark)
    assert re.search(r'<html lang="%s"' % lang, html), (name, lang)
    assert html.count("<main class=") == 1 and html.count('data-role="m-topbar"') == 1 and html.count('data-role="m-tabbar"') == 1
    brand = re.search(r'<strong class="console-brand-name">([^<]*)</strong>', html).group(1)
    assert brand == ("고가브릿지" if lang == "ko" else "gogabridj"), (name, lang, brand)
    # 폰 아래 탭 다섯 칸과, 이 화면이 속한 탭
    assert re.findall(r'data-tab="(\w+)"', html) == ["home", "collect", "items", "orders", "more"]
    active = re.search(r'class="kgp-mtab-item active"[^>]*data-tab="(\w+)"', html).group(1)
    assert active == {"share-failed": "collect", "share-saved": "collect", "m5": "items", "naver-category": "more"}[name]
    back = re.search(r'data-role="m-back" data-fallback="([^"]+)"', html).group(1)
    assert back == {"collect": "/seller/m", "items": "/seller/collect/history", "more": "/seller/m?tab=more"}[active]
    # 화면 제목은 본문에 하나(세리프 제목 묶음) — 위 줄 제목은 틀이 따로 그린다
    assert len(re.findall(r"<h1\b", _main(html))) == 1, (name, lang)


def test_korean_mode_has_no_english_marks_and_titles_are_plain(item):
    for name, title in (("share-failed", "담지 못했어요"), ("share-saved", "이미 담은 상품이에요"), ("m5", "등록하기"),
                        ("naver-category", "네이버 카테고리 지정")):
        html = _get(item, name)
        assert re.search(r"<title>\s*%s\s*\|" % re.escape(title), html), name
        assert re.search(r'data-role="m-title"[^>]*>%s</h1>' % re.escape(title), html), name
        for mark in ('data-role="i18n-notice"', 'data-role="i18n-report"', 'data-role="i18n-dict"'):
            assert mark not in html, (name, mark)
        assert '<main class="console-content">' in html, name


def test_english_mode_keeps_the_body_korean_with_the_one_line_notice(item):
    """세 화면은 아직 영어로 옮기지 않았다(i18n_screens `_PENDING`) — 영어 껍데기 + 한국어 본문 + 안내 한 줄."""
    from src.seller_console import i18n_screens as reg
    for ep in ("seller_console.collect_share", "seller_console.mobile_list_flow", "seller_console.collect_naver_category"):
        assert reg.SCREENS[ep]["status"] == "ko" and reg.SCREENS[ep]["kind"] == "", ep
    for name in ("share-failed", "share-saved", "m5", "naver-category"):
        html = _get(item, name, "en")
        assert '<main class="console-content" lang="ko">' in html, name
        assert re.search(r'<p class="kgp-i18n-notice" lang="en" data-role="i18n-notice">%s</p>' % re.escape(reg.NOTICES[""]), html), name
        assert 'data-role="i18n-report"' in html and 'data-role="i18n-dict"' not in html, name
        assert re.search(r'data-role="m-title" lang="ko"', html), name
        tabs = re.findall(r'data-tab="\w+"[^>]*>\s*<i [^>]*></i><span>([^<]+)</span>', html)
        assert len(tabs) == 5 and not any(re.search(r"[가-힣]", t) for t in tabs), (name, tabs)


def test_other_users_of_the_old_base_are_untouched():
    """`_base_app.html`은 랜딩·오류 화면·판매 방식 고르기가 계속 쓴다 — 이 손질은 그 파일을 건드리지 않았다."""
    for name in ("landing.html", "lane_gate.html", "errors/404.html", "errors/500.html"):
        src = (ROOT / "src" / "templates" / name).read_text(encoding="utf-8")
        assert '"_base_app.html"' in src, name
    assert not [p.name for p in TPL.glob("*.html") if "_base_app.html" in p.read_text(encoding="utf-8")]


# ── 2. 폼 · 걸이: 예전 그대로 ──────────────────────────────────────────────────────────
def test_share_failed_keeps_its_one_line_and_two_buttons(item):
    main = _main(_get(item, "share-failed"))
    assert 'data-role="share-result"' in main
    assert re.search(r'<h1 class="h4 mb-0 fw-bold" data-role="share-state" data-state="failed">담지 못했어요</h1>', main)
    assert re.search(r'<p class="sd-line" data-role="share-error">공유 시트로 왔는데', main)
    assert 'data-role="share-raw"' in main and 'data-role="share-src"' not in main and 'data-role="share-stages"' not in main
    assert main.count('sd-btn"') == 2
    assert re.search(r'<a class="btn btn-primary sd-btn" href="/seller/collect/history" data-role="btn-list">목록 보기</a>', main)
    assert re.search(r'<a class="btn btn-ghost sd-btn" href="/seller/guide/iphone/use" data-role="btn-more">하나 더 담기</a>', main)
    assert "None" not in _text(main)


def test_share_result_admin_still_sees_route_and_stages(item):
    r = _client(role="admin").get(_paths(item)["share-failed"])
    main = _main(r.get_data(as_text=True))
    assert 'data-role="share-src">경로: 공유 시트<' in main
    assert re.search(r'<details class="sd-stages" data-role="share-stages" open>', main) and 'data-stage="recv" data-ok="no"' in main


def test_share_saved_carries_the_register_flow(item):
    main = _main(_get(item, "share-saved"))
    assert re.search(r'data-role="share-state" data-state="duplicate">이미 담은 상품이에요</h1>', main)
    assert 'data-role="share-title">원목 2인용 책상</p>' in main
    assert re.search(r'<fieldset class="m5-markets" id="m5Markets" data-role="m5-markets">', main)
    assert 'name="m5-market"' in main and 'data-role="m5-coupang-preview"' in main and 'id="m5CpLoad"' in main
    assert f'data-item="{item}"' in main or item in main
    # 등록 흐름이 있으면 「목록 보기」는 보조 단추다(채운 단추는 등록 흐름의 것)
    assert re.search(r'<a class="btn btn-ghost sd-btn" href="/seller/collect/history" data-role="btn-list">', main)
    assert main.count('sd-btn"') == 2


def test_m5_screen_keeps_cover_jumps_flow_and_list_button(item):
    main = _main(_get(item, "m5"))
    assert 'data-role="m5-screen"' in main and '<header class="bridge-cover edit-cover">' in main
    assert '<h1 data-role="m5-page">등록하기</h1>' in main and '<div class="edit-kicker">상품 관리</div>' in main
    assert re.search(r'<nav class="edit-jumps" aria-label="등록 단계 바로가기">\s*<a href="#m5Markets">마켓 선택 ↓</a>\s*'
                     r'<a href="#m5Check">사전검증 ↓</a>', main)
    assert "document.querySelector('.edit-jumps').addEventListener('click'" in main and "location.replace(link.hash)" in main
    assert 'id="m5Markets"' in main and 'id="m5Check"' in main and 'name="m5-market"' in main
    assert re.search(r'<a class="btn btn-ghost sd-btn" href="/seller/collect/history" data-role="btn-list">목록 보기</a>', main)
    # 없는 상품은 공유 결과 화면으로 「찾을 수 없어요」 — 그 화면도 콘솔 틀이다
    r = _client().get("/seller/m/item/no-such-item")
    missing = r.get_data(as_text=True)
    assert r.status_code == 404 and 'data-testid="seller-sidebar"' in missing and "navbar-dark" not in missing
    assert "이 상품을 찾을 수 없어요 — 목록에서 다시 골라 주세요." in _main(missing)


def test_naver_category_keeps_search_pick_and_save(item):
    c = _client()
    main = _main(c.get(_paths(item)["naver-category"]).get_data(as_text=True))
    assert '<div class="ncp mx-auto" data-role="naver-category-pick">' in main
    head = main[main.index('class="ch-head'):][:400]
    assert '<div class="console-kpi-label mb-1">스마트스토어</div>' in head and '<h1 class="h4 mb-0 fw-bold">네이버 카테고리 지정</h1>' in head
    assert 'data-role="ncp-title">원목 2인용 책상</p>' in main and 'data-role="ncp-current"' in main
    assert re.search(r'<form method="post" data-role="ncp-candidates">', main) and 'data-role="ncp-save-candidate"' in main
    assert re.search(r'<form method="get" class="ncp-search" role="search">\s*<input type="search" name="q" value="책상"', main)
    assert re.search(r'<form method="post" data-role="ncp-results">', main) and 'data-role="ncp-save"' in main
    assert main.count('name="category_id"') == 6 and 'data-role="ncp-no-tree"' not in main
    assert re.findall(r'<a class="ncp-chip" href="\?q=([^"]+)">', main)                      # 상품명 낱말로 바로 찾기
    assert f'<a class="ncp-back" href="/seller/m/item/{item}" data-role="ncp-back">' in main
    saved = c.post(f"/seller/collect/{item}/naver-category", data={"category_id": "50000810"})
    body = _main(saved.get_data(as_text=True))
    assert saved.status_code == 200 and re.search(r'<p class="ncp-msg is-ok" data-role="ncp-msg">저장했어요 — [^<]*책상</p>', body)
    assert "지금: <b>가구/인테리어 &gt; 서재/사무용가구 &gt; 책상</b>" in body
    bad = _main(c.post(f"/seller/collect/{item}/naver-category", data={"category_id": "1"}).get_data(as_text=True))
    assert re.search(r'<p class="ncp-msg is-bad" data-role="ncp-err">1는 네이버 목록에 없어요.</p>', bad)


# ── 3. 「이 마켓은 아직 준비 중」은 판매수수료율이 없는 마켓에만 ──────────────────────────────
_RATE_ENVS = ("MARKET_COMMISSION_PCT_SMARTSTORE", "MARKET_COMMISSION_PCT_ELEVENST", "MARKET_COMMISSION_PCT_SHOPIFY",
              "MARKET_COMMISSION_PCT_WOOCOMMERCE")


def _market_rows(main):
    rows = {}
    for code, body in re.findall(r'<label class="m5-mk[^"]*" data-market="([^"]+)">(.*?)</label>', main, re.S):
        rows[code] = {"not_ready": 'data-role="m5-market-not-ready"' in body, "disabled": " disabled" in body.split(">", 1)[0],
                      "connect": re.search(r'data-role="m5-unconnected" href="([^"]+)"', body)}
    return rows


def test_markets_with_a_known_rate_are_never_called_not_ready(item, monkeypatch):
    """마켓 연결 화면에서 연결할 수 있는 다섯 마켓 — 수수료율이 정해져 있으면(운영 상태) 「준비 중」이 아니다."""
    for env in _RATE_ENVS:
        monkeypatch.setenv(env, "6")
    for name in ("share-saved", "m5"):
        main = _main(_get(item, name))
        rows = _market_rows(main)
        assert set(rows) == {"coupang", "smartstore", "elevenst", "shopify", "woocommerce"}, (name, sorted(rows))
        assert "아직 준비 중" not in _text(main.split("<script", 1)[0]), name
        for code, row in rows.items():
            assert not row["not_ready"] and not row["disabled"], (name, code)
            assert row["connect"] and row["connect"].group(1) == f"/seller/markets/connect/{code}", (name, code)


def test_only_markets_without_a_rate_are_locked_as_not_ready(item, monkeypatch):
    """오너 11-25 ④ 그대로: 판매수수료율을 모르는 마켓은 고를 수 없고 「이 마켓은 아직 준비 중」이라고만 말한다.
    실측값이 있는 쿠팡과, 수수료율을 넣어 준 마켓은 열려 있다 — 등록 관문과 같은 함수(`commission_pct`)로 판정한다."""
    from src.price import commission_pct
    for env in _RATE_ENVS:
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setenv("MARKET_COMMISSION_PCT_SMARTSTORE", "5.85")
    rows = _market_rows(_main(_get(item, "share-saved")))
    for code, row in rows.items():
        unknown = commission_pct(code)[0] is None
        assert row["not_ready"] is unknown and row["disabled"] is unknown, (code, row)
    assert not rows["coupang"]["not_ready"] and not rows["smartstore"]["not_ready"]
    assert rows["woocommerce"]["not_ready"] and rows["elevenst"]["not_ready"]
    main = _main(_get(item, "share-saved"))
    assert 'data-role="m5-market-not-ready">이 마켓은 아직 준비 중</span>' in main
    assert "MARKET_COMMISSION" not in main                                  # 설정 이름은 판매자 화면에 없다


# ── 4. CSS: 템플릿 안 <style>을 app.css 로 — 클래스마다 규칙, 새 규칙은 토큰만 ────────────────
def _own_classes(name):
    src = re.sub(r"{#.*?#}", "", _tpl(name), flags=re.S)
    used = set()
    for group in re.findall(r'class="([^"]*)"', src):
        used.update(re.findall(r"(?<![\w-])[a-z][\w-]*", re.sub(r"{{.*?}}|{%.*?%}", lambda m: " ".join(re.findall(r"'([\w -]+)'", m.group(0))), group)))
    return used - {"if", "else", "and", "or", "not", "is", "defined"}


def test_every_class_in_the_three_templates_has_a_rule():
    css = "\n".join(_css(p) for p in ("src/static/app.css", "src/static/m_shell.css", "src/seller_console/static/console.css",
                                      "src/seller_console/static/seller.css",
                                      "src/static/vendor/bootstrap-5.3.3/bootstrap.min.css"))
    for name in SCREENS:
        used = _own_classes(name)
        assert used, name
        for cls in sorted(used):
            assert re.search(r"\." + re.escape(cls) + r"(?![\w-])", css), (name, cls)


def test_moved_rules_use_tokens_and_keep_the_house_rules():
    css = _css()
    block = css.split("/* 7차 손질 — 폰 공유로 담은 결과", 1)[1].split("\n\n", 1)[0]
    for cls in ("share-done", "sd-result", "sd-title", "sd-line", "sd-note", "sd-raw", "sd-oldver", "sd-reinstall", "sd-src",
                "sd-stages", "sd-st-mark", "sd-st-detail", "sd-btns", "sd-btn", "ncp", "ncp-title", "ncp-now", "ncp-msg",
                "ncp-search", "ncp-words", "ncp-chip", "ncp-list", "ncp-back"):
        assert re.search(r"\." + re.escape(cls) + r"(?![\w-])", block), cls
    for banned in ("border-radius: 50%", "clip-path", "polygon(", "var(--line)", "tabular-nums", "!important",
                   "position: fixed", "transition"):
        assert banned not in block, banned
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", block) and not re.search(r"\d(?:px)\b", block)
    # 누르는 것은 44px 이상(토큰)
    for sel in (".sd-reinstall", ".sd-stages summary", ".ncp-chip", ".ncp-back", ".ncp-search .form-control, .ncp-search .btn"):
        rule = re.search(r"(?m)^" + re.escape(sel) + r" \{([^}]*)\}", block).group(1)
        assert "min-height: var(--touch-min)" in rule, sel
    assert re.search(r"(?m)^\.sd-btn \{[^}]*min-height: calc\(var\(--touch-min\) \+ var\(--space-3\)\)", block)
    assert re.search(r"(?m)^\.ncp-list label \{[^}]*min-height: var\(--space-7\)", block)
    assert re.search(r"--touch-min:\s*44px", css)
    # 옮긴 자리는 폰 등록 화면 규칙 옆이다(파일 끝에 덧붙이지 않았다)
    assert css.index(".m5-connect {") < css.index("/* 7차 손질 — 폰 공유로 담은 결과") < css.index(".mc-phone-hint {")
