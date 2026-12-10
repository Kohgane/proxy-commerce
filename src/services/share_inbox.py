"""감독 12-09 아침 6 — 공유 수집을 **1초 안에 받고**, 상품 내용은 뒤에서 읽는다.

배경(운영 실측 · 아마존 공유 10건): 서버가 상품 화면을 읽고 번역해 저장하는 데 8~13초. 그동안 공유 확장은 「담는 중…」만 보였다
— 오너 「느리고 됐는지 모르겠다」. 이제 서버는 공유 글을 **받아 적고 바로 답한다**. 읽기·저장은 뒤에서 하고, 결과는 앱 목록과 푸시로 알린다.

- 받아 적기(`accept`): DB 칸(`share:inbox`)에 한 줄 — 커밋된 뒤에만 「받았어요」라고 답한다(받지도 않고 받았다고 하지 않는다).
- 뒤에서 담기(`kick` → `process`): 예전과 **같은 수집 코어**(`share_collect_core`)를 그대로 부른다 — 판단을 두 벌로 만들지 않는다.
- 서버가 다시 뜨면: 주기 일(`sweep`)이 아직 안 끝난 줄을 이어서 담는다(받은 공유가 조용히 사라지지 않게).
- 결과: 줄에 상태(queued → running → done/failed) · 걸린 ms · 담긴 상품 번호 또는 실패 사유. 끝나면 공유 글 원문·화면 값은 지운다.
- 목록 화면은 이 줄을 읽어 「담는 중 n건」·「담지 못한 n건(사유)」을 보인다.
"""
from __future__ import annotations

import logging
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

KEY = "share:inbox"
KEEP = 200                                                       # 완료 이력 정리 기준; 미완 작업은 이 수를 넘어도 보존
RAW_MAX = 4000                                                    # 공유 글 원문은 이만큼만(상품 공유 글은 수백 자)
PAGE_MAX = 120_000                                                # 폰이 읽어 넘긴 화면 값(JSON-LD 포함) 상한
STALE_SEC = 90                                                    # 이보다 오래 「담는 중」이면 죽은 것으로 보고 주기 일이 이어서 담는다
SHOW_PENDING_SEC = 900                                            # 화면에 「담는 중」으로 보이는 시간(그 뒤엔 실패로 바꾼다)
SHOW_FAILED_SEC = 86400


def _st():
    from src.db import image_translate_queue_pg as st
    return st


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _age(iso: str) -> float:
    try:
        d = datetime.fromisoformat(str(iso or "").replace("Z", "+00:00"))
    except ValueError:
        return 1e9
    d = d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - d).total_seconds()


def enabled() -> bool:
    import os
    return os.getenv("SHARE_FAST_ACCEPT", "1") != "0"


def accept(*, seller_id: str, seller_ids, raw: str, url: str, final_url: str = "", page: Optional[dict] = None,
           source: str = "share") -> Dict:
    """공유 한 건을 받아 적는다(커밋까지). 돌려주는 줄의 `id`로 뒤에서 담는다."""
    import json
    pg_ = dict(page or {})
    if len(json.dumps(pg_, ensure_ascii=False)) > PAGE_MAX:       # 너무 크면 긴 칸(JSON-LD)부터 버린다 — 값·통화·제목·사진은 남긴다
        pg_.pop("jsonld", None)
    row = {"id": uuid.uuid4().hex[:16], "at": _now(), "state": "queued", "seller_id": str(seller_id or ""),
           "seller_ids": sorted(str(x) for x in (seller_ids or []) if x), "raw": str(raw or "")[:RAW_MAX], "url": str(url or "")[:1000],
           "final_url": str(final_url or "")[:1000], "page": pg_, "source": str(source or "share")[:20]}

    def _add(cur: Dict) -> Dict:
        rows = dict(cur.get("rows") or {})
        rows[row["id"]] = row
        if len(rows) > KEEP:
            # KEEP bounds retained history, not accepted work. Never evict an
            # unfinished (or unrecognised) state: sweep must still find it.
            finished = [k for k, r in rows.items()
                        if isinstance(r, dict) and r.get("state") in ("done", "failed")]
            for k in sorted(finished, key=lambda k: str(rows[k].get("at") or ""))[: len(rows) - KEEP]:
                rows.pop(k, None)
        return {"rows": rows}
    _st().state_update(KEY, _add)
    return row


def get(job_id: str) -> Dict:
    return dict(((_st().state_get(KEY) or {}).get("rows") or {}).get(str(job_id)) or {})


def _patch(job_id: str, **fields) -> Dict:
    out: Dict = {}

    def _upd(cur: Dict) -> Dict:
        rows = dict(cur.get("rows") or {})
        r = dict(rows.get(job_id) or {})
        if r:
            r.update(fields)
            rows[job_id] = r
            out.update(r)
        return {"rows": rows}
    _st().state_update(KEY, _upd)
    return out


def _claim(job_id: str) -> Dict:
    """이 줄을 내가 담겠다고 잡는다 — 이미 다른 스레드가 잡았거나 끝났으면 {}(같은 공유를 두 번 담지 않는다)."""
    got: Dict = {}

    def _upd(cur: Dict) -> Dict:
        rows = dict(cur.get("rows") or {})
        r = dict(rows.get(job_id) or {})
        if r and (r.get("state") == "queued" or (r.get("state") == "running" and _age(r.get("started_at")) > STALE_SEC)):
            r.update(state="running", started_at=_now(), tries=int(r.get("tries") or 0) + 1)
            rows[job_id] = r
            got.update(r)
        return {"rows": rows}
    _st().state_update(KEY, _upd)
    return got


def process(job_id: str) -> Dict:
    """줄 하나를 담는다(예전과 같은 수집 코어). 결과를 줄에 적고 푸시로 알린다. 돌려주는 값 = 끝난 줄."""
    job = _claim(job_id)
    if not job:
        return {}
    t0 = time.perf_counter()
    out: Dict = {}
    try:
        from src.api.extension_api import share_collect_core
        out, _res = share_collect_core(job.get("raw") or "", url=job.get("url") or "", seller_id=job.get("seller_id") or "",
                                       seller_ids=set(job.get("seller_ids") or []), final_url=job.get("final_url") or "",
                                       source=job.get("source") or "share", **({"page": job["page"]} if job.get("page") else {}))
    except Exception as exc:                                       # noqa: BLE001 — 실패도 줄에 남긴다(조용히 사라지지 않게)
        logger.warning("[공유 받은 줄] %s 담기 예외: %s: %s", job_id, type(exc).__name__, str(exc)[:200])
        out = {"ok": False, "error": "담는 중 서버 오류가 났어요 — 다시 공유해 주세요."}
    ms = int((time.perf_counter() - t0) * 1000)
    ok = bool(out.get("ok"))
    done = _patch(job_id, state="done" if ok else "failed", finished_at=_now(), ms=ms, item_id=str(out.get("item_id") or ""),
                  title=str(out.get("title") or "")[:120], dup=bool(out.get("duplicate")), partial=bool(out.get("partial")),
                  error="" if ok else str(out.get("error") or "담지 못했어요")[:300],
                  raw="", page={}, final_url="")                 # 끝난 줄엔 공유 글 원문·화면 값을 남기지 않는다
    try:
        from src.seller_console.help_settings import record_share_arrival
        record_share_arrival({"at": done.get("finished_at"), "method": "BG", "authed": True, "route": "앱 공유(뒤에서 담기)",
                              "stage": "saved" if ok else "collect", "reason": ("" if ok else done.get("error", "")[:80]) or f"{ms}ms"})
    except Exception:                                              # noqa: BLE001
        pass
    try:
        from src.notifications.apns import notify
        if ok:
            notify(job.get("seller_id") or "", "이미 담은 상품이에요" if out.get("duplicate") else "담았어요",
                   str(out.get("title") or "상품을 목록에 넣었어요")[:80], f"/seller/m/item/{out.get('item_id')}" if out.get("item_id") else "/seller/collect/history")
        else:
            notify(job.get("seller_id") or "", "담지 못했어요", str(done.get("error") or "")[:120], "/seller/collect/history")
    except Exception as exc:                                       # noqa: BLE001 — 푸시 실패가 결과를 바꾸지 않는다
        logger.warning("[공유 받은 줄] 푸시 실패: %s", type(exc).__name__)
    return done


def _work(job_id: str) -> None:
    try:
        from src.db import pg
        with pg.job_conn():
            process(job_id)
    except Exception as exc:                                       # noqa: BLE001
        logger.warning("[공유 받은 줄] %s 뒤에서 담기 실패: %s", job_id, type(exc).__name__)


def kick(job_id: str) -> bool:
    """받은 줄을 바로 뒤에서 담는다. 스레드를 못 띄우면 False(주기 일이 90초 뒤 이어서 담는다)."""
    try:
        threading.Thread(target=_work, args=(str(job_id),), name="share-inbox", daemon=True).start()
        return True
    except Exception as exc:                                       # noqa: BLE001
        logger.warning("[공유 받은 줄] 스레드 못 띄움: %s", type(exc).__name__)
        return False


def sweep(max_n: int = 5) -> Dict:
    """주기 일 — 받은 지 `STALE_SEC` 넘었는데 아직 안 끝난 줄(서버가 다시 떠서 스레드가 사라진 줄)을 이어서 담는다."""
    rows = dict((_st().state_get(KEY) or {}).get("rows") or {})
    todo = [k for k, r in rows.items() if (r.get("state") == "queued" and _age(r.get("at")) > STALE_SEC)
            or (r.get("state") == "running" and _age(r.get("started_at")) > STALE_SEC)]
    todo = sorted(todo, key=lambda k: str(rows[k].get("at") or ""))[:max_n]
    done = [process(k) for k in todo if int(rows[k].get("tries") or 0) < 3]
    gave_up = [k for k in todo if int(rows[k].get("tries") or 0) >= 3]
    for k in gave_up:
        _patch(k, state="failed", finished_at=_now(), error="세 번 시도했지만 담지 못했어요 — 다시 공유해 주세요.", raw="", page={}, final_url="")
    return {"picked": len(todo), "ok": sum(1 for d in done if d.get("state") == "done"),
            "failed": sum(1 for d in done if d.get("state") == "failed") + len(gave_up)}


def for_user(seller_ids) -> Dict:
    """목록 화면용 — 이 사람의 `{pending: [{id, host, at}], failed: [{id, host, error, at}], recent_done: n}`. 원문·화면 값은 싣지 않는다."""
    from urllib.parse import urlparse
    ids = {str(x) for x in (seller_ids or []) if x}
    rows = [r for r in dict((_st().state_get(KEY) or {}).get("rows") or {}).values()
            if isinstance(r, dict) and (ids & set(r.get("seller_ids") or [r.get("seller_id")]))]
    host = lambda r: (urlparse(str(r.get("url") or "")).hostname or "").replace("www.", "")
    pend = [{"id": r["id"], "host": host(r), "at": r.get("at")} for r in rows
            if r.get("state") in ("queued", "running") and _age(r.get("at")) <= SHOW_PENDING_SEC]
    fail = [{"id": r["id"], "host": host(r), "error": r.get("error") or "담지 못했어요", "at": r.get("finished_at") or r.get("at")} for r in rows
            if not r.get("dismissed") and (r.get("state") == "failed" and _age(r.get("finished_at") or r.get("at")) <= SHOW_FAILED_SEC
                                           or r.get("state") in ("queued", "running") and _age(r.get("at")) > SHOW_PENDING_SEC)]
    return {"pending": sorted(pend, key=lambda x: str(x["at"]), reverse=True), "failed": sorted(fail, key=lambda x: str(x["at"]), reverse=True)[:5],
            "recent_done": sum(1 for r in rows if r.get("state") == "done" and _age(r.get("finished_at")) <= 120)}


def dismiss(job_id: str, seller_ids) -> bool:
    """「담지 못한 줄」을 화면에서 치운다(자기 줄만)."""
    r = get(job_id)
    ids = {str(x) for x in (seller_ids or []) if x}
    if not r or not (ids & set(r.get("seller_ids") or [r.get("seller_id")])):
        return False
    _patch(job_id, dismissed=True)
    return True
