"""11번가 문의 — 자동으로 가져오거나 답하는 길이 **아직 없다.**

예전 코드의 주소는 공식 문서에서 확인되지 않았다. 확인되지 않은 주소로 부르지 않고, 없다고 말한다."""
from __future__ import annotations
from .base import InboundChannelAdapter, InboundMessage


class ElevenQAAdapter(InboundChannelAdapter):
    name = "eleven_qa"
    last_error = "11번가 문의: 여기서는 아직 가져오거나 답할 수 없어요. 셀러오피스에서 답변해 주세요"

    def is_active(self) -> bool:
        return False

    def poll(self, since: str | None = None) -> list[InboundMessage]:
        return []

    def send_reply(self, customer_id: str, message: str, *, ref: str = "", account: str = "") -> bool:
        return False
