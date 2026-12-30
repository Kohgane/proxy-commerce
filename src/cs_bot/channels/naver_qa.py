"""스마트스토어 상품 문의 — 커머스API 공식 문서 기준(스토어마다 따로).

- 조회 `GET /v1/contents/qnas` (답변 안 된 것, fromDate·toDate 필수)
- 답변 `PUT /v1/contents/qnas/{questionId}` 본문 `{commentContent}`
앱에 「문의」 권한이 없으면 403 — 그대로 안내한다. 1:1 문의와 톡톡은 여기서 다루지 않는다."""
from __future__ import annotations
import logging
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
from .base import InboundChannelAdapter, InboundMessage, inquiry_day, matches_pending

logger = logging.getLogger(__name__)
_KST = timezone(timedelta(hours=9))
_DAYS = 14
_MAX_PAGES = 5


def _uploaders() -> dict:
    """키가 있는 스토어만 {스토어: 업로더} — 같은 앱 키를 두 번 돌지 않는다."""
    from src.seller_console.smartstore_routing import STORES
    from src.uploaders.naver_uploader import NaverSmartStoreUploader
    out, seen = {}, set()
    for st in STORES:
        up = NaverSmartStoreUploader(account=st)
        if up.client_id and up.client_secret and up.client_id not in seen:
            seen.add(up.client_id)
            out[st] = up
    return out


def _why(res: dict, *, sending: bool = False) -> str:
    """판매자에게 보일 사유 한 줄. 상태 번호는 기록에만 남긴다."""
    status = int(res.get("http_status") or 0)
    if status == 403:
        return "스마트스토어 앱에 「문의」 권한이 없어요. 커머스API센터의 내 앱에서 추가해 주세요"
    if status:
        logger.warning("naver_qa %s 거절: status=%s", "답변" if sending else "조회", status)
        if sending:
            return "스마트스토어가 답변을 받지 않았어요. 판매자센터에서 문의 상태를 확인한 뒤 다시 보내 주세요."
        return "스마트스토어에서 문의를 불러오지 못했어요. 잠시 뒤 다시 불러와 주세요."
    return "스마트스토어에 연결하지 못했어요. 마켓 연결에서 연결 키를 확인해 주세요"


class NaverQAAdapter(InboundChannelAdapter):
    name = "naver_qa"

    def __init__(self):
        self._complete: dict[str, str] = {}

    def is_active(self) -> bool:
        return bool(_uploaders())

    def complete_since(self, account: str) -> str:
        return self._complete.get(account, "")

    def poll(self, since: str | None = None) -> list[InboundMessage]:
        from src.seller_console.smartstore_routing import store_label
        self._complete, errors, out = {}, [], []
        for st, up in _uploaders().items():
            try:
                out.extend(self._fetch(st, up))
                if not self.complete_since(st):
                    errors.append("일부 문의만 조회했습니다. 판매자센터에서 나머지를 확인하세요.")
            except Exception as exc:                             # 한 스토어가 막혀도 다른 스토어는 본다
                logger.warning("naver_qa %s 조회 실패: %s", st, exc)
                errors.append(f"{store_label(st)}: {exc if isinstance(exc, RuntimeError) else '연결하지 못했어요'}")
        self.last_error = " · ".join(errors)
        return out

    def _fetch(self, st: str, up, *, day=None) -> list[InboundMessage]:
        now = datetime.now(_KST)
        start = now - timedelta(days=_DAYS)
        if day:
            start = datetime.combine(day, datetime.min.time(), _KST)
            now = min(now, start + timedelta(days=1, milliseconds=-1))
        stamp = lambda d: d.isoformat(timespec="milliseconds")   # noqa: E731
        out, page, complete = [], 1, True
        while True:
            q = urlencode({"page": page, "size": 100, "answered": "false", "fromDate": stamp(start), "toDate": stamp(now)})
            res = up._api_request("GET", f"/v1/contents/qnas?{q}", max_attempts=1)
            if res.get("error"):
                raise RuntimeError(_why(res))
            if not isinstance(res.get("contents"), list):
                raise RuntimeError("스마트스토어 응답을 읽지 못했어요")
            for it in res["contents"]:
                if not it.get("questionId"):
                    complete = False
                    continue
                if it.get("answered") or it.get("commentContent"):
                    continue
                who = str(it.get("maskedWriterId") or "")
                out.append(InboundMessage(
                    raw_id=str(it.get("questionId") or ""), customer_id=who, customer_name=who or "스마트스토어 고객",
                    body=str(it.get("question") or ""), received_at=str(it.get("createDate") or ""),
                    metadata={"account": st, "product_id": str(it.get("productId") or ""),
                              "product_name": str(it.get("productName") or "")}))
            if res.get("totalPages") is None and len(res["contents"]) >= 100:
                complete = False
            if page >= int(res.get("totalPages") or 1):
                break
            if page >= _MAX_PAGES:
                complete = False
                break
            page += 1
        if day:
            return out if complete else []
        if complete:
            self._complete[st] = start.isoformat()
        return [m for m in out if m.raw_id]

    def is_pending(self, account, ref, original, received_at, up=None) -> bool:
        up = up or _uploaders().get(account)
        if up is None:
            return False
        day = inquiry_day(received_at, _KST, _DAYS)
        try:
            return day is not None and matches_pending(self._fetch(account, up, day=day), ref, original)
        except Exception:
            return False

    def send_reply(self, customer_id: str, message: str, *, ref: str = "", account: str = "",
                   original: str = "", received_at: str = "", on_attempt=None) -> bool:
        self.last_error = ""
        if not ref:
            self.last_error = "문의 번호를 몰라 보낼 수 없어요"
            return False
        up = _uploaders().get(account)
        if up is None:
            self.last_error = "이 문의가 들어온 스토어가 연결돼 있지 않아요"
            return False
        if not self.is_pending(account, ref, original, received_at, up=up):
            self.last_error = "스마트스토어에서 같은 미답변 문의를 확인하지 못해 보내지 않았어요. 판매자센터에서 확인해 주세요."
            return False
        try:
            if on_attempt:
                on_attempt()
            res = up._api_request("PUT", f"/v1/contents/qnas/{ref}", {"commentContent": message}, max_attempts=1)
        except Exception as exc:                                 # noqa: BLE001
            logger.warning("naver_qa 답변 발송 실패: %s", exc)
            res = {"error": "연결 실패"}
        if res.get("error"):
            self.last_error = _why(res, sending=True)
            return False
        return True
