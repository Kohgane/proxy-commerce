"""src/db/market_links_pg.py — 마켓 연결정보(자격증명) Postgres 백엔드(이관 2단계).

market_credentials의 저장을 data/<seller>.json(Render ephemeral) → PG(영속)로. 값은 앱이
Fernet으로 암호화한 뒤 enc_blob(암호화 컬럼)에 저장 — DB엔 암호문만. 복호화 키 없으면 평문
JSON(is_encrypted=false, 개발용)로 저장하되 경고(market_credentials가 담당).

market_credentials가 fernet/필드 정제를 담당하고, 이 모듈은 (user_id, market)별 blob 저장·조회만.
"""
from __future__ import annotations

import json
import logging

from . import pg

logger = logging.getLogger(__name__)

# F34-1: **읽기 실패를 「비어 있음」이라 말하지 않는다.**
#   실측(오너 2026-09-19): 드로어에 6칸을 넣고 저장했는데 사전검증이 **7칸 전부 「비어 있음」**.
#   복호화가 실패하면 `_decode`가 조용히 `{}`를 돌려줬고, 그 빈 dict가 화면·검증기를 지나
#   「입력한 적 없음」처럼 보였다. **못 읽은 것과 없는 것은 다른 사건이다.**
_LAST_READ_ERROR: dict = {}


def last_read_error() -> dict:
    """마지막 읽기 실패 — `{reason, at}`. 성공적으로 읽으면 비워진다."""
    return dict(_LAST_READ_ERROR)


def _note_read_error(reason: str) -> None:
    from datetime import datetime, timezone
    from src.utils.redact import scrub_infra
    _LAST_READ_ERROR.clear()
    _LAST_READ_ERROR.update({
        "reason": scrub_infra(reason),
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds")})


def _clear_read_error() -> None:
    _LAST_READ_ERROR.clear()


def _tag_read_error(seller_id) -> None:
    """방금 난 읽기 실패가 **누구의 값**을 읽다 난 것인지 적는다 — 다른 사람이 물을 때 그 사람 일로 말하지 않게."""
    if _LAST_READ_ERROR:
        _LAST_READ_ERROR["seller"] = str(seller_id or "")


def _encode(values: dict):
    """values dict → (enc_blob, is_encrypted). 키 있으면 Fernet 암호문, 없으면 평문 JSON."""
    from src.seller_console import market_credentials as mc
    raw = json.dumps(values or {}, ensure_ascii=False)
    fernet = mc._fernet()
    if fernet:
        return fernet.encrypt(raw.encode("utf-8")).decode("utf-8"), True
    logger.warning("암호화 키 없음 — 마켓 자격증명을 평문으로 저장(개발용). MARKET_CRED_ENC_KEY 설정 권장.")
    return raw, False


def _decode(enc_blob: str, is_encrypted: bool) -> dict:
    try:
        if is_encrypted:
            from src.seller_console import market_credentials as mc
            fernet = mc._fernet()
            if not fernet:
                # 키가 없어서 못 읽은 것이다 — **저장된 게 없는 것이 아니다.**
                _note_read_error("암호화된 값인데 복호화 키가 없습니다"
                                 "(MARKET_CRED_ENC_KEY 또는 SECRET_KEY 확인)")
                logger.warning("암호화된 자격증명이나 복호화 키 없음 — 빈 값")
                return {}
            raw = fernet.decrypt(str(enc_blob or "").encode()).decode("utf-8")
        else:
            raw = enc_blob or "{}"
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        # 키가 바뀌었거나 값이 깨졌다 — 그 사실을 올린다(빈 값으로 덮지 않는다).
        _note_read_error(f"복호화 실패: {type(exc).__name__}")
        logger.warning("자격증명 복호화 실패: %s", exc)
        return {}


def load_all(seller_id: str) -> dict:
    """{market: {env: value}} — 셀러의 모든 마켓 연결정보."""
    _clear_read_error()
    out = {}
    with pg.query() as cur:
        cur.execute("SELECT market, enc_blob, is_encrypted FROM market_links WHERE user_id=%s AND deleted_at IS NULL",
                    (str(seller_id or ""),))
        for market, enc_blob, is_enc in cur.fetchall():
            out[market] = _decode(enc_blob, is_enc)
    _tag_read_error(seller_id)
    return out


def linked_sellers(markets) -> list:
    """이 마켓들 중 하나라도 저장해 둔 셀러 신원 목록(값은 읽지 않는다)."""
    with pg.query() as cur:
        cur.execute("SELECT DISTINCT user_id FROM market_links WHERE market = ANY(%s) AND deleted_at IS NULL AND user_id <> '' ORDER BY user_id",
                    (list(markets),))
        return [r[0] for r in cur.fetchall()]


def get(seller_id: str, market: str) -> dict:
    _clear_read_error()
    with pg.query() as cur:
        cur.execute("SELECT enc_blob, is_encrypted FROM market_links WHERE user_id=%s AND market=%s AND deleted_at IS NULL LIMIT 1",
                    (str(seller_id or ""), market))
        r = cur.fetchone()
        out = _decode(r[0], r[1]) if r else {}
    _tag_read_error(seller_id)
    return out


def save(seller_id: str, market: str, merged: dict) -> dict:
    """(user_id, market) upsert — 커밋 후에만 성공(영속). merged=최종 저장값(정제·병합 완료)."""
    enc_blob, is_enc = _encode(merged)
    with pg.tx() as cur:
        cur.execute(
            """INSERT INTO market_links (user_id, market, enc_blob, is_encrypted)
               VALUES (%s,%s,%s,%s)
               ON CONFLICT (user_id, market) WHERE deleted_at IS NULL
               DO UPDATE SET enc_blob=EXCLUDED.enc_blob, is_encrypted=EXCLUDED.is_encrypted""",
            (str(seller_id or ""), market, enc_blob, is_enc))
    return dict(merged)


def change_if_current(seller_id: str, market: str, expected: dict, values: dict | None, *, on_update=None) -> bool:
    """Compare the decrypted snapshot under the row lock. None means disconnect."""
    key = (str(seller_id or ""), market)
    with pg.tx() as cur:
        if not expected:
            if values is None:
                return False
            cur.execute("""INSERT INTO market_links (user_id, market, enc_blob, is_encrypted)
                           VALUES (%s,%s,%s,%s)
                           ON CONFLICT (user_id, market) WHERE deleted_at IS NULL DO NOTHING RETURNING id""",
                        (*key, *_encode(values)))
            return cur.fetchone() is not None
        cur.execute("""SELECT enc_blob, is_encrypted FROM market_links
                       WHERE user_id=%s AND market=%s AND deleted_at IS NULL FOR UPDATE""", key)
        row = cur.fetchone()
        if not row or _decode(*row) != expected:
            return False
        if values is None:
            cur.execute("UPDATE market_links SET deleted_at=now() WHERE user_id=%s AND market=%s AND deleted_at IS NULL", key)
        else:
            cur.execute("""UPDATE market_links SET enc_blob=%s, is_encrypted=%s
                           WHERE user_id=%s AND market=%s AND deleted_at IS NULL""", (*_encode(values), *key))
        if on_update is not None:
            on_update(cur)
        return True


def delete(seller_id: str, market: str) -> bool:
    with pg.tx() as cur:
        cur.execute("UPDATE market_links SET deleted_at=now() WHERE user_id=%s AND market=%s AND deleted_at IS NULL RETURNING id",
                    (str(seller_id or ""), market))
        return cur.fetchone() is not None
