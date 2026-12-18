"""키 만료 임박(오너 브리프 2026-12-16 21:14 · 6) — 헬스체크에 싣는 한 줄.

만료일은 **지어내지 않는다.** 아는 날짜만 표에 둔다: ① 코드에 적힌 근거 있는 날짜(`KNOWN`) ② 운영 줄로 넣은 값
(`key_expiry_set` → 앱 상태 `keys:expiry`) ③ env `KEY_EXPIRES_<이름>`(가장 우선). 모르는 키는 「만료일 미확인」.
키 값은 읽지 않는다 — 이름과 날짜뿐이다.
"""
from __future__ import annotations

import os
import re
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional

KEY = "keys:expiry"
SOON_DAYS = 14
URGENT_DAYS = 3
_KST = timezone(timedelta(hours=9))

#: 이름 → (만료일 · 근거). None = 만료일을 모른다(지어내지 않음).
KNOWN = {
    "coupang:gogane": ("2027-05-26", "11-27 재발급 기록(유효기간 2027-05-26 · 볼트 계정상태)"),
    "coupang:woojoo": (None, "재발급 날짜 기록 없음 — 윙 화면의 유효기간을 받아 넣어야 함"),
}


def _st():
    from src.db import image_translate_queue_pg as st
    return st


def _d(v) -> Optional[date]:
    try:
        return date.fromisoformat(str(v or "")[:10])
    except ValueError:
        return None


def _env_name(name: str) -> str:
    return "KEY_EXPIRES_" + re.sub(r"[^A-Z0-9]+", "_", name.upper()).strip("_")


def set_expiry(name: str, expires: str, *, why: str = "", by: str = "") -> Dict:
    """만료일 한 줄을 넣는다(운영 줄 `key_expiry_set`). 날짜 꼴이 아니면 넣지 않는다. 빈 날짜 = 「모름」으로 되돌림."""
    name = str(name or "").strip().lower()[:60]
    if not re.fullmatch(r"[a-z0-9][a-z0-9:_.-]{1,59}", name):
        return {"ok": False, "why": "키 이름 꼴이 아니에요"}
    exp = str(expires or "").strip()
    if exp and not _d(exp):
        return {"ok": False, "why": "만료일은 YYYY-MM-DD 로"}
    cur = dict(_st().state_get(KEY) or {})
    rows = dict(cur.get("rows") or {})
    rows[name] = {"expires": exp[:10] or None, "why": str(why or "")[:120], "by": str(by or "")[:40],
                  "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    _st().state_set(KEY, {"rows": rows})
    return {"ok": True, "name": name, "expires": rows[name]["expires"]}


def table(*, read_state: bool = True) -> Dict[str, Dict]:
    out = {n: {"expires": d, "src": "코드 표", "why": w} for n, (d, w) in KNOWN.items()}
    if read_state:
        try:
            for n, r in ((_st().state_get(KEY) or {}).get("rows") or {}).items():
                if isinstance(r, dict):
                    out[n] = {"expires": r.get("expires"), "src": "운영 줄", "why": r.get("why") or ""}
        except Exception:                                               # noqa: BLE001 — 표를 못 읽어도 헬스체크는 산다
            pass
    for n in list(out):
        v = os.getenv(_env_name(n), "").strip()
        if v and _d(v):
            out[n] = {"expires": v[:10], "src": "env", "why": ""}
    return out


def status(today: Optional[date] = None, *, read_state: bool = True) -> Dict:
    """`{level, soon:[…], unknown:[…], rows:[{name, expires, days_left, level}]}` — level: ok · soon · urgent · expired."""
    today = today or datetime.now(_KST).date()
    rows: List[Dict] = []
    for n, r in sorted(table(read_state=read_state).items()):
        d = _d(r.get("expires"))
        if not d:
            rows.append({"name": n, "expires": None, "days_left": None, "level": "unknown", "src": r["src"]})
            continue
        left = (d - today).days
        lv = "expired" if left < 0 else "urgent" if left <= URGENT_DAYS else "soon" if left <= SOON_DAYS else "ok"
        rows.append({"name": n, "expires": d.isoformat(), "days_left": left, "level": lv, "src": r["src"]})
    order = ("expired", "urgent", "soon", "ok")
    worst = next((lv for lv in order if any(x["level"] == lv for x in rows)), "ok")
    return {"level": worst, "soon": [x["name"] for x in rows if x["level"] in ("expired", "urgent", "soon")],
            "unknown": [x["name"] for x in rows if x["level"] == "unknown"], "rows": rows,
            "soon_days": SOON_DAYS, "urgent_days": URGENT_DAYS}
