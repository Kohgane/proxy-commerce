"""오너 12-02 오후 감독 4 — 대표 사진 **직접** 바꾸기(수집 행이 없는 스스 상품 · 케이트맥레오드 「MELT WARNING」 안내 카드 줄).

12-02 `rep_pick`은 우리 수집 행의 사진 순서를 바꾸는 길이라 수집 행이 없는 줄(우리 수집기로 올리지 않은 상품)엔 닿지 않았다(0/15).
여기는 스스 원상품 자체:
  ① 원본 사진(공식몰 첫 상품 사진 · 블루호스트 손검수)을 **그대로** 받는다 — 바이트 변환 0. JPEG·PNG·GIF·BMP만(그 밖이면 안 보냄 ·
     바꾸면 픽셀이 바뀐다) · 짧은 변 500px 미만이면 안 보냄(감독 기준).
  ② 그 바이트를 네이버 이미지 서버에 올린다(`/v1/product-images/upload` · 등록과 같은 길).
  ③ 원상품의 `images.representativeImage.url`만 새 주소로(추가 사진 `optionalImages`는 그대로) · 옛 대표 사진 주소를 적어 둔다.
  ④ 다시 읽어 대표 사진이 새 주소인지 대조 — 다르면 실패.
  1건 먼저 · 같은 사유 연속 5건 멈춤 · 되돌리기 = 옛 대표 사진 주소로 · 전송은 오너 탭(두 번 누름).

켤 목록 규칙: 대표 사진이 상품이 아닌 줄(`rep_load` kind=bad)은 고치기 전까지 판매 재개 목록에서 「대표 사진 확인 필요」로 뺀다.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

BAD_KEY = "ss_rep:bad:{}"
PLAN_KEY = "ss_rep:plan:{}"
RUN_KEY = "ss_rep:run:{}"
DONE_KEY = "ss_rep:done:{}"
KIND = "ss_rep_photo"
MIN_SIDE = 500
MAX_BYTES = 10 * 1024 * 1024
FORMATS = {"JPEG": ("jpg", "image/jpeg"), "PNG": ("png", "image/png"), "GIF": ("gif", "image/gif"), "BMP": ("bmp", "image/bmp")}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _st():
    from src.db import image_translate_queue_pg as st
    return st


def _origin_index(store: str) -> Dict[str, str]:
    """채널 → 원상품 번호(출고지 전수 · 판매 재개 목록 · 판매중 마진 목록 어느 것이든)."""
    out: Dict[str, str] = {}
    try:
        from src.services import ss_address_audit as A
        cr = A.census_rows(store)
        for t in cr.get("rows") or []:
            if t.get("c") and t.get("o"):
                out[str(t["c"])] = str(t["o"])
    except Exception:                                              # noqa: BLE001
        pass
    for mod, fn in (("smartstore_relist", "plan"), ("ss_sale_margin", "plan")):
        try:
            m = __import__(f"src.services.{mod}", fromlist=[fn])
            for x in getattr(m, fn)(store).get("rows") or []:
                if x.get("channel_no") and x.get("origin_no"):
                    out.setdefault(str(x["channel_no"]), str(x["origin_no"]))
        except Exception:                                          # noqa: BLE001
            pass
    return out


def load(store: str, kind: str, rows: List[Dict]) -> Dict:
    """`rep_load` — kind=bad: `{channel_no, why}`(대표 사진이 상품이 아닌 줄 · 켤 목록에서 뺌) ·
    kind=fix: `{channel_no, url, why, name}`(바꿀 사진 · 원본 주소)."""
    if kind not in ("bad", "fix"):
        return {"ok": False, "why": "kind는 bad·fix만"}
    key = (BAD_KEY if kind == "bad" else PLAN_KEY).format(store)
    cur = dict((_st().state_get(key) or {}).get("rows") or {})
    oi = _origin_index(store) if kind == "fix" else {}
    n = 0
    for r in rows or []:
        c = str((r or {}).get("channel_no") or "").strip()
        if not c.isdigit():
            continue
        if kind == "bad":
            cur[c] = {"why": str(r.get("why") or "대표 사진이 상품이 아님")[:200], "at": _now()}
        else:
            u = str(r.get("url") or "").strip()
            if not u.startswith("http"):
                continue
            cur[c] = {"channel_no": c, "origin_no": oi.get(c, ""), "url": u[:600], "why": str(r.get("why") or "")[:200],
                      "name": str(r.get("name") or "")[:80], "at": _now()}
        n += 1
    _st().state_set(key, {"rows": cur, "at": _now()})
    return {"ok": True, "store": store, "kind": kind, "n": n, "total": len(cur)}


def bad_channels(store: str) -> Dict[str, Dict]:
    """켤 목록에서 뺄 줄 — 대표 사진이 상품이 아닌데 아직 안 고친 채널."""
    bad = dict((_st().state_get(BAD_KEY.format(store)) or {}).get("rows") or {})
    fixed = {d.get("channel_no") for d in done_rows(store) if not d.get("reverted")}
    return {c: v for c, v in bad.items() if c not in fixed}


def plan(store: str) -> Dict:
    return dict(_st().state_get(PLAN_KEY.format(store)) or {})


def done_rows(store: str) -> List[Dict]:
    return [d for d in (_st().state_get(DONE_KEY.format(store)) or {}).get("rows") or [] if isinstance(d, dict)]


def targets(store: str) -> List[Dict]:
    sent = {d.get("channel_no") for d in done_rows(store) if not d.get("reverted")}
    return [dict(v) for c, v in sorted((plan(store).get("rows") or {}).items()) if c not in sent and v.get("origin_no")]


def fetch_raw(url: str, *, get=None) -> Dict:
    """원본 그대로 받기 — `{ok, data, ext, ct, w, h, raw}`. 변환·축소 0(그 형식이 아니면 안 보냄)."""
    from src.collectors.image_norm import image_head
    if get is None:
        import requests
        from src.utils.safe_fetch import guarded
        get = lambda u: guarded(requests.get, u, timeout=25, headers={"User-Agent": "Mozilla/5.0", "Accept": "image/jpeg,image/png,image/gif;q=0.9,*/*;q=0.1"})  # noqa: E731
    try:
        r = get(url)
    except Exception as exc:                                       # noqa: BLE001
        return {"ok": False, "raw": f"원본 사진 받기 실패 — {type(exc).__name__}: {str(exc)[:160]}"}
    if getattr(r, "status_code", 0) >= 400:
        return {"ok": False, "raw": f"원본 사진 받기 실패 — HTTP {r.status_code}"}
    data = bytes(getattr(r, "content", b"") or b"")
    if not data or len(data) > MAX_BYTES:
        return {"ok": False, "raw": f"원본 사진 크기 {len(data):,}B — 비었거나 10MB 넘음(안 보냄)"}
    fmt, w, h = image_head(data)
    if fmt not in FORMATS:
        return {"ok": False, "raw": f"원본 형식 {fmt or '미상'} — 네이버가 받는 JPEG·PNG·GIF·BMP가 아니라 안 보냄(변환하면 픽셀이 바뀜)"}
    if min(w, h) < MIN_SIDE:
        return {"ok": False, "raw": f"원본 {w}×{h}px — 짧은 변 {MIN_SIDE}px 미만이라 안 보냄"}
    ext, ct = FORMATS[fmt]
    return {"ok": True, "data": data, "ext": ext, "ct": ct, "w": w, "h": h, "raw": ""}


def _set_rep(up, origin_no: str, url: str) -> Dict:
    """대표 사진 주소만 바꾸기(추가 사진 그대로) → `{ok, before, raw}`."""
    snap: Dict = {}

    def mutate(op):
        im = dict(op.get("images") or {})
        snap["before"] = str(((im.get("representativeImage") or {}).get("url")) or "")
        if snap["before"] == url:
            return None
        im["representativeImage"] = {"url": url}
        return {"images": im}
    r = up._modify_origin(origin_no, mutate)
    if r.get("unchanged"):
        return {"ok": True, "before": snap.get("before", ""), "raw": "이미 그 사진"}
    from src.uploaders import naver_tags as NT
    return NT.carry({"ok": bool(r.get("success")), "before": snap.get("before", ""),
                     "raw": "" if r.get("success") else str(r.get("error") or r.get("raw") or "")[:400]}, r)


def _read_rep(up, origin_no: str) -> str:
    cur = up._api_request("GET", f"/v2/products/origin-products/{origin_no}")
    op = (cur or {}).get("originProduct") if isinstance(cur, dict) else None
    return str(((((op or {}).get("images") or {}).get("representativeImage")) or {}).get("url") or "")


def _go_one(up, t: Dict, *, get=None) -> Dict:
    from src.collectors.image_norm import _make_part
    f = fetch_raw(t["url"], get=get)
    if not f.get("ok"):
        return {"ok": False, "raw": f["raw"]}
    part = _make_part(f["data"], f["ext"])
    if part is None:
        return {"ok": False, "raw": "사진 바이트와 형식이 안 맞아 안 보냄"}
    upr = up._upload_parts([part], nos=[1])
    if not upr.get("ok") or not upr.get("urls"):
        return {"ok": False, "raw": "네이버 이미지 서버 올리기 실패 — " + str(upr.get("reason") or "")[:300]}
    new = str(upr["urls"][0])
    sr = _set_rep(up, t["origin_no"], new)
    if not sr.get("ok"):
        return {"ok": False, "raw": "대표 사진 바꾸기 실패 — " + sr["raw"], "before_url": sr.get("before")}
    got = _read_rep(up, t["origin_no"])
    if got != new:
        return {"ok": False, "raw": f"다시 읽어 보니 대표 사진이 새 주소가 아니에요(지금 {got[-60:] or '빈칸'})", "before_url": sr.get("before"),
                "new_url": new}
    return {"ok": True, "raw": "", "before_url": sr.get("before"), "new_url": new, "size": f"{f['w']}×{f['h']}",
            **({"tags_dropped": sr["tags_dropped"]} if sr.get("tags_dropped") else {})}


def _revert_one(up, t: Dict) -> Dict:
    if not t.get("before_url"):
        return {"ok": False, "raw": "옛 대표 사진 주소 기록이 없어요"}
    sr = _set_rep(up, t["origin_no"], t["before_url"])
    if not sr.get("ok"):
        return {"ok": False, "raw": sr["raw"]}
    got = _read_rep(up, t["origin_no"])
    return {"ok": got == t["before_url"], "raw": "" if got == t["before_url"] else "다시 읽어 보니 옛 사진으로 안 돌아감"}


_RUNNER: Dict = {}


def start(store: str, confirm, by: str, *, by_uid: str = "", revert: bool = False, runner=None, only_n: int = 0) -> Dict:
    """`only_n` = 앞 n건만(12-04 감독 5: 셰고가 권한 없이 대표 사진 PUT이 되는지 1건으로 확인 — confirm 없이)."""
    from src.services import durable_job as DJ
    key = RUN_KEY.format(store)
    if DJ.status(key).get("state") == "running":
        return {"ok": False, "error": "이미 도는 중이에요."}
    tg = [d for d in done_rows(store) if not d.get("reverted") and d.get("before_url")] if revert else targets(store)
    if only_n and not revert:
        tg = tg[:int(only_n)]
    if not tg:
        return {"ok": False, "error": "보낼 줄이 없어요." if not revert else "되돌릴 줄이 없어요."}
    if confirm is not None and int(confirm) != len(tg):
        return {"ok": False, "error": f"건수가 바뀌었어요(지금 {len(tg)}건) — 화면을 새로 고친 뒤 다시 눌러 주세요."}
    if runner is not None:
        _RUNNER[store] = runner
    DJ.begin(key, KIND, {"store": store, "revert": bool(revert), "total": len(tg), "by": str(by or "")[:200], "targets": tg,
                         "done": [], "stop": False}, by_uid=by_uid)
    return {"ok": True, "total": len(tg)}


def _step(key: str, rec: Dict, deadline: float, *, up=None) -> Dict:
    from src.services import smartstore_relist as SR
    store = str(rec.get("store") or "")
    runner = _RUNNER.get(store)
    if runner is None:
        if up is None:
            from src.uploaders.naver_uploader import NaverSmartStoreUploader
            up = NaverSmartStoreUploader(account=store)
        runner = (lambda t: _revert_one(up, t)) if rec.get("revert") else (lambda t: _go_one(up, t))   # noqa: E731
    tg = rec.get("targets") or []
    while time.time() < deadline:
        cur = _st().state_get(key) or rec
        if cur.get("stop"):
            cur.update(state="stopped", stopped_at=_now())
            return _finish(cur)
        done = cur.get("done") or []
        if len(done) >= len(tg):
            cur["state"] = "done"
            return _finish(cur)
        t = tg[len(done)]
        try:
            r = runner(t) or {}
        except Exception as exc:                                   # noqa: BLE001
            r = {"ok": False, "raw": f"{type(exc).__name__}: {str(exc)[:200]}"}
        cur.setdefault("done", []).append({**{k: t.get(k) for k in ("origin_no", "channel_no", "name", "url")},
                                           "ok": bool(r.get("ok")), "raw": r.get("raw", ""),
                                           "before_url": r.get("before_url") or t.get("before_url") or "", "new_url": r.get("new_url") or "",
                                           "size": r.get("size") or "", "code": "" if r.get("ok") else SR.reason_code(r.get("raw")),
                                           **({"tags_dropped": r["tags_dropped"]} if r.get("tags_dropped") else {})})
        dn = cur["done"]
        halt = ""
        if len(dn) == SR.FIRST_PROBE and not dn[-1]["ok"] and len(tg) > SR.FIRST_PROBE:
            halt = "first_fail"
        elif len(dn) >= SR.SAME_REASON_STOP and all(not d["ok"] for d in dn[-SR.SAME_REASON_STOP:]) \
                and len({d.get("code") for d in dn[-SR.SAME_REASON_STOP:]}) == 1 and len(dn) < len(tg):
            halt = "same_reason"
        cur["progress"] = {"n": len(dn), "total": len(tg), "label": f"{'되돌리기' if cur.get('revert') else '대표 사진 바꾸기'} {len(dn):,}/{len(tg):,}"}
        if halt:
            cur.update(state="stopped", stopped_at=_now(), halt=halt, halt_raw=str(dn[-1].get("raw") or "")[:400],
                       halt_line=SR.guide_line(dn[-1].get("raw"), store),
                       halt_why=("첫 1건이 실패해서 멈췄어요" if halt == "first_fail" else f"같은 사유 실패가 연속 {SR.SAME_REASON_STOP}건이라 멈췄어요"))
            _st().state_set(key, cur)
            return _finish(cur)
        _st().state_set(key, cur)
        rec = cur
    return rec


def _finish(rec: Dict) -> Dict:
    from src.services import smartstore_relist as SR
    store = str(rec.get("store") or "")
    rec["finished_at"] = _now()
    rec["tally"] = SR.tally(rec)
    acc = done_rows(store)
    ok = [d for d in rec.get("done") or [] if d.get("ok")]
    if rec.get("revert"):
        back = {d["channel_no"] for d in ok}
        for d in acc:
            if d.get("channel_no") in back:
                d["reverted"] = True
    else:
        acc += [{**d, "at": rec["finished_at"]} for d in ok]
    _st().state_set(DONE_KEY.format(store), {"rows": acc})
    _st().state_set(RUN_KEY.format(store), rec)
    return rec


def run_state(store: str) -> Dict:
    from src.services import durable_job as DJ
    return DJ.status(RUN_KEY.format(store))


def view(store: str) -> Dict:
    p = plan(store)
    rows = sorted((p.get("rows") or {}).values(), key=lambda v: str(v.get("channel_no")))
    tg = targets(store)
    return {"n": len(tg), "rows": rows[:30], "no_origin": sum(1 for v in rows if not v.get("origin_no")),
            "bad_n": len(bad_channels(store)), "run": {k: v for k, v in run_state(store).items() if k != "targets"},
            "undo": sum(1 for d in done_rows(store) if not d.get("reverted") and d.get("before_url")), "at": p.get("at")}


def _register():
    from src.services import durable_job as DJ
    DJ.register(KIND, lambda key, rec, deadline: _step(key, rec, deadline))


_register()
