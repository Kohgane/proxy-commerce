"""src/seller_console/own_competitors.py — 셀러마다 따로 두는 「경쟁 가격」 모니터링 저장소.

오너의 시트(`competitor_targets` · `competitor_prices`) 및 로컬 JSONL과는 완전히 분리된 저장소다.
셀러 번호마다 `app_state` 한 줄(`own_competitors:<셀러>`)에 대상과 이력을 함께 담아 남의 목록이 섞이지 않게 한다.
저장·조회 실패는 예외 그대로 올린다 — 못 읽은 것을 「0개」로 보이지 않게 호출부가 처리한다.
"""
from __future__ import annotations

import logging
import os
import time
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import List, Optional

import requests

from src.db import image_translate_queue_pg as state
from src.pricing.competitor_monitor import CompetitorMonitor, CompetitorTarget
from src.utils import safe_fetch

logger = logging.getLogger(__name__)

MAX_TARGETS = 50
MAX_HISTORY_PER_TARGET = 30
MAX_MONITOR_PER_RUN = 10
MAX_HTML_BYTES = 524_288
RUN_BUDGET_SEC = 18.0
_FETCH_TIMEOUT = 6


class LimitReached(ValueError):
    """한 사람이 등록할 수 있는 경쟁사 대상 수를 다 썼다."""


def _key(owner: str) -> str:
    owner = str(owner or "").strip()
    if owner in ("", "default"):
        raise ValueError("셀러 번호 없이 경쟁 가격을 읽거나 쓸 수 없다")
    return "own_competitors:" + owner


def check_target_url(url: str) -> str:
    """경쟁사 주소 검증 — 공개 http(s) 주소만 허용한다."""
    u = str(url or "").strip()
    if not u or len(u) > 2048 or not safe_fetch.looks_public(u):
        raise ValueError("공개 쇼핑몰 주소(http:// 또는 https://)를 적어 주세요.")
    return u


def _detect_site(url: str) -> str:
    return CompetitorMonitor.detect_site(None, url)


def _fetch_limited_html(url: str, timeout: float = _FETCH_TIMEOUT) -> str:
    if os.getenv("ADAPTER_DRY_RUN", "0") == "1":
        return ""
    if not safe_fetch.looks_public(url):
        return ""
    resp = None
    try:
        resp = safe_fetch.guarded(
            requests.get,
            url,
            timeout=timeout,
            stream=True,
            headers={
                "User-Agent": os.getenv(
                    "SCRAPER_USER_AGENT",
                    "Mozilla/5.0 (compatible; proxy-commerce/1.0)",
                )
            },
        )
        if resp.status_code != 200:
            return ""
        chunks: List[bytes] = []
        total = 0
        for chunk in resp.iter_content(chunk_size=16384):
            if not chunk:
                continue
            remain = MAX_HTML_BYTES - total
            if remain <= 0:
                break
            if len(chunk) > remain:
                chunks.append(chunk[:remain])
                total += remain
                break
            chunks.append(chunk)
            total += len(chunk)
        raw = b"".join(chunks)
        enc = resp.encoding or "utf-8"
        try:
            return raw.decode(enc, errors="replace")
        except LookupError:
            return raw.decode("utf-8", errors="replace")
    except Exception as exc:                                       # noqa: BLE001
        logger.debug("셀러 경쟁사 페이지 조회 실패: %s", type(exc).__name__)
        return ""
    finally:
        if resp is not None:
            try:
                resp.close()
            except Exception:                                      # noqa: BLE001
                pass


class OwnCompetitorMonitor:
    """셀러별 `app_state` 경쟁사 가격 모니터 (오너 시트 · 예산 가드 · 텔레그램 접근 0)."""

    def __init__(self, owner: str) -> None:
        self.owner = str(owner or "").strip()
        self._storage_key = _key(self.owner)
        self._cached_raw: Optional[dict] = None

    def _raw(self) -> dict:
        if self._cached_raw is None:
            data = state.state_get(self._storage_key)
            self.scan_until = data.get("scan_until", 0) if isinstance(data, dict) else 0
            self._cached_raw = dict(data) if isinstance(data, dict) else {}
        return dict(self._cached_raw)

    def list_targets(self, product_id: Optional[str] = None) -> List[CompetitorTarget]:
        raw_targets = self._raw().get("targets") or []
        out = [CompetitorTarget.from_dict(r) for r in raw_targets if isinstance(r, dict)]
        if product_id:
            pid = str(product_id)
            out = [x for x in out if x.product_id == pid]
        return out

    def create_target(self, payload: dict) -> CompetitorTarget:
        data = dict(payload or {})
        url = check_target_url(data.get("url", ""))
        new_id = str(uuid.uuid4())
        target = CompetitorTarget(
            competitor_id=new_id,
            product_id=str(data.get("product_id") or "").strip()[:120],
            name=str(data.get("name") or "").strip()[:200],
            url=url,
            enabled=str(data.get("enabled", True)).strip().lower() in {"1", "true", "yes"},
            site=_detect_site(url),
            created_at=datetime.now(tz=timezone.utc).isoformat(),
        )

        def put(current: dict) -> dict:
            cur = dict(current or {})
            targets = [dict(x) for x in (cur.get("targets") or []) if isinstance(x, dict)]
            if any(str(x.get("competitor_id")) == target.competitor_id for x in targets):
                raise ValueError("같은 ID의 경쟁사 대상이 이미 있어요.")
            if len(targets) >= MAX_TARGETS:
                raise LimitReached(f"경쟁사 대상은 {MAX_TARGETS}개까지 등록할 수 있어요. 안 쓰는 대상을 먼저 삭제해 주세요.")
            targets.append(target.to_dict())
            history = dict(cur.get("history") or {})
            return {**cur, "targets": targets, "history": history}

        state.state_update(self._storage_key, put)
        self._cached_raw = None
        return target

    def update_target(self, competitor_id: str, payload: dict) -> Optional[CompetitorTarget]:
        cid = str(competitor_id or "")
        data = dict(payload or {})
        if "url" in data:
            data["url"] = check_target_url(data.get("url", ""))

        updated: Optional[CompetitorTarget] = None

        def put(current: dict) -> dict:
            nonlocal updated
            cur = dict(current or {})
            targets = [dict(x) for x in (cur.get("targets") or []) if isinstance(x, dict)]
            for i, row in enumerate(targets):
                if str(row.get("competitor_id")) != cid:
                    continue
                merged = dict(row)
                if "product_id" in data:
                    merged["product_id"] = str(data.get("product_id") or "").strip()[:120]
                if "name" in data:
                    merged["name"] = str(data.get("name") or "").strip()[:200]
                if "enabled" in data:
                    merged["enabled"] = str(data.get("enabled")).strip().lower() in {"1", "true", "yes"}
                if "url" in data:
                    merged["url"] = data["url"]
                    merged["site"] = _detect_site(data["url"])
                merged["competitor_id"] = cid
                merged["created_at"] = str(row.get("created_at") or datetime.now(tz=timezone.utc).isoformat())
                updated = CompetitorTarget.from_dict(merged)
                targets[i] = updated.to_dict()
                break
            return {**cur, "targets": targets}

        state.state_update(self._storage_key, put)
        self._cached_raw = None
        return updated

    def delete_target(self, competitor_id: str) -> bool:
        cid = str(competitor_id or "")
        removed = False

        def drop(current: dict) -> dict:
            nonlocal removed
            cur = dict(current or {})
            targets = [dict(x) for x in (cur.get("targets") or []) if isinstance(x, dict)]
            filtered = [x for x in targets if str(x.get("competitor_id")) != cid]
            history = dict(cur.get("history") or {})
            if len(filtered) != len(targets):
                removed = True
                history.pop(cid, None)
            return {**cur, "targets": filtered, "history": history}

        state.state_update(self._storage_key, drop)
        self._cached_raw = None
        return removed

    def get_history(self, competitor_id: Optional[str] = None, limit: int = 200) -> List[dict]:
        hist = self._raw().get("history") or {}
        if not isinstance(hist, dict):
            return []
        rows: List[dict] = []
        if competitor_id is not None:
            cid = str(competitor_id)
            rows = [dict(r) for r in (hist.get(cid) or []) if isinstance(r, dict)]
        else:
            for entries in hist.values():
                if isinstance(entries, list):
                    rows.extend(dict(r) for r in entries if isinstance(r, dict))
        rows.sort(key=lambda x: str(x.get("captured_at") or ""), reverse=True)
        return rows[:max(limit, 0)]

    def get_price_trend(self, competitor_id: str, points: int = 20) -> List[dict]:
        rows = self.get_history(competitor_id=competitor_id, limit=max(points, 1))
        out: List[dict] = []
        for row in reversed(rows):
            try:
                price_krw = int(float(row.get("price_krw") or 0))
            except (TypeError, ValueError):
                price_krw = 0
            try:
                shipping_krw = int(float(row.get("shipping_fee_krw") or 0))
            except (TypeError, ValueError):
                shipping_krw = 0
            out.append({
                "captured_at": row.get("captured_at"),
                "price_krw": price_krw,
                "shipping_fee_krw": shipping_krw,
                "stock_status": str(row.get("stock_status") or "unknown"),
            })
        return out

    def get_lowest_price(self, product_id: str) -> Optional[Decimal]:
        pid = str(product_id or "")
        if not pid:
            return None
        raw = self._raw()
        target_ids = {
            str(r.get("competitor_id"))
            for r in (raw.get("targets") or [])
            if isinstance(r, dict)
            and str(r.get("product_id") or "") == pid
            and str(r.get("enabled", "True")).strip().lower() in {"1", "true", "yes"}
            and r.get("competitor_id")
        }
        if not target_ids:
            return None
        hist = raw.get("history") if isinstance(raw.get("history"), dict) else {}
        prices: List[Decimal] = []
        for tid in target_ids:
            entries = [r for r in (hist.get(tid) or []) if isinstance(r, dict)]
            if not entries:
                continue
            entries.sort(key=lambda x: str(x.get("captured_at") or ""))
            latest = entries[-1]
            try:
                val = Decimal(str(latest.get("price_krw")))
                if val.is_finite() and val > 0:
                    prices.append(val)
            except Exception:                                      # noqa: BLE001
                continue
        return min(prices) if prices else None

    def monitor_now(self, competitor_id: Optional[str] = None) -> dict:
        self._cached_raw = None
        targets = [t for t in self.list_targets() if t.enabled]
        if competitor_id:
            cid = str(competitor_id)
            targets = [t for t in targets if t.competitor_id == cid]
        targets = targets[:MAX_MONITOR_PER_RUN]

        if targets:
            from .scan_guard import reserve
            self.scan_until = reserve(self._storage_key)

        captured_rows: List[tuple[str, dict]] = []
        skipped = 0
        deadline = time.monotonic() + RUN_BUDGET_SEC
        for idx, target in enumerate(targets):
            rem = deadline - time.monotonic()
            if rem <= 0.5:
                skipped += len(targets) - idx
                break
            html = _fetch_limited_html(target.url, timeout=min(_FETCH_TIMEOUT, rem))
            if not html:
                skipped += 1
                continue
            price = CompetitorMonitor._extract_price(html)
            if price is None:
                skipped += 1
                continue
            row = {
                "id": str(uuid.uuid4()),
                "competitor_id": target.competitor_id,
                "product_id": target.product_id,
                "url": target.url,
                "site": target.site,
                "price_krw": int(price),
                "stock_status": CompetitorMonitor._extract_stock_status(html),
                "shipping_fee_krw": int(CompetitorMonitor._extract_shipping_fee(html) or 0),
                "captured_at": datetime.now(tz=timezone.utc).isoformat(),
            }
            captured_rows.append((target.competitor_id, row))

        saved_count = 0
        if captured_rows:
            def save(current: dict) -> dict:
                nonlocal saved_count
                cur = dict(current or {})
                live_ids = {
                    str(r.get("competitor_id"))
                    for r in (cur.get("targets") or [])
                    if isinstance(r, dict)
                }
                history = {
                    str(k): list(v)
                    for k, v in (cur.get("history") or {}).items()
                    if isinstance(v, list)
                }
                saved_count = 0
                for tid, row in captured_rows:
                    if tid not in live_ids:
                        continue
                    bucket = list(history.get(tid) or [])
                    bucket.append(row)
                    history[tid] = bucket[-MAX_HISTORY_PER_TARGET:]
                    saved_count += 1
                return {**cur, "history": history}

            state.state_update(self._storage_key, save)
            self._cached_raw = None
            skipped += len(captured_rows) - saved_count

        return {
            "ok": True,
            "targets": len(targets),
            "captured": saved_count,
            "alerts": 0,
            "skipped": skipped,
        }


def forget(owner: str) -> int:
    """계정 삭제 — 이 셀러의 경쟁사 대상과 이력을 통째로 지운다. 지운 대상 수."""
    key = _key(owner)
    n = len(((state.state_get(key) or {}).get("targets")) or [])
    state.state_delete(key)
    return n
