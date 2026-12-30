"""쿠팡 상품별 고객문의 — 공식 문서(developers.coupangcorp.com) 기준.

- 조회 `GET  .../openapi/apis/api/v5/vendors/{vendorId}/onlineInquiries` (한 번에 7일·50건까지)
- 답변 `POST .../openapi/apis/api/v4/vendors/{vendorId}/onlineInquiries/{inquiryId}/replies`
  본문 `{content, vendorId, replyBy}` — replyBy는 윙 로그인 아이디.
두 계정을 따로 돌고, 호출은 고정 IP 관문(`relay_request`)을 지난다."""
from __future__ import annotations
import logging
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
from .base import InboundChannelAdapter, InboundMessage, inquiry_day, matches_pending

logger = logging.getLogger(__name__)
_KST = timezone(timedelta(hours=9))
_LIST = "/v2/providers/openapi/apis/api/v5/vendors/{v}/onlineInquiries"
_REPLY = "/v2/providers/openapi/apis/api/v4/vendors/{v}/onlineInquiries/{q}/replies"
_WINDOWS = 2          # 7일씩 두 번 = 최근 14일
_MAX_PAGES = 5


def _label(account: str) -> str:
    from src.pipeline.coupang_replicate import COUPANG_ACCOUNTS
    return "쿠팡 " + str((COUPANG_ACCOUNTS.get(account) or {}).get("label") or account)


def _kst_iso(raw) -> str:
    """쿠팡 시각은 한국시간인데 시간대 표시가 없다 — 붙여서 저장한다(없으면 9시간 어긋난다)."""
    try:
        dt = datetime.fromisoformat(str(raw or "").strip().replace("Z", "+00:00"))
    except ValueError:
        return datetime.now(timezone.utc).isoformat()
    return (dt if dt.tzinfo else dt.replace(tzinfo=_KST)).isoformat()


def _call(account: str, method: str, path: str, query: dict | None = None, body: dict | None = None):
    from src.market_relay import relay_request
    from src.pipeline.coupang_replicate import _COUPANG_API_BASE, _account_creds, _coupang_sign
    access, secret, vendor = _account_creds(account)
    date = datetime.now(timezone.utc).strftime("%y%m%dT%H%M%SZ")
    qs = urlencode(query or {})
    sig = _coupang_sign(secret, method, path + qs, date)          # 서명은 물음표 없이 이어 붙인다
    headers = {"Authorization": f"CEA algorithm=HmacSHA256, access-key={access}, signed-date={date}, signature={sig}",
               "Content-Type": "application/json;charset=UTF-8"}
    # 답변은 다시 보내지 않는다(retries=0) — 응답만 늦은 것이면 같은 답이 두 번 달린다.
    extra = {"json": body, "retries": 0} if method == "POST" else {}
    return relay_request(method, _COUPANG_API_BASE + path + (f"?{qs}" if qs else ""), headers=headers,
                         timeout=15, market="coupang", key=str(vendor or ""), **extra)


def _why(resp, *, sending: bool = False) -> str:
    """판매자에게 보일 사유 한 줄. 상태 번호와 쿠팡 원문은 기록에만 남긴다."""
    status = int(getattr(resp, "status_code", 0) or 0)
    if status in (401, 403):
        return "쿠팡이 연결 정보를 받아 주지 않았어요. 마켓 연결에서 연결 키를 확인해 주세요"
    if status == 429:
        return "쿠팡에 요청이 몰려 있어요. 잠시 뒤 다시 보내 주세요." if sending else "쿠팡에 요청이 몰려 있어요. 잠시 뒤 다시 불러와 주세요."
    try:
        msg = str((resp.json() or {}).get("message") or "").strip()
    except Exception:                                            # noqa: BLE001
        msg = ""
    logger.warning("coupang_qa %s 거절: status=%s message=%s", "답변" if sending else "조회", status, msg[:200])
    if sending:
        return "쿠팡이 답변을 받지 않았어요. 윙에서 문의 상태를 확인한 뒤 다시 보내 주세요."
    return "쿠팡에서 문의를 불러오지 못했어요. 잠시 뒤 다시 불러와 주세요."


class CoupangQAAdapter(InboundChannelAdapter):
    name = "coupang_qa"

    def __init__(self):
        self._complete: dict[str, str] = {}

    def is_active(self) -> bool:
        from src.pipeline.coupang_replicate import ready_accounts
        return bool(ready_accounts())

    def complete_since(self, account: str) -> str:
        return self._complete.get(account, "")

    def poll(self, since: str | None = None) -> list[InboundMessage]:
        from src.pipeline.coupang_replicate import ready_accounts
        self._complete, errors, out = {}, [], []
        for acct in ready_accounts():
            try:
                out.extend(self._fetch(acct))
                if not self.complete_since(acct):
                    errors.append("일부 문의만 조회했습니다. 판매자센터에서 나머지를 확인하세요.")
            except Exception as exc:                             # 한 계정이 막혀도 다른 계정은 본다
                logger.warning("coupang_qa %s 조회 실패: %s", acct, exc)
                errors.append(f"{_label(acct)}: {exc if isinstance(exc, RuntimeError) else '연결하지 못했어요'}")
        self.last_error = " · ".join(errors)
        return out

    def _fetch(self, acct: str, *, day=None) -> list[InboundMessage]:
        from src.pipeline.coupang_replicate import _account_creds
        vendor = _account_creds(acct)[2]
        if not vendor:
            raise RuntimeError("업체코드가 없어요. 마켓 연결에서 넣어 주세요")
        out, today, complete = [], datetime.now(_KST).date(), True
        for w in range(1 if day else _WINDOWS):
            end = day or today - timedelta(days=7 * w)
            start = day or end - timedelta(days=6)
            page = 1
            while True:
                resp = _call(acct, "GET", _LIST.format(v=vendor), {
                    "vendorId": vendor, "answeredType": "NOANSWER", "inquiryStartAt": start.isoformat(),
                    "inquiryEndAt": end.isoformat(), "pageNum": page, "pageSize": 50})
                if int(getattr(resp, "status_code", 0) or 0) != 200:
                    raise RuntimeError(_why(resp))
                payload = resp.json() or {}
                data = payload.get("data")
                if (str(payload.get("code", "200")) not in {"200", "SUCCESS"}
                        or not isinstance(data, dict) or not isinstance(data.get("content"), list)):
                    raise RuntimeError("쿠팡 응답을 읽지 못했어요")
                for it in data["content"]:
                    if not it.get("inquiryId"):
                        complete = False
                        continue
                    if it.get("answered") or it.get("answerContent") or it.get("answeredType", "NOANSWER") != "NOANSWER":
                        continue
                    orders = [str(o) for o in (it.get("orderIds") or []) if o]
                    out.append(InboundMessage(
                        raw_id=str(it.get("inquiryId") or ""), customer_id="", customer_name="쿠팡 고객",
                        body=str(it.get("content") or ""), received_at=_kst_iso(it.get("inquiryAt")),
                        metadata={"account": acct, "order_no": orders[0] if orders else "",
                                  "product_id": str(it.get("sellerProductId") or "")}))
                pages = (data.get("pagination") or {}).get("totalPages")
                if pages is None and len(data["content"]) >= 50:
                    complete = False
                total = int(pages or 1)
                if page >= total:
                    break
                if page >= _MAX_PAGES:
                    complete = False
                    break
                page += 1
        if day:
            return out if complete else []
        if complete:
            self._complete[acct] = datetime.combine(start, datetime.min.time(), _KST).isoformat()
        return [m for m in out if m.raw_id]

    def is_pending(self, account, ref, original, received_at) -> bool:
        from src.pipeline.coupang_replicate import ready_accounts
        if account not in ready_accounts():
            return False
        day = inquiry_day(received_at, _KST, 7 * _WINDOWS)
        try:
            return day is not None and matches_pending(self._fetch(account, day=day), ref, original)
        except Exception:
            return False

    def send_reply(self, customer_id: str, message: str, *, ref: str = "", account: str = "",
                   original: str = "", received_at: str = "", on_attempt=None) -> bool:
        from src.pipeline.coupang_replicate import ready_accounts, _account_creds
        self.last_error = ""
        if not ref:
            self.last_error = "쿠팡 문의 번호를 몰라 보낼 수 없어요"
            return False
        if account not in ready_accounts():
            self.last_error = "이 문의가 들어온 쿠팡 계정이 연결돼 있지 않아요"
            return False
        from src.uploaders.coupang_uploader import CoupangUploader
        access, secret, vendor = _account_creds(account)
        wing_id = (CoupangUploader(access_key=access, secret_key=secret, vendor_id=vendor, account=account)
                   .vendor_user_id or "").strip()
        if not (vendor and wing_id):
            self.last_error = "윙 로그인 아이디가 없어 쿠팡이 답변을 받지 않아요. 마켓 연결에서 넣어 주세요"
            return False
        if not self.is_pending(account, ref, original, received_at):
            self.last_error = "쿠팡에서 같은 미답변 문의를 확인하지 못해 보내지 않았어요. 윙에서 확인해 주세요."
            return False
        try:
            if on_attempt:
                on_attempt()
            resp = _call(account, "POST", _REPLY.format(v=vendor, q=ref),
                         body={"content": message, "vendorId": vendor, "replyBy": wing_id})
            if int(getattr(resp, "status_code", 0) or 0) != 200:
                self.last_error = _why(resp, sending=True)
                return False
            code = str((resp.json() or {}).get("code") or "")
        except Exception as exc:                                 # noqa: BLE001
            logger.warning("coupang_qa 답변 발송 실패: %s", exc)
            self.last_error = "쿠팡 응답을 받지 못했어요. 윙에서 답변이 달렸는지 먼저 확인해 주세요"
            return False
        if code not in ("200", "SUCCESS"):                       # HTTP 200이어도 본문이 실패면 실패다
            self.last_error = _why(resp, sending=True)
            return False
        return True
