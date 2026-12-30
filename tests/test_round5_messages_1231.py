"""tests/test_round5_messages_1231.py — 고객 메시지·고객 문의 화면에서 개발자 말이 다시 나오지 않게.

화면은 실제 앱(Flask 테스트 클라이언트)으로 그리고, 이름표·사유 문장은 실제 함수를 불러 본다.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

# 판매자 화면 글자에 나오면 안 되는 내부 코드(채널·안내 종류·문의 종류·실패 사유).
_RAW_CODES = ("kakao_alimtalk", "line_notify", "coupang_qa", "naver_qa", "email_imap", "naver_talk", "eleven_qa",
              "order_received", "payment_confirmed", "order_shipped", "refund_requested", "cs_auto_reply",
              "not_configured", "send_returned_false", "dry_run")
_DEV_WORDS = ("RESEND_API_KEY", "TELEGRAM_BOT_TOKEN", "LINE_NOTIFY_TOKEN", "DISCORD_WEBHOOK_URL", "ALIGO_", "TWILIO_",
              "locale", "라우팅", "토큰", "webhook", "None", "null")


def _kst_text(iso: str) -> str:
    """화면의 한국 시각 표기 — 올해면 「MM-DD HH:MM」, 다른 해면 앞에 연도."""
    k = datetime.fromisoformat(iso).astimezone(timezone(timedelta(hours=9)))
    now = datetime.now(timezone(timedelta(hours=9)))
    return k.strftime("%m-%d %H:%M" if k.year == now.year else "%Y-%m-%d %H:%M")


def _visible(html: str) -> str:
    """사람 눈에 보이는 글자만 — 스크립트·스타일·태그(속성 값 포함)를 걷어 낸다."""
    html = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", html)
    html = re.sub(r"(?s)<!--.*?-->", " ", html)
    return re.sub(r"\s+", " ", re.sub(r"(?s)<[^>]+>", " ", html))


def _main(html: str) -> str:
    """본문 칸만(왼쪽 메뉴·머리줄 제외)."""
    m = re.search(r'(?is)<main\b.*?</main>', html)
    return m.group(0) if m else html


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CS_FAQ_FALLBACK_PATH", str(tmp_path / "cs_faq.jsonl"))
    monkeypatch.setenv("CS_INBOX_FALLBACK_PATH", str(tmp_path / "cs_inbox.jsonl"))
    monkeypatch.setenv("CS_QUALITY_FALLBACK_PATH", str(tmp_path / "cs_quality.jsonl"))
    from src.order_webhook import app
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def _msg(**kw):
    from src.cs_bot.inbox_store import CSMessage
    base = dict(message_id="m1", channel="coupang_qa", direction="in", customer_id="c1", customer_name="김손님",
                body="언제 도착하나요?", category="shipping", language="ko", status="open",
                received_at="2026-12-30T01:05:00+00:00", sla_deadline="2026-12-30T03:05:11.482913+00:00")
    base.update(kw)
    return CSMessage(**base)


_STATS = {"new_24h": 3, "unanswered": 2, "urgent_unanswered": 1, "responded": 1, "avg_response_minutes": 5.0, "response_rate": 50.0}


def _inbox(monkeypatch, rows):
    from src.cs_bot.inbox_store import InboxStore
    monkeypatch.setattr(InboxStore, "list_messages", lambda self, **kw: list(rows))
    monkeypatch.setattr(InboxStore, "stats_24h", lambda self: dict(_STATS))


# ── 이름표: 한 곳에서 ────────────────────────────────────────────────────────
def test_channel_label_covers_inbound_and_send_channels_without_leaking_codes():
    from src.cs_bot.channels import CHANNEL_LABELS, SEND_CHANNEL_LABELS, channel_label
    assert channel_label("coupang_qa") == "쿠팡" and channel_label("naver_qa") == "스마트스토어"
    assert channel_label("kakao_alimtalk") == "카카오 알림톡" and channel_label("sms") == "문자"
    assert channel_label("line_notify") == "라인 알림" and channel_label("whatsapp") == "왓츠앱"
    assert channel_label("email") == "이메일" and channel_label("telegram") == "텔레그램"
    for unknown in ("unknown", "", None, "brand_new_code"):
        assert channel_label(unknown) == "기타"
    # 문의함 필터는 들어오는 길만 돈다 — 보내는 길(알림톡·문자 등)이 섞이지 않는다.
    assert not {"kakao_alimtalk", "sms", "line_notify", "whatsapp", "wechat", "discord"} & set(CHANNEL_LABELS)
    assert "kakao_alimtalk" in SEND_CHANNEL_LABELS


def test_every_router_channel_and_event_has_a_seller_name():
    from src.cs_bot.channels import ALL_CHANNEL_LABELS
    from src.messaging.labels import EVENT_LABELS, event_label, locale_label, message_routes, send_error_label
    from src.messaging.router import LOCALE_PRIORITY, MessageRouter
    with patch("src.messaging.router.MessageLog._get_ws", return_value=None):
        router = MessageRouter()
    assert set(router.channels) <= set(ALL_CHANNEL_LABELS), set(router.channels) - set(ALL_CHANNEL_LABELS)
    for order in LOCALE_PRIORITY.values():
        assert set(order) <= set(ALL_CHANNEL_LABELS)
    assert event_label("order_shipped") == "발송 안내" and event_label("something_new") == "기타 안내"
    assert len(EVENT_LABELS) == 8
    assert locale_label("zh-CN") == "중국어 간체" and locale_label("xx") == "기타"
    assert send_error_label("not_configured") == "채널이 연결되지 않았어요"
    assert send_error_label("Traceback (most recent call last)") == "보내지 못했어요. 채널 연결을 확인해 주세요"
    routes = {r["language"]: r["order"] for r in message_routes()}
    assert routes["한국어"] == "카카오 알림톡 → 문자 → 텔레그램 → 이메일"
    assert "기타" in routes and not re.search(r"[a-z_]{3,}", " ".join(routes.values()))


def test_category_label_names_every_classifier_category():
    from src.cs_bot.classifier import CATEGORY_LABELS, PRIORITY_BY_CATEGORY, category_label
    assert set(CATEGORY_LABELS) == set(PRIORITY_BY_CATEGORY)
    assert category_label("refund") == "환불·취소" and category_label("") == "일반" and category_label("zzz") == "기타"


# ── 고객 메시지 화면 ─────────────────────────────────────────────────────────
_CHANNELS = [
    {"name": "email", "status": "ok", "detail": "RESEND_API_KEY"},
    {"name": "telegram", "status": "error", "detail": "TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID"},
    {"name": "kakao_alimtalk", "status": "error", "detail": "KAKAO_ALIMTALK_API_KEY + KAKAO_ALIMTALK_SENDER_KEY"},
    {"name": "line_notify", "status": "error", "detail": "LINE_NOTIFY_TOKEN"},
    {"name": "discord", "status": "error", "detail": "DISCORD_WEBHOOK_URL"},
    {"name": "sms", "status": "error", "detail": "TWILIO_* 또는 ALIGO_*"},
]
_LOG = [
    {"sent_at": "2026-12-30T01:05:00+00:00", "locale": "ko", "channel": "kakao_alimtalk", "event": "order_shipped",
     "status": "fail", "error": "send_returned_false"},
    {"sent_at": "2026-12-30T02:10:00+00:00", "locale": "zh-CN", "channel": "email", "event": "order_received",
     "status": "ok", "error": ""},
    {"sent_at": "2026-12-30T02:20:00+00:00", "locale": "ja", "channel": "line_notify", "event": "refund_requested",
     "status": "fail", "error": "not_configured"},
]


@pytest.fixture
def messaging_html(client, monkeypatch):
    from src.messaging import router as R
    monkeypatch.setattr(R.MessageRouter, "channels_status", lambda self: [dict(c) for c in _CHANNELS])
    monkeypatch.setattr(R.MessageLog, "recent", lambda self, n=50: [dict(r) for r in _LOG])
    resp = client.get("/seller/messaging")
    assert resp.status_code == 200
    return resp.get_data(as_text=True)


def test_messaging_screen_shows_seller_words_not_codes(messaging_html):
    main = _main(messaging_html)
    text = _visible(main)
    for bad in _RAW_CODES + _DEV_WORDS + ("이벤트", "미설정", "활성", "발송 로그", "LINE Notify", "SMS", "zh-CN"):
        assert bad not in text, bad
    for good in ("고객 메시지", "주문·배송 안내를 손님에게 보내는 채널이에요.", "카카오 알림톡", "라인 알림", "문자", "디스코드",
                 "설정됨", "미연결", "보낼 수 있어요", "아직 연결 전이에요. 쓰려면 문의로 알려 주세요.",
                 "보낼 안내", "받는 사람 언어", "자동 (언어에 맞는 채널)", "언어별 보내는 순서", "보내는 순서",
                 "카카오 알림톡 → 문자 → 텔레그램 → 이메일", "최근 보낸 기록", "안내 종류",
                 "발송 안내", "주문 접수 안내", "환불 접수 안내", "중국어 간체", "일본어"):
        assert good in text, good
    assert re.search(r"<title>\s*고객 메시지", messaging_html)
    assert "style=" not in main and 'title="' not in main      # 인라인 꾸밈·마우스를 올려야 보이는 사유가 없다


def test_messaging_select_keeps_codes_as_values_and_names_as_text(messaging_html):
    assert re.search(r'<option value="order_shipped">\s*발송 안내\s*</option>', messaging_html)
    assert re.search(r'<option value="zh-CN">\s*중국어 간체\s*</option>', messaging_html)
    assert re.search(r'<option value="email"\s*>\s*이메일\s*</option>', messaging_html)
    assert re.search(r'<option value="kakao_alimtalk" disabled>\s*카카오 알림톡 \(미연결\)\s*</option>', messaging_html)


def test_messaging_log_says_sent_or_not_in_words_with_korean_time(messaging_html):
    text = _visible(_main(messaging_html))
    assert "보냄" in text and "못 보냄" in text
    assert "채널이 연결되지 않았어요" in text                       # 알려진 사유는 문장으로
    assert "보내지 못했어요. 채널 연결을 확인해 주세요" in text       # 모르는 사유(원문)는 내보이지 않는다
    assert _kst_text("2026-12-30T01:05:00+00:00") in text and "2026-12-30T01:05" not in text


def test_messaging_script_uses_name_tables_and_plain_text(messaging_html):
    script = "\n".join(re.findall(r"(?is)<script>(.*?)</script>", _main(messaging_html)))
    import json
    tables = {name: json.loads(body) for name, body in re.findall(r"const (MSG_[A-Z]+) = (\{.*?\});", script)}
    assert tables["MSG_CHANNELS"]["kakao_alimtalk"] == "카카오 알림톡"        # 화면 스크립트도 같은 이름표를 받는다
    assert tables["MSG_CHANNELS"]["coupang_qa"] == "쿠팡" and tables["MSG_EVENTS"]["order_shipped"] == "발송 안내"
    assert tables["MSG_LOCALES"]["zh-CN"] == "중국어 간체" and tables["MSG_ERRORS"]["dry_run"] == "시험 모드라 보내지 않았어요"
    assert "msgLabel(MSG_CHANNELS, data.result.channel, '기타')" in script
    assert "Object.prototype.hasOwnProperty.call(table, k)" in script
    assert not re.search(r"MSG_[A-Z]+\[", script)                      # 이름표를 맨 색인으로 읽지 않는다(「constructor」 같은 값)
    assert "고른 채널로 테스트 메시지를 보내지 못했어요. 「최근 보낸 기록」에서 사유를 확인해 주세요." in script
    assert "테스트 메시지를 보냈어요" in script
    assert "테스트 메시지를 보내지 못했어요. 위에서 연결된 채널이 있는지 확인한 뒤 다시 보내 주세요." in script
    assert "연결이 끊겼어요. 인터넷 연결을 확인하고 다시 보내 주세요." in script
    for bad in ("innerHTML", "알 수 없는 오류", "네트워크 오류", "채널: ${", "row.error||''", "title="):
        assert bad not in script, bad


def test_messaging_empty_log_has_one_wording(client, monkeypatch):
    from src.messaging import router as R
    monkeypatch.setattr(R.MessageRouter, "channels_status", lambda self: [])
    monkeypatch.setattr(R.MessageLog, "recent", lambda self, n=50: [])
    html = client.get("/seller/messaging").get_data(as_text=True)
    assert html.count("아직 보낸 기록이 없어요.") == 1
    assert "발송 이력" not in html


# ── 테스트 발송: 고른 채널로만 나간다 ─────────────────────────────────────────
def _fake_channel(name, sent=True):
    ch = MagicMock()
    ch.is_active = True
    ch.send.return_value = MagicMock(sent=sent, channel=name, provider_msg_id=None, error=None,
                                     to_dict=lambda: {"sent": sent, "channel": name})
    return ch


def test_test_send_uses_only_the_chosen_channel(monkeypatch):
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")
    monkeypatch.setenv("ADMIN_EMAILS", "owner@example.com")
    from src.messaging.router import MessageRouter
    with patch("src.messaging.router.MessageLog._get_ws", return_value=None):
        router = MessageRouter()
    router.channels = {"email": _fake_channel("email"), "telegram": _fake_channel("telegram")}
    router.templates = MagicMock()
    router.templates.get.return_value.render.return_value = "본문"
    # ko 의 순서는 텔레그램이 이메일보다 앞이지만, 이메일을 골랐으면 이메일로만 나간다.
    out = router.test_send("email", "ko", "order_received", {})
    assert out["sent"] is True and out["channel"] == "email"
    assert router.channels["email"].send.call_count == 1 and router.channels["telegram"].send.call_count == 0
    # 비우면 언어별 순서대로(ko: 텔레그램이 먼저).
    out = router.test_send("", "ko", "order_received", {})
    assert out["channel"] == "telegram"


def test_test_send_does_not_fall_through_to_another_channel(monkeypatch):
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")
    monkeypatch.setenv("ADMIN_EMAILS", "owner@example.com")
    from src.messaging.router import MessageRouter
    with patch("src.messaging.router.MessageLog._get_ws", return_value=None):
        router = MessageRouter()
    router.channels = {"email": _fake_channel("email", sent=False), "telegram": _fake_channel("telegram")}
    router.templates = MagicMock()
    router.templates.get.return_value.render.return_value = "본문"
    with patch.object(router, "_notify_admin_fallback"):
        out = router.test_send("email", "ko", "order_received", {})
    assert out["sent"] is False
    assert router.channels["telegram"].send.call_count == 0


@pytest.mark.parametrize("chosen, active, reason", [
    ("sms", False, "not_configured"),          # 연결되지 않은 채널
    ("fax", None, "not_configured"),           # 모르는 채널
    ("sms", True, "no_test_recipient"),        # 연결은 됐지만 운영자 전화번호가 없다
])
def test_test_send_to_an_unusable_chosen_channel_fails_clearly_without_an_alarm(monkeypatch, chosen, active, reason):
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")
    monkeypatch.setenv("ADMIN_EMAILS", "owner@example.com")
    from src.messaging import labels
    from src.messaging.router import MessageRouter
    with patch("src.messaging.router.MessageLog._get_ws", return_value=None):
        router = MessageRouter()
    router.channels = {"email": _fake_channel("email"), "telegram": _fake_channel("telegram")}
    if active is not None:
        router.channels[chosen] = _fake_channel(chosen)
        router.channels[chosen].is_active = active
    router.templates = MagicMock()
    router._log = MagicMock()
    with patch.object(router, "_notify_admin_fallback") as alarm:
        out = router.test_send(chosen, "ko", "order_received", {})
    assert out == {"sent": False, "channel": chosen, "error": reason}
    assert alarm.call_count == 0                                         # 시험 한 번에 운영자 경보를 울리지 않는다
    assert all(ch.send.call_count == 0 for ch in router.channels.values())
    logged = router._log.append.call_args.args
    assert logged[1] == chosen and logged[3].sent is False and logged[3].error == reason
    # 기록에 남은 사유는 화면에서 문장으로 풀린다(코드를 내보이지 않는다).
    assert labels.send_error_label(reason) != labels.SEND_ERROR_FALLBACK and reason not in labels.send_error_label(reason)


def test_normal_send_still_follows_the_language_order_and_alarms_when_all_fail(monkeypatch):
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    from src.messaging.models import Recipient
    from src.messaging.router import MessageRouter
    with patch("src.messaging.router.MessageLog._get_ws", return_value=None):
        router = MessageRouter()
    router.channels = {"email": _fake_channel("email"), "sms": _fake_channel("sms", sent=False)}
    router.templates = MagicMock()
    router.templates.get.return_value.render.return_value = "본문"
    buyer = Recipient(name="손님", locale="ko", email="buyer@example.com", phone_e164="+821000000000")
    out = router.send(buyer, "order_shipped", {})                        # ko: 문자 실패 → 이메일로 넘어간다
    assert out["sent"] is True and out["channel"] == "email" and router.channels["sms"].send.call_count == 1
    router.channels["email"] = _fake_channel("email", sent=False)
    with patch.object(router, "_notify_admin_fallback") as alarm:
        out = router.send(buyer, "order_shipped", {})
    assert out["sent"] is False and alarm.call_count == 1


# ── 마켓 답변 실패 사유 ───────────────────────────────────────────────────────
class _Resp:
    def __init__(self, status, body=None):
        self.status_code, self._body = status, body or {}

    def json(self):
        return self._body


def test_coupang_reply_reason_has_no_status_number_or_market_text():
    from src.cs_bot.channels.coupang_qa import _why
    msg = _why(_Resp(400, {"message": "Invalid vendorItemId: INQ_ALREADY_ANSWERED"}), sending=True)
    assert msg == "쿠팡이 답변을 받지 않았어요. 윙에서 문의 상태를 확인한 뒤 다시 보내 주세요."
    assert _why(_Resp(429), sending=True) == "쿠팡에 요청이 몰려 있어요. 잠시 뒤 다시 보내 주세요."
    assert _why(_Resp(401)).endswith("마켓 연결에서 연결 키를 확인해 주세요")
    for status in (400, 401, 403, 404, 429, 500, 503):
        for sending in (True, False):
            text = _why(_Resp(status, {"message": "RAW_CODE upstream text"}), sending=sending)
            assert not re.search(r"\d{3}", text) and "RAW_CODE" not in text and "거절" not in text and "호출" not in text


def test_naver_reply_reason_has_no_status_number():
    from src.cs_bot.channels.naver_qa import _why
    assert _why({"http_status": 500, "error": "x"}, sending=True) == \
        "스마트스토어가 답변을 받지 않았어요. 판매자센터에서 문의 상태를 확인한 뒤 다시 보내 주세요."
    assert _why({"error": "연결 실패"}, sending=True).endswith("마켓 연결에서 연결 키를 확인해 주세요")
    for status in (400, 404, 429, 500):
        for sending in (True, False):
            assert not re.search(r"\d{3}", _why({"http_status": status}, sending=sending))


def test_coupang_send_failure_reaches_the_seller_as_a_plain_sentence(monkeypatch):
    from src.cs_bot.channels import coupang_qa as C
    adapter = C.CoupangQAAdapter()
    import src.pipeline.coupang_replicate as P
    import src.uploaders.coupang_uploader as U
    monkeypatch.setattr(P, "ready_accounts", lambda: ["gogane"])
    monkeypatch.setattr(P, "_account_creds", lambda acct: ("a", "s", "V1"))
    monkeypatch.setattr(U, "CoupangUploader", lambda **kw: MagicMock(vendor_user_id="wing-id"))
    monkeypatch.setattr(adapter, "is_pending", lambda *a, **k: True)
    monkeypatch.setattr(C, "_call", lambda *a, **k: _Resp(400, {"message": "BAD_REQUEST raw"}))
    ok = adapter.send_reply("c1", "답변", ref="77", account="gogane", original="q", received_at="")
    assert ok is False
    assert adapter.last_error == "쿠팡이 답변을 받지 않았어요. 윙에서 문의 상태를 확인한 뒤 다시 보내 주세요."
    # HTTP 200 인데 본문이 실패여도 같은 문장(원문·번호 없음).
    monkeypatch.setattr(C, "_call", lambda *a, **k: _Resp(200, {"code": "ERROR", "message": "INQ_CLOSED raw"}))
    assert adapter.send_reply("c1", "답변", ref="77", account="gogane", original="q", received_at="") is False
    assert adapter.last_error == "쿠팡이 답변을 받지 않았어요. 윙에서 문의 상태를 확인한 뒤 다시 보내 주세요."


# ── 휴대폰 문의 화면 ─────────────────────────────────────────────────────────
def test_cs_mobile_shows_market_names_korean_time_and_real_reply_flow(client, monkeypatch):
    rows = [
        _msg(message_id="m1", channel="coupang_qa", raw_id="77", account="gogane", suggested_reply="내일 도착해요."),
        _msg(message_id="m2", channel="naver_talk", category="refund", customer_name="이손님"),
        _msg(message_id="m3", channel="email_imap", category="weird_new", customer_name="박손님"),
    ]
    _inbox(monkeypatch, rows)
    html = client.get("/seller/cs/mobile").get_data(as_text=True)
    main = _main(html)
    text = _visible(main)
    for bad in _RAW_CODES + ("CS Mobile", "PC 버전", "24h", "비워두면", "AI 제안", "미응답 메시지 없음", "2026-12-30T"):
        assert bad not in text and bad not in re.sub(r'(name|value|id|for|href|class)="[^"]*"', "", main), bad
    for good in ("고객 문의 (휴대폰)", "큰 화면으로 보기", "24시간 신규", "쿠팡", "네이버 톡톡", "이메일", "추천 답변",
                 "답변 보내기", "답변 임시 저장", "발송 없이 종료", "큰 화면에서 답변", _kst_text("2026-12-30T01:05:00+00:00")):
        assert good in text, good
    assert re.search(r"<title>\s*고객 문의 \(휴대폰\)", html)
    assert "<style" not in main and "style=" not in main
    assert not re.search(r'<[^>]*\bclass="[^"]*"[^>]*\bclass="', main)            # class 를 두 번 적지 않는다
    # 추천 답변은 답변 칸에 미리 들어 있다(비워 두면 보내지 않으므로 거짓 안내를 하지 않는다).
    assert re.search(r'<textarea[^>]*name="final_reply"[^>]*placeholder="답변을 입력해 주세요"[^>]*>내일 도착해요\.</textarea>', main)
    # 여기서 보낼 수 있는 문의에만 「답변 보내기」가 있다.
    cards = {m: main.split(f'id="card-{m}"')[1].split('id="card-')[0] for m in ("m1", "m2", "m3")}
    assert 'value="send"' in cards["m1"] and "큰 화면에서 답변" not in cards["m1"]
    assert 'value="send"' not in cards["m2"] and '/seller/cs/inbox?msg=m2' in cards["m2"]
    assert 'value="send"' in cards["m3"]
    # 답변 칸을 비우고는 보낼 수 없다(브라우저가 막고, 이유가 칸 아래에 적혀 있다). 임시 저장·종료는 빈 칸으로도 된다.
    for mid in ("m1", "m3"):
        assert re.search(r'<textarea[^>]*name="final_reply"[^>]*\brequired\b[^>]*aria-describedby="reply-note-' + mid + '"', cards[mid])
        assert f'id="reply-note-{mid}"' in cards[mid] and "답변 내용이 비어 있으면 보내지 않아요." in _visible(cards[mid])
        assert re.search(r'value="hold" formnovalidate', cards[mid]) and re.search(r'value="resolve" formnovalidate', cards[mid])
    assert not re.search(r'<textarea[^>]*\brequired\b', cards["m2"]) and "reply-note-m2" not in cards["m2"]
    assert "cs-m-cat-shipping" in main and "cs-m-cat-refund" in main and "cs-m-cat-general" in main
    assert "cs-m-cat-weird_new" not in main


def test_cs_mobile_empty_state(client, monkeypatch):
    _inbox(monkeypatch, [])
    text = _visible(_main(client.get("/seller/cs/mobile").get_data(as_text=True)))
    assert "답변을 기다리는 문의가 없어요." in text


def test_cs_mobile_classes_have_css_rules(client, monkeypatch):
    _inbox(monkeypatch, [_msg(suggested_reply="안내드려요.")])
    main = _main(client.get("/seller/cs/mobile").get_data(as_text=True))
    used = {c for group in re.findall(r'class="([^"]*)"', main) for c in group.split() if c.startswith("cs-m")}
    assert used >= {"cs-m", "cs-m-card", "cs-m-kpi-k", "cs-m-suggest", "cs-m-actions", "cs-m-cat-shipping"}
    css = client.get("/static/app.css").get_data(as_text=True)
    for name in used:
        assert re.search(r"\." + re.escape(name) + r"(?![\w-])", css), name


# ── 문의 통계 · 답변 기한 ─────────────────────────────────────────────────────
def test_cs_stats_and_sla_use_name_tables(client, monkeypatch):
    rows = [_msg(message_id="a", channel="coupang_qa", category="refund", language="ko"),
            _msg(message_id="b", channel="email_imap", category="size", language="en"),
            _msg(message_id="c", channel="", category="", language="zh")]
    _inbox(monkeypatch, rows)
    html = client.get("/seller/cs/stats").get_data(as_text=True)
    text = _visible(_main(html))
    for bad in _RAW_CODES + ("unknown", "refund", "general", "Inbox", "Mobile", "Quality", "데이터 없음", "24h", "CS ", "카테고리"):
        assert bad not in text, bad
    assert not re.search(r"<td>\s*(ko|en|zh)\s*</td>", html)
    for good in ("문의 통계", "고객 문의", "휴대폰 화면", "답변 품질", "쿠팡", "이메일", "기타", "환불·취소", "사이즈", "일반",
                 "한국어", "영어", "중국어", "문의 종류", "24시간 미응답"):
        assert good in text, good
    assert re.search(r"<title>\s*문의 통계", html)

    html = client.get("/seller/cs/sla").get_data(as_text=True)
    text = _visible(_main(html))
    for bad in _RAW_CODES + ("SLA", "CS ", "Inbox", "임박", "초과", "refund", "general", "카테고리", "분포"):
        assert bad not in text, bad
    for good in ("답변 기한", "고객 문의", "기한 1시간 이내", "기한 지남", "쿠팡", "환불·취소", "문의 종류별"):
        assert good in text, good
    assert re.search(r"<title>\s*답변 기한", html)


def test_cs_stats_empty_tables_say_no_inquiries_yet(client, monkeypatch):
    _inbox(monkeypatch, [])
    for path in ("/seller/cs/stats", "/seller/cs/sla"):
        text = _visible(_main(client.get(path).get_data(as_text=True)))
        assert "아직 문의가 없어요." in text and "데이터 없음" not in text


# ── 자주 묻는 질문 ───────────────────────────────────────────────────────────
def test_cs_faq_screen_has_no_internal_ids_or_english_columns(client):
    resp = client.post("/seller/cs/faq", data={"action": "create", "category": "refund", "language": "ko",
                                               "question": "환불할 수 있나요?", "keywords": "환불, 취소",
                                               "answer_template": "받으신 뒤 7일 안에 가능해요."})
    assert resp.status_code == 200
    html = client.get("/seller/cs/faq?preview=환불 가능한가요").get_data(as_text=True)
    main = _main(html)
    text = _visible(main)
    assert "환불할 수 있나요?" in text and "받으신 뒤 7일 안에 가능해요." in text
    assert not re.search(r"faq_[0-9a-f]{6,}", text)                              # 내부 번호는 숨은 값으로만
    assert re.search(r'<input type="hidden" name="faq_id" value="faq_[0-9a-f]+">', main)
    for bad in ("CS FAQ", "Inbox", "category", "lang", "cat", "ID", "템플릿", "키워드", "매칭", "샘플", "refund", "general"):
        assert bad not in text, bad
    assert not re.search(r"<td[^>]*>\s*(ko|en|ja|zh)\s*</td>", main) and not re.search(r">\s*(ko|en|ja|zh)\s*</option>", main)
    for good in ("자주 묻는 질문", "고객 문의", "문의 종류", "언어", "찾는 말 (쉼표로 구분)", "답변 문구",
                 "문의 예시를 넣어 보세요", "어떤 답변이 나오는지 보기", "환불·취소", "한국어"):
        assert good in text, good
    # 문의 종류는 고르는 칸(값은 키, 글자는 이름) — 손으로 키를 치지 않는다.
    assert re.search(r'<select[^>]*name="category"', main) and re.search(r'<option value="refund">환불·취소</option>', main)
    assert re.search(r'<option value="ko" selected>한국어</option>', main)
    assert "data-faq-delete" in main and "pcConfirm(" in main                    # 삭제는 한 번 묻는다
    assert re.search(r"<title>\s*자주 묻는 질문", html)


def test_cs_faq_empty_wording(client):
    text = _visible(_main(client.get("/seller/cs/faq").get_data(as_text=True)))
    assert "아직 등록한 질문이 없어요. 위에서 추가해 주세요." in text


# ── 답변 품질 ────────────────────────────────────────────────────────────────
def test_cs_quality_shows_the_question_and_a_percentage(client, monkeypatch):
    from src.cs_bot.faq_store import FAQEntry
    import src.cs_bot.quality_logger as Q
    faq = FAQEntry(faq_id="faq_3f9a1c2b7d", category="general", language="ko", question="배송은 얼마나 걸리나요?",
                   keywords=["배송"], answer_template="3~5일 걸려요.")
    rows = [{"faq": faq, "score": 0.31, "hits": 4, "last_final": "보통 4일 걸려요."},
            {"faq": FAQEntry(faq_id="faq_aaaaaaaaaa", category="size", language="en", question="Is it true to size?",
                             keywords=[], answer_template="Yes."), "score": 0.1, "hits": 1, "last_final": ""}]
    monkeypatch.setattr(Q, "get_low_quality_records", lambda threshold=0.5, limit=20: rows)
    html = client.get("/seller/cs/quality").get_data(as_text=True)
    main = _main(html)
    text = _visible(main)
    for bad in ("faq_3f9a1c2b7d", "FAQ", "P95", "0.31", "general", "Inbox", "저품질", "매칭", "루프", "CS ", "카테고리", "점수", "검토 대상"):
        assert bad not in text, bad
    for good in ("답변 품질", "고객 문의", "자주 묻는 질문", "고쳐 쓰면 좋은 답변", "배송은 얼마나 걸리나요?", "31%", "10%",
                 "추천 답변과 비슷한 정도", "쓰인 횟수", "100건 중 95건은 이 시간 안에 답변", "마지막에 보낸 답변으로 바꾸기", "일반", "사이즈", "영어"):
        assert good in text, good
    assert "그대로 쓴 비율" not in text                                          # 그대로 보낸 답변의 수를 센 값이 아니다
    assert text.count("아직 보낸 답변이 없어요") == 1                             # 꺼진 단추 옆에 이유
    assert re.search(r"<title>\s*답변 품질", html)


def test_cs_quality_empty_wording(client, monkeypatch):
    import src.cs_bot.quality_logger as Q
    monkeypatch.setattr(Q, "get_low_quality_records", lambda threshold=0.5, limit=20: [])
    assert "고칠 답변이 없어요." in _visible(_main(client.get("/seller/cs/quality").get_data(as_text=True)))


# ── 문의함 ───────────────────────────────────────────────────────────────────
def test_cs_inbox_deadline_is_korean_time_and_empty_states_say_inquiry(client, monkeypatch):
    row = _msg(message_id="m1")
    _inbox(monkeypatch, [row])
    from src.cs_bot.inbox_store import InboxStore
    monkeypatch.setattr(InboxStore, "get", lambda self, mid: row if mid == "m1" else None, raising=False)
    html = client.get("/seller/cs/inbox?msg=m1").get_data(as_text=True)
    text = _visible(_main(html))
    assert "+00:00" not in text and "482913" not in text and "2026-12-30T03:05" not in text
    assert "답변 기한: " + _kst_text("2026-12-30T03:05:11+00:00") in text
    assert "메시지가 없습니다" not in text and "선택된 메시지" not in text

    _inbox(monkeypatch, [])
    text = _visible(_main(client.get("/seller/cs/inbox").get_data(as_text=True)))
    assert "조건에 맞는 문의가 없어요." in text and "왼쪽에서 문의를 골라 주세요." in text
    assert "메시지가 없습니다" not in text and "선택된 메시지가 없습니다" not in text


def test_cs_inbox_outage_wording_has_no_storage_word(client, monkeypatch):
    from src.cs_bot.inbox_store import InboxStorageError, InboxStore

    def boom(self, **kw):
        raise InboxStorageError("db down")
    monkeypatch.setattr(InboxStore, "list_messages", boom)
    resp = client.get("/seller/cs/inbox")
    assert resp.status_code == 503
    text = _visible(_main(resp.get_data(as_text=True)))
    assert "문의 기록을 불러오지 못했어요. 잠시 뒤 다시 불러와 주세요." in text
    assert "저장소" not in text and "해당 마켓에서 발송 내역을 먼저 확인하세요." in text and "db down" not in text


# ── 메뉴 ─────────────────────────────────────────────────────────────────────
def test_menu_has_no_dead_auto_reply_item_and_alias_still_works(client):
    from src.seller_console import nav
    hrefs, names = [], []

    def walk(node):
        if isinstance(node, dict):
            if node.get("href"):
                hrefs.append(node["href"])
                names.append(node.get("ko") or node.get("label") or "")
            for v in node.values():
                walk(v)
        elif isinstance(node, (list, tuple)):
            for v in node:
                walk(v)
    for value in vars(nav).values():
        if isinstance(value, (list, tuple)):
            walk(value)
    assert "/seller/cs/messaging" in hrefs and "/seller/cs/inbox" in hrefs
    assert "/seller/cs/autoreply" not in hrefs and "자동 답변" not in names
    resp = client.get("/seller/cs/autoreply")
    assert resp.status_code in (301, 302) and "/seller/cs/inbox" in resp.headers["Location"]


def test_page_titles_match_the_menu_names():
    from src.seller_console.i18n import STRINGS
    want = {"/seller/messaging": "고객 메시지", "/seller/cs/faq": "자주 묻는 질문", "/seller/cs/sla": "답변 기한",
            "/seller/cs/stats": "문의 통계", "/seller/cs/quality": "답변 품질", "/seller/cs/mobile": "고객 문의 (휴대폰)"}
    for path, ko in want.items():
        entry = STRINGS["title.page:" + path]
        assert entry["ko"] == ko, path
        assert entry["en"] and not re.search(r"\bCS\b|hub|SLA|FAQ", entry["en"]), entry["en"]
