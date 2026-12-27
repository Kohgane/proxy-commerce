"""src/db/image_translate_queue_pg.py — D3-8 이미지 번역 자동 큐(장 단위) + 전역 작은 상태.

PG가 켜져 있으면 `image_translate_queue`·`app_state`(schema_stage14), 아니면 **인메모리**(개발·테스트).
리스는 SKIP LOCKED — 워커가 여럿이어도 같은 장을 두 번 잡지 않는다(두 번 잡으면 두 번 청구된다).
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timezone

from src.db import pg

_LOCK = threading.Lock()
_MEM_Q: list = []
_MEM_STATE: dict = {}
_SEQ = [0]


def _enabled() -> bool:
    try:
        return bool(pg.pg_enabled())
    except Exception:
        return False


def _now():
    return datetime.now(timezone.utc)


def reset_for_tests() -> None:
    with _LOCK:
        _MEM_Q.clear()
        _MEM_STATE.clear()
        _SEQ[0] = 0


# ── 큐 ───────────────────────────────────────────────────────────────────────

def enqueue(user_id: str, item_id: str, pages) -> int:
    """`pages=[(kind, idx)]` — 이미 있는 장(같은 상품·종류·번호)은 건너뛴다. 새로 넣은 장 수."""
    pages = [(str(k), int(i)) for k, i in pages]
    if not _enabled():
        n = 0
        with _LOCK:
            have = {(r["item_id"], r["kind"], r["idx"]) for r in _MEM_Q}
            for k, i in pages:
                if (str(item_id), k, i) in have:
                    continue
                _SEQ[0] += 1
                _MEM_Q.append({"id": _SEQ[0], "user_id": str(user_id), "item_id": str(item_id), "kind": k,
                               "idx": i, "status": "queued", "reason": "", "attempts": 0,
                               "created_at": _now(), "started_at": None, "finished_at": None})
                n += 1
        return n
    n = 0
    with pg.tx() as cur:
        for k, i in pages:
            cur.execute("INSERT INTO image_translate_queue (user_id, item_id, kind, idx) VALUES (%s,%s,%s,%s) "
                        "ON CONFLICT (item_id, kind, idx) DO NOTHING", (str(user_id), str(item_id), k, i))
            n += cur.rowcount or 0
    return n


def lease_next(stale_seconds: int = 300):
    """다음 장 하나를 `running`으로 잡는다(오래 멈춘 running은 다시 잡는다). 없으면 None."""
    if not _enabled():
        with _LOCK:
            for r in _MEM_Q:
                stale = (r["status"] == "running" and r["started_at"]
                         and (_now() - r["started_at"]).total_seconds() > stale_seconds)
                if r["status"] == "queued" or stale:
                    r.update(status="running", started_at=_now(), attempts=r["attempts"] + 1)
                    return dict(r)
        return None
    with pg.tx() as cur:
        cur.execute(
            "UPDATE image_translate_queue SET status='running', started_at=now(), attempts=attempts+1 "
            "WHERE id = (SELECT id FROM image_translate_queue WHERE status='queued' "
            "  OR (status='running' AND started_at < now() - (%s || ' seconds')::interval) "
            "  ORDER BY id FOR UPDATE SKIP LOCKED LIMIT 1) "
            "RETURNING id, user_id, item_id, kind, idx, attempts", (int(stale_seconds),))
        r = cur.fetchone()
    if not r:
        return None
    return {"id": r[0], "user_id": r[1], "item_id": r[2], "kind": r[3], "idx": int(r[4]), "attempts": int(r[5])}


def requeue(job_id) -> None:
    """상한·일시정지로 **보내지 않은** 장을 대기로 되돌린다(시작하지 않았으니 시도 수도 되돌림)."""
    if not _enabled():
        with _LOCK:
            for r in _MEM_Q:
                if r["id"] == job_id:
                    r.update(status="queued", started_at=None, attempts=max(0, r["attempts"] - 1))
        return
    with pg.tx() as cur:
        cur.execute("UPDATE image_translate_queue SET status='queued', started_at=NULL, "
                    "attempts=GREATEST(attempts-1,0) WHERE id=%s", (job_id,))


def finish(job_id, status: str, reason: str = "") -> None:
    if not _enabled():
        with _LOCK:
            for r in _MEM_Q:
                if r["id"] == job_id:
                    r.update(status=status, reason=str(reason or "")[:300], finished_at=_now())
        return
    with pg.tx() as cur:
        cur.execute("UPDATE image_translate_queue SET status=%s, reason=%s, finished_at=now() WHERE id=%s",
                    (status, str(reason or "")[:300], job_id))


def retry_failed(item_id: str) -> int:
    """M5 후속 「다시 번역」: 그 상품의 실패한 장을 다시 대기로(같은 장은 하나뿐 — 새 줄을 만들지 않는다). 돌린 장 수."""
    if not _enabled():
        n = 0
        with _LOCK:
            for r in _MEM_Q:
                if r["item_id"] == str(item_id) and r["status"] == "failed":
                    r.update(status="queued", reason="", started_at=None, finished_at=None)
                    n += 1
        return n
    with pg.tx() as cur:
        cur.execute("UPDATE image_translate_queue SET status='queued', reason='', started_at=NULL, finished_at=NULL "
                    "WHERE item_id=%s AND status='failed'", (str(item_id),))
        return int(cur.rowcount or 0)


def requeue_pages(item_id: str, pages) -> int:
    """Y9: 이미 끝난(완료·실패·건너뜀) 장을 **그 장만** 다시 대기로 — 옛 D3 결과를 텐센트 본선으로 다시 돌릴 때. 돌린 장 수.
    대기·진행 중인 장은 건드리지 않는다(같은 장을 두 번 보내 두 번 청구되지 않게)."""
    want = {(str(k), int(i)) for k, i in pages or []}
    if not want:
        return 0
    if not _enabled():
        n = 0
        with _LOCK:
            for r in _MEM_Q:
                if r["item_id"] == str(item_id) and (r["kind"], int(r["idx"])) in want and r["status"] not in ("queued", "running"):
                    r.update(status="queued", reason="", started_at=None, finished_at=None)
                    n += 1
        return n
    n = 0
    with pg.tx() as cur:
        for k, i in want:
            cur.execute("UPDATE image_translate_queue SET status='queued', reason='', started_at=NULL, finished_at=NULL "
                        "WHERE item_id=%s AND kind=%s AND idx=%s AND status NOT IN ('queued','running')", (str(item_id), k, i))
            n += int(cur.rowcount or 0)
    return n


def counts(item_id: str = "") -> dict:
    """`{queued, running, done, failed, skipped}` — 상품 하나 또는 전체."""
    out = {"queued": 0, "running": 0, "done": 0, "failed": 0, "skipped": 0}
    if not _enabled():
        with _LOCK:
            for r in _MEM_Q:
                if item_id and r["item_id"] != str(item_id):
                    continue
                out[r["status"]] = out.get(r["status"], 0) + 1
        return out
    with pg.query() as cur:
        if item_id:
            cur.execute("SELECT status, count(*) FROM image_translate_queue WHERE item_id=%s GROUP BY 1", (str(item_id),))
        else:
            cur.execute("SELECT status, count(*) FROM image_translate_queue GROUP BY 1")
        for st, n in cur.fetchall():
            out[st] = int(n)
    return out


def recent_seconds_per_page(limit: int = 20) -> float:
    """V42-1: 최근 끝난 장의 평균 처리 시간(초 · 리스 잡힌 때→끝난 때). 기록 없으면 0."""
    if not _enabled():
        return 0.0
    with pg.query() as cur:
        cur.execute("SELECT avg(extract(epoch from (finished_at - started_at))) FROM ("
                    "  SELECT started_at, finished_at FROM image_translate_queue"
                    "  WHERE finished_at IS NOT NULL AND started_at IS NOT NULL ORDER BY finished_at DESC LIMIT %s) t", (int(limit),))
        row = cur.fetchone()
    return float(row[0] or 0) if row else 0.0


def started_since(since) -> int:
    """`since` 이후 **시작한** 장 수(실패·재시도 포함 — 시작할 때마다 센다: 시도 수 합)."""
    if not _enabled():
        with _LOCK:
            return sum(r["attempts"] for r in _MEM_Q if r["started_at"] and r["started_at"] >= since)
    with pg.query() as cur:
        cur.execute("SELECT coalesce(sum(attempts),0) FROM image_translate_queue WHERE started_at >= %s", (since,))
        return int(cur.fetchone()[0])


#: Y4(오너 2026-10-04): **글자 없는 사진은 실패가 아니다** — 원본을 그대로 쓰면 된다. 예전 기록(`failed`)도 세지 않는다.
#: Y11-C(오너 2026-10-14): **텐센트 `PictureWithoutText`만** 글자 없는 사진이다. D3 「그릴 줄이 없습니다」는 글자가 있어도 났다
#:   (VRSUK 상세 4번 쿠폰 사진 — 다시 보내니 텐센트 상자 34개) → 「번역 실패 — 원문」으로 둔다.
NO_TEXT_MARKERS = ("无文本", "PictureWithoutText")


#: 차단기가 **진짜 실패로 세지 않는** 사유 — 글자 없는 사진(PWT) + 옛 D3 「그릴 줄 없음」(Y4 오너 결정은 그대로: 큐를 멈추지 않는다).
#:   화면 분류(「글자 없는 사진」)는 `is_no_text`(PWT만), 차단기는 `is_benign` — 둘을 나눴다(Y11-C).
BENIGN_MARKERS = NO_TEXT_MARKERS + ("그릴 줄이 없습니다",)


def is_no_text(reason) -> bool:
    r = str(reason or "")
    return any(m in r for m in NO_TEXT_MARKERS)


def is_benign(reason) -> bool:
    r = str(reason or "")
    return any(m in r for m in BENIGN_MARKERS)


def failed_since(since) -> int:
    """차단기가 세는 **진짜 실패** 수(글자 없는 사진 제외)."""
    if not _enabled():
        with _LOCK:
            return sum(1 for r in _MEM_Q if r["status"] == "failed" and r["finished_at"] and r["finished_at"] >= since
                       and not is_benign(r.get("reason")))
    with pg.query() as cur:
        cur.execute("SELECT count(*) FROM image_translate_queue WHERE status='failed' AND finished_at >= %s "
                    "AND coalesce(reason,'') NOT LIKE %s AND coalesce(reason,'') NOT LIKE %s",
                    (since, "%그릴 줄이 없습니다%", "%无文本%"))
        return int(cur.fetchone()[0])


def failure_breakdown(since) -> list:
    """Y4: 실패 사유 분포 `[(사유, 건수, 차단기 제외?)]` — 진단·보고용(글자 없는 사진·옛 D3 「그릴 줄 없음」 = 제외)."""
    if not _enabled():
        with _LOCK:
            rows = {}
            for r in _MEM_Q:
                if r["status"] == "failed" and r["finished_at"] and r["finished_at"] >= since:
                    k = str(r.get("reason") or "")[:80]
                    rows[k] = rows.get(k, 0) + 1
        return sorted(((k, n, is_benign(k)) for k, n in rows.items()), key=lambda x: -x[1])
    with pg.query() as cur:
        cur.execute("SELECT left(coalesce(reason,''),80), count(*) FROM image_translate_queue "
                    "WHERE status='failed' AND finished_at >= %s GROUP BY 1 ORDER BY 2 DESC", (since,))
        return [(r[0], int(r[1]), is_benign(r[0])) for r in cur.fetchall()]


def labeled_pages(limit: int = 60) -> list:
    """Z3-2: 텐센트가 이미 판정한 장 — `[(user_id, item_id, kind, idx, has_text)]`.
    done = 글자 있었음(번역됨) · 「그릴 줄 없음/无文本」 = 글자 없었음. OCR 사전판정 정확도를 **운영 라벨로** 재는 재료."""
    out = []
    if not _enabled():
        with _LOCK:
            for r in _MEM_Q:
                reason = str(r.get("reason") or "")
                if "로컬 판정" in reason or "OCR 판정" in reason:
                    continue
                if r["status"] == "done":
                    out.append((r["user_id"], r["item_id"], r["kind"], int(r["idx"]), True))
                elif is_no_text(reason):
                    out.append((r["user_id"], r["item_id"], r["kind"], int(r["idx"]), False))
        return out[:limit]
    with pg.query() as cur:
        # Y11-C: 「글자 없음」 라벨은 텐센트 PWT만 — 옛 D3 「그릴 줄 없음」은 글자가 있어도 났다(라벨로 쓰면 OCR 정확도가 거짓이 된다)
        cur.execute("SELECT user_id, item_id, kind, idx, status, coalesce(reason,'') FROM image_translate_queue "
                    "WHERE status='done' OR reason LIKE %s OR reason LIKE %s "
                    "ORDER BY finished_at DESC NULLS LAST LIMIT %s",
                    ("%无文本%", "%PictureWithoutText%", int(limit)))
        for uid, iid, kind, idx, st, reason in cur.fetchall():
            if "로컬 판정" in reason or "OCR 판정" in reason:
                continue                                   # 우리 판정으로 건너뛴 장은 라벨이 아니다(순환)
            out.append((uid, iid, kind, int(idx), st == "done"))
    return out


# ── 전역 작은 상태 ────────────────────────────────────────────────────────────

# ── 읽기 묶음(감독 12-09 아침 1·3) ──────────────────────────────────────────
# 한 화면을 그리는 동안 같은 칸을 여러 번 읽는다(판매 재개 화면 1회 = 상태 읽기 약 70번 · 서로 다른 칸은 26개 — 12-09 실측).
# 칸마다 DB 왕복 1번이라 화면이 8초가 됐다. `with read_scope():` 안에서는 칸마다 **한 번만** 읽고(글자째 보관),
# 그 뒤 읽기는 보관한 글자를 다시 풀어 준다(부르는 쪽이 받은 값을 고쳐 써도 다음 읽기에 번지지 않게 매번 새 객체).
# `prefetch`로 칸 이름들을 주면 처음에 **한 번의 조회로** 다 가져온다. 묶음 안에서 쓴 칸은 보관분을 버린다.
import contextlib as _contextlib
import contextvars as _contextvars

_READ_SCOPE = _contextvars.ContextVar("kgp_state_read_scope", default=None)
READ_SCOPE_STATS = {"hit": 0, "miss": 0, "prefetch": 0}           # 진단용(프로세스 누적)


def _fetch_text(key: str) -> str:
    if not _enabled():
        with _LOCK:
            return json.dumps(_MEM_STATE.get(key) or {}, ensure_ascii=False, default=str)
    with pg.query() as cur:
        cur.execute("SELECT value::text FROM app_state WHERE key=%s", (key,))
        r = cur.fetchone()
    return (r[0] if r and r[0] else "{}")


def _fetch_many_text(keys) -> dict:
    keys = [str(k) for k in keys or [] if k]
    if not keys:
        return {}
    if not _enabled():
        with _LOCK:
            return {k: json.dumps(_MEM_STATE.get(k) or {}, ensure_ascii=False, default=str) for k in keys}
    with pg.query() as cur:
        cur.execute("SELECT key, value::text FROM app_state WHERE key = ANY(%s)", (keys,))
        got = {str(r[0]): (r[1] or "{}") for r in cur.fetchall()}
    return {k: got.get(k, "{}") for k in keys}                    # 없는 칸도 「비어 있음」으로 보관 — 다시 묻지 않는다


@_contextlib.contextmanager
def read_scope(prefetch=None):
    """이 안의 `state_get`은 칸마다 DB를 한 번만 읽는다. 이미 바깥 묶음이 있으면 그 묶음을 그대로 쓴다(겹쳐도 하나)."""
    outer = _READ_SCOPE.get()
    if outer is not None:
        if prefetch:
            need = [k for k in prefetch if k not in outer]
            if need:
                outer.update(_fetch_many_text(need))
                READ_SCOPE_STATS["prefetch"] += len(need)
        yield outer
        return
    cache: dict = {}
    if prefetch:
        try:
            cache.update(_fetch_many_text(prefetch))
            READ_SCOPE_STATS["prefetch"] += len(cache)
        except Exception:                                          # noqa: BLE001 — 미리 읽기 실패는 하나씩 읽기로 넘어간다
            cache.clear()
    token = _READ_SCOPE.set(cache)
    try:
        yield cache
    finally:
        _READ_SCOPE.reset(token)


def _scope_drop(key: str) -> None:
    c = _READ_SCOPE.get()
    if c is not None:
        c.pop(key, None)


def state_get_fresh(key: str) -> dict:
    """외부 호출 사이 다른 요청이 바꾼 상태를 다시 읽는다."""
    _scope_drop(key)
    return state_get(key)


def state_get(key: str) -> dict:
    c = _READ_SCOPE.get()
    if c is not None:
        t = c.get(key)
        if t is None:
            t = c[key] = _fetch_text(key)
            READ_SCOPE_STATS["miss"] += 1
        else:
            READ_SCOPE_STATS["hit"] += 1
        v = json.loads(t) if t else {}
        return v if isinstance(v, dict) else {}
    if not _enabled():
        with _LOCK:
            return dict(_MEM_STATE.get(key) or {})
    with pg.query() as cur:
        cur.execute("SELECT value FROM app_state WHERE key=%s", (key,))
        r = cur.fetchone()
    v = r[0] if r else {}
    return v if isinstance(v, dict) else (json.loads(v) if v else {})


def state_set(key: str, value: dict) -> None:
    _scope_drop(key)
    if not _enabled():
        with _LOCK:
            _MEM_STATE[key] = dict(value or {})
        return
    with pg.tx() as cur:
        cur.execute("INSERT INTO app_state (key, value, updated_at) VALUES (%s, %s::jsonb, now()) "
                    "ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=now()",
                    (key, json.dumps(value or {}, ensure_ascii=False)))


def state_update(key: str, fn) -> dict:
    """`fn(현재 값) → 새 값`을 **한 번에** — 읽고-덧쓰기 사이에 다른 인스턴스·스레드가 끼어 줄이 사라지지 않게(순찰 57).
    PG면 행을 `FOR UPDATE`로 잡은 트랜잭션 안에서, 아니면 잠금 안에서. 새 값을 돌려준다. `fn`은 짧게(잠금을 잡고 있다)."""
    _scope_drop(key)
    if not _enabled():
        with _LOCK:
            new = dict(fn(dict(_MEM_STATE.get(key) or {})) or {})
            _MEM_STATE[key] = new
            return dict(new)
    with pg.tx() as cur:
        return state_update_in_tx(cur, key, fn)


def state_update_in_tx(cur, key: str, fn) -> dict:
    """Apply a state change as part of the caller's PostgreSQL transaction."""
    _scope_drop(key)
    cur.execute("INSERT INTO app_state (key, value, updated_at) VALUES (%s, '{}'::jsonb, now()) ON CONFLICT (key) DO NOTHING",
                (key,))
    cur.execute("SELECT value FROM app_state WHERE key=%s FOR UPDATE", (key,))
    r = cur.fetchone()
    v = r[0] if r else {}
    v = v if isinstance(v, dict) else (json.loads(v) if v else {})
    new = dict(fn(v) or {})
    cur.execute("UPDATE app_state SET value=%s::jsonb, updated_at=now() WHERE key=%s",
                (json.dumps(new, ensure_ascii=False), key))
    return new


def state_incr(key: str, by: int = 1) -> int:
    """`value.n`을 원자적으로 `by` 올리고 올린 뒤 값을 돌려준다(인스턴스·재시작을 넘어 이어지는 카운터)."""
    _scope_drop(key)
    if not _enabled():
        with _LOCK:
            cur = dict(_MEM_STATE.get(key) or {})
            cur["n"] = int(cur.get("n") or 0) + int(by)
            _MEM_STATE[key] = cur
            return cur["n"]
    with pg.tx() as cur:
        cur.execute("INSERT INTO app_state (key, value, updated_at) VALUES (%s, jsonb_build_object('n', %s::bigint), now()) "
                    "ON CONFLICT (key) DO UPDATE SET value = jsonb_set(app_state.value, '{n}', "
                    "to_jsonb(COALESCE((app_state.value->>'n')::bigint, 0) + %s::bigint)), updated_at = now() "
                    "RETURNING (value->>'n')::bigint", (key, int(by), int(by)))
        return int(cur.fetchone()[0])


def state_scan(prefix: str, *, field: str = "", equals: str = "", limit: int = 200) -> list:
    """`prefix`로 시작하는 `(key, value)` — `field`를 주면 그 값이 `equals`인 것만. 재시작 회수(`restart_recovery`)가 쓴다."""
    if not _enabled():
        with _LOCK:
            rows = [(k, dict(v or {})) for k, v in _MEM_STATE.items() if k.startswith(prefix)]
        return [(k, v) for k, v in rows if not field or str(v.get(field) or "") == equals][:limit]
    sql, args = "SELECT key, value FROM app_state WHERE key LIKE %s", [prefix.replace("%", r"\%").replace("_", r"\_") + "%"]
    if field:
        sql, args = sql + " AND value->>%s = %s", args + [field, equals]
    with pg.query() as cur:
        cur.execute(sql + " ORDER BY updated_at LIMIT %s", (*args, int(limit)))
        rows = cur.fetchall()
    return [(k, v if isinstance(v, dict) else (json.loads(v) if v else {})) for k, v in rows]


def state_delete(key: str) -> None:
    _scope_drop(key)
    if not _enabled():
        with _LOCK:
            _MEM_STATE.pop(key, None)
        return
    with pg.tx() as cur:
        cur.execute("DELETE FROM app_state WHERE key=%s", (key,))


def take_start(day_key: str, cap: int) -> tuple:
    """오늘 시작 수를 **상한 아래일 때만** 1 올린다(원자적) — `(took, count_after)`.

    워커가 여럿이어도 상한을 넘겨 시작하지 않는다. 실패·재시도도 시작할 때마다 센다(오너 기준).
    """
    cap = int(cap)
    if not _enabled():
        with _LOCK:
            v = dict(_MEM_STATE.get(day_key) or {})
            n = int(v.get("n") or 0)
            if n >= cap:
                return False, n
            v["n"] = n + 1
            _MEM_STATE[day_key] = v
            return True, n + 1
    with pg.tx() as cur:
        cur.execute("INSERT INTO app_state (key, value) VALUES (%s, '{\"n\":0}'::jsonb) ON CONFLICT (key) DO NOTHING",
                    (day_key,))
        cur.execute("UPDATE app_state SET value=jsonb_set(value, '{n}', to_jsonb(coalesce((value->>'n')::int,0)+1)), "
                    "updated_at=now() WHERE key=%s AND coalesce((value->>'n')::int,0) < %s "
                    "RETURNING (value->>'n')::int", (day_key, cap))
        r = cur.fetchone()
        if r:
            return True, int(r[0])
        cur.execute("SELECT coalesce((value->>'n')::int,0) FROM app_state WHERE key=%s", (day_key,))
        r2 = cur.fetchone()
    return False, int(r2[0]) if r2 else 0


def day_count(day_key: str) -> int:
    return int(state_get(day_key).get("n") or 0)
