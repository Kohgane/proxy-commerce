"""영어 2단계 — 폰 홈(/seller/m: 수집 칸 + 더보기 칸)과 처음 안내(/seller/start).

두 화면은 공용 껍데기(`_base.html`) 밖의 **제 문서**다. 1단계에서는 「통째로 한국어」로 묶여 있었다. 여기서 일부러 바꾼다 —
영어로 등록되면 그 문서가 스스로 `<html lang="en">`과 영어 본문을 낸다. 한국어 모드는 한 글자도 안 바뀐다.

가드(`test_i18n_screen_guard.py`)는 씨앗 한 가지 상태만 잰다. 여기서는 그 밖의 상태(빈 계정 · 로그인 없는 처음 안내 · 더보기
주소)와 이 화면들이 새로 들인 규칙을 본다 —
  · 폰 홈의 주문 칸(`?tab=orders`)만 아직 한국어다(등록부 `ko_query`): 그 주소는 예전 그대로 제 한국어 문서 · 쿠키도 안 바뀐다.
  · 링크 수집(`/seller/collect/quick?fmt=json`)은 제 등록이 있는 **화면 주소**다 — `fmt=json` 값을 달고 폰 홈이 부를 때만
    폰 홈의 언어를 따른다. 값 없이 연 그 화면은 제 등록(한국어) 그대로다.
  · 저장된 사유(공유로 받은 줄)는 화면에 낼 때 옮긴다 — 모르는 사유는 지어내지 않고 「KO · 」 표를 붙인다.
그린 응답과 템플릿 · 사전 파일만 읽는다(파이썬 소스 글자는 안 읽는다).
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
from tests._i18n_seeds import SENTINEL
from tests.test_i18n_screen_guard import _EN_MARKS, _client, check_english_screen

SRC = Path(__file__).resolve().parents[1] / "src"
LOCALE = SRC / "seller_console" / "locale" / "en"
HOME, START = "seller_console.mobile_home", "seller_console.onboarding_wizard"
HANGUL = re.compile(r"[\u3131-\u318E\uAC00-\uD7A3]")
USER = {"user_id": "u1", "user_email": "demo@goga.kr"}
QUICK = "/seller/collect/quick?fmt=json&u="
INBOX = "/seller/collect/share/inbox.json"


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    from src.order_webhook import app as flask_app
    flask_app.config["TESTING"] = True
    return flask_app


def _html(app, lang, path, **kw):
    r = _client(app, lang, **kw).get(path)
    assert r.status_code == 200, f"{path}: {r.status_code}"
    return r.get_data(as_text=True)


def _api(app, lang, path, referer="/seller/m", method="GET"):
    headers = {"Referer": referer} if referer else {}
    return _client(app, lang, session=USER).open(path, method=method, headers=headers).get_json()


def _catalog(name):
    return json.loads((LOCALE / f"{name}.json").read_text(encoding="utf-8"))


# ── 등록 ─────────────────────────────────────────────────────────────────────
def test_both_screens_are_registered_english():
    home, start = i18n_screens.entry(HOME), i18n_screens.entry(START)
    assert {HOME, START} <= set(i18n_screens.english_screens())
    assert home["catalogs"] == ("mobile_home", "dashboard", "orders", "orders_server", "market_names") and start["catalogs"] == ("start",)
    assert home["apis"] == ("/seller/collect/quick?fmt=json", INBOX, "/seller/collect/share/inbox/<job_id>/dismiss",
                            "/seller/orders/sync", "/seller/orders/sync/failed", "/seller/orders/sync/status",
                            "/seller/orders/<marketplace>/<order_id>/tracking", "/seller/orders/<marketplace>/<order_id>/tracking/recheck")
    assert not home["ko_query"] and not start["ko_query"] and HOME in i18n_screens.SAY_SCREENS
    assert HOME in seeds.SEEDS and not home["no_data"] and start["no_data"] and not start["apis"]
    assert home["islands"] == 1 and start["islands"] == 0
    assert not home["shell"] and not start["shell"]                       # 「통째로 한국어」 묶음에서 나왔다
    # 아직 한국어인 제 문서는 그대로 묶여 있다(계정 삭제는 영어로 등록돼 이 묶음에서 나왔다)
    for ep in ("seller_console.bookmarklet_testpage",):
        assert i18n_screens.status(ep) == "ko" and i18n_screens.shell(ep) == "ko"
    assert i18n_screens.status("seller_console.account_delete_page") == "en" and not i18n_screens.shell("seller_console.account_delete_page")
    assert "/seller/collect/quick" in i18n_screens.QUERY_APIS


def test_catalogs_are_server_only_and_reuse_the_dashboard_words():
    """두 화면은 `kt()`를 쓰지 않는다(스크립트의 문장도 서버가 그려 넣는다) — 사전을 브라우저 사전에 싣지 않는다.
    첫 화면과 같은 말(「상품 수집」「다시 수집」「(제목 없음)」)은 폰 홈 사전에 또 적지 않고 첫 화면 사전에서 읽는다."""
    assert {"mobile_home", "start"} <= i18n.SERVER_ONLY_CATALOGS
    public = i18n.js_dictionary()
    home, start, dash = _catalog("mobile_home"), _catalog("start"), _catalog("dashboard")
    for key in ("링크로<br>시작하기", "수집 중… 상품 정보를 읽고 있어요", "고가브릿지에 오신 걸 환영해요", "구글로 시작"):
        assert key in home or key in start
        assert key not in public
    for shared in ("상품 수집", "다시 수집", "(제목 없음)", "로그인이 필요합니다."):
        assert shared in dash and shared not in home, shared
    assert not set(home) & set(start)


# ── 폰 홈: 영어 ──────────────────────────────────────────────────────────────
@pytest.mark.parametrize("path", ["/seller/m", "/seller/m?tab=more", "/seller/m?tab=items", "/seller/m?lang=en"])
def test_phone_home_is_english_on_every_english_address(app, monkeypatch, path):
    plan = seeds.SEEDS[HOME](app, monkeypatch)
    html = _html(app, "en", path, session=plan["session"])
    problems = check_english_screen(html, i18n_screens.entry(HOME), plan["sentinels"])
    assert not problems, "\n  ".join(problems)
    assert "<title>gogabridj · Mobile</title>" in html
    # 수집 칸과 더보기 칸은 한 응답에 같이 실린다 — 두 칸의 제목(탭을 넘길 때 스크립트가 꽂는 글)도 영어다
    assert 'data-pane="collect" data-title="Collect products"' in html and 'data-pane="more" data-title="More"' in html
    assert "Start with<br>a link" in html and "Recently collected" in html and "(No title)" in html
    assert f"{SENTINEL} 1" in html and "12.50 USD" in html and "store.example" in html      # 사용자 데이터는 그대로
    for label in ("Home", "Collect", "Products", "Orders", "More"):
        assert f"<span>{label}</span>" in html
    assert 'aria-label="Main menu"' in html and 'aria-label="gogabridj home"' in html


def test_recent_product_titles_are_marked_as_korean_data(app, monkeypatch):
    """최근 수집 줄의 상품 제목(사용자 데이터)은 영어 문서 안에서 `lang="ko"`로 읽힌다 — 섬 예산은 그대로, 한국어 모드는 표식이 없다."""
    plan = seeds.SEEDS[HOME](app, monkeypatch)
    html = _html(app, "en", "/seller/m", session=USER)
    w = G.walk(html, plan["sentinels"])
    assert w.data_marks >= 1 and w.islands <= i18n_screens.entry(HOME)["islands"] and not w.found
    assert re.search(r'<span class="d-block text-truncate fw-semibold" lang="ko" data-i18n-data>[^<]+</span>', html)
    assert "data-i18n-data" not in _html(app, "ko", "/seller/m", session=USER)


def test_phone_home_title_follows_the_open_pane(app):
    def title(path):
        return re.search(r'data-role="m-title"[^>]*>([^<]*)<', _html(app, "en", path)).group(1)
    assert title("/seller/m") == "Collect products" and title("/seller/m?tab=orders") == "Orders" and title("/seller/m?tab=more") == "More"
    assert 'data-role="m-title" lang="ko"' not in _html(app, "en", "/seller/m")


def test_phone_home_empty_account_and_logged_out_shape(app, monkeypatch):
    """수집한 상품이 없을 때의 안내, 로그인 세션이 없을 때(계정 칸 없음)도 영어만 남는다."""
    from src.seller_console import collect_history_store as store
    monkeypatch.setattr(store, "list_items", lambda *a, **k: [])
    html = _html(app, "en", "/seller/m")
    problems = check_english_screen(html, i18n_screens.entry(HOME), ())
    assert not problems, "\n  ".join(problems)
    assert "No products collected yet. Paste a link above." in html
    assert 'data-role="more-account"' not in html
    signed = _html(app, "en", "/seller/m", session=USER)
    assert re.search(r'data-role="more-account">Account</div>', signed)
    assert "Log out</button>" in signed and "Delete account</a>" in signed


def test_more_pane_marks_only_the_language_name_as_korean(app):
    html = _html(app, "en", "/seller/m?tab=more", session=USER)
    w = G.walk(html)
    assert w.islands == 1 and w.shell_islands == 0 and not w.found
    assert re.search(r'<a href="/i18n/set\?lang=ko&[^"]*" class="btn btn-ghost kgp-sheet-lang-pill\s*" lang="ko">한국어</a>', html)
    assert ">Privacy Policy</a> · " in html and ">Terms</a> · " in html and ">Contact</a>" in html
    assert "Full desktop console" in html and "Collect on iPhone" in html and "Install the gogabridj app" in html
    assert "<strong>Add to Home Screen</strong> to use it like an app." in html


def test_phone_home_scripts_carry_english_sentences(app):
    """진행 한 줄 · 실패 안내 · 공유로 받은 줄은 스크립트가 꽂는다 — 서버가 그 문장을 영어로 그려 넣는다. 버튼과 결과 말이 맞는다."""
    html = _html(app, "en", "/seller/m")
    for text in ("kgpJobLine.show('Collecting… reading the product details')", "kgpJobLine.done('Collected — opening the product card')",
                 "kgpJobLine.fail('Could not collect')", "kgpJobLine.fail('Connection lost')", ">Paste a product link.</div>",
                 'data-role="m-collect-retry">Collect again</button>', 'href="/seller/billing">View plans</a>',
                 "'Could not save — '", "b.textContent = 'Close';",
                 "'Saving 1 shared link — it will show up here shortly.'", "' shared links — they will show up here shortly.'"):
        assert text in html, text
    assert re.search(r'data-role="m-collect-go"><i [^>]*></i> Collect</button>', html)
    for script in G.walk(html).inline_scripts:
        rep = G.js_hangul_report(script, {})
        assert not rep["bare"] and not rep["missing"] and not rep["ok"]


# ── 폰 홈: 한국어는 그대로 ───────────────────────────────────────────────────
@pytest.mark.parametrize("lang", ["ko", ""])
def test_phone_home_korean_mode_has_no_english_marks(app, monkeypatch, lang):
    plan = seeds.SEEDS[HOME](app, monkeypatch)
    for path in ("/seller/m", "/seller/m?tab=more", "/seller/m?tab=orders"):
        html = _html(app, lang, path, session=plan["session"])
        w = G.walk(html)
        assert w.html_lang == "ko" and not w.islands, path
        assert not [m for m in _EN_MARKS if m in html], path
        assert "<title>고가브릿지 · 모바일</title>" in html
    html = _html(app, lang, "/seller/m", session=plan["session"])
    for text in ("<h1>링크로<br>시작하기</h1>", "(제목 없음)", "kgpJobLine.show('수집 중… 상품 정보를 읽고 있어요')",
                 "n ? ('공유로 받은 ' + n + '건을 담는 중이에요 — 잠시 뒤 여기 나타나요.') : '';", "li.textContent = '담지 못했어요 — ' +",
                 'kgp-sheet-lang-pill active">한국어</a>', 'data-role="more-account">계정</div>'):
        assert text in html, text


# ── 주문 칸도 영어 ───────────────────────────────────────────────────────────
def test_orders_pane_is_english_across_all_states(app, monkeypatch):
    """주문 칸(?tab=orders)은 공유/자체 키/빈 목록/보류/재조회/송장 입력/fallback 제목/한국어 상품명 모두 영어 가드를 통과한다."""
    from src.seller_console.orders import accounts, sync_service
    from tests.test_round7_orders_en_0101 import _plant as _plant_orders
    entry = i18n_screens.entry(HOME)

    def get_en(session=None):
        html = _html(app, "en", "/seller/m?tab=orders", session=session or seeds.ORDER_SESSION)
        return html

    # 1) 자기 키 주문 있음(결제완료·상품준비중·취소·한국어 제목 — 최근 10건)
    _plant_orders(monkeypatch)
    html = get_en()
    problems = check_english_screen(html, entry, [SENTINEL])
    assert not problems, "\n  ".join(problems)
    for text in ("New (today)", "To ship", "In transit", "Returns, refunds & exchanges",
                 "View tracking on hold →", "Brings in orders from the last 7 days.",
                 "You can also send tracking numbers right here.",
                 "Enter tracking", "Manage all orders →",
                 "Send tracking to market", "Courier", "Tracking number", "Close", "Canceled"):
        assert text in html, text
    assert "Cancel<" not in html
    assert 'lang="ko" data-i18n-data>' in html

    # 1b) 쿠팡 결제완료 · 11번가 결제완료 · 송장 보류 · 재조회 가능 줄까지 전부 검증
    _plant_orders(monkeypatch, {"rows": [
        seeds.order_row("CP-PAID", "coupang", "paid"),
        seeds.order_row("EL-PAID", "11st", "paid"),
        seeds.order_row("EN-H9", "coupang", "preparing"),
        seeds.order_row("EN-H1", "coupang", "preparing"),
    ]})
    html_branches = get_en()
    problems = check_english_screen(html_branches, entry, [SENTINEL])
    assert not problems, "\n  ".join(problems)
    for text in ("In Coupang Wing, set the order to preparing, then sync again.",
                 "Enter the tracking number in the market’s seller center.",
                 "On hold", "Recheck with market",
                 "Refresh the list after 12/31 10:00:00 KST."):
        assert text in html_branches, text

    # 2) 공유 계정(can_sync=True) + 제목/주문번호 빈 fallback 주문
    from src.seller_console import views
    orig_mo = views._mobile_orders
    monkeypatch.setattr(views, "_mobile_orders", lambda kpi: (
        dict(kpi, pending_ship=1),
        [{"marketplace": "coupang", "order_id": "", "product_name": "", "status": "paid", "store_name": "고가네"}],
        True, "", ("coupang", "smartstore", "shopify")))
    html_shared = get_en()
    problems = check_english_screen(html_shared, entry, [])
    assert not problems, "\n  ".join(problems)
    assert "Order</span>" in html_shared and "View tracking on hold →" in html_shared
    assert "Coupang · Gogane" in html_shared
    monkeypatch.setattr(views, "_mobile_orders", orig_mo)

    # 3) 빈 목록 — 공유(can_sync=True)
    _plant_orders(monkeypatch, {"rows": []})
    monkeypatch.setattr(sync_service.OrderSyncService, "can_sync", property(lambda self: True))
    html_emp_shared = get_en()
    assert not check_english_screen(html_emp_shared, entry, [])
    assert "No orders to show. Connect a market to bring your orders in here." in html_emp_shared

    # 4) 빈 목록 — 자기 키 연결(enabled / ready) · 송장 미개방 / 미연결
    _plant_orders(monkeypatch, {"rows": [], "auto": "enabled"})
    monkeypatch.setattr(sync_service.OrderSyncService, "can_sync", property(lambda self: False))
    html_emp_own = get_en()
    assert not check_english_screen(html_emp_own, entry, [])
    assert "No orders to show. Select Sync now to bring in orders from the last 7 days." in html_emp_own
    assert "Orders also come in automatically about every 30 minutes." in html_emp_own

    _plant_orders(monkeypatch, {"rows": [], "auto": "ready", "no_tracking": True})
    html_ready_no_track = get_en()
    assert not check_english_screen(html_ready_no_track, entry, [])
    assert "After the first sync, orders also come in automatically about every 30 minutes." in html_ready_no_track
    assert "Sending tracking numbers from here is not available yet. Enter them in each market’s seller center." in html_ready_no_track

    monkeypatch.setattr(sync_service, "own_tracking_open", lambda: True)
    monkeypatch.setattr(accounts, "own_ready_markets", lambda _s: [])
    html_open_no_key = get_en()
    assert not check_english_screen(html_open_no_key, entry, [])
    assert "To send tracking numbers, check the connection details saved in Connect markets." in html_open_no_key

    _plant_orders(monkeypatch, {"rows": [], "no_markets": True, "no_tracking": True})
    monkeypatch.setattr(sync_service, "own_tracking_open", lambda: False)
    monkeypatch.setattr(accounts, "own_markets", lambda _s: [])
    monkeypatch.setattr(accounts, "own_ready_markets", lambda _s: [])
    html_no_mk = get_en()
    assert not check_english_screen(html_no_mk, entry, [])
    assert "No orders to show. Enter your Coupang or Naver Smart Store keys to bring in orders from the last 7 days." in html_no_mk
    assert "Sending tracking numbers from here is not available yet." in html_no_mk


def test_shell_rule_reads_the_address_value(monkeypatch):
    assert i18n_screens.shell(HOME) == "" and i18n_screens.shell(HOME, {}) == ""
    assert i18n_screens.shell(HOME, {"tab": "orders"}) == ""
    for tab in ("more", "items", "collect", ""):
        assert i18n_screens.shell(HOME, {"tab": tab}) == ""
    assert i18n_screens.shell("seller_console.bookmarklet_testpage", {"tab": "more"}) == "ko"
    assert i18n_screens.shell("seller_console.dashboard", {"tab": "orders"}) == ""       # 다른 화면의 값은 상관없다
    patched = dict(i18n_screens.SCREENS[HOME], ko_query={"tab": ("legacy",)})
    monkeypatch.setitem(i18n_screens.SCREENS, HOME, patched)
    assert i18n_screens.shell(HOME, {"tab": "legacy"}) == "ko"
    assert i18n_screens.shell(HOME, {"tab": "orders"}) == ""


# ── 이 화면이 부르는 JSON ────────────────────────────────────────────────────
def test_link_collect_answers_in_the_callers_language(app, monkeypatch):
    seeds.SEEDS[HOME](app, monkeypatch)
    ko_invalid = "상품 링크가 아니에요. 상품 상세 화면의 링크를 붙여 넣어 주세요."
    en_invalid = _catalog("mobile_home")[ko_invalid]
    assert _api(app, "en", QUICK + "not-a-link")["message"] == en_invalid
    assert _api(app, "en", QUICK + "not-a-link", referer="/seller/m?tab=more")["message"] == en_invalid
    assert _api(app, "en", QUICK + "not-a-link", referer="/seller/m?tab=orders")["message"] == en_invalid
    # 한국어 모드 · 한국어 화면이 부른 호출 · 부른 화면을 모르는 호출 · 남의 사이트는 한국어 그대로
    assert _api(app, "ko", QUICK + "not-a-link")["message"] == ko_invalid
    assert _api(app, "en", QUICK + "not-a-link", referer="/seller/collect/history")["message"] == ko_invalid
    assert _api(app, "en", QUICK + "not-a-link", referer="")["message"] == ko_invalid
    assert _api(app, "en", QUICK + "not-a-link", referer="https://evil.example/seller/m")["message"] == ko_invalid
    # 읽지 못한 페이지 · 이미 수집한 상품 · 이번 달 한도
    unread = _api(app, "en", QUICK + "https%3A%2F%2Fshop.example%2Fp%2F1")
    assert unread["ok"] is False and unread["message"].startswith("Could not read product details from this link.")
    assert "Goga Collector" in unread["message"]
    dup = _api(app, "en", QUICK + "https%3A%2F%2Fshop.example%2Fdup%2F1")
    assert dup["ok"] is True and dup["next"] == "/seller/m/item/m-1" and "‘Collected products’" in dup["message"]
    limit = _api(app, "en", QUICK + "https%3A%2F%2Fshop.example%2Ffull%2F1")
    assert limit["limit_reached"] is True and not HANGUL.search(limit["message"])
    assert "Free limit (30 collected products)" in limit["message"] and "upgrade to Plus" in limit["message"]
    assert "30개" in _api(app, "ko", QUICK + "https%3A%2F%2Fshop.example%2Ffull%2F1")["message"]


def test_link_collect_result_screen_keeps_its_own_registration(app, monkeypatch):
    """`fmt=json` 값 없이 연 수집 결과 화면은 어디서 넘어왔든 제 등록 그대로다 — 영어 3단계부터 영어 화면이다(한국어 안내 줄 없음)."""
    seeds.SEEDS[HOME](app, monkeypatch)
    assert i18n_screens.status("seller_console.collect_quick") == "en"
    for referer in ("/seller/m", "/seller/collect/history"):
        r = _client(app, "en", session=USER).get("/seller/collect/quick?u=not-a-link", headers={"Referer": referer})
        html = r.get_data(as_text=True)
        assert "That is not a product link." in html and "상품 링크가 아니에요." not in html
        assert G.walk(html).html_lang == "en" and i18n_screens.NOTICES[""] not in html
    r = _client(app, "ko", session=USER).get("/seller/collect/quick?u=not-a-link", headers={"Referer": "/seller/m"})
    assert "상품 링크가 아니에요." in r.get_data(as_text=True)


def test_monthly_limit_frames_cover_every_plan_wording(app):
    """이번 달 수집 한도 문장 — 앱 안(요금제로 보내지 않는다) · Free · Plus. 숫자와 요금제 이름은 그대로 끼운다."""
    cat = _catalog("mobile_home")
    frames = [f for f in i18n.MESSAGE_FRAMES if f.startswith("이번 달")]
    assert len(frames) == 3 and all(f in cat for f in frames)
    with app.test_request_context("/seller/m", headers={"Cookie": "kgp_lang=en"}):
        assert i18n.trmsg("이번 달 수집 한도(30개)를 다 썼어요 — 다음 달 1일에 다시 열려요") == \
            "You have used this month’s collection limit (30 products) — it resets on the 1st of next month"
        assert i18n.trmsg("이번 달 Plus 한도(수집 500개)를 다 썼어요 — Pro로 올리거나 다음 달 1일에 풀려요") == \
            "You have used this month’s Plus limit (500 collected products) — upgrade to Pro, or wait until it resets on the 1st of next month"
    with app.test_request_context("/seller/m", headers={"Cookie": "kgp_lang=ko"}):
        assert i18n.trmsg("이번 달 수집 한도(30개)를 다 썼어요 — 다음 달 1일에 다시 열려요").startswith("이번 달")


def test_share_inbox_reasons_are_translated_when_shown(app, monkeypatch):
    """공유로 받은 줄의 사유는 한국어로 저장돼 있다 — 폰 홈이 영어로 부를 때만 옮기고, 모르는 사유는 「KO · 」 표를 붙인다."""
    from src.services import share_inbox as SI
    seeds.SEEDS[HOME](app, monkeypatch)
    en = _api(app, "en", INBOX)
    assert en["ok"] is True and [p["id"] for p in en["pending"]] == ["p1"]
    assert [f["error"] for f in en["failed"]] == ["A server error occurred while saving — share it again.",
                                                  "Could not save after three tries — share it again.", "Could not save"]
    assert [f["host"] for f in en["failed"]] == ["shop.example"] * 3
    ko = _api(app, "ko", INBOX)
    assert [f["error"] for f in ko["failed"]] == [e or "담지 못했어요" for e in seeds.MOBILE_SHARE_ERRORS]
    # 같은 주소를 한국어 화면(수집 목록)이 부르면 한국어 그대로
    assert _api(app, "en", INBOX, referer="/seller/collect/history")["failed"] == ko["failed"]
    monkeypatch.setattr(SI, "for_user", lambda _ids: {"pending": [], "recent_done": 0, "failed": [
        {"id": "f9", "host": "shop.example", "error": "마켓이 준 한국어 원문 사유", "at": "x"}]})
    assert _api(app, "en", INBOX)["failed"][0]["error"] == i18n.KO_MARK + "마켓이 준 한국어 원문 사유"
    assert _api(app, "en", "/seller/collect/share/inbox/no-such-row/dismiss", method="POST") == {"ok": False}


# ── 처음 안내 ────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("session", [None, USER])
def test_start_wizard_is_english(app, monkeypatch, session):
    from src.seller_console import market_credentials as mc
    monkeypatch.setattr(mc, "is_connected", lambda sid, market: market == "coupang")
    html = _html(app, "en", "/seller/start", session=session)
    problems = check_english_screen(html, i18n_screens.entry(START), ())
    assert not problems, "\n  ".join(problems)
    assert "<title>New here? · gogabridj</title>" in html
    for text in ("title: 'Welcome to gogabridj'", "title: 'Start with business registration'", "title: 'Start with a social account'",
                 "title: 'Connect a market'", "title: 'Install Goga Collector'", "title: 'Collect on your phone'",
                 "title: 'Collect your first product'", "label: 'Get started'", "label: 'Next'", "label: 'Later · Next'",
                 "label: 'Continue with Google'", "label: 'Continue with Naver'",
                 "label: 'Continue with Kakao'", "label: 'Continue with Apple'", "Do this later · Go to dashboard →",
                 "<b>What is a ‘market connection’?</b>", "<code>/link</code> followed by your connection key once", "<b>@gogaBridz_bot</b>"):
        assert text in html, text
    assert ("const LOGGED_IN = true;" if session else "const LOGGED_IN = false;") in html
    assert ("const MARKETS = 1;" if session else "const MARKETS = 0;") in html


@pytest.mark.parametrize("lang", ["ko", ""])
def test_start_wizard_korean_mode_is_untouched(app, lang):
    html = _html(app, lang, "/seller/start")
    w = G.walk(html)
    assert w.html_lang == "ko" and not [m for m in _EN_MARKS if m in html]
    for text in ("<title>처음이신가요? · 고가브릿지</title>", "title: '고가브릿지에 오신 걸 환영해요'", "label: '구글로 시작'",
                 "'그 쇼핑몰에 <b>자동으로 올릴 수</b> 있어요. 그래서 꼭 한 번은 연결이 필요해요 — 차근차근 같이 해봐요.',",
                 "secondary: { label: '다음', cls: 'btn-ghost', act: 'next' }"):
        assert text in html, text
    assert "Welcome to gogabridj" not in html


def test_every_catalog_sentence_is_used_by_a_template_or_a_frame():
    """사전에 적은 문장은 템플릿이 부르거나(글자 그대로), 아래층 문장(틀 · 저장된 사유)이다 — 쓰이지 않는 줄을 남기지 않는다."""
    templates = "\n".join((SRC / "seller_console" / "templates" / name).read_text(encoding="utf-8") for name in
                          ("mobile_home.html", "onboarding_wizard.html", "partials/_share_inbox.html"))
    server = set(i18n.MESSAGE_FRAMES) | set(seeds.MOBILE_SHARE_ERRORS) | {
        "담았어요.", "상품 링크가 아니에요. 상품 상세 화면의 링크를 붙여 넣어 주세요.",
        "이 링크에서는 상품 정보를 읽지 못했어요. 상품 상세 화면인지 확인해 주세요. 테무·아마존 같은 곳은 컴퓨터의 고가수집기로 담으면 잘 돼요.",
        "이미 담은 상품이에요. ‘수집한 상품’에서 볼 수 있어요.",
        "수집은 됐지만 이력 저장에 실패했습니다. 다시 시도해주세요.",
        "상품을 담았어요. ‘수집한 상품’에서 확인하고 고칠 수 있어요."}
    unused = []
    for name in ("mobile_home", "start"):
        for key in _catalog(name):
            ko = key.split(i18n.CTX_SEP)[0]
            if ko in server:
                continue
            if f'tx("{ko}"' not in templates and f"tx('{ko}'" not in templates:
                unused.append(f"{name}: {key}")
    assert not unused, unused


# ── 실제 브라우저: 영어 글자가 넘치지 않고, 스크립트가 영어 문장을 꽂는다 ────────
def _serve(app, lang, session=USER):
    """브라우저 요청을 전부 테스트 클라이언트가 답한다 — 소켓도 바깥 호출도 없다."""
    from urllib.parse import urlsplit

    def handler(route):
        url = urlsplit(route.request.url)
        if url.netloc != "localhost":
            return route.abort()
        c = _client(app, lang, session=session)
        r = c.open(url.path + ("?" + url.query if url.query else ""), method=route.request.method,
                   headers={"Referer": route.request.headers.get("referer", "")})
        route.fulfill(status=r.status_code, headers={"Content-Type": r.headers.get("Content-Type", "text/html")}, body=r.get_data())
    return handler


_PROBE = r"""() => {
  const vis = el => { const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && !el.closest('[hidden]'); };
  const out = {overflow: document.documentElement.scrollWidth - window.innerWidth, clipped: [], small: []};
  document.querySelectorAll('body *').forEach(el => {
    if (!vis(el) || el.closest('script,style,.text-truncate')) return;
    if (![...el.childNodes].some(n => n.nodeType === 3 && n.data.trim())) return;
    const r = el.getBoundingClientRect();
    if ((el.scrollWidth > el.clientWidth + 1 && getComputedStyle(el).overflowX !== 'visible') || r.right > window.innerWidth + 1 || r.left < -1)
      out.clipped.push((el.innerText || '').trim().slice(0, 40));
  });
  document.querySelectorAll('button, a.btn, a.m-card, a.kgp-mnav-item, a.kgp-mtab-item, input, summary').forEach(el => {
    if (vis(el) && el.getBoundingClientRect().height < 43.5) out.small.push((el.innerText || el.id || el.className).trim().slice(0, 40));
  });
  return out;
}"""


@pytest.mark.skipif(not _pw.chromium_hits(), reason="크로미움 없음 — 정직하게 skip")
@pytest.mark.parametrize("width", [320, 390, 768, 1024, 1440])
def test_english_text_fits_at_five_widths(app, monkeypatch, width):
    from playwright.sync_api import sync_playwright
    from src.services import share_inbox as SI
    from tests.test_round7_orders_en_0101 import _plant as _plant_orders
    seeds.SEEDS[HOME](app, monkeypatch)
    _plant_orders(monkeypatch)
    real = SI.for_user(None)
    monkeypatch.setattr(SI, "for_user", lambda _ids: dict(real, failed=real["failed"] + [
        {"id": "f9", "host": "shop.example", "error": "마켓이 준 한국어 원문 사유", "at": "x"}]))
    with sync_playwright() as pw:
        browser = pw.chromium.launch(**_pw.launch_opts())
        try:
            page = browser.new_page(viewport={"width": width, "height": 800})
            page.set_default_timeout(15000)
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.route("**/*", _serve(app, "en", session=seeds.ORDER_SESSION))
            page.goto("http://localhost/seller/m", wait_until="domcontentloaded")
            page.wait_for_selector('[data-role="share-inbox"]:not([hidden])')
            inbox = page.inner_text('[data-role="share-inbox"]')
            assert "Saving 1 shared link — it will show up here shortly." in inbox
            assert "Could not save — shop.example · Could not save after three tries — share it again." in inbox
            # 옮기지 못한 사유는 작은 KO 표와 lang="ko"로 감싸인다
            assert page.inner_text('[data-role="share-inbox"] span[lang="ko"]').strip() == "마켓이 준 한국어 원문 사유"
            assert page.inner_text('[data-role="share-inbox"] small.kgp-msg-ko') == "KO"
            page.click('[data-role="m-collect-go"]')
            assert page.inner_text('[data-role="m-collect-result"]') == "Paste a product link."
            page.fill("#mUrl", "not-a-link")
            page.click('[data-role="m-collect-go"]')
            page.wait_for_selector('[data-role="m-collect-retry"]')
            assert page.inner_text('[data-role="m-collect-result"] .pc-status') == \
                "That is not a product link. Paste the link from a product detail screen."
            assert page.inner_text('[data-role="m-collect-retry"]') == "Collect again"
            probe = page.evaluate(_PROBE)
            touch = width < 768        # 44px 터치 타깃은 폰 폭의 약속이다 — 넓은 화면의 작은 버튼은 한국어와 같은 기존 크기
            assert probe["overflow"] <= 0 and not probe["clipped"] and not (touch and probe["small"]), f"수집 칸 {width}: {probe}"
            page.goto("http://localhost/seller/m?tab=orders", wait_until="domcontentloaded")
            page.wait_for_selector('[data-mobile-track]')
            probe = page.evaluate(_PROBE)
            assert probe["overflow"] <= 0 and not probe["clipped"] and not (touch and probe["small"]), f"주문 칸 {width}: {probe}"
            page.click('[data-mobile-track]')
            page.wait_for_selector('#mobileTracking[open]')
            dlg = page.inner_text('#mobileTracking')
            assert "Enter tracking" in dlg and "Choose a courier" in dlg
            assert "CJ Logistics" in (page.text_content('#mobileTracking select[name=courier]') or "")
            assert "Send tracking to market" in dlg and "Close" in dlg
            probe = page.evaluate(_PROBE)
            assert probe["overflow"] <= 0 and not probe["clipped"] and not (touch and probe["small"]), f"송장 창 {width}: {probe}"
            page.click('#mobileTracking button[onclick*="close"]')
            page.goto("http://localhost/seller/m?tab=more", wait_until="domcontentloaded")
            page.evaluate("document.querySelectorAll('details').forEach(d => { d.open = true; })")
            probe = page.evaluate(_PROBE)
            assert probe["overflow"] <= 0 and not probe["clipped"] and not (touch and probe["small"]), f"더보기 칸 {width}: {probe}"
            page.goto("http://localhost/seller/start", wait_until="domcontentloaded")
            titles = []
            for step in range(6):                                   # 12-30 사용성 2차 10: 로그인한 판매자에게 로그인 단계는 없다
                page.evaluate(f"goStep({step})")
                titles.append(page.inner_text("#panel h1"))
                probe = page.evaluate(_PROBE)
                assert probe["overflow"] <= 0 and not probe["clipped"], f"처음 안내 {step}단계 {width}: {probe}"
                assert not HANGUL.search(page.inner_text("body")), f"처음 안내 {step}단계에 한글"
            assert titles == ["Welcome to gogabridj", "Start with business registration",
                              "Connect a market", "Install Goga Collector", "Collect on your phone",
                              "Collect your first product"]
            assert not errors, errors
        finally:
            browser.close()


@pytest.mark.skipif(not _pw.chromium_hits(), reason="크로미움 없음")
@pytest.mark.parametrize("market", ["coupang", "smartstore", "shopify"])
def test_mobile_english_courier_submission(app, monkeypatch, market):
    from playwright.sync_api import expect, sync_playwright

    seeds.SEEDS[HOME](app, monkeypatch)
    seeds.patch_orders(monkeypatch, [seeds.order_row("EN-01", market, "preparing")])
    if market == "shopify":
        from src.seller_console import views
        monkeypatch.setattr(views, "_track_markets", lambda svc: ("shopify",))
    sent = []

    def capture(route):
        req = route.request
        sent.append((req.method, req.url, req.post_data_json))
        route.fulfill(json={"ok": True, "local_ok": True})

    with sync_playwright() as pw:
        browser = pw.chromium.launch(**_pw.launch_opts())
        try:
            page = browser.new_page(viewport={"width": 390, "height": 844})
            page.set_default_timeout(5000)
            page.route("**/*", _serve(app, "en", session=seeds.ORDER_SESSION))
            page.route("**/tracking", capture)
            page.goto("http://localhost/seller/m?tab=orders", wait_until="domcontentloaded")
            button = page.locator(f'[data-mobile-track="{market}"]')
            button.click()
            dialog = page.locator("#mobileTracking")
            choices = dialog.locator("select[name=courier]")
            if market != "shopify":
                assert choices.locator("option:disabled").count() > 0
            choices.select_option(label="CJ Logistics")
            dialog.locator("input[name=tracking_no]").fill("000123456789")
            dialog.locator("button[type=submit]").click()
            expect(dialog).to_be_hidden()
            expect(button).to_be_disabled()
            assert sent == [("POST", f"http://localhost/seller/orders/{market}/EN-01/tracking",
                             {"courier": "CJ대한통운" if market == "shopify" else "CJGLS", "tracking_no": "000123456789"})]
        finally:
            browser.close()


@pytest.mark.skipif(not _pw.chromium_hits(), reason="크로미움 없음")
def test_desktop_shopify_courier_selection_and_edit(app, monkeypatch):
    from playwright.sync_api import expect, sync_playwright
    from src.seller_console import views

    seeds.patch_orders(monkeypatch, [seeds.order_row("EN-01", "shopify", "preparing")])
    monkeypatch.setattr(views, "_track_markets", lambda svc: ("shopify",))
    sent = []

    def capture(route):
        sent.append(route.request.post_data_json["courier"])
        route.fulfill(json={"ok": False, "tracking_not_sent": True, "error": "Not sent"})

    with sync_playwright() as pw:
        browser = pw.chromium.launch(**_pw.launch_opts())
        try:
            page = browser.new_page()
            page.set_default_timeout(5000)
            page.route("**/*", _serve(app, "en", session=seeds.ORDER_SESSION))
            page.route("**/tracking", capture)
            page.goto("http://localhost/seller/orders", wait_until="domcontentloaded")
            page.evaluate("""() => new Promise(resolve => {
                document.getElementById('trackingModal').addEventListener(
                    'shown.bs.modal', () => resolve(true), {once: true});
                openTrackingModal('shopify', 'EN-01');
            })""")
            courier = page.locator("#tm-courier")
            courier.fill("CJ Logistics")
            page.locator("#tm-courier-listbox button").filter(has_text="CJ Logistics").first.click()
            expect(courier).to_have_value("CJ Logistics")
            page.fill("#tm-tracking-no", "000123456789")
            save = page.locator("#trackingSaveButton")
            save.click()
            expect(page.locator("#trackingModalFeedback")).to_be_visible()
            assert sent == ["CJ대한통운"]
            courier.fill("Custom Carrier")
            with page.expect_response("**/tracking"):
                save.click()
            expect(save).to_be_enabled()
            assert sent == ["CJ대한통운", "Custom Carrier"]
        finally:
            browser.close()
