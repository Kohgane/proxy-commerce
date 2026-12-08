"""감독 12-05 오전 3 — 실패·멈춤 카드에 **실행 시각**과 「지금 배포 전 기록」 표시(옛 실패를 새 실패로 읽지 않게).

- 지금 판이 처음 뜬 시각(`since`) = 이 커밋(`get_build_sha`)을 처음 본 시각. app_state `app:build_since`에 {sha, since} 한 칸 —
  커밋이 바뀌면 그때 시각으로 새로 적는다(재시작만으로는 안 바뀐다). 커밋을 모르면(unknown) 표시하지 않는다(지어내지 않음).
- 실행 시각 = 기록의 끝·멈춤·시작 시각 중 있는 것(UTC ISO). 그 시각이 `since`보다 앞서면 stale."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional

logger = logging.getLogger(__name__)
KEY = "app:build_since"
_CACHE: Dict = {}
_KST = timezone(timedelta(hours=9))


def _st():
    from src.db import image_translate_queue_pg as st
    return st


def _parse(s) -> Optional[datetime]:
    try:
        d = datetime.fromisoformat(str(s or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def build_since() -> Dict:
    """{sha, since(UTC ISO)} — 프로세스마다 한 번 읽고(커밋이 바뀌었으면 적고) 기억한다."""
    if _CACHE:
        return dict(_CACHE)
    from src.utils.build_info import get_build_sha
    sha = get_build_sha()
    if not sha or sha == "unknown":
        return {}
    try:
        cur = _st().state_get(KEY) or {}
        if cur.get("sha") != sha or not cur.get("since"):
            cur = {"sha": sha, "since": datetime.now(timezone.utc).isoformat(timespec="seconds"), "prev": cur.get("sha") or ""}
            _st().state_set(KEY, cur)
    except Exception as exc:                                   # noqa: BLE001 — 표시용 · 실패해도 화면은 그대로
        logger.warning("build_since 못 읽음: %s", type(exc).__name__)
        return {}
    _CACHE.update(cur)
    return dict(cur)


def run_at(rec: Dict) -> str:
    rec = rec or {}
    for k in ("finished_at", "stopped_at", "halted_at", "started_at", "at"):
        if rec.get(k):
            return str(rec[k])
    return ""


def run_age(rec: Dict) -> Dict:
    """카드 한 줄 재료 — {at: 'MM-DD HH:MM KST', stale: bool, since: 'MM-DD HH:MM KST'}. 시각을 모르면 at ''."""
    t = _parse(run_at(rec))
    if not t:
        return {"at": "", "stale": False, "since": ""}
    b = build_since()
    s = _parse(b.get("since")) if b else None
    return {"at": t.astimezone(_KST).strftime("%m-%d %H:%M KST"), "stale": bool(s and t < s),
            "since": s.astimezone(_KST).strftime("%m-%d %H:%M KST") if s else ""}


def _skip_kind(raw: str) -> str:
    """건너뜀 사유를 묶는 열쇠 — 숫자·따옴표 속 값만 지운 원문(같은 꼴끼리 묶인다). 뜻을 지어내지 않는다."""
    import re
    t = re.sub(r"[0-9][0-9,\.]*", "#", str(raw or ""))               # 12-08 오후 13: 「」 안(판매 상태 값 등)은 가리지 않는다 — 그게 사유다
    return re.sub(r"\s+", " ", t).strip()[:90] or "사유 기록 없음"


def run_skips(rec: Dict, cap: int = 20) -> Dict:
    """감독 12-08 후속 3 — 실행 기록에서 **건너뛴 줄마다 사유 원문**. {n, rows[{name, channel_no, raw}], more, groups[{why, n}]}.
    전에는 카드에 「건너뜀 2」 숫자만 있고 왜 건너뛰었는지는 기록(JSON)에만 있었다. 원문 그대로 — 요약·추측 없음."""
    done = [d for d in (rec or {}).get("done") or [] if isinstance(d, dict) and (d.get("skipped") or _old_hold(d))]
    groups: Dict[str, int] = {}
    for d in done:
        k = _skip_kind(_reword(d.get("raw")))
        groups[k] = groups.get(k, 0) + 1
    rows = [{"name": str(d.get("name") or "")[:80], "channel_no": str(d.get("channel_no") or d.get("vid") or d.get("origin_no") or ""),
             "raw": _reword(d.get("raw")) or "사유 기록 없음"} for d in done[:cap]]
    return {"n": len(done), "rows": rows, "more": max(0, len(done) - cap),
            "groups": [{"why": k, "n": v} for k, v in sorted(groups.items(), key=lambda kv: -kv[1])]}


_OLD_HOLD = None


def _old_hold(d: Dict) -> str:
    """12-08 밤 전 기록 — 판매 상태(품절 등) 때문에 **보내지도 않은** 줄을 「실패」로 적던 꼴이면 그 상태 값, 아니면 ""(업로더 문구로만 알아본다)."""
    global _OLD_HOLD
    if d.get("ok") or d.get("skipped"):
        return ""
    if _OLD_HOLD is None:
        import re
        _OLD_HOLD = re.compile(r"판매 상태가 「([A-Z_]+|미상)」라 수정 요청을 보내지 않았어요")
    m = _OLD_HOLD.search(str(d.get("raw") or ""))
    return m.group(1) if m else ""


def _reword(raw) -> str:
    """옛 기록의 앱 문구 고쳐 읽기 — 품절이라 수정을 못 보낸 줄을 「다른 손이 바꿈」·「실패」로 적던 것(12-08 전). 네이버 원문은 건드리지 않는다."""
    try:
        from src.services.ss_ship_switch import reword_status_skip, status_skip_text
        st = _old_hold({"raw": raw})
        if st:
            return status_skip_text(st) + " (기록 당시엔 「실패」로 셌어요 — 보내지 않은 줄)"
        return reword_status_skip(str(raw or ""))
    except Exception:                                              # noqa: BLE001
        return str(raw or "")


def run_fails(rec: Dict, cap: int = 30) -> Dict:
    """감독 12-08 오후 8 — 실행 기록에서 **실패한 줄마다** 이름·번호·네이버 응답 원문. {n, rows[{name, channel_no, raw, note}], more}.
    값 올려 켜기는 두 단계(값 바꾸기 → 판매 재개)라 어느 단계에서 막혔고 값이 어떻게 남았는지를 `note`로 붙인다(기록에 있는 것만)."""
    done = [d for d in (rec or {}).get("done") or [] if isinstance(d, dict) and not d.get("ok") and not _old_hold(d)]
    rows = []
    for d in done[:cap]:
        raw = str(d.get("raw") or "") or "응답 기록 없음"
        note = ""
        if raw.startswith("가격 바꾸기 실패"):
            note = "값 바꾸기 단계에서 거부 — 값·판매 상태 그대로(판매 재개는 시도 안 함)"
        elif raw.startswith("판매 재개 실패"):
            note = "판매 재개 단계에서 거부 — 올린 값은 " + ("원래대로 되돌림" if d.get("price_restored") else "되돌리지 못함(확인 필요)")
        rows.append({"name": str(d.get("name") or "")[:80], "channel_no": str(d.get("channel_no") or d.get("vid") or d.get("origin_no") or ""),
                     "raw": raw, "note": note})
    return {"n": len(done), "rows": rows, "more": max(0, len(done) - cap)}
