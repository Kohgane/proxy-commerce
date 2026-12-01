"""오너 12-02 감독 3 — 대분류가 틀린 줄은 **지우지 않고 다시 등록**(새 상품 등록 + 옛 줄은 판매중지로 두고 「대체됨 → 새 번호」).

  · 대상은 손검수로 확실한 묶음만(쿠팡 예측 다리만으로 어긋난 줄은 안 함 — 표본 오탐 절반):
      pet_nail  = 화장품/미용>네일아트에 앉은 반려용품(반려 단서 줄 · 셰고가)
      boardgame = 옛 업로더 기본 리프 「보드게임」에 앉은 줄(고코스모스)
      trayvax   = 생활/건강>쟁반에 앉은 TRAYVAX(같은 대분류로 고칠 수 있는 리드줄 2건 제외)
  · 줄마다 판매 수(우리 주문 기록 — 스마트스토어·쿠팡) · 리뷰 수 · 찜 수. **커머스 API엔 리뷰·찜 수를 읽는 길이 없다**
    (리뷰는 노출 설정 칸뿐) → 블루호스트가 공개 상품 화면에서 읽어 `rereg_load`로 넣은 값만 쓴다. 못 읽은 줄은 「못 읽음」(0으로 치지 않음).
  · 다시 등록 후보 = 판매·리뷰·찜이 **전부 0으로 확인된 줄**. 기록이 있는 줄은 그대로 두고 따로 표시.
  · 등록 한도: 한도 = 판매중·판매대기·품절 합계(볼트 「스마트스토어 등록 한도」 09-03 실측) — 셰고가는 상품이 2,081개인데 한도 1,000 →
    판매중지는 한도에 안 잡힌다. 옛 줄을 판매중지로 두면 자리를 안 먹는다(판매중이던 옛 줄은 새 줄 등록 뒤 판매중지 — 자리 ±0).
  · 새 등록 = 옛 원상품 몸통 그대로(상세·사진·옵션) 위에 카테고리 · 맞춘가(있으면) · 해외 출고지 6칸(판매중 해외 출고지 값 · 돈 칸 낮추지 않음)만 바꿔
    `POST /v2/products`. 사진은 네이버에 이미 올라간 주소 그대로(픽셀 변경 0).
  · 1건 먼저(실패면 멈춤) · 같은 사유 연속 5건 멈춤 · 빈자리 안쪽만 · 권한 잠금이면 안 보냄 · 전송은 오너 탭.
"""
from __future__ import annotations

import logging
import re
import time
from collections import Counter
from datetime import datetime, timezone
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

PLAN_KEY = "ss_rereg:plan:{}"
RUN_KEY = "ss_rereg:run:{}"
MAP_KEY = "ss_rereg:replaced:{}"
LEAF_KEY = "ss_rereg:leaf:{}"
SIG_KEY = "ss_rereg:signals:{}"
KIND = "ss_rereg"
TRAYVAX = re.compile(r"trayvax|트레이백스", re.I)
GROUP_KO = {"pet_nail": "네일아트에 앉은 반려용품", "boardgame": "보드게임 기본 리프", "trayvax": "쟁반에 앉은 TRAYVAX"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _st():
    from src.db import image_translate_queue_pg as st
    return st


def leaf(path: str) -> str:
    return str(path or "").split(">")[-1].strip()


def group_of(row: Dict) -> str:
    now, name = str(row.get("now") or ""), str(row.get("name") or "")
    if "네일" in leaf(now) and "반려 단서" in str(row.get("src") or ""):
        return "pet_nail"
    if leaf(now) == "보드게임":
        return "boardgame"
    if leaf(now) == "쟁반" and TRAYVAX.search(name):
        return "trayvax"
    return ""


def replaced(store: str) -> Dict[str, Dict]:
    """옛 채널 → `{new_channel_no, new_origin_no, at}` — 켤 목록·중복 판정에서 영구히 뺀다."""
    return dict((_st().state_get(MAP_KEY.format(store)) or {}).get("map") or {})


def load(store: str, kind: str, rows: List[Dict]) -> Dict:
    """`rereg_load` — kind=leaf: `{channel_no, leaf_id, leaf_path, why}` · kind=signals: `{channel_no, reviews, wish}`(블루호스트가 읽은 값)."""
    key = LEAF_KEY if kind == "leaf" else SIG_KEY if kind == "signals" else ""
    if not key:
        return {"ok": False, "why": "kind는 leaf·signals만"}
    cur = dict((_st().state_get(key.format(store)) or {}).get("rows") or {})
    n = 0
    for r in rows or []:
        c = str((r or {}).get("channel_no") or "")
        if not c:
            continue
        if kind == "leaf":
            lid, lpath = str(r.get("leaf_id") or ""), str(r.get("leaf_path") or "")
            if not lid.isdigit() and r.get("leaf_q"):
                # 블루호스트는 리프 번호를 모른다 — 낱말로 운영 트리에서 찾되 **반려동물 아래 딱 하나**일 때만(여럿·없음이면 비움)
                lid, lpath = resolve_pet_leaf(str(r["leaf_q"]))
            if not lid.isdigit():
                continue
            cur[c] = {"leaf_id": lid, "leaf_path": lpath[:200], "why": str(r.get("why") or "")[:300]}
        else:
            cur[c] = {k: (int(r[k]) if str(r.get(k, "")).isdigit() else None) for k in ("reviews", "wish")}
        n += 1
    _st().state_set(key.format(store), {"rows": cur, "at": _now()})
    return {"ok": True, "store": store, "kind": kind, "n": n}


def resolve_pet_leaf(q: str) -> tuple:
    """`q`(공백 낱말) → 반려동물 아래 리프 하나 `(id, 전체 이름)` · 여럿·없음이면 `("", "")`(지어내지 않음)."""
    try:
        from src.uploaders import naver_categories as NC
        hits = [h for h in NC.search(q, limit=50) if "반려동물" in str(h.get("name") or "")]
    except Exception:                                              # noqa: BLE001
        return "", ""
    return (str(hits[0]["id"]), str(hits[0]["name"])) if len(hits) == 1 else ("", "")


def build_plan(store: str, *, catfix: Optional[Dict] = None, sales: Optional[Dict] = None) -> Dict:
    """읽기만 — 고칠 목록(`ss_category_fix`)의 「다시 등록」·「못 정함」 줄에서 세 묶음만. 저장하고 돌려준다."""
    from src.services import ss_category_fix as CF
    cf = catfix if catfix is not None else CF.plan(store)
    if not cf.get("ok"):
        return {"ok": False, "error": "카테고리 고칠 목록이 아직 없어요 — 「고칠 목록 만들기」(읽기만)를 먼저."}
    fix_c = {str(r.get("channel_no")) for g in cf.get("groups") or [] for r in g.get("rows") or []}
    if sales is None:
        sales = _sales(store)
    leaves = (_st().state_get(LEAF_KEY.format(store)) or {}).get("rows") or {}
    sig = (_st().state_get(SIG_KEY.format(store)) or {}).get("rows") or {}
    done = replaced(store)
    try:                                                           # 맞춘가 — 판매 재개 목록 줄에 있으면(마진 미달 줄) 새 등록 가격으로
        from src.services import smartstore_relist as SR
        fits = {str(x.get("channel_no")): x.get("fit_price") for x in SR.plan(store).get("rows") or [] if x.get("fit_price")}
    except Exception:                                              # noqa: BLE001
        fits = {}
    rows, seen = [], set()
    for r in list(cf.get("redo") or []) + list(cf.get("none") or []):
        c = str(r.get("channel_no") or "")
        g = group_of(r)
        if not c or c in seen or not g or c in fix_c:
            continue
        seen.add(c)
        to_id, to_path, to_why = str(r.get("to_id") or ""), str(r.get("to_path") or ""), str(r.get("why") or "")
        lf = leaves.get(c)
        if lf:
            to_id, to_path, to_why = lf["leaf_id"], lf["leaf_path"], "소싱처 상품 화면으로 정함 — " + lf.get("why", "")
        elif g == "pet_nail" and "반려동물" not in to_path:
            to_id, to_path = "", ""
            to_why = "리프 못 정함 — 상품명만으론 반려용품 종류를 몰라요(소싱처 상품 화면을 읽어야 함)"
        s = sales.get(c) or {"ss": 0, "cp": 0}
        sg = sig.get(c) or {}
        sold = int(s.get("ss") or 0) + int(s.get("cp") or 0)
        rev, wish = sg.get("reviews"), sg.get("wish")
        if sold or (rev or 0) or (wish or 0):
            verdict = "기록 있음 — 그대로 둠"
        elif rev is None or wish is None:
            verdict = "리뷰·찜 못 읽음"
        elif not to_id:
            verdict = "리프 못 정함"
        else:
            verdict = "다시 등록 후보"
        rows.append({"channel_no": c, "origin_no": r.get("origin_no"), "name": r.get("name"), "status": r.get("status"),
                     "group": g, "now": r.get("now"), "to_id": to_id, "to_path": to_path, "to_why": to_why[:200],
                     "fit_price": fits.get(c), "sold_ss": int(s.get("ss") or 0), "sold_cp": int(s.get("cp") or 0), "reviews": rev, "wish": wish,
                     "verdict": verdict if c not in done else "다시 등록함", "replaced_by": (done.get(c) or {}).get("new_channel_no")})
    out = {"ok": True, "store": store, "at": _now(), "catfix_at": cf.get("at"), "n": len(rows),
           "by_group": dict(Counter(r["group"] for r in rows)), "by_verdict": dict(Counter(r["verdict"] for r in rows)),
           "candidates": sum(1 for r in rows if r["verdict"] == "다시 등록 후보"), "rows": rows}
    _st().state_set(PLAN_KEY.format(store), out)
    return out


def _sales(store: str) -> Dict:
    try:
        from src.services import smartstore_relist as SR
        return SR._sales_index(SR._ours_index(store))                # 스마트스토어 = 채널번호 · 쿠팡 = 같은 수집 행의 쿠팡 등록번호
    except Exception as exc:                                       # noqa: BLE001 — 못 읽으면 빈 사전(판매 0으로 치지 않게 아래에서 막음)
        logger.warning("[다시 등록] 판매 기록 못 읽음: %s", exc)
        return {}


def plan(store: str) -> Dict:
    return dict(_st().state_get(PLAN_KEY.format(store)) or {})


def clone_register(up, origin_no: str, to_leaf: str, *, price: Optional[int] = None, want6: Optional[Dict] = None) -> Dict:
    """옛 원상품 몸통 그대로 + 카테고리·가격·해외 출고지 6칸만 바꿔 새로 등록. `{ok, new_origin_no, new_channel_no, raw}`."""
    from src.services import ss_ship_switch as SW
    cur = up._api_request("GET", f"/v2/products/origin-products/{origin_no}")
    if not isinstance(cur, dict) or "error" in cur or not isinstance(cur.get("originProduct"), dict):
        return {"ok": False, "raw": f"옛 상품 조회 실패 — {(cur or {}).get('error') if isinstance(cur, dict) else cur}"[:400]}
    op = dict(cur["originProduct"])
    for k in ("originProductNo", "statusType", "saleStartDate", "saleEndDate"):
        op.pop(k, None)
    op["leafCategoryId"] = str(to_leaf)
    op["statusType"] = "SALE"
    if price:
        op["salePrice"] = int(price)
    if want6:
        ch = SW._apply(op, SW.want_for(SW.six_of(op), want6))
        if ch:
            op.update(ch)
    body = {"originProduct": op}
    ch_body = cur.get("smartstoreChannelProduct")
    if isinstance(ch_body, dict):
        body["smartstoreChannelProduct"] = {k: v for k, v in ch_body.items() if k not in ("channelProductNo", "channelProductDisplayStatusType")}
    res = up._api_request("POST", "/v2/products", data=body)
    if not isinstance(res, dict) or "error" in res:
        return {"ok": False, "raw": str((res or {}).get("body") or (res or {}).get("error") if isinstance(res, dict) else res)[:400]}
    return {"ok": True, "raw": "", "new_origin_no": str(res.get("originProductNo") or ""),
            "new_channel_no": str(res.get("smartstoreChannelProductNo") or "")}


def _go_one(up, t: Dict, want6: Dict) -> Dict:
    r = clone_register(up, t["origin_no"], t["to_id"], price=t.get("fit_price"), want6=want6)
    if not r.get("ok"):
        return r
    if t.get("status") == "SALE":                                  # 판매중이던 옛 줄은 새 줄 등록 뒤 판매중지(자리 ±0)
        res = up._api_request("PUT", f"/v1/products/origin-products/{t['origin_no']}/change-status", data={"statusType": "SUSPENSION"})
        if not isinstance(res, dict) or "error" in res:
            r["raw"] = "새 줄 등록됨 · 옛 줄 판매중지 실패(같은 상품 두 줄 판매중 — 확인 필요) — " + str((res or {}).get("error") if isinstance(res, dict) else res)[:300]
            r["old_still_selling"] = True
    return r


_RUNNER: Dict = {}


def start(store: str, confirm: int, by: str, *, by_uid: str = "", runner=None) -> Dict:
    from src.services import durable_job as DJ
    from src.services import smartstore_relist as SR
    key = RUN_KEY.format(store)
    if DJ.status(key).get("state") == "running":
        return {"ok": False, "error": "이미 도는 중이에요."}
    lk = SR.authority(store)
    if lk.get("locked"):
        return {"ok": False, "locked": True, "error": lk.get("line") or "권한이 잠겨 있어요"}
    p = plan(store)
    targets = [{k: r.get(k) for k in ("origin_no", "channel_no", "name", "status", "to_id", "to_path", "group", "fit_price")}
               for r in p.get("rows") or [] if r.get("verdict") == "다시 등록 후보" and r.get("to_id")]
    room = SR.plan(store).get("room")
    sale_n = sum(1 for t in targets if t.get("status") == "SALE")
    if isinstance(room, int) and len(targets) - sale_n > room:
        targets = [t for t in targets if t.get("status") == "SALE"] + [t for t in targets if t.get("status") != "SALE"][:max(0, room)]
    if not targets:
        return {"ok": False, "error": "다시 등록할 줄이 없어요(판매·리뷰·찜 전부 0 · 리프 정한 줄만)."}
    if int(confirm) != len(targets):
        return {"ok": False, "error": f"건수가 바뀌었어요(지금 {len(targets)}건) — 화면을 새로 고친 뒤 다시 눌러 주세요."}
    if runner is not None:
        _RUNNER[store] = runner
    DJ.begin(key, KIND, {"store": store, "total": len(targets), "by": str(by or "")[:200], "targets": targets, "done": [], "stop": False},
             by_uid=by_uid)
    return {"ok": True, "total": len(targets)}


def _step(key: str, rec: Dict, deadline: float, *, up=None) -> Dict:
    from src.services import smartstore_relist as SR
    store = str(rec.get("store") or "")
    runner = _RUNNER.get(store)
    if runner is None:
        if up is None:
            from src.uploaders.naver_uploader import NaverSmartStoreUploader
            up = NaverSmartStoreUploader(account=store)
        runner = lambda t: _go_one(up, t, rec.get("want6") or {})                     # noqa: E731
    targets = rec.get("targets") or []
    while time.time() < deadline:
        cur = _st().state_get(key) or rec
        if cur.get("stop"):
            cur.update(state="stopped", stopped_at=_now())
            return _finish(cur)
        if "want6" not in cur and _RUNNER.get(store) is None:
            from src.services import ss_ship_switch as SW
            cur["want6"] = SW.base_want(store).get("want") or {}
            rec["want6"] = cur["want6"]
        done = cur.get("done") or []
        if len(done) >= len(targets):
            cur["state"] = "done"
            return _finish(cur)
        t = targets[len(done)]
        try:
            r = runner(t) or {}
        except Exception as exc:                                   # noqa: BLE001
            r = {"ok": False, "raw": f"{type(exc).__name__}: {str(exc)[:200]}"}
        cur.setdefault("done", []).append({**{k: t.get(k) for k in ("origin_no", "channel_no", "name", "to_path", "group")},
                                           "ok": bool(r.get("ok")), "raw": r.get("raw", ""), "new_origin_no": r.get("new_origin_no"),
                                           "new_channel_no": r.get("new_channel_no"), "old_still_selling": bool(r.get("old_still_selling")),
                                           "code": "" if r.get("ok") else SR.reason_code(r.get("raw"))})
        dn = cur["done"]
        halt = ""
        if len(dn) == SR.FIRST_PROBE and not dn[-1]["ok"] and len(targets) > SR.FIRST_PROBE:
            halt = "first_fail"
        elif len(dn) >= SR.SAME_REASON_STOP and all(not d["ok"] for d in dn[-SR.SAME_REASON_STOP:]) \
                and len({d.get("code") for d in dn[-SR.SAME_REASON_STOP:]}) == 1 and len(dn) < len(targets):
            halt = "same_reason"
        cur["progress"] = {"n": len(dn), "total": len(targets), "label": f"다시 등록 {len(dn):,}/{len(targets):,}"}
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
    mp = replaced(store)
    ok = [d for d in rec.get("done") or [] if d.get("ok") and d.get("new_channel_no")]
    for d in ok:
        mp[str(d["channel_no"])] = {"new_channel_no": d["new_channel_no"], "new_origin_no": d.get("new_origin_no"), "at": rec["finished_at"]}
    _st().state_set(MAP_KEY.format(store), {"map": mp, "at": rec["finished_at"]})
    try:                                                           # 새 줄도 2시간 지켜보기
        from src.services import ss_relist_watch as W
        W.add(store, [{"channel_no": d["new_channel_no"], "name": d.get("name")} for d in ok])
    except Exception as exc:                                       # noqa: BLE001
        logger.warning("[다시 등록] 지켜보기 못 넣음: %s", exc)
    _st().state_set(RUN_KEY.format(store), rec)
    return rec


def run_state(store: str) -> Dict:
    from src.services import durable_job as DJ
    return DJ.status(RUN_KEY.format(store))


def _register():
    from src.services import durable_job as DJ
    DJ.register(KIND, lambda key, rec, deadline: _step(key, rec, deadline))


_register()
