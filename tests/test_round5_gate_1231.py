"""tests/test_round5_gate_1231.py — 5차 손질 마지막 점검에서 고친 것이 다시 풀리지 않게.

증상(실측 390px · 1280px):
- 「최근 보낸 기록」·「자주 묻는 질문」·「답변 품질」·북마클릿 비교 표가 폰에서 560px 폭이라 상태·답변·단추가 화면 밖에 있었다.
- 고객 메시지 화면(/seller/messaging)에서 왼쪽 메뉴에 켜진 줄이 없었다.
- 마켓 연결 안내의 준비 중 마켓(Amazon · eBay · Shopee)에 개발자 말이 남아 있었고, 그림에 「KEY」·「gogabridj」·「저장 OK」가 있었다.
- 공용 스토어를 함께 쓰는 사람(관리자 아님)의 마켓 줄에 네이버 원문(「토큰 발급 실패 — HTTP 403 …」)이 보였다.
- 수집한 상품 편집 화면의 관리자 전용 자리 넷이 로그인 역할 글자만 보고 있었다(메일·정본 id로 관리자인 오너에게 안 보임).
- 대화 상자 머리의 닫기(×)가 손가락 화면에서 32px였다.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CSS = (ROOT / "src/static/app.css").read_text(encoding="utf-8")
TPL = ROOT / "src/seller_console/templates"
MARK = "/* ── 12-31 5차 마무리: 폰에서 옆으로 밀어야 보이던 표 넷"
END = "/* ── 12-30 터치·표 남은 것 세 가지"
NEW = CSS.split(MARK, 1)[1].split(END, 1)[0] if MARK in CSS and END in CSS else ""

_CHANNELS = [{"name": "email", "status": "ok", "detail": ""}, {"name": "kakao_alimtalk", "status": "error", "detail": ""}]
_LOG = [
    {"sent_at": "2026-12-30T01:05:00+00:00", "locale": "ko", "channel": "kakao_alimtalk", "event": "order_shipped",
     "status": "fail", "error": "send_returned_false"},
    {"sent_at": "2026-12-30T02:10:00+00:00", "locale": "zh-CN", "channel": "email", "event": "order_received",
     "status": "ok", "error": ""},
]
_LOG_LABELS = ["시각", "채널", "안내 종류", "언어", "상태"]


def _tpl(name: str) -> str:
    return (TPL / name).read_text(encoding="utf-8")


def _visible(html: str) -> str:
    html = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", html)
    html = re.sub(r"(?s)<!--.*?-->", " ", html)
    return re.sub(r"\s+", " ", re.sub(r"(?s)<[^>]+>", " ", html))


def _main(html: str) -> str:
    m = re.search(r"(?is)<main\b.*?</main>", html)
    return m.group(0) if m else html


@pytest.fixture
def client(tmp_path, monkeypatch):
    """로그인 없는 테스트 클라이언트(인증 OFF = 오너 화면). 고객 문의 저장소는 임시 폴더."""
    monkeypatch.setenv("CS_FAQ_FALLBACK_PATH", str(tmp_path / "cs_faq.jsonl"))
    monkeypatch.setenv("CS_INBOX_FALLBACK_PATH", str(tmp_path / "cs_inbox.jsonl"))
    monkeypatch.setenv("CS_QUALITY_FALLBACK_PATH", str(tmp_path / "cs_quality.jsonl"))
    monkeypatch.setenv("SERVER_OUTBOUND_IP", "192.0.2.7")                       # 화면이 서버 주소를 밖에 물어보지 않게
    from src.order_webhook import app
    return app.test_client()


def _seed(client, monkeypatch):
    from src.cs_bot.faq_store import FAQEntry
    import src.cs_bot.quality_logger as Q
    from src.messaging import router as R
    monkeypatch.setattr(R.MessageRouter, "channels_status", lambda self: [dict(c) for c in _CHANNELS])
    monkeypatch.setattr(R.MessageLog, "recent", lambda self, n=50: [dict(r) for r in _LOG])
    r = client.post("/seller/cs/faq", data={"action": "create", "category": "refund", "language": "ko", "question": "환불할 수 있나요?",
                                            "keywords": "환불, 취소",
                                            "answer_template": "받으신 뒤 7일 안에 가능해요. 상품을 받은 상태 그대로 보내 주시면 확인한 뒤 환불해 드려요."})
    assert r.status_code == 200
    faq = FAQEntry(faq_id="faq_3f9a1c2b7d", category="general", language="ko", question="배송은 얼마나 걸리나요?",
                   keywords=["배송"], answer_template="3~5일 걸려요.")
    rows = [{"faq": faq, "score": 0.31, "hits": 4, "last_final": "보통 4일 걸려요."}]
    monkeypatch.setattr(Q, "get_low_quality_records", lambda threshold=0.5, limit=20: rows)


# ── CSS · 템플릿 계약 ───────────────────────────────────────────────────────
def test_new_css_block_sits_beside_the_table_rules_and_keeps_house_rules():
    assert CSS.count(MARK) == 1 and NEW.strip()
    assert not CSS.rstrip().endswith(NEW.rstrip())                              # 파일 끝에 덧붙이지 않았다
    for banned in ("border-radius: 50%", "clip-path", "polygon(", "var(--line)", "tabular-nums", "!important",
                   "position: fixed", "transition"):
        assert banned not in NEW, banned
    rules = re.sub(r"(?s)/\*.*?\*/", "", "/*" + NEW)                           # 주석을 뺀 규칙만
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(|\d+px", rules.replace("767.98px", "").replace("768px", "")), rules
    for cls in ("tc-wide", "tc-form", "tc-inset"):                              # 새로 붙인 이름마다 규칙이 있다
        assert re.search(r"\." + cls + r"\b[^{}]*\{", NEW), cls
    assert ".modal-header .btn-close { box-sizing: border-box; width: var(--touch-min); height: var(--touch-min); }" in NEW
    assert "--touch-min: 44px" in CSS


def test_four_phone_tables_are_card_tables_with_named_cells():
    msg = _tpl("messaging.html")
    assert '<table class="table table-sm table-hover mb-0 small table-cards tc-inset">' in msg
    for name in _LOG_LABELS:
        assert msg.count(f'data-label="{{{{ tx(\'{name}\') }}}}"') == 1, name   # 영어 화면에서는 이름이 영어로 바뀐다
    assert "[" + ", ".join("'{{ tx('%s') }}'" % name for name in ("시각", "채널", "안내 종류", "언어", "상태")) + "].forEach((name, i) => { tr.cells[i].dataset.label = name; });" in msg   # 새로고침으로 그린 줄도 같은 이름
    faq = _tpl("cs_faq.html")
    assert '<table class="table table-sm mb-0 table-cards">' in faq and '<td class="cardcell-actions tc-wide">' in faq
    for name in ("문의 종류", "언어", "질문", "찾는 말", "답변"):
        assert faq.count(f'data-label="{{{{ tx(\'{name}\') }}}}"') == 1, name
    quality = _tpl("cs_quality.html")
    assert '<table class="table table-sm mb-0 table-cards">' in quality and '<td class="cardcell-actions tc-wide">' in quality
    for name in ("질문", "문의 종류", "언어", "추천 답변과 비슷한 정도", "쓰인 횟수"):
        assert quality.count(f'data-label="{{{{ tx(\'{name}\') }}}}"') == 1, name
    book = _tpl("bookmarklet.html")
    assert '<table class="table table-sm mb-0 align-middle table-cards">' in book
    assert book.count('class="cardcell-title"') == 4 and book.count('data-label="고가수집기"') == 4 and book.count('data-label="북마클릿"') == 4
    assert book.count('class="fw-semibold text-decoration-none ms-1 kgp-tap">고가수집기 설치하기 →</a>') == 1   # 문단 끝 링크도 44px 누름 자리


# ── 왼쪽 메뉴 ───────────────────────────────────────────────────────────────
@pytest.mark.parametrize("path,label", [("/seller/messaging", "고객 메시지"), ("/seller/cs/messaging", "고객 메시지"),
                                        ("/seller/cs/inbox", "고객 문의"), ("/seller/cs/faq", "고객 문의")])
def test_menu_lights_the_line_of_the_screen_you_are_on(path, label):
    from src.seller_console import nav
    tree = nav.tree(path, owner_ok=True)
    on = [(g["key"], it["label"]) for g in tree for it in g["items"] if it["active"]]
    assert on == [("orders", label)], on
    assert [g["key"] for g in tree if g["open"]] == ["orders"]
    hidden = nav.tree(path, owner_ok=False)                                     # 이 줄이 안 보이는 사람에게는 아무 줄도 켜지 않는다
    assert not [it for g in hidden for it in g["items"] if it["active"]]


# ── 마켓 연결 안내 ──────────────────────────────────────────────────────────
def test_market_guide_has_no_developer_words_for_a_seller(monkeypatch):
    monkeypatch.setenv("SERVER_OUTBOUND_IP", "192.0.2.7")                       # 화면이 서버 주소를 밖에 물어보지 않게(시험은 망을 쓰지 않는다)
    from src.order_webhook import app
    c = app.test_client()
    with c.session_transaction() as s:
        s.update(user_id="r5gate-guide", user_email="r5gate-guide@example.com", user_role="seller")
    resp = c.get("/seller/markets/guide")
    assert resp.status_code == 200
    html = _main(resp.get_data(as_text=True))
    text = _visible(html)
    for bad in ("OAuth", "LWA", "RuName", "SP-API", "리프레시", "토큰", "partner_id", "partner_key", "shop_id",
                "gogabridj", "저장 OK", "App registration"):
        assert bad not in text, bad
    assert ">KEY<" not in html and ">키</text>" in html                          # 그림 속 글자도 한국어
    # 「Token」은 마켓 화면에 적힌 이름을 따옴표로 옮긴 자리에만 남는다.
    outside = re.sub(r"‘[^’]*’", " ", text)
    assert "token" not in outside.lower()
    for good in ("고가브릿지", "저장 완료", "갱신 키", "판매 계정 연결", "판매자용 앱 만들기", "Amazon 화면에는 ‘Refresh Token’이라고 적혀 있어요"):
        assert good in text, good


def test_market_guide_rows_keep_their_shape():
    from src.seller_console.market_guide import MARKET_GUIDE
    by = {g["key"]: g for g in MARKET_GUIDE}
    assert by["amazon"]["label"] == "Amazon" and by["amazon"]["status"] == by["ebay"]["status"] == "planned"
    for key in ("amazon", "ebay", "shopee"):
        g = by[key]
        assert len(g["flow"]) == 4 and g["flow"][-1] == "여기에 저장"
        assert all(s["t"] and s["d"] for s in g["steps"]) and all(f["env"] and f["label"] and f["where"] for f in g["fields"])
    assert [f["env"] for f in by["amazon"]["fields"]] == ["AMAZON_LWA_CLIENT_ID", "AMAZON_LWA_CLIENT_SECRET",
                                                        "AMAZON_REFRESH_TOKEN", "AMAZON_MARKETPLACE_ID"]   # 저장 이름은 그대로


# ── 스마트스토어 사유: 공용 스토어를 함께 쓰는 사람 ─────────────────────────
def test_shared_store_viewer_gets_one_plain_line_and_admin_keeps_the_raw_answer(monkeypatch):
    from src.seller_console import smartstore_routing as R
    from src.seller_console import upload_dispatcher as U
    raw = "토큰 발급 실패 — HTTP 403 GW.IP_NOT_ALLOWED"
    monkeypatch.setattr(R, "_viewer_is_admin", lambda: False)
    for why, state in ((raw, "fail"), ("실측 꺼짐 — SMARTSTORE_LIVE_PROBE=0이라 토큰을 발급해 보지 않았어요", "off"),
                       ("확인 실패 — HTTPSConnectionPool(host='api.commerce.naver.com')", "")):
        out = R.seller_why(why, state)
        assert out == R.SELLER_UNCONFIRMED == U._ss_shared_why(why, state) == "스마트스토어 연결이 아직 확인되지 않았어요."
    assert R.seller_why("키 없음 — NAVER_CHEZGOGA_CLIENT_ID 를 설정하세요", "no_creds") == R.SELLER_NO_KEY
    assert R.seller_why("", "fail") == ""
    monkeypatch.setattr(R, "_viewer_is_admin", lambda: True)
    assert R.seller_why(raw, "fail") == raw


def test_market_row_badge_is_a_short_word_not_the_raw_head(monkeypatch):
    from src.seller_console import smartstore_routing as R
    raw = "토큰 발급 실패 — HTTP 403 GW.IP_NOT_ALLOWED"
    monkeypatch.setattr(R, "probe_all", lambda **kw: [])
    monkeypatch.setattr(R, "approved", lambda st="": False)
    monkeypatch.setattr(R, "status_text", lambda st="": raw)
    monkeypatch.setattr(R, "probe", lambda st="", **kw: {"ok": False, "state": "fail", "raw": raw})
    monkeypatch.setattr(R, "_viewer_is_admin", lambda: False)
    rows = R.store_choices()
    assert rows and all(r["pending_head"] == "연결 확인 안 됨" and r["pending_why"] == r["note"] == R.SELLER_UNCONFIRMED for r in rows)
    assert not any("토큰" in json.dumps(r, ensure_ascii=False) or "HTTP" in json.dumps(r, ensure_ascii=False) for r in rows)
    monkeypatch.setattr(R, "_viewer_is_admin", lambda: True)
    rows = R.store_choices()
    assert all(r["pending_head"] == "토큰 발급 실패" and r["pending_why"] == raw for r in rows)


# ── 수집한 상품 편집 화면: 관리자 전용 자리 ─────────────────────────────────
_EXTRA = {"title": "随行盾", "price": "24", "currency": "CNY", "images": ["https://img.example/a.jpg"],
          "translate_error": "deepl:HTTP 429 quota",
          "translation_attempts": [{"provider": "deepl", "ok": False, "error": "HTTP 456"}]}


def _editor(monkeypatch, uid):
    monkeypatch.setenv("SERVER_OUTBOUND_IP", "192.0.2.7")
    from src.order_webhook import app
    from src.seller_console import views as v
    row = {"id": "r5g-1", "url": "https://detail.tmall.com/item.htm?id=1", "title": _EXTRA["title"],
           "extra_json": json.dumps(_EXTRA, ensure_ascii=False), "seller_id": uid, "created_at": "2026-12-30T00:00:00+00:00",
           "price": "24", "currency": "CNY", "status": "ok", "source": "extension", "domain": "detail.tmall.com"}
    monkeypatch.setattr(v, "_get_owned_item", lambda _id: dict(row), raising=False)
    c = app.test_client()
    with c.session_transaction() as s:
        s.update(user_id=uid, user_email=f"{uid}@example.com", user_role="seller")
    r = c.get("/seller/collect/preview/r5g-1")
    assert r.status_code == 200
    return r.get_data(as_text=True)


def test_editor_admin_only_spots_follow_the_one_admin_flag(monkeypatch):
    from src.auth import admin_resolver
    assert "session.get('user_role')" not in _tpl("collect_preview.html")       # 판정은 화면 공통 값 하나
    monkeypatch.setattr(admin_resolver, "is_admin_session", lambda sess: (sess.get("user_id") == "r5g-owner", "test"))
    owner = _editor(monkeypatch, "r5g-owner")                                   # 로그인 역할은 seller, 정본 판정으로 관리자
    assert 'id="btnPayloadPreview"' in owner and 'id="payloadPreviewOut"' in owner and "문제 해결용 정보" in owner
    assert 'data-role="translate-failed"' not in owner
    plain = _editor(monkeypatch, "r5g-seller")
    assert 'id="btnPayloadPreview"' not in plain and 'id="payloadPreviewOut"' not in plain and "문제 해결용 정보" not in plain
    assert 'data-role="translate-failed"' in plain and "HTTP 4" not in _visible(_main(plain))


# ── 실브라우저 ──────────────────────────────────────────────────────────────
BROWSER = pytest.mark.skipif(not os.path.exists("/opt/pw-browsers/chromium") and not os.environ.get("KGP_REQUIRE_BROWSER"),
                             reason="브라우저 없음")


def _browser(client, width, act, touch=False):
    """Flask 테스트 클라이언트를 브라우저 뒤에 세운다. 밖으로 나가는 요청은 빈 응답."""
    pytest.importorskip("playwright.sync_api")
    from urllib.parse import urlparse
    from playwright.sync_api import sync_playwright
    from tests._pw import launch_opts
    with sync_playwright() as p:
        b = p.chromium.launch(**launch_opts())
        pg = b.new_context(viewport={"width": width, "height": 900}, has_touch=touch, is_mobile=touch).new_page()
        pg.set_default_timeout(5000)

        def handle(route):
            q = route.request
            if (urlparse(q.url).hostname or "") != "kgp.test":
                return route.fulfill(status=200, body=b"")
            path = q.url.split("kgp.test", 1)[-1]
            heads = {k: v for k, v in q.headers.items() if k in ("content-type", "x-csrf-token", "x-requested-with", "accept")}
            r = client.open(path, method=q.method, data=q.post_data_buffer, headers=heads)
            return route.fulfill(status=r.status_code, content_type=r.content_type or "text/plain", body=r.get_data())
        pg.route("**/*", handle)
        try:
            return act(pg)
        finally:
            b.close()


_TABLE = """(sel) => { const t = document.querySelector(sel), box = t.parentElement, rows = [...t.tBodies[0].rows];
    const edge = el => { const r = el.getBoundingClientRect(); return [Math.round(r.left), Math.round(r.right), Math.round(r.height)]; };
    return { over: document.documentElement.scrollWidth - innerWidth, sw: box.scrollWidth, cw: box.clientWidth,
             head: t.tHead ? getComputedStyle(t.tHead).display : '', row: getComputedStyle(rows[0]).display,
             cells: rows.flatMap(r => [...r.cells].map(edge)),
             labels: [...rows[0].cells].map(c => c.dataset.label || ''),
             before: [...rows[0].cells].filter(c => c.dataset.label).map(c => getComputedStyle(c, '::before').content),
             btns: [...t.querySelectorAll('button')].map(edge), text: t.innerText.replace(/\\s+/g, ' ') }; }"""


def _fits(got, width):
    assert got["over"] <= 0 and got["sw"] <= got["cw"], got                     # 옆으로 밀 것이 없다
    assert got["head"] == "none" and got["row"] == "flex", got                  # 머리줄을 접고 줄마다 카드
    assert all(0 <= left and right <= width for left, right, _h in got["cells"]), got
    assert got["before"] == [f'"{name}"' for name in got["labels"] if name], got  # 값 앞에 칸 이름


@BROWSER
@pytest.mark.parametrize("width", [360, 390])
def test_sent_log_is_cards_on_phones_also_after_refresh(client, monkeypatch, width):
    _seed(client, monkeypatch)

    def act(pg):
        pg.goto("http://kgp.test/seller/messaging")
        first = pg.evaluate(_TABLE, "#logTableWrap table")
        pg.evaluate("document.getElementById('logRows').textContent = ''")
        pg.locator("button", has_text="새로고침").tap()
        pg.wait_for_function("document.querySelectorAll('#logRows tr').length === 2")
        return first, pg.evaluate(_TABLE, "#logTableWrap table"), pg.evaluate(
            "[...document.querySelectorAll('aside a.active, .sidebar a.active, nav a.active')].map(a => a.textContent.trim())")
    first, again, _nav = _browser(client, width, act, touch=True)
    for got in (first, again):
        _fits(got, width)
        assert got["labels"] == _LOG_LABELS, got
        for part in ("이메일", "카카오 알림톡", "주문 접수 안내", "발송 안내", "보냄", "못 보냄", "보내지 못했어요"):
            assert part in got["text"], (part, got["text"])
    assert first["text"] == again["text"]                                       # 서버가 그린 줄과 새로고침으로 그린 줄이 같다


@BROWSER
@pytest.mark.parametrize("width", [360, 390])
def test_faq_and_quality_actions_are_on_screen_on_phones(client, monkeypatch, width):
    _seed(client, monkeypatch)

    def act(pg):
        pg.goto("http://kgp.test/seller/cs/faq")
        faq = pg.evaluate(_TABLE, "main table.table-cards")
        pg.goto("http://kgp.test/seller/cs/quality")
        return faq, pg.evaluate(_TABLE, "main table.table-cards")
    faq, quality = _browser(client, width, act, touch=True)
    _fits(faq, width)
    assert faq["labels"] == ["문의 종류", "언어", "질문", "찾는 말", "답변", ""], faq
    assert "환불할 수 있나요?" in faq["text"] and "확인한 뒤 환불해 드려요." in faq["text"] and "삭제" in faq["text"]
    _fits(quality, width)
    assert quality["labels"] == ["질문", "문의 종류", "언어", "추천 답변과 비슷한 정도", "쓰인 횟수", ""], quality
    assert "31%" in quality["text"] and "마지막에 보낸 답변으로 바꾸기" in quality["text"]
    for got in (faq, quality):                                                  # 화면의 하나뿐인 단추가 화면 안에, 44px로
        assert len(got["btns"]) == 1 and got["btns"][0][0] >= 0 and got["btns"][0][1] <= width and got["btns"][0][2] >= 44, got


@BROWSER
def test_bookmarklet_compare_table_and_lone_link_on_a_phone(client):
    def act(pg):
        pg.goto("http://kgp.test/seller/bookmarklet")
        table = pg.evaluate(_TABLE, "main table.table-cards")
        link = pg.evaluate("""() => [...document.querySelectorAll('main a.kgp-tap')].filter(a => a.textContent.includes('고가수집기 설치하기'))
            .map(a => Math.round(a.getBoundingClientRect().height))""")
        row = pg.evaluate("""() => { const i = document.getElementById('translateToggle'), row = i.closest('.check-row').getBoundingClientRect(),
            lab = document.querySelector('label[for="translateToggle"]');
            return { h: Math.round(row.height), covered: getComputedStyle(lab, '::before').position === 'absolute' }; }""")
        return table, link, row
    table, link, row = _browser(client, 390, act, touch=True)
    _fits(table, 390)
    assert table["labels"] == ["", "고가수집기", "북마클릿"], table
    assert "북마크를 직접 클릭해 실행" in table["text"] and "파일 하나 받아 크롬에 가져오기" in table["text"]
    assert len(link) == 2 and all(h >= 44 for h in link), link
    assert row["h"] >= 44 and row["covered"], row                               # 번역 스위치는 줄 전체(44px)가 누름 자리다


@BROWSER
def test_log_table_is_still_a_table_on_desktop_with_the_first_column_inset(client, monkeypatch):
    _seed(client, monkeypatch)

    def act(pg):
        pg.goto("http://kgp.test/seller/messaging")
        return pg.evaluate("""() => { const t = document.querySelector('#logTableWrap table'), r = t.tBodies[0].rows[0];
            return { row: getComputedStyle(r).display, head: getComputedStyle(t.tHead).display,
                     pad: [getComputedStyle(t.tHead.rows[0].cells[0]).paddingLeft, getComputedStyle(r.cells[0]).paddingLeft, getComputedStyle(r.cells[1]).paddingLeft],
                     before: getComputedStyle(r.cells[0], '::before').content,
                     active: [...document.querySelectorAll('a.active')].map(a => a.textContent.trim()) }; }""")
    got = _browser(client, 1280, act)
    assert got["row"] == "table-row" and got["head"] == "table-header-group" and got["before"] == "none", got
    assert got["pad"][0] == got["pad"][1] == "16px" and got["pad"][2] != "16px", got
    assert "고객 메시지" in got["active"], got                                   # 왼쪽 메뉴에 지금 화면이 켜진다


@BROWSER
@pytest.mark.parametrize("touch,size", [(True, 44), (False, 32)])
def test_dialog_close_button_is_44_on_touch_only(client, touch, size):
    def act(pg):
        pg.goto("http://kgp.test/seller/collect/history")
        pg.evaluate("bootstrap.Modal.getOrCreateInstance(document.getElementById('bulkUploadModal')).show()")
        pg.wait_for_function("document.getElementById('bulkUploadModal').classList.contains('show')")
        return pg.evaluate("""() => { const r = document.querySelector('#bulkUploadModal .modal-header .btn-close').getBoundingClientRect();
            return [Math.round(r.width), Math.round(r.height), Math.round(r.right), innerWidth]; }""")
    w, h, right, inner = _browser(client, 390 if touch else 1280, act, touch=touch)
    assert (w, h) == (size, size) and right <= inner, (w, h, right, inner)
