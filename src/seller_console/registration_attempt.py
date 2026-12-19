"""수집 상품별 생성 요청을 직렬화하고 응답 유실은 확인 전까지 보류한다."""
import time
import uuid

from src.db.image_translate_queue_pg import state_update
from src.uploaders.create_result import UNKNOWN, MESSAGE


def begin(item_id, markets, confirmations, *, confirmed_only=False):
    targets = [m for m in markets if m.split(":")[0] in ("coupang", "smartstore")]
    if not targets:
        return None, None
    confirmations = confirmations if isinstance(confirmations, dict) else {}
    key = f"registration:attempt:{item_id}"
    token = uuid.uuid4().hex
    blocked = {}

    def reserve(rows):
        now = time.time()
        pending = [m for m in targets if m in rows]
        recorded = next((rows[m]["product_id"] for m in pending if rows[m].get("product_id")), None)
        if recorded:
            blocked.update(ok=False, error=f"상품번호 {recorded} 등록 완료 — 대장 복구가 필요합니다. 다시 등록하지 마세요.",
                           product_id=recorded)
        elif confirmed_only and len(pending) != len(targets):
            blocked.update(ok=False, error="이전 확인 요청이 만료되었습니다. 등록 이력을 확인해 주세요.")
        elif any(rows[m]["until"] > now for m in pending):
            blocked.update(ok=False, error="등록 요청을 처리 중입니다. 등록 이력을 먼저 확인해 주세요.")
        elif any(confirmations.get(m) != rows[m]["token"] for m in pending):
            blocked.update(ok=False, needs_dup_confirm=True, error=MESSAGE + " " + ", ".join(pending),
                           registration_checks={m: rows[m]["token"] for m in pending})
        else:
            for market in targets:
                # 워커가 중단되면 30분 뒤부터 수동 확인만 허용한다.
                rows[market] = {"token": token, "until": now + 1800}
        return rows

    state_update(key, reserve)
    return (None, blocked) if blocked else ((key, token), None)


def finish(claim, results):
    key, token = claim

    def release(rows):
        for result in results:
            market = result["market"]
            if rows.get(market, {}).get("token") != token:
                continue
            if result.get("error_code") == UNKNOWN:
                rows[market]["until"] = 0
                if result.get("product_id"):
                    rows[market]["product_id"] = str(result["product_id"])
            else:
                del rows[market]
        return rows

    state_update(key, release)
