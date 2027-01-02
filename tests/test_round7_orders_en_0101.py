"""tests/test_round7_orders_en_0101.py — 주문 관리 화면(/seller/orders)이 영어 모드에서 통째로 영어인가.

재는 것
  1. 등록 — 주문 화면은 영어 화면이고(「아직 한국어」 알림 · 메뉴의 KO 표 없음), 폰 홈의 주문 칸만 한국어로 남았다.
  2. 화면 — 판매자로 로그인해 주문을 심고 그린다(줄 있음 · 빈 목록 · 찾기 조건 · 송장 보류 모아보기 · 자동 불러오기 갈래 ·
     마켓 미연결 · 서비스 없음). 영어 화면에는 심어 둔 사용자 데이터 말고 한글이 없다.
  3. 한국어 — 한국어 화면의 핵심 문장은 그대로이고, 사전을 통째로 비워도 한 바이트도 안 바뀐다(사전을 안 거친다).
  4. 스크립트 — `orders.js`의 한글 글자는 전부 `kt`/`ktn`의 첫 인자이고 브라우저 사전에 영어가 있다.
  5. 사전 — 템플릿 · 스크립트가 쓰는 문장이 다 있고, 안 쓰는 문장(고아)이 없다. 서버 문장은 브라우저 사전에 안 실린다.
  6. JSON — 주문 주소가 돌려주는 문장은 이 화면이 부르면 영어, 그 밖(한국어 모드 · 폰 홈의 주문 칸 · 부른 화면 없음)은 받은 그대로.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from src.seller_console import i18n, i18n_screens
from tests import _i18n_guard as G
from tests import _i18n_seeds as seeds
from tests._i18n_seeds import SENTINEL
from tests.test_i18n_screen_guard import JS_BARE_ALLOWED, check_english_screen

SRC = Path(__file__).resolve().parents[1] / "src"
EP = "seller_console.orders"
PAGE = "/seller/orders?limit=100"
JS_REL = "seller_console/static/orders.js"
TEMPLATES = ("orders.html", "_order_refresh_notice.html", "_order_auto_pause.html", "_status_badge.html")
HANGUL = G.HANGUL
#: 화면 갈래 — 이름: (주소, 심는 방법). 심는 방법의 열쇠는 `_plant`가 읽는다.
VARIANTS = {
    "rows": (PAGE, {}),
    "filters": ("/seller/orders?status=paid&date_from=2026-12-31&date_to=2026-12-01&search=zzz&limit=200", {}),
    "hold": ("/seller/orders?tracking_hold=1", {}),
    "ready": ("/seller/orders?tracking_hold=ready", {}),
    "pages": ("/seller/orders?limit=50", {"many": True}),
    "empty": ("/seller/orders", {"rows": []}),
    "empty_hold": ("/seller/orders?tracking_hold=1", {"rows": []}),
    "empty_ready": ("/seller/orders?tracking_hold=ready", {"rows": []}),
    "no_markets": ("/seller/orders", {"rows": [], "no_markets": True}),
    "no_tracking": ("/seller/orders", {"no_tracking": True, "auto": "enabled"}),
    "auto_ready": ("/seller/orders", {"rows": [], "auto": "ready"}),
    "auto_retry": ("/seller/orders", {"auto": "retry", "no_failures": True}),
    "auto_stale": ("/seller/orders", {"auto": "stale"}),
    "auto_disabled": ("/seller/orders", {"auto": "disabled", "wait": 30}),
    "no_service": ("/seller/orders", {"no_service": True}),
}


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    from src.order_webhook import app as flask_app
    flask_app.config["TESTING"] = True
    return flask_app


def _client(app, lang, session=True):
    c = app.test_client()
    if lang:
        c.set_cookie("kgp_lang", lang)
    if session:
        with c.session_transaction() as s:
            s.update(seeds.ORDER_SESSION)
    return c


def _plant(monkeypatch, how=None):
    """주문 · 전송 기록 · 동기화 상태를 심는다(마켓에는 가지 않는다). 시각이 붙는 문장은 두 언어를 견줄 수 있게 시각을 고정한다."""
    from src.seller_console.orders import accounts, sync_service, tracking_claim
    how = how or {}
    rows = how.get("rows")
    if how.get("many"):
        rows = seeds.order_rows() + [seeds.order_row(f"EN-M{i}", "coupang", "paid") for i in range(60)]
    seeds.patch_orders(monkeypatch, rows)
    monkeypatch.setattr(tracking_claim, "_refresh_hint", lambda until: " 12/31 10:00:00 KST 이후 목록을 새로고침하세요.")
    monkeypatch.setattr(sync_service.OrderSyncService, "sync_all",
                        lambda self, **_k: {name: dict(row) for name, row in seeds.ORDER_SYNC_RESULTS.items()})
    if how.get("no_markets"):
        monkeypatch.setattr(accounts, "own_markets", lambda _s: [])
        monkeypatch.setattr(accounts, "own_ready_markets", lambda _s: [])
    if how.get("no_tracking"):
        monkeypatch.setenv("SELLER_TRACKING_SEND_ENABLED", "0")
    if how.get("auto"):
        monkeypatch.setattr(sync_service, "own_auto_status", lambda _o, value=how["auto"]: value)
    if how.get("no_failures"):
        monkeypatch.setattr(sync_service, "own_sync_receipt", lambda _o: ([], None))
    if how.get("wait"):
        monkeypatch.setattr(sync_service, "own_sync_progress", lambda _o, **_k: (False, how["wait"]))
    if how.get("no_service"):
        from src.seller_console import views
        monkeypatch.setattr(views, "_get_order_sync_service", lambda: None)


def _html(app, lang, path=PAGE):
    r = _client(app, lang).get(path)
    assert r.status_code == 200, (path, lang, r.status_code)
    return r.get_data(as_text=True)


def _body(html: str) -> str:
    """화면 본문(주문 화면이 그린 부분) — 공용 껍데기의 머리 · 메뉴 · 스크립트는 뺀다."""
    start = html.index("<main")
    return html[start:html.index("</main>", start)]


def _visible(html: str) -> str:
    text = re.sub(r"<script\b.*?</script>|<style\b.*?</style>|<!--.*?-->", " ", _body(html), flags=re.S)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text))


# ── 1. 등록 ──────────────────────────────────────────────────────────────────
def test_orders_is_registered_english_and_the_note_is_gone(app, monkeypatch):
    entry = i18n_screens.entry(EP)
    assert i18n_screens.status(EP) == "en" and EP in i18n_screens.english_screens()
    assert entry["catalogs"] == ("orders", "orders_server", "market_names") and entry["islands"] == 1
    assert EP in i18n_screens.SAY_SCREENS and EP in seeds.SEEDS
    assert "orders_server" in i18n.SERVER_ONLY_CATALOGS and "orders" not in i18n.SERVER_ONLY_CATALOGS
    for api in ("/seller/orders/sync", "/seller/orders/<marketplace>/<order_id>/tracking", "/seller/orders/bulk/status"):
        assert api in entry["apis"], api
    _plant(monkeypatch)
    html = _html(app, "en")
    assert 'data-role="i18n-notice"' not in html and i18n_screens.NOTICES[""] not in html
    w = G.walk(html, [SENTINEL], entry["data_ok"])
    assert w.html_lang == "en" and not w.main_lang
    link = re.search(r'<a class="console-nav-link[^"]*" href="/seller/orders"[^>]*>(.*?)</a>', html, re.S)
    assert link and "kgp-nav-ko" not in link.group(1) and "<span>Orders</span>" in link.group(1)
    # 폰 홈의 주문 칸도 이제 영어다(등록부 ko_query 제거 · SAY_SCREENS 합류)
    assert not i18n_screens.entry("seller_console.mobile_home")["ko_query"]
    assert "seller_console.mobile_home" in i18n_screens.SAY_SCREENS


# ── 2. 화면 ──────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("name", sorted(VARIANTS))
def test_english_screen_has_no_korean_left(app, monkeypatch, name):
    path, how = VARIANTS[name]
    _plant(monkeypatch, how)
    html = _html(app, "en", path)
    with_rows = how.get("rows") != [] and name not in ("filters", "no_service")                # 줄이 없는 갈래에는 심은 상품명도 없다
    assert (SENTINEL in html) == with_rows, name
    problems = check_english_screen(html, i18n_screens.entry(EP), [SENTINEL] if with_rows else [])
    assert not problems, f"{name}:\n  " + "\n  ".join(problems)
    # 가드와 따로 한 번 더 — 본문에서 보이는 글자 · 속성 · 데이터 스크립트를 통째로 본다(사용자 데이터만 남는다)
    body = _body(html).replace(SENTINEL, "")
    body = re.sub(r'data-copy-order="[^"]*"', "", body)             # 소싱처 주문서에 붙여 넣을 글(판매자 데이터)
    body = re.sub(r"<!--.*?-->", "", body, flags=re.S)
    left = sorted({m.group(0) for m in re.finditer(r"[\u3131-\u318E\uAC00-\uD7A3][^<>\"]{0,30}", body)})
    assert not left, f"{name}: 본문에 한글이 남았다 {left[:8]}"
    assert i18n.KO_MARK not in _visible(html), f"{name}: 옮기지 못한 문장 표가 보인다"


def test_css_rules_that_pick_cells_by_label_also_match_the_english_labels(app, monkeypatch):
    """app.css는 주문 표의 칸을 이름표(`data-label`)로 고른다 — 영어 화면의 이름표로도 같은 규칙이 있어야 칸 너비 · 카드 자리가 같다."""
    _plant(monkeypatch)
    css = (SRC / "static/app.css").read_text(encoding="utf-8")

    def labels(html):
        start = html.index("<tbody")
        return re.findall(r'<td[^>]*data-label="([^"]+)"', html[start:html.index("</tr>", start)])
    ko, en = labels(_body(_html(app, "ko"))), labels(_body(_html(app, "en")))
    pairs = dict(zip(ko, en))
    assert len(ko) == len(en) and set(pairs) >= {"상품", "금액", "상태", "운송장"}, (ko, en)
    assert not [word for word in pairs.values() if HANGUL.search(word)], pairs
    rules = [line.strip() for line in css.splitlines() if ".od-page" in line and re.search(r'data-label="[가-힣]', line)]
    assert len(rules) >= 5, rules
    for rule in rules:
        twin = re.sub(r'data-label="([^"]+)"', lambda m: 'data-label="%s"' % pairs[m.group(1)], rule)
        assert twin in css, f"영어 이름표로 건 규칙이 없다: {twin}"


def test_english_rows_use_glossary_names(app, monkeypatch):
    """상태 · 마켓 · 택배사 이름은 사전(용어집)의 말이다 — 코드(`paid`)나 한국어 이름이 그대로 나오지 않는다."""
    _plant(monkeypatch)
    html = _html(app, "en")
    glossary = json.loads((SRC / "seller_console/locale/en/glossary.json").read_text(encoding="utf-8"))

    def term(ko):
        val = glossary[ko]
        return val["en"] if isinstance(val, dict) else val
    labels = json.loads(re.search(r'<script type="application/json" id="order-labels">(.*?)</script>', html, re.S).group(1))
    assert labels["market"]["coupang"] == term("쿠팡") and labels["market"]["smartstore"] == term("스마트스토어")
    assert labels["market"]["11st"] == term("11번가") and labels["market"]["shopify"] == term("쇼피파이")
    assert labels["status"] == {
        "new": "New", "paid": "Paid", "preparing": "Preparing", "shipped": term("배송 중 주문"), "delivered": "Delivered",
        "canceled": "Canceled", "returned": "Returned", "exchanged": "Exchanged", "refund_requested": "Refund requested",
        "split_hold": "Split shipment needs review", "account_hold": "Order account needs review"}
    for code, label in labels["status"].items():
        if code not in ("split_hold", "account_hold"):
            assert re.search(rf'data-st="{code}"[^>]*>(?:<[^>]+>|\s)*{re.escape(label)}</span>', html), code      # 뱃지
        assert re.search(rf'<option value="{code}"[^>]*>\s*{re.escape(label)}\s*</option>', html), code          # 찾기 조건
        assert not re.search(rf">\s*{code}\s*<", html), f"상태 코드가 그대로 보인다: {code}"
    visible = _visible(html)
    for text in ("Coupang", "Naver Smart Store", "11st", "Shopify", "Hanjin Express 987654321098", "CJGLS 123456789012",
                 "₩39,000", "Cost ₩21,000", "Last synced 7 min ago · failed markets only · partly finished · last sync failed",
                 "0 selected", "1–21 of 21", "Refresh the list after 12/31 10:00:00 KST.", "Recheck with market",
                 "Coupang connection settings", "Naver Smart Store connection settings"):
        assert text in visible, text
    assert 'title="Step 1 of 4"' in html and 'aria-label="Select order EN-01"' in html
    # 영어 화면의 택배사 목록 — 이름은 사전의 말(없으면 마켓 코드), 찾는 말에 한글이 없다. 한국어 화면은 받은 목록 그대로.
    couriers = json.loads(re.search(r'<script id="tm-courier-catalog" type="application/json">(.*?)</script>', html, re.S).group(1))
    by_code = {row["coupang_code"]: row for row in couriers}
    assert by_code["CJGLS"]["name"] == "CJ Logistics" and by_code["HANJIN"]["name"] == "Hanjin Express"
    assert by_code["KOREX"]["coupang_status"] == {"found": True, "selectable": False, "reason": "merged or closed — not accepted by Coupang"}
    assert len(couriers) >= 150 and not HANGUL.search(json.dumps(couriers, ensure_ascii=False))
    assert all(row["name"] and row["name"] in row["search_terms"] for row in couriers)


# ── 3. 한국어 ────────────────────────────────────────────────────────────────
KOREAN_PINS = (
    "<title>주문 관리", '<h1 class="h4 mb-0 fw-bold">주문 관리</h1>',
    "data-order-last-sync>마지막 동기화 7분 전 · 실패 마켓만 재조회 · 일부만 완료 · 최근 동기화 실패</small>",
    '<i class="bi bi-arrow-clockwise"></i> 지금 동기화', "<summary>상세 조건</summary>", '<div class="od-stat-k">발송대기</div>',
    '<option value="paid" >결제완료</option>', "<th>마켓 · 주문번호 / 주문일시</th>", '<td data-label="상태">',
    'title="진행 1/4단계"', 'aria-label="EN-01 주문 선택"', "<small>39,000원</small>", "원가 21,000원", "한진택배 987654321098",
    '<span class="pc-badge pc-badge-caution">전송 보류</span>', "마켓 재조회 중입니다. 12/31 10:00:00 KST 이후 목록을 새로고침하세요.",
    'class="pc-badge pc-badge-muted">0건 선택</span>', ">배송중으로 기록(마켓 미반영)</button>", '<h5 class="modal-title">운송장 등록</h5>',
    'onclick="saveTracking()">마켓에 송장 전송</button>', 'onclick="saveBulkTracking()">검증 및 미리보기</button>',
    'data-bs-dismiss="modal">취소</button>', '<strong class="me-auto">알림</strong>', "주문 자동 불러오기 일시 중지",
    '<a href="/seller/markets/connect">연결된 가게</a>를 확인하고 「지금 동기화」를 눌러 자동 불러오기를 다시 설정하세요.',
    ">실패 마켓만 다시 조회</button>", "쿠팡 연결 설정 <i", "전체 21건 중 1–21건",
)


def test_korean_screen_is_unchanged_and_never_reads_the_catalogs(app, monkeypatch):
    _plant(monkeypatch)
    ko = _client(app, "ko").get(PAGE).get_data()
    html = ko.decode("utf-8")
    for pin in KOREAN_PINS:
        assert pin in html, pin
    labels = json.loads(re.search(r'<script type="application/json" id="order-labels">(.*?)</script>', html, re.S).group(1))
    assert labels["status"]["canceled"] == "취소" and labels["status"]["shipped"] == "배송중" and labels["market"]["coupang"] == "쿠팡"
    couriers = json.loads(re.search(r'<script id="tm-courier-catalog" type="application/json">(.*?)</script>', html, re.S).group(1))
    assert {"CJ대한통운", "한진택배"} <= {row["name"] for row in couriers} and "aliases" in couriers[0]
    for mark in ('data-role="i18n-dict"', "window.kt = ", "kgp-nav-ko", 'lang="en"', "data-i18n-data"):
        assert mark not in html, mark
    assert _client(app, "").get(PAGE).get_data() == ko                      # 쿠키 없음 = 한국어
    # 사전을 통째로 비우고 그려도 같다 — 한국어 화면은 사전의 글자를 한 자도 안 받는다
    monkeypatch.setattr(i18n, "lookup", lambda *a, **k: None)
    assert _client(app, "ko").get(PAGE).get_data() == ko


@pytest.mark.parametrize("name", ["empty", "filters", "no_markets", "auto_retry", "auto_stale", "auto_disabled", "no_service"])
def test_korean_states_keep_their_sentences(app, monkeypatch, name):
    path, how = VARIANTS[name]
    _plant(monkeypatch, how)
    html = _html(app, "ko", path)
    want = {
        "empty": ("아직 주문이 없어요.", "마켓은 연결돼 있어요. 「지금 동기화」를 누르면 새 주문을 여기로 가져와요."),
        "filters": ("조건에 맞는 주문이 없어요.", "시작일이 종료일보다 늦어요.", ">필터 풀기</a>"),
        "no_markets": ("마켓을 연결하면 내 주문을 볼 수 있어요", 'class="btn btn-sm btn-cta">마켓 연결하기</a>'),
        "auto_retry": ('일부 주문을 가져오지 못했어요. <a href="/seller/markets/connect">마켓 연결</a>을 확인한 뒤',),
        "auto_stale": ("자동 불러오기는 설정됐지만 최근 실행을 확인할 수 없어요. 새 주문은 「지금 동기화」로 확인하세요.",),
        "auto_disabled": ("현재 자동 불러오기를 사용할 수 없어요. 주문을 가져오려면 「지금 동기화」를 누르세요.",),
        "no_service": ("주문을 불러오지 못했어요", "주문 목록 내려받기 (서비스 준비 중)"),
    }[name]
    for text in want:
        assert text in html, text
    english = _visible(_html(app, "en", path))
    want_en = {
        "empty": ("No orders yet.", "Your market is connected. Select Sync now to bring new orders in here."),
        "filters": ("No orders match these filters.", "The start date is after the end date.", "Clear filters"),
        "no_markets": ("Connect a market to see your orders", "Connect a market"),
        "auto_retry": ("Some orders could not be brought in. Check Connect markets , then select Sync now to try again.",),
        "auto_stale": ("Automatic sync is on, but its last run could not be confirmed. Use Sync now to check for new orders.",),
        "auto_disabled": ("Automatic sync is not available right now. Select Sync now to bring in orders.",),
        "no_service": ("Could not load your orders", "Download order list (not ready yet)"),
    }[name]
    for text in want_en:
        assert text in english, text


def test_phone_orders_pane_speaks_english_while_korean_stays_untouched(app, monkeypatch):
    """폰 홈의 주문 칸도 영어 모드에서는 영어(사전 · orders.js · 택배사 목록)로, 한국어 모드에서는 사전을 안 거친다."""
    _plant(monkeypatch)
    en = _client(app, "en").get("/seller/m?tab=orders")
    ko = _client(app, "ko").get("/seller/m?tab=orders")
    assert en.status_code == ko.status_code == 200
    ko_html = ko.get_data(as_text=True)
    assert G.walk(ko_html).html_lang == "ko"
    assert "/seller/static/orders.js" in ko_html and 'data-role="i18n-dict"' not in ko_html and "window.kt = " not in ko_html
    for text in ("주문 자동 불러오기 일시 중지", "자동 새로고침을 보류했어요. 작업을 마친 뒤 목록을 갱신하세요.", "쿠팡 연결 설정"):
        assert text in ko_html, text
    for text in ("Automatic order sync is paused", "Coupang connection settings"):
        assert text not in ko_html, text
    en_html = en.get_data(as_text=True)
    assert not check_english_screen(en_html, i18n_screens.entry("seller_console.mobile_home"), [SENTINEL])
    assert "/seller/static/orders.js" in en_html and 'data-role="i18n-dict"' in en_html and "window.kt = " in en_html
    for text in ("Automatic order sync is paused", "Auto-refresh is paused. Refresh the list when you are done.",
                 "Coupang connection settings", "Manage all orders →"):
        assert text in en_html, text
    couriers = json.loads(re.search(r'<script id="tm-courier-catalog" type="application/json">(.*?)</script>', en_html, re.S).group(1))
    by_code = {row["coupang_code"]: row for row in couriers}
    assert by_code["CJGLS"]["name"] == "CJ Logistics" and by_code["HANJIN"]["name"] == "Hanjin Express"
    assert not HANGUL.search(json.dumps(couriers, ensure_ascii=False))
    monkeypatch.setattr(i18n, "lookup", lambda *a, **k: None)
    assert _client(app, "ko").get("/seller/m?tab=orders").get_data() == ko.get_data()


# ── 4. 스크립트 ──────────────────────────────────────────────────────────────
def test_every_korean_literal_in_orders_js_has_an_english_entry():
    src = (SRC / JS_REL).read_text(encoding="utf-8")
    dictionary = i18n.js_dictionary()
    rep = G.js_hangul_report(src, dictionary)
    assert not rep["missing"], f"사전에 없는 kt 문장: {rep['missing'][:5]}"
    assert rep["bare"] == list(JS_BARE_ALLOWED[JS_REL]), f"kt 밖 한글: {rep['bare']}"
    assert len(set(rep["ok"])) >= 170
    for key in set(rep["ok"]):
        entry = dictionary[key]
        forms = list(entry.values()) if isinstance(entry, dict) else [entry]
        assert forms and all(text and not HANGUL.search(text) for text in forms), key
        for text in forms:                                                   # 끼우는 자리는 원문과 같다(개수 문장의 one만 {n}을 뺄 수 있다)
            assert set(re.findall(r"\{(\w+)\}", text)) <= set(re.findall(r"\{(\w+)\}", key)), key
    # 한국어 화면에는 kt가 없다 — 스크립트가 제 손으로 받은 글자를 그대로 돌려주는 함수를 둔다(자리만 채운다)
    # 공용 스크립트(seller.js)도 같은 이름을 `var`로 둔다 — `const`로 두면 두 번째 선언에서 스크립트가 통째로 멈춘다
    assert "var kt = (typeof kt === 'function') ? kt : (" in src and "var ktn = (typeof ktn === 'function') ? ktn : (" in src
    assert not re.search(r"\b(?:const|let)\s+ktn?\b", src)
    # 템플릿 글자(`…${값}…`)에 한글이 남아 있지 않다 — 사전을 거칠 수 없는 모양이다
    for lit in G.js_literals(src):
        assert not (HANGUL.search(lit["text"]) and "${" in lit["raw"]), lit["raw"][:60]


def _template_calls():
    """주문 템플릿이 `tx`·`txn`으로 부르는 문장 — (원문, 자리)."""
    call = re.compile(r"""\btxn?\(\s*'((?:[^'\\\n]|\\.)*)'((?:[^()]|\([^()]*\))*)\)""")
    found = set()
    for name in TEMPLATES:
        text = (SRC / "seller_console/templates" / name).read_text(encoding="utf-8")
        for m in call.finditer(text):
            ctx = re.search(r"_ctx\s*=\s*'([^']*)'", m.group(2))
            found.add((m.group(1), ctx.group(1) if ctx else None))
    return found


# ── 5. 사전 ──────────────────────────────────────────────────────────────────
def test_catalog_covers_the_screen_and_has_no_orphans():
    names = list(i18n_screens.catalogs(EP)) + [i18n.SHELL_CATALOG]
    calls = _template_calls()
    assert len(calls) >= 170
    missing = sorted(ko for ko, ctx in calls if not i18n.lookup(ko, names, ctx))
    assert not missing, f"템플릿 문장이 사전에 없다: {missing[:5]}"
    assert i18n.lookup("취소", names, "order status") == "Canceled" and i18n.lookup("취소", names) == "Cancel"   # 상태 이름 ≠ 단추
    js = G.js_hangul_report((SRC / JS_REL).read_text(encoding="utf-8"), i18n.js_dictionary())
    used = {ko if not ctx else f"{ko}{i18n.CTX_SEP}{ctx}" for ko, ctx in calls} | set(js["ok"])
    screen = i18n.catalog("orders")
    orphans = sorted(set(screen) - used)
    assert not orphans, f"화면 사전에 쓰지 않는 문장이 있다: {orphans[:8]}"
    # 서버 문장 사전 — 틀은 전부 `MESSAGE_FRAMES`에 있고, 택배사 이름은 진짜 목록의 이름이고, 화면 사전과 겹치지 않는다
    server = i18n.catalog("orders_server")
    assert not set(server) & set(screen)
    frames = [key for key in server if re.search(r"\{\w+\}", key)]
    assert len(frames) == 40 and set(frames) <= set(i18n.MESSAGE_FRAMES)
    from src.seller_console.orders import coupang_courier_rules, sync_service, tracking_claim
    from src.seller_console.orders.courier_catalog import get_courier_catalog
    from src.seller_console.orders.models import SYNC_HOLDS
    known = {row["name"] for row in get_courier_catalog(include_dynamic=True)}
    for name in ("CJ대한통운", "한진택배", "롯데택배", "로젠택배", "우체국택배", "대한통운[합병]"):
        assert name in known and name in server, name
    for text in (sync_service.SYNC_NOT_SHARED, sync_service.SYNC_TOO_SOON, sync_service.SYNC_NOT_READY, sync_service.TRACK_NOT_OPEN,
                 sync_service.TRACK_NO_KEYS, *tracking_claim._MESSAGES.values(), coupang_courier_rules.NO_SPEC_LABEL,
                 *(hold + ". 마켓에서 확인하세요." for hold in SYNC_HOLDS.values())):
        assert text in server, text
    assert coupang_courier_rules.UNSUPPORTED_LABEL in screen and set(SYNC_HOLDS.values()) <= set(screen)
    # 서버 문장은 로그인 없이 받는 브라우저 사전에 싣지 않는다
    public = i18n.js_dictionary()
    assert not [key for key in server if key in public and key not in screen and public[key] == server[key]
                and not any(key in i18n.catalog(n) for n in i18n.catalog_names() if n not in i18n.SERVER_ONLY_CATALOGS)]
    assert "전송 기록이 부족해 자동 대조할 수 없습니다. 재전송하지 말고 쇼피파이 관리자에서 출고 내역을 직접 확인하세요." not in public


# ── 6. JSON ──────────────────────────────────────────────────────────────────
def _answers(app, monkeypatch, lang, referer=PAGE):
    _plant(monkeypatch)
    c = _client(app, lang)
    out = []
    for call in seeds.order_api_calls():
        kw = {k: v for k, v in call.items() if k not in ("method", "path")}
        r = c.open(call["path"], method=call["method"], headers={"Referer": referer} if referer else {}, **kw)
        out.append((call["path"], r.status_code, r.get_json(silent=True)))
    return out


def _said(payload) -> list[str]:
    """답의 사람용 문장 — 맨 위와 `results`의 줄마다."""
    rows = payload.get("results") if isinstance(payload, dict) else None
    rows = list(rows.values()) if isinstance(rows, dict) else rows if isinstance(rows, list) else []
    return [row[key] for row in [payload, *rows] if isinstance(row, dict)
            for key in ("error", "message", "last_sync") if isinstance(row.get(key), str) and row[key]]


def test_order_json_messages_follow_the_calling_screen(app, monkeypatch):
    ko = _answers(app, monkeypatch, "ko")
    en = _answers(app, monkeypatch, "en")
    assert len(ko) == len(en) >= 30
    spoken = 0
    for (path, ko_status, ko_body), (_p, en_status, en_body) in zip(ko, en):
        assert ko_status == en_status and isinstance(en_body, dict), path
        assert not G.hangul_in_api(en_body, sentinels=[SENTINEL]), (path, en_body)
        ko_said, en_said = _said(ko_body), _said(en_body)
        assert len(ko_said) == len(en_said), path
        for a, b in zip(ko_said, en_said):
            assert HANGUL.search(a) and not HANGUL.search(b) and i18n.KO_MARK not in b, (path, a, b)
            spoken += 1
        strip = lambda body: json.dumps({k: v for k, v in body.items() if k not in ("error", "message", "results")}, sort_keys=True)
        assert strip(ko_body) == strip(en_body), path                      # 문장 말고는 한 칸도 안 바뀐다
    assert spoken >= 35
    # 부른 화면이 한국어(수집 목록) · 다른 사이트 · 부른 화면 없음 = 영어 모드여도 받은 그대로
    for referer in ("/seller/collect/history", "https://evil.example/seller/orders", "/seller/guide/business", ""):
        assert _answers(app, monkeypatch, "en", referer) == ko, referer
    # 폰 홈 주문 칸이 부른 동기화 · 송장 · 재조회 주소는 영어, 그 밖의 일괄 상태 변경 등은 한국어 그대로
    mobile_paths = {"/seller/orders/sync", "/seller/orders/sync/failed", "/seller/orders/sync/status",
                    "/seller/orders/coupang/EN-03/tracking", "/seller/orders/coupang/EN-01/tracking/recheck"}
    mobile_ans = _answers(app, monkeypatch, "en", "/seller/m?tab=orders")
    assert [row for row in mobile_ans if row[0] in mobile_paths] == [row for row in en if row[0] in mobile_paths]
    assert [row for row in mobile_ans if row[0] == "/seller/orders/bulk/status"] == [
        row for row in ko if row[0] == "/seller/orders/bulk/status"]


def test_order_json_sentences(app, monkeypatch):
    """문장 몇 줄을 글자 그대로 — 동기화 결과(마켓마다) · 못 가는 상태 길 · 택배사 코드 · 미리보기의 줄 번호."""
    said = {}
    for path, _status, body in _answers(app, monkeypatch, "en"):
        said.setdefault(path, []).extend(_said(body))
    assert sorted(said["/seller/orders/sync"]) == [
        "2 saved, 1 kept as already shipped, 1 on hold for split shipments or number conflicts. Check in the market.",
        "Could not read orders. Check the connection and permissions.",
        "The sync did not finish for some or all markets."]
    assert "An order cannot go straight from ‘New’ to ‘Delivered’." in said["/seller/orders/coupang/EN-01/status"]
    assert said["/seller/orders/11st/EN-06/status"] == ["An order cannot go straight from ‘Canceled’ to ‘In transit’."]
    tracking = said["/seller/orders/coupang/EN-03/tracking"]
    assert tracking[0] == ("Coupang needs a courier code — CJ Logistics looks like a courier name. "
                           "Enter the courier code (letters and numbers) from Coupang Wing.")
    assert tracking[1] == "Coupang does not list this courier code — NOSUCHCODE"
    assert tracking[2] == "Korea Express (KOREX) merged or closed and Coupang no longer accepts it — choose another courier"
    assert tracking[3].startswith("Coupang’s format: ") and " — length entered: 2" in tracking[3]
    preview = said["/seller/orders/bulk/tracking/preview"]
    for text in ("Select 1 to 200 orders.", "Check the order details on row 1.", "The order on row 1 was not found. Sync again.",
                 "Order EN-04 is not waiting to ship. Check its status.",
                 "For order EN-06, enter the tracking number in the market’s seller center."):
        assert text in preview, text
    assert any(text.startswith("EN-03 · ") and "Coupang Wing" in text for text in preview)     # 「주문번호 · 사유」— 번호는 두고 사유만
    assert said["/seller/orders/coupang/EN-01/tracking/recheck"] == ["The order status changed. Refresh the order list."]


def test_say_response_leaves_data_alone(app, monkeypatch):
    """나가는 길목은 문장 칸만 본다 — 주문 · 미리보기 `items`는 화면이 그대로 되돌려 보내 대조하는 값이라 건드리지 않는다."""
    from flask import jsonify
    body = {"ok": True, "error": "", "message": "마켓에서 확인한 송장을 주문에 반영했습니다.", "last_sync": "3분 전 · 일부만 완료",
            "items": [{"order_id": "EN-02", "courier": "한진택배", "error": "주문을 찾을 수 없습니다."}],
            "results": [{"order_id": "EN-02", "error": "주문을 찾을 수 없습니다.", "error_body": "원문 그대로"}, "줄이 아닌 값"],
            "order": {"error": "주문을 찾을 수 없습니다.", "title": SENTINEL}}

    def say(cookie, referer, rule="/seller/orders/sync"):
        headers = {"Cookie": f"kgp_lang={cookie}", **({"Referer": referer} if referer else {})}
        with app.test_request_context(rule, method="POST", headers=headers):
            app.preprocess_request()
            return i18n.say_response(jsonify(body)).get_json()
    en = say("en", PAGE)
    assert en["message"] == "The tracking number confirmed by the market is now on the order."
    assert en["last_sync"] == "3 min ago · partly finished" and en["error"] == ""
    assert en["results"] == [{"order_id": "EN-02", "error": "Order not found.", "error_body": "원문 그대로"}, "줄이 아닌 값"]
    assert en["items"] == body["items"] and en["order"] == body["order"]
    assert say("en", "/seller/m?tab=orders") == en
    for cookie, referer in (("ko", PAGE), ("ko", "/seller/m?tab=orders"), ("en", ""), ("en", "/seller/collect/history"), ("en", "/seller/markets")):
        assert say(cookie, referer) == body, (cookie, referer)
    assert say("en", PAGE, rule="/seller/markets/sync") == body               # 이 화면의 apis에 없는 주소
    assert app.after_request_funcs[None].count(i18n.say_response) == 1        # 앱마다 한 번만 건다


def test_csv_header_and_plain_error_lines(app, monkeypatch):
    """내려받는 CSV는 머리글 한 줄만 옮긴다(칸의 값은 데이터). 주문 서비스가 없을 때의 짧은 오류 한 줄도 이 화면에서는 영어다."""
    _plant(monkeypatch)
    head = {"Referer": PAGE}
    ko = _client(app, "ko").get("/seller/orders/export.csv", headers=head).get_data(as_text=True)
    en = _client(app, "en").get("/seller/orders/export.csv", headers=head).get_data(as_text=True)
    ko_head, _, ko_rows = ko.partition("\r\n")
    en_head, _, en_rows = en.partition("\r\n")
    assert ko_head == "\ufeff주문번호,마켓,상태,주문일시(한국),구매자,결제액,상품 종류,택배사,운송장번호,메모"
    assert en_head == "\ufeffOrder no.,Market,Status,Ordered (Korea time),Buyer,Amount paid,Item types,Courier,Tracking number,Note"
    assert ko_rows == en_rows and "EN-01" in en_rows
    assert _client(app, "en").get("/seller/orders/export.csv").get_data(as_text=True) == ko      # 부른 화면 없음 = 그대로
    from src.seller_console import views
    monkeypatch.setattr(views, "_get_order_sync_service", lambda: None)
    assert _client(app, "ko").get("/seller/orders/export.csv", headers=head).get_data(as_text=True) == (
        "주문 서비스가 준비 중입니다. 잠시 후 다시 시도하세요.")
    r = _client(app, "en").get("/seller/orders/export.csv", headers=head)
    assert r.status_code == 503 and r.get_data(as_text=True) == "The order service is not ready yet. Try again in a moment."
