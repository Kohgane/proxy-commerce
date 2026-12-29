"""영어 3단계 — 수집으로 들어오는 세 화면: 북마클릿 받는 화면(/seller/collect/receiver) · 북마클릿 수집 결과(/seller/collect/quick) ·
고가수집기 설치(/seller/extension).

가드(`test_i18n_screen_guard.py`)는 씨앗 한 가지 상태로 한글이 없는지만 잰다. 여기서는 화면마다 그릴 수 있는 상태를 하나씩 본다 —
수집 완료 · 이미 수집함 · 일부만 담김 · 이번 달 한도 · 못 읽음 · 받은 것 없음 · 로그인 안 됨 · 확장 설치 전/설치 뒤.
사유 한 줄은 **화면에 낼 때** 옮긴다(만든 값은 한국어 그대로). 같은 JSON 주소를 한국어 화면이 부르면 한국어 그대로다.
바깥으로 나가는 호출은 씨앗이 전부 막는다. 그린 응답과 템플릿 · 사전 파일만 읽는다.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from src.seller_console import i18n, i18n_screens
from tests import _i18n_guard as G
from tests import _i18n_seeds as seeds
from tests import _pw
from tests._i18n_seeds import URL_SENTINEL
from tests.test_i18n_screen_guard import _EN_MARKS, _client, check_english_screen

SRC = Path(__file__).resolve().parents[1] / "src"
TPL = SRC / "seller_console" / "templates"
LOCALE = SRC / "seller_console" / "locale" / "en"
RECV, QUICK, EXT = "seller_console.collect_receiver", "seller_console.collect_quick", "seller_console.extension_install"
RECV_PATH, QUICK_PATH, EXT_PATH, SAVE = "/seller/collect/receiver", "/seller/collect/quick", "/seller/extension", "/seller/collect/receive"
TEMPLATES = {RECV: "collect_receiver.html", QUICK: "collect_quick_result.html", EXT: "extension_install.html"}
SHOP = "https://shop.example"
HANGUL = re.compile(r"[\u3131-\u318E\uAC00-\uD7A3]")
USER = {"user_id": "u1", "user_email": "demo@goga.kr"}
LIMIT_KO = "이번 달 Free 한도(수집 30개)를 다 썼어요 — Plus로 올리거나 다음 달 1일에 풀려요"
LIMIT_EN = ("You have used this month’s Free limit (30 collected products) — upgrade to Plus, "
            "or wait until it resets on the 1st of next month")


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    from src.order_webhook import app as flask_app
    flask_app.config["TESTING"] = True
    return flask_app


@pytest.fixture
def stub(app, monkeypatch):
    """페이지 읽기 · 번역 · 저장소를 심은 값으로 바꾼다(바깥 호출 0) — 주소의 낱말이 갈래를 고른다."""
    seeds.stub_collect_entry(monkeypatch)


def _main(html: str) -> str:
    return re.search(r"<main\b.*?</main>", html, re.S).group(0)


def _text(html: str) -> str:
    body = re.sub(r"<(script|style)\b.*?</\1>", " ", _main(html), flags=re.S)
    return " ".join(re.sub(r"<[^>]+>", " ", body).split())


def _get(app, lang, path, **kw):
    r = _client(app, lang, session=USER).get(path, **kw)
    return r, r.get_data(as_text=True)


# ── 등록 · 사전 ───────────────────────────────────────────────────────────────
def test_three_screens_are_registered_english():
    english = i18n_screens.english_screens()
    assert {RECV, QUICK, EXT} <= set(english)
    recv, quick, ext = (i18n_screens.entry(ep) for ep in (RECV, QUICK, EXT))
    assert recv["catalogs"][0] == "collect_receiver" and recv["apis"] == (SAVE,) and recv["no_data"]
    assert quick["catalogs"][:2] == ("collect_quick_result", "collect_receiver") and not quick["no_data"] and QUICK in seeds.SEEDS
    assert ext["catalogs"][0] == "extension_install" and ext["no_data"] and not ext["apis"]
    assert all(e["islands"] == 0 and not e["scripts"] for e in (recv, quick, ext))
    # 받는 화면만 브라우저 사전을 쓴다(개수 문장 둘을 ktn으로 센다) — 나머지 둘은 서버가 그릴 때 옮긴다
    assert {"collect_quick_result", "extension_install"} <= i18n.SERVER_ONLY_CATALOGS
    assert "collect_receiver" not in i18n.SERVER_ONLY_CATALOGS
    merged = i18n.js_dictionary()
    assert merged["이미지 {n}장"] == {"one": "{n} image", "other": "{n} images"}
    assert merged["리뷰 {n}개"] == {"one": "{n} review", "other": "{n} reviews"}
    assert "5) 압축 푼 폴더 불러오기" not in merged and "북마클릿 다시 보기" not in merged


_TX = re.compile(r"""\btxn?\(\s*(?:'((?:[^'\\\n]|\\.)*)'|"((?:[^"\\\n]|\\.)*)")\s*(?:,\s*_ctx\s*=\s*'([^']*)')?""")
_KT = re.compile(r"""\bktn?\(\s*'((?:[^'\\\n]|\\.)*)'""")


@pytest.mark.parametrize("endpoint", [RECV, QUICK, EXT])
def test_every_sentence_in_the_template_is_in_the_catalogs(endpoint):
    """템플릿이 부르는 문장(tx · ktn)은 전부 그 화면의 사전에 있다 — 빠진 문장은 영어 화면에 한국어로 남는다."""
    text = (TPL / TEMPLATES[endpoint]).read_text(encoding="utf-8")
    names = i18n_screens.catalogs(endpoint) + [i18n.SHELL_CATALOG]
    keys = [(m.group(1) if m.group(1) is not None else m.group(2), m.group(3)) for m in _TX.finditer(text)]
    keys += [(m.group(1), None) for m in _KT.finditer(text)]
    assert len(keys) >= 5, keys
    missing = [k for k, ctx in keys if not i18n.lookup(k, names, ctx)]
    assert not missing, missing
    # 짧은 낱말은 자리(ctx)가 적힌 열쇠로만 찾는다 — 다른 화면의 「원문」과 섞이지 않는다
    if endpoint == RECV:
        assert ("원문", "collected without translation") in keys
        assert "원문" not in json.loads((LOCALE / "collect_receiver.json").read_text(encoding="utf-8"))


def test_english_copy_follows_the_style_rules():
    """느낌표 없음 · 용어집 표기(gogabridj · Goga Collector · Collected products) · 단추와 그 결과 문장이 같은 말."""
    cats = {n: json.loads((LOCALE / f"{n}.json").read_text(encoding="utf-8"))
            for n in ("collect_receiver", "collect_quick_result", "extension_install")}
    values = []
    for cat in cats.values():
        for val in cat.values():
            values += [val] if isinstance(val, str) else [val[k] for k in ("en", "one", "other") if k in val]
    assert not [v for v in values if "!" in v], "영어 문장에 느낌표"
    assert not [v for v in values if re.search(r"Gogabridge|GogaBridge|Goga Bridge|Goga collector|Kohgane", v)]
    assert not [v for v in values if "collection history" in v.lower()], "「수집 이력」은 메뉴 이름(Collected products)으로 적는다"
    ext = cats["extension_install"]
    assert ext["주소 복사하기"] == "Copy address" and ext["주소를 복사했어요. 크롬 주소창에 붙여넣고 엔터!"].startswith("Address copied.")
    assert ext["고가수집기 다운로드"] == ext["1) 고가수집기 받기"][3:] == "Download Goga Collector"
    assert cats["collect_receiver"]["수집 완료!"] == cats["collect_quick_result"]["수집 완료"] == "Collected"


# ── 북마클릿 받는 화면 ────────────────────────────────────────────────────────
def test_receiver_draws_every_state_in_english(app):
    """수집 중(서버가 그린다) · 수집 완료 · 어려운 페이지 · 로그인 필요 · 8초 동안 아무것도 안 옴 — 뒤의 넷은 스크립트가 그린다."""
    r, html = _get(app, "en", RECV_PATH)
    assert r.status_code == 200 and check_english_screen(html, i18n_screens.entry(RECV), []) == []
    assert _text(html) .startswith("Collecting the product… One moment. Getting the images, description and reviews.")
    for line in (
            "meta.push(ktn('이미지 {n}장', d.image_count));", "meta.push(ktn('리뷰 {n}개', d.review_count));",
            "meta.push(d.translated ? 'Korean translation included' : 'Original text');",
            '<h1 class="h5 mb-1">Collected</h1>',
            "You can review and edit it under <strong>Collected products</strong> in your account.",
            'href="/seller/collect/history">View in Collected products</a>', ">Edit now</a>",
            '<h1 class="h5 mb-2">This page is hard to collect automatically</h1>',
            "(msg || 'Could not read the product details.')", 'href="/seller/collect">Add it manually</a>',
            '<h1 class="h5 mb-2">Log in to gogabridj first</h1>',
            "After you log in, click the bookmarklet on the product page again and the product is collected right away.",
            'href="/auth/login?next=/seller/collect/history">Log in</a>',
            "showError('Something went wrong while saving: ' + e.message);",
            "showError('Open a product page and click the bookmarklet (Goga Collector) to run it.');"):
        assert line in html, line
    assert html.count(">Close window</button>") == 3
    # 수집한 제목은 데이터다 — 옮기지 않고, 한글이면 lang="ko" data-i18n-data 를 붙인다
    assert "'<div class=\"fw-semibold text-truncate mb-1\"' + koData + '>' + (d.title || '') + '</div>' +" in html


def test_receiver_korean_mode_is_the_old_page(app):
    r, html = _get(app, "ko", RECV_PATH)
    assert r.status_code == 200 and not [m for m in _EN_MARKS if m in html]
    for line in (
            "  if (d.image_count) meta.push('이미지 ' + d.image_count + '장');\n", "  if (d.review_count) meta.push('리뷰 ' + d.review_count + '개');\n",
            "  meta.push(d.translated ? '한국어 번역 포함' : '원문');",
            "'<h1 class=\"h5 mb-1\">수집 완료!</h1>' +",
            "'<div class=\"fw-semibold text-truncate mb-1\">' + (d.title || '') + '</div>' +",
            "showError('저장 중 오류가 발생했습니다: ' + e.message);",
            "showError('상품 페이지에서 북마클릿(고가수집기)을 눌러 실행해주세요.');"):
        assert line in html.replace("\r\n", "\n"), line
    assert "ktn(" not in _main(html) and "koData" not in html and "String.fromCharCode" not in _main(html)


_SAVES = [
    ({}, 400, "올바른 상품 URL이 아닙니다.", "That is not a valid product URL."),
    ({"url": f"{SHOP}/p/1"}, 200, "상품 정보를 읽지 못했습니다. 상품 상세 페이지인지 확인하세요.",
     "Could not read the product details. Check that it is a product detail page."),
    ({"url": f"{SHOP}/limit/1", "title": "x"}, 402, LIMIT_KO, LIMIT_EN),
    ({"url": f"{SHOP}/broken/1", "title": "x"}, 200, "수집은 됐지만 이력 저장에 실패했습니다.",
     "The product was collected, but saving it to Collected products failed."),
]


@pytest.mark.parametrize("body,status,ko,en", _SAVES)
def test_save_reason_follows_the_calling_screen(app, stub, body, status, ko, en):
    """저장 주소의 사유 한 줄 — 영어 받는 화면이 부르면 영어, 그 밖(한국어 모드 · 한국어 화면 · 확장처럼 부른 화면이 없는 호출)은 그대로."""
    def call(lang, referer):
        headers = {"Referer": referer} if referer else {}
        r = _client(app, lang, session=USER).post(SAVE, json=body, headers=headers)
        return r.status_code, r.get_json()
    assert call("en", RECV_PATH) == (status, dict(call("ko", RECV_PATH)[1], error=en))
    for lang, referer in (("ko", RECV_PATH), ("en", "/seller/collect/history"), ("en", ""), ("en", "https://evil.example" + RECV_PATH)):
        code, payload = call(lang, referer)
        assert (code, payload["error"], payload["ok"]) == (status, ko, False), (lang, referer)


def test_save_success_keeps_the_collected_title(app, stub):
    """수집됨 — 사람용 문장은 없다(화면이 제 말로 적는다). 제목은 데이터라 한글 그대로 돌아온다."""
    body = {"url": f"{SHOP}/full/1", "title": "가져온 한글 제목", "images": [f"{SHOP}/a.jpg", f"{SHOP}/b.jpg"], "translate": False}
    out = {lang: _client(app, lang, session=USER).post(SAVE, json=body, headers={"Referer": RECV_PATH}).get_json() for lang in ("en", "ko")}
    assert out["en"] == out["ko"] == {
        "ok": True, "id": "c-1", "title": "가져온 한글 제목", "image_count": 2, "review_count": 0, "translated": False,
        "history_url": "/seller/collect/history", "edit_url": "/seller/collect/preview/c-1"}


def test_save_when_not_logged_in(app, stub, monkeypatch):
    """로그인 안 됨 — 401. 화면은 이 문장 대신 제 로그인 안내를 그리지만, 답의 한 줄도 부른 화면의 언어다."""
    from src.seller_console import views
    monkeypatch.setattr(views, "_check_auth", lambda: False)
    for lang, want in (("en", "Log in to continue."), ("ko", "로그인이 필요합니다.")):
        r = _client(app, lang).post(SAVE, json={"url": f"{SHOP}/full/1"}, headers={"Referer": RECV_PATH})
        assert r.status_code == 401 and r.get_json() == {"ok": False, "error": want}
    # 받는 화면 자체는 로그인 없이도 열린다(로그인 화면으로 튕기지 않는다) — 영어 모드면 영어로
    r = _client(app, "en").get(RECV_PATH)
    assert r.status_code == 200 and "Log in to gogabridj first" in r.get_data(as_text=True)


# ── 북마클릿 수집 결과 ────────────────────────────────────────────────────────
_RESULTS = [
    ("full", 200, "수집 완료", "수집 이력에 저장했어요. 내 계정의 ‘수집 이력’에서 확인·편집할 수 있습니다.",
     "Collected", "Saved to your collected products. You can review and edit it under ‘Collected products’ in your account."),
    ("dup", 200, "수집 완료", "이미 담은 상품이에요. ‘수집한 상품’에서 볼 수 있어요.",
     "Collected", "You already saved this product. You can find it under ‘Collected products’."),
    ("limit", 200, "이번 달 수집 한도에 닿았어요", LIMIT_KO, "You reached this month’s collection limit", LIMIT_EN),
    ("broken", 200, "자동 수집이 어려운 페이지예요", "수집은 됐지만 이력 저장에 실패했습니다. 다시 시도해주세요.",
     "This page is hard to collect automatically", "The product was collected, but saving it failed. Try again."),
    ("p", 200, "자동 수집이 어려운 페이지예요",
     "이 링크에서는 상품 정보를 읽지 못했어요. 상품 상세 화면인지 확인해 주세요. 테무·아마존 같은 곳은 컴퓨터의 고가수집기로 담으면 잘 돼요.",
     "This page is hard to collect automatically",
     "Could not read product details from this link. Check that it is a product detail screen. "
     "Sites like Temu and Amazon work well with Goga Collector on your computer."),
]


@pytest.mark.parametrize("word,status,ko_head,ko_msg,en_head,en_msg", _RESULTS)
def test_quick_result_states(app, stub, word, status, ko_head, ko_msg, en_head, en_msg):
    url = f"{SHOP}/{word}/1"
    r, html = _get(app, "en", f"{QUICK_PATH}?u={url}")
    assert r.status_code == status and check_english_screen(html, i18n_screens.entry(QUICK), []) == []
    assert f'<h1 class="h5 mb-2">{en_head}</h1>' in html and f'<p class="text-muted small mb-3">{en_msg}</p>' in html
    text = _text(html)
    if word in ("full", "dup"):
        assert f"{url} View collected products Back to the bookmarklet On sites that require login" in text
    else:
        assert f"{url} Add it manually Back to the bookmarklet Collected products On sites that require login" in text
    assert ("View plans" in text) == (word == "limit") == ('data-role="billing-link"' in html)
    assert '<a href="/seller/markets/guide">Setup guide →</a>' in html
    r, html = _get(app, "ko", f"{QUICK_PATH}?u={url}")
    assert r.status_code == status and not [m for m in _EN_MARKS if m in html]
    assert f'<h1 class="h5 mb-2">{ko_head}</h1>' in html and f'<p class="text-muted small mb-3">{ko_msg}</p>' in html
    assert ("<strong>크롬 확장(고가수집기)</strong>을\n        쓰면 브라우저 화면 그대로 수집됩니다. "
            '<a href="/seller/markets/guide">설치 가이드 →</a>') in html.replace("\r\n", "\n")


def test_quick_result_without_a_link(app, stub):
    """받은 것이 상품 주소가 아니다 — 400, 주소 줄과 「직접 입력」 단추 없이 안내만."""
    r, html = _get(app, "en", f"{QUICK_PATH}?u=not-a-link")
    assert r.status_code == 400 and check_english_screen(html, i18n_screens.entry(QUICK), []) == []
    text = _text(html)
    assert text.startswith("This page is hard to collect automatically That is not a product link. "
                           "Paste the link from a product detail screen. Back to the bookmarklet Collected products")
    assert "Add it manually" not in text
    r, html = _get(app, "ko", QUICK_PATH)
    assert r.status_code == 400 and "상품 링크가 아니에요. 상품 상세 화면의 링크를 붙여 넣어 주세요." in html


def test_quick_result_partial_from_shared_text(app, stub, monkeypatch):
    """일부만 담김 — 페이지는 못 읽었지만 공유한 글의 제목으로 초안을 세운 경우. 무엇이 비었는지 말하는 한 줄도 영어로."""
    from src.collectors import share_collect, share_text
    real = share_text.parse_share_text
    monkeypatch.setattr(share_text, "parse_share_text", lambda raw: dict(real(raw), title="Nice shoes"))
    gap = share_text._GAP_MESSAGE["id_without_price"]
    monkeypatch.setattr(share_collect, "collect_from_share_text",
                        lambda *a, **k: {"ok": True, "item_id": "c-9", "resolve_gap": "id_without_price", "message": gap})
    r, html = _get(app, "en", f"{QUICK_PATH}?text=Nice+shoes+{SHOP}/p/2")
    assert r.status_code == 200 and check_english_screen(html, i18n_screens.entry(QUICK), []) == []
    assert '<h1 class="h5 mb-2">Collected</h1>' in html and "KO · " not in _main(html)
    en = re.search(r'<p class="text-muted small mb-3">(.*?)</p>', html, re.S).group(1)
    assert en and en == i18n.lookup(gap, i18n_screens.catalogs(QUICK)) and not HANGUL.search(en)
    r, html = _get(app, "ko", f"{QUICK_PATH}?text=Nice+shoes+{SHOP}/p/2")
    assert f'<p class="text-muted small mb-3">{gap}</p>' in html


def test_quick_result_unknown_reason_is_marked_not_invented(app, stub, monkeypatch):
    """사전에도 틀에도 없는 사유 — 지어내지 않는다. 한국어 그대로 두고 「KO · 」를 붙여 놓친 문장으로 센다."""
    from src.seller_console import views
    odd = "처음 보는 사유 문장입니다"
    monkeypatch.setattr(views, "_quick_collect", lambda url, **k: {"ok": False, "item_id": None, "status": 200, "message": odd})
    r, html = _get(app, "en", f"{QUICK_PATH}?u={SHOP}/p/1")
    assert f'<p class="text-muted small mb-3">KO · {odd}</p>' in html
    assert i18n.message_misses().get((QUICK, odd), 0) >= 1
    r, html = _get(app, "ko", f"{QUICK_PATH}?u={SHOP}/p/1")
    assert f'<p class="text-muted small mb-3">{odd}</p>' in html


def test_quick_result_link_is_data(app, stub):
    """상품 주소는 데이터다 — 한글이 든 주소도 그대로 보이고, 영어 화면에서는 lang="ko" data-i18n-data 가 붙는다(섬이 아니다)."""
    plan = seeds.SEEDS[QUICK](app, pytest.MonkeyPatch())
    url = f"{SHOP}/p/{URL_SENTINEL}"
    r, html = _get(app, "en", plan["path"])
    assert check_english_screen(html, i18n_screens.entry(QUICK), plan["sentinels"]) == []
    assert f'<div class="small text-muted text-truncate mb-3" lang="ko" data-i18n-data title="{url}">{url}</div>' in html
    w = G.walk(html, plan["sentinels"])
    assert w.islands == 0 and w.data_marks == 1
    r, html = _get(app, "ko", plan["path"])
    assert f'<div class="small text-muted text-truncate mb-3" title="{url}">{url}</div>' in html
    r, html = _get(app, "en", f"{QUICK_PATH}?u={SHOP}/p/1")
    assert f'<div class="small text-muted text-truncate mb-3" title="{SHOP}/p/1">{SHOP}/p/1</div>' in html


def test_quick_result_when_not_logged_in(app, stub, monkeypatch):
    from src.seller_console import views
    monkeypatch.setattr(views, "_check_auth", lambda: False)
    for lang in ("en", "ko"):
        r = _client(app, lang).get(f"{QUICK_PATH}?u={SHOP}/full/1")
        assert r.status_code == 302 and "/auth/login?next=" in r.headers["Location"]


def test_quick_json_call_still_follows_the_caller(app, stub):
    """같은 주소를 `?fmt=json`으로 부르는 것은 화면이 아니라 JSON 호출이다 — 이 화면이 영어로 등록돼도 부른 화면의 언어 그대로다.

    폰 홈(영어 화면)이 부르면 영어, 한국어 화면(수집한 상품) · 폰 홈의 한국어 칸 · 부른 화면이 없는 호출은 한국어."""
    path = f"{QUICK_PATH}?fmt=json&u={SHOP}/p/1"
    ko = "이 링크에서는 상품 정보를 읽지 못했어요. 상품 상세 화면인지 확인해 주세요. 테무·아마존 같은 곳은 컴퓨터의 고가수집기로 담으면 잘 돼요."

    def said(lang, referer):
        r = _client(app, lang, session=USER).get(path, headers={"Referer": referer} if referer else {})
        return r.get_json()["message"]
    assert said("en", "/seller/m").startswith("Could not read product details from this link.")
    for referer in ("/seller/collect/history", "/seller/m?tab=orders", "", QUICK_PATH, "https://evil.example/seller/m"):
        assert said("en", referer) == ko, referer
    assert said("ko", "/seller/m") == ko
    # 값 없이 연 화면은 부른 곳과 상관없이 제 등록(영어)이다
    r = _client(app, "en", session=USER).get(f"{QUICK_PATH}?u={SHOP}/p/1", headers={"Referer": "/seller/collect/history"})
    assert "This page is hard to collect automatically" in r.get_data(as_text=True)


# ── 고가수집기 설치 ───────────────────────────────────────────────────────────
STEP_TITLES = ["1) Download Goga Collector", "2) Unzip the file", "3) Open the Extensions page", "4) Turn on ‘Developer mode’",
               "5) Load the unzipped folder", "6) Enter the connection key once", "7) All set"]


def test_extension_page_is_english_and_names_chrome_ui_as_chrome_does(app):
    r, html = _get(app, "en", EXT_PATH)
    assert r.status_code == 200 and check_english_screen(html, i18n_screens.entry(EXT), []) == []
    version = re.search(r'<span data-role="zip-name">kgp-ext-([0-9.]+)\.zip</span>', html).group(1)
    for line in (
            # 폰에서 연 안내
            '<h1 class="h4">Collect on your phone</h1>', '<h2 class="h5">Collect on iPhone</h2>',
            '<a class="btn btn-ghost" href="/seller/guide/iphone">iPhone shortcut setup guide</a>',
            '<a class="btn btn-ghost" href="/seller/manual-collect">If sharing does not work, collect by product link</a>',
            # 새 버전으로 바꾸기
            "<summary>Update to the new version</summary>", f"Latest extension version <strong>{version}</strong>",
            f'Download the latest extension (<span data-role="zip-name">kgp-ext-{version}.zip</span>)</a>',
            "<li>On <code>chrome://extensions</code>, click <b>Reload (↻)</b> on Goga Collector",
            "<b>click Remove, then load the new folder again with ‘Load unpacked’</b>",
            # 처음 설치
            "<summary>First-time install</summary>", ">← Back</button>", ">Next →</button>",
            f"(<b>kgp-ext-{version}.zip</b>)",
            "switch <b>‘Developer mode’</b> to <b>on</b>.", "At the top left, click <b>‘Load unpacked’</b>",
            "paste it into the extension’s <b>Options</b>.",
            "data-bs-title='Right-click the extension icon → Options → paste the server address and the connection key. The server address is already filled in.'>?</span>",
            "`Setup step ${cur + 1} / ${STEPS.length}`",
            'pcToast("Address copied. Paste it into the Chrome address bar and press Enter.", "success")',
            'pcToast("Could not copy. Type the address yourself: " + btn.value, "warning")',
            "the connection key is saved in the extension’s <b>Options</b>."):
        assert line in html, line
    assert re.findall(r'title: "([^"]+)"', html) == STEP_TITLES
    assert re.findall(r'label: "([^"]+)"', html) == [
        "Download Goga Collector", "Unzipped · Next", "Copy address", "Turned on · Next", "Installed · Next", "Create a connection key",
        "Go collect products"]
    # 화면 그림은 없다 — 한국어 크롬 화면을 영어인 것처럼 보여 주는 자리가 없다
    assert "<img" not in _main(html) and "<figure" not in _main(html)
    # 크롬의 한국어 메뉴 이름을 영어로 지어내지 않았다
    assert not re.search(r"Load (?:the )?(?:unzipped|decompressed|extracted) extension|Developer Mode|developer mode’", html)


def test_extension_page_korean_mode_is_the_old_page(app):
    r, html = _get(app, "ko", EXT_PATH)
    html = html.replace("\r\n", "\n")
    assert r.status_code == 200 and not [m for m in _EN_MARKS if m in html]
    version = re.search(r'<span data-role="zip-name">kgp-ext-([0-9.]+)\.zip</span>', html).group(1)
    for line in (
            f'        최신 확장 내려받기(<span data-role="zip-name">kgp-ext-{version}.zip</span>)</a>',
            "<li><code>chrome://extensions</code>에서 고가수집기 <b>새로고침(↻)</b> — 열려 있던 쇼핑몰 탭도 새로고침</li>",
            f'    body: "먼저 <b>고가수집기</b> 파일을 내려받아요(<b>kgp-ext-{version}.zip</b>). 받은 파일은 <b>압축을 풀어</b> 두세요.",',
            '    body: "왼쪽 위 <b>‘압축해제된 확장 프로그램 로드’</b>를 누르고, 방금 <b>압축 푼 폴더</b>를 고르세요. " +\n'
            '          "‘고가수집기’가 목록에 뜨면 설치 완료예요.",',
            "data-bs-title='확장 아이콘을 오른쪽 클릭 → 옵션 → 서버 주소와 연결 키를 붙여넣기. 서버 주소는 자동으로 채워져 있어요.'>?</span>\",",
            "      버튼이 안 보이면: ① 확장이 <b>켜져 있는지</b> ② 확장 관리 화면에서 <b>새로고침(↻)</b>\n"
            "      ③ 지정 소싱처의 상품/목록 페이지인지 ④ 확장 <b>옵션</b>에 연결 키가 들어갔는지 확인하세요.\n",
            "textContent = `설치 단계 ${cur + 1} / ${STEPS.length}`;",
            'pcToast("주소를 복사했어요. 크롬 주소창에 붙여넣고 엔터!", "success")',
            'pcToast("복사가 안 됐어요. 주소를 직접 입력해 주세요: " + btn.value, "warning")'):
        assert line in html, line


def test_menu_no_longer_marks_the_install_screen_as_korean(app):
    """메뉴의 「Install Goga Collector」는 영어 화면으로 간다 — 작은 KO 표가 없다. 북마클릿 안내(한국 절차)는 그대로 KO."""
    _r, html = _get(app, "en", "/seller/dashboard")
    link = re.search(r'<a class="console-nav-link[^"]*" href="/seller/extension".*?</a>', html, re.S).group(0)
    assert "Install Goga Collector" in link and "kgp-nav-ko" not in link


# ── 실제 브라우저 — 상태마다 그려서 넘침 · 겹침 · 터치 영역을 잰다 ─────────────
def _serve(app, lang, hits):
    """브라우저 요청을 전부 테스트 클라이언트가 답한다 — 소켓도 바깥 호출도 없다."""
    from urllib.parse import urlsplit

    def handler(route):
        url = urlsplit(route.request.url)
        if url.netloc != "localhost":
            return route.abort()
        c = _client(app, lang, session=USER)
        kw = {}
        if route.request.method == "POST":
            kw = {"data": route.request.post_data or "", "content_type": route.request.headers.get("content-type", "")}
        r = c.open(url.path + ("?" + url.query if url.query else ""), method=route.request.method,
                   headers={"Referer": route.request.headers.get("referer", "")}, **kw)
        hits.append((route.request.method, url.path, r.status_code))
        route.fulfill(status=r.status_code, headers={"Content-Type": r.headers.get("Content-Type", "text/html")}, body=r.get_data())
    return handler


# 이 세 화면이 그리는 곳만 잰다 — 본문(main)과, 화면 제목이 들어가는 폰 상단 제목 줄. 콘솔 껍데기(사이드바 · 검색)는 이 화면의 것이 아니다.
_PROBE = r"""() => {
  const vis = el => { const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && !el.closest('[hidden]'); };
  const out = {overflow: document.documentElement.scrollWidth - window.innerWidth, clipped: [], small: [], overlap: []};
  document.querySelectorAll('main *, .kgp-mtop-title').forEach(el => {
    if (!vis(el) || el.closest('script,style,.text-truncate,.visually-hidden')) return;
    if (![...el.childNodes].some(n => n.nodeType === 3 && n.data.trim())) return;
    const r = el.getBoundingClientRect();
    if ((el.scrollWidth > el.clientWidth + 1 && getComputedStyle(el).overflowX !== 'visible') || r.right > window.innerWidth + 1 || r.left < -1)
      out.clipped.push((el.innerText || '').trim().slice(0, 40));
  });
  const hit = [...document.querySelectorAll('main button, main a.btn, main summary')].filter(vis);
  hit.forEach(el => { if (el.getBoundingClientRect().height < 43.5) out.small.push((el.innerText || el.id || el.className).trim().slice(0, 40)); });
  hit.forEach((a, i) => hit.slice(i + 1).forEach(b => {
    const p = a.getBoundingClientRect(), q = b.getBoundingClientRect();
    if (!a.contains(b) && !b.contains(a) && p.left < q.right - 1 && q.left < p.right - 1 && p.top < q.bottom - 1 && q.top < p.bottom - 1)
      out.overlap.push((a.innerText || '').trim().slice(0, 20) + ' / ' + (b.innerText || '').trim().slice(0, 20));
  }));
  return out;
}"""


def _fits(page, where, width, touch_ok=()):
    probe = page.evaluate(_PROBE)
    small = [s for s in probe["small"] if s not in touch_ok]
    assert probe["overflow"] <= 0 and not probe["clipped"] and not probe["overlap"], f"{where} {width}: {probe}"
    assert width >= 768 or not small, f"{where} {width}: 44px보다 작은 터치 영역 {small}"
    main = page.inner_text("main")
    assert not HANGUL.search(main.replace("가져온 한글 제목", "")), f"{where} {width}: 한글 — {main[:200]}"
    return main


_SEND = "(d) => window.postMessage({kgp: 'collect', data: d}, '*')"


@pytest.mark.skipif(not _pw.chromium_hits(), reason="크로미움 없음 — 정직하게 skip")
@pytest.mark.parametrize("width", [320, 390, 768, 1024, 1440])
def test_english_text_fits_at_five_widths(app, stub, monkeypatch, width):
    from playwright.sync_api import sync_playwright
    from src.seller_console import views
    with sync_playwright() as pw:
        browser = pw.chromium.launch(**_pw.launch_opts())
        try:
            page = browser.new_page(viewport={"width": width, "height": 800})
            page.set_default_timeout(15000)
            errors, hits = [], []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.route("**/*", _serve(app, "en", hits))

            # 받는 화면 — 수집 중
            page.goto(f"http://localhost{RECV_PATH}", wait_until="domcontentloaded")
            assert "Collecting the product…" in _fits(page, "받는 화면 · 수집 중", width)
            # 수집 완료(제목은 한글 데이터 — lang="ko" data-i18n-data, 개수는 단복수)
            page.evaluate(_SEND, {"url": f"{SHOP}/full/1", "title": "가져온 한글 제목", "translate": False,
                                  "images": [f"{SHOP}/a.jpg", f"{SHOP}/b.jpg"]})
            page.wait_for_selector("#recvBox .bi-check-circle")
            main = _fits(page, "받는 화면 · 수집 완료", width)
            assert "Collected" in main and "2 images · Original text" in main and "View in Collected products" in main
            assert page.get_attribute("#recvBox .text-truncate", "lang") == "ko"
            assert page.get_attribute("#recvBox .text-truncate", "data-i18n-data") == ""
            assert page.inner_text("#recvBox .text-truncate") == "가져온 한글 제목"
            assert ("POST", SAVE, 200) in hits
            # 사진 한 장 · 번역 포함
            page.goto(f"http://localhost{RECV_PATH}", wait_until="domcontentloaded")
            page.evaluate(_SEND, {"url": f"{SHOP}/full/1", "title": "Plain title", "images": [f"{SHOP}/a.jpg"]})
            page.wait_for_selector("#recvBox .bi-check-circle")
            assert "1 image · Korean translation included" in page.inner_text("#recvBox")
            assert page.get_attribute("#recvBox .text-truncate", "lang") is None
            # 못 읽음 · 이번 달 한도(사유는 서버가 영어로 준다)
            for word, want in (("p", "Could not read the product details. Check that it is a product detail page."),
                               ("limit", LIMIT_EN)):
                page.goto(f"http://localhost{RECV_PATH}", wait_until="domcontentloaded")
                page.evaluate(_SEND, {"url": f"{SHOP}/{word}/1", "title": "x" if word == "limit" else ""})
                page.wait_for_selector("#recvBox .bi-exclamation-triangle")
                main = _fits(page, f"받는 화면 · {word}", width)
                assert "This page is hard to collect automatically" in main and want in main and "Add it manually" in main
            # 받은 것 없음(8초) — 기다리지 않고 그 안내를 그리는 함수를 부른다
            page.goto(f"http://localhost{RECV_PATH}", wait_until="domcontentloaded")
            page.evaluate("showError(null)")
            assert "Could not read the product details." in _fits(page, "받는 화면 · 받은 것 없음", width)
            # 로그인 안 됨 — 저장 주소가 401을 주면 화면이 제 로그인 안내를 그린다
            monkeypatch.setattr(views, "_check_auth", lambda: False)
            page.goto(f"http://localhost{RECV_PATH}", wait_until="domcontentloaded")
            page.evaluate(_SEND, {"url": f"{SHOP}/full/1", "title": "x"})
            page.wait_for_selector("#recvBox .bi-shield-lock")
            main = _fits(page, "받는 화면 · 로그인 필요", width)
            assert "Log in to gogabridj first" in main and ("POST", SAVE, 401) in hits
            assert page.get_attribute("#recvBox a.btn-primary", "href") == "/auth/login?next=/seller/collect/history"
            monkeypatch.undo()
            seeds.stub_collect_entry(monkeypatch)

            # 수집 결과 — 다섯 갈래 + 주소가 아닌 것
            for word, head in (("full", "Collected"), ("limit", "You reached this month’s collection limit"),
                               ("p", "This page is hard to collect automatically")):
                page.goto(f"http://localhost{QUICK_PATH}?u={SHOP}/{word}/1/" + "long-path-segment-" * 8, wait_until="domcontentloaded")
                assert head in _fits(page, f"수집 결과 · {word}", width)
            page.goto(f"http://localhost{QUICK_PATH}?u=nope", wait_until="domcontentloaded")
            assert "That is not a product link." in _fits(page, "수집 결과 · 주소 아님", width)

            # 고가수집기 설치 — 좁은 폭은 폰 안내, 넓은 폭은 일곱 단계 + 새 버전으로 바꾸기
            page.goto(f"http://localhost{EXT_PATH}", wait_until="domcontentloaded")
            if width < 768:
                main = _fits(page, "설치 · 폰 안내", width)
                assert "Collect on your phone" in main and "Collect by sharing on Android" in main and "Setup step" not in main
            else:
                titles = []
                for step in range(7):
                    assert page.inner_text("#extProgress") == f"Setup step {step + 1} / 7"
                    titles.append(page.inner_text("#extPanel h2"))
                    _fits(page, f"설치 · {step + 1}단계", width)
                    if step < 6:
                        page.click("#extNext")
                assert titles == STEP_TITLES
                assert not page.evaluate("document.getElementById('extUpdate').open")
                # 확장이 이미 깔려 있으면(확장이 문서에 표식을 단다) 「새 버전으로 바꾸기」가 먼저 열린다
                page.evaluate("sessionStorage.clear()")
                page.goto(f"http://localhost{EXT_PATH}", wait_until="domcontentloaded")
                page.evaluate("document.documentElement.setAttribute('data-kgp-ext', '1.0.0')")
                page.wait_for_function("document.getElementById('extUpdate').open")
                page.evaluate("document.querySelectorAll('details').forEach(d => { d.open = true; })")
                main = _fits(page, "설치 · 새 버전으로 바꾸기", width)
                assert "Update to the new version" in main and "click Remove, then load the new folder again with ‘Load unpacked’" in main
                assert "If you do not see the button" in main
            assert not errors, errors
        finally:
            browser.close()
