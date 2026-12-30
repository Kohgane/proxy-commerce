"""고객 메시지 · 고객 문의 화면의 영어 모드 — 일곱 화면을 한국어와 영어로 그려 견준다.

- 영어 모드: 우리 문장에 한글이 남지 않는다(손님 이름 · 문의 원문 · 추천 답변 같은 사람의 값만 그대로 남는다).
- 한국어 모드: 영어 사전의 문장이 하나도 섞이지 않고, 이름표와 문장이 예전 그대로다.
- 이름표(채널 · 안내 종류 · 언어 · 보내지 못한 사유 · 문의 종류)는 영어 화면에서만 영어가 된다.

그린 화면과 JSON 응답, 사전 파일만 읽는다(파이썬 소스 글자는 읽지 않는다). 밖으로 나가는 호출은 없다.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests import _i18n_guard as G
from tests import _i18n_seeds as S
from tests import test_i18n_screen_guard as guard

LOCALE = Path(__file__).resolve().parents[1] / "src" / "seller_console" / "locale" / "en"
SENT = S.SENTINEL

#: (끝점, 주소, 사람의 값이 그려지는가)
SCREENS = [
    ("seller_console.messaging", "/seller/messaging", False),
    ("seller_console.cs_inbox", "/seller/cs/inbox", True),
    ("seller_console.cs_inbox", "/seller/cs/inbox?msg=m1", True),
    ("seller_console.cs_inbox", "/seller/cs/inbox?msg=m2", True),
    ("seller_console.cs_inbox", "/seller/cs/inbox?msg=m3", True),
    ("seller_console.cs_inbox", "/seller/cs/inbox?msg=m4", True),
    ("seller_console.cs_inbox", "/seller/cs/inbox?msg=m7", True),
    ("seller_console.cs_inbox", "/seller/cs/inbox?status=open", True),
    ("seller_console.cs_mobile", "/seller/cs/mobile", True),
    ("seller_console.cs_stats", "/seller/cs/stats", False),
    ("seller_console.cs_sla", "/seller/cs/sla", False),
    ("seller_console.cs_faq", "/seller/cs/faq", True),
    ("seller_console.cs_faq", "/seller/cs/faq?preview=refund", True),
    ("seller_console.cs_quality", "/seller/cs/quality", True),
]
#: 줄이 하나도 없을 때의 화면(빈 자리 문장).
EMPTY_SCREENS = [(e, p) for e, p, _ in SCREENS if "?" not in p and e != "seller_console.messaging"]


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    from src.order_webhook import app as flask_app
    flask_app.config["TESTING"] = True
    return flask_app


def _seed(monkeypatch, rows=None):
    S.patch_messaging(monkeypatch)
    S.patch_cs(monkeypatch, rows=rows)


def _get(app, path, lang):
    c = app.test_client()
    c.set_cookie("kgp_lang", lang)
    r = c.get(path)
    assert r.status_code == 200, (path, lang, r.status_code)
    return r.get_data(as_text=True)


def _visible(html):
    """사람 눈에 닿는 글자만 — 스크립트와 스타일 글은 뺀다."""
    html = re.sub(r"<(script|style)\b.*?</\1>", " ", html, flags=re.S)
    return re.sub(r"<[^>]+>", " ", html)


def _catalog(name):
    return json.loads((LOCALE / f"{name}.json").read_text(encoding="utf-8"))


def _english_values(name):
    """사전의 영어 문장 — 한국어 화면에 섞였는지 볼 만큼 긴 것만(짧은 낱말은 주소 · 상표와 겹친다)."""
    out = []
    for value in _catalog(name).values():
        for text in (value.values() if isinstance(value, dict) else [value]):
            if isinstance(text, str) and len(text) >= 24 and "{" not in text and "<" not in text:
                out.append(text)
    return out


# ── 영어 모드 ───────────────────────────────────────────────────────────
@pytest.mark.parametrize("endpoint,path,has_data", SCREENS, ids=[p for _, p, _ in SCREENS])
def test_english_screen_has_no_korean_outside_customer_data(app, monkeypatch, endpoint, path, has_data):
    from src.seller_console import i18n_screens
    _seed(monkeypatch)
    html = _get(app, path, "en")
    entry = i18n_screens.SCREENS[endpoint]
    assert entry.get("status") != "ko", f"{endpoint}가 아직 한국어 화면으로 등록돼 있다"
    problems = guard.check_english_screen(html, entry, [SENT] if has_data else [])
    assert not problems, "\n".join(problems[:30])
    if not has_data:
        assert SENT not in html


@pytest.mark.parametrize("endpoint,path", EMPTY_SCREENS, ids=[p for _, p in EMPTY_SCREENS])
def test_english_empty_states(app, monkeypatch, endpoint, path):
    from src.cs_bot import faq_store
    from src.cs_bot import quality_logger as Q
    from src.seller_console import i18n_screens
    _seed(monkeypatch, rows=[])
    monkeypatch.setattr(faq_store.FAQStore, "list_all", lambda self, **_kw: [])
    monkeypatch.setattr(Q, "get_low_quality_records", lambda threshold=0.5, limit=20: [])
    html = _get(app, path, "en")
    problems = guard.check_english_screen(html, i18n_screens.SCREENS[endpoint], [])
    assert not problems, "\n".join(problems[:30])


def test_english_customer_text_stays_as_written_and_is_marked(app, monkeypatch):
    """손님 이름 · 문의 원문 · 추천 답변은 옮기지 않는다 — 한국어 글자라고 표시만 한다."""
    _seed(monkeypatch)
    html = _get(app, "/seller/cs/inbox?msg=m1", "en")
    for text in (f"{SENT} name m1", f"{SENT} body m1", f"{SENT} suggested", f"{SENT}-1001"):
        assert text in html, text
    assert "data-i18n-data" in html
    w = G.walk(html, [SENT])
    assert not w.found, w.found[:10]


def test_english_labels_on_the_inbox(app, monkeypatch):
    _seed(monkeypatch)
    html = _get(app, "/seller/cs/inbox?msg=m1", "en")
    text = _visible(html)
    for word in ("Coupang", "On hold", "Urgent", "Shipping"):
        assert word in text, word
    assert "KO · " not in text, "옮기지 못한 문장에 붙는 표시가 화면에 나왔다"


def test_english_market_poll_line(app, monkeypatch):
    _seed(monkeypatch)
    text = _visible(_get(app, "/seller/cs/inbox", "en"))
    assert "12.30 10:05 KST" in text
    assert "KO · " not in text


# ── 한국어 모드 ─────────────────────────────────────────────────────────
KOREAN_PINS = {
    "/seller/messaging": ("고객 메시지", "테스트 메시지 보내기"),
    "/seller/cs/inbox?msg=m1": ("고객 문의", "마지막 자동 수집 12.30 10:05 KST", "쿠팡 조회 완료", "스마트스토어 연결 확인"),
    "/seller/cs/mobile": ("고객 문의",),
    "/seller/cs/stats": ("24시간",),
    "/seller/cs/sla": ("답변 기한",),
    "/seller/cs/faq?preview=refund": ("자주 묻는 질문",),
    "/seller/cs/quality": ("답변",),
}


@pytest.mark.parametrize("path", list(KOREAN_PINS), ids=list(KOREAN_PINS))
def test_korean_screen_is_unchanged(app, monkeypatch, path):
    _seed(monkeypatch)
    html = _get(app, path, "ko")
    assert '<html lang="ko"' in html
    assert "data-i18n-data" not in html, "한국어 화면에 영어 모드 표시가 붙었다"
    assert "KO · " not in _visible(html)
    for pin in KOREAN_PINS[path]:
        assert pin in html, pin
    leaked = [v for name in ("messaging", "cs") for v in _english_values(name) if v in html]
    assert not leaked, leaked[:5]


def test_korean_and_english_differ_only_in_language(app, monkeypatch):
    """두 모드가 같은 줄 수를 그린다 — 영어 모드가 줄을 빠뜨리거나 더하지 않는다."""
    _seed(monkeypatch)
    for path in ("/seller/cs/inbox", "/seller/cs/mobile", "/seller/cs/faq", "/seller/cs/quality", "/seller/messaging"):
        ko, en = _get(app, path, "ko"), _get(app, path, "en")
        assert ko.count(SENT) == en.count(SENT), path
        assert ko.count("<tr") == en.count("<tr"), path
        assert ko.count("<button") == en.count("<button"), path
        assert ko.count("<option") == en.count("<option"), path


# ── 이름표 ──────────────────────────────────────────────────────────────
def test_label_helpers_are_korean_outside_a_request():
    from src.cs_bot.channels import channel_label
    from src.cs_bot.classifier import category_label
    from src.messaging import labels as L
    assert L.event_label("order_shipped") and G.HANGUL.search(L.event_label("order_shipped"))
    assert G.HANGUL.search(L.locale_label("ko"))
    assert G.HANGUL.search(L.send_error_label("not_configured"))
    assert G.HANGUL.search(channel_label("coupang_qa"))
    assert G.HANGUL.search(category_label("shipping"))
    assert category_label("") == category_label("general")
    table = L.label_table({"a": "한국어", "b": "기타"})
    assert table == {"a": "한국어", "b": "기타"}


def test_label_helpers_follow_the_screen_language(app):
    from src.cs_bot.channels import channel_label, market_screen
    from src.cs_bot.classifier import CATEGORY_LABELS, category_label
    from src.messaging import labels as L

    def collect():
        out = [L.event_label(k) for k in L.EVENT_LABELS] + [L.locale_label(k) for k in L.LOCALE_LABELS]
        out += [L.send_error_label(k) for k in L.SEND_ERROR_LABELS] + [L.send_error_label("something_raw")]
        out += [category_label(k) for k in CATEGORY_LABELS] + [category_label("weird_new")]
        out += [channel_label(k) for k in ("coupang_qa", "naver_qa", "naver_talk", "email_imap", "telegram", "eleven_qa", "kakao")]
        out += list(L.label_table(L.EVENT_LABELS).values()) + list(L.label_table(L.LOCALE_LABELS).values())
        for ch in ("coupang_qa", "naver_qa", "eleven_qa"):
            screen = market_screen(ch)
            out += [screen.get("label", ""), screen.get("hint", "")]
        return [str(x) for x in out]

    with app.test_request_context("/seller/cs/inbox", headers={"Cookie": "kgp_lang=en"}):
        english = collect()
    with app.test_request_context("/seller/cs/inbox", headers={"Cookie": "kgp_lang=ko"}):
        korean = collect()
    left = [x for x in english if G.HANGUL.search(x)]
    assert not left, left
    assert all(x.strip() for x in english if x is not None and x != "") and len(english) == len(korean)
    assert any(G.HANGUL.search(x) for x in korean)
    assert korean == [str(x) for x in _outside_request(collect)]


def _outside_request(fn):
    return fn()


def test_messaging_tables_in_the_page_script(app, monkeypatch):
    """화면의 JS가 줄을 그릴 때 쓰는 이름표 — 영어 화면에는 영어 표가, 한국어 화면에는 한국어 표가 실린다."""
    _seed(monkeypatch)
    for lang in ("ko", "en"):
        html = _get(app, "/seller/messaging", lang)
        tables = re.findall(r"MSG_[A-Z_]+\s*=\s*(\{.*?\});", html, re.S)
        assert len(tables) >= 4, lang
        values = [v for t in tables for v in json.loads(t).values()]
        has_ko = [v for v in values if G.HANGUL.search(v)]
        if lang == "en":
            assert not has_ko, has_ko
        else:
            assert len(has_ko) > len(values) // 2


# ── JSON 응답 · 저장 뒤 알림 ─────────────────────────────────────────────
def test_test_send_reason_follows_the_calling_screen(app, monkeypatch):
    _seed(monkeypatch)
    body = {"locale": "ko", "event": "order_received"}
    ref = {"Referer": "http://localhost/seller/messaging"}
    for channel, raw in S.MESSAGING_TEST_CAUSES.items():
        en = app.test_client()
        en.set_cookie("kgp_lang", "en")
        reason = en.post("/seller/messaging/test", json=dict(body, channel=channel), headers=ref).get_json()["result"]["reason"]
        assert reason and not G.HANGUL.search(reason), reason
        assert raw not in reason or raw == "", "원문 사유가 그대로 나갔다"
        ko = app.test_client()
        ko.set_cookie("kgp_lang", "ko")
        reason_ko = ko.post("/seller/messaging/test", json=dict(body, channel=channel), headers=ref).get_json()["result"]["reason"]
        assert G.HANGUL.search(reason_ko), reason_ko
        assert raw not in reason_ko or raw == ""


def test_json_errors_follow_the_calling_screen_when_a_route_breaks(app, monkeypatch):
    """보내기 · 기록 읽기가 안에서 깨져도(500) 화면이 그대로 띄우는 `error` 한 줄은 부른 화면의 언어다."""
    from src.messaging import router

    def boom(*_a, **_k):
        raise RuntimeError("boom")
    _seed(monkeypatch)
    monkeypatch.setattr(router.MessageRouter, "test_send", boom)
    monkeypatch.setattr(router.MessageLog, "recent", boom)
    ref = {"Referer": "http://localhost/seller/messaging"}
    seen = {}
    for lang in ("en", "ko"):
        c = app.test_client()
        c.set_cookie("kgp_lang", lang)
        sent = c.post("/seller/messaging/test", json={"channel": "telegram", "locale": "ko", "event": "order_received"}, headers=ref)
        log = c.get("/seller/messaging/log?n=50", headers=ref)
        assert sent.status_code == 500 and log.status_code == 500
        seen[lang] = (sent.get_json()["error"], log.get_json()["error"])
        assert "boom" not in "".join(seen[lang])
    assert all(G.HANGUL.search(text) for text in seen["ko"]), seen["ko"]
    assert not any(G.HANGUL.search(text) for text in seen["en"]), seen["en"]
    assert seen["en"][0].startswith("Could not send the test message") and seen["en"][1].startswith("Could not load")
    # 부른 화면이 없으면(다른 곳에서 온 호출) 영어 쿠키여도 받은 글자 그대로다
    c = app.test_client()
    c.set_cookie("kgp_lang", "en")
    assert c.get("/seller/messaging/log?n=50").get_json()["error"] == seen["ko"][1]


def test_flash_after_reply_is_english_on_the_english_screen(app, monkeypatch):
    _seed(monkeypatch)
    for lang in ("en", "ko"):
        c = app.test_client()
        c.set_cookie("kgp_lang", lang)
        with c.session_transaction() as s:
            s["_flashes"] = [("warning", "문의를 찾지 못했어요."), ("success", "미답변 문의를 확인했습니다. 답변 내용을 검토한 뒤 보내세요."),
                             ("warning", "이미 처리한 문의라 다시 보내지 않았어요.")]
        html = c.get("/seller/cs/inbox").get_data(as_text=True)
        if lang == "en":
            assert "문의를 찾지 못했어요." not in html
            assert "KO · " not in _visible(html)
            assert not G.walk(html, [SENT]).found
            assert html.count("pc-inline-feedback-warning") >= 2 and "pc-inline-feedback-success" in html
        else:
            assert "문의를 찾지 못했어요." in html and "이미 처리한 문의라 다시 보내지 않았어요." in html


def test_every_flash_and_failure_sentence_has_english(app):
    """답변 보내기가 띄우는 문장 — 영어 화면에서 통째로 옮겨진다(한글이 남으면 「KO · 」 표시가 붙는다)."""
    from src.seller_console import i18n
    sentences = [
        "이미 처리 중이거나 발송 기록을 확인해야 하는 문의예요. 해당 채널을 확인해 주세요.",
        "발송 결과를 저장하지 못했습니다. 다시 보내지 말고 해당 채널에서 답변을 확인하세요.",
        "문의를 불러오지 못했어요. 답변은 보내지 않았으니 잠시 뒤 다시 시도해 주세요.",
        "문의를 찾지 못했어요.",
        "이미 처리한 문의라 다시 보내지 않았어요.",
        "마켓에서 답변 여부를 확인해 주세요. 중복 발송을 막기 위해 보내지 않았어요.",
        "미답변 문의를 확인했습니다. 답변 내용을 검토한 뒤 보내세요.",
        "같은 미답변 문의를 확인하지 못했습니다. 판매자센터에서 확인하세요.",
        "문의가 들어온 채널로만 답변할 수 있어요.",
        "답변을 입력해 주세요.",
        "마지막 자동 수집 12.30 10:05 KST", "쿠팡 조회 완료", "스마트스토어 연결 확인", "쿠팡 조회 오류", "스마트스토어 결과 미확인",
    ]
    with app.test_request_context("/seller/cs/inbox", headers={"Cookie": "kgp_lang=en"}):
        english = [str(i18n.trmsg(s)) for s in sentences]
    with app.test_request_context("/seller/cs/inbox", headers={"Cookie": "kgp_lang=ko"}):
        korean = [str(i18n.trmsg(s)) for s in sentences]
    left = [e for e in english if G.HANGUL.search(e) or e.startswith("KO")]
    assert not left, left
    assert korean == sentences


# ── 사전 ────────────────────────────────────────────────────────────────
def test_catalogs_are_server_side_and_clean():
    from src.seller_console import i18n
    for name in ("messaging", "cs"):
        assert name in i18n.SERVER_ONLY_CATALOGS
        for key, value in _catalog(name).items():
            texts = list(value.values()) if isinstance(value, dict) else [value]
            for text in texts:
                assert isinstance(text, str) and text.strip(), key
                assert not G.HANGUL.search(text), (key, text)
                assert '"' not in text and "'" not in text and "\\" not in text, (key, text)
