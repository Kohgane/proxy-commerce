"""src/seller_console/collect_history_store.py — 수집 이력 저장소 (PG-only 전환).

1차 저장소 = **Supabase Postgres**(src.db.collect_history_pg). 런타임 Sheets 폴백은 제거됐다
(오너 PG-only 지시). PG 미설정 시에는 **인메모리**(개발/테스트 전용, 비영속)만 쓴다 —
프로덕션(APP_ENV=production)에서 PG가 없으면 부팅 자체가 실패한다(order_webhook 부팅 가드).
Sheets는 읽기전용 백업(일 1회 덤프, src.db.backup)으로만 강등됐다.

이전의 Sheets 우회코드(P1 batchUpdate 삭제·P2 429 백오프 재시도)는 PG 소프트삭제·트랜잭션
커밋으로 원천 소멸해 제거했다.
"""
from __future__ import annotations

import json
import logging
import re
import secrets
from datetime import datetime, timezone, timedelta
from typing import Optional
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

_WS_NAME = "collect_history"
_HEADERS = [
    "id", "collected_at", "source", "domain", "url", "title",
    "image_url", "price", "currency", "status", "preview_url", "extra_json",
    "seller_id",
]

# 인메모리 저장소 — PG 미설정(개발/테스트) 전용. 비영속(워커 로컬).
_in_memory: list[dict] = []


def _pg_backend():
    """Postgres 백엔드 활성 시 모듈 반환(스키마 1회 부트스트랩), 아니면 None(인메모리).

    DATABASE_URL(6543 풀러) 설정 + psycopg + 연결 성공일 때만. 미설정이면 인메모리(비영속).
    """
    try:
        from src.db import pg as _pgmod
        if _pgmod.pg_enabled():
            _pgmod.init_schema()
            from src.db import collect_history_pg as _chpg
            return _chpg
    except Exception as exc:
        logger.warning("PG 백엔드 확인 실패 — 인메모리 폴백: %s", exc)
    return None


def append(
    *,
    source: str,
    url: str,
    title: str,
    image: str = "",
    price: str = "",
    currency: str = "",
    status: str = "ok",
    preview_url: str = "",
    extra: dict = None,
    seller_id: str = "",
    return_durable: bool = False,
    meter: bool = True,
):
    """수집 이력 1건 추가. PG면 트랜잭션 커밋 후 durable, 아니면 인메모리(개발/테스트).

    ## F39 — SKU는 **수집 시점에** 확정한다

    실측(오너 2026-09-20): 수행방패 쿠팡 업로드가 「SKU 추출 실패 … `''`」로 중단됐다.
    그 행의 주소엔 상품번호가 없었고, **아무도 그걸 그때까지 말해 주지 않았다** —
    목록에도 드로어에도 정상으로 보였고, **업로더가 처음 알려 줬다.** 너무 늦다
    (카나리 8차와 같은 모양: 등록 직전에야 드러나는 결함).

    > ★★ **등록에 필요한 값은 등록할 때가 아니라 수집할 때 확정한다.**
    > 그래야 사람이 **목록에서** 안다.

    여기가 모든 수집 경로가 지나는 **단 하나의 관문**이다(확장·공유·텔레그램·URL·벌크).
    그래서 여기서 찍는다 — 경로마다 찍으면 언젠가 한 경로가 빠진다.
    """
    # Y15(오너 2026-10-22): 요금제 월 수집 한도 — 모든 수집이 지나는 이 관문에서 잰다(경로마다 두면 한 경로가 샌다).
    #   넘으면 `usage_meter.UsageLimitReached`(정직 안내 문구 + /seller/billing). 공유 사용자·서버 자신은 재지 않는다.
    #   `meter=False`는 수집이 아닌 새 행(내가 만든 복제본)만.
    if meter:
        from . import usage_meter as _um
        _um.ensure("collect", seller_id)
    extra = dict(extra or {})
    # Y11-D: 광고 클릭 링크(click.simba)는 상품 정규 주소로 — 원래 링크는 `raw_url` 컬럼에(「원본 보기」가 과금 클릭을 열지 않게)
    raw_url = ""
    try:
        from src.collectors.product_key import canonical_source_url
        _canon = canonical_source_url(url or "")
        if _canon and _canon != (url or ""):
            raw_url, url = str(url), _canon
            extra.setdefault("raw_url", raw_url)          # 화면(「주소 후보」)은 extra에서 읽는다 — 컬럼은 원본 보존용
    except Exception as exc:                  # 정규화 실패가 수집을 막지 않는다
        logger.warning("[수집] 주소 정규화 실패(원래 주소로): %s", exc)
    if not str(extra.get("vendor_sku") or "").strip():
        try:
            from src.collectors.product_key import sku_expectation, vendor_sku
            _sku = vendor_sku(url or "")
            extra["vendor_sku"] = _sku
            # 못 뽑았으면 **무엇을 찾으려 했는지**를 같이 적는다 — 화면이 그대로 말한다.
            extra["vendor_sku_expected"] = "" if _sku else sku_expectation(url or "")
        except Exception as exc:              # 식별자 계산 실패가 수집을 막지 않는다
            logger.warning("[수집] SKU 확정 실패(수집은 계속): %s", exc)
            extra.setdefault("vendor_sku", "")
    # Y11-E: 수집 원본 자리에 만든 그림(번역본·편집본)이 오면 예외 · 처음 수집한 원본 목록을 얼려 둔다(`images_original`)
    for _k in ("images", "detail_images"):
        _bad = [u for u in (extra.get(_k) or []) if isinstance(u, str) and is_derived_image(u)]
        if _bad:
            raise OriginalImageOverwrite(f"수집 원본({_k})에 만든 그림 주소를 넣으려 했어요: {_bad[0][:120]}")
    if extra.get("images") and not isinstance(extra.get("images_original"), list):
        extra["images_original"] = [u for u in extra["images"] if isinstance(u, str) and u]
    # Y12-A: 수집 때도 「손댈 것」 요약·열을 찍는다(아직 안 올린 상품의 「확인 필요」 원문 줄은 수집 순간부터 보인다)
    _cols: dict = {}
    try:
        from .attention import stamp as _stamp
        _cols = _stamp(extra, title=str(title or ""))
    except Exception as exc:                                     # noqa: BLE001 — 요약 실패가 수집을 막지 않는다
        logger.warning("[손댈 것] 수집 때 요약 실패(수집은 계속): %s", exc)
    _b = _pg_backend()
    if _b:
        return _b.append(source=source, url=url, title=title, image=image, price=price,
                         currency=currency, status=status, preview_url=preview_url,
                         extra=extra, seller_id=seller_id, return_durable=return_durable, raw_url=raw_url,
                         last_action_at=_cols.get("last_action_at"), attn_n=int(_cols.get("attn_n") or 0))

    item_id = secrets.token_hex(6)
    domain = urlparse(url).netloc
    now = datetime.now(timezone.utc).isoformat()
    row_data = {
        "id": item_id,
        "collected_at": now,
        "source": source,
        "domain": domain,
        "url": url,
        "title": title,
        "image_url": image or "",
        "price": str(price or ""),
        "currency": currency or "",
        "status": status,
        "preview_url": preview_url or f"/seller/collect/preview/{item_id}",
        "extra_json": json.dumps(extra or {}, ensure_ascii=False),
        "seller_id": seller_id or "",
        "raw_url": raw_url,
        "last_action_at": _cols.get("last_action_at") or "",
        "attn_n": int(_cols.get("attn_n") or 0),
    }
    _in_memory.append(row_data)
    if return_durable:
        return item_id, True
    return item_id


def _attn_of(row: dict) -> dict:
    import json as _json
    try:
        a = (_json.loads(row.get("extra_json") or "{}") or {}).get("attn")
    except Exception:
        return {}
    return a if isinstance(a, dict) else {}


def list_items(
    *, domain: str = "", source: str = "", days: int = 30, seller_id: Optional[str] = None,
    seller_ids: Optional[set] = None, limit: Optional[int] = None, offset: int = 0, lean: bool = False,
    order: str = "created", attn_only: bool = False, refetch_only: bool = False, discarded: Optional[bool] = None,
    created_after=None, extra_eq: Optional[dict] = None, extra_keys: Optional[list] = None,
    exclude_archived: bool = False, item_ids: Optional[set] = None,
) -> list[dict]:
    """수집 이력 목록 반환 (최신순). limit 지정 시 그 페이지만. lean=True면 대형 컬럼 제외(속도).
    Y12-A: `order="action"` = 마지막 동작 최신순(기간도 마지막 동작 기준) · `attn_only` = 「손댈 것만」.
    Y12-B: `refetch_only` = 「재수집 대기」(자동 재수집이 예정된 수집 실패 — 요약 `attn.refetch`).
    Y12-D: 7일 넘게 안 움직인 재수집 대기는 「손댈 것」(읽을 때 잰다) · `discarded` None 거르지 않음/False 버린 것 숨김/True 버린 것만 ·
    셀러를 안 정한 전체 조회는 시험 계정(QA-TEST·dev)을 뺀다."""
    _b = _pg_backend()
    if _b:
        return _b.list_items(domain=domain, source=source, days=days, seller_id=seller_id,
                             seller_ids=seller_ids, limit=limit, offset=offset, lean=lean, order=order, attn_only=attn_only,
                             refetch_only=refetch_only, discarded=discarded, created_after=created_after,
                             extra_eq=extra_eq, extra_keys=extra_keys, exclude_archived=exclude_archived, item_ids=item_ids)

    from .attention import is_attn, refetch_stale
    from src.utils.test_accounts import is_test_account
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()

    def _key(row):
        return (str(row.get("last_action_at") or "") or row.get("collected_at", "")) if order == "action" else row.get("collected_at", "")
    result = []
    for row in _in_memory:
        if exclude_archived and row.get("status") == "archived":
            continue
        if item_ids is not None and str(row.get("id")) not in item_ids:
            continue
        if _key(row) < cutoff:
            continue
        _a = _attn_of(row)
        if attn_only and not is_attn(row.get("attn_n"), _a):
            continue
        if refetch_only and not (_a.get("refetch") and not refetch_stale(_a)):
            continue
        if discarded is not None and _is_discarded(row) != discarded:
            continue
        if domain and row.get("domain", "") != domain:
            continue
        if source and row.get("source", "") != source:
            continue
        if created_after and not str(row.get("collected_at", "") or "") > _iso_of(created_after):
            continue
        if extra_eq:
            try:
                _ex0 = json.loads(row.get("extra_json") or "{}") or {}
            except Exception:
                _ex0 = {}
            if any(str(_ex0.get(k) if _ex0.get(k) is not None else "") != str(v) for k, v in extra_eq.items()):
                continue
        _rsid = str(row.get("seller_id", "") or "")
        if seller_ids is not None:
            if _rsid not in seller_ids:
                continue
        elif seller_id is not None and _rsid != str(seller_id):
            continue
        elif seller_id is None and is_test_account(_rsid):      # Y12-D: 전체 조회는 시험 계정 제외
            continue
        result.append(dict(row))
    result.sort(key=_key, reverse=True)
    if limit is not None:
        total = len(result)
        result = result[int(offset):int(offset) + int(limit)]
        for row in result:
            row["_total"] = total
    if extra_keys:                                   # PG `extra_keys`와 같은 모양 — 그 칸만(이미지는 장수만)
        for _r in result:
            try:
                _ex = json.loads(_r.get("extra_json") or "{}") or {}
            except Exception:
                _ex = {}
            _out = {}
            for _k in extra_keys:
                if _k == "images_count":
                    _out[_k] = len(_ex.get("images") or []) if isinstance(_ex.get("images"), list) else 0
                else:
                    _out[_k] = _ex.get(_k)
            _r["extra_json"] = json.dumps(_out, ensure_ascii=False)
        return result
    if lean:
        # PG lean projection과 동일 모양: 목록 렌더에 필요한 작은 필드만 남긴다(대형 배열 제외).
        import json as _json
        for _r in result:
            try:
                _ex = _json.loads(_r.get("extra_json") or "{}")
            except Exception:
                _ex = {}
            _imgs = _ex.get("images") if isinstance(_ex.get("images"), list) else []
            _r["extra_json"] = _json.dumps({
                "title_ko": _ex.get("title_ko"), "title_en": _ex.get("title_en"), "title": _ex.get("title"),
                "uploaded": _ex.get("uploaded"), "price_status": _ex.get("price_status"),
                "warnings": _ex.get("warnings"), "images": _imgs[:1],
                # 오너 11-23: 우리 저장본 첫 장(PG lean과 같은 모양) — 목록 썸네일이 원본 CDN보다 먼저 쓴다
                "images_stored": (_ex.get("images_stored") or [])[:1] if isinstance(_ex.get("images_stored"), list) else [],
                # C-F14: 보강 축을 목록이 알 수 있게(PG lean projection과 **같은 모양** 유지).
                #   빠뜨리면 목록이 부분 초안을 완전 수집 잣대로 재고 「실패」라 적는다(실측).
                "gate_ready": _ex.get("gate_ready"), "enrich_state": _ex.get("enrich_state"),
                "enrich_blocked_reason": _ex.get("enrich_blocked_reason"),
                "enrich_attempts": _ex.get("enrich_attempts"), "mode": _ex.get("mode"),
                "images_count": len(_imgs),      # lean은 첫 장만 싣는다 → 개수는 따로
                "price": _ex.get("price"),       # 등록 가능 판정에 쓰인다
                # F49-T 5부: 목록 타일 보강 여부(enrich_axes가 읽는다) · 이미지 완료 기준(「이미지 부족」 배지).
                "enriched": _ex.get("enriched"), "image_check": _ex.get("image_check"),
                "risk_skip": _ex.get("risk_skip"),   # Y10 목록 칩 「등록 보류: 사유」
                "left_markets": _ex.get("left_markets"),   # 오너 11-25 15:56 ③: 반쪽 등록 칩 「쿠팡 남음」
                # Y12-A: 목록 「마지막 동작」·뱃지 「실패」·「손댈 것」(작은 값만)
                "coupang_detail_sync": _ex.get("coupang_detail_sync"), "attn": _ex.get("attn"),
            }, ensure_ascii=False)
    return result


def _iso_of(v) -> str:
    return v.astimezone(timezone.utc).isoformat() if isinstance(v, datetime) else str(v or "")


#: `collect_status.enrich_axes`가 읽는 extra 칸 — 목록을 이 칸만 끌 때(`list_items(extra_keys=…)`, 오너 긴급 11-14 전송량).
#:   `images_count`는 투영이 장수만 준다(갤러리 원본 배열 대신). 정본은 여기 하나(뷰·확장 API가 같이 쓴다).
#:   여기 두는 이유: `src.collectors` 패키지를 부팅 때 import하면 사이트 어댑터까지 딸려 온다(z3 부팅 계약).
ENRICH_AXES_KEYS = ["enrich_attempts", "enrich_blocked_reason", "enrich_rerun", "enrich_state", "enriched",
                    "gate_ready", "images_count", "mode", "price"]


def latest_created(*, days: int = 30, seller_ids: Optional[set] = None) -> str:
    """오너 긴급 11-12: 스코프의 가장 최근 수집 시각(ISO, 없으면 '') — 폴링이 행을 끌지 않고 「새 것 있나」만 묻는다."""
    _b = _pg_backend()
    if _b:
        return _iso_of(_b.latest_created(days=days, seller_ids=seller_ids))
    rows = list_items(days=days, seller_ids=seller_ids, limit=1)
    return str(rows[0].get("collected_at") or "") if rows else ""


def count_items(*, days: int = 30, seller_ids: Optional[set] = None, order: str = "action", attn_only: bool = False,
                refetch_only: bool = False, discarded: Optional[bool] = None) -> int:
    """Y12-A — 목록 기본 뷰(마지막 동작 기준 기간 · 손댈 것만)의 전체 건수(페이지 수 계산용). Y12-B: 재수집 대기 건수."""
    _b = _pg_backend()
    if _b:
        return _b.count_items(days=days, seller_ids=seller_ids, order=order, attn_only=attn_only, refetch_only=refetch_only,
                              discarded=discarded)
    return len(list_items(days=days, seller_ids=seller_ids, order=order, attn_only=attn_only, refetch_only=refetch_only,
                          discarded=discarded))


def _is_discarded(row: dict) -> bool:
    import json as _json
    try:
        return isinstance((_json.loads(row.get("extra_json") or "{}") or {}).get("discarded"), dict)
    except Exception:
        return False


def get(item_id: str, seller_id: Optional[str] = None, seller_ids: Optional[set] = None) -> Optional[dict]:
    """ID로 단건 조회(셀러 스코프 격리)."""
    _b = _pg_backend()
    if _b:
        return _b.get(item_id, seller_id=seller_id, seller_ids=seller_ids)

    def _match(row: dict) -> bool:
        if row.get("id") != item_id:
            return False
        _rsid = str(row.get("seller_id", "") or "")
        if seller_ids is not None:
            return _rsid in seller_ids
        if seller_id is not None and _rsid != str(seller_id):
            return False
        return True

    for row in _in_memory:
        if _match(row):
            return dict(row)
    return None


def find_by_product_key(url: str, *, seller_id: Optional[str] = None,
                        seller_ids: Optional[set] = None) -> Optional[dict]:
    """같은 상품(정규화 키 일치)이 이미 수집돼 있으면 그 항목 반환(중복 방지)."""
    _b = _pg_backend()
    if _b:
        return _b.find_by_product_key(url, seller_id=seller_id, seller_ids=seller_ids)
    try:
        from src.collectors.product_key import normalize_product_key
    except Exception:
        return None
    key = normalize_product_key(url)
    if not key:
        return None
    matches = []
    for row in _in_memory:
        _rsid = str(row.get("seller_id", "") or "")
        if seller_ids is not None:
            if _rsid not in seller_ids:
                continue
        elif seller_id is not None and _rsid != str(seller_id):
            continue
        if normalize_product_key(row.get("url", "")) == key:
            matches.append(row)
    if not matches:
        return None
    matches.sort(key=lambda r: r.get("collected_at", ""), reverse=True)
    return dict(matches[0])


class OriginalImageOverwrite(ValueError):
    """Y11-E: 수집 원본 사진 주소를 덮어쓰려 했다 — 번역본·편집본은 버전(`images_ko`)에만 산다."""


#: 우리가 만든 그림(번역본·편집본·D3 렌더·내부 번역본 주소) — 수집 원본 자리에 들어가면 안 된다.
#   (`copy-…_ORIGINAL`은 원본의 사본이라 여기 들지 않는다 · 사람이 올린 사진(`/manual/`)도 원본이다)
_DERIVED_RE = re.compile(r"/proxy-commerce/edit/|e_gen_remove|/sel-[^/]*_p\d+_(?!ORIGINAL)[A-Z][A-Z0-9_]*\.|"
                         r"/seller/collect/image-ko/")


def is_derived_image(url: str) -> bool:
    return bool(_DERIVED_RE.search(str(url or "")))


def guard_originals(item_id: str, extra_json, *, seller_id=None, seller_ids=None) -> str:
    """Y11-E(오너 2026-10-14) — 수집 원본은 **어떤 코드도 덮어쓰지 않는다**.

    ① 수집 원본 자리(`images`·`detail_images`)에 우리가 만든 그림(번역본·편집본) 주소가 들어가면 예외.
    ② `images_original`(처음 수집한 원본 목록 — 처음 갱신 때 지금 행에서 얼려 둔다)은 **늘어나기만** 한다:
       있던 장을 바꾸거나 빼려 하면 예외. 다시 수집으로 새로 생긴 원본은 뒤에 붙는다.
    반환: 저장할 `extra_json` 문자열(얼린 목록을 채운 것)."""
    import json as _json
    try:
        new = _json.loads(extra_json) if isinstance(extra_json, str) else dict(extra_json or {})
    except Exception:                                           # 깨진 JSON은 예전처럼 그대로(여기서 막을 일이 아니다)
        return extra_json if isinstance(extra_json, str) else _json.dumps(extra_json, ensure_ascii=False)
    if not isinstance(new, dict):
        return extra_json
    for key in ("images", "detail_images"):
        bad = [u for u in (new.get(key) or []) if isinstance(u, str) and is_derived_image(u)]
        if bad:
            raise OriginalImageOverwrite(f"수집 원본({key})에 만든 그림 주소를 넣으려 했어요: {bad[0][:120]}")
    old = {}
    try:
        row = get(item_id, seller_id=seller_id, seller_ids=seller_ids) if (seller_id is not None or seller_ids is not None) \
            else get(item_id)
        old = _json.loads((row or {}).get("extra_json") or "{}") or {}
    except Exception:                                           # noqa: BLE001 — 못 읽으면 ①만 지킨다
        old = {}
    frozen = old.get("images_original")
    if not isinstance(frozen, list):
        frozen = [u for u in (old.get("images") or []) if isinstance(u, str) and u and not is_derived_image(u)]
    want = new.get("images_original")
    if isinstance(want, list) and want[:len(frozen)] != frozen:
        raise OriginalImageOverwrite("수집 원본 목록(images_original)은 바꾸거나 뺄 수 없어요 — 뒤에 붙이기만 돼요")
    merged = list(frozen) + [u for u in (want if isinstance(want, list) else []) if u not in frozen]
    merged += [u for u in (new.get("images") or []) if isinstance(u, str) and u and u not in merged and not is_derived_image(u)]
    if not merged or merged == want:
        return extra_json if isinstance(extra_json, str) else _json.dumps(new, ensure_ascii=False)   # 바꿀 것 없음 — 그대로
    new["images_original"] = merged
    return _json.dumps(new, ensure_ascii=False)


def _stamp_attention(fields: dict) -> dict:
    """Y12-A — 저장할 extra에 「손댈 것」 요약(`attn`)을 새로 쓰고 열 값(`last_action_at`·`attn_n`)을 돌려준다.
    계산이 실패해도 저장은 그대로(열만 안 바뀜)."""
    try:
        from .attention import stamp
        ex = json.loads(fields["extra_json"] or "{}") or {}
        if not isinstance(ex, dict):
            return {}
        before = ex.get("attn")
        cols = stamp(ex, title=str(fields.get("title") or ""))
        if ex.get("attn") != before:                             # 요약이 바뀔 때만 다시 쓴다(그 밖엔 받은 글자 그대로)
            fields["extra_json"] = json.dumps(ex, ensure_ascii=False)
        return cols
    except Exception as exc:                                     # noqa: BLE001
        logger.warning("[손댈 것] 요약 계산 실패(저장은 그대로): %s", exc)
        return {}


def merge_extra(item_id: str, apply, *, seller_ids: Optional[set] = None) -> bool:
    """Y11X(오너 2026-10-17): extra_json을 **지금 DB 값에** 덧대 저장한다 — `apply(fresh_extra)`가 제 칸만 바꾼다.

    쿠팡 상세 갱신·네이버 본문 갱신이 같은 틱에 동시에 돌며 각자 처음 읽은 extra 전체를 써서, 나중에 쓴 쪽이 먼저 쓴 쪽의
    기록을 지웠다(10-17 05:10 VRSUK — 쿠팡 `coupang_detail_sync` 해시·보낸 사진 목록이 네이버 저장에 덮여 16:50 값으로 남음)."""
    row = get(item_id, seller_ids=seller_ids)
    if not row:
        return False
    try:
        fresh = json.loads(row.get("extra_json") or "{}") or {}
    except Exception:                                            # noqa: BLE001 — 못 읽으면 덮지 않는다
        return False
    apply(fresh)
    return update(item_id, seller_ids=seller_ids, extra_json=json.dumps(fresh, ensure_ascii=False))


def update(item_id: str, *, seller_id: Optional[str] = None,
           seller_ids: Optional[set] = None, **fields) -> bool:
    """수집 이력 단건 필드 갱신. 허용: title, image_url, price, currency, status, extra_json.

    Y11-E: `extra_json`을 바꾸면 **수집 원본 불변**을 먼저 검사한다(`guard_originals` — 어기면 `OriginalImageOverwrite`)."""
    if fields.get("extra_json") is not None:
        fields["extra_json"] = guard_originals(item_id, fields["extra_json"], seller_id=seller_id, seller_ids=seller_ids)
        fields.update(_stamp_attention(fields))
    _b = _pg_backend()
    if _b:
        return _b.update(item_id, seller_id=seller_id, seller_ids=seller_ids, **fields)

    allowed = {"title", "image_url", "price", "currency", "status", "extra_json"}
    updates = {k: ("" if v is None else str(v)) for k, v in fields.items() if k in allowed}
    if not updates:
        return False
    for k in ("last_action_at", "attn_n"):                       # Y12-A: 목록 정렬·필터 열(인메모리)
        if k in fields:
            updates[k] = fields[k]

    def _scope_ok(row_sid) -> bool:
        rsid = str(row_sid or "")
        if seller_ids is not None:
            return rsid in seller_ids
        if seller_id is not None:
            return rsid == str(seller_id)
        return True

    for row in _in_memory:
        if row.get("id") == item_id:
            if not _scope_ok(row.get("seller_id", "")):
                return False
            row.update(updates)
            return True
    return False


def set_source_url(item_id: str, url: str, *, raw_url: str = "", seller_id: Optional[str] = None,
                   seller_ids: Optional[set] = None) -> dict:
    """소싱처 주소를 정본으로 고쳐 쓴다(오너 11-28 감독 5 — 아마존 짧은 링크) · 원래 주소는 raw_url에 보존."""
    _b = _pg_backend()
    if _b:
        return _b.set_source_url(item_id, url, raw_url=raw_url, seller_id=seller_id, seller_ids=seller_ids)
    for row in _in_memory:
        if row.get("id") == item_id and (seller_ids is None or str(row.get("seller_id") or "") in seller_ids) \
                and (seller_id is None or str(row.get("seller_id") or "") == str(seller_id)):
            row["raw_url"] = row.get("raw_url") or raw_url
            try:
                ex = json.loads(row.get("extra_json") or "{}") or {}
            except Exception:
                ex = {}
            ex["raw_url"] = ex.get("raw_url") or raw_url
            row.update(url=url, domain=(urlparse(url).hostname or "").lower(), extra_json=json.dumps(ex, ensure_ascii=False))
            return {"ok": True}
    return {"ok": False}


def existing_ids(item_ids, *, seller_id: Optional[str] = None, seller_ids: Optional[set] = None) -> set:
    """write-then-verify: 주어진 id 중 아직 저장소에 남아있는 것(본인 스코프)을 재읽기로 반환."""
    _b = _pg_backend()
    if _b:
        return _b.existing_ids(item_ids, seller_id=seller_id, seller_ids=seller_ids)
    ids = {str(i) for i in (item_ids or []) if str(i).strip()}
    if not ids:
        return set()

    def _scope_ok(row_sid) -> bool:
        rsid = str(row_sid or "")
        if seller_ids is not None:
            return rsid in seller_ids
        if seller_id is not None:
            return rsid == str(seller_id)
        return True

    present = set()
    for row in _in_memory:
        rid = str(row.get("id"))
        if rid in ids and _scope_ok(row.get("seller_id", "")):
            present.add(rid)
    return present


def delete_ids(item_ids, *, seller_id: Optional[str] = None, seller_ids: Optional[set] = None) -> list[str]:
    """여러 항목 삭제 후 **실제 삭제된 id 목록** 반환(셀러 스코프 격리).

    PG는 소프트삭제(단일 UPDATE) — 행밀림·부분삭제(P1) 원천 소멸. 인메모리는 리스트에서 제거.
    """
    _b = _pg_backend()
    if _b:
        return _b.delete_ids(item_ids, seller_id=seller_id, seller_ids=seller_ids)
    ids = {str(i) for i in (item_ids or []) if str(i).strip()}
    if not ids:
        return []

    def _scope_ok(row_sid) -> bool:
        rsid = str(row_sid or "")
        if seller_ids is not None:
            return rsid in seller_ids
        if seller_id is not None:
            return rsid == str(seller_id)
        return True

    removed: set[str] = set()
    kept: list[dict] = []
    for row in _in_memory:
        rid = str(row.get("id"))
        if rid in ids and _scope_ok(row.get("seller_id", "")):
            removed.add(rid)
            continue
        kept.append(row)
    _in_memory[:] = kept
    if removed:
        logger.info("수집 이력 삭제: %d건", len(removed))
    return sorted(removed)


def delete(item_ids, *, seller_id: Optional[str] = None, seller_ids: Optional[set] = None) -> int:
    """delete_ids의 하위호환 래퍼 — 삭제 건수(int) 반환."""
    return len(delete_ids(item_ids, seller_id=seller_id, seller_ids=seller_ids))


def dashboard_rows(*, seller_ids: Optional[set] = None) -> list:
    """Y12-C — 대시보드 한 쿼리(PG `collect_history_pg.dashboard_rows`와 같은 모양). 인메모리는 extra에서 같은 작은 칸만 뽑는다."""
    _b = _pg_backend()
    if _b:
        return _b.dashboard_rows(seller_ids=seller_ids)
    import json as _json
    out = []
    from src.utils.test_accounts import is_test_account
    for row in _in_memory:
        if seller_ids is not None and str(row.get("seller_id", "") or "") not in seller_ids:
            continue
        if seller_ids is None and is_test_account(row.get("seller_id")):
            continue
        try:
            ex = _json.loads(row.get("extra_json") or "{}") or {}
        except Exception:
            ex = {}
        if isinstance(ex.get("discarded"), dict):                 # Y12-D: 버린 상품은 안 센다(PG와 같은 규칙)
            continue
        ats = [e["polish"]["at"] for k in ("images_ko", "detail_images_ko", "sku_images_ko") for e in ex.get(k) or []
               if isinstance(e, dict) and isinstance(e.get("polish"), dict) and e["polish"].get("at") and e["polish"].get("version")]
        small = {k: ex.get(k) for k in ("title_ko", "uploaded", "coupang_detail_sync", "attn", "risk_skip")}
        small["_polish_ats"] = ats
        out.append({"id": row.get("id"), "title": row.get("title") or "", "collected_at": row.get("collected_at") or "",
                    "last_action_at": str(row.get("last_action_at") or ""), "attn_n": int(row.get("attn_n") or 0), "extra": small})
    return out


def registered_rows(*, seller_ids: Optional[set] = None) -> list:
    """마켓 등록(또는 등록 실패) 기록이 있는 상품만 — `[{id, title, image_url, extra}]`. `extra`는 등록 목록이 쓰는 작은 칸만."""
    _b = _pg_backend()
    if _b:
        return _b.registered_rows(seller_ids=seller_ids)
    out = []
    for row in _in_memory:
        if seller_ids is not None and str(row.get("seller_id", "") or "") not in seller_ids:
            continue
        try:
            ex = json.loads(row.get("extra_json") or "{}") or {}
        except Exception:
            continue
        if isinstance(ex.get("discarded"), dict) or not (ex.get("uploaded") or ex.get("upload_fails") or ex.get("prepared") or ex.get("hand_listed")):
            continue
        out.append({"id": row.get("id"), "title": row.get("title") or "", "image_url": row.get("image_url") or "",
                    "extra": {k: ex.get(k) for k in ("title_ko", "uploaded", "upload_fails", "prepared", "hand_listed",
                                                     "images_stored", "images")}})
    return out


def count_created_since(since, seller_ids) -> int:
    """Y15 한도: `since`(UTC datetime) 뒤에 새로 만든 행 수 — PG는 지운 행도 센다. 인메모리(개발·테스트)는 지우면 줄이 없어진다."""
    ids = {str(x) for x in (seller_ids or ()) if x}
    _b = _pg_backend()
    if _b:
        return _b.count_created_since(since, ids)
    cut = since.isoformat()
    return sum(1 for r in list(_in_memory) if str(r.get("seller_id") or "") in ids and str(r.get("collected_at") or "") >= cut)


def summary(days: int = 30, seller_id: Optional[str] = None, seller_ids: Optional[set] = None) -> dict:
    """기간별 요약 통계."""
    # 속도(v46 STEP1): PG면 SQL 집계(count/FILTER)로 위임 — 전체 행(대형 extra_json 포함) 파이썬 스캔 금지.
    #   기존엔 list_items(전체)로 2000행 detoast(각 400ms) → summary/distinct 합 800ms 병목.
    _b = _pg_backend()
    if _b:
        return _b.summary(days=days, seller_id=seller_id, seller_ids=seller_ids)
    items = list_items(days=days, seller_id=seller_id, seller_ids=seller_ids)
    by_source: dict[str, int] = {"extension": 0, "bookmarklet": 0, "manual": 0, "bulk": 0}
    today_prefix = datetime.now(timezone.utc).date().isoformat()
    today_count = 0
    domain_set: set[str] = set()
    for item in items:
        src = item.get("source", "")
        if src in ("chrome_extension", "extension"):
            by_source["extension"] += 1
        elif src == "bookmarklet":
            by_source["bookmarklet"] += 1
        elif src == "manual":
            by_source["manual"] += 1
        elif src in ("bulk", "bulk_collect"):
            by_source["bulk"] += 1
        if item.get("collected_at", "").startswith(today_prefix):
            today_count += 1
        d = item.get("domain", "")
        if d:
            domain_set.add(d)
    return {"total": len(items), "latest_created": items[0]["collected_at"] if items else "",
            "today": today_count, "domains": len(domain_set), "by_source": by_source}


def history_overview(*, days: int, seller_ids: Optional[set]) -> tuple[dict, list[str]]:
    """수집 요약과 도메인 필터를 같은 판매자 범위에서 한 번에 읽는다."""
    backend = _pg_backend()
    if backend:
        result = backend.summary(days=days, seller_ids=seller_ids, include_domains=True)
        domains = result.pop("domain_options")
        return result, domains
    return summary(days=days, seller_ids=seller_ids), distinct_domains(seller_ids=seller_ids)


def distinct_domains(days: int = 90, seller_id: Optional[str] = None, seller_ids: Optional[set] = None) -> list[str]:
    """최근 N일 내 수집된 도메인 목록 (중복 제거, 알파벳순)."""
    # 속도(v46 STEP1): PG면 SELECT DISTINCT domain(도메인 컬럼만)로 위임 — 전체 행 detoast 회피.
    _b = _pg_backend()
    if _b:
        return _b.distinct_domains(days=days, seller_id=seller_id, seller_ids=seller_ids)
    items = list_items(days=days, seller_id=seller_id, seller_ids=seller_ids)
    return sorted({item.get("domain", "") for item in items if item.get("domain")})


def save_rep_protection(item_id, expected, replacement, *, seller_ids):
    """Review-only compare-and-swap; all other product fields must stay unchanged."""
    import copy
    import os
    clean = copy.deepcopy(replacement)
    old_entries = {e.get("idx"): e for e in expected.get("images_ko", []) if isinstance(e, dict)}
    for entry in clean.get("images_ko", []):
        old = old_entries.get(entry.get("idx"), {})
        if "rep_protection" in old:
            entry["rep_protection"] = old["rep_protection"]
        else:
            entry.pop("rep_protection", None)
    if clean != expected or not seller_ids:
        return False
    backend = _pg_backend()
    if backend:
        return backend.compare_swap_extra(item_id, expected, replacement, seller_ids=seller_ids)
    if os.getenv("APP_ENV") == "production":
        return False
    for row in _in_memory:
        if row.get("id") == item_id and str(row.get("seller_id", "")) in seller_ids:
            if json.loads(row.get("extra_json") or "{}") != expected:
                return False
            row["extra_json"] = json.dumps(replacement, ensure_ascii=False)
            return True
    return False
