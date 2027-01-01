"""src/db/collect_history_pg.py — 수집이력 Postgres 백엔드(이관 1단계).

collect_history_store의 공개 API를 그대로 미러(행 dict 모양·시그니처 동일)해, PG가 설정되면
collect_history_store가 이리로 위임한다. Sheets 회귀 없음(미설정이면 이 모듈 미사용).

핵심 이득(Sheets 대비):
- 삭제=소프트삭제(deleted_at) 단일 UPDATE — 행밀림/부활 원천 소멸(P1).
- 트랜잭션 커밋 후에만 성공 — 쿼터 429·비영속 폴백 소멸(P2).
- product_key 유니크 인덱스 — 같은 상품 재수집 중복 0(1-3).
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timezone, timedelta
from urllib.parse import urlparse

from . import pg

logger = logging.getLogger(__name__)

# 행 dict가 노출하는 키(Sheets 스토어와 동일 — 템플릿/호출자 호환).
_SELECT = ("id, created_at, source, domain, url, title, image_url, price, currency, "
           "status, preview_url, extra_json, user_id, last_action_at, attn_n")

# 속도(v46 STEP1): 목록 쿼리는 대형 컬럼(extra_json의 이미지 40장·상세설명·리뷰·스펙)을 통째로
#   끌지 않고, 목록 렌더에 필요한 작은 필드만 SQL에서 축약(jsonb_build_object) → 전송량·직렬화 급감.
#   대표 썸네일은 image_url 컬럼(이미 존재) + images 폴백은 첫 1장만.
_LEAN_EXTRA = (
    "jsonb_build_object("
    "'title_ko', extra_json->'title_ko',"
    "'title_en', extra_json->'title_en',"
    "'title', extra_json->'title',"
    "'uploaded', extra_json->'uploaded',"
    "'price_status', extra_json->'price_status',"
    "'warnings', extra_json->'warnings',"
    "'collect_status', extra_json->'collect_status',"
    # v87-W4: 목록에서도 리뷰·평점 표시(작은 스칼라만 — 대형 reviews 배열은 통째로 안 끈다).
    "'rating', extra_json->'rating',"
    "'review_count', extra_json->'review_count',"
    "'recollected_at', extra_json->'recollected_at',"
    # v87-W6: 목록 번역 상태 3분(번역함/원문/실패) 표시용 스칼라.
    "'translated', extra_json->'translated',"
    "'translate_error', extra_json->'translate_error',"
    "'translate_requested', extra_json->'translate_requested',"
    # C-F14: 보강 축(등록 가능/보강 진행)을 목록이 **알 수 있게** 실어 보낸다.
    #   없으면 목록이 완전 수집 잣대로 부분 초안을 재고 「실패」라 적는다(실측).
    "'gate_ready', extra_json->'gate_ready',"
    "'enrich_state', extra_json->'enrich_state',"
    "'enrich_blocked_reason', extra_json->'enrich_blocked_reason',"
    "'enrich_attempts', extra_json->'enrich_attempts',"
    "'mode', extra_json->'mode',"
    # F49-T 5부: 목록 타일 보강 여부(enrich_axes) · 이미지 완료 기준(「이미지 부족」 배지) — 작은 값만.
    "'enriched', extra_json->'enriched',"
    "'image_check', extra_json->'image_check',"
    # Y10: 「등록 안 함」 — 목록 칩 「등록 보류: 사유」(작은 dict)
    "'risk_skip', extra_json->'risk_skip',"
    # Y12-A: 목록 「마지막 동작」·뱃지 「실패」·「손댈 것」 — 작은 값만
    "'coupang_detail_sync', extra_json->'coupang_detail_sync',"
    "'attn', extra_json->'attn',"
    "'left_markets', extra_json->'left_markets',"   # 오너 11-25 15:56 ③: 반쪽 등록 칩 「쿠팡 남음」
    "'images', CASE WHEN jsonb_typeof(extra_json->'images')='array' AND jsonb_array_length(extra_json->'images')>0 "
    "THEN jsonb_build_array(extra_json->'images'->0) ELSE '[]'::jsonb END,"
    # 오너 11-23(목록 썸네일 빈 상자): 우리 저장본(Cloudinary) 첫 장 — 원본 CDN(알리 등)이 막혀도 목록 사진은 우리 것으로.
    "'images_stored', CASE WHEN jsonb_typeof(extra_json->'images_stored')='array' AND jsonb_array_length(extra_json->'images_stored')>0 "
    "THEN jsonb_build_array(extra_json->'images_stored'->0) ELSE '[]'::jsonb END,"
    # lean은 이미지를 **첫 장만** 싣는다 → 개수를 세면 늘 1이다. 실제 장수는 SQL이 세서 보낸다.
    "'images_count', CASE WHEN jsonb_typeof(extra_json->'images')='array' "
    "THEN jsonb_array_length(extra_json->'images') ELSE 0 END"
    ") AS extra_json"
)
_SELECT_LEAN = ("id, created_at, source, domain, url, title, image_url, price, currency, "
                "status, preview_url, " + _LEAN_EXTRA + ", user_id, last_action_at, attn_n")


def _keys_select(keys) -> tuple:
    """`(SELECT 칸, 인자)` — extra_json에서 `keys`만 뽑은 작은 객체. `images_count`는 이미지 장수(배열은 안 보낸다)."""
    parts, args = [], []
    for k in dict.fromkeys(str(k) for k in keys if str(k)):
        if k == "images_count":
            parts.append("'images_count', CASE WHEN jsonb_typeof(extra_json->'images')='array' "
                         "THEN jsonb_array_length(extra_json->'images') ELSE 0 END")
        else:
            parts.append("%s::text, extra_json->%s")
            args += [k, k]
    cols = ("id, created_at, source, domain, url, title, image_url, price, currency, status, preview_url, "
            f"jsonb_build_object({', '.join(parts)}) AS extra_json, user_id, last_action_at, attn_n")
    return cols, args


def _shape(t) -> dict:
    """DB 행 튜플 → Sheets 스토어와 동일 모양의 dict."""
    (rid, created_at, source, domain, url, title, image_url, price, currency,
     status, preview_url, extra_json, user_id) = t[:13]
    last_action_at, attn_n = (t[13], t[14]) if len(t) > 14 else (None, 0)
    return {
        "last_action_at": last_action_at.astimezone(timezone.utc).isoformat() if last_action_at else "",
        "attn_n": int(attn_n or 0),
        "id": str(rid),
        "collected_at": created_at.astimezone(timezone.utc).isoformat() if created_at else "",
        "source": source or "",
        "domain": domain or "",
        "url": url or "",
        "title": title or "",
        "image_url": image_url or "",
        "price": price or "",
        "currency": currency or "",
        "status": status or "",
        "preview_url": preview_url or "",
        "extra_json": json.dumps(extra_json or {}, ensure_ascii=False) if not isinstance(extra_json, str) else extra_json,
        "seller_id": user_id or "",
    }


def _scope(seller_id, seller_ids):
    """(sql, params) — user_id 스코프 필터. None이면 전체 — Y12-D: 단 시험 계정(QA-TEST·dev)은 전체 집계에서 뺀다."""
    if seller_ids is not None:
        return "user_id = ANY(%s)", [list(seller_ids)]
    if seller_id is not None:
        return "user_id = %s", [str(seller_id)]
    from src.utils.test_accounts import NOT_TEST_SQL
    return NOT_TEST_SQL, []


def _flag_sql(attn_only=False, refetch_only=False, discarded=None):
    """Y12-B·D 목록 조건 `(sql, args)` — 「손댈 것만」은 저장 때 센 수 + 저장 뒤에 낡은 재수집 대기(7일 · 읽을 때 잰다),
    「재수집 대기」는 아직 낡지 않은 것만, `discarded` None = 거르지 않음 · False = 버린 것 숨김 · True = 버린 것만."""
    from src.seller_console.attention import refetch_cutoff
    sql, args = "", []
    stale = ("(extra_json->'attn' ? 'refetch' AND COALESCE(extra_json->'attn'->>'refetch_since', '') <> '' "
             "AND extra_json->'attn'->>'refetch_since' < %s)")
    if attn_only:
        sql += f" AND (attn_n > 0 OR {stale})"
        args.append(refetch_cutoff())
    if refetch_only:
        sql += f" AND extra_json->'attn' ? 'refetch' AND NOT {stale}"
        args.append(refetch_cutoff())
    if discarded is False:
        sql += " AND NOT (extra_json ? 'discarded')"
    elif discarded is True:
        sql += " AND extra_json ? 'discarded'"
    return sql, args


def _product_key(url: str):
    try:
        from src.collectors.product_key import normalize_product_key
        return normalize_product_key(url) or None
    except Exception:
        return None


def append(*, source: str, url: str, title: str, image: str = "", price: str = "",
           currency: str = "", status: str = "ok", preview_url: str = "",
           extra: dict = None, seller_id: str = "", return_durable: bool = False, raw_url: str = "",
           last_action_at=None, attn_n: int = 0):
    """수집 1건 추가(트랜잭션 커밋 후에만 성공=durable). product_key 유니크로 중복 방지.
    Y12-A: `last_action_at`·`attn_n`(목록 정렬·「손댈 것만」 열)도 함께 넣는다."""
    pkey = _product_key(url)
    domain = urlparse(url).netloc
    extra_json = json.dumps(extra or {}, ensure_ascii=False)
    item_id = None
    with _wtx() as cur:
        if pkey:
            cur.execute(
                """INSERT INTO collect_history
                   (user_id, product_key, source, domain, url, title, image_url, price, currency, status, preview_url, extra_json, raw_url,
                    last_action_at, attn_n)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s)
                   ON CONFLICT (user_id, product_key)
                     WHERE product_key IS NOT NULL AND product_key <> '' AND deleted_at IS NULL
                   DO NOTHING
                   RETURNING id""",
                (seller_id, pkey, source, domain, url, title, image, str(price or ""),
                 currency, status, preview_url, extra_json, raw_url or "", last_action_at or None, int(attn_n or 0)))
            row = cur.fetchone()
            if row:
                item_id = str(row[0])
            else:
                cur.execute("SELECT id FROM collect_history WHERE user_id=%s AND product_key=%s AND deleted_at IS NULL ORDER BY created_at DESC LIMIT 1",
                            (seller_id, pkey))
                r2 = cur.fetchone()
                item_id = str(r2[0]) if r2 else None
        else:
            cur.execute(
                """INSERT INTO collect_history
                   (user_id, product_key, source, domain, url, title, image_url, price, currency, status, preview_url, extra_json, raw_url,
                    last_action_at, attn_n)
                   VALUES (%s,NULL,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s)
                   RETURNING id""",
                (seller_id, source, domain, url, title, image, str(price or ""),
                 currency, status, preview_url, extra_json, raw_url or "", last_action_at or None, int(attn_n or 0)))
            item_id = str(cur.fetchone()[0])
        if item_id and not preview_url:
            cur.execute("UPDATE collect_history SET preview_url=%s WHERE id=%s AND preview_url=''",
                        (f"/seller/collect/preview/{item_id}", item_id))
    durable = item_id is not None   # 커밋됐으면 항상 영속(Sheets 폴백 없음)
    return (item_id, durable) if return_durable else item_id


_ACTION_AT = "COALESCE(last_action_at, created_at)"


# 오너 긴급 2026-11-12(Supabase 전송량 402): 목록 읽기 60초 프로세스 캐시 — 같은 프로세스의 쓰기(append·update·삭제·
#   손댈 것·대표 보호)마다 세대를 올려 바로 무효. 다른 인스턴스의 쓰기는 최대 TTL초 늦게 보인다. `CH_LIST_CACHE_SEC=0`이면 끔.
_LIST_CACHE: dict = {}
_LIST_GEN = [0]
_LIST_CACHE_MAX = 64


def _bump() -> None:
    _LIST_GEN[0] += 1
    _LIST_CACHE.clear()


import contextlib  # noqa: E402


@contextlib.contextmanager
def _wtx():
    """쓰기 트랜잭션 — 커밋 앞뒤로 목록 캐시 세대를 올린다(커밋 전에 읽어 담은 옛 목록이 남지 않게)."""
    _bump()
    try:
        with pg.tx() as cur:
            yield cur
    finally:
        _bump()


def _list_cache_sec() -> float:
    try:
        return max(0.0, float(os.getenv("CH_LIST_CACHE_SEC", "60") or 0))
    except ValueError:
        return 60.0


def list_items(**kw) -> list:
    """목록 — 같은 조건이면 `CH_LIST_CACHE_SEC`(60)초 안엔 DB를 다시 읽지 않는다(행은 매번 새 dict로 돌려준다)."""
    ttl = _list_cache_sec()
    # 편집·일괄 변경 직후에는 다른 작업 프로세스가 썼을 수 있어 지정 행을 직접 읽는다.
    if ttl <= 0 or kw.get("item_ids") is not None:
        return _list_items_db(**kw)
    key = repr(sorted((k, (sorted(v) if isinstance(v, (set, frozenset)) else v)) for k, v in kw.items()))
    now = time.monotonic()
    hit = _LIST_CACHE.get(key)
    if hit and hit[0] == _LIST_GEN[0] and now - hit[1] < ttl:
        return [dict(r) for r in hit[2]]
    gen = _LIST_GEN[0]
    rows = _list_items_db(**kw)
    if gen == _LIST_GEN[0]:                                     # 읽는 동안 쓰기가 끼었으면 담지 않는다
        if len(_LIST_CACHE) >= _LIST_CACHE_MAX:
            _LIST_CACHE.clear()
        _LIST_CACHE[key] = (gen, now, [dict(r) for r in rows])
    return rows


def _list_items_db(*, domain: str = "", source: str = "", days: int = 30,
                   seller_id=None, seller_ids=None, limit=None, offset=0, lean=False, order="created", attn_only=False,
                   refetch_only=False, discarded=None, created_after=None, extra_eq=None, extra_keys=None,
                   exclude_archived=False, item_ids=None) -> list:
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    sc, params = _scope(seller_id, seller_ids)
    _cols = _SELECT_LEAN if lean else _SELECT      # 속도: 목록은 대형 컬럼 제외한 축약 projection
    if extra_keys:                                 # 오너 긴급 11-14: 부른 쪽이 쓰는 칸만(나머지 extra_json은 안 끈다)
        _cols, _kargs = _keys_select(extra_keys)
    else:
        _kargs = []
    _at = _ACTION_AT if order == "action" else "created_at"     # Y12-A: 마지막 동작 최신순(기간도 그 기준)
    # Y12-A: 페이지 조회면 같은 쿼리로 전체 건수(`count(*) OVER()`)도 받는다 — 건수 쿼리를 따로 늘리지 않는다(페이지 쿼리 ≤3)
    _tot = ", count(*) OVER()" if limit is not None else ""
    sql = (f"SELECT {_cols}{_tot} FROM collect_history WHERE deleted_at IS NULL "
           f"AND {_at} >= %s AND {sc}")
    args = _kargs + [cutoff] + params
    _fs, _fa = _flag_sql(attn_only, refetch_only, discarded)   # Y12-B·D: 손댈 것만 · 재수집 대기 · 버린 상품
    sql += _fs
    args += _fa
    if domain:
        sql += " AND domain = %s"; args.append(domain)
    if source:
        sql += " AND source = %s"; args.append(source)
    if exclude_archived:
        sql += " AND status IS DISTINCT FROM 'archived'"
    if item_ids is not None:
        sql += " AND id::text = ANY(%s)"
        args.append(sorted(item_ids))
    if created_after:                                          # 오너 긴급 11-12: 폴링은 커서 뒤 새 행만
        sql += " AND created_at > %s"; args.append(created_after)
    for _k, _v in (extra_eq or {}).items():                    # 오너 긴급 11-12: 그 상태인 행만(전부 끌어와 파이썬에서 거르지 않는다)
        sql += " AND extra_json->>%s = %s"; args += [str(_k), str(_v)]
    sql += f" ORDER BY {_at} DESC"
    # 속도: 기본 뷰(최신순·필터없음)는 SQL LIMIT/OFFSET로 그 페이지만 가져온다(전체 스캔 회피).
    if limit is not None:
        sql += " LIMIT %s OFFSET %s"; args.append(int(limit)); args.append(int(offset))
    with pg.query() as cur:
        cur.execute(sql, args)
        rows = cur.fetchall()
    _note_caller("keys" if extra_keys else ("lean" if lean else "full"), len(rows))
    if not _tot:
        return [_shape(t) for t in rows]
    out = []
    for t in rows:
        d = _shape(t[:-1])
        d["_total"] = int(t[-1] or 0)
        out.append(d)
    return out


# ── 감독 11-15(#1018 24h 역행): pg_stat_statements는 쿼리 모양(파스 트리)으로 묶어 **누가** 불렀는지 모른다
#   (SQL 주석은 묶음을 못 가른다). 목록을 실제로 DB에서 읽을 때(캐시 미스)만 호출 함수별 호출·행 수를 세어
#   10분마다 워커당 app_state 한 줄로 낸다 — `perf:chlist:<KST 날짜>:<워커>` = {"모듈.함수:full|lean|keys": [호출, 행]}.
#   값은 코드 식별자와 숫자뿐(사용자 데이터 0). 쓰기 실패는 삼킨다(목록 읽기를 막지 않는다).
_CALLER_SKIP = ("collect_history_pg", "collect_history_store")
_CALLER_COUNTS: dict = {}
_CALLER_STATE = {"flushed": time.monotonic(), "key": ""}


def _caller_name() -> str:
    import sys
    f = sys._getframe(2)
    for _ in range(12):
        if f is None:
            break
        mod = str(f.f_globals.get("__name__") or "")
        if not mod.rsplit(".", 1)[-1] in _CALLER_SKIP:
            name = f"{mod.rsplit('.', 1)[-1]}.{f.f_code.co_name}"
            return "".join(c for c in name if c.isalnum() or c in "._")[:80]
        f = f.f_back
    return "unknown"


def _caller_flush_sec() -> float:
    try:
        return max(0.0, float(os.getenv("CH_CALLER_FLUSH_SEC", "600") or 0))
    except ValueError:
        return 600.0


def _note_caller(mode: str, n_rows: int) -> None:
    try:
        k = f"{_caller_name()}:{mode}"
        c = _CALLER_COUNTS.setdefault(k, [0, 0])
        c[0] += 1
        c[1] += int(n_rows)
        if time.monotonic() - _CALLER_STATE["flushed"] >= _caller_flush_sec():
            _flush_callers()
    except Exception:                                           # 계측이 목록을 깨면 안 된다
        logger.debug("[ch-callers] 계측 실패", exc_info=True)


def _flush_callers() -> None:
    import socket
    _CALLER_STATE["flushed"] = time.monotonic()
    day = (datetime.now(timezone.utc) + timedelta(hours=9)).strftime("%Y%m%d")
    worker = f"{socket.gethostname()[:24]}-{os.getpid()}"
    key = f"perf:chlist:{day}:{worker}"
    if _CALLER_STATE["key"] and _CALLER_STATE["key"] != key:      # 날짜가 바뀌면 새 줄에서 0부터(이번 주기 몫은 버림)
        _CALLER_COUNTS.clear()
        _CALLER_STATE["key"] = key
        return
    _CALLER_STATE["key"] = key
    try:
        with pg.tx() as cur:
            cur.execute("INSERT INTO app_state (key, value, updated_at) VALUES (%s, %s::jsonb, now()) "
                        "ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=now()",
                        (key, json.dumps(_CALLER_COUNTS)))
    except Exception as exc:
        logger.warning("[ch-callers] 기록 실패(%s) — 다음 주기에 다시", type(exc).__name__)


def latest_created(*, days: int = 30, seller_ids=None):
    """오너 긴급 11-12(Supabase 전송량): 스코프의 가장 최근 수집 시각 한 칸(datetime | None) — 폴링이 「새 것 있나」만 묻는다."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    sc, params = _scope(None, seller_ids)
    with pg.query() as cur:
        cur.execute(f"SELECT max(created_at) FROM collect_history WHERE deleted_at IS NULL AND created_at >= %s AND {sc}",
                    [cutoff] + params)
        r = cur.fetchone()
    return r[0] if r else None


def count_items(*, days: int = 30, seller_ids=None, order="action", attn_only=False, refetch_only=False,
                discarded=None) -> int:
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    sc, params = _scope(None, seller_ids)
    _at = _ACTION_AT if order == "action" else "created_at"
    sql = f"SELECT count(*) FROM collect_history WHERE deleted_at IS NULL AND {_at} >= %s AND {sc}"
    _fs, _fa = _flag_sql(attn_only, refetch_only, discarded)
    sql += _fs
    with pg.query() as cur:
        cur.execute(sql, [cutoff] + params + _fa)
        return int((cur.fetchone() or (0,))[0] or 0)


#: Y12-C — 사진 번역 기록 세 칸(다듬기 시각만 뽑는다 · 사진 기록 통째는 VRSUK 한 건이 500KB라 안 끈다)
_KO_ARR = " || ".join(f"(CASE WHEN jsonb_typeof(extra_json->'{k}')='array' THEN extra_json->'{k}' ELSE '[]'::jsonb END)"
                      for k in ("images_ko", "detail_images_ko", "sku_images_ko"))


def dashboard_rows(*, seller_ids=None) -> list:
    """Y12-C 대시보드 한 쿼리 — 상품마다 **작은 칸만**: 제목 · 수집 시각 · 마지막 동작 · 손댈 것 수 · 등록 기록 ·
    쿠팡 상세 보냄 기록 · 손댈 것 요약 · 등록 보류 · 다듬기 시각 목록(`_polish_ats`). 대시보드 묶음 전부가 이것 하나를 읽는다."""
    sc, params = _scope(None, seller_ids)
    sql = (f"SELECT id::text, title, created_at, last_action_at, attn_n, jsonb_build_object("
           "'title_ko', extra_json->'title_ko', "
           "'uploaded', extra_json->'uploaded', "
           "'coupang_detail_sync', extra_json->'coupang_detail_sync', "
           "'attn', extra_json->'attn', "
           "'left_markets', extra_json->'left_markets', "   # 오너 11-25 15:56 ③: 반쪽 등록 칩 「쿠팡 남음」
           "'risk_skip', extra_json->'risk_skip', "
           f"'_polish_ats', (SELECT COALESCE(jsonb_agg(e->'polish'->>'at'), '[]'::jsonb) FROM jsonb_array_elements({_KO_ARR}) e "
           "WHERE jsonb_typeof(e->'polish')='object' AND e->'polish' ? 'at' AND e->'polish' ? 'version')) "
           f"FROM collect_history WHERE deleted_at IS NULL AND NOT (extra_json ? 'discarded') AND {sc}")   # Y12-D: 버린 상품은 안 센다
    with pg.query() as cur:
        cur.execute(sql, params)
        rows = cur.fetchall()
    return [{"id": r[0], "title": r[1] or "", "collected_at": _iso(r[2]), "last_action_at": _iso(r[3]),
             "attn_n": int(r[4] or 0), "extra": r[5] if isinstance(r[5], dict) else {}} for r in rows]


def registered_rows(*, seller_ids=None) -> list:
    """마켓 등록·등록 실패 기록이 있는 상품만(내 상품 · 마켓 현황 · 등록 이력). 사진은 첫 장만, `review.live`(보낸 사진 목록)는 뺀다.
    10초 기억 — 쓰기가 있으면(`_LIST_GEN`) 바로 다시 읽는다."""
    key = "registered:" + repr(sorted(seller_ids) if seller_ids is not None else None)
    hit, now, gen = _LIST_CACHE.get(key), time.monotonic(), _LIST_GEN[0]
    if hit and hit[0] == gen and now - hit[1] < min(10, _list_cache_sec()):       # 상태 확인 직후 다른 일꾼이 옛 값을 오래 보이지 않게 짧게
        return hit[2]
    sc, params = _scope(None, seller_ids)

    def _arr(k):
        return f"(CASE WHEN jsonb_typeof(extra_json->'{k}')='array' THEN extra_json->'{k}' ELSE '[]'::jsonb END)"
    sql = ("SELECT id::text, title, image_url, jsonb_build_object("
           "'title_ko', extra_json->'title_ko', 'upload_fails', extra_json->'upload_fails', 'prepared', extra_json->'prepared', "
           "'hand_listed', extra_json->'hand_listed', "
           f"'images_stored', jsonb_build_array({_arr('images_stored')}->0), 'images', jsonb_build_array({_arr('images')}->0), "
           "'uploaded', (SELECT COALESCE(jsonb_agg(jsonb_build_object("
           "'market', u->'market', 'market_label', u->'market_label', 'product_id', u->'product_id', "
           "'channel_product_no', u->'channel_product_no', 'account', u->'account', 'at', u->'at', 'external_url', u->'external_url', "
           "'price', jsonb_build_object('sell_krw', u->'price'->'sell_krw'), 'sent', jsonb_build_object('sale_price', u->'sent'->'sale_price'), "
           "'review', CASE WHEN jsonb_typeof(u->'review')='object' THEN (u->'review') - 'live'::text ELSE '{}'::jsonb END)), '[]'::jsonb) "
           f"FROM jsonb_array_elements({_arr('uploaded')}) u WHERE jsonb_typeof(u)='object')) "
           f"FROM collect_history WHERE deleted_at IS NULL AND NOT (extra_json ? 'discarded') AND {sc} "
           f"AND (jsonb_array_length({_arr('uploaded')}) > 0 OR jsonb_array_length({_arr('upload_fails')}) > 0 "
           f"OR jsonb_array_length({_arr('prepared')}) > 0 OR jsonb_array_length({_arr('hand_listed')}) > 0)")
    with pg.query() as cur:
        cur.execute(sql, params)
        rows = cur.fetchall()
    out = [{"id": r[0], "title": r[1] or "", "image_url": r[2] or "", "extra": r[3] if isinstance(r[3], dict) else {}} for r in rows]
    if gen == _LIST_GEN[0]:
        _LIST_CACHE[key] = (gen, now, out)
    return out


def _iso(v) -> str:
    if not v:
        return ""
    return v.isoformat() if hasattr(v, "isoformat") else str(v)


def ids_for_attention_backfill(limit: int = 500) -> list:
    """Y12-A 일회성 — 목록 정렬·「손댈 것」 열이 아직 비었고 등록 기록·등록 보류가 있는 상품 id(전 셀러).
    Y12-B: + 수집 실패 후보(이미 채운 행도 — 요약에 실패 칸이 새로 생겼다): 보강 대기·막힘 · 보강 축 없이 가격·갤러리 둘 다 빈 행."""
    with pg.query() as cur:
        from src.utils.test_accounts import NOT_TEST_SQL
        cur.execute("SELECT id::text, user_id FROM collect_history WHERE deleted_at IS NULL AND " + NOT_TEST_SQL + " AND ("
                    "(last_action_at IS NULL AND (extra_json ? 'uploaded' OR extra_json ? 'risk_skip')) "
                    "OR extra_json->>'enrich_state' IN ('pending', 'blocked') "
                    "OR (NOT (extra_json ? 'enrich_state') AND COALESCE(extra_json->>'price', '') IN ('', '0', '0.0', '0.00') "
                    "    AND COALESCE(jsonb_array_length(CASE WHEN jsonb_typeof(extra_json->'images') = 'array' "
                    "        THEN extra_json->'images' END), 0) = 0)"
                    ") ORDER BY created_at DESC LIMIT %s", [int(limit)])
        return [(r[0], r[1]) for r in cur.fetchall()]


def set_attention(item_id: str, last_action_at, attn_n: int, attn: dict) -> bool:
    """Y12-A 일회성 — 열 두 개와 `extra.attn`만 바꾼다(그 밖의 extra 칸·수집 원본은 손대지 않는다).
    `attn`이 비면(None) 키를 지운다 — 빈 요약을 남기지 않는다."""
    with _wtx() as cur:
        if attn:
            cur.execute("UPDATE collect_history SET last_action_at=%s, attn_n=%s, "
                        "extra_json = jsonb_set(extra_json, '{attn}', %s::jsonb, true) WHERE id::text=%s RETURNING id",
                        [last_action_at or None, int(attn_n or 0), json.dumps(attn, ensure_ascii=False), str(item_id)])
        else:
            cur.execute("UPDATE collect_history SET last_action_at=%s, attn_n=%s, extra_json = extra_json - 'attn' "
                        "WHERE id::text=%s RETURNING id", [last_action_at or None, int(attn_n or 0), str(item_id)])
        return cur.fetchone() is not None


def get(item_id: str, seller_id=None, seller_ids=None):
    sc, params = _scope(seller_id, seller_ids)
    with pg.query() as cur:
        cur.execute(f"SELECT {_SELECT} FROM collect_history WHERE id::text=%s AND deleted_at IS NULL AND {sc}",
                    [str(item_id)] + params)
        r = cur.fetchone()
        return _shape(r) if r else None


def find_by_product_key(url: str, *, seller_id=None, seller_ids=None):
    pkey = _product_key(url)
    if not pkey:
        return None
    sc, params = _scope(seller_id, seller_ids)
    with pg.query() as cur:
        cur.execute(f"SELECT {_SELECT} FROM collect_history WHERE product_key=%s AND deleted_at IS NULL AND {sc} ORDER BY created_at DESC LIMIT 1",
                    [pkey] + params)
        r = cur.fetchone()
        return _shape(r) if r else None


def delete_ids(item_ids, *, seller_id=None, seller_ids=None) -> list:
    """소프트삭제(deleted_at) — 단일 UPDATE(원자적, 행밀림 0). 실제 삭제된 id 목록 반환."""
    ids = [str(i) for i in (item_ids or []) if str(i).strip()]
    if not ids:
        return []
    sc, params = _scope(seller_id, seller_ids)
    with _wtx() as cur:
        cur.execute(f"UPDATE collect_history SET deleted_at=now() WHERE id::text = ANY(%s) AND deleted_at IS NULL AND {sc} RETURNING id::text",
                    [ids] + params)
        return [r[0] for r in cur.fetchall()]


def delete(item_ids, *, seller_id=None, seller_ids=None) -> int:
    return len(delete_ids(item_ids, seller_id=seller_id, seller_ids=seller_ids))


def existing_ids(item_ids, *, seller_id=None, seller_ids=None) -> set:
    ids = [str(i) for i in (item_ids or []) if str(i).strip()]
    if not ids:
        return set()
    sc, params = _scope(seller_id, seller_ids)
    with pg.query() as cur:
        cur.execute(f"SELECT id::text FROM collect_history WHERE id::text = ANY(%s) AND deleted_at IS NULL AND {sc}",
                    [ids] + params)
        return {r[0] for r in cur.fetchall()}


def update(item_id: str, *, seller_id=None, seller_ids=None, **fields) -> bool:
    allowed = {"title", "image_url", "price", "currency", "status", "extra_json"}
    updates = {k: ("" if v is None else str(v)) for k, v in fields.items() if k in allowed}
    if not updates:
        return False
    sc, params = _scope(seller_id, seller_ids)
    sets, args = [], []
    # Y12-A: 목록 「마지막 동작 최신순」·「손댈 것만」 열(값 그대로 — None이면 created_at으로 본다)
    if "last_action_at" in fields:
        sets.append("last_action_at = %s"); args.append(fields["last_action_at"] or None)
    if "attn_n" in fields:
        sets.append("attn_n = %s"); args.append(int(fields["attn_n"] or 0))
    for k, v in updates.items():
        if k == "extra_json":
            sets.append("extra_json = %s::jsonb"); args.append(v)
        else:
            sets.append(f"{k} = %s"); args.append(v)
    with _wtx() as cur:
        cur.execute(f"UPDATE collect_history SET {', '.join(sets)} WHERE id::text=%s AND deleted_at IS NULL AND {sc} RETURNING id",
                    args + [str(item_id)] + params)
        return cur.fetchone() is not None


def set_source_url(item_id: str, url: str, *, raw_url: str = "", seller_id=None, seller_ids=None) -> dict:
    """오너 11-28 감독 5: 소싱처 주소를 정본으로 고쳐 쓴다 — 원래 주소는 `raw_url` 열(비어 있을 때만)·`extra_json.raw_url`에 보존(되돌릴 수 있게).
    상품 키(중복 막는 키)·도메인도 같이 바꾼다. 같은 상품이 이미 다른 행에 있으면(키 겹침) 안 바꾸고 그 사실을 돌려준다."""
    import psycopg
    sc, params = _scope(seller_id, seller_ids)
    dom = (urlparse(url).hostname or "").lower()
    try:
        with _wtx() as cur:
            cur.execute(
                "UPDATE collect_history SET url=%s, domain=%s, product_key=%s, "
                "raw_url=CASE WHEN raw_url='' THEN %s ELSE raw_url END, "
                "extra_json=jsonb_set(COALESCE(extra_json,'{}'::jsonb), '{raw_url}', to_jsonb(COALESCE(NULLIF(extra_json->>'raw_url',''), %s::text)), true) "
                f"WHERE id::text=%s AND deleted_at IS NULL AND {sc} RETURNING id",
                [url, dom, _product_key(url), raw_url, raw_url, str(item_id)] + params)
            return {"ok": cur.fetchone() is not None}
    except psycopg.errors.UniqueViolation:
        return {"ok": False, "why": "같은 상품이 이미 다른 수집 행에 있어요(상품 키 겹침) — 안 바꿈"}


def summary(days: int = 30, seller_id=None, seller_ids=None, *, include_domains=False) -> dict:
    # 속도: 전체 행을 파이썬으로 가져와 세지 않고 SQL 집계(count/FILTER) 1회로 — 스캔 대신 인덱스 count.
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    sc, params = _scope(seller_id, seller_ids)
    # Keep the filter's 90-day window independent of the selected summary period.
    domain_sql = ""
    args = [today_start]
    if include_domains:
        domain_sql = (f", ARRAY(SELECT DISTINCT domain FROM collect_history "
                      f"WHERE deleted_at IS NULL AND created_at >= %s AND {sc} "
                      "AND domain <> '' ORDER BY domain) ")
        args.extend([datetime.now(timezone.utc) - timedelta(days=90), *params])
    sql = (
        "SELECT count(*) AS total, "
        "count(*) FILTER (WHERE created_at >= %s) AS today, "
        "count(DISTINCT domain) FILTER (WHERE domain <> '') AS domains, "
        "count(*) FILTER (WHERE source IN ('extension','chrome_extension')) AS ext, "
        "count(*) FILTER (WHERE source = 'bookmarklet') AS bm, "
        "count(*) FILTER (WHERE source = 'manual') AS manual, "
        "count(*) FILTER (WHERE source IN ('bulk','bulk_collect')) AS bulk, MAX(created_at) "
        f"{domain_sql}FROM collect_history WHERE deleted_at IS NULL AND created_at >= %s AND {sc}"
    )
    with pg.query() as cur:
        cur.execute(sql, [*args, cutoff, *params])
        r = cur.fetchone() or (0, 0, 0, 0, 0, 0, 0)
    result = {"total": r[0] or 0, "latest_created": r[7].astimezone(timezone.utc).isoformat() if len(r) > 7 and r[7] else "",
            "today": r[1] or 0, "domains": r[2] or 0,
            "by_source": {"extension": r[3] or 0, "bookmarklet": r[4] or 0,
                          "manual": r[5] or 0, "bulk": r[6] or 0}}
    if include_domains:
        result["domain_options"] = r[8]
    return result


def distinct_domains(days: int = 90, seller_id=None, seller_ids=None) -> list:
    # 속도: SQL DISTINCT로 도메인만 — 전체 행 파이썬 로드 제거.
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    sc, params = _scope(seller_id, seller_ids)
    sql = (f"SELECT DISTINCT domain FROM collect_history WHERE deleted_at IS NULL "
           f"AND created_at >= %s AND {sc} AND domain <> '' ORDER BY domain")
    with pg.query() as cur:
        cur.execute(sql, [cutoff] + params)
        return [r[0] for r in cur.fetchall()]


def count_created_since(since, seller_ids) -> int:
    """Y15 한도: `since` 뒤에 **새로 만든** 행 수 — 지운 행(소프트삭제)도 센다(지우고 다시 수집해 한도를 돌지 않게)."""
    sc, params = _scope(None, set(seller_ids or ()))
    with pg.query() as cur:
        cur.execute(f"SELECT count(*) FROM collect_history WHERE created_at >= %s AND {sc}", [since] + params)
        return int(cur.fetchone()[0])


def count_total(days: int = 3650, seller_id=None, seller_ids=None) -> int:
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    sc, params = _scope(seller_id, seller_ids)
    with pg.query() as cur:
        cur.execute(f"SELECT count(*) FROM collect_history WHERE deleted_at IS NULL AND created_at >= %s AND {sc}",
                    [cutoff] + params)
        return int(cur.fetchone()[0])


def compare_swap_extra(item_id, expected, replacement, *, seller_ids):
    """Atomic review save. Never overwrite a concurrent edit or enqueue a send."""
    if not seller_ids:
        return False
    sc, params = _scope(None, seller_ids)
    with _wtx() as cur:
        cur.execute(
            f"UPDATE collect_history SET extra_json=%s::jsonb WHERE id::text=%s "
            f"AND deleted_at IS NULL AND {sc} AND extra_json=%s::jsonb RETURNING id",
            [json.dumps(replacement, ensure_ascii=False), str(item_id)] + params +
            [json.dumps(expected, ensure_ascii=False)])
        return cur.fetchone() is not None


def find_by_text(needle: str, limit: int = 5) -> list:
    """관리자 진단 전용(읽기) — `extra_json`·`url` 원문에 `needle`이 든 행(마켓 상품번호로 수집 행 찾기). 스코프 없음 — 호출부가 관리자만."""
    n = str(needle or "").strip()
    if len(n) < 6:
        return []
    with pg.query() as cur:
        cur.execute(f"SELECT {_SELECT} FROM collect_history WHERE deleted_at IS NULL AND (extra_json::text LIKE %s OR url LIKE %s) "
                    "ORDER BY created_at DESC LIMIT %s", [f"%{n}%", f"%{n}%", int(limit)])
        return [_shape(r) for r in cur.fetchall()]
