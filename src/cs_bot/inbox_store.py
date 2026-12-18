from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import logging
import os
import re
import threading
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

_WORKSHEET_NAME = "cs_inbox"
_HEADERS = [
    "message_id",
    "channel",
    "direction",
    "customer_id",
    "customer_name",
    "order_no",
    "body",
    "language",
    "category",
    "priority",
    "status",
    "suggested_reply",
    "final_reply",
    "matched_faq_id",
    "sla_deadline",
    "received_at",
    "responded_at",
]

# 문의 상태 — **실제로 나간 답변**과 「보내지 않고 닫은 것」을 섞지 않는다.
#   resolved는 예전 기록이다: 그때는 보내지 않고도 이 값이 적혀서 「보냄」으로 세지 않는다.
STATUS_LABELS = {
    "open": "답변 대기",
    "in_progress": "보류",
    "market_check": "마켓 확인 필요",
    "sent": "답변 보냄",
    "auto_handled": "자동 답변 보냄",
    "closed": "보내지 않고 처리함",
    "elsewhere": "마켓에서 처리됨",
    "resolved": "처리함(예전 기록)",
}
SENT_STATUSES = frozenset({"sent", "auto_handled"})
DONE_STATUSES = SENT_STATUSES | {"closed", "elsewhere", "resolved"}

_STATE_PREFIX = "cs:msg:"
_IMPORTED_KEY = "cs:imported"


def make_message_id(channel: str, account: str, raw_id: str) -> str:
    """채널·계정·문의 번호로 고정한 번호 — 같은 문의를 몇 번 가져와도 한 줄이다."""
    rid = str(raw_id or "").strip()
    if not rid:
        return f"msg_{uuid.uuid4().hex[:12]}"
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", rid):            # 메일 번호(<...@...>)처럼 주소에 못 쓰는 값
        rid = hashlib.sha1(rid.encode("utf-8")).hexdigest()[:20]
    return f"{channel}:{account}:{rid}"


@dataclass
class CSMessage:
    message_id: str
    channel: str
    direction: str
    customer_id: str
    customer_name: str
    order_no: str = ""
    body: str = ""
    language: str = "ko"
    category: str = ""
    priority: int = 0
    status: str = "open"
    suggested_reply: str = ""
    final_reply: str = ""
    matched_faq_id: str = ""
    sla_deadline: str = ""
    received_at: str = ""
    responded_at: str = ""
    raw_id: str = ""          # 마켓의 문의 번호 — 답변을 보낼 때 필요하다
    account: str = ""         # 어느 계정으로 들어왔나(gogane·chezgoga …)
    product_name: str = ""
    send_error: str = ""      # 마지막 전송 실패 사유(성공하면 비운다)

    @property
    def status_label(self) -> str:
        return STATUS_LABELS.get(self.status, "답변 대기")

    @property
    def done(self) -> bool:
        return self.status in DONE_STATUSES

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: dict) -> "CSMessage":
        # 시트에는 옛 칸만 있다 — 번호에 담긴 계정·문의 번호를 되살린다.
        parts = str(payload.get("message_id") or "").split(":")
        _acct, _raw = (parts[1], parts[2]) if len(parts) == 3 else ("", "")
        return cls(
            message_id=str(payload.get("message_id") or ""),
            channel=str(payload.get("channel") or "telegram"),
            direction=str(payload.get("direction") or "inbound"),
            customer_id=str(payload.get("customer_id") or ""),
            customer_name=str(payload.get("customer_name") or ""),
            order_no=str(payload.get("order_no") or ""),
            body=str(payload.get("body") or ""),
            language=str(payload.get("language") or "ko"),
            category=str(payload.get("category") or ""),
            priority=int(payload.get("priority") or 0),
            status=str(payload.get("status") or "open"),
            suggested_reply=str(payload.get("suggested_reply") or ""),
            final_reply=str(payload.get("final_reply") or ""),
            matched_faq_id=str(payload.get("matched_faq_id") or ""),
            sla_deadline=str(payload.get("sla_deadline") or ""),
            received_at=str(payload.get("received_at") or ""),
            responded_at=str(payload.get("responded_at") or ""),
            raw_id=str(payload.get("raw_id") or _raw),
            account=str(payload.get("account") or _acct),
            product_name=str(payload.get("product_name") or ""),
            send_error=str(payload.get("send_error") or ""),
        )


@dataclass
class DeliveryClaim:
    attempted: bool

    def mark_attempted(self):
        self.attempted = True


@contextmanager
def claim_message(message_id, *, sending=True):
    """수집·수동 처리 간 한 건만 선점. 전송 뒤 저장 실패 시 중복 발송을 막도록 선점을 유지한다."""
    from src.db.image_translate_queue_pg import state_update

    key = "cs:delivery:" + hashlib.sha256(message_id.encode()).hexdigest()
    token = uuid.uuid4().hex
    claim = state_update(key, lambda old: old or {"token": token, "at": _now_iso()})
    if claim.get("token") != token:
        yield False
        return
    delivery = DeliveryClaim(attempted=sending)
    completed = False
    try:
        yield delivery
        completed = True
    finally:
        if completed or not delivery.attempted:
            state_update(key, lambda old: {} if old.get("token") == token else old)


class InboxStorageError(RuntimeError):
    """문의 원장의 최신 상태를 읽거나 저장하지 못했다."""


class InboxStore:
    """Sheets 우선, JSONL 폴백."""

    _LOCK = threading.RLock()

    def __init__(self, fallback_path: Optional[str] = None):
        path = fallback_path or os.getenv("CS_INBOX_FALLBACK_PATH", "data/cs_inbox.jsonl")
        self._fallback_path = Path(path)
        self._fallback_path.parent.mkdir(parents=True, exist_ok=True)

        self._worksheet = None
        self._local = False

    def _open_ws(self):
        if self._local or self._worksheet is not None:
            return self._worksheet
        sheet_id = os.getenv("GOOGLE_SHEET_ID")
        if not sheet_id:
            return None
        try:
            from src.utils.sheets import get_or_create_worksheet, open_sheet_object
            from gspread.exceptions import WorksheetNotFound

            sheet = open_sheet_object(sheet_id)
            try:
                self._worksheet = get_or_create_worksheet(sheet, _WORKSHEET_NAME, headers=_HEADERS)
            except WorksheetNotFound:
                self._local = True
                return None
            return self._worksheet
        except Exception as exc:
            raise InboxStorageError("문의 시트 연결 실패") from exc

    @staticmethod
    def _records(ws):
        try:
            return ws.get_all_records(numericise_ignore=["all"])
        except Exception as exc:
            raise InboxStorageError("문의 시트 조회 실패") from exc

    def _read_fallback(self) -> list[CSMessage]:
        if not self._fallback_path.exists():
            return []
        items: list[CSMessage] = []
        try:
            with self._fallback_path.open("r", encoding="utf-8") as f:
                for line in f:
                    raw = line.strip()
                    if not raw:
                        continue
                    try:
                        items.append(CSMessage.from_dict(json.loads(raw)))
                    except Exception as exc:
                        raise InboxStorageError("문의 파일 레코드 손상") from exc
        except OSError as exc:
            raise InboxStorageError("문의 파일 조회 실패") from exc
        return items

    def _write_fallback(self, entries: list[CSMessage]) -> None:
        with self._LOCK:
            tmp = self._fallback_path.with_suffix(".tmp")
            try:
                with tmp.open("w", encoding="utf-8") as f:
                    for entry in entries:
                        f.write(json.dumps(entry.to_dict(), ensure_ascii=False) + "\n")
                tmp.replace(self._fallback_path)
            finally:
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except Exception:
                        pass

    @staticmethod
    def _row_to_message(row: dict) -> CSMessage:
        return CSMessage.from_dict(row)

    @staticmethod
    def _message_to_row(msg: CSMessage) -> list[str]:
        data = msg.to_dict()
        return [
            data["message_id"],
            data["channel"],
            data["direction"],
            data["customer_id"],
            data["customer_name"],
            data["order_no"],
            data["body"],
            data["language"],
            data["category"],
            str(data["priority"]),
            data["status"],
            data["suggested_reply"],
            data["final_reply"],
            data["matched_faq_id"],
            data["sla_deadline"],
            data["received_at"],
            data["responded_at"],
        ]

    def message_ids(self) -> set[str]:
        ws = self._open_ws()
        if ws is not None:
            return {str(r["message_id"]) for r in self._records(ws) if r.get("message_id")}
        return {msg.message_id for msg in self._read_fallback()}

    def list_messages(self, status: str | None = None, channel: str | None = None, limit: int = 100) -> list[CSMessage]:
        ws = self._open_ws()
        rows: list[CSMessage]
        if ws is not None:
            rows = [self._row_to_message(r) for r in self._records(ws)]
        else:
            rows = self._read_fallback()

        if status:
            rows = [x for x in rows if x.status == status]
        if channel:
            rows = [x for x in rows if x.channel == channel]

        rows.sort(key=lambda x: (x.received_at, x.message_id), reverse=True)
        return rows[: max(1, int(limit or 100))]

    def get(self, message_id: str) -> CSMessage | None:
        ws = self._open_ws()
        if ws is not None:
            for row in self._records(ws):
                if row.get("message_id") == message_id:
                    return self._row_to_message(row)
            return None
        for msg in self._read_fallback():
            if msg.message_id == message_id:
                return msg
        return None

    def upsert(self, msg: CSMessage) -> CSMessage:
        now = _now_iso()
        if not msg.message_id:
            msg.message_id = f"msg_{uuid.uuid4().hex[:12]}"
        if not msg.received_at:
            msg.received_at = now

        ws = self._open_ws()
        if ws is not None:
            try:
                rows = self._records(ws)
                for i, row in enumerate(rows):
                    if row.get("message_id") == msg.message_id:
                        row_num = i + 2
                        ws.update(range_name=f"A{row_num}:Q{row_num}",
                                  values=[self._message_to_row(msg)], raw=True)
                        return msg
                ws.append_row(self._message_to_row(msg))
                return msg
            except Exception as exc:
                raise InboxStorageError("문의 시트 저장 실패") from exc

        with self._LOCK:
            rows = self._read_fallback()
            replaced = False
            for i, existing in enumerate(rows):
                if existing.message_id == msg.message_id:
                    rows[i] = msg
                    replaced = True
                    break
            if not replaced:
                rows.append(msg)
            self._write_fallback(rows)
        return msg

    def set_market_check(self, message_id: str, expected: str, status: str) -> bool:
        """수집 중에는 상태 한 칸만 바꾼다. 이미 처리한 답변과 작성 중인 초안은 유지한다."""
        if expected not in {"open", "in_progress", "market_check"} or status not in {"market_check", "open", "in_progress"}:
            return False
        with claim_message(message_id, sending=False) as acquired:
            if not acquired:
                return False
            ws = self._open_ws()
            if ws is not None:
                for index, record in enumerate(self._records(ws), start=2):
                    if record.get("message_id") == message_id and record.get("status") == expected:
                        ws.update_cell(index, _HEADERS.index("status") + 1, status)
                        return True
                return False
            with self._LOCK:
                rows = self._read_fallback()
                for row in rows:
                    if row.message_id == message_id and row.status == expected:
                        row.status = status
                        self._write_fallback(rows)
                        return True
        return False

    def mark_responded(self, message_id: str, final_reply: str) -> bool:
        msg = self.get(message_id)
        if not msg:
            return False
        msg.final_reply = final_reply
        msg.status = "sent"
        msg.responded_at = _now_iso()
        return self.upsert(msg).message_id == message_id

    def stats_24h(self) -> dict:
        now = datetime.now(timezone.utc)
        since = now - timedelta(hours=24)
        rows = self.list_messages(limit=5000)
        recent = [x for x in rows if _parse_dt(x.received_at) and _parse_dt(x.received_at) >= since]

        total = len(recent)
        waiting = [x for x in rows if not x.done]               # 하루가 지나도 답을 기다리는 문의는 계속 센다
        sent = [x for x in recent if x.status in SENT_STATUSES]

        response_minutes: list[float] = []
        for row in sent:
            recv = _parse_dt(row.received_at)
            resp = _parse_dt(row.responded_at)
            if recv and resp and resp >= recv:
                response_minutes.append((resp - recv).total_seconds() / 60)

        avg_minutes = sum(response_minutes) / len(response_minutes) if response_minutes else 0.0
        response_rate = (len(sent) / total * 100) if total else 0.0

        return {
            "new_24h": total,
            "unanswered": len(waiting),
            "urgent_unanswered": len([x for x in waiting if x.priority >= 2]),
            "responded": len(sent),
            "response_rate": round(response_rate, 1),
            "avg_response_minutes": round(avg_minutes, 1),
        }


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_dt(raw: str) -> datetime | None:
    if not raw:
        return None
    try:
        value = str(raw).replace("Z", "+00:00")
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None
