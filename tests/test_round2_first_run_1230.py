"""tests/test_round2_first_run_1230.py — 12-30 사용성 2차(처음 쓰는 사람의 길) 1~15.

가입 → 시작 안내 → 마켓 연결 → 첫 수집 → 첫 등록까지, 처음 온 판매자가 막히던 자리를 잠근다:
연결 확인 결과가 화면 밖(1) · 한 화면의 두 판매가(2) · 연결도 안 했는데 「현재 선택 1개」(3) · 막힌 마켓이 숨은 요약 줄(4) ·
해당 없는 마켓의 허용 주소 상자(5) · 발급 방법이 없는 「① 키 발급 방법 확인」(6) · 운영자 상호가 든 예시(7) ·
키보다 먼저 나오는 A/S 전화번호(8) · 낱말 가운데서 꺾이는 한글(9) · 로그인한 사람에게 빈 단계(10) ·
한 문장으로 이어 쓴 폰 수집 · 개발 낱말(11) · 없는 길을 안내하는 실패 문장(12) · 폰에서 보이는 PC 전용 안내(13) ·
약관 없는 가입 화면(14) · 다음 할 일이 없는 첫 수집 줄(15).

동작은 Flask 시험 클라이언트로, 문구·배치는 템플릿·CSS·사전으로 본다(파이썬 소스는 글자로 읽지 않는다).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TPL = ROOT / "src" / "seller_console" / "templates"
LOCALE = ROOT / "src" / "seller_console" / "locale" / "en"
CSS = (ROOT / "src" / "static" / "app.css").read_text(encoding="utf-8")
SELLER = "r2f-seller"


def _t(name: str) -> str:
    return (TPL / name).read_text(encoding="utf-8")


def _en(name: str) -> dict:
    return json.loads((LOCALE / name).read_text(encoding="utf-8"))


def _rule(selector: str) -> str:
    found = re.findall(r"(?:^|[},])\s*" + re.escape(selector) + r"\s*\{([^}]*)\}", CSS, flags=re.M)
    assert found, f"CSS 규칙 없음: {selector}"
    return " ".join(found)


def _shown(html: str) -> str:
    """화면에 보이는 글자만(주석·스크립트 제외)."""
    html = re.sub(r"\{#.*?#\}|<!--.*?-->|<script\b.*?</script>|<style\b.*?</style>", " ", html, flags=re.S)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


@pytest.fixture()
def seller(monkeypatch):
    """마켓을 하나도 연결하지 않은 일반 판매자(로그인 게이트 ON)."""
    from src.order_webhook import app  # noqa: F401
    from src.seller_console import market_credentials as mc, views
    monkeypatch.setenv("ADMIN_EMAILS", "owner@example.com")
    monkeypatch.setenv("ADMIN_USER_IDS", "owner-1")
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "1")
    for k in ("COUPANG_ACCESS_KEY", "COUPANG_SECRET_KEY", "COUPANG_VENDOR_ID", "ELEVENST_API_KEY",
              "NAVER_CLIENT_ID", "NAVER_CLIENT_SECRET", "SHOPIFY_SHOP", "WC_URL", "WC_KEY", "WC_SECRET"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(views, "_AUTH_ENABLED", True)
    monkeypatch.setattr(mc, "_load_all", lambda sid: {})
    from tests.test_z7_orders_scope import _client
    return _client(SELLER, "r2f@example.com")


def _item(price: str = "58.00") -> str:
    from src.seller_console import collect_history_store as ch
    return ch.append(source="extension", url="https://www.example-shop.com/products/canvas-tote", title="캔버스 토트백 베이지",
                     image="https://cdn.example-shop.com/a.jpg", price=price, currency="USD", seller_id=SELLER,
                     extra={"title_ko": "캔버스 토트백 베이지", "description_ko": "두꺼운 면 캔버스로 만든 토트백입니다. 크기 40x35cm.",
                            "images": ["https://cdn.example-shop.com/a.jpg", "https://cdn.example-shop.com/b.jpg"],
                            "price": price, "currency": "USD", "brand": "Example", "category_code": "BAG"})


# ── 1: 연결 확인 결과는 단추 위 · 보이는 자리로 ────────────────────────────────

def test_01_check_result_sits_above_the_buttons_and_scrolls_into_view(seller):
    html = seller.get("/seller/markets/connect/coupang").get_data(as_text=True)
    form = html.split('class="market-connect-form mc-drawer-form" data-market="coupang"', 1)[1].split("</form>", 1)[0]
    assert form.index('data-role="test-result"') < form.index('data-action="test"') < form.index('data-action="save"')
    assert form.count('data-required="1"') == 3
    t = _t("markets_connect.html")
    render = t.split("function renderTestResult(form, result) {", 1)[1].split("\n}", 1)[0]
    assert render.count("box.scrollIntoView({block: 'nearest'})") == 3          # 연결됨 · 허용 주소 준비 중 · 그 밖의 실패
    assert "if (result?.status !== 'token_missing') box.scrollIntoView({block: 'nearest'});" in render
    mark = t.split("function mcMarkMissing(form) {", 1)[1].split("\n}", 1)[0]
    assert "el.setAttribute('aria-invalid', 'true')" in mark and "first.focus({preventScroll: true});" in mark


# ── 2: 한 화면의 두 카드는 같은 판매가 ─────────────────────────────────────────

def test_02_both_coupang_cards_show_the_same_price(seller):
    iid = _item()
    preview = seller.get(f"/seller/m/item/{iid}/coupang-preview").get_json()
    exposure = seller.get(f"/seller/collect/{iid}/coupang-exposure").get_json()
    assert preview["ok"] and exposure["ok"]
    assert preview["price_min"] == preview["price_max"] == exposure["price"]
    assert (preview["price_min"] is None) == bool(exposure["price_why"])          # 둘 다 값이 있거나 둘 다 없다


def test_02_no_price_means_no_number_on_either_card(seller, monkeypatch):
    from src.seller_console.upload_dispatcher import UploadDispatcher
    monkeypatch.setattr(UploadDispatcher, "sell_price_in", staticmethod(lambda product, currency, market="": (None, "환율을 구하지 못했어요")))
    iid = _item()
    preview = seller.get(f"/seller/m/item/{iid}/coupang-preview").get_json()
    exposure = seller.get(f"/seller/collect/{iid}/coupang-exposure").get_json()
    assert preview["price_min"] is None and preview["price_max"] is None
    assert exposure["price"] is None and exposure["price_why"] == "환율을 구하지 못했어요"
    assert "'판매가를 아직 못 냈어요'" in _t("_m5_flow.html")


# ── 3: 연결한 마켓이 없으면 아무것도 미리 고르지 않는다 ─────────────────────────

def test_03_no_market_is_prechecked_when_none_is_connected(seller):
    iid = _item()
    html = seller.get(f"/seller/m/item/{iid}").get_data(as_text=True)
    picker = html.split('data-role="m5-markets"', 1)[1].split("</fieldset>", 1)[0]
    assert '<strong data-role="m5-pick-count">0</strong>개' in picker
    assert not re.search(r'name="m5-market"[^>]*\schecked', picker)
    line = picker.split('data-role="m5-none-connected"', 1)[1].split("</p>", 1)[0]
    assert "연결된 마켓이 없어요" in line and 'href="/seller/markets/connect">마켓 연결하기</a>' in line
    assert picker.index('data-role="m5-none-connected"') < picker.index('class="m5-mk')       # 목록 위
    for market in ("coupang", "smartstore", "elevenst", "shopify", "woocommerce"):
        assert (f'<a class="m5-off m5-connect" data-role="m5-unconnected" href="/seller/markets/connect/{market}">연결 안 됨</a>'
                in picker), market
        assert seller.get(f"/seller/markets/connect/{market}").status_code == 200          # 죽은 링크가 아니다
    assert "min-height: var(--touch-min)" in _rule(".m5-connect") and _rule(".m5-none")


def test_03_connected_seller_keeps_the_usual_pick(seller, monkeypatch):
    from src.seller_console import market_credentials as mc
    monkeypatch.setattr(mc, "connected_markets", lambda sid, markets: {m: m == "coupang" for m in markets})
    html = seller.get(f"/seller/m/item/{_item()}").get_data(as_text=True)
    assert 'data-role="m5-none-connected"' not in html
    picker = html.split('data-role="m5-markets"', 1)[1].split("</fieldset>", 1)[0]
    assert picker.count('data-role="m5-unconnected"') == 4 and "/seller/markets/connect/coupang\"" not in picker


# ── 4: 막힌 마켓은 짧게 말하고 요약 줄에서도 센다 ────────────────────────────────

def test_04_blocked_market_is_counted_and_explained_without_developer_words(seller):
    iid = _item()
    t = _t("_m5_flow.html")
    assert "var stuck = pvOrder.filter(function (m) { return !pvOff[m] && pvRows[m] && !pvRows[m].ok && !pvRows[m].hold; }).length;" in t
    assert "(stuck ? ' · 막힘 ' + stuck : '') +" in t
    assert t.index("'사전검증 끝 — 통과 ' + n + ' · 보류 '") < t.index("(stuck ? ' · 막힘 ' + stuck : '')")
    from src.seller_console.upload_dispatcher import UploadDispatcher
    from src.order_webhook import app
    with app.test_request_context("/seller/m/item/" + iid):
        from flask import session
        session.update(user_id=SELLER, user_email="r2f@example.com", user_role="seller")
        out = UploadDispatcher().prevalidate({"title": "캔버스 토트백 베이지", "price": "58.00", "currency": "USD"}, ["coupang"])
    res = out[0] if isinstance(out, list) else out["coupang"]
    text = f"{res.message} {res.hint}"
    assert res.ok is False and res.error_code == "token_missing"
    assert res.action_url == "/seller/markets/connect/coupang"
    for bad in ("서버 설정", "확인한 곳", "COUPANG_", "Access Key, Secret Key"):
        assert bad not in text, bad
    assert "연결 정보" in res.message


# ── 5: 허용 주소 상자는 해당하는 마켓에만 ───────────────────────────────────────

@pytest.mark.parametrize("market,gated,direct", [
    ("coupang", True, False), ("smartstore", True, False), ("elevenst", False, True),
    ("woocommerce", False, False), ("shopify", False, False)])
def test_05_allowlist_box_only_where_it_applies(seller, market, gated, direct):
    html = seller.get(f"/seller/markets/connect/{market}").get_data(as_text=True)
    assert ('data-role="allow-ip-box"' in html) is (gated or direct)
    assert ('data-role="allow-ip-gated"' in html) is gated
    assert ('data-role="allow-ip-direct"' in html) is direct
    assert "관리자에게" not in _shown(html)


def test_05_all_markets_page_keeps_both_lines_and_gives_a_next_step(seller):
    html = seller.get("/seller/markets/connect").get_data(as_text=True)
    assert 'data-role="allow-ip-gated"' in html and 'data-role="allow-ip-direct"' in html
    direct = html.split('data-role="allow-ip-direct"', 1)[1].split("</div>", 1)[0]
    if "<code>" not in direct:                                                # 이 환경에서 주소를 못 구했을 때의 실제 화면
        box = html.split('data-role="allow-ip-box"', 1)[1].split("<!-- 2단", 1)[0]
        assert box.count("허용 목록에 넣을 주소를 아직 준비하지 못했어요 — 준비되면 이 자리에 표시돼요.") == 1       # 두 줄 다 없어도 한 번만 말한다
    t = _t("markets_connect.html")
    assert t.count("허용 목록에 넣을 주소를 아직 준비하지 못했어요 — 준비되면 이 자리에 표시돼요.") == 3     # 쿠팡·스마트스토어 줄(tx) · 11번가 영어 갈래(tx) · 한국어 갈래
    assert "허용 목록에 등록할 주소를 아직 확인하지 못했어요." not in t
    cat = _en("markets_connect.json")
    assert cat["허용 목록에 넣을 주소를 아직 준비하지 못했어요 — 준비되면 이 자리에 표시돼요."] == \
        "The address to allowlist is not ready yet. It will appear here once it is."
    assert "허용 목록에 등록할 주소를 아직 확인하지 못했어요." not in cat


# ── 6: 「① 키 발급 방법 확인」에는 발급 방법으로 가는 길이 있다 ─────────────────

def test_06_drawer_links_the_issuing_method_and_only_promises_a_new_tab_when_there_is_one(seller):
    html = seller.get("/seller/markets/connect").get_data(as_text=True)
    guide = seller.get("/seller/markets/guide").get_data(as_text=True)

    def form(market):
        return html.split(f'class="market-connect-form mc-drawer-form" data-market="{market}"', 1)[1].split("</form>", 1)[0]
    cp, wc = form("coupang"), form("woocommerce")
    for market, body in (("coupang", cp), ("woocommerce", wc)):
        assert "① 키 발급 방법 확인 · ② 발급받은 키 붙여넣기 · ③ 연결 확인." in body
        assert f'href="/seller/markets/guide#guide-{market}" target="_blank" rel="noopener"' in body and "키 발급 방법 보기" in body
        assert f'id="guide-{market}"' in guide                                # 그 자리가 안내 화면에 실제로 있다
    assert "발급 페이지는 새 탭에서 열립니다." in cp and 'href="https://wing.coupang.com"' in cp
    assert "발급 페이지는 새 탭에서 열립니다." not in wc                       # 열 발급 페이지가 없는 마켓
    cat = _en("markets_connect.json")
    assert cat["① 키 발급 방법 확인 · ② 발급받은 키 붙여넣기 · ③ 연결 확인."] == "① See how to get a key · ② Paste the key · ③ Select “Check connection”."
    assert cat["<em>발급 페이지는 새 탭에서 열립니다.</em>"] == "<em>The key page opens in a new tab.</em>"
    assert cat["키 발급 방법 보기"] == "See how to get a key"


# ── 7: 예시에 운영자 상호를 쓰지 않는다 ─────────────────────────────────────────

def test_07_return_contact_example_is_neutral(seller):
    html = seller.get("/seller/markets/connect/coupang").get_data(as_text=True)
    assert "반품을 받는 담당자명 또는 상호. 예: 홍길동" in html and "코가네CS" not in html
    assert "코가네CS" not in seller.get("/seller/markets/guide").get_data(as_text=True)
    server = _en("markets_connect_server.json")
    assert server["반품을 받는 담당자명 또는 상호. 예: 홍길동"] == "The person or business that receives returns. e.g. Hong Gildong"
    assert not [k for k in server if "코가네CS" in k]
    from src.seller_console.market_guide import MARKET_GUIDE
    assert "코가네CS" not in json.dumps(MARKET_GUIDE, ensure_ascii=False)


# ── 8: 키가 먼저 — A/S 전화번호는 「계정 설정」 아래, 보조 단추 ──────────────────

def test_08_after_sales_phone_comes_after_account_settings(seller):
    html = seller.get("/seller/markets/connect/smartstore").get_data(as_text=True)
    card = html.split('class="mc-wrap"', 1)[1].split('id="mcDrawer"', 1)[0]
    assert 'id="naver-as"' in card                                           # 카드 링크(#naver-as)가 오는 자리는 그대로
    assert card.index("mc-open-drawer") < card.index('id="naver-as"')
    assert card.index("아직 연결 정보가 없어요.") < card.index('id="naver-as"')
    assert 'class="btn btn-ghost btn-sm" data-action="naver-as-save"' in card
    assert card.count("btn btn-primary") == 1                                # 주 단추는 「계정 설정」 하나
    t = _t("markets_connect.html")
    assert "document.getElementById('naver-as')" in t and "location.hash !== '#naver-as'" in t


# ── 9: 한글은 낱말 사이에서만 줄을 바꾼다 ───────────────────────────────────────

def test_09_korean_wraps_between_words_everywhere():
    body = re.search(r"^body \{([^}]*)\}", CSS, flags=re.M).group(1)
    assert "word-break: keep-all" in body and "overflow-wrap: anywhere" in body      # anywhere 가 있어야 긴 주소·코드가 폰에서 넘치지 않는다
    panel = _rule(".ob-panel h1, .ob-panel .lead")
    assert "word-break: keep-all" in panel and "overflow-wrap: anywhere" in panel
    assert "overflow-wrap: normal" in _rule("table")                              # 표는 예전처럼 칸 폭을 잡는다(주소·상태 칸이 여러 줄로 서지 않게)
    assert 'filename=\'app.css\'' in _t("onboarding_wizard.html")             # 시작 화면도 이 스타일을 읽는다


# ── 10: 로그인한 판매자에게 빈 단계를 보이지 않는다 ──────────────────────────────

def test_10_social_step_only_for_signed_out_visitors(seller):
    w = _t("onboarding_wizard.html")
    steps = w.split("const STEPS = [", 1)[1].split("const KEY =", 1)[0]
    order = re.findall(r"\{ key: '(\w+)'", steps)
    assert order == ["intro", "google", "business", "market", "extension", "phone", "first"]     # 로그인 단계는 소개 바로 다음
    assert "].filter(s => !(s.key === 'google' && LOGGED_IN));" in steps
    assert "이미 로그인되어 있어요" not in w and "이미 로그인되어 있어요. 다음으로 넘어가세요." not in _en("start.json")
    html = seller.get("/seller/start").get_data(as_text=True)
    assert "const LOGGED_IN = true;" in html and "이미 로그인되어 있어요" not in html
    anon = seller.application.test_client().get("/seller/start")
    if anon.status_code == 200:                                              # 로그인 없이 열리는 설정이면 그때는 로그인 단계가 있다
        assert "const LOGGED_IN = false;" in anon.get_data(as_text=True)


# ── 11: 폰 수집 세 단계는 한 줄에 하나 · 연결 키 화면의 낱말 ─────────────────────

PHONE_STEPS = ("텔레그램에서 <b>@gogaBridz_bot</b> 검색", "<code>/link</code> 다음에 연결 키를 붙여 1회 보내기", "타오바오 공유 글을 그대로 붙여넣기")


def test_11_phone_steps_are_a_numbered_list_with_the_same_words_in_three_places(seller):
    w, k, e = _t("onboarding_wizard.html"), _t("personal_tokens.html"), _t("extension_install.html")
    start, ext = _en("start.json"), _en("extension_install.json")
    for step in PHONE_STEPS:
        assert f'tx("{step}")' in w and f"<li>{{{{ tx('{step}') }}}}</li>" in k and f"<li>{{{{ tx('{step}') }}}}</li>" in e, step
        assert start[step] == ext[step] and not re.search(r"[가-힣\"'\\]", start[step])
    for page in (w, k, e):
        assert "중국에서는 VPN을 켜고 보내 주세요." in page
        assert "① 텔레그램에서" not in page                                    # 한 문장으로 이어 쓰지 않는다
    assert "${s.steps ? `<ol class=\"ob-list\">${s.steps.map(t => `<li>${t}</li>`).join('')}</ol>` : ''}" in w
    assert "${s.note ? `<p class=\"ob-note\">${s.note}</p>` : ''}" in w
    assert '<a href="/seller/extension#phone" class="kgp-tap">{{ tx("폰에서 담는 다른 방법 보기") }}</a>' in w
    assert '<a href="/seller/extension#phone" class="kgp-tap">{{ tx(\'폰에서 담는 다른 방법 보기\') }}</a>' in k
    # 그 링크가 가는 곳은 PC 폭에서도 폰 방법을 보여 준다(폰 폭에서만 보이던 묶음이었다)
    assert '<section id="phone" class="px-md-3 pb-md-4" data-role="phone-ways">' in e and '<section class="d-md-none">' not in e
    for sel in (".ob-list", ".ob-note", ".tk-steps", ".tk-adv", ".tk-adv > summary"):
        assert _rule(sel), sel
    assert "min-height: var(--touch-min)" in _rule(".tk-adv > summary")
    html = seller.get("/seller/me/tokens").get_data(as_text=True)
    steps = html.split('data-role="phone-steps"', 1)[1].split("</ol>", 1)[0]
    assert steps.count("<li>") == 3


def test_11_key_page_speaks_to_sellers_and_puts_the_passkey_card_last(seller):
    html = seller.get("/seller/me/tokens").get_data(as_text=True)
    main = html.split("<main", 1)[-1]
    shown = _shown(main)
    for bad in ("서버", "크롬 확장", "확장 옵션", "북마클릿에서", "북마클릿( )", "북마클릿()"):
        assert bad not in shown, bad
    assert "고가브릿지에 알려줍니다" in shown and "원래 글자는 고가브릿지에 남기지 않습니다" in shown
    assert "고가브릿지로 보내지 않아요" in shown and "고가수집기에서" in shown
    assert main.index("새 연결 키 발급") < main.index("연결 키는 어디에 쓰나요?") < main.index("사용 방법") < main.index('id="passkeyCard"')
    adv = main.split('<details class="tk-adv" data-role="key-advanced">', 1)[1].split("</details>", 1)[0]
    assert "<summary>고급 — 고가수집기를 설치할 수 없을 때</summary>" in adv and 'href="/seller/bookmarklet"' in adv
    assert "open" not in main.split('<details class="tk-adv"', 1)[1].split(">", 1)[0]          # 접어 둔다
    assert seller.get("/seller/bookmarklet").status_code == 200


# ── 12: 실패 문장은 할 수 있는 일만 말한다 ──────────────────────────────────────

@pytest.mark.parametrize("url,head", [
    ("https://www.temu.com/kr/goods.html?goods_id=601099512345", "테무 상품은 주소만으로는 가져올 수 없어요 — "),
    ("https://www.amazon.com/dp/B0TEST0001", "아마존 상품은 주소만으로는 가져올 수 없어요 — "),
    ("https://ko.aliexpress.com/item/1005001.html", "알리익스프레스 상품은 주소만으로는 가져올 수 없어요 — "),
    ("https://www.example-shop.com/p/1", "www.example-shop.com에서 상품 정보를 읽지 못했어요 — "),
])
def test_12_fail_sentence_names_only_what_the_seller_can_do(url, head):
    from src.collectors.fail_reason import fail_message
    msg = fail_message(url)
    assert msg.startswith(head) and msg.endswith("PC 크롬에서 그 상품 페이지를 열고 고가수집기 버튼을 눌러 주세요.")
    for bad in ("서버", "봇", "직접 넣거나", "차단"):
        assert bad not in msg, bad


def test_12_fail_sentence_has_english_and_the_help_link_says_what_it_opens(seller):
    from src.collectors.fail_reason import fail_message
    cat = _en("manual_collect.json")
    for url, who in (("https://www.temu.com/g-1.html", "테무"), ("https://www.example-shop.com/p/1", "www.example-shop.com")):
        key = fail_message(url).replace(who, "{who}", 1)
        assert key in cat and "{who}" in cat[key] and "Goga Collector button" in cat[key], key
        assert "server" not in cat[key].lower() and "bot" not in cat[key].lower()
    assert cat["고가수집기 설치하기"] == "Install Goga Collector"
    t = _t("manual_collect.html")
    assert "help: '/seller/extension', helpLabel: '{{ tx('고가수집기 설치하기') }}' });" in t
    js = (ROOT / "src" / "seller_console" / "static" / "seller.js").read_text(encoding="utf-8")
    assert "help.textContent = opts.helpLabel || kt('도움말');" in js
    assert seller.get("/seller/extension").status_code == 200
    d = seller.post("/seller/collect/preview", json={"url": "https://www.temu.com/kr/goods.html?goods_id=601099512345"}).get_json()
    assert d["ok"] is False and d["error"].startswith("테무 상품은 주소만으로는 가져올 수 없어요")


# ── 13: 폰에서는 폰에서 되는 길만 · 이름은 「고가수집기」 하나 ───────────────────

def test_13_collect_page_hides_pc_only_block_on_phones_and_uses_one_name(seller):
    html = seller.get("/seller/collect").get_data(as_text=True)
    assert '<section class="op-card mc-sources d-none d-md-block" id="oneclickCard"' in html
    hint = html.split('data-role="mc-phone-hint"', 1)[1].split("</p>", 1)[0]
    assert 'class="mc-hint mc-phone-hint d-md-none"' in html
    assert "폰에서는 쇼핑 앱의 ‘공유’나 텔레그램으로도 담을 수 있어요." in hint and 'href="/seller/extension"' in hint
    shown = _shown(html.split("<main", 1)[-1])
    for bad in ("크롬 확장", "확장 설치하기", "확장으로 열기", "확장을 설치하기"):
        assert bad not in shown, bad
    assert "고가수집기를 설치하면 쇼핑몰 화면에서 버튼 한 번으로 가져와요." in shown and "고가수집기 설치하기" in shown
    t = _t("manual_collect.html")
    for bad in ("크롬 확장", "tx('확장"):
        assert bad not in re.sub(r"\{#.*?#\}|<!--.*?-->|//[^\n]*", "", t, flags=re.S), bad
    cat = _en("manual_collect.json")
    assert not [k for k in cat if "크롬 확장" in k or k.startswith("확장")]
    assert cat["고가수집기로 열기"] == "Open with Goga Collector"
    assert _rule(".mc-phone-hint")


def test_13_phone_section_of_install_page_lists_telegram_too(seller):
    html = seller.get("/seller/extension").get_data(as_text=True)
    phone = html.split('<section id="phone"', 1)[1].split("</section>", 1)[0]
    assert phone.count("<article") == 3
    for head in ("아이폰에서 수집하기", "안드로이드에서 공유로 수집하기", "텔레그램으로 수집하기"):
        assert head in phone, head
    tg = phone.split('data-role="phone-telegram"', 1)[1]
    assert tg.count("<li>") == 3 and "@gogaBridz_bot" in tg and 'href="/seller/me/tokens"' in tg
    assert "고가수집기는 PC 크롬에서 설치할 수 있어요. 폰에서는 아래 세 가지 방법으로 담아요." in phone and "고가수집기 확장은" not in phone
    ext = _en("extension_install.json")
    assert ext["텔레그램으로 수집하기"] == "Collect through Telegram"
    assert ext["연결 키 발급하러 가기"] == _en("start.json")["연결 키 발급하러 가기"]


# ── 14: 가입 화면에 약관 ────────────────────────────────────────────────────────

def test_14_signup_shows_terms_and_privacy_before_the_seller_hands_over_details(seller):
    anon = seller.application.test_client()
    html = anon.get("/auth/signup").get_data(as_text=True)
    line = html.split('data-role="signup-consent"', 1)[1].split("</p>", 1)[0]
    assert '가입하면 <a href="/terms">이용약관</a>과 <a href="/privacy">개인정보처리방침</a>에 동의하게 됩니다.' in line
    assert html.index('type="submit"') < html.index('data-role="signup-consent"')
    for path in ("/terms", "/privacy"):
        assert anon.get(path).status_code == 200, path
    login = (ROOT / "src" / "auth" / "templates" / "auth" / "login.html").read_text(encoding="utf-8")
    assert 'href="/privacy"' in login and 'href="/terms"' in login           # 로그인 화면과 같은 두 주소
    en = _en("auth.json")['가입하면 <a href="/terms">이용약관</a>과 <a href="/privacy">개인정보처리방침</a>에 동의하게 됩니다.']
    assert en == 'By signing up you agree to the <a href="/terms">Terms</a> and the <a href="/privacy">Privacy Policy</a>.'
    assert "min-height: var(--touch-min)" in _rule(".auth-consent a")


# ── 15: 첫 수집 줄에는 상태와 다음 할 일 ────────────────────────────────────────

def test_15_unregistered_row_says_so_and_offers_register(seller):
    iid = _item()
    html = seller.get("/seller/collect/history").get_data(as_text=True)
    row = html.split(f'data-item-id="{iid}"', 1)[1].split("</tr>", 1)[0]
    cell = row.split('data-role="ch-unregistered"', 1)[1].split("</span></span>", 1)[0]
    assert '<span class="ch-state">미등록</span>' in cell
    assert f'class="kgp-open-drawer ch-next" data-role="ch-register" data-id="{iid}"' in cell and ">등록하기</button>" in cell
    assert 'class="ch-check"' in row and 'data-role="ch-row-more"' in row     # 체크 칸과 ⋯ 는 그대로
    page = _t("collect_history.html")
    assert "if (_chPhone()) { location.href = '/seller/m/item/' + encodeURIComponent(id); return; }" in page   # 폰은 등록 화면, PC는 서랍
    assert seller.get(f"/seller/m/item/{iid}").status_code == 200
    assert "min-height: var(--touch-min)" in _rule(".ch-next") and _rule(".ch-state") and _rule(".ch-next-wrap")


def test_15_registered_row_has_no_register_prompt():
    rows = _t("collect_history_rows.html")
    assert "{% if not it.uploaded_markets and not it.left_label %}" in rows
    block = rows.split("{% if not it.uploaded_markets and not it.left_label %}", 1)[1].split("{% endif %}", 1)[0]
    assert 'data-role="ch-unregistered"' in block and 'data-role="ch-register"' in block


# ── 새 CSS는 금지 목록을 지킨다 ─────────────────────────────────────────────────

def test_new_css_follows_the_house_rules():
    new = CSS.split("/* 12-30 감독(사용성 2차 9·11) 시작 화면(/seller/start)", 1)[1]
    for bad in ("border-radius: 50%", "clip-path", "polygon(", "var(--line)", "tabular-nums", "!important", "position: fixed", "transition"):
        assert bad not in new, bad
    for token in set(re.findall(r"var\((--[a-z0-9-]+)", new)):
        assert re.search(re.escape(token) + r"\s*:", CSS), token             # 있는 토큰만 쓴다
