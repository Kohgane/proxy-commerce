"""오너 12-04 오후 감독 2 — 목록에서 한 줄 빼기(사유 한 줄) · 되돌리기.

판매 재개 「켤 목록」 · 값 올려 켜기 · 다시 등록 · 쿠팡 값 맞추기가 같은 저장소를 쓴다.
- 뺀 줄은 **다음 목록 만들기에도 빠진 채** 남는다(목록을 새로 만들어도 이 저장소를 보고 다시 뺀다).
- 돌아오는 길은 「되돌리기」 하나뿐.
- 마켓에는 아무것도 안 보낸다(목록만 고침).

범위(scope) = `relist:<store>` · `price:<store>` · `rereg:<store>` · `cp:<acc>` — 줄 번호는 스스 채널 번호, 쿠팡은 vid.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, Iterable, List, Optional, Set

KEY = "row_drop:{}"
WHY_KO = {"soldout": "품절 의심", "cost": "원가 의심", "plain": "그냥"}
LISTS = ("relist", "price", "rereg", "cp")
LIST_KO = {"relist": "판매 재개 켤 목록", "price": "값 올려 켜기", "rereg": "다시 등록", "cp": "쿠팡 값 맞추기"}


def _st():
    from src.db import image_translate_queue_pg as st
    return st


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def scope(lst: str, who: str) -> str:
    if lst not in LISTS or not who:
        raise ValueError("목록 이름이 틀렸어요")
    return f"{lst}:{who}"


def rows(sc: str) -> Dict[str, Dict]:
    return dict((_st().state_get(KEY.format(sc)) or {}).get("rows") or {})


def ids(sc: str) -> Set[str]:
    return set(rows(sc))


def why_line(entry: Optional[Dict]) -> str:
    e = entry or {}
    return f"오너가 뺌 — {WHY_KO.get(str(e.get('why') or ''), '그냥')}"


def drop(sc: str, nos: Iterable, why: str, by: str = "", names: Optional[Dict[str, str]] = None) -> Dict:
    if why not in WHY_KO:
        return {"ok": False, "error": "뺀 사유를 골라 주세요(품절 의심 · 원가 의심 · 그냥)."}
    want = [str(n).strip() for n in (nos or []) if str(n).strip()]
    if not want:
        return {"ok": False, "error": "뺄 줄이 없어요."}
    cur = rows(sc)
    at = _now()
    for n in want:
        cur[n] = {"why": why, "at": at, "by": str(by or "")[:120], "name": str((names or {}).get(n) or "")[:80]}
    _st().state_set(KEY.format(sc), {"rows": cur, "at": at})
    return {"ok": True, "dropped": len(want), "total": len(cur)}


def undrop(sc: str, nos: Iterable) -> Dict:
    cur = rows(sc)
    back = [str(n) for n in (nos or []) if str(n) in cur]
    for n in back:
        cur.pop(n, None)
    _st().state_set(KEY.format(sc), {"rows": cur, "at": _now()})
    return {"ok": True, "back": len(back), "total": len(cur)}


def listing(sc: str) -> List[Dict]:
    """화면용 — 뺀 줄(최근 먼저)."""
    return sorted(({"no": n, **e, "why_ko": WHY_KO.get(str(e.get("why") or ""), "그냥")} for n, e in rows(sc).items()),
                  key=lambda r: str(r.get("at") or ""), reverse=True)
