"""src/seller_console/own_sources.py — 셀러마다 따로 두는 「내 소싱처」.

오너의 등록소(`my_sources_store` · 시트 한 벌)와는 다른 저장소다. 셀러 번호마다 한 줄(`app_state`)이라 남의 목록이 섞일 자리가 없다.
저장·조회 실패는 예외 그대로 올린다 — 못 읽은 것을 「0개」로 보이지 않게 부르는 쪽이 정한다.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from src.db import image_translate_queue_pg as state
from .my_sources_store import _sort_key, normalize_domain, probe_collectability

MAX_ROWS = 100
_DOMAIN = re.compile(r"[\w-]+(?:\.[\w-]+)+")


class LimitReached(ValueError):
    """한 사람이 등록할 수 있는 수를 다 썼다."""


def _key(owner: str) -> str:
    owner = str(owner or "").strip()
    if owner in ("", "default"):
        raise ValueError("셀러 번호 없이 소싱처를 읽거나 쓸 수 없다")
    return "own_sources:" + owner


def domain_of(value: str) -> str:
    """쇼핑몰 주소 → 도메인. 주소가 아니면 빈 값."""
    domain = normalize_domain(value)
    return domain if len(domain) <= 253 and _DOMAIN.fullmatch(domain) else ""


def rows(owner: str) -> list[dict]:
    got = (state.state_get(_key(owner)) or {}).get("rows") or {}
    return sorted((dict(r) for r in got.values()), key=_sort_key)


def add(owner: str, value: str, label: str = "", note: str = "") -> dict:
    """등록(이미 있으면 이름·메모를 준 것만 바꾼다). 주소가 아니거나 한도를 넘으면 `ValueError`."""
    key, domain = _key(owner), domain_of(value)
    if not domain:
        raise ValueError("쇼핑몰 주소가 올바르지 않아요. example.com처럼 적어 주세요.")
    have = (state.state_get(key) or {}).get("rows") or {}
    if domain not in have and len(have) >= MAX_ROWS:              # 다 찼으면 바깥 확인도 하지 않는다
        raise LimitReached(f"소싱처는 {MAX_ROWS}곳까지 등록할 수 있어요. 안 쓰는 곳을 먼저 삭제해 주세요.")
    probe = probe_collectability(value)                           # 바깥에 묻는 일은 줄을 잡기 전에 끝낸다
    now = datetime.now(timezone.utc).isoformat()
    saved: dict = {}

    def put(current: dict) -> dict:
        table = dict(current.get("rows") or {})
        old = table.get(domain) or {}
        if not old and len(table) >= MAX_ROWS:
            raise LimitReached(f"소싱처는 {MAX_ROWS}곳까지 등록할 수 있어요. 안 쓰는 곳을 먼저 삭제해 주세요.")
        saved.update({
            "domain": domain,
            "label": (label or "").strip()[:120] or old.get("label") or domain,
            "note": (note or "").strip()[:300] or old.get("note") or "",
            "created_at": old.get("created_at") or now,
            "openness_status": probe["status"],
            "adapter_name": probe["adapter_name"],
        })
        table[domain] = dict(saved)
        return {**current, "rows": table}
    state.state_update(key, put)
    return dict(saved, probe_detail=probe.get("detail", ""), is_large_platform=bool(probe.get("is_large_platform")))


def remove(owner: str, value: str) -> bool:
    key, domain = _key(owner), domain_of(value)
    found: list = []

    def drop(current: dict) -> dict:
        table = dict(current.get("rows") or {})
        if table.pop(domain, None) is not None:
            found.append(domain)
        return {**current, "rows": table}
    if domain:
        state.state_update(key, drop)
    return bool(found)


def forget(owner: str) -> int:
    """계정 삭제 — 그 사람의 목록을 통째로 지운다. 지운 수."""
    n = len(rows(owner))
    state.state_delete(_key(owner))
    return n
