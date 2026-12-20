"""한 주문의 단건·일괄 송장이 동시에 마켓으로 나가지 않게 한다."""
from contextlib import contextmanager
import hashlib
import logging
import time
import uuid

from src.db.image_translate_queue_pg import state_update

logger = logging.getLogger(__name__)
# 워커가 강제 종료되어도 영구 잠금은 남기지 않는다. 마켓 호출 제한은 10초.
_LEASE_SECONDS = 600


class TrackingUnconfirmed(Exception):
    """송장을 전송했지만 해당 주문의 승인·거절을 확인하지 못했다."""


@contextmanager
def claim_tracking(marketplace, order_id, *, result=None):
    identity = f"{marketplace}:{str(order_id).strip()}"
    key = "tracking:send:" + hashlib.sha256(identity.encode()).hexdigest()
    token = uuid.uuid4().hex

    def reserve(current):
        now = time.time()
        if current.get("until", 0) > now:
            return current
        return {"token": token, "until": now + _LEASE_SECONDS}

    try:
        acquired = state_update(key, reserve).get("token") == token
    except Exception:
        logger.exception("송장 전송 잠금 확인 실패")
        yield "전송 상태를 확인하지 못해 송장을 보내지 않았습니다. 주문을 다시 동기화하세요."
        return
    if not acquired:
        yield "이미 송장을 처리 중이거나 저장 확인이 필요합니다. 재전송하지 말고 마켓 확인 후 동기화하세요."
        return
    try:
        yield None
    finally:
        try:
            # 응답 유실 또는 마켓 승인 후 저장 실패 시 만료 전까지 재전송을 막는다.
            if not (result and (result.get("tracking_unknown") or
                                (result.get("ok") and not result.get("local_ok")))):
                state_update(key, lambda current: {} if current.get("token") == token else current)
        except Exception:
            # 잠금 해제 장애가 이미 받은 마켓 승인 결과를 바꾸면 안 된다.
            logger.exception("송장 전송 잠금 해제 실패")
