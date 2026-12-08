"""오너 12-03 오후 감독 4 — 「오늘 누를 것」 한 번 누름(두 번 확인).

단계 하나를 누르면 그 단계의 일을 차례로 이어 돈다: 각 일은 **1건 먼저 → 다시 읽어 대조(`first_verify`) → 나머지 자동**(기존 실행 그대로).
일 하나가 끝나면(10분 틱) 다음 일을 띄운다. 어느 일이든 멈추면(첫 1건 실패 · 대조 실패 · 같은 사유 5건) **이어서도 멈추고 원문을 남긴다**.
  · 자리 비우기 = 판매중 고치기 free · 품절 처리 = soldout → suspect · 판매중 값 맞추기 = price(30% 이하만 — 30%↑는 따로 누름)
  · 해외 출고지 = 1건 시험(6칸 대조) → 나머지 · 카테고리 = 「지금 가능」 묶음들 · 판매 재개 · 값 올려 켜기
  · **다시 등록 · 인상 30%↑ 묶음은 이어서에 넣지 않는다**(따로 누름).
지금처럼 칸마다 따로 누르는 길은 그대로 둔다. 이 모듈은 이미 있는 실행 함수를 부를 뿐 — 마켓 전송은 그 실행들이 한다.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

KEY = "owner_today:chain:{}"
AUTO = ("confirm", "free", "soldout", "price", "ship", "cat", "relist", "price_on")
LABEL = {"confirm": "상품 확인 필요 — 재고 0", "free": "자리 비우기", "soldout": "품절 처리", "price": "판매중 값 맞추기(30% 이하)", "ship": "해외 출고지 맞추기",
         "cat": "카테고리 고치기", "relist": "판매 재개", "price_on": "값 올려 켜기"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _st():
    from src.db import image_translate_queue_pg as st
    return st


def parts(store: str, key: str) -> List[Dict]:
    """단계 → 차례로 돌 일 목록(건수 0인 일은 뺀다)."""
    from src.services import ss_sale_margin as SM
    out: List[Dict] = []
    if key in ("confirm", "free", "soldout", "price"):
        for m in {"confirm": ("confirm",), "free": ("free",), "soldout": ("soldout", "suspect"), "price": ("price",)}[key]:
            n = len(SM.targets(store, m))
            if n:
                out.append({"kind": "sale", "mode": m, "n": n})
    elif key == "ship":
        from src.services import ss_ship_switch as SW
        p = SW.plan(store)
        done_o = {d.get("origin_no") for d in SW.switched(store) if not d.get("reverted")}
        n = len([r for r in p.get("targets") or [] if r.get("origin_no") not in done_o])
        pr = p.get("probe") or {}
        if n:
            if not (pr.get("ok") and pr.get("plan_at") == p.get("at")):
                out.append({"kind": "ship_probe", "n": 1})
                if n > 1:
                    out.append({"kind": "ship_go", "n": n - 1})
            else:
                out.append({"kind": "ship_go", "n": n})
    elif key == "cat":
        from src.services import ss_category_fix as CF
        for g in CF.plan(store).get("groups") or []:
            if int(g.get("now_n") or 0):
                out.append({"kind": "cat", "group": g["key"], "n": int(g["now_n"])})
    elif key == "relist":
        from src.services import smartstore_relist as SR
        p = SR.plan(store)
        on = [x for x in p.get("rows") or [] if x.get("action") == "on"]
        if SR.authority(store).get("locked"):
            on = [x for x in on if not SR.needs_authority(x)]
        if on:
            out.append({"kind": "relist", "n": len(on)})
    elif key == "price_on":
        from src.services import ss_price_relist as PR
        n = len(PR.candidates(store).get("rows") or [])
        if n:
            out.append({"kind": "price_on", "n": n})
    return out


def _start_part(store: str, part: Dict, by: str, by_uid: str) -> Dict:
    k = part["kind"]
    if k == "sale":
        from src.services import ss_sale_margin as SM
        return SM.start(store, part["mode"], None, by, by_uid=by_uid)
    if k == "ship_probe":
        from src.services import ss_ship_switch as SW
        return SW.start(store, 1, by, by_uid=by_uid, probe=True)
    if k == "ship_go":
        from src.services import ss_ship_switch as SW
        return SW.start(store, None, by, by_uid=by_uid)
    if k == "cat":
        from src.services import ss_category_fix as CF
        return CF.start(store, part["group"], None, by, by_uid=by_uid)
    if k == "relist":
        from src.services import smartstore_relist as SR
        return SR.start(store, None, by, by_uid=by_uid)
    if k == "price_on":
        from src.services import ss_price_relist as PR
        return PR.start(store, None, by, by_uid=by_uid)
    return {"ok": False, "error": "모르는 일"}


def _part_state(store: str, part: Dict) -> Dict:
    k = part["kind"]
    if k == "sale":
        from src.services import ss_sale_margin as SM
        return SM.run_state(store)
    if k in ("ship_probe", "ship_go"):
        from src.services import ss_ship_switch as SW
        return SW.run_state(store)
    if k == "cat":
        from src.services import ss_category_fix as CF
        return CF.run_state(store)
    if k == "relist":
        from src.services import smartstore_relist as SR
        return SR.run_state(store)
    if k == "price_on":
        from src.services import ss_price_relist as PR
        return PR.run_state(store)
    return {}


def state(store: str) -> Dict:
    return dict(_st().state_get(KEY.format(store)) or {})


def _parse(s) -> Optional[datetime]:
    try:
        d = datetime.fromisoformat(str(s or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _kst(s) -> str:
    from datetime import timedelta
    d = _parse(s)
    return d.astimezone(timezone(timedelta(hours=9))).strftime("%m-%d %H:%M KST") if d else ""


def view(store: str) -> Dict:
    """화면용 상태 — 「이어서 멈춤」 줄에 **멈춘 시각**을 붙이고, 그 뒤에 같은 일이 다시 돌아 끝났으면 `later`(끝난 시각·결과 한 줄)를 붙인다.
    감독 12-08 오전 4: 12-05에 멈춘 줄(OUTOFSTOCK 연속 5건)이 그 뒤 실행(350 성공)이 끝난 뒤에도 그대로 떠 있었다 —
    옛 멈춤을 지금 멈춤으로 읽지 않게, 옛 실패 카드(run_age)와 같은 규칙으로 시각을 찍고 흐리게 한다. 읽기만(상태를 고치지 않는다)."""
    rec = state(store)
    if rec.get("state") != "stopped":
        return rec
    rec["stopped_kst"] = _kst(rec.get("stopped_at"))
    ps, i = rec.get("parts") or [], int(rec.get("idx") or 0)
    if not (0 <= i < len(ps)):
        return rec
    try:
        s = _part_state(store, ps[i]) or {}
    except Exception as exc:                                       # noqa: BLE001 — 표시용 · 못 읽으면 붙이지 않는다
        logger.warning("이어서 멈춤 뒤 실행 못 읽음: %s", type(exc).__name__)
        return rec
    t_stop, t_run = _parse(rec.get("stopped_at")), _parse(s.get("started_at"))
    # 「그 뒤 실행」 = 멈춘 뒤에 **새로 시작해서** 멈춤 없이 끝난 실행만(같은 실행의 기록을 뒤 실행으로 읽지 않는다)
    if t_stop and t_run and t_run > t_stop and str(s.get("state") or "") == "done" and not s.get("halt"):
        rec["later"] = {"at": _kst(s.get("finished_at") or s.get("started_at")), "tally": str(s.get("tally") or "")[:160]}
    return rec


def start(store: str, key: str, confirm: int, by: str, *, by_uid: str = "") -> Dict:
    """두 번 확인한 뒤 부른다 — `confirm` = 화면이 보여 준 이 단계 이어서 건수(바뀌었으면 다시 누르게)."""
    if key not in AUTO:
        return {"ok": False, "error": "이 단계는 이어서 돌리지 않아요(다시 등록 · 인상 30%↑는 따로 눌러 주세요)."}
    cur = state(store)
    if cur.get("state") == "running":
        return {"ok": False, "error": f"「{LABEL.get(cur.get('key'), '')}」 이어서가 도는 중이에요."}
    ps = parts(store, key)
    total = sum(int(p["n"]) for p in ps)
    if not ps:
        return {"ok": False, "error": "보낼 줄이 없어요."}
    if int(confirm) != total:
        return {"ok": False, "error": f"건수가 바뀌었어요(지금 {total}건) — 화면을 새로 고친 뒤 다시 눌러 주세요."}
    first = _start_part(store, ps[0], by, by_uid)
    if not first.get("ok"):
        return {"ok": False, "error": first.get("error") or "첫 일을 시작하지 못했어요.", "raw": first.get("raw", "")}
    rec = {"store": store, "key": key, "label": LABEL[key], "parts": ps, "idx": 0, "state": "running", "total": total,
           "by": str(by or "")[:200], "by_uid": str(by_uid or "")[:80], "at": _now(), "log": [{"at": _now(), "part": ps[0], "start": True}]}
    _st().state_set(KEY.format(store), rec)
    return {"ok": True, "total": total, "parts": len(ps)}


def tick(store: str) -> Dict:
    """10분 틱 — 도는 일이 끝났으면 다음 일 · 멈췄으면 이어서도 멈춤(원문)."""
    rec = state(store)
    if rec.get("state") != "running":
        return {"idle": True}
    ps, i = rec.get("parts") or [], int(rec.get("idx") or 0)
    if i >= len(ps):
        rec.update(state="done", done_at=_now())
        _st().state_set(KEY.format(store), rec)
        return {"done": True}
    s = _part_state(store, ps[i])
    st = str(s.get("state") or "")
    if st in ("running", "queued", ""):
        return {"waiting": True}
    if s.get("halt") or st == "stopped":
        rec.update(state="stopped", stopped_at=_now(), halt=s.get("halt") or "stopped", halt_why=s.get("halt_why") or "멈춤",
                   halt_raw=str(s.get("halt_raw") or "")[:400])
        rec.setdefault("log", []).append({"at": _now(), "part": ps[i], "stopped": rec["halt"]})
        _st().state_set(KEY.format(store), rec)
        return {"stopped": True}
    # 끝남 — 다음 일
    i += 1
    rec["idx"] = i
    if i >= len(ps):
        rec.update(state="done", done_at=_now())
        _st().state_set(KEY.format(store), rec)
        return {"done": True}
    r = _start_part(store, ps[i], rec.get("by") or "", rec.get("by_uid") or "")
    rec.setdefault("log", []).append({"at": _now(), "part": ps[i], "start": bool(r.get("ok")), "raw": str(r.get("error") or "")[:300]})
    if not r.get("ok"):
        rec.update(state="stopped", stopped_at=_now(), halt="start_fail", halt_why="다음 일을 시작하지 못했어요",
                   halt_raw=str(r.get("error") or "")[:400])
    _st().state_set(KEY.format(store), rec)
    return {"next": ps[i], "ok": bool(r.get("ok"))}


def stop(store: str) -> Dict:
    rec = state(store)
    if rec.get("state") == "running":
        rec.update(state="stopped", stopped_at=_now(), halt="owner_stop", halt_why="오너가 멈춤(지금 도는 일은 그 칸의 「멈춤」으로)")
        _st().state_set(KEY.format(store), rec)
    return {"ok": True}
