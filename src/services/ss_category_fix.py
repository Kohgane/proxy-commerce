"""오너 12-01 감독 2 — 카테고리 고칠 목록 한 화면 · 묶음 단위로 한 번에 보내기(1건 먼저 · 같은 사유 연속 5건 멈춤 · 되돌리기).

  · 재료: 반려 강한 단서 전수(`ss_category_audit` — 제안 리프 있음) + 쿠팡 예측 다리 전수(`ss_category_scan` — 확신한 어긋남).
  · **네이버는 등록 뒤 대분류를 못 바꾼다**(운영 11-06 원문 `NotChangable.product.category.id` 「상품 등록 후 대분류는 변경할 수 없습니다.」).
    → 「고칠 수 있음」 = 지금 대분류와 제안 대분류가 같은 줄만(예: 생활/건강>주방용품>주방잡화>쟁반 → 생활/건강>반려동물>외출용품>리드줄).
       「다시 등록해야 함」 = 대분류가 다른 줄 — 보내기 버튼 없음(삭제·재등록은 오너 결정 · 대기함).
  · 해외 출고지 줄은 수정 PUT도 권한 검사에 걸릴 수 있어 「권한 뒤」, 국내 출고지·권한 있는 스토어는 「지금 가능」.
  · 바꾸는 칸은 `leafCategoryId` 하나(`_modify_origin` — 조회한 몸통 그대로 위에 그 칸만). 되돌리기 = 원래 리프.
  · 전송은 오너 탭(관리자 화면 두 번 누름). 목록 만들기는 읽기만.
"""
from __future__ import annotations

import logging
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

PLAN_KEY = "ss_cat_fix:plan:{}"
RUN_KEY = "ss_cat_fix:run:{}"
DONE_KEY = "ss_cat_fix:done:{}"
KIND = "ss_cat_fix"


def _vf_why() -> str:
    from src.services import first_verify as _FV
    return _FV.HALT_WHY


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _st():
    from src.db import image_translate_queue_pg as st
    return st


def root(path: str) -> str:
    return str(path or "").split(">")[0].strip()


def plan(store: str) -> Dict:
    return dict(_st().state_get(PLAN_KEY.format(store)) or {})


def build_plan(store: str, *, audit: Optional[Dict] = None, scan: Optional[Dict] = None) -> Dict:
    """읽기만 — 두 전수를 합쳐 「고칠 수 있음(묶음별)」 · 「다시 등록해야 함」. 저장하고 돌려준다."""
    from src.services import ss_category_audit as CA
    from src.services import ss_category_scan as CS
    audit = audit if audit is not None else CA.audit(store, limit=10 ** 6)
    scan = scan if scan is not None else CS.result(store, sample=0)
    seen, fix, redo, none = set(), [], [], []
    # 오너 12-01 감독 2: 반려 단서가 「제안 못 함」인 줄은 같은 줄의 쿠팡 예측 다리 답(전수 · 브랜드 뺀 이름)으로 채운다
    scan_by_c = {str(x.get("c")): x for x in (scan.get("all") or []) + (scan.get("bad") or []) if x.get("c")} if scan.get("ok") else {}
    for r in audit.get("rows") or []:
        c = str(r.get("channel_no") or "")
        if not c or c in seen:
            continue
        seen.add(c)
        row = {"channel_no": c, "origin_no": r.get("origin_no"), "name": r.get("name"), "status": r.get("status"), "now": r.get("now"),
               "to_id": r.get("suggest_id") or "", "to_path": r.get("suggest_path") or "", "why": r.get("why"), "when": r.get("when"),
               "src": "반려 단서"}
        if not row["to_id"]:
            s = scan_by_c.get(c) or {}
            # 12-01 운영 sscatfix: 미아카라(반려 브랜드 · 이탈리아어 상품명) 13줄이 다리의 「오 드 퍼퓸」 후보로 향수 묶음에 들어갔다 —
            #   반려 단서 줄은 다리 답이 반려동물 아래일 때만 받는다(단서와 어긋난 답은 안 씀).
            if s.get("sug_id") and "반려동물" in str(s.get("sug_path") or "") and str(s.get("sug_path") or "") != str(row["now"] or ""):
                row.update(to_id=str(s["sug_id"]), to_path=str(s.get("sug_path") or ""), src="반려 단서 + 쿠팡 예측 다리",
                           why=f"{r.get('why') or ''} · {s.get('why') or ''}".strip(" ·"))
            else:
                if not s:
                    tail = "카테고리 전수에 이 줄 없음(전수 끝난 뒤 다시)"
                elif s.get("sug_id") and "반려동물" not in str(s.get("sug_path") or ""):
                    tail = f"쿠팡 예측 다리 답 「{s.get('sug_path')}」이 반려 단서와 어긋나 안 씀(상품명만으론 반려용품 종류를 모름)"
                elif s.get("sug_id"):
                    tail = f"쿠팡 예측 다리 답이 지금 카테고리와 같음(「{s.get('sug_path')}」)"
                else:
                    tail = str(s.get("why") or "쿠팡 예측 다리도 못 고름")
                none.append({**row, "none_why": f"{r.get('suggest_why') or '반려 단서로 제안 못 함'} · {tail}"[:200]})
                continue
        if root(row["to_path"]) == root(row["now"]):
            fix.append(row)
        else:
            redo.append(row)
    for r in scan.get("bad") or [] if scan.get("ok") else []:
        c = str(r.get("c") or "")
        if not c or c in seen:
            continue
        seen.add(c)
        row = {"channel_no": c, "origin_no": r.get("o"), "name": r.get("n"), "status": r.get("s"), "now": r.get("now"),
               "to_id": r.get("sug_id") or "", "to_path": r.get("sug_path") or "", "why": r.get("why"), "when": r.get("when"),
               "src": "쿠팡 예측 다리"}
        (fix if root(row["to_path"]) == root(row["now"]) else redo).append(row)
    groups = defaultdict(list)
    for r in fix:
        groups[f"{r['now']} → {r['to_path']}"].append(r)
    out = {"ok": True, "store": store, "at": _now(), "audit_n": len(audit.get("rows") or []), "scan_ok": bool(scan.get("ok")),
           "fix_n": len(fix), "redo_n": len(redo), "none_n": len(none),
           "groups": [{"key": k, "now": v[0]["now"], "to_path": v[0]["to_path"], "to_id": v[0]["to_id"], "n": len(v),
                       "now_n": sum(1 for x in v if x["when"] == "지금 가능"), "rows": v} for k, v in sorted(groups.items(), key=lambda kv: -len(kv[1]))],
           "redo_groups": dict(Counter(f"{root(r['now'])} → {root(r['to_path'])}" for r in redo).most_common()),
           "redo": redo[:300], "none": none[:200]}
    _st().state_set(PLAN_KEY.format(store), out)
    return out


def done_rows(store: str) -> List[Dict]:
    return [d for d in (_st().state_get(DONE_KEY.format(store)) or {}).get("rows") or [] if isinstance(d, dict)]


def _fix_one(up, origin_no: str, to_id: str, expect: Optional[Dict] = None) -> Dict:
    from src.services import live_guard as LG
    seen: Dict = {}

    def mutate(op):
        why = LG.changed(op, expect)                               # 12-04 감독 3: 목록 만든 뒤 다른 손이 카테고리를 바꾼 줄은 안 보냄
        if why:
            seen["changed"] = why
            return None
        if str(op.get("leafCategoryId") or "") == str(to_id):
            return None
        return {"leafCategoryId": str(to_id)}
    r = up._modify_origin(origin_no, mutate)
    before = str(((r.get("before") or {}).get("leafCategoryId")) or "")
    if seen.get("changed"):
        return LG.skip_row(seen["changed"], before)
    if r.get("unchanged"):
        return {"ok": True, "raw": "이미 그 카테고리", "before": before}
    return {"ok": bool(r.get("success")), "raw": "" if r.get("success") else str(r.get("error") or r.get("raw") or "")[:400],
            "before": before}


_RUNNER: Dict = {}


def start(store: str, group_key: str, confirm: int, by: str, *, by_uid: str = "", revert: bool = False, runner=None) -> Dict:
    """묶음 하나(`group_key`)의 「지금 가능」 줄을 보낸다 — 1건 먼저(실패면 멈춤) · 같은 사유 연속 5건 멈춤. 되돌리기는 그 묶음의 바꾼 줄."""
    from src.services import durable_job as DJ
    from src.services import smartstore_relist as SR
    key = RUN_KEY.format(store)
    if DJ.status(key).get("state") == "running":
        return {"ok": False, "error": "이미 도는 중이에요."}
    if revert:
        rows = [d for d in done_rows(store) if d.get("group") == group_key and not d.get("reverted") and d.get("before")]
        targets = [{"origin_no": d["origin_no"], "channel_no": d.get("channel_no"), "name": d.get("name"), "to": d["before"],
                    "from": d.get("to")} for d in rows]
    else:
        g = next((g for g in plan(store).get("groups") or [] if g["key"] == group_key), None)
        if not g:
            return {"ok": False, "error": "그 묶음이 목록에 없어요 — 「고칠 목록 만들기」를 다시."}
        lk = SR.authority(store)
        done_o = {d.get("origin_no") for d in done_rows(store) if not d.get("reverted")}
        rows = [r for r in g["rows"] if r.get("origin_no") not in done_o and (r.get("when") == "지금 가능" or not lk.get("locked"))]
        targets = [{"origin_no": r["origin_no"], "channel_no": r["channel_no"], "name": r["name"], "to": g["to_id"], "from": r["now"]}
                   for r in rows]
    if not targets:
        return {"ok": False, "error": "보낼 줄이 없어요(권한 뒤 줄은 권한 승인 뒤)."}
    if confirm is not None and int(confirm) != len(targets):
        return {"ok": False, "error": f"건수가 바뀌었어요(지금 {len(targets)}건) — 화면을 새로 고친 뒤 다시 눌러 주세요."}
    if runner is not None:
        _RUNNER[store] = runner
    rec = {"store": store, "group": group_key, "total": len(targets), "by": str(by or "")[:200], "revert": bool(revert),
           "targets": targets, "done": [], "stop": False}
    DJ.begin(key, KIND, rec, by_uid=by_uid)
    return {"ok": True, "total": len(targets)}


def _step(key: str, rec: Dict, deadline: float, *, up=None) -> Dict:
    from src.services import smartstore_relist as SR
    store = str(rec.get("store") or "")
    runner = _RUNNER.get(store)
    if runner is None:
        if up is None:
            from src.uploaders.naver_uploader import NaverSmartStoreUploader
            up = NaverSmartStoreUploader(account=store)
        runner = lambda t: _fix_one(up, t["origin_no"], t["to"], {"leafCategoryId": t.get("from")})   # noqa: E731
    targets = rec.get("targets") or []
    while time.time() < deadline:
        cur = _st().state_get(key) or rec
        if cur.get("stop"):
            cur.update(state="stopped", stopped_at=_now())
            return _finish(cur)
        done = cur.get("done") or []
        if len(done) >= len(targets):
            cur["state"] = "done"
            return _finish(cur)
        t = targets[len(done)]
        try:
            r = runner(t) or {}
        except Exception as exc:                                   # noqa: BLE001
            r = {"ok": False, "raw": f"{type(exc).__name__}: {str(exc)[:200]}"}
        cur.setdefault("done", []).append({**{k: t.get(k) for k in ("origin_no", "channel_no", "name", "to")},
                                           "before": r.get("before") or "", "ok": bool(r.get("ok")), "raw": r.get("raw", ""),
                                           "skipped": bool(r.get("skipped")),
                                           "code": "" if r.get("ok") else SR.reason_code(r.get("raw"))})
        dn = cur["done"]
        halt = ""
        if len(dn) == SR.FIRST_PROBE and not dn[-1]["ok"] and len(targets) > SR.FIRST_PROBE:
            halt = "first_fail"
        elif len(dn) >= SR.SAME_REASON_STOP and all(not d["ok"] for d in dn[-SR.SAME_REASON_STOP:]) \
                and len({d.get("code") for d in dn[-SR.SAME_REASON_STOP:]}) == 1 and len(dn) < len(targets):
            halt = "same_reason"
        if not halt:                                                 # 12-03 오후 감독 4: 첫 1건 다시 읽어 대조
            from src.services import first_verify as _FV
            halt = _FV.first_halt(store, "category", t, dn, up=up, revert=bool(cur.get("revert")))
        if halt:
            cur.update(state="stopped", stopped_at=_now(), halt=halt, halt_raw=str(dn[-1].get("raw") or "")[:400],
                       halt_line=SR.guide_line(dn[-1].get("raw"), store),
                       halt_why=(_vf_why() if halt == "verify_fail" else "첫 1건이 실패해서 멈췄어요" if halt == "first_fail" else f"같은 사유 실패가 연속 {SR.SAME_REASON_STOP}건이라 멈췄어요"))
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
    ok = [d for d in rec.get("done") or [] if d.get("ok") and not d.get("skipped")]
    if rec.get("revert"):
        back = {d["origin_no"] for d in ok}
        for d in acc:
            if d.get("origin_no") in back and d.get("group") == rec.get("group"):
                d["reverted"] = True
    else:
        acc += [{**d, "group": rec.get("group"), "at": rec["finished_at"]} for d in ok]
    _st().state_set(DONE_KEY.format(store), {"rows": acc})
    _st().state_set(RUN_KEY.format(store), rec)
    return rec


def run_state(store: str) -> Dict:
    from src.services import durable_job as DJ
    return DJ.status(RUN_KEY.format(store))


def _register():
    from src.services import durable_job as DJ
    DJ.register(KIND, lambda key, rec, deadline: _step(key, rec, deadline))


_register()
