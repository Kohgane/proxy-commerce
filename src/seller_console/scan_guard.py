"""셀러별 외부 조회 시작 간격을 기존 기능별 저장소에서 원자적으로 확인한다."""
import math
import time

from src.db import image_translate_queue_pg as state


class ScanCooldown(Exception):
    def __init__(self, seconds: int):
        self.seconds = seconds
        super().__init__(f"{seconds}초 뒤에 다시 조회해 주세요.")


def reserve(storage_key: str):
    def claim(current):
        now = time.time()
        remaining = current.get("scan_until", 0) - now
        if remaining > 0:
            raise ScanCooldown(math.ceil(remaining))
        return {**current, "scan_until": now + 60}

    return state.state_update(storage_key, claim)["scan_until"]


def remaining(scanner) -> int:
    until = getattr(scanner, "scan_until", 0)
    if not isinstance(until, (int, float)) or not math.isfinite(until):
        return 0
    return max(0, math.ceil(until - time.time()))
