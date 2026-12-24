"""L1 랜딩 숫자 3개 — **DB 실측만**(가짜 숫자 금지). 0이면 0, 못 읽으면 None(화면은 「—」).

- 누적 수집 건수: collect_history(삭제 안 된 행, 전체 셀러)
- 등록 성공 건수: market_registrations(마켓이 등록을 받아 준 행 — 나중에 반려된 것은 뺀다)
- 연동 마켓 수: market_links(셀러가 키를 연결해 둔 마켓 종류, 계정 접미사는 한 마켓으로).
  같은 표에는 **연결이 아닌 줄**도 있다 — 자동 등록이 안 되는 마켓의 비밀 아닌 칸(`hand@<마켓>`)은 세지 않고,
  계정 프로필 줄(`<마켓>@<계정>`)은 그 마켓 한 곳으로 센다.
공개 페이지라 5분 캐시(방문마다 DB를 치지 않는다).
"""
from __future__ import annotations

import logging
import time
from typing import Dict, Optional

logger = logging.getLogger(__name__)
_TTL = 300
_cache: Dict[str, object] = {"at": 0.0, "val": None}


def _collected() -> Optional[int]:
    from src.db.pg import pg_enabled
    if pg_enabled():
        from src.db import pg
        with pg.query() as cur:
            from src.utils.test_accounts import NOT_TEST_SQL                 # Y12-D: 시험 계정(QA-TEST·dev)은 안 센다
            cur.execute("SELECT count(*) FROM collect_history WHERE deleted_at IS NULL AND " + NOT_TEST_SQL)
            return int(cur.fetchone()[0])
    from src.seller_console import collect_history_store as S
    from src.utils.test_accounts import is_test_account
    return sum(1 for r in S._in_memory if not r.get("deleted_at") and not is_test_account(r.get("seller_id")))


def _registered() -> Optional[int]:
    from src.db import market_registrations_pg as R
    if R.enabled():
        from src.db import pg
        with pg.query() as cur:
            cur.execute("SELECT count(*) FROM market_registrations WHERE deleted_at IS NULL AND status <> 'rejected'")
            return int(cur.fetchone()[0])
    return sum(1 for r in R._MEM.values() if r.get("status") != "rejected")


def _markets() -> Optional[int]:
    from src.db.pg import pg_enabled
    if not pg_enabled():
        return None                                   # 파일 저장소(개발)는 셀러 전체를 세지 않는다 — 모름
    from src.db import pg
    with pg.query() as cur:
        cur.execute("SELECT DISTINCT market FROM market_links WHERE deleted_at IS NULL")
        rows = [str(r[0] or "") for r in cur.fetchall()]
    return len(connected_market_codes(rows))


def connected_market_codes(keys) -> set:
    """`market_links.market` 값들 → 실제로 키를 연결한 마켓 코드 집합.

    - `hand@<마켓>` : 자동 등록이 안 되는 마켓에 적어 둔 판매자 ID(비밀 아님). 연결이 아니다 — 세지 않는다.
    - `<마켓>@<계정>` · `<마켓>_<계정>` : 같은 마켓의 다른 계정. 마켓 한 곳으로 센다.
    """
    from src.markets.registry import HAND_KEY_PREFIX
    out = set()
    for key in keys or ():
        key = str(key or "").strip()
        if not key or key.startswith(HAND_KEY_PREFIX):
            continue
        code = key.split("@", 1)[0].split("_")[0]
        if code:
            out.add(code)
    return out


def live(now: Optional[float] = None) -> Dict[str, Optional[int]]:
    now = now or time.time()
    if _cache["val"] is not None and now - float(_cache["at"]) < _TTL:
        return dict(_cache["val"])                    # type: ignore[arg-type]
    out: Dict[str, Optional[int]] = {}
    for key, fn in (("collected", _collected), ("registered", _registered), ("markets", _markets)):
        try:
            out[key] = fn()
        except Exception as exc:                      # noqa: BLE001 — 못 읽으면 「—」(0으로 꾸미지 않음)
            logger.warning("[공개 랜딩] %s 집계 실패: %s", key, exc)
            out[key] = None
    _cache.update(at=now, val=dict(out))
    return out


def reset() -> None:
    _cache.update(at=0.0, val=None)
