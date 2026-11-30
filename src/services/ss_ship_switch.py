"""오너 11-30 감독 8(21:07·21:11 결정) — 판매중 상품의 출고지를 그 스토어 해외 출고지로 맞추기 · 되돌리기.

  · 셰고가 판매중(국내 출고지 107519271) → 해외 출고지 107519663 「lawrence」 — **권한 잠금이 풀리기 전엔 잠금**(같은 안내)
  · 고코스모스 판매중 국내 출고지 → 해외 출고지 107998674 「해외출고지」 — 권한이 있는 쪽(해외 출고지 270건 판매중)이라 잠금 없음
  · 반품·교환지는 그대로(판매중지 1,631건과 같은 조합) — 바꾸는 칸은 `deliveryInfo.claimDeliveryInfo.shippingAddressId` 하나.
    다른 칸을 함께 바꿀지는 `ss_address_audit.deliv_compare`(해외·국내 출고지 판매중 원문 대조)로 확정한 뒤에만(추측으로 칸을 더하지 않음).
  · 국내 재고·국내 발송 상품(반품 재고·리퍼·즉시 발송 등)은 빼고 「국내 발송 — 유지」.
  · 1건 먼저 · 같은 사유 연속 5건 멈춤 · 실패 원문 맨 위 · 되돌리기(바꾼 줄을 원래 출고지 id로) — 판매 재개와 같은 규칙(공용 함수).
  · 전송은 오너 탭(관리자 화면 두 번 누름). 목록 만들기는 읽기만.
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

PLAN_KEY = "ss_ship_switch:plan:{}"
RUN_KEY = "ss_ship_switch:run:{}"
KIND = "ss_ship_switch"
#: 국내 재고·국내 발송으로 보이는 상품 — 이름·관리 코드(오너 장부 「반품 재고(장말로)」 11-10 · 네이버 「국내 재고 · 반품 미사용」 별도 상품)
DOMESTIC_STOCK = re.compile(r"국내\s*재고|반품\s*(재고|미사용|상품)|리퍼|중고|미개봉\s*반품|즉시\s*발송|당일\s*발송|국내\s*(발송|배송)|장말로|"
                            r"(?<![a-z])(refurb|used|open\s*box)(?![a-z])", re.I)
DOMESTIC_CODE = re.compile(r"^(RET|USED|REF|KR)[-_]", re.I)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _st():
    from src.db import image_translate_queue_pg as st
    return st


def plan(store: str) -> Dict:
    return dict(_st().state_get(PLAN_KEY.format(store)) or {})


def domestic_stock_why(name: str, code: str) -> str:
    m = DOMESTIC_STOCK.search(str(name or ""))
    if m:
        return f"상품명 「{m.group(0)}」"
    if DOMESTIC_CODE.match(str(code or "")):
        return f"관리 코드 {code}"
    return ""


def build_plan(store: str, cr: Optional[Dict] = None) -> Dict:
    """읽기만 — 출고지 전수 집계 줄에서 판매중·국내 출고지 줄 → 그 스토어 해외 출고지. 저장하고 돌려준다."""
    from src.services import ss_address_audit as A
    cr = cr or A.census_rows(store)
    if not cr.get("ok"):
        return {"ok": False, "error": cr.get("why")}
    ov = cr.get("overseas_ids") or []
    if len(ov) != 1:
        return {"ok": False, "error": f"해외 출고지가 주소록에 정확히 1곳이 아니에요({len(ov)}곳) — 어느 곳으로 맞출지 못 정함"}
    after = ov[0]
    names = {str(b.get("id")): b.get("name") for b in cr.get("book") or []}
    targets, keep = [], []
    for t in cr["rows"]:
        if t.get("s") != "SALE" or A.ship_scope(t.get("sh"), cr) != "domestic":
            continue
        row = {"origin_no": t["o"], "channel_no": t.get("c"), "name": (t.get("n") or "")[:60], "code": t.get("k") or "",
               "before": t.get("sh"), "after": after, "return": t.get("rt")}
        why = domestic_stock_why(row["name"], row["code"])
        if why:
            keep.append({**row, "keep_why": f"국내 발송 — 유지({why})"})
        else:
            targets.append(row)
    out = {"ok": True, "store": store, "at": _now(), "census_at": cr.get("at"), "after": after, "after_name": names.get(after, ""),
           "before_names": {k: names.get(k, "") for k in {r["before"] for r in targets + keep}},
           "n": len(targets), "keep_n": len(keep), "targets": targets, "keep": keep}
    _st().state_set(PLAN_KEY.format(store), out)
    return out


def locked(store: str) -> Dict:
    """권한 잠금 — 판매 재개와 같은 판정(마지막 결과가 salesAuthority면 잠김). 고코스모스처럼 권한이 있는 스토어는 안 잠김."""
    from src.services import smartstore_relist as SR
    return SR.authority(store)


def _switch_one(up, origin_no: str, to_id: str) -> Dict:
    def mutate(op):
        di = dict(op.get("deliveryInfo") or {})
        cl = dict(di.get("claimDeliveryInfo") or {})
        if str(cl.get("shippingAddressId") or "") == str(to_id):
            return None
        cl["shippingAddressId"] = int(to_id) if str(to_id).isdigit() else to_id
        di["claimDeliveryInfo"] = cl
        return {"deliveryInfo": di}
    r = up._modify_origin(origin_no, mutate)
    before = str((((r.get("before") or {}).get("deliveryInfo") or {}).get("claimDeliveryInfo") or {}).get("shippingAddressId") or "")
    if r.get("unchanged"):
        return {"ok": True, "raw": "이미 그 출고지", "before": before}
    return {"ok": bool(r.get("success")), "raw": "" if r.get("success") else str(r.get("error") or r.get("raw") or "")[:400], "before": before}


def start(store: str, confirm: int, by: str, *, by_uid: str = "", revert: bool = False, runner=None) -> Dict:
    from src.services import durable_job as DJ
    from src.services import smartstore_relist as SR
    lk = locked(store)
    if lk.get("locked"):
        return {"ok": False, "locked": True, "error": lk["line"], "raw": lk.get("raw", "")}
    key = RUN_KEY.format(store)
    cur = DJ.status(key)
    if cur.get("state") == "running":
        return {"ok": False, "error": f"이미 도는 중이에요({len(cur.get('done') or [])}/{cur.get('total')})."}
    if revert:
        done = [d for d in cur.get("done") or [] if d.get("ok") and d.get("before") and d.get("before") != d.get("after")
                and not d.get("reverted")]
        targets = [{"origin_no": d["origin_no"], "channel_no": d.get("channel_no"), "name": d.get("name"), "to": d["before"],
                    "from": d.get("after")} for d in done]
    else:
        p = plan(store)
        targets = [{"origin_no": r["origin_no"], "channel_no": r.get("channel_no"), "name": r.get("name"), "to": r["after"],
                    "from": r.get("before")} for r in p.get("targets") or []]
    if not targets:
        return {"ok": False, "error": "바꿀 줄이 없어요 — 「해외 출고지로 맞추기 목록 만들기」를 먼저(되돌리기는 바꾼 줄이 있을 때만)."}
    if int(confirm) != len(targets):
        return {"ok": False, "error": f"건수가 바뀌었어요(지금 {len(targets)}건) — 화면을 새로 고친 뒤 다시 눌러 주세요."}
    if runner is not None:
        _RUNNER[store] = runner
    rec = {"store": store, "total": len(targets), "by": str(by or "")[:200], "revert": bool(revert), "targets": targets,
           "done": [], "stop": False, "prev_done": cur.get("done") if revert else None}
    r = DJ.begin(key, KIND, rec, by_uid=by_uid)
    return {"ok": True, "total": len(targets), "queued": not r.get("started")}


_RUNNER: Dict = {}


def stop(store: str) -> bool:
    rec = _st().state_get(RUN_KEY.format(store)) or {}
    if rec.get("state") != "running":
        return False
    rec["stop"] = True
    _st().state_set(RUN_KEY.format(store), rec)
    return True


def _step(key: str, rec: Dict, deadline: float, *, up=None) -> Dict:
    from src.services import smartstore_relist as SR
    store = str(rec.get("store") or "")
    runner = _RUNNER.get(store)
    if runner is None:
        if up is None:
            from src.uploaders.naver_uploader import NaverSmartStoreUploader
            up = NaverSmartStoreUploader(account=store)
        runner = lambda t: _switch_one(up, t["origin_no"], t["to"])          # noqa: E731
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
        cur = _st().state_get(key) or cur
        cur.setdefault("done", []).append({"origin_no": t["origin_no"], "channel_no": t.get("channel_no"), "name": t.get("name"),
                                           "before": r.get("before") or t.get("from"), "after": t["to"], "ok": bool(r.get("ok")),
                                           "raw": r.get("raw", ""), "code": "" if r.get("ok") else SR.reason_code(r.get("raw"))})
        dn = cur["done"]
        cur["progress"] = {"n": len(dn), "total": len(targets), "label": f"{'되돌리기' if cur.get('revert') else '출고지 맞추기'} {len(dn):,}/{len(targets):,}"}
        halt = ""
        if len(dn) == SR.FIRST_PROBE and not dn[-1]["ok"] and len(targets) > SR.FIRST_PROBE:
            halt = "first_fail"
        elif len(dn) >= SR.SAME_REASON_STOP and all(not d["ok"] for d in dn[-SR.SAME_REASON_STOP:]) \
                and len({d.get("code") for d in dn[-SR.SAME_REASON_STOP:]}) == 1 and len(dn) < len(targets):
            halt = "same_reason"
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
    from src.seller_console import smartstore_routing as R
    rec["finished_at"] = _now()
    rec["tally"] = SR.tally(rec)
    if rec.get("revert") and rec.get("prev_done"):
        back = {d["origin_no"] for d in rec.get("done") or [] if d.get("ok")}
        for d in rec["prev_done"]:
            if d.get("origin_no") in back:
                d["reverted"] = True
    word = "되돌리기" if rec.get("revert") else "해외 출고지로 맞추기"
    rec["push"] = {"title": f"{R.store_label(rec.get('store'))} {word} {'멈춤' if rec.get('state') == 'stopped' else '끝'} — {rec['tally']}",
                   "body": (f"{rec.get('halt_why')} — {rec.get('halt_line')}" if rec.get("halt") else "실패는 네이버 원문으로 남겼어요."),
                   "path": f"/seller/admin/smartstore-relist?store={rec.get('store')}"}
    _st().state_set(RUN_KEY.format(rec.get("store")), rec)
    return rec


def run_state(store: str) -> Dict:
    from src.services import durable_job as DJ
    return DJ.status(RUN_KEY.format(store))


def _register():
    from src.services import durable_job as DJ
    DJ.register(KIND, lambda key, rec, deadline: _step(key, rec, deadline))


_register()
