"""src/messaging/labels.py — 고객 메시지 화면의 이름표(한 곳).

화면에는 안내 종류·언어·실패 사유를 코드 그대로 내보이지 않는다. 선택 상자의 value 는 코드 그대로 두고 글자만 이 표로 바꾼다.
채널 이름은 `src.cs_bot.channels.channel_label` 한 곳을 쓴다.

표는 한국어 그대로 둔다(기록·알림·시험이 같은 값을 읽는다). 이름을 **화면에 낼 때** `say`가 옮긴다 — 영어로 등록된 화면의
영어 모드에서만 영어이고, 한국어 모드·요청 밖에서는 표의 글자 그대로다.
"""
from __future__ import annotations

# 손님에게 보내는 안내 종류. 순서가 선택 상자 순서다.
EVENT_LABELS = {
    "order_received": "주문 접수 안내",
    "payment_confirmed": "결제 확인 안내",
    "order_shipped": "발송 안내",
    "order_delivered": "배송 완료 안내",
    "refund_requested": "환불 접수 안내",
    "refund_completed": "환불 완료 안내",
    "out_of_stock": "품절 안내",
    "cs_auto_reply": "문의 자동 답변",
}

LOCALE_LABELS = {
    "ko": "한국어",
    "ja": "일본어",
    "en": "영어",
    "zh": "중국어",
    "zh-CN": "중국어 간체",
    "zh-TW": "중국어 번체",
}

# 보내지 못한 사유 — 알려진 코드만 문장으로 풀고, 그 밖(예외 원문 등)은 내보이지 않는다.
SEND_ERROR_LABELS = {
    "not_configured": "채널이 연결되지 않았어요",
    "dry_run": "시험 모드라 보내지 않았어요",
    "no_test_recipient": "이 채널로 테스트를 받을 운영자 연락처가 없어요",
}
SEND_ERROR_FALLBACK = "보내지 못했어요. 채널 연결을 확인해 주세요"

# 「언어별 보내는 순서」 표에 보일 언어(나머지는 「기타」 한 줄).
_ROUTE_LOCALES = ("ko", "ja", "en", "zh-CN", "zh-TW", "default")


def say(ko: str) -> str:
    """이름표의 한국어를 화면에 낼 때 — 영어로 등록된 화면의 영어 모드에서만 사전의 영어(`i18n.tr`), 그 밖엔 받은 그대로.

    콘솔이 떠 있지 않은 자리(일꾼·시험)에서는 콘솔을 불러들이지 않고 한국어를 돌려준다."""
    import sys
    i18n = sys.modules.get("src.seller_console.i18n")
    return i18n.tr(ko) if i18n is not None and ko else ko


def label_table(table: dict) -> dict:
    """화면 스크립트에 통째로 넘기는 이름표 — 값만 그 화면의 말로(`say`). 한국어 화면에서는 받은 표와 글자가 같다."""
    return {key: say(name) for key, name in table.items()}


def event_label(event: str) -> str:
    return say(EVENT_LABELS.get(str(event or "").strip(), "기타 안내"))


def locale_label(locale: str) -> str:
    return say(LOCALE_LABELS.get(str(locale or "").strip(), "기타"))


def send_error_label(error: str) -> str:
    return say(SEND_ERROR_LABELS.get(str(error or "").strip(), SEND_ERROR_FALLBACK))


def message_routes() -> list[dict]:
    """언어별 보내는 순서 — 실제 라우터 표에서 읽는다(화면에 따로 적어 두면 어긋난다)."""
    from src.cs_bot.channels import channel_label
    from src.messaging.router import LOCALE_PRIORITY
    return [{"language": locale_label(loc), "order": " → ".join(channel_label(c) for c in LOCALE_PRIORITY.get(loc, []))}
            for loc in _ROUTE_LOCALES if LOCALE_PRIORITY.get(loc)]
