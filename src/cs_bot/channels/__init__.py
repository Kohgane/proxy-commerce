"""Phase 138 — 다채널 인바운드 어댑터. 문의 채널의 이름·답변 길·마켓 화면 주소는 여기 한 곳."""
from __future__ import annotations

from .base import InboundMessage, InboundChannelAdapter
from .email_imap import EmailImapAdapter
from .coupang_qa import CoupangQAAdapter
from .naver_qa import NaverQAAdapter
from .naver_talk import NaverTalkAdapter
from .eleven_qa import ElevenQAAdapter

__all__ = [
    "InboundMessage",
    "InboundChannelAdapter",
    "EmailImapAdapter",
    "CoupangQAAdapter",
    "NaverQAAdapter",
    "NaverTalkAdapter",
    "ElevenQAAdapter",
    "CHANNEL_LABELS",
    "SEND_CHANNEL_LABELS",
    "ALL_CHANNEL_LABELS",
    "channel_label",
    "account_label",
    "market_screen",
    "deliver",
]

ADAPTERS = {c.name: c for c in (CoupangQAAdapter, NaverQAAdapter, EmailImapAdapter, NaverTalkAdapter, ElevenQAAdapter)}

CHANNEL_LABELS = {
    "coupang_qa": "쿠팡",
    "naver_qa": "스마트스토어",
    "eleven_qa": "11번가",
    "naver_talk": "네이버 톡톡",
    "email_imap": "이메일",
    "email": "이메일",
    "telegram": "텔레그램",
    "kakao": "카카오톡",
}


# 손님에게 안내를 보내는 길(고객 메시지 화면)의 이름. 문의함 필터(CHANNEL_LABELS)에는 섞지 않는다.
SEND_CHANNEL_LABELS = {
    "kakao_alimtalk": "카카오 알림톡",
    "sms": "문자",
    "line": "라인 메시지",          # 「라인 → 라인 알림」은 같은 길을 두 번 적은 것처럼 읽혔다 — 두 길을 이름으로 가른다
    "line_notify": "라인 알림",
    "whatsapp": "왓츠앱",
    "wechat": "위챗",
    "discord": "디스코드",
    "email": "이메일",
    "telegram": "텔레그램",
}

# 화면 스크립트에 통째로 넘기는 표 — 들어오는 길과 보내는 길을 합친 것.
ALL_CHANNEL_LABELS = {**SEND_CHANNEL_LABELS, **CHANNEL_LABELS}


def channel_label(channel: str) -> str:
    """채널 코드 → 판매자가 읽는 이름. 모르는 값은 코드를 내보이지 않고 「기타」.

    영어로 등록된 화면의 영어 모드에서는 그 화면의 사전에서 옮긴 이름이다(`labels.say` — 한국어 모드·요청 밖은 표 그대로)."""
    from src.messaging.labels import say
    return say(ALL_CHANNEL_LABELS.get(str(channel or "").strip(), "기타"))


def account_label(channel: str, account: str) -> str:
    if not account:
        return ""
    if channel == "coupang_qa":
        from src.pipeline.coupang_replicate import COUPANG_ACCOUNTS
        return str((COUPANG_ACCOUNTS.get(account) or {}).get("label") or "")
    if channel == "naver_qa":
        from src.seller_console.smartstore_routing import store_label
        label = store_label(account)
        return "" if label == account else label        # 이름을 모르는 스토어는 계정 키를 그대로 보여 주지 않는다
    return ""


def market_screen(channel: str) -> dict:
    """마켓에서 직접 답할 때 여는 화면 `{url, label, hint}` — 없으면 빈 dict. 글자는 화면의 말로(`labels.say`)."""
    from src.messaging.labels import say
    from src.seller_console.listing_status import ELEVENST_SELLER_HOME, NAVER_SELLER_HOME
    screen = {
        "coupang_qa": {"url": "https://wing.coupang.com/", "label": "쿠팡 윙에서 답변", "hint": "윙의 고객 문의 메뉴에서 답할 수 있어요"},
        "naver_qa": {"url": NAVER_SELLER_HOME, "label": "판매자센터에서 답변", "hint": "판매자센터의 문의 메뉴에서 답할 수 있어요"},
        "eleven_qa": {"url": ELEVENST_SELLER_HOME, "label": "셀러오피스에서 답변", "hint": "셀러오피스의 문의 메뉴에서 답할 수 있어요"},
        "naver_talk": {"url": "https://partner.talk.naver.com/", "label": "톡톡 파트너센터에서 답변", "hint": "톡톡은 여기서 바로 보낼 수 없어요"},
    }.get(channel or "", {})
    return dict(screen, label=say(screen["label"]), hint=say(screen["hint"])) if screen else {}


def deliver(msg, text: str, *, on_attempt=None) -> tuple[bool, str]:
    """문의가 **들어온 그 길로** 답변을 보낸다 → `(실제로 나갔나, 못 나간 사유)`. 사람이 누른 발송과 자동 발송이 같은 길."""
    text = (text or "").strip()
    if not text:
        return False, "보낼 답변이 비어 있어요"
    from src.messaging.channels.base import _dry_run
    if _dry_run():
        return False, "시험 모드라 전송하지 않았어요"
    if msg.channel == "telegram":
        from src.cs_bot.inbound_telegram import _send_customer_reply
        ok = _send_customer_reply(msg.customer_id, text)
        return ok, "" if ok else "텔레그램이 받지 않았어요. 연결 상태를 확인해 주세요"
    cls = ADAPTERS.get(msg.channel)
    if cls is None:
        return False, "이 문의는 여기서 바로 보낼 길이 없어요"
    adapter = cls()
    verification = {}
    if msg.channel in {"coupang_qa", "naver_qa"}:
        from ..inbox_store import make_message_id
        if not msg.raw_id or not msg.account or msg.message_id != make_message_id(msg.channel, msg.account, msg.raw_id):
            return False, "문의 번호와 계정을 확인하지 못해 전송을 보류했어요."
        verification = {"original": msg.body, "received_at": msg.received_at, "on_attempt": on_attempt}
    ok = bool(adapter.send_reply(msg.customer_id, text, ref=msg.raw_id, account=msg.account, **verification))
    return ok, "" if ok else (adapter.last_error or "상대 쪽에서 받지 않았어요")
