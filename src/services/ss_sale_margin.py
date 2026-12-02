"""오너 12-02 오후 감독 1·2 — **판매중** 줄 마진 전수(지금 손해로 팔리는 줄) · 판매중 값 맞추기 · 품절 처리 · 자리 비우기.

  · 판정은 판매 재개 목록과 **같은 함수**(`smartstore_relist._judge_row` — 현재가 실측·관부가세·배송·수수료·변형 최고 원가 ·
    팔린 줄은 하한 15%). 원가·소싱처는 같은 장부(`relist_ledger` — 판매중 줄도 12-02부터 같은 파일로 들어온다).
  · 결과(읽기만 · 저장): 마진 하한 미만 · 그중 역마진(팔면 손해) · 현재가 미확인 · 소싱처 품절·내려감인데 판매중 · 중복 판매중 ·
    다시 등록 묶음의 옛 줄(손검수 대분류 틀림).
  · 보내기(오너 탭 · 두 번 누름 · 1건 먼저 · 같은 사유 연속 5건 멈춤 · 되돌리기):
      price   = 판매중 값 맞추기 — 지금가 → 맞춘가(현재가 확인된 줄만 · 역마진 줄 맨 위). 판매 상태는 그대로.
      soldout = 품절 처리 — 소싱처 **품절** 줄의 재고를 0으로(판매중지 아님 · 되돌리기 = 원래 재고).
      free    = 자리 비우기 — 소싱처에서 **내려간** 줄 · 같은 상품 중복 판매중 줄 → 판매중지(되돌리기 = 판매 재개).
                다시 등록 묶음의 옛 판매중 줄은 세기만(다시 등록이 새 줄 확인 뒤 옛 줄을 판매중지 — 자리 ±0, 따로 비우면 상품이 잠깐 사라짐).
  · 값 바꾼 줄·품절 처리 줄은 2시간 지켜보기(`ss_relist_watch`).
  · 권한: 셰고가 판매중 줄은 국내 출고지라 가격 수정이 권한에 걸리는지 모른다 — 「1건 먼저」가 확인이고, 네이버가 salesAuthority로
    답하면 이 작업만 「권한 뒤」로 잠근다(판매 재개 잠금과 같은 규칙 · 성공 한 건이면 풀림).
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

PLAN_KEY = "ss_sale_margin:plan:{}"
RUN_KEY = "ss_sale_fix:run:{}"
DONE_KEY = "ss_sale_fix:done:{}"
KIND = "ss_sale_fix"
MODES = ("price", "soldout", "free")
MODE_KO = {"price": "판매중 값 맞추기", "soldout": "품절 처리", "free": "자리 비우기"}
PAGE = 500
MAX_PAGES = 10


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _st():
    from src.db import image_translate_queue_pg as st
    return st


def fetch_sale(up) -> Dict:
    """판매중 전수 — 판매 재개 목록과 같은 칸(+ 재고)."""
    rows, total, err = [], None, ""
    for page in range(1, MAX_PAGES + 1):
        res = up._api_request("POST", "/v1/products/search", data={"productStatusTypes": ["SALE"], "page": page, "size": PAGE})
        if not isinstance(res, dict) or "error" in res:
            err = str((res or {}).get("error") if isinstance(res, dict) else res)[:300]
            break
        total = res.get("totalElements", total)
        contents = res.get("contents") or []
        for c in contents:
            for ch in (c or {}).get("channelProducts") or []:
                if str(ch.get("statusType") or "SALE") != "SALE":
                    continue
                rows.append({"origin_no": str((c or {}).get("originProductNo") or ch.get("originProductNo") or ""),
                             "channel_no": str(ch.get("channelProductNo") or ""), "name": str(ch.get("name") or ""),
                             "sale_price": ch.get("discountedPrice") or ch.get("salePrice"), "list_price": ch.get("salePrice"),
                             "reg": str(ch.get("regDate") or ""), "modified": str(ch.get("modifiedDate") or ""),
                             "rep_image": str(((ch.get("representativeImage") or {}).get("url")) or ""),
                             "stock": ch.get("stockQuantity"), "category": str(ch.get("wholeCategoryName") or ""),
                             "seller_code": str(ch.get("sellerManagementCode") or (c or {}).get("sellerManagementCode") or "")})
        if len(contents) < PAGE:
            break
    return {"ok": not err, "rows": rows, "total": total, "error": err,
            "complete": (not err) and total is not None and len(rows) >= int(total)}


def _dups(rows: List[Dict]) -> Dict[str, str]:
    """같은 상품이 판매중 두 줄 이상 — 남길 줄(팔린 것 → 먼저 등록한 것) 말고 나머지 채널 → 남길 채널."""
    from src.services import smartstore_relist as SR
    groups: Dict[str, List[Dict]] = {}
    for x in rows:
        k = ("cd:" + str(x.get("seller_code")).strip()) if str(x.get("seller_code") or "").strip() else ""
        k = k or ("nm:" + SR.dup_key(x.get("name")))
        if k in ("nm:", "cd:"):
            continue
        groups.setdefault(k, []).append(x)
    out = {}
    for xs in groups.values():
        if len(xs) < 2:
            continue
        xs = sorted(xs, key=lambda x: (-(int(x.get("sold_ss") or 0) + int(x.get("sold_cp") or 0)), str(x.get("reg") or ""), str(x.get("channel_no"))))
        for x in xs[1:]:
            out[str(x["channel_no"])] = str(xs[0]["channel_no"])
    return out


def build_plan(store: str, *, up=None, fetched: Optional[Dict] = None) -> Dict:
    """읽기만(네이버 조회 · 장부 · 우리 기록) → 저장. 마켓 전송 0."""
    from src.seller_console import smartstore_routing as R
    from src.services import relist_ledger as RL
    from src.services import smartstore_relist as SR
    if fetched is None:
        if up is None:
            from src.uploaders.naver_uploader import NaverSmartStoreUploader
            up = NaverSmartStoreUploader(account=store)
        fetched = fetch_sale(up)
    if not fetched.get("ok") and not fetched.get("rows"):
        return {"ok": False, "error": "판매중 목록을 못 읽었어요 — " + str(fetched.get("error") or "사유 미상")}
    ours = SR._ours_index(store)
    sales = SR._sales_index(ours)
    knife, brands = SR._rules()
    theme = [str(w) for w in (((R.rules().get("stores") or {}).get(store) or {}).get("keywords") or [])]
    led = RL.index(store)
    rereg = SR.rereg_channels(store)
    rows = []
    for r in fetched.get("rows") or []:
        L = RL.find(led, r)
        j = SR._judge_row(r, ours.get(r["channel_no"]), sales.get(r["channel_no"], {"ss": 0, "cp": 0}), knife, brands, theme, L)
        src_state = str((L or {}).get("src_state") or "")
        mon = (((ours.get(r["channel_no"]) or {}).get("ex") or {}).get("monitor") or {})
        if not src_state and isinstance(mon, dict) and (mon.get("in_stock") is False or str(mon.get("change") or "") == "soldout"):
            src_state = "soldout"
        if not src_state and isinstance(mon, dict) and str(mon.get("change") or "") in ("gone", "removed"):
            src_state = "gone"
        m, fl = j.get("margin"), j.get("floor")
        rows.append({k: j.get(k) for k in ("origin_no", "channel_no", "name", "sale_price", "stock", "seller_code", "reg", "cost", "currency",
                                            "cost_src", "cost_live", "cost_note", "margin", "floor", "fit_price", "fit_up", "fit_pct",
                                            "sold_ss", "sold_cp", "tier", "category", "price_ratio", "cost_via")}
                    | {"odd": odd_reason(j)}
                    | {"src_state": src_state, "rereg": bool(rereg.get(r["channel_no"])),
                       "below": m is not None and fl is not None and m < fl, "neg": m is not None and m < 0})
    dup = _dups(rows)
    for x in rows:
        x["dup_of"] = dup.get(str(x["channel_no"]), "")
    rule = R.rules()
    limit = int(rule.get("limit") or 1000)
    out = {"ok": True, "store": store, "at": _now(), "total": fetched.get("total"), "read": len(rows), "complete": bool(fetched.get("complete")),
           "limit": limit, "rows": rows}
    out.update(summary(rows))
    _st().state_set(PLAN_KEY.format(store), out)
    logger.info("[판매중 마진] %s — 판매중 %d · 하한 미만 %d · 역마진 %d · 미확인 %d · 품절 %d · 내려감 %d · 중복 %d", store, len(rows),
                out["below"], out["neg"], out["unmeasured"], out["soldout"], out["gone"], out["dup"])
    return out


def odd_reason(j: Dict) -> str:
    """값 맞추기 보류 사유 — 실측 원가가 이 줄 값이 아닐 수 있다(12-02 오후 손검수: 크리에이티브라이팅 조명 역마진 −555%는
    「변형 모름 → 가장 비싼 변형(묶음) 값」이었다 · 우리는 낱개를 판다). 켤 목록엔 보수적이지만 판매중 값을 올리면 틀린 값이 된다.
    빈 글자 = 그대로 써도 됨."""
    if "price_odd" in (j.get("exclude") or []):
        return "실측 가격 이상(옛 장부 원가와 2배 넘게 다름)"
    via = str(j.get("cost_via") or "")
    if "변형 모름" in via or "최고 원가" in via:
        return "변형을 몰라 가장 비싼 변형 값으로 잼(묶음일 수 있음)"
    return ""


def summary(rows: List[Dict]) -> Dict:
    measured = [x for x in rows if x.get("cost") is not None and x.get("cost_live")]
    return {"n": len(rows), "measured": len(measured),
            "unmeasured": sum(1 for x in rows if x.get("cost") is None or not x.get("cost_live")),
            "no_cost": sum(1 for x in rows if x.get("cost") is None),
            "below": sum(1 for x in rows if x.get("below")), "neg": sum(1 for x in rows if x.get("neg")),
            "below_live": sum(1 for x in measured if x.get("below")), "neg_live": sum(1 for x in measured if x.get("neg")),
            # 값 맞추기 보류(실측 가격 이상 · 변형 최고 원가) — 하한 미만·역마진 중 원가를 믿을 수 있는 줄만 따로
            "below_sure": sum(1 for x in measured if x.get("below") and not x.get("odd")),
            "neg_sure": sum(1 for x in measured if x.get("neg") and not x.get("odd")),
            "odd": sum(1 for x in measured if x.get("below") and x.get("odd")),
            "soldout": sum(1 for x in rows if x.get("src_state") == "soldout"),
            "gone": sum(1 for x in rows if x.get("src_state") == "gone"),
            "dup": sum(1 for x in rows if x.get("dup_of")), "rereg_old": sum(1 for x in rows if x.get("rereg"))}


def plan(store: str) -> Dict:
    return dict(_st().state_get(PLAN_KEY.format(store)) or {})


def done_rows(store: str) -> List[Dict]:
    return [d for d in (_st().state_get(DONE_KEY.format(store)) or {}).get("rows") or [] if isinstance(d, dict)]


_KEEP = ("origin_no", "channel_no", "name", "sale_price", "fit_price", "fit_up", "fit_pct", "margin", "floor", "cost", "currency",
         "cost_src", "stock", "src_state", "dup_of", "neg")


def targets(store: str, mode: str, *, p: Optional[Dict] = None) -> List[Dict]:
    """보낼 줄 — 이미 보내고 안 되돌린 줄은 뺀다."""
    p = p if p is not None else plan(store)
    sent = {(d.get("mode"), d.get("channel_no")) for d in done_rows(store) if not d.get("reverted")}
    rows = [x for x in p.get("rows") or [] if isinstance(x, dict) and (mode, x.get("channel_no")) not in sent]
    if mode == "price":
        # 현재가 확인된 줄만(옛 원가로 값을 바꾸지 않음) · 소싱처 품절·내려감 줄은 빼고(그 줄은 품절 처리·자리 비우기) · 역마진 맨 위
        c = [x for x in rows if x.get("below") and x.get("cost_live") and x.get("fit_price") and x.get("src_state") not in ("soldout", "gone")
             and not x.get("odd")
             and not x.get("dup_of") and not x.get("rereg")]
        c.sort(key=lambda x: (not x.get("neg"), float(x.get("margin") or 0)))
    elif mode == "soldout":
        c = [x for x in rows if x.get("src_state") == "soldout" and not x.get("rereg") and int(x.get("stock") or 0) > 0]
    elif mode == "free":
        c = [x for x in rows if (x.get("src_state") == "gone" or x.get("dup_of")) and not x.get("rereg")]
    else:
        return []
    return [{k: x.get(k) for k in _KEEP} for x in c]


def authority(store: str) -> Dict:
    """이 작업만의 권한 잠금 — 마지막 실행의 마지막 결과가 salesAuthority 실패면 잠근다(성공 한 건이면 풀림)."""
    from src.services import smartstore_relist as SR
    rec = run_state(store)
    last = (rec.get("done") or [None])[-1]
    if not last or last.get("ok") or "salesAuthority" not in str(last.get("raw") or ""):
        return {"locked": False}
    return {"locked": True, "line": SR.guide_line(last.get("raw"), store), "raw": str(last.get("raw") or "")[:300]}


def _set_stock(up, origin_no: str, want: Optional[int], before: Optional[Dict] = None) -> Dict:
    """재고 — want=0이면 0으로(옵션 조합마다 0) · before가 있으면 그 값으로 되돌림. `{ok, before, raw}`."""
    snap: Dict = {}

    def mutate(op):
        oi = (op.get("detailAttribute") or {}).get("optionInfo") or {}
        combos = oi.get("optionCombinations") or []
        snap["stock"] = op.get("stockQuantity")
        snap["combos"] = {str(c.get("id")): c.get("stockQuantity") for c in combos if isinstance(c, dict) and c.get("id") is not None}
        if before is not None:
            new_stock = before.get("stock") if before.get("stock") is not None else op.get("stockQuantity")
            new_combos = [dict(c, stockQuantity=(before.get("combos") or {}).get(str(c.get("id")), c.get("stockQuantity"))) for c in combos]
        else:
            if int(op.get("stockQuantity") or 0) == int(want or 0) and all(int(c.get("stockQuantity") or 0) == 0 for c in combos):
                return None
            new_stock = int(want or 0)
            new_combos = [dict(c, stockQuantity=0) for c in combos]
        change = {"stockQuantity": new_stock}
        if combos:
            da = dict(op.get("detailAttribute") or {})
            da["optionInfo"] = dict(oi, optionCombinations=new_combos)
            change["detailAttribute"] = da
        return change
    r = up._modify_origin(origin_no, mutate)
    if r.get("unchanged"):
        return {"ok": True, "before": snap, "raw": "이미 그 재고"}
    return {"ok": bool(r.get("success")), "before": snap, "raw": "" if r.get("success") else str(r.get("error") or r.get("raw") or "")[:400]}


def _status(up, origin_no: str, st: str) -> Dict:
    res = up._api_request("PUT", f"/v1/products/origin-products/{origin_no}/change-status", data={"statusType": st})
    if not isinstance(res, dict) or "error" in res:
        return {"ok": False, "raw": str((res or {}).get("error") if isinstance(res, dict) else res)[:400]}
    return {"ok": True, "raw": ""}


def _go_one(up, mode: str, t: Dict) -> Dict:
    from src.services import ss_price_relist as PR
    if mode == "price":
        pr = PR._set_price(up, t["origin_no"], int(t["fit_price"]))
        return {"ok": pr.get("ok"), "raw": pr.get("raw", ""), "before_price": pr.get("before")}
    if mode == "soldout":
        sr = _set_stock(up, t["origin_no"], 0)
        return {"ok": sr.get("ok"), "raw": sr.get("raw", ""), "before_stock": sr.get("before")}
    if mode == "free":
        return _status(up, t["origin_no"], "SUSPENSION")
    return {"ok": False, "raw": "모르는 작업"}


def _revert_one(up, mode: str, t: Dict) -> Dict:
    from src.services import ss_price_relist as PR
    if mode == "price":
        pr = PR._set_price(up, t["origin_no"], int(t["before_price"]))
        return {"ok": pr.get("ok"), "raw": pr.get("raw", "")}
    if mode == "soldout":
        sr = _set_stock(up, t["origin_no"], None, before=t.get("before_stock") or {})
        return {"ok": sr.get("ok"), "raw": sr.get("raw", "")}
    if mode == "free":
        return _status(up, t["origin_no"], "SALE")
    return {"ok": False, "raw": "모르는 작업"}


_RUNNER: Dict = {}


def start(store: str, mode: str, confirm: int, by: str, *, by_uid: str = "", revert: bool = False, runner=None) -> Dict:
    from src.services import durable_job as DJ
    if mode not in MODES:
        return {"ok": False, "error": "그런 작업이 없어요."}
    key = RUN_KEY.format(store)
    if DJ.status(key).get("state") == "running":
        return {"ok": False, "error": "이미 도는 중이에요."}
    lk = authority(store)
    if lk.get("locked"):
        return {"ok": False, "locked": True, "error": lk.get("line") or "권한이 잠겨 있어요"}
    if revert:
        tg = [d for d in done_rows(store) if d.get("mode") == mode and not d.get("reverted")]
    else:
        tg = targets(store, mode)
    if not tg:
        return {"ok": False, "error": "보낼 줄이 없어요." if not revert else "되돌릴 줄이 없어요."}
    if int(confirm) != len(tg):
        return {"ok": False, "error": f"건수가 바뀌었어요(지금 {len(tg)}건) — 화면을 새로 고친 뒤 다시 눌러 주세요."}
    if runner is not None:
        _RUNNER[store] = runner
    DJ.begin(key, KIND, {"store": store, "mode": mode, "revert": bool(revert), "total": len(tg), "by": str(by or "")[:200],
                         "targets": tg, "done": [], "stop": False}, by_uid=by_uid)
    return {"ok": True, "total": len(tg)}


def _step(key: str, rec: Dict, deadline: float, *, up=None) -> Dict:
    from src.services import smartstore_relist as SR
    store, mode = str(rec.get("store") or ""), str(rec.get("mode") or "")
    runner = _RUNNER.get(store)
    if runner is None:
        if up is None:
            from src.uploaders.naver_uploader import NaverSmartStoreUploader
            up = NaverSmartStoreUploader(account=store)
        runner = (lambda t: _revert_one(up, mode, t)) if rec.get("revert") else (lambda t: _go_one(up, mode, t))   # noqa: E731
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
        cur.setdefault("done", []).append({**{k: t.get(k) for k in ("origin_no", "channel_no", "name", "sale_price", "fit_price", "stock",
                                                                     "before_price", "before_stock")},
                                           "mode": mode, "ok": bool(r.get("ok")), "raw": r.get("raw", ""),
                                           "before_price": r.get("before_price") or t.get("before_price") or t.get("sale_price"),
                                           "before_stock": r.get("before_stock") or t.get("before_stock"),
                                           "code": "" if r.get("ok") else SR.reason_code(r.get("raw"))})
        dn = cur["done"]
        halt = ""
        if len(dn) == SR.FIRST_PROBE and not dn[-1]["ok"] and len(tg) > SR.FIRST_PROBE:
            halt = "first_fail"
        elif len(dn) >= SR.SAME_REASON_STOP and all(not d["ok"] for d in dn[-SR.SAME_REASON_STOP:]) \
                and len({d.get("code") for d in dn[-SR.SAME_REASON_STOP:]}) == 1 and len(dn) < len(tg):
            halt = "same_reason"
        lab = ("되돌리기 — " if cur.get("revert") else "") + MODE_KO.get(mode, mode)
        cur["progress"] = {"n": len(dn), "total": len(tg), "label": f"{lab} {len(dn):,}/{len(tg):,}"}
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
    store, mode = str(rec.get("store") or ""), str(rec.get("mode") or "")
    rec["finished_at"] = _now()
    rec["tally"] = SR.tally(rec)
    acc = done_rows(store)
    ok = [d for d in rec.get("done") or [] if d.get("ok")]
    if rec.get("revert"):
        back = {d["channel_no"] for d in ok}
        for d in acc:
            if d.get("mode") == mode and d.get("channel_no") in back:
                d["reverted"] = True
    else:
        acc += [{**d, "at": rec["finished_at"]} for d in ok]
        if mode in ("price", "soldout"):
            try:                                                   # 값·재고 바꾼 판매중 줄도 2시간 지켜보기(판매중지·금지로 돌아가면 반려 목록)
                from src.services import ss_relist_watch as W
                W.add(store, ok)
            except Exception as exc:                               # noqa: BLE001
                logger.warning("[판매중 고치기] 지켜보기 못 넣음: %s", exc)
    _st().state_set(DONE_KEY.format(store), {"rows": acc})
    _st().state_set(RUN_KEY.format(store), rec)
    return rec


def run_state(store: str) -> Dict:
    from src.services import durable_job as DJ
    return DJ.status(RUN_KEY.format(store))


def view(store: str) -> Dict:
    """화면 재료 — 요약 · 작업별 건수·앞 20줄 · 지난 실행 · 되돌릴 줄."""
    p = plan(store)
    out = {k: v for k, v in p.items() if k != "rows"}
    out["modes"] = {}
    for m in MODES:
        t = targets(store, m, p=p) if p.get("rows") is not None else []
        out["modes"][m] = {"n": len(t), "rows": t[:20], "label": MODE_KO[m],
                           "undo": sum(1 for d in done_rows(store) if d.get("mode") == m and not d.get("reverted"))}
    out["run"] = {k: v for k, v in run_state(store).items() if k not in ("targets",)}
    out["auth"] = authority(store)
    return out


def _register():
    from src.services import durable_job as DJ
    DJ.register(KIND, lambda key, rec, deadline: _step(key, rec, deadline))


_register()
