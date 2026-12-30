"""영어 2단계 — 첫 화면(/seller/dashboard · /seller/).

가드(`test_i18n_screen_guard.py`)는 씨앗 한 가지 상태(관리자 · 손댈 것이 든 계정)만 잰다. 여기서는 그 밖의 상태(빈 계정 ·
상품만 있고 손댈 것이 없는 계정 · 묶음을 못 읽었을 때 · 공개 가입자의 「내 스토어」)와 이 화면이 새로 들인 규칙을 본다 —
줄(오늘 할 일 · 돌아가는 것 · 최근 동작 · 「오늘 누를 것」)은 **화면에 낼 때** 옮긴다(만든 값 · 저장된 값은 한국어 그대로) ·
틀에 끼는 값이 한국어로 남으면 그 값만 `lang="ko"` · 「다시 수집」「버리기」 주소는 부른 화면의 언어를 따른다.
그린 응답과 템플릿 · 사전 파일만 읽는다.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from src.seller_console import home_i18n, i18n, i18n_screens
from tests import _i18n_guard as G
from tests import _i18n_seeds as seeds
from tests._i18n_seeds import SENTINEL
from tests.test_i18n_screen_guard import _client, check_english_screen

SRC = Path(__file__).resolve().parents[1] / "src"
EP, PATH = "seller_console.dashboard", "/seller/dashboard"
BOTH = ((EP, PATH), ("seller_console.index", "/seller/"))
HANGUL = re.compile(r"[\u3131-\u318E\uAC00-\uD7A3]")


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    from src.order_webhook import app as flask_app
    flask_app.config["TESTING"] = True
    return flask_app


def _get(app, lang, path=PATH, **kw):
    r = _client(app, lang, **kw).get(path)
    return r, r.get_data(as_text=True)


def _main(html, sentinels=(SENTINEL,)):
    return G._strip(re.search(r"<main\b.*?</main>", html, re.S).group(0), list(sentinels))


def _en_ctx(app, path=PATH):
    return app.test_request_context(path, headers={"Cookie": "kgp_lang=en"})


def test_both_addresses_are_registered_english_with_a_seed():
    for ep, _path in BOTH:
        entry = i18n_screens.entry(ep)
        assert ep in i18n_screens.english_screens() and ep in seeds.SEEDS and not entry["no_data"]
        assert entry["catalogs"] == ("dashboard", "dashboard_owner", "market_names", "markets") and not entry["scripts"]
        assert entry["apis"] == ("/seller/admin/today-cards.json", "/seller/collect/<item_id>/recollect",
                                 "/seller/collect/<item_id>/discard")
    # 이 화면은 kt()를 쓰지 않는다 — 두 사전 다 브라우저 사전에 싣지 않는다(관리자 카드의 문장도 안 나간다)
    assert {"dashboard", "dashboard_owner"} <= i18n.SERVER_ONLY_CATALOGS
    public = i18n.js_dictionary()
    for name in ("dashboard_owner",):
        assert not set(i18n.catalog(name)) & set(public), "관리자 카드 문장이 공개 사전에 실렸다"
    tpl = (SRC / "seller_console/templates/dashboard.html").read_text(encoding="utf-8")
    assert "kt(" not in tpl and "ktn(" not in tpl


@pytest.fixture
def started(monkeypatch):
    """시작 안내가 끝난 계정 — 빈 화면의 원래 문장을 본다."""
    from src.seller_console import onboarding
    monkeypatch.setattr(onboarding, "start_steps", lambda *a, **k: [])


@pytest.mark.parametrize("ep,path", BOTH)
def test_first_visit_steps_are_english(app, ep, path):
    r, html = _get(app, "en", path)
    assert r.status_code == 200 and check_english_screen(html, i18n_screens.entry(ep), []) == []
    assert '<span class="console-kpi-label">Get started · Road</span>' in html and "Collect your first product" in html
    assert '<span class="hb-hero-num" data-role="hb-start-left">3</span><span class="hb-hero-unit"> steps left</span>' in html


@pytest.mark.parametrize("ep,path", BOTH)
def test_empty_account_is_english(app, started, ep, path):
    r, html = _get(app, "en", path)
    assert r.status_code == 200 and check_english_screen(html, i18n_screens.entry(ep), []) == []
    assert "<title>Home (Dashboard) | " in html
    assert '<h1 class="kgp-mtop-title" data-role="m-title">Dashboard</h1>' in html
    assert '<span class="console-kpi-label">Today · Road</span>' in html
    assert ('<span class="hb-hero-num hb-hero-zero">0</span><span class="hb-hero-unit"> items</span>'
            '<span class="hb-clear-note">Nothing needs your attention today</span>') in html
    assert '<i class="bi bi-plus-lg"></i> Collect products</a>' in html
    assert ">Market status last checked: no record</span>" in html
    assert '<p class="hb-none visually-hidden" data-role="hb-attention-none">None</p>' in html
    assert 'aria-label="Product status"' in html and '<h2 class="hb-title">Product status</h2>' in html
    for k, word in (("collected", "Collected"), ("registered", "Listed"), ("unregistered", "Not listed"), ("attn", "Needs attention")):
        assert re.search(rf'data-role="hb-tile-{k}"[^>]*>\s*<span class="hb-tile-k">{word}</span><b class="hb-tile-v">0</b>', html), k
    assert '<p class="hb-none">No records</p>' in html
    assert '<p class="hb-empty-market">No markets to show. <a class="kgp-tap" href="/seller/markets/connect">Connect a market →</a></p>' in html
    assert ">Image translation</span>" in html and ">Photo polishing</span>" in html
    assert 'data-role="hb-owner-today"' not in html                 # 관리자 카드는 관리자에게만
    # 스크립트의 문장도 서버가 영어로 그려 넣는다
    for text in ("'Show less'", "'Show more'", "'Queuing…'", "'Discarding…'", "'Could not read the response (HTTP ' + r.status + ')'",
                 "'Done'", "'Could not complete that'", "'Could not complete that — try again in a moment'"):
        assert text in html, text
    assert not HANGUL.search(_main(html, ()))


def test_korean_mode_keeps_the_korean_screen(app, started, monkeypatch):
    """한국어 모드는 예전 그대로 — 빈 계정도, 줄이 든 계정도(줄은 만든 값 그대로 나간다)."""
    _r, html = _get(app, "ko")
    for text in ("<title>대시보드 | ", '<span class="console-kpi-label">오늘 할 일 · 로드</span>',
                 '<span class="hb-hero-num hb-hero-zero">0</span><span class="hb-hero-unit">건</span><span class="hb-clear-note">오늘은 손댈 게 없어요</span>',
                 '<i class="bi bi-plus-lg"></i> 상품 수집</a>', ">마켓 상태 마지막 조회 기록 없음</span>",
                 '<p class="hb-none">기록 없음</p>', "more.textContent = open ? '접기' : more.getAttribute('data-label') || '더 보기';",
                 "error: '응답을 읽지 못했어요 (HTTP ' + r.status + ')'"):
        assert text in html, text
    assert "Collect products" not in html and 'lang="ko"' not in re.search(r"<main\b.*?</main>", html, re.S).group(0)
    seeds.SEEDS[EP](app, monkeypatch)
    _r, html = _get(app, "ko", admin=True)
    for text in ('<span class="hb-todo-x">수집 실패 · 3회 시도 후 멈춤 · 자동 재수집 3회를 다 썼어요 — 「원본에서 다시 수집」</span>',
                 f'<span class="hb-todo-x">등록 보류 — {seeds.DASHBOARD_HOLD_REASON}</span>',
                 '<span class="hb-today-name">스마트스토어 — 셰고가</span>',
                 '<span class="hb-today-n" data-role="hb-today-n"><b>3</b>단계 중 2단계 바로 가능</span>',
                 "첫 단계 품절 처리 · 7분 전 기준</span>", "n.appendChild(document.createTextNode('단계' + (c.todo_n ? ' 중 ' + c.now_n + '단계 바로 가능' : '')));",
                 '<span class="hb-mname text-truncate">고가네</span>', "<div class=\"hb-mkt\">쿠팡 · 연결</div>"):
        assert text in html, text
    assert "count_html" not in html and "Collection failed" not in html


def test_account_with_todos_reads_in_english(app, monkeypatch):
    plan = seeds.SEEDS[EP](app, monkeypatch)
    r, html = _get(app, "en", admin=True)
    entry = i18n_screens.entry(EP)
    assert r.status_code == 200 and check_english_screen(html, entry, plan["sentinels"]) == []
    assert re.search(r'<span class="hb-hero-num" data-role="hb-attention-n">\d+</span><span class="hb-hero-unit"> items</span>', html)
    rows = dict(re.findall(r'<span class="hb-todo-t text-truncate"(?: lang="ko" data-i18n-data)?>([^<]*)</span><span class="hb-todo-x">(.*?)</span>\s*<span class="hb-todo-acts">',
                           html, re.S))
    # 줄마다 — 상품 제목(사용자 데이터)은 그대로, 줄은 영어
    want = {
        f"{SENTINEL} 0": "Coupang·Gogane: Rejected · Last checked ",
        f"{SENTINEL} 1": "Chezgoga: Sales banned · Last checked ",
        f"{SENTINEL} 2": "Could not send the detail page to Coupang·Woojoo",
        f"{SENTINEL} 3": "Could not send the description to Gocosmos",
        f"{SENTINEL} 4": "Collection failed · stopped after 3 tries · all 3 automatic retries are used up — open the product and collect it again from the source",
        f"{SENTINEL} 5": "Collection failed · could not read the price or gallery · no automatic retry — open the product and collect it again from the source",
        f"{SENTINEL} 6": "Collector is not running — open the console tab on your PC · waiting to be collected again for 10 days",
        f"{SENTINEL} 8": "Listing on hold — the server did not accept it",
        f"{SENTINEL} 9": f'Listing on hold — <span lang="ko">{seeds.DASHBOARD_HOLD_REASON}</span>',
        f"{SENTINEL} L0": "Coupang (Gogane) — approval rejected · image spec · not checked yet",
        f"{SENTINEL} L1": "Coupang (Woojoo) — approval rejected · trademark (manual review) · Last checked ",
        "PC collector": "Open the console tab on your PC — 1 item is waiting to be collected again · disconnected for 3 hours · v1.5.160",
        "Scheduler tick": "Tick stopped for 95 minutes — last tick ",
    }
    for title, text in want.items():
        assert title in rows and rows[title].startswith(text), (title, rows.get(title))
    assert "check is out of date" in rows[f"{SENTINEL} L1"]
    assert "(KST) · cause unknown → check the Render email and /health/deep first" in rows["Scheduler tick"]
    # 틀에 끼는 값만 한국어로 남는다(마켓이 준 사유 원문 · 상표 이름) — 그 값만 섬이고 섬 예산 안
    assert f'Needs review — <span lang="ko">{SENTINEL} 상표</span>' in html and "2 photos suggested for removal" in html
    # 단추와 접힌 줄
    assert '<button type="button" class="hb-todo-go" data-role="hb-recollect" data-id="dash-4">Collect again</button>' in html
    assert '<button type="button" class="hb-todo-go" data-role="hb-discard" data-id="dash-6">Discard</button>' in html
    assert re.search(r'data-role="hb-todo-go" href="[^"]+">View</a>', html)
    assert re.search(r'aria-expanded="false">Show \d+ more rows</button>', html)
    # 돌아가는 것
    for line in ("<li>Sending 3 items</li>", "<li>1 image waiting for translation</li>", "<li>1 item waiting to be collected again · for 3 days</li>",
                 "<li>PC collector · disconnected for 3 hours · v1.5.160</li>"):
        assert line in html, line
    assert re.search(r"<li>last tick \d\d:\d\d · 95 minutes ago</li>", html) and "<summary class=\"hb-fold-sum\">In progress <b>5</b></summary>" in html
    # 최근 동작
    for line in ("Gogane status check → Rejected", "Chezgoga status check → Sales banned", "11st status check → Listed",
                 "Could not send the detail page to Coupang", "Could not send the description to Naver"):
        assert f'<span class="hb-rtext">{line}</span>' in html, line
    # 마켓 카드 — 계정 · 마켓 이름은 정한 영어 이름, 연결 세 갈래
    for name, line in (("Gogane", "Coupang · Connected"), ("Woojoo", "Coupang · Not connected"), ("Chezgoga", "Naver Smart Store · Connected"),
                       ("Gocosmos", "Naver Smart Store · —")):
        assert re.search(rf'<span class="hb-mname text-truncate">{name}</span>\s*</div>\s*<div class="hb-mkt">{line}</div>', html), name
    assert '<span class="hb-mcard-k">Live</span>' in html and re.search(r'<span class="[^"]*">Pending (?:<a |\d)', html) and re.search(r"Last checked (?:\d\d-\d\d )?\d\d:\d\d</div>", html)   # 자정 직후엔 어제 시각이라 날짜가 붙는다
    assert re.search(r">Market status last checked (?:\d\d-\d\d )?\d\d:\d\d</span>", html)
    # 관리자의 「오늘 누를 것」
    assert 'aria-label="Today’s actions"' in html and '<span class="hb-today-name">Naver Smart Store — Chezgoga</span>' in html
    assert '<span class="hb-today-n" data-role="hb-today-n"><b>3</b> steps, 2 ready now</span>' in html
    assert '<span class="hb-today-n" data-role="hb-today-n"><b>1</b> step, 1 ready now</span>' in html
    assert ">First step: Mark sold out · as of 7 minutes ago</span>" in html
    assert ">First step: Resume sales · as of 1 day ago · recounting</span>" in html
    assert '<span class="hb-today-name">Coupang price matching</span><span class="hb-meta">Two accounts · by bundle</span>' in html
    assert "if (n && c.count_html) n.innerHTML = c.count_html;" in html and "'단계'" not in html


def test_account_with_products_and_nothing_to_do(app, monkeypatch):
    """상품은 있고 손댈 것은 없는 계정 — 공개 가입자(자기 마켓만 「내 스토어」로), 단수 한 건씩."""
    from src.seller_console import home_bundles as HB
    from src.seller_console import market_pick
    rows = [r for r in seeds.dashboard_rows() if r["id"] in ("dash-10", "dash-11")]
    monkeypatch.setattr(HB, "_rows", lambda _ids: [dict(r) for r in rows])
    monkeypatch.setattr(HB, "_ledger_rejections", lambda *a, **k: [])
    monkeypatch.setattr(market_pick, "session_is_shared", lambda *a, **k: False)
    # 다른 테스트가 남긴 신호 · 대기열이 섞이지 않게: PC 수집기 신호 없음 · 대기열 비어 있음 · 틱 정상
    from datetime import datetime, timezone
    from src.db import image_translate_queue_pg as q
    from src.services import coupang_detail_refresh as cdr
    from src.services import ext_heartbeat as hb
    from src.services import naver_detail_refresh as ndr
    from src.services import tick_watch as tw

    class _NoBeat:
        def state_get(self, _key):
            return None
    monkeypatch.setattr(hb, "_st", lambda: _NoBeat())
    monkeypatch.setattr(cdr, "queue_rows", lambda *a, **k: [])
    monkeypatch.setattr(ndr, "queue_rows", lambda *a, **k: [])
    monkeypatch.setattr(q, "counts", lambda *a, **k: {"queued": 0, "running": 0})
    monkeypatch.setattr(q, "day_count", lambda *a, **k: 0)
    real_tick = tw.status
    monkeypatch.setattr(tw, "status", lambda *a, **k: real_tick(leases=[], runs={"web": {tw.TICK: {"last_at": datetime.now(timezone.utc).isoformat()}}}))
    r, html = _get(app, "en")
    assert r.status_code == 200 and check_english_screen(html, i18n_screens.entry(EP), [SENTINEL]) == []
    assert '<span class="hb-hero-num hb-hero-zero">0</span><span class="hb-hero-unit"> items</span>' in html
    assert re.search(r'data-role="hb-tile-collected"[^>]*>\s*<span class="hb-tile-k">Collected</span><b class="hb-tile-v">2</b>', html)
    assert re.search(r'data-role="hb-tile-registered"[^>]*>\s*<span class="hb-tile-k">Listed</span><b class="hb-tile-v">1</b>', html)
    assert "<li>1 item waiting to be collected again · for 3 days</li>" in html and "<li>PC collector · no signal on record</li>" in html
    # 최근 동작 — 수집 · 등록 · 보냄 · 다듬기 묶음(두 장) · 상태 조회(공개 가입자에겐 마켓 이름)
    texts = re.findall(r'<span class="hb-rtext">(.*?)</span>', html)
    for line in ("Collected", "Listed on Coupang", "Description sent to Naver", "Detail page sent to Coupang",
                 "Polishing done · 2 photos", "Coupang status check → Approved", "Naver Smart Store status check → Pending approval"):
        assert line in texts, (line, ' | '.join(texts))
    assert f'>{SENTINEL} 11</a>' in html
    # 공개 가입자 = 「내 스토어」 카드(오너 계정 이름은 안 나온다)
    assert '<span class="hb-mname text-truncate">My store</span>' in html and "Gogane" not in html and "Chezgoga" not in html
    assert re.search(r'<div class="hb-mkt">(Coupang|Naver Smart Store|11st) · (Connected|Not connected)</div>', html)
    one = [dict(rows[0], extra={"attn": {"fail": "수집 실패 · 1회 시도 후 멈춤 · 자동 재수집 1회를 다 썼어요 — 「원본에서 다시 수집」"}}, attn_n=1)]
    monkeypatch.setattr(HB, "_rows", lambda _ids: [dict(r) for r in one])
    _r, html = _get(app, "en")
    assert '<span class="hb-hero-num" data-role="hb-attention-n">1</span><span class="hb-hero-unit"> item</span>' in html
    assert "Collection failed · stopped after 1 try · the only automatic retry is used up — open the product and collect it again from the source" in html


def test_failed_bundles_say_so_in_english(app, monkeypatch):
    from src.seller_console import home_bundles as HB

    def boom(_ids):
        raise RuntimeError("no rows")
    monkeypatch.setattr(HB, "_rows", boom)
    _r, html = _get(app, "en")
    assert check_english_screen(html, i18n_screens.entry(EP), []) == []
    assert html.count('<span class="hb-num hb-num-muted">Could not check</span>') >= 4
    _r, html = _get(app, "ko")
    assert html.count('<span class="hb-num hb-num-muted">확인 못 함</span>') >= 4


def test_korean_product_titles_are_marked_as_korean_data(app, monkeypatch):
    """영어 문서 안의 상품 제목(사용자 데이터)은 `lang="ko"`로 읽힌다 — 섬 예산은 그대로, 한국어 모드는 표식이 없다."""
    plan = seeds.SEEDS[EP](app, monkeypatch)
    r, html = _get(app, "en", admin=True)
    w = G.walk(html, plan["sentinels"])
    assert r.status_code == 200 and w.data_marks >= 2 and w.islands <= i18n_screens.entry(EP)["islands"]
    assert re.search(rf'<span class="hb-todo-t text-truncate" lang="ko" data-i18n-data>{SENTINEL} 0</span>', html)
    assert re.search(rf'<a class="hb-rtitle text-truncate" href="[^"]+" lang="ko" data-i18n-data>{SENTINEL}', html)
    # 우리가 붙인 제목(수집기 · 틱)은 영어라 표식이 없다
    assert '<span class="hb-todo-t text-truncate">PC collector</span>' in html
    _r, ko = _get(app, "ko", admin=True)
    assert "data-i18n-data" not in ko and f'<span class="hb-todo-t text-truncate">{SENTINEL} 0</span>' in ko
    with _en_ctx(app):
        assert str(i18n.ko_data("가방")) == ' lang="ko" data-i18n-data' and i18n.ko_data("Backpack") == "" and i18n.ko_data(None) == ""
    with app.test_request_context("/seller/orders", headers={"Cookie": "kgp_lang=en"}):      # 등록하지 않은 화면 = 빈 글자
        assert i18n.ko_data("가방") == ""


def test_lines_are_translated_only_when_shown_on_the_english_screen(app):
    """만든 값(저장된 줄)은 한국어 그대로다 — 영어로 등록된 화면의 영어 모드에서 화면에 낼 때만 옮긴다."""
    stored = "수집 실패 · 3회 시도 후 멈춤 · 자동 재수집 3회를 다 썼어요 — 「원본에서 다시 수집」"
    home = {"attention": {"n": 1, "todo": [{"id": "a", "title": "제목", "text": stored, "kind": "collect_fail", "url": "/x"}]},
            "running": {"n": 1, "lines": ["보내는 중 1건"]}, "recent": [{"at": "12-24 10:00", "text": "수집", "title": "제목", "id": "a"}],
            "markets": {"rows": [{"slot": "coupang:gogane", "name": "고가네", "market_ko": "쿠팡"}]}, "products": {"error": "확인 못 함"}}
    cards = [{"store": "chezgoga", "label": "셰고가", "todo_n": 2, "now_n": 0, "first": "자리 비우기", "age": "방금", "stale": False}]
    assert home_i18n.display(home) is home and home_i18n.cards(cards) is cards and home_i18n.line(stored) is stored       # 요청 밖
    for headers, path in (({"Cookie": "kgp_lang=ko"}, PATH), ({"Cookie": "kgp_lang=en"}, "/seller/orders"), ({}, PATH)):
        with app.test_request_context(path, headers=headers):
            assert home_i18n.display(home) is home and home_i18n.cards(cards, paint=True) is cards and home_i18n.plain(stored) is stored
    with _en_ctx(app):
        out = home_i18n.display(home)
        assert out is not home and home["attention"]["todo"][0]["text"] == stored                # 받은 객체는 안 건드린다
        todo = out["attention"]["todo"][0]
        assert str(todo["text"]) == "Collection failed · stopped after 3 tries · all 3 automatic retries are used up — open the product and collect it again from the source"
        assert todo["title"] == "제목"                                                           # 상품 제목은 사용자 데이터
        assert [str(x) for x in out["running"]["lines"]] == ["Sending 1 item"] and str(out["recent"][0]["text"]) == "Collected"
        assert out["markets"]["rows"][0]["name"] == "Gogane" and out["markets"]["rows"][0]["market_ko"] == "Coupang"
        assert out["products"]["error"] == "Could not check"
        card = home_i18n.cards(cards, paint=True)[0]
        assert (card["label"], card["first"], card["age"]) == ("Chezgoga", "Free up slots", "just now")
        assert card["count_html"] == "<b>2</b> steps, 0 ready now" and card["meta"] == "First step: Free up slots · as of just now"
        assert "count_html" not in home_i18n.cards(cards)[0] and "count_html" not in cards[0]
        # 모르는 문장은 지어내지 않는다 — 한국어 그대로 두고 lang="ko"; 값에 든 태그 글자는 이스케이프된다
        assert str(home_i18n.line("처음 보는 문장 <b>")) == '<span lang="ko">처음 보는 문장 &lt;b&gt;</span>'
        assert str(home_i18n.line("등록 보류 — <i>사유</i>")) == 'Listing on hold — <span lang="ko">&lt;i&gt;사유&lt;/i&gt;</span>'
        assert home_i18n.plain("등록 보류 — 사유 · 수집 실패") == "Listing on hold — 사유 · Collection failed"
        assert str(home_i18n.line("마지막 조회 12-24 10:30 · 조회 낡음")) == "Last checked 12-24 10:30 · check is out of date"


def test_api_messages_follow_the_calling_screen(app, monkeypatch):
    """「다시 수집」「버리기」 · 카드 숫자 주소 — 영어 첫 화면이 부르면 영어, 한국어 화면(수집 목록)이 부르면 한국어 그대로."""
    from src.seller_console import views
    seeds.SEEDS[EP](app, monkeypatch)
    item = {"id": "it1", "seller_id": "u1", "url": "", "title": SENTINEL, "extra_json": json.dumps({"discarded": {"at": "x"}})}
    monkeypatch.setattr(views, "_get_owned_item", lambda item_id: dict(item) if item_id == "it1" else None)
    en, ko = {"Referer": PATH}, {"Referer": "/seller/collect/history"}
    c = _client(app, "en", admin=True)
    cases = (("/seller/collect/nope/recollect", {"mode": "queue"}, 404, "Item not found.", "항목을 찾을 수 없습니다."),
             ("/seller/collect/nope/discard", {}, 404, "Item not found.", "항목을 찾을 수 없습니다."),
             ("/seller/collect/it1/recollect", {}, 400, "Cannot collect again because there is no source URL.", "원본 주소가 없어 다시 수집할 수 없어요."),
             ("/seller/collect/it1/discard", {}, 409, "This product is already discarded.", "이미 버린 상품이에요."))
    for path, body, code, want_en, want_ko in cases:
        r = c.post(path, json=body, headers=en)
        assert r.status_code == code and r.get_json()["error"] == want_en, (path, r.get_json())
        for headers in (ko, {}):                                    # 한국어 화면이 불렀거나 부른 화면을 모르면 한국어
            assert c.post(path, json=body, headers=headers).get_json()["error"] == want_ko, path
        assert _client(app, "ko", admin=True).post(path, json=body, headers=en).get_json()["error"] == want_ko
    # 성공 문장 — 단추 이름(Discard · Collect again)과 같은 낱말
    item["extra_json"] = "{}"
    from src.seller_console import collect_history_store
    monkeypatch.setattr(collect_history_store, "update", lambda *a, **k: True)
    assert c.post("/seller/collect/it1/discard", json={}, headers=en).get_json()["message"] == "Discarded — you can restore it from the discarded products list in Collected products"
    assert c.post("/seller/collect/it1/discard", json={}, headers=ko).get_json()["message"] == "버렸어요 — 「버린 상품 보기」에서 되살릴 수 있어요"
    item["url"] = "https://example.com/p/1"
    monkeypatch.setattr(views, "_enrich_queue_position", lambda item_id: 3)
    monkeypatch.setattr(views, "_server_refetch_kind", lambda url: "")
    got = c.post("/seller/collect/it1/recollect", json={"mode": "queue"}, headers=en).get_json()
    assert got["ok"] and got["message"] == "Collects again automatically once Goga Collector is running on your PC (position 3 in the queue)"
    got = c.post("/seller/collect/it1/recollect", json={"mode": "queue"}, headers=ko).get_json()
    assert got["message"] == "PC 고가수집기가 켜지면 자동으로 다시 보강됩니다 (대기 3번째)"
    # 카드 숫자 — 영어 화면엔 꽂을 두 줄까지, 한국어 화면엔 예전 값 그대로
    cards = c.get("/seller/admin/today-cards.json", headers=en).get_json()["cards"]
    assert cards[0]["label"] == "Chezgoga" and cards[0]["first"] == "Mark sold out" and cards[0]["count_html"] == "<b>3</b> steps, 2 ready now"
    assert cards[1]["meta"] == "First step: Resume sales · as of 1 day ago · recounting"
    cards = c.get("/seller/admin/today-cards.json", headers=ko).get_json()["cards"]
    assert cards[0]["label"] == "셰고가" and cards[0]["first"] == "품절 처리" and "count_html" not in cards[0] and "meta" not in cards[0]
    r = _client(app, "en", session={"user_id": "u2", "user_email": "s@goga.kr", "user_role": "seller"}).get(
        "/seller/admin/today-cards.json", headers=en)
    assert r.status_code == 403 and r.get_json()["error"] == "Admins only."


def test_catalog_covers_what_the_producers_say(app):
    """줄을 만드는 쪽이 쓰는 낱말(상태 · 반려 갈래 · 첫 단계 이름 · 계정 이름)과 틀의 열쇠가 사전에 다 있다."""
    from src.pipeline import reject_watch
    from src.seller_console import home_bundles as HB
    from src.seller_console import listing_status as LS
    from src.services import owner_today
    names = list(i18n_screens.entry(EP)["catalogs"]) + [i18n.SHELL_CATALOG]
    have = set()
    for n in names:
        have |= set(i18n.catalog(n))
    missing = [k for k in home_i18n.frame_keys() if k not in have]
    assert not missing, f"틀의 열쇠가 사전에 없다: {missing}"
    words = set(LS.COUPANG_WORDS.values()) | {w for _st, w in LS.NAVER_STATES.values()} | {"등록됨"}
    words |= {k["ko"] for k in reject_watch.REJECTION_KINDS.values()} | set(owner_today.LABEL.values())
    words |= {n for _s, n, _m in HB.MARKET_ROWS} | {m for _s, _n, m in HB.MARKET_ROWS} | {m for _s, m in HB.MY_MARKETS} | {"내 스토어"}
    with _en_ctx(app):
        left = sorted(w for w in words if HANGUL.search(home_i18n.plain(w)))
        assert not left, f"영어 첫 화면에 한국어로 남는 낱말: {left}"
        # 상태 낱말은 틀(이름 + 상태)에서도 다 풀린다
        for w in sorted(set(LS.COUPANG_WORDS.values()) | {w for _st, w in LS.NAVER_STATES.values()} | {"등록됨"}):
            assert not HANGUL.search(home_i18n.plain(f"쿠팡·고가네 {w}")), w
        for n, form in ((1, "1 minute ago"), (5, "5 minutes ago")):
            assert home_i18n.plain(f"{n}분 전") == form
        assert home_i18n.plain("3시간 전") == "3 hours ago" and home_i18n.plain("2일 전") == "2 days ago"
        assert home_i18n.plain("PC 수집기 · 연결 10:30 · v1.5.160") == "PC collector · connected 10:30 · v1.5.160"
        assert home_i18n.plain("PC 수집기 · 끊김 12분") == "PC collector · disconnected for 12 minutes"
        assert home_i18n.plain("확인 필요 — Nike · Adidas") == "Needs review — Nike · Adidas"
