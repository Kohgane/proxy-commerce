"""src/seller_console/own_discovery.py — 셀러마다 따로 두는 「소싱처 발굴」 저장소.

오너의 시트(`discovery_keywords` · `discovery_candidates`)와는 완전히 분리된 저장소다.
셀러 번호마다 `app_state` 한 줄(`own_discovery:<셀러>`)에 키워드와 후보를 담아 남의 목록이 섞이지 않게 한다.
저장·조회 실패는 예외 그대로 올린다 — 못 읽은 것을 「0개」로 보이지 않게 호출부가 처리한다.
"""
from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timezone
from typing import List, Optional
from urllib.parse import urlparse

import requests

from src.db import image_translate_queue_pg as state
from src.discovery.scout import _DEFAULT_KEYWORDS, _KNOWN_PLATFORMS, _USER_AGENT, _extract_domain
from src.utils import safe_fetch

logger = logging.getLogger(__name__)

MAX_KEYWORDS = 20
MAX_CANDIDATES = 200
MAX_KEYWORDS_PER_RUN = 5
RUN_BUDGET_SEC = 18.0
_REDDIT_TIMEOUT = 6
_REDDIT_SUBS = ("r/femalefashionadvice", "r/malefashionadvice")
_REDDIT_HOSTS = frozenset({"www.reddit.com", "reddit.com", "i.redd.it", "v.redd.it"})


class LimitReached(ValueError):
    """한 사람이 추가할 수 있는 키워드 수를 다 썼다."""


def _key(owner: str) -> str:
    owner = str(owner or "").strip()
    if owner in ("", "default"):
        raise ValueError("셀러 번호 없이 소싱처 발굴을 읽거나 쓸 수 없다")
    return "own_discovery:" + owner


def _adapter_domains() -> set[str]:
    try:
        from src.collectors.dispatcher import supported_domains
        return {str(d).strip().lower() for d in supported_domains() if d}
    except Exception:                                              # noqa: BLE001
        return set()


def _seller_source_domains(owner: str) -> set[str]:
    try:
        from . import own_sources
        return {str(r.get("domain") or "").strip().lower() for r in own_sources.rows(owner) if r.get("domain")}
    except Exception:                                              # noqa: BLE001
        return set()


class OwnDiscoveryScout:
    """셀러별 `app_state` 소싱처 발굴기 (오너 시트 · 텔레그램 알림 접근 0)."""

    storage_ready = True

    def __init__(self, owner: str) -> None:
        self.owner = str(owner or "").strip()
        self._storage_key = _key(self.owner)
        self.load_failed = False
        self.search_failed = False
        self.limit_reached = False

    def _raw(self) -> dict:
        data = state.state_get(self._storage_key)
        self.scan_until = data.get("scan_until", 0) if isinstance(data, dict) else 0
        return dict(data) if isinstance(data, dict) else {}

    def own_keywords(self) -> List[str]:
        raw = self._raw().get("keywords") or []
        return [str(k).strip() for k in raw if str(k or "").strip()]

    def get_keywords(self) -> List[str]:
        return self.own_keywords() or list(_DEFAULT_KEYWORDS)

    def add_keyword(self, keyword: str) -> bool:
        kw = str(keyword or "").strip()
        if not kw or len(kw) > 80:
            raise ValueError("키워드는 1~80자로 적어 주세요.")

        def put(current: dict) -> dict:
            cur = dict(current or {})
            kws = [str(k).strip() for k in (cur.get("keywords") or []) if str(k or "").strip()]
            if any(k.lower() == kw.lower() for k in kws):
                return {**cur, "keywords": kws}
            if len(kws) >= MAX_KEYWORDS:
                raise LimitReached(f"키워드는 {MAX_KEYWORDS}개까지 추가할 수 있어요. 안 쓰는 키워드를 먼저 삭제해 주세요.")
            kws.append(kw)
            return {**cur, "keywords": kws}

        state.state_update(self._storage_key, put)
        return True

    def remove_keyword(self, keyword: str) -> bool:
        target = str(keyword or "").strip()
        if not target:
            return False
        removed = False

        def drop(current: dict) -> dict:
            nonlocal removed
            cur = dict(current or {})
            kws = [str(k).strip() for k in (cur.get("keywords") or []) if str(k or "").strip()]
            filtered = [k for k in kws if k != target]
            if len(filtered) != len(kws):
                removed = True
            return {**cur, "keywords": filtered}

        state.state_update(self._storage_key, drop)
        return removed

    def get_candidates(self, status: Optional[str] = "pending") -> List[dict]:
        try:
            raw = self._raw().get("candidates") or []
            rows = [dict(r) for r in raw if isinstance(r, dict)]
        except Exception as exc:                                   # noqa: BLE001
            logger.warning("셀러 발굴 후보 조회 실패: %s", type(exc).__name__)
            self.load_failed = True
            return []
        if status:
            return [r for r in rows if (r.get("status") or "pending") == status]
        return rows

    def _set_status(self, domain: str, status: str) -> bool:
        target = str(domain or "").strip().lower()
        if not target:
            return False
        updated = False

        def put(current: dict) -> dict:
            nonlocal updated
            cur = dict(current or {})
            cands = [dict(r) for r in (cur.get("candidates") or []) if isinstance(r, dict)]
            for r in cands:
                if str(r.get("domain") or "").strip().lower() == target:
                    r["status"] = status
                    updated = True
                    break
            return {**cur, "candidates": cands}

        state.state_update(self._storage_key, put)
        return updated

    def approve(self, domain: str) -> bool:
        return self._set_status(domain, "approved")

    def reject(self, domain: str) -> bool:
        return self._set_status(domain, "rejected")

    def add_candidate(self, domain_or_url: str, source_keyword: str = "", source: str = "manual_collect") -> bool:
        raw = str(domain_or_url or "").strip()
        if not raw:
            return False
        if "://" not in raw:
            raw = f"https://{raw}"
        domain = _extract_domain(raw)
        if not domain or domain in _KNOWN_PLATFORMS:
            return False
        if domain in _adapter_domains() or domain in _seller_source_domains(self.owner):
            return False

        added = False
        kw = (source_keyword or "").strip() or "manual_collect"
        now = datetime.now(timezone.utc).isoformat()

        def put(current: dict) -> dict:
            nonlocal added
            cur = dict(current or {})
            cands = [dict(r) for r in (cur.get("candidates") or []) if isinstance(r, dict)]
            if any(str(r.get("domain") or "").strip().lower() == domain for r in cands):
                return cur
            if len(cands) >= MAX_CANDIDATES:
                rej_idx = next((i for i, r in enumerate(cands) if r.get("status") == "rejected"), None)
                if rej_idx is None:
                    return cur
                cands.pop(rej_idx)
            cands.append({
                "domain": domain,
                "keyword": kw,
                "source": source,
                "status": "pending",
                "discovered_at": now,
            })
            added = True
            return {**cur, "candidates": cands}

        state.state_update(self._storage_key, put)
        return added

    def run_once(self) -> List[dict]:
        self.limit_reached = False
        if os.getenv("ADAPTER_DRY_RUN", "0") == "1":
            self.search_failed = False
            return []

        keywords = self.get_keywords()[:MAX_KEYWORDS_PER_RUN]
        known = set(_KNOWN_PLATFORMS) | _adapter_domains() | _seller_source_domains(self.owner)
        existing_cands = self.get_candidates(status=None)
        if self.load_failed:
            raise RuntimeError("저장된 후보 목록을 읽지 못했어요.")
        known |= {str(r.get("domain") or "").strip().lower() for r in existing_cands if r.get("domain")}

        if keywords:
            from .scan_guard import reserve
            self.scan_until = reserve(self._storage_key)

        discovered: List[dict] = []
        searched = 0
        deadline = time.monotonic() + RUN_BUDGET_SEC
        timed_out = False

        for keyword in keywords:
            if timed_out:
                break
            kw_ok = False
            urls: List[str] = []
            for sub in _REDDIT_SUBS:
                rem = deadline - time.monotonic()
                if rem <= 0.5:
                    timed_out = True
                    break
                api_url = f"https://www.reddit.com/{sub}/search.json"
                try:
                    resp = safe_fetch.guarded(
                        requests.get,
                        api_url,
                        params={"q": keyword, "sort": "top", "t": "month", "limit": 10},
                        headers={"User-Agent": _USER_AGENT},
                        timeout=min(_REDDIT_TIMEOUT, rem),
                    )
                    if resp.status_code != 200:
                        continue
                    data = resp.json()
                    kw_ok = True
                    posts = (data.get("data") or {}).get("children") or []
                    for post in posts:
                        u = ((post or {}).get("data") or {}).get("url") or ""
                        if not u:
                            continue
                        host = (urlparse(u).hostname or "").lower()
                        if host and host not in _REDDIT_HOSTS:
                            urls.append(u)
                except Exception as exc:                           # noqa: BLE001
                    logger.debug("셀러 발굴 검색 실패(%s): %s", sub, type(exc).__name__)
            if kw_ok:
                searched += 1
            for u in urls:
                domain = _extract_domain(u)
                if not domain or domain in known:
                    continue
                known.add(domain)
                discovered.append({
                    "domain": domain,
                    "keyword": keyword,
                    "source": "reddit",
                    "url": u,
                })

        saved_entries: List[dict] = []
        blocked_by_cap = 0
        if discovered:
            now = datetime.now(timezone.utc).isoformat()

            def put(current: dict) -> dict:
                nonlocal saved_entries, blocked_by_cap
                saved_entries = []
                blocked_by_cap = 0
                cur = dict(current or {})
                cands = [dict(r) for r in (cur.get("candidates") or []) if isinstance(r, dict)]
                have = {str(r.get("domain") or "").strip().lower() for r in cands if r.get("domain")}
                for entry in discovered:
                    dom = entry["domain"]
                    if dom in have:
                        continue
                    if len(cands) >= MAX_CANDIDATES:
                        rej_idx = next((i for i, r in enumerate(cands) if r.get("status") == "rejected"), None)
                        if rej_idx is None:
                            blocked_by_cap += 1
                            continue
                        cands.pop(rej_idx)
                    cands.append({
                        "domain": dom,
                        "keyword": entry["keyword"],
                        "source": entry["source"],
                        "status": "pending",
                        "discovered_at": now,
                    })
                    have.add(dom)
                    saved_entries.append(entry)
                return {**cur, "candidates": cands}

            state.state_update(self._storage_key, put)

        self.search_failed = bool(keywords) and not searched
        self.limit_reached = bool(discovered) and not saved_entries and blocked_by_cap > 0
        return saved_entries


def forget(owner: str) -> int:
    """계정 삭제 — 이 셀러의 발굴 키워드와 후보 목록을 통째로 지운다. 지운 항목 수."""
    key = _key(owner)
    data = state.state_get(key) or {}
    n = len(data.get("keywords") or []) + len(data.get("candidates") or [])
    state.state_delete(key)
    return n
