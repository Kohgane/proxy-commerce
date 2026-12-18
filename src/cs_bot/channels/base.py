from __future__ import annotations
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

@dataclass
class InboundMessage:
    raw_id: str         # 외부 ID
    customer_id: str
    customer_name: str
    body: str
    received_at: str
    metadata: dict = field(default_factory=dict)  # 채널별 추가 정보(account·order_no·product_name)

class InboundChannelAdapter(ABC):
    name: str
    last_error: str = ""                          # 마지막 가져오기·보내기 실패 사유(화면에 그대로 보인다)

    @abstractmethod
    def is_active(self) -> bool:
        """환경변수/키 점검."""

    @abstractmethod
    def poll(self, since: str | None = None) -> list[InboundMessage]:
        """주기적 폴링. since 이후 신규 메시지 반환. 실패는 `last_error`에 남긴다(0건과 섞지 않는다)."""

    @abstractmethod
    def send_reply(self, customer_id: str, message: str, *, ref: str = "", account: str = "") -> bool:
        """답변 발송 — 상대 서버가 받았다고 답한 때만 True. 아니면 `last_error`에 사유."""

    def complete_since(self, account: str) -> str:
        """이번에 「답변 안 된 문의」를 **빠짐없이** 본 구간의 시작 시각. 못 봤으면 빈 값."""
        return ""


def inquiry_day(received_at: str, tz, days: int):
    """마켓이 조회하는 기간 안에서만 원문의 현지 접수일을 쓴다."""
    from datetime import datetime, timedelta
    try:
        value = datetime.fromisoformat(str(received_at).replace("Z", "+00:00"))
    except ValueError:
        return None
    if not value.tzinfo:
        return None
    today = datetime.now(tz).date()
    day = value.astimezone(tz).date()
    return day if today - timedelta(days=days - 1) <= day <= today else None


def matches_pending(rows, ref: str, original: str) -> bool:
    """미답변 조회에서 번호와 원문이 모두 일치한 문의 한 건만 허용한다."""
    matches = [row for row in rows if row.raw_id == ref]
    return bool(original.strip() and len(matches) == 1 and matches[0].body.strip() == original.strip())
