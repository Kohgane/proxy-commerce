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

from src.services.sale_margin_guard import DOMESTIC_HOLD, domestic_krw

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
READBACK_WAIT = 2.0                                                   # 보낸 뒤 다시 읽기가 옛 값이면 이만큼 기다려 한 번 더
_KEEP = ("sid", "vid", "name", "opt", "sale", "fit", "be", "neg", "pct", "cost", "cur", "src")   # src = 소싱처 주소 있음(오라클 sid_src)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _st():
    from src.db import image_translate_queue_pg as st
    return st


def _clean(r: Dict) -> Optional[Dict]:
    if not isinstance(r, dict) or domestic_krw(r) or not str(r.get("vid") or "").isdigit():
        return None
    try:
        sale, fit = int(r.get("sale") or 0), int(r.get("fit") or 0)
    except (TypeError, ValueError):
        return None
    if sale <= 0 or fit <= sale:
        return None
    out = {k: r.get(k) for k in _KEEP}
    out.update(vid=str(r["vid"]), sid=str(r.get("sid") or ""), name=str(r.get("name") or "")[:80], opt=str(r.get("opt") or "")[:40],
               sale=sale, fit=fit, neg=bool(r.get("neg")), pct=round((fit - sale) / sale * 100, 1), src=bool(r.get("src")))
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
    from src.services import row_drop as RD                       # 12-04 오후 감독 2: 오너가 이 목록에서 뺀 줄(화면·자동 둘 다 안 고름)
    dropped = RD.ids(RD.scope("cp", acc))
    c = [x for x in p.get("rows") or [] if isinstance(x, dict) and not domestic_krw(x)
         and x.get("vid") not in sent and str(x.get("vid")) not in dropped]
    if band:
        c = [x for x in c if band_of(x) == band]
    if not c:
        return []
    first = min(c, key=lambda x: (float(x.get("pct") or 0), str(x.get("vid"))))
    rest = sorted([x for x in c if x is not first], key=lambda x: (not x.get("neg"), float(x.get("pct") or 0), str(x.get("vid"))))
    return [first] + rest


def drop(acc: str, vids, why: str, by: str = "") -> Dict:
    """12-04 오후 감독 2: 쿠팡 값 맞추기 목록에서 한 줄 빼기(사유) — 화면·자동 둘 다 다음부터 안 고름 · 마켓 전송 0."""
    from src.services import row_drop as RD
    if acc not in ACCOUNTS:
        return {"ok": False, "error": "그런 계정이 없어요"}
    want = {str(v) for v in (vids or []) if str(v).strip()}
    names = {str(x.get("vid")): f"{x.get('name') or ''} {x.get('opt') or ''}".strip() for x in plan(acc).get("rows") or [] if str(x.get("vid")) in want}
    return RD.drop(RD.scope("cp", acc), want, why, by, names)


def undrop(acc: str, vids) -> Dict:
    from src.services import row_drop as RD
    if acc not in ACCOUNTS:
        return {"ok": False, "error": "그런 계정이 없어요"}
    return RD.undrop(RD.scope("cp", acc), vids)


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
        value = res["data"].get("salePrice")
        if isinstance(value, bool):
            return None
        price = int(value)
        return price if price > 0 and str(price) == str(value) else None
    except (TypeError, ValueError):
        return None


def _set_price(up, vid: str, price: int) -> Dict:
    res = up._api_request("PUT", VI_PATH.format(vid=vid) + f"/prices/{int(price)}?forceSalePriceUpdate=true")
    ok = isinstance(res, dict) and "error" not in res and str(res.get("code") or "").upper() not in ("ERROR",)
    return {"ok": ok, "raw": "" if ok else str((res or {}).get("error") or (res or {}).get("message") or res)[:400]}


def _go_one(up, t: Dict) -> Dict:
    if domestic_krw(t):
        return {"ok": True, "skipped": True, "raw": DOMESTIC_HOLD}
    now = _now_price(up, t["vid"])
    if now is None:
        return {"ok": False, "raw": "전송 전 현재 판매가 조회 실패 — 보내지 않음", "before": None}
    if now is not None and t.get("sale") and now != int(t["sale"]):     # 12-04 감독 3: 목록 만든 뒤 다른 손(값 지킴·사다리·오너)이 바꾼 줄
        return {"ok": True, "raw": f"다른 손이 바꿈 — 건너뜀(판매가 목록 {int(t['sale']):,} → 지금 {now:,})", "before": now, "skipped": True}
    if now is not None and now >= int(t["fit"]):
        return {"ok": True, "raw": f"이미 {now:,}원(맞춘가 {int(t['fit']):,}원 이상) — 건너뜀", "before": now, "skipped": True}
    r = _set_price(up, t["vid"], int(t["fit"]))
    if not r["ok"]:
        return {"ok": False, "raw": r["raw"], "before": now}
    after = _now_price(up, t["vid"])
    if after is not None and after != int(t["fit"]):                # 12-04 첫 회: 4건이 바로 다시 읽으면 옛 값 — 쿠팡 반영이 늦을 수 있어 한 번 더
        time.sleep(READBACK_WAIT)
        after = _now_price(up, t["vid"])
    return {"ok": after == int(t["fit"]), "before": now,
            "after": after, "raw": ("보낸 뒤 판매가 조회 실패 — 반영 결과 미확인" if after is None
                                    else "" if after == int(t["fit"]) else f"보냈는데 다시 읽은 값이 {after:,}원")}


def _revert_one(up, t: Dict) -> Dict:
    want = int(t.get("before") or t.get("sale"))
    current = _now_price(up, t["vid"])
    expected = t.get("after") if t.get("after") is not None else t.get("fit")
    if current is None or expected is None:
        return {"ok": False, "raw": "되돌리기 전 가격 대조 근거 없음 — 보내지 않음", "after": current}
    if current != int(expected):
        return {"ok": False, "raw": "다른 손이 가격을 바꿈 — 되돌리지 않음", "after": current}
    r = _set_price(up, t["vid"], want)
    if not r["ok"]:
        return {"ok": False, "raw": r["raw"]}
    after = _now_price(up, t["vid"])                               # 12-04 감독 3: 되돌리기도 보낸 뒤 다시 읽어 대조
    if after != want:
        return {"ok": False, "raw": ("되돌림 뒤 가격 조회 실패 — 결과 미확인" if after is None
                                       else f"되돌림 대조 실패 — 다시 읽은 값 {after:,}원(기대 {want:,}원)"), "after": after}
    return {"ok": True, "raw": "", "after": after}


_RUNNER: Dict = {}


def start(acc: str, confirm, by: str, *, by_uid: str = "", revert: bool = False, runner=None, band: str = "",
          only: Optional[List[Dict]] = None, auto: bool = False) -> Dict:
    from src.services import durable_job as DJ
    if acc not in ACCOUNTS:
        return {"ok": False, "error": "그런 계정이 없어요."}
    key = RUN_KEY.format(acc)
    if DJ.status(key).get("state") == "running":
        return {"ok": False, "error": "이미 도는 중이에요."}
    if band and band not in BANDS:
        return {"ok": False, "error": "그런 묶음이 없어요."}
    if revert:
        tg = [d for d in done_rows(acc) if not d.get("reverted") and not d.get("skipped")]
    else:
        tg = [x for x in only if not domestic_krw(x)] if only is not None else targets(acc, band=band)
    if not tg:
        return {"ok": False, "error": "되돌릴 줄이 없어요." if revert else "보낼 줄이 없어요."}
    if confirm is not None and int(confirm) != len(tg):
        return {"ok": False, "error": f"건수가 바뀌었어요(지금 {len(tg)}건) — 화면을 새로 고친 뒤 다시 눌러 주세요."}
    if runner is not None:
        _RUNNER[acc] = runner
    DJ.begin(key, KIND, {"acc": acc, "revert": bool(revert), "band": band, "auto": bool(auto), "total": len(tg), "by": str(by or "")[:200],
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
    ok = [d for d in dn if d.get("ok") and not d.get("skipped")]
    if rec.get("revert"):
        back = {d["vid"] for d in ok}
        for d in acc_rows:
            if d.get("vid") in back:
                d["reverted"] = True
    else:
        acc_rows += [{**d, "at": rec["finished_at"]} for d in ok]
    _st().state_set(DONE_KEY.format(acc), {"rows": acc_rows})
    _st().state_set(RUN_KEY.format(acc), rec)
    if rec.get("auto"):
        _auto_finish(acc, rec)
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
            "dropped": __import__("src.services.row_drop", fromlist=["listing"]).listing(f"cp:{acc}"),
            "run": {k: v for k, v in run_state(acc).items() if k != "targets"}}


# 오너 12-03 15:41 「값 올리게 해라」 → 12-04 감독 2: 쿠팡 자동 값 올리기를 **이 길**(앱 쿠팡 값 맞추기)로.
#   12-03엔 오라클 값 지킴(pguard)의 자동 단계였는데, 그 길은 쇼피파이 주소로 값을 다시 셀 수 있는 상품만 다뤄 50 중 1건만 올렸다(49 건너뜀)
#   · 계정 번갈이 + 오라클 무거운 일에 밀려 우주대행이 한 번도 안 떴다 → 앱 10분 틱이 두 계정을 따로 돌린다(오라클 자동 단계는 끔).
#   조건(오너 그대로): 역마진·마진 미달 · 원가 확실(오라클 판정 목록 · AV86 뺌 · MARGIN27 값 반영) · 인상 30% 이하 · 소싱처 주소 있는 줄(`src`).
#   같은 날 두 번 안 건드림: ① 상품(sid)마다 자동이 올린 날 기록 — 같은 날 다시 안 고름 ② 보내기 직전 지금 값 ≠ 목록 값이면 건너뜀
#   (값 지킴·LADDERDOWN·오너 손이 목록 뒤에 바꾼 줄) ③ 목록 자체가 값 지킴이 24시간 안에 본 상품을 뺌(오라클).
#   안전: 1건 먼저(보낸 뒤 다시 읽어 맞춘가인지 · 아니면 멈춤) · 같은 사유 5건 멈춤 · 되돌리기 = 원래 값(다시 읽어 대조) ·
#   첫 회 계정마다 50건 → 결과 원문 보고 뒤 상한 풀기(op `cp_auto_cap` 0) · 2시간 뒤 그 상품들 「승인완료」 다시 읽기.
AUTO_KEY = "cp_sale:auto:{}"
AUTO_FIRST_CAP = 50
AUTO_MAX_PCT = 30.0
AUTO_PLAN_MAX_H = 72
AUTO_HOUR_KST = 10
WATCH_SEC = 2 * 3600
SP_PATH = "/v2/providers/seller_api/apis/api/v1/marketplace/seller-products/{sid}"


def _kst_day(at: Optional[str] = None) -> str:
    from datetime import timedelta
    try:
        base = datetime.fromisoformat(at) if at else datetime.now(timezone.utc)
    except ValueError:
        base = datetime.now(timezone.utc)
    return (base + timedelta(hours=9)).strftime("%Y-%m-%d")


def auto_state(acc: str) -> Dict:
    return dict(_st().state_get(AUTO_KEY.format(acc)) or {})


def set_auto_cap(acc: str, cap: int) -> Dict:
    if acc not in ACCOUNTS:
        return {"ok": False, "why": "그런 계정이 없어요"}
    a = auto_state(acc)
    a["cap"] = max(0, int(cap))
    _st().state_set(AUTO_KEY.format(acc), a)
    return {"ok": True, "acc": acc, "cap": a["cap"]}


def auto_targets(acc: str, p: Optional[Dict] = None) -> Dict:
    """`{rows, why}` — 조건에 맞는 줄(1건 먼저 = 인상 폭 가장 작은 줄) · 뺀 사유별 수."""
    from collections import Counter
    a = auto_state(acc)
    today = _kst_day()
    touched = {s for s, d in (a.get("touched") or {}).items() if d == today}
    why: Counter = Counter()
    rows = []
    for x in targets(acc, p=p):
        b = band_of(x)
        if b == "neg_big" or float(x.get("pct") or 0) > AUTO_MAX_PCT:
            why["인상 30% 넘음(따로 누름)"] += 1
        elif not x.get("src"):
            why["소싱처 주소 없음"] += 1
        elif str(x.get("sid") or "") in touched:
            why["오늘 자동이 이미 올린 상품"] += 1
        else:
            rows.append(x)
    if rows:
        first = min(rows, key=lambda x: (float(x.get("pct") or 0), str(x.get("vid"))))
        rows = [first] + [x for x in rows if x is not first]
    return {"rows": rows, "why": dict(why)}


def auto_run(acc: str, *, force: bool = False) -> Dict:
    """하루 한 번(KST) · 도는 중이면 안 함 · 목록이 72시간 넘게 오래면 안 함(보고) · 첫 회 상한 50."""
    from datetime import timedelta
    if acc not in ACCOUNTS:
        return {"ok": False, "why": "그런 계정이 없어요"}
    a = auto_state(acc)
    today = _kst_day()
    if a.get("day") == today and not force:
        return {"ok": False, "why": "오늘 이미 돌았어요", "day": today}
    if run_state(acc).get("state") == "running":
        return {"ok": False, "why": "다른 값 맞추기가 도는 중"}
    p = plan(acc)
    try:
        age_h = (datetime.now(timezone.utc) - datetime.fromisoformat(str(p.get("at")))).total_seconds() / 3600
    except (TypeError, ValueError):
        age_h = 1e9
    if age_h > AUTO_PLAN_MAX_H:
        a.update(day=today, last={"at": _now(), "ok": 0, "skip": 0, "fail": 0, "total": 0,
                                  "halt": "stale", "halt_why": f"목록이 {age_h:.0f}시간 전 것 — 오라클 판정 목록을 다시 받아야 함"})
        _st().state_set(AUTO_KEY.format(acc), a)
        return {"ok": False, "why": a["last"]["halt_why"]}
    if int(p.get("part") or 1) < int(p.get("parts") or 1):          # 12-04 첫 회: 8조각 중 7조각만 들어온 때 돌았다 — 다 받은 뒤에만
        return {"ok": False, "why": f"목록 받는 중({p.get('part')}/{p.get('parts')}조각) — 다 받으면 돈다(오늘 안 막음)"}
    if (p.get("rows") or []) and not any("src" in x for x in p["rows"] if isinstance(x, dict)):
        return {"ok": False, "why": "옛 목록(소싱처 주소 칸 없음) — 오라클이 주소 칸을 넣어 다시 보내면 돈다(오늘 안 막음)"}
    cap = int(a.get("cap", AUTO_FIRST_CAP))
    at = auto_targets(acc, p=p)
    tg = at["rows"][:cap] if cap else at["rows"]
    a.update(day=today, started=_now(), n=len(tg), cap=cap, excluded=at["why"])
    _st().state_set(AUTO_KEY.format(acc), a)
    if not tg:
        a["last"] = {"at": _now(), "ok": 0, "skip": 0, "fail": 0, "total": 0, "halt": "", "halt_why": "", "excluded": at["why"]}
        _st().state_set(AUTO_KEY.format(acc), a)
        return {"ok": True, "n": 0, "excluded": at["why"]}
    out = start(acc, None, "자동(오너 12-03 승인 · 앱 쿠팡 값 맞추기 길)", only=tg, auto=True)
    return {**out, "cap": cap, "excluded": at["why"]}


def _auto_finish(acc: str, rec: Dict) -> None:
    dn = rec.get("done") or []
    a = auto_state(acc)
    today = _kst_day()
    ok = [d for d in dn if d.get("ok") and not d.get("skipped")]
    from datetime import timedelta
    keep_from = _kst_day((datetime.now(timezone.utc) - timedelta(days=7)).isoformat())
    touched = {s: d for s, d in (a.get("touched") or {}).items() if d >= keep_from}   # 7일 넘은 기록은 버림(칸이 커지지 않게)
    for d in dn:
        if d.get("sid"):
            touched[str(d["sid"])] = today
    a["touched"] = touched
    w = dict(a.get("watch") or {})
    for d in ok:
        if d.get("sid"):
            w[str(d["sid"])] = rec.get("finished_at") or _now()
    a["watch"] = w
    a["last"] = {"at": rec.get("finished_at"), "ok": len(ok), "skip": sum(1 for d in dn if d.get("skipped")),
                 "fail": sum(1 for d in dn if not d.get("ok")), "total": rec.get("total"), "halt": rec.get("halt") or "",
                 "halt_why": rec.get("halt_why") or "", "halt_raw": str(rec.get("halt_raw") or "")[:300], "cap": a.get("cap"),
                 "probe": (dn[0].get("vid") if dn else ""), "excluded": a.get("excluded") or {}}
    _st().state_set(AUTO_KEY.format(acc), a)


def watch_tick(acc: str, *, up=None, now: Optional[datetime] = None) -> Dict:
    """올린 지 2시간 지난 상품을 다시 읽어 상태 — 「승인완료」가 아니면 목록(되돌리기는 사람 판단)."""
    a = auto_state(acc)
    w = dict(a.get("watch") or {})
    now = now or datetime.now(timezone.utc)
    due = [s for s, t in w.items() if (now - datetime.fromisoformat(t)).total_seconds() >= WATCH_SEC][:40]
    if not due:
        return {"checked": 0}
    up = up or _uploader(acc)
    res_ = dict(a.get("watch_result") or {})
    for s in due:
        r = up._api_request("GET", SP_PATH.format(sid=s))
        st = str(((r or {}).get("data") or {}).get("statusName") or "") if isinstance(r, dict) and "error" not in r else \
            "다시 읽기 실패: " + str((r or {}).get("error") if isinstance(r, dict) else r)[:80]
        res_[s] = st
        w.pop(s, None)
    a.update(watch=w, watch_result=res_)
    last = dict(a.get("last") or {})
    last["watch_ok"] = sum(1 for v in res_.values() if v == "승인완료")
    last["watch_bad"] = [f"{k}:{v}" for k, v in res_.items() if v != "승인완료"][:30]
    a["last"] = last
    _st().state_set(AUTO_KEY.format(acc), a)
    return {"checked": len(due)}


def tick() -> Dict:
    """앱 10분 틱 — 두 계정 따로: 2시간 지켜보기 · KST 10시 뒤 하루 한 번 자동."""
    from datetime import timedelta
    out = {}
    kst_h = (datetime.now(timezone.utc) + timedelta(hours=9)).hour
    for acc in ACCOUNTS:
        try:
            out[acc] = {"watch": watch_tick(acc)}
            if kst_h >= AUTO_HOUR_KST and auto_state(acc).get("day") != _kst_day():
                out[acc]["auto"] = auto_run(acc)
        except Exception as exc:                                   # noqa: BLE001 — 한 계정이 다른 계정을 막지 않는다
            logger.warning("[쿠팡 자동 값 올리기] %s: %s", acc, exc)
            out[acc] = {"error": str(exc)[:200]}
    return out


def auto_report(acc: str, rep: Dict) -> Dict:
    """옛 길(오라클 값 지킴 자동 단계)의 보고 — 12-04부터 오라클 자동 단계는 끔. 들어오면 따로 남김(덮지 않음)."""
    if acc not in ACCOUNTS:
        return {"ok": False, "why": "그런 계정이 없어요"}
    a = auto_state(acc)
    a["pguard_report"] = {k: rep.get(k) for k in ("at", "ok", "fail", "skip", "total", "cap", "halt", "halt_why", "probe", "watch_bad") if k in rep}
    _st().state_set(AUTO_KEY.format(acc), a)
    return {"ok": True, "acc": acc}


def auto_line() -> str:
    parts = []
    for acc in ACCOUNTS:
        last = auto_state(acc).get("last") or {}
        if not last:
            continue
        t = f"쿠팡 {ACC_KO[acc]} 자동으로 올린 {last.get('ok', 0)}건(건너뜀 {last.get('skip', 0)} · 실패 {last.get('fail', 0)})"
        if last.get("halt"):
            t += f" · 멈춤: {last.get('halt_why') or last.get('halt')}"
        if last.get("watch_bad"):
            t += f" · 2시간 뒤 승인완료 아님 {len(last['watch_bad'])}"
        parts.append(t)
    return " · ".join(parts)


def _register():
    from src.services import durable_job as DJ
    DJ.register(KIND, lambda key, rec, deadline: _step(key, rec, deadline))


_register()
