"""오너 12-03 감독 4 — 쿠팡 두 계정(고가네·우주대행) 판매중 값 맞추기 — 스마트스토어 판매중 값 맞추기와 같은 틀.

  · 목록(읽기만)은 오라클이 만든다: 전수 원가 판정(11-30 2판 · 소싱처 목록 값 · 관부가세·배송·배대지·수수료) → 옵션마다 지금가 < 정책 값
    (목표 마진)인 줄 → `ops:oneshot:queue` op `cp_sale_load`로 넘김. 값 지킴(pguard)이 24시간 안에 본 상품은 넣지 않는다(두 길이 같은 값을 쓰지 않게).
  · 보내기(오너 탭 · 두 번 누름): 옵션 판매가 → 맞춘가(`PUT vendor-items/{vid}/prices/{p}` — 운영 값 지킴·사다리가 쓰는 그 주소).
    보내기 직전 지금 값을 다시 읽어(`inventories`) 이미 맞춘가 이상이면 건너뛴다(11-30 이후 바뀐 줄 보호). 보낸 뒤 다시 읽어 대조.
  · 1건 먼저 = 인상 폭 가장 작은 줄 → 그 뒤 역마진 → 마진 미달 · 같은 사유 실패 5건 연속 멈춤 · 되돌리기 = 원래 판매가.
  · 쿠팡 가격 수정이 재승인(검수)을 타는가: 값 사다리가 값을 올린 상품 6개 중 5개 「승인완료」 그대로(12-03 실측 · cpsale_1203) —
    옵션 가격 API는 상품 수정(재심사)이 아니다. 화면에 그대로 적는다.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

ACCOUNTS = ("gogane", "woojoo")
ACC_KO = {"gogane": "고가네", "woojoo": "우주대행"}
PLAN_KEY = "cp_sale:plan:{}"
RUN_KEY = "cp_sale:run:{}"
DONE_KEY = "cp_sale:done:{}"
KIND = "cp_sale_fix"
FIRST_PROBE = 1
SAME_REASON_STOP = 5
VI_PATH = "/v2/providers/seller_api/apis/api/v1/marketplace/vendor-items/{vid}"
_KEEP = ("sid", "vid", "name", "opt", "sale", "fit", "be", "neg", "pct", "cost", "cur")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _st():
    from src.db import image_translate_queue_pg as st
    return st


def _clean(r: Dict) -> Optional[Dict]:
    if not isinstance(r, dict) or not str(r.get("vid") or "").isdigit():
        return None
    try:
        sale, fit = int(r.get("sale") or 0), int(r.get("fit") or 0)
    except (TypeError, ValueError):
        return None
    if sale <= 0 or fit <= sale:
        return None
    out = {k: r.get(k) for k in _KEEP}
    out.update(vid=str(r["vid"]), sid=str(r.get("sid") or ""), name=str(r.get("name") or "")[:80], opt=str(r.get("opt") or "")[:40],
               sale=sale, fit=fit, neg=bool(r.get("neg")), pct=round((fit - sale) / sale * 100, 1))
    return out


def load(acc: str, part: int, parts: int, rows: List, summary: Optional[Dict] = None) -> Dict:
    """오라클 목록 조각 받기(조각 1이면 새 목록) — 마켓 전송 0."""
    if acc not in ACCOUNTS:
        return {"ok": False, "why": "그런 계정이 없어요"}
    got = [x for x in (_clean(r) for r in rows or []) if x]
    cur = {} if int(part or 1) <= 1 else dict(_st().state_get(PLAN_KEY.format(acc)) or {})
    rs = {x["vid"]: x for x in cur.get("rows") or []}
    for x in got:
        rs[x["vid"]] = x
    cur.update(acc=acc, at=_now(), rows=list(rs.values()), parts=int(parts or 1), part=int(part or 1))
    if summary:
        cur["summary"] = summary
    _st().state_set(PLAN_KEY.format(acc), cur)
    return {"ok": True, "acc": acc, "kept": len(got), "total": len(rs)}


def plan(acc: str) -> Dict:
    return dict(_st().state_get(PLAN_KEY.format(acc)) or {})


def done_rows(acc: str) -> List[Dict]:
    return [d for d in (_st().state_get(DONE_KEY.format(acc)) or {}).get("rows") or [] if isinstance(d, dict)]


#: 12-03 오후 감독 3: 묶음 단위로 누른다 — 역마진(원가 확실 · 인상 30% 이하) → 역마진 인상 30%↑(따로) → 마진 미달
BANDS = ("neg", "neg_big", "low")
BAND_KO = {"neg": "역마진(인상 30% 이하)", "neg_big": "역마진 · 인상 30%↑(따로)", "low": "마진 미달"}
BIG_PCT = 30.0


def band_of(x: Dict) -> str:
    if x.get("neg"):
        return "neg_big" if float(x.get("pct") or 0) > BIG_PCT else "neg"
    return "low"


def targets(acc: str, *, p: Optional[Dict] = None, band: str = "") -> List[Dict]:
    """보낼 줄 — 묶음(`band`)마다 1건 먼저 = 그 묶음에서 인상 폭 가장 작은 줄 · 나머지 인상 폭 작은 순. 보내고 안 되돌린 줄은 뺀다.
    `band` 없음 = 옛 순서(역마진 → 마진 미달 — 한꺼번에)."""
    p = p if p is not None else plan(acc)
    sent = {d.get("vid") for d in done_rows(acc) if not d.get("reverted")}
    c = [x for x in p.get("rows") or [] if isinstance(x, dict) and x.get("vid") not in sent]
    if band:
        c = [x for x in c if band_of(x) == band]
    if not c:
        return []
    first = min(c, key=lambda x: (float(x.get("pct") or 0), str(x.get("vid"))))
    rest = sorted([x for x in c if x is not first], key=lambda x: (not x.get("neg"), float(x.get("pct") or 0), str(x.get("vid"))))
    return [first] + rest


def _uploader(acc: str):
    from src.pipeline.coupang_replicate import _account_creds
    from src.uploaders.coupang_uploader import CoupangUploader
    a, s, v = _account_creds(acc)
    return CoupangUploader(access_key=a, secret_key=s, vendor_id=v, account=acc)


def _now_price(up, vid: str) -> Optional[int]:
    res = up._api_request("GET", VI_PATH.format(vid=vid) + "/inventories")
    if not isinstance(res, dict) or "error" in res or not isinstance(res.get("data"), dict):
        return None
    try:
        return int(res["data"].get("salePrice"))
    except (TypeError, ValueError):
        return None


def _set_price(up, vid: str, price: int) -> Dict:
    res = up._api_request("PUT", VI_PATH.format(vid=vid) + f"/prices/{int(price)}?forceSalePriceUpdate=true")
    ok = isinstance(res, dict) and "error" not in res and str(res.get("code") or "").upper() not in ("ERROR",)
    return {"ok": ok, "raw": "" if ok else str((res or {}).get("error") or (res or {}).get("message") or res)[:400]}


def _go_one(up, t: Dict) -> Dict:
    now = _now_price(up, t["vid"])
    if now is not None and now >= int(t["fit"]):
        return {"ok": True, "raw": f"이미 {now:,}원(맞춘가 {int(t['fit']):,}원 이상) — 건너뜀", "before": now, "skipped": True}
    r = _set_price(up, t["vid"], int(t["fit"]))
    if not r["ok"]:
        return {"ok": False, "raw": r["raw"], "before": now}
    after = _now_price(up, t["vid"])
    return {"ok": after == int(t["fit"]) if after is not None else True, "before": now if now is not None else t.get("sale"),
            "after": after, "raw": "" if after in (None, int(t["fit"])) else f"보냈는데 다시 읽은 값이 {after:,}원"}


def _revert_one(up, t: Dict) -> Dict:
    r = _set_price(up, t["vid"], int(t.get("before") or t.get("sale")))
    return {"ok": r["ok"], "raw": r["raw"]}


_RUNNER: Dict = {}


def start(acc: str, confirm: int, by: str, *, by_uid: str = "", revert: bool = False, runner=None, band: str = "") -> Dict:
    from src.services import durable_job as DJ
    if acc not in ACCOUNTS:
        return {"ok": False, "error": "그런 계정이 없어요."}
    key = RUN_KEY.format(acc)
    if DJ.status(key).get("state") == "running":
        return {"ok": False, "error": "이미 도는 중이에요."}
    if band and band not in BANDS:
        return {"ok": False, "error": "그런 묶음이 없어요."}
    tg = [d for d in done_rows(acc) if not d.get("reverted") and not d.get("skipped")] if revert else targets(acc, band=band)
    if not tg:
        return {"ok": False, "error": "되돌릴 줄이 없어요." if revert else "보낼 줄이 없어요."}
    if int(confirm) != len(tg):
        return {"ok": False, "error": f"건수가 바뀌었어요(지금 {len(tg)}건) — 화면을 새로 고친 뒤 다시 눌러 주세요."}
    if runner is not None:
        _RUNNER[acc] = runner
    DJ.begin(key, KIND, {"acc": acc, "revert": bool(revert), "band": band, "total": len(tg), "by": str(by or "")[:200],
                         "targets": [{k: t.get(k) for k in _KEEP + ("before",)} for t in tg], "done": [], "stop": False}, by_uid=by_uid)
    return {"ok": True, "total": len(tg)}


def _code(raw: str) -> str:
    s = str(raw or "")
    for k in ("승인", "권한", "403", "401", "429", "가격", "price", "Price"):
        if k in s:
            return k
    return s[:40]


def _step(key: str, rec: Dict, deadline: float, *, up=None) -> Dict:
    acc = str(rec.get("acc") or "")
    runner = _RUNNER.get(acc)
    if runner is None:
        up = up or _uploader(acc)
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
        cur.setdefault("done", []).append({**{k: t.get(k) for k in _KEEP}, "ok": bool(r.get("ok")), "raw": r.get("raw", ""),
                                           "before": r.get("before", t.get("before", t.get("sale"))), "after": r.get("after"),
                                           "skipped": bool(r.get("skipped")), "code": "" if r.get("ok") else _code(r.get("raw"))})
        dn = cur["done"]
        halt = ""
        if len(dn) == FIRST_PROBE and not dn[-1]["ok"] and len(tg) > FIRST_PROBE:
            halt = "first_fail"
        elif len(dn) >= SAME_REASON_STOP and all(not d["ok"] for d in dn[-SAME_REASON_STOP:]) \
                and len({d.get("code") for d in dn[-SAME_REASON_STOP:]}) == 1 and len(dn) < len(tg):
            halt = "same_reason"
        cur["progress"] = {"n": len(dn), "total": len(tg), "label": f"{'되돌리기 — ' if cur.get('revert') else ''}쿠팡 값 맞추기 {len(dn):,}/{len(tg):,}"}
        if halt:
            cur.update(state="stopped", stopped_at=_now(), halt=halt, halt_raw=str(dn[-1].get("raw") or "")[:400],
                       halt_why=("첫 1건이 실패해서 멈췄어요" if halt == "first_fail" else f"같은 사유 실패가 연속 {SAME_REASON_STOP}건이라 멈췄어요"))
            _st().state_set(key, cur)
            return _finish(cur)
        _st().state_set(key, cur)
        rec = cur
    return rec


def _finish(rec: Dict) -> Dict:
    acc = str(rec.get("acc") or "")
    rec["finished_at"] = _now()
    dn = rec.get("done") or []
    rec["tally"] = f"성공 {sum(1 for d in dn if d.get('ok') and not d.get('skipped'))} · 건너뜀 {sum(1 for d in dn if d.get('skipped'))} · 실패 {sum(1 for d in dn if not d.get('ok'))} / {rec.get('total')}"
    acc_rows = done_rows(acc)
    ok = [d for d in dn if d.get("ok")]
    if rec.get("revert"):
        back = {d["vid"] for d in ok}
        for d in acc_rows:
            if d.get("vid") in back:
                d["reverted"] = True
    else:
        acc_rows += [{**d, "at": rec["finished_at"]} for d in ok]
    _st().state_set(DONE_KEY.format(acc), {"rows": acc_rows})
    _st().state_set(RUN_KEY.format(acc), rec)
    return rec


def run_state(acc: str) -> Dict:
    from src.services import durable_job as DJ
    return DJ.status(RUN_KEY.format(acc))


def view(acc: str) -> Dict:
    p = plan(acc)
    tg = targets(acc, p=p) if p.get("rows") is not None else []
    bands = []
    for b in BANDS:
        bt = targets(acc, p=p, band=b) if p.get("rows") is not None else []
        bands.append({"band": b, "label": BAND_KO[b], "n": len(bt), "first": bt[0] if bt else None})
    return {"acc": acc, "label": ACC_KO.get(acc, acc), "at": p.get("at"), "summary": p.get("summary") or {},
            "n": len(tg), "neg_n": sum(1 for x in tg if x.get("neg")), "rows": tg[:20], "bands": bands,
            "undo": sum(1 for d in done_rows(acc) if not d.get("reverted") and not d.get("skipped")),
            "run": {k: v for k, v in run_state(acc).items() if k != "targets"}}


# 오너 12-03 15:41 「값 올리게 해라」 — 쿠팡 자동 값 올리기는 오라클 값 지킴(pguard)의 자동 단계가 한다(같은 길 · 링크·변형·통화 확인 · 인상 30% 이하).
#   그 결과(계정 · 올린 수 · 멈춘 사유)를 op `cp_auto_report`로 받아 하루 요약에 한 줄로 싣는다.
AUTO_KEY = "cp_sale:auto:{}"


def auto_report(acc: str, rep: Dict) -> Dict:
    if acc not in ACCOUNTS:
        return {"ok": False, "why": "그런 계정이 없어요"}
    keep = {k: rep.get(k) for k in ("at", "ok", "fail", "skip", "total", "cap", "halt", "halt_why", "probe", "watch_bad") if k in rep}
    keep["at"] = keep.get("at") or _now()
    _st().state_set(AUTO_KEY.format(acc), {"last": keep})
    return {"ok": True, "acc": acc}


def auto_line() -> str:
    parts = []
    for acc in ACCOUNTS:
        last = (_st().state_get(AUTO_KEY.format(acc)) or {}).get("last") or {}
        if not last:
            continue
        t = f"쿠팡 {ACC_KO[acc]} 자동으로 올린 {last.get('ok', 0)}건"
        if last.get("halt"):
            t += f"(멈춤: {last.get('halt_why') or last.get('halt')})"
        parts.append(t)
    return " · ".join(parts)


def _register():
    from src.services import durable_job as DJ
    DJ.register(KIND, lambda key, rec, deadline: _step(key, rec, deadline))


_register()
