"""오너 11-30 감독 8(21:07·21:11 결정) — 판매중 상품의 출고지를 그 스토어 해외 출고지로 맞추기 · 되돌리기.

  · 셰고가 판매중(국내 출고지 107519271) → 해외 출고지 107519663 「lawrence」 — **권한 잠금이 풀리기 전엔 잠금**(같은 안내)
  · 고코스모스 판매중 국내 출고지 → 해외 출고지 107998674 「해외출고지」 — 권한이 있는 쪽(해외 출고지 270건 판매중)이라 잠금 없음
  · 반품·교환지는 그대로. **12-01 감독 1(오너 대신 정함 — 기존 해외 출고지 줄과 같게)**: 출고지 id와 함께 배송 칸 5개
    (`deliveryType` · `deliveryCompany` · 반품비 `returnDeliveryFee` · 교환비 `exchangeDeliveryFee` · `businessCustomsClearanceSaleYn`)를
    **그 스토어 기존 해외 출고지 줄(판매중·판매중지 모두)의 최빈값**으로 맞춘다. 숫자는 코드에 없다 — 출고지 전수 집계 줄(`dv`)에서 읽는다.
  · 1건 먼저 보내고 → 네이버 응답 원문 → 그 1건을 **다시 읽어 6칸이 실제로 들어갔는지 대조**한 뒤에만 「나머지」가 열린다.
  · 되돌리기는 6칸 전부 원래 값으로(없던 칸은 다시 없앰). 바꾼 줄은 2시간 지켜보기(`ss_relist_watch`)에 넣는다.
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
PROFILE_KEY = "ss_ship_switch:profile:{}"
DONE_KEY = "ss_ship_switch:switched:{}"
#: 바꾸는 6칸 — (칸, deliveryInfo 바로 아래인가(di) · claimDeliveryInfo 아래인가(claim))
SIX = (("shippingAddressId", "claim"), ("deliveryType", "di"), ("deliveryCompany", "di"),
       ("returnDeliveryFee", "claim"), ("exchangeDeliveryFee", "claim"), ("businessCustomsClearanceSaleYn", "di"))
FIVE = tuple(k for k, _ in SIX if k != "shippingAddressId")
LABEL = {"shippingAddressId": "출고지", "deliveryType": "배송 방법", "deliveryCompany": "택배사", "returnDeliveryFee": "반품비",
         "exchangeDeliveryFee": "교환비", "businessCustomsClearanceSaleYn": "통관 판매 칸"}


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


def _norm(v):
    """비교용 — 숫자는 숫자로(50000 · "50000" · 50000.0 같게), 없음은 None."""
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        return v
    try:
        f = float(v)
        return int(f) if f == int(f) else f
    except (TypeError, ValueError):
        return v


def store_profile(store: str, cr: Optional[Dict] = None) -> Dict:
    """그 스토어 **기존 해외 출고지 줄**(판매중·판매중지 모두 — 셰고가는 판매중지 1,631건이 표본)의 배송 5칸 최빈값 + 분포.
    `{ok, n, after, want{6칸}, dist{칸: [[값, 건수]…]}, unanimous{칸: bool}}` — 표본이 없으면 ok=False(지어내지 않음)."""
    from collections import Counter
    from src.services import ss_address_audit as A
    import json as _json
    cr = cr or A.census_rows(store)
    if not cr.get("ok"):
        return {"ok": False, "error": cr.get("why")}
    ov = cr.get("overseas_ids") or []
    if len(ov) != 1:
        return {"ok": False, "error": f"해외 출고지가 주소록에 정확히 1곳이 아니에요({len(ov)}곳)"}
    rows = [t for t in cr["rows"] if A.ship_scope(t.get("sh"), cr) == "overseas" and isinstance(t.get("dv"), dict)]
    if not rows:
        return {"ok": False, "error": "해외 출고지 줄에 배송 칸 기록이 없어요 — 출고지 집계를 다시 돌린 뒤(줄마다 5칸을 남기는 판)"}
    want, dist, unan, dist_sale = {"shippingAddressId": _norm(ov[0])}, {}, {}, {}
    sale = [t for t in rows if t.get("s") == "SALE"]
    for k in FIVE:
        c = Counter(_json.dumps(_norm(t["dv"].get(k)), ensure_ascii=False) for t in rows)
        top = c.most_common()
        want[k] = _json.loads(top[0][0])
        dist[k] = [[_json.loads(v), n] for v, n in top[:4]]
        unan[k] = len(top) == 1
        # 12-01 감독 1: 「판매중 해외 출고지 줄 안에서 갈리는지」를 따로(고코스모스 판매중 268 — 판매중지까지 섞지 않고)
        cs = Counter(_json.dumps(_norm(t["dv"].get(k)), ensure_ascii=False) for t in sale)
        dist_sale[k] = [[_json.loads(v), n] for v, n in cs.most_common(4)]
    by_status = Counter(t.get("s") for t in rows)
    out = {"ok": True, "store": store, "at": _now(), "n": len(rows), "by_status": dict(by_status), "after": str(ov[0]),
           "want": want, "dist": dist, "unanimous": unan, "dist_sale": dist_sale, "sale_n": len(sale), "census_at": cr.get("at")}
    _st().state_set(PROFILE_KEY.format(store), out)
    return out


def profile(store: str) -> Dict:
    return dict(_st().state_get(PROFILE_KEY.format(store)) or {})


#: 12-02 감독 1: 돈 칸 — 맞출 값이 지금 값보다 낮으면 낮추지 않는다(두 스토어 공용 · 판매 재개도)
FEES = ("returnDeliveryFee", "exchangeDeliveryFee")


def base_want(store: str, *, cr: Optional[Dict] = None, profiles: Optional[Dict] = None) -> Dict:
    """맞출 값의 기준 — **판매중** 해외 출고지 줄의 최빈값. 그 스토어에 판매중 해외 출고지 줄이 없으면 있는 스토어 것
    (12-02 감독 1: 셰고가 해외 출고지 1,631줄은 전부 판매중지 · 그 최빈값 반품 5,000·교환 10,000은 해외 반품 실비보다 낮다 → 고코스모스 판매중 값).
    출고지 id는 늘 그 스토어 자기 해외 출고지. `{ok, want{6칸}, from, from_n}` — 기준 줄이 어디에도 없으면 ok=False(지어내지 않음)."""
    from src.seller_console import smartstore_routing as R
    profiles = profiles if profiles is not None else {}
    own = profiles.get(store) or store_profile(store, cr)
    if not own.get("ok"):
        return {"ok": False, "error": own.get("error")}
    order = [store] + [s for s in R.STORES if s != store]
    for src in order:
        pf = own if src == store else (profiles.get(src) or store_profile(src))
        if not pf.get("ok") or not pf.get("sale_n"):
            continue
        ds = pf.get("dist_sale") or {}
        want = {"shippingAddressId": own["want"]["shippingAddressId"]}
        for k in FIVE:
            top = ds.get(k) or []
            want[k] = top[0][0] if top else None
        return {"ok": True, "want": want, "from": src, "from_n": int(pf.get("sale_n") or 0)}
    return {"ok": False, "error": "판매중 해외 출고지 줄이 어느 스토어에도 없어요 — 맞출 값의 기준을 못 정함"}


def want_for(cur6: Dict, base: Dict) -> Dict:
    """한 줄의 맞출 6칸 — 기준값으로 맞추되 돈 칸(반품·교환비)은 **지금 값과 기준 중 큰 값**(낮추지 않음) ·
    기준에 값이 없는 칸은 그 줄 값 그대로(통관 판매 칸처럼 — 지어내지 않음)."""
    out = {}
    for k, _ in SIX:
        b, c = _norm(base.get(k)), _norm((cur6 or {}).get(k))
        if k in FEES and isinstance(b, (int, float)) and isinstance(c, (int, float)) and not isinstance(c, bool):
            out[k] = max(b, c)
        elif b is None and k != "deliveryCompany":
            out[k] = c
        else:
            out[k] = b
    if out.get("deliveryType") == "DIRECT":                        # 직접배송이면 택배사 칸 없음(기존 줄 그대로)
        out["deliveryCompany"] = None
    return out


def fee_change(rows: List[Dict], base: Dict) -> Dict:
    """화면 요약 한 줄 — 반품·교환비가 **올라가는 줄** · 기준보다 높아 **그대로 두는 줄**(낮추지 않음) · 돈 칸이 안 바뀌는 줄.
    rows = [{before6, want}]."""
    out = {"n": len(rows), "return_up": 0, "exchange_up": 0, "kept_higher": 0, "fee_same": 0}
    for r in rows:
        b, w = r.get("before6") or {}, r.get("want") or {}
        num = lambda v: v if isinstance(v, (int, float)) and not isinstance(v, bool) else None      # noqa: E731
        up = {k: num(w.get(k)) is not None and (num(b.get(k)) is None or num(w.get(k)) > num(b.get(k))) for k in FEES}
        out["return_up"] += up["returnDeliveryFee"]
        out["exchange_up"] += up["exchangeDeliveryFee"]
        out["kept_higher"] += any(num(b.get(k)) is not None and num(base.get(k)) is not None and num(b.get(k)) > num(base.get(k))
                                  for k in FEES)
        out["fee_same"] += not any(up.values())
    return out


#: 감독 12-04 밤 — 네이버 관부가세 칸이 받는 값은 셋뿐(문서 「원상품 정보 구조체 · customsTaxType」: NOT_APPLICABLE · INCLUDED ·
#:   EXCLUDED). #1088이 넣던 `PURCHASE_AGENT`는 목록에 없는 값이라 해외 출고지 줄에서 「관부가세 입력 필수」로 거부됐다(22:4x 실전 1건).
#:   고코스모스 판매중 + 해외 출고지 12줄(택배·CJ·통관 판매 칸 false/true · 직접배송 묶음마다 4줄)이 전부 NOT_APPLICABLE → 그 값으로 채운다.
CUSTOMS_VALID = ("NOT_APPLICABLE", "INCLUDED", "EXCLUDED")
CUSTOMS_TAX_TYPE = "NOT_APPLICABLE"                                   # 등록(naver_uploader.CUSTOMS_TAX_TYPE)과 같은 값
#: 감독 12-04 밤 6 — 관부가세 칸 수리 판. 실패 기록에 이 판을 찍고(없으면 1 = #1088 수리), 화면 「수리 중 — 누르지 마세요」는
#:   가장 최근 관부가세 실패가 **지금 판**에서 난 동안만 뜬다. 실제 수리를 넣는 커밋이 이 숫자를 올리면 배포와 함께 저절로 사라진다.
CUSTOMS_FIX_VER = 2                                                   # 2 = 12-04 밤 수리(값 목록 안의 값만 · 있는 값은 그대로)
CUSTOMS_HOLD_LINE = "관부가세 칸 수리 중 — 누르지 마세요"


def customs_hold(store: str) -> Dict:
    """판매 재개 · 해외 출고지 맞추기 · 값 올려 켜기 중 마지막 관부가세(customsTaxType) 거부가 지금 수리 판에서 났나."""
    from src.services import smartstore_relist as SR, ss_price_relist as PR
    last = None
    for key in (SR._RUN_KEY.format(store), RUN_KEY.format(store), PR.RUN_KEY.format(store)):
        rec = _st().state_get(key) or {}
        for d in rec.get("done") or []:
            if isinstance(d, dict) and not d.get("ok") and "customsTaxType" in str(d.get("raw") or ""):
                at = str(rec.get("finished_at") or rec.get("stopped_at") or rec.get("started_at") or "")
                if last is None or at >= last[0]:
                    last = (at, int(d.get("fix_ver") or 1), d)
    if not last or last[1] < CUSTOMS_FIX_VER:
        return {"hold": False}
    return {"hold": True, "line": CUSTOMS_HOLD_LINE, "at": last[0], "channel_no": last[2].get("channel_no"),
            "raw": str(last[2].get("raw") or "")[:200]}


def six_of(op: Dict) -> Dict:
    """원상품 몸통에서 6칸 — 없는 칸은 None."""
    di = (op or {}).get("deliveryInfo") or {}
    cl = di.get("claimDeliveryInfo") or {}
    return {k: _norm((cl if where == "claim" else di).get(k)) for k, where in SIX}


def _apply(op: Dict, want: Dict) -> Optional[Dict]:
    """`want`(6칸)로 바꾼 deliveryInfo — 같으면 None. None 값은 그 칸을 없앤다(기존 해외 출고지 줄에 택배사 칸이 없는 것과 같게)."""
    if six_of(op) == {k: _norm(want.get(k)) for k, _ in SIX}:
        return None
    di = dict(op.get("deliveryInfo") or {})
    cl = dict(di.get("claimDeliveryInfo") or {})
    for k, where in SIX:
        box = cl if where == "claim" else di
        v = want.get(k)
        if v is None:
            box.pop(k, None)
        else:
            box[k] = int(v) if k == "shippingAddressId" and str(v).isdigit() else v
    di["claimDeliveryInfo"] = cl
    return {"deliveryInfo": di}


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
    pf = store_profile(store, cr)
    if not pf.get("ok"):
        return {"ok": False, "error": pf.get("error")}
    bw = base_want(store, cr=cr, profiles={store: pf})
    if not bw.get("ok"):
        return {"ok": False, "error": bw.get("error")}
    want = bw["want"]
    names = {str(b.get("id")): b.get("name") for b in cr.get("book") or []}
    targets, keep = [], []
    for t in cr["rows"]:
        if t.get("s") != "SALE" or A.ship_scope(t.get("sh"), cr) != "domestic":
            continue
        dv = t.get("dv") if isinstance(t.get("dv"), dict) else {}
        before6 = {"shippingAddressId": _norm(t.get("sh")), **{k: _norm(dv.get(k)) for k in FIVE}}
        row = {"origin_no": t["o"], "channel_no": t.get("c"), "name": (t.get("n") or "")[:60], "code": t.get("k") or "",
               "before": t.get("sh"), "after": after, "return": t.get("rt"), "before6": before6, "want": want_for(before6, want)}
        why = domestic_stock_why(row["name"], row["code"])
        if why:
            keep.append({**row, "keep_why": f"국내 발송 — 유지({why})"})
        else:
            targets.append(row)
    out = {"ok": True, "store": store, "at": _now(), "census_at": cr.get("at"), "after": after, "after_name": names.get(after, ""),
           "before_names": {k: names.get(k, "") for k in {r["before"] for r in targets + keep}},
           "want": want, "want_from": bw["from"], "want_from_n": bw["from_n"], "store_mode": pf["want"],
           "fee_change": fee_change(targets, want),
           "profile": {k: pf[k] for k in ("n", "by_status", "dist", "unanimous", "dist_sale", "sale_n")},
           "n": len(targets), "keep_n": len(keep), "targets": targets, "keep": keep, "probe": None}
    _st().state_set(PLAN_KEY.format(store), out)
    return out


def locked(store: str) -> Dict:
    """권한 잠금 — 판매 재개와 같은 판정(마지막 결과가 salesAuthority면 잠김). 고코스모스처럼 권한이 있는 스토어는 안 잠김."""
    from src.services import smartstore_relist as SR
    return SR.authority(store)


def _switch_one(up, origin_no: str, want, *, floor: bool = False, only_if_sid: str = "", expect: Optional[Dict] = None,
                dry: bool = False) -> Dict:
    """6칸을 `want`로(문자열이면 옛 호출 — 출고지 id 하나). 돌려줌 `{ok, raw, before, before6, naver, want}` — naver = 네이버 응답 원문(앞 600자).
    `floor=True`: 조회한 그 줄의 지금 6칸으로 `want_for`(돈 칸은 낮추지 않음 — 12-02 감독 1 · 판매 재개).
    `only_if_sid`: 그 줄 출고지가 이 id일 때만 바꿈(판매 재개에서 이미 해외 출고지인 줄 — 국내 재고 줄은 안 건드림)."""
    from src.services import live_guard as LG
    eff = {}
    if not isinstance(want, dict):
        want = {"shippingAddressId": want}
        mutate = lambda op: _apply(op, {**six_of(op), **want})                  # noqa: E731 — 출고지만
    else:
        def mutate(op):
            cur = six_of(op)
            why = LG.changed(op, expect)                           # 12-04 감독 3: 목록 만든 뒤 다른 손이 바꾼 줄은 안 보냄
            if why:
                eff["_changed"] = why
                return None
            if only_if_sid and str(cur.get("shippingAddressId") or "") != str(only_if_sid):
                return None
            if only_if_sid:
                # 감독 12-05 아침 1: 이미 해외 출고지인 줄(판매 재개) — 출고지는 같고 **돈 칸만 기준 이상으로**. 배송 방법·택배사·
                #   통관 판매 칸(deliveryInfo.businessCustomsClearanceSaleYn)은 그 줄 값 그대로(기준값으로 true→false 바꾸던 것이
                #   22:4x 실패 줄의 PUT을 만들었다). 돈 칸도 이미 기준 이상이면 PUT 없이 상태만(거부될 일을 만들지 않는다).
                fw = want_for(cur, want)
                w = {**cur, **{k: fw[k] for k in FEES}}
                if _apply(op, w) is None:
                    eff["_kept"] = "이미 해외 출고지 · 돈 칸 기준 이상 — 수정 요청 없이 상태만"
                    return None
            else:
                w = want_for(cur, want) if floor else want
            eff.update(w)
            ch = _apply(op, w)
            # 12-04 감독 1: 해외 출고지면 관부가세 칸(customsTaxType)이 필수(「출고지가 해외 주소인 경우 … 관부가세 입력이 필수」).
            #   12-04 밤: 채우는 건 **칸이 비었거나 목록 밖 값일 때만** — 이미 있는 NOT_APPLICABLE·INCLUDED·EXCLUDED는 손대지 않는다
            #   (판매중 해외 줄 12개가 NOT_APPLICABLE로 통과 중 · 덮어쓴 PURCHASE_AGENT가 거부 원인이었다).
            da = op.get("detailAttribute") or {}
            eff["_customs_before"] = str(da.get("customsTaxType") or "(없음)")
            if ch is not None and str(da.get("customsTaxType") or "") not in CUSTOMS_VALID:
                ch["detailAttribute"] = {**da, "customsTaxType": CUSTOMS_TAX_TYPE}
                eff["customsTaxType"] = CUSTOMS_TAX_TYPE
            return ch
    r = up._modify_origin(origin_no, mutate, dry=True) if dry else up._modify_origin(origin_no, mutate)
    op = r.get("before") or {}
    b6 = six_of(op) if op else {}
    before = str(b6.get("shippingAddressId") or "")
    if eff.get("_changed"):
        return {**LG.skip_row(eff.pop("_changed"), before), "before6": b6, "naver": "보내지 않음(다른 손이 바꿈)", "want": eff}
    if r.get("unchanged"):
        return {"ok": True, "raw": "이미 그 값", "before": before, "before6": b6, "naver": "보내지 않음(이미 같음)", "want": eff,
                "unchanged": True, **({"kept": eff["_kept"]} if eff.get("_kept") else {})}
    st = str(r.get("status_type") or "")
    if not r.get("success") and st and st not in ("SALE", "SUSPENSION"):
        # 감독 12-05 오전 4: 목록 만든 뒤 품절(OUTOFSTOCK) 등으로 바뀐 줄 — 보내지도 않았으니 실패가 아니라 건너뜀
        #   (11:10 실행이 품절 5줄 연속을 「같은 사유 실패」로 세어 274/702에서 멈췄다)
        #   감독 12-08 오후 13: 이 줄은 누가 바꾼 게 아니라 **상태 때문에 네이버가 수정을 안 받는** 줄이다 — 「다른 손이 바꿈」이라고 쓰지 않는다.
        return {"ok": True, "skipped": True, "raw": status_skip_text(st), "before": before, "before6": b6,
                "naver": "보내지 않음(판매 상태)", "want": eff}
    if r.get("dry"):
        # 감독 12-04 밤 4: 보낼 몸통 그대로(같은 mutate·같은 조립) — 네이버엔 아무것도 안 보냄
        from src.uploaders.naver_uploader import sent_brief
        return {"ok": True, "dry": True, "before": before, "before6": b6, "want": eff, "body": r.get("body"),
                "sent": sent_brief(r.get("body")), "status": str(op.get("statusType") or "")}
    naver = r.get("raw") if r.get("success") else (r.get("raw") or r.get("error"))
    import json as _json
    naver_s = naver if isinstance(naver, str) else _json.dumps(naver, ensure_ascii=False, default=str)
    from src.uploaders import naver_tags as NT
    return NT.carry({"ok": bool(r.get("success")), "raw": "" if r.get("success") else str(r.get("error") or r.get("raw") or "")[:400],
                     "before": before, "before6": b6, "naver": str(naver_s or "")[:600], "want": eff,
                     # 감독 12-04 밤 1: 거부되면 보낸 몸통의 통관·배송 칸(키·손님 정보 없음)과 네이버 응답 원문 전체를 남긴다
                     **({} if r.get("success") else {"sent": r.get("sent") or {}, "naver_full": str(naver_s or "")[:4000]})}, r)


def status_skip_text(st: str) -> str:
    """판매 상태 때문에 수정을 못 보낸 줄의 사유 문구(상태 값을 그대로 넣는다). `HELD_MARK`가 이 문구로 재입고 대기 줄을 알아본다."""
    st = str(st or "").strip() or "미상"
    if st == "OUTOFSTOCK":
        return "품절(OUTOFSTOCK)이라 네이버가 수정을 받지 않아요 — 건너뜀 · 재입고 대기(판매중이 되면 매일 실측 뒤 자동으로 맞춰요)"
    return f"판매 상태가 「{st}」라 네이버가 수정을 받지 않아요 — 건너뜀(수정은 판매중·판매중지일 때만)"


_OLD_STATUS_SKIP = re.compile(r"^다른 손이 바꿈 — 건너뜀\(판매 상태 「([A-Z_]+)」 — 수정은 판매중·판매중지일 때만\)$")


def reword_status_skip(raw: str) -> str:
    """12-08 전 기록의 옛 문구(「다른 손이 바꿈 — 건너뜀(판매 상태 「OUTOFSTOCK」 …)」)를 지금 문구로 읽는다 — 상태 값은 기록 그대로.
    그 밖의 글은 건드리지 않는다."""
    m = _OLD_STATUS_SKIP.match(str(raw or "").strip())
    return status_skip_text(m.group(1)) if m else str(raw or "")


def dry_one(up, origin_no: str, want, *, floor: bool = False, only_if_sid: str = "") -> Dict:
    """오너 12-04 오후 감독 6 · 12-04 밤 4 — 보내지 않고 **보낼 몸통**을 만든다. 실제 보내는 길(`_switch_one`)을 `dry=True`로 그대로 부른다
    (예전엔 바꾸기 논리를 따로 베껴 「통과 조건」만 셌다 — 실제 몸통 증명이 아니었다). 네이버에는 GET만."""
    r = _switch_one(up, origin_no, want if isinstance(want, dict) else {"shippingAddressId": want}, floor=floor, only_if_sid=only_if_sid, dry=True)
    if r.get("unchanged"):
        return {"ok": True, "changes": False, "status": "", "sent": {}, "customs_before": "", "customs_after": "", "needs_fill": False,
                "origin_area": "", "importer": False}
    if not r.get("dry"):
        return {"ok": False, "error": str(r.get("raw") or r.get("naver") or "")[:200]}
    body_op = ((r.get("body") or {}).get("originProduct") or {})
    da_after = body_op.get("detailAttribute") or {}
    sent = r.get("sent") or {}
    return {"ok": True, "changes": True, "status": r.get("status"), "sent": sent,
            "customs_after": str(da_after.get("customsTaxType") or "(없음)"),
            "customs_before": str(r.get("want", {}).get("_customs_before") or ""),
            "needs_fill": "customsTaxType" in (r.get("want") or {}),
            "origin_area": str((da_after.get("originAreaInfo") or {}).get("originAreaCode") or "(없음)"),
            "importer": bool((da_after.get("originAreaInfo") or {}).get("importer"))}


def verify_one(up, origin_no: str, want: Dict) -> Dict:
    """보낸 뒤 다시 읽어 6칸 대조 — `{ok, rows[{key, label, want, got, same}]}`."""
    res = up._api_request("GET", f"/v2/products/origin-products/{origin_no}")
    if not isinstance(res, dict) or "error" in res:
        return {"ok": False, "error": f"다시 읽기 실패 — {(res or {}).get('error') if isinstance(res, dict) else res}", "rows": []}
    got = six_of((res or {}).get("originProduct") or {})
    rows = [{"key": k, "label": LABEL[k], "want": _norm(want.get(k)), "got": got.get(k), "same": got.get(k) == _norm(want.get(k))}
            for k, _ in SIX]
    return {"ok": all(r["same"] for r in rows), "rows": rows}


def switched(store: str) -> List[Dict]:
    """지금까지 바꾼 줄(되돌리기 대상) — 1건 시험과 나머지 실행을 합친 누적. 되돌린 줄은 `reverted`."""
    return [d for d in (_st().state_get(DONE_KEY.format(store)) or {}).get("rows") or [] if isinstance(d, dict)]


def start(store: str, confirm: int, by: str, *, by_uid: str = "", revert: bool = False, probe: bool = False, runner=None) -> Dict:
    """`probe=True` = 1건만(첫 줄) → 다시 읽어 6칸 대조. 나머지(`probe=False`)는 **이 목록으로 한 1건 시험이 6칸 대조까지 통과했을 때만**."""
    from src.services import durable_job as DJ
    lk = locked(store)
    if lk.get("locked"):
        return {"ok": False, "locked": True, "error": lk["line"], "raw": lk.get("raw", "")}
    key = RUN_KEY.format(store)
    cur = DJ.status(key)
    if cur.get("state") == "running":
        return {"ok": False, "error": f"이미 도는 중이에요({len(cur.get('done') or [])}/{cur.get('total')})."}
    p = plan(store)
    if revert:
        rows = [d for d in switched(store) if not d.get("reverted") and d.get("before6")]
        targets = [{"origin_no": d["origin_no"], "channel_no": d.get("channel_no"), "name": d.get("name"),
                    "want": d["before6"], "to": str(d["before6"].get("shippingAddressId") or ""), "from": d.get("after")} for d in rows]
    else:
        if not p.get("ok") or not p.get("want"):
            return {"ok": False, "error": "목록이 없어요 — 「맞추기 목록 만들기」(읽기만)를 먼저."}
        rows = sendable(store, p)
        pr = p.get("probe") or {}
        if probe:
            rows = rows[:1]
        elif not (pr.get("ok") and pr.get("plan_at") == p.get("at")):
            return {"ok": False, "need_probe": True,
                    "error": "1건 먼저 보내고 6칸이 실제로 들어갔는지 대조한 뒤에 나머지가 열려요 — 「1건만 보내 보기」를 먼저."}
        targets = [{"origin_no": r["origin_no"], "channel_no": r.get("channel_no"), "name": r.get("name"), "want": r.get("want") or p["want"],
                    "to": str(p["want"].get("shippingAddressId") or r.get("after")), "from": r.get("before")} for r in rows]
    if not targets:
        return {"ok": False, "error": "바꿀 줄이 없어요 — 「해외 출고지로 맞추기 목록 만들기」를 먼저(되돌리기는 바꾼 줄이 있을 때만)."}
    if confirm is not None and int(confirm) != len(targets):
        return {"ok": False, "error": f"건수가 바뀌었어요(지금 {len(targets)}건) — 화면을 새로 고친 뒤 다시 눌러 주세요."}
    if runner is not None:
        _RUNNER[store] = runner
    rec = {"store": store, "total": len(targets), "by": str(by or "")[:200], "revert": bool(revert), "probe": bool(probe),
           "plan_at": p.get("at"), "targets": targets, "done": [], "stop": False}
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
        runner = lambda t: _switch_one(up, t["origin_no"], t.get("want") or t["to"],             # noqa: E731
                                       expect=None if rec.get("revert") else {"shippingAddressId": t.get("before")})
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
                                           "before6": r.get("before6") or {}, "want": t.get("want") or {}, "naver": r.get("naver", ""),
                                           "raw": r.get("raw", ""), "skipped": bool(r.get("skipped")),
                                           "code": "" if r.get("ok") else SR.reason_code(r.get("raw")),
                                           **({"tags_dropped": r["tags_dropped"]} if r.get("tags_dropped") else {}),
                                           **({"sent": r["sent"], "naver_full": r.get("naver_full", ""), "fix_ver": CUSTOMS_FIX_VER}
                                              if r.get("sent") else {})})
        dn = cur["done"]
        if cur.get("probe") and dn[-1]["ok"] and not dn[-1].get("skipped") and t.get("want"):
            # 12-01 감독 1: 1건을 다시 읽어 6칸 대조 — 맞아야만 나머지가 열린다
            if up is None and _RUNNER.get(store) is not None:
                vr = getattr(_RUNNER[store], "verify", None)
                v = vr(t) if callable(vr) else {"ok": False, "error": "대조 함수 없음", "rows": []}
            else:
                if up is None:
                    from src.uploaders.naver_uploader import NaverSmartStoreUploader
                    up = NaverSmartStoreUploader(account=store)
                v = verify_one(up, t["origin_no"], t["want"])
            cur["verify"] = v
            if not v.get("ok"):
                bad = [f"{x['label']} {x['want']}→{x['got']}" for x in v.get("rows") or [] if not x.get("same")]
                cur.update(state="stopped", stopped_at=_now(), halt="verify_fail",
                           halt_why="보낸 뒤 다시 읽었더니 6칸이 다 들어가지 않았어요", halt_line=" · ".join(bad) or v.get("error", ""),
                           halt_raw=str(dn[-1].get("naver") or "")[:400])
                _st().state_set(key, cur)
                return _finish(cur)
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
    store = str(rec.get("store") or "")
    ok_rows = [d for d in rec.get("done") or [] if d.get("ok") and not d.get("skipped")]
    acc = switched(store)
    if rec.get("revert"):
        back = {d["origin_no"] for d in ok_rows}
        for d in acc:
            if d.get("origin_no") in back:
                d["reverted"] = True
    else:
        have = {d.get("origin_no") for d in acc if not d.get("reverted")}
        acc += [{k: d.get(k) for k in ("origin_no", "channel_no", "name", "before", "after", "before6", "want")} | {"at": rec["finished_at"]}
                for d in ok_rows if d.get("origin_no") not in have]
        try:                                                       # 12-01 감독 6: 바꾼 줄도 2시간 지켜보기(판매중지·금지로 돌아가면 그 상품만)
            from src.services import ss_relist_watch as W
            W.add(store, ok_rows)
        except Exception as exc:                                   # noqa: BLE001
            logger.warning("[출고지 맞추기] 지켜보기 못 넣음: %s", exc)
    _st().state_set(DONE_KEY.format(store), {"rows": acc})
    if not rec.get("revert"):
        _remember_held(store, rec)
    if rec.get("probe"):
        p = plan(store)
        if p and p.get("at") == rec.get("plan_at"):
            d0 = (rec.get("done") or [{}])[0]
            p["probe"] = {"ok": bool(d0.get("ok")) and bool((rec.get("verify") or {}).get("ok")), "plan_at": p.get("at"),
                          "at": rec["finished_at"], "channel_no": d0.get("channel_no"), "name": d0.get("name"),
                          "naver": d0.get("naver", ""), "raw": d0.get("raw", ""), "verify": rec.get("verify") or {}}
            _st().state_set(PLAN_KEY.format(store), p)
    word = "되돌리기" if rec.get("revert") else ("해외 출고지 1건 시험" if rec.get("probe") else "해외 출고지로 맞추기")
    rec["push"] = {"title": f"{R.store_label(rec.get('store'))} {word} {'멈춤' if rec.get('state') == 'stopped' else '끝'} — {rec['tally']}",
                   "body": (f"{rec.get('halt_why')} — {rec.get('halt_line')}" if rec.get("halt") else "실패는 네이버 원문으로 남겼어요."),
                   "path": f"/seller/admin/smartstore-relist?store={rec.get('store')}"}
    _st().state_set(RUN_KEY.format(rec.get("store")), rec)
    return rec


def run_state(store: str) -> Dict:
    from src.services import durable_job as DJ
    return DJ.status(RUN_KEY.format(store))


#: 감독 12-05 오후 2 — 맞추기 목록에 있었는데 판매 상태(품절 등) 때문에 못 보낸 줄. 다시 판매중이 되면 국내 출고지인 채로 켜져 있으니
#:   매일 실측 판정 뒤 자동으로 그 줄만 해외 출고지로 맞춘다(보내기 직전 다시 읽기 · 목록 만든 때 출고지와 다르면 건너뜀).
HELD_KEY = "ss_ship_switch:held_status:{}"
HELD_MARK = ("판매 상태", "OUTOFSTOCK")


def _remember_held(store: str, rec: Dict) -> None:
    cur = dict(_st().state_get(HELD_KEY.format(store)) or {})
    rows = dict(cur.get("rows") or {})
    for d in rec.get("done") or []:
        raw = str(d.get("raw") or "")
        if d.get("origin_no") and any(m in raw for m in HELD_MARK) and not (d.get("ok") and not d.get("skipped")):
            rows[str(d["origin_no"])] = {"channel_no": str(d.get("channel_no") or ""), "name": d.get("name"), "at": rec.get("finished_at"),
                                         "raw": raw[:160]}
        elif d.get("origin_no") and d.get("ok") and not d.get("skipped"):
            rows.pop(str(d["origin_no"]), None)
    _st().state_set(HELD_KEY.format(store), {"rows": rows, "at": _now()})


def held_status(store: str) -> Dict:
    """판매 상태 때문에 못 보낸 줄 — 지난 실행 기록(옛 실패 꼴 포함)을 처음 한 번 합쳐 둔다."""
    cur = dict(_st().state_get(HELD_KEY.format(store)) or {})
    if not cur.get("seeded"):
        r = run_state(store)
        if r and not r.get("revert"):
            _remember_held(store, r)
        cur = dict(_st().state_get(HELD_KEY.format(store)) or {})
        cur["seeded"] = True
        _st().state_set(HELD_KEY.format(store), cur)
    return cur


def sendable(store: str, p: Optional[Dict] = None) -> List[Dict]:
    """지금 **보낼 수 있는** 줄 — 목록의 줄 중 이미 맞춘 줄과 재입고 대기(품절이라 네이버가 수정을 안 받는) 줄을 뺀 것.
    감독 12-08 후속 1: 화면 건수(#1115)만 빼고 실제 보내는 목록은 그대로면, 누를 때마다 품절 줄을 다 싣고 가서 전부 건너뛴다(이어서 누르기는 「같은 사유 연속 5건」으로 멈춘다).
    화면 · 이어서 누르기 · 실제 실행이 **같은 목록**을 쓰게 한 곳에 둔다. 품절 줄은 판매중이 되면 `restock_switch` 가 따로 맞춘다."""
    p = p if p is not None else plan(store)
    done_o = {d.get("origin_no") for d in switched(store) if not d.get("reverted")}
    held = held_origins(store)
    return [r for r in p.get("targets") or [] if r.get("origin_no") not in done_o and str(r.get("origin_no")) not in held]


REBUILD_KEY = "ss_ship_switch:rebuild_due:{}"


CENSUS_FRESH_SEC = 24 * 3600                                     # 전수 집계가 이보다 묵었으면 새로 돈다(상품마다 조회 1번 — 셰고가 약 2,200번)


def _age_sec(iso: str) -> Optional[float]:
    from datetime import datetime, timezone
    try:
        d = datetime.fromisoformat(str(iso or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    d = d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - d).total_seconds()


def _patch_census(store: str, rows: List[Dict]) -> int:
    """방금 켠 줄을 전수 집계 줄에 반영 — 판매중으로, 켤 때 해외 출고지로 맞춘 줄은 그 출고지로. 앱이 직접 바꾼 사실만 적는다(조회 0).
    집계가 끝난 상태일 때만. 바꾼 줄 수를 돌려준다."""
    from src.services import ss_address_audit as A
    from src.services import durable_job as DJ
    rec = DJ.get(A.census_key(store))
    if rec.get("state") != "done":
        return 0
    by_c = {str(r.get("channel_no")): r for r in rows or [] if r.get("channel_no")}
    n = 0
    for t in rec.get("targets") or []:
        r = by_c.get(str(t.get("c")))
        if not r:
            continue
        t["s"] = "SALE"
        if r.get("switch_to"):
            t["sh"] = str(r["switch_to"])
        n += 1
    if n:
        DJ.save(A.census_key(store), rec)
    return n


def request_rebuild(store: str, why: str = "", rows: Optional[List[Dict]] = None) -> Dict:
    """감독 12-08 오후 10 — 판매 재개·값 올려 켜기로 **켠 줄이 생긴 뒤** 출고지 맞추기 목록을 저절로 다시 만든다(읽기만 · 전송 0).

    목록은 출고지 전수 집계(`ss_address_audit` — 상품마다 GET)에서 판매중·국내 출고지 줄을 고른 것이라, 집계가 옛것이면
    그 뒤에 켠 줄은 목록에 없다(12-08: 집계·목록 12-01 자 · 그날 켠 셰고가 593줄 · 고코스모스 54줄이 목록 밖).
    ① `rows`(방금 켠 줄 `{channel_no, switch_to}`)를 집계 줄에 반영한다(조회 0). ② 집계가 하루 안쪽이면 그 집계로 목록을 바로 다시 만든다.
    ③ 집계가 하루 넘게 묵었거나 없으면 전수 집계를 새로 돌리고 끝나면 목록을 다시 만든다(`census_done`). 집계가 이미 도는 중이면
    끝난 뒤 한 번 더 돈다(도는 중에 켠 줄은 그 집계가 못 봤을 수 있다). 새 목록은 1건 시험부터 다시다(목록마다 1건 먼저)."""
    from src.services import ss_address_audit as A
    from src.services import durable_job as DJ
    cen = DJ.status(A.census_key(store))
    running = cen.get("state") == "running"
    due = {"at": _now(), "why": str(why or "")[:60], "redo": bool(running)}
    if running:
        _st().state_set(REBUILD_KEY.format(store), due)
        return due
    due["patched"] = _patch_census(store, rows or [])
    age = _age_sec(cen.get("finished_at")) if cen.get("state") == "done" else None
    if age is not None and age < CENSUS_FRESH_SEC:
        _st().state_set(REBUILD_KEY.format(store), due)
        return {**due, "rebuilt": census_done(store)}                 # 집계가 새것 — 바로 목록을 다시 만든다
    _st().state_set(REBUILD_KEY.format(store), due)
    r = A.start_census(store, force=True)
    due["started"] = bool(r.get("started") or r.get("ok"))
    return due


def census_done(store: str) -> Dict:
    """출고지 전수 집계가 끝났을 때(집계 걸음이 부른다) — 다시 만들기 요청이 걸려 있으면 목록을 다시 만든다. 요청이 없으면 아무것도 안 한다."""
    due = dict(_st().state_get(REBUILD_KEY.format(store)) or {})
    if not due.get("at"):
        return {"ok": False, "why": "요청 없음"}
    if due.get("redo"):
        from src.services import ss_address_audit as A
        _st().state_set(REBUILD_KEY.format(store), {**due, "redo": False})
        A.start_census(store, force=True)
        return {"ok": True, "again": True}
    from src.services import durable_job as DJ
    if DJ.status(RUN_KEY.format(store)).get("state") == "running":
        return {"ok": False, "why": "출고지 맞추기가 도는 중 — 끝난 뒤 「맞추기 목록 만들기」"}   # 도는 중인 실행의 목록을 갈아끼우지 않는다
    out = build_plan(store)
    _st().state_set(REBUILD_KEY.format(store), {})
    logger.warning("[출고지 맞추기] %s 목록 다시 만듦(%s) — 대상 %s · 그대로 둠 %s", store, due.get("why"), out.get("n"), out.get("keep_n"))
    return {"ok": bool(out.get("ok")), "n": out.get("n"), "error": out.get("error")}


def rebuild_due(store: str) -> Dict:
    return dict(_st().state_get(REBUILD_KEY.format(store)) or {})


def held_origins(store: str) -> set:
    """판매 상태(품절 등) 때문에 못 보낸 줄의 원상품 번호 — 읽기만(씨 뿌리기 없음). 「오늘 누를 것」이 이 줄을 누를 것으로 세지 않게."""
    cur = _st().state_get(HELD_KEY.format(store)) or {}
    return {str(k) for k in (cur.get("rows") or {})}


def restock_switch(store: str, sale_channels) -> Dict:
    """매일 실측 판정 뒤(판매중 전수를 막 읽은 뒤) — 맞추기 목록에 있었고 판매 상태 때문에 못 보낸 줄 중 **지금 판매중**인 줄만 자동으로 맞춘다.
    조건: 목록 1건 시험 통과 · 권한 잠금 아님 · 도는 중 아님. 보내는 길은 손으로 누를 때와 같다(GET → 출고지가 목록 때와 같을 때만 · 6칸)."""
    from src.services import durable_job as DJ
    sale = {str(c) for c in (sale_channels or []) if c}
    held = (held_status(store).get("rows") or {})
    if not held:
        return {"ok": False, "why": "판매 상태로 못 보낸 줄 없음"}
    if locked(store).get("locked"):
        return {"ok": False, "why": "권한 잠금"}
    if DJ.status(RUN_KEY.format(store)).get("state") == "running":
        return {"ok": False, "why": "출고지 맞추기가 도는 중"}
    p = plan(store)
    pr = p.get("probe") or {}
    if not (p.get("ok") and p.get("want") and pr.get("ok") and pr.get("plan_at") == p.get("at")):
        return {"ok": False, "why": "목록 1건 시험 통과 전"}
    done_o = {d.get("origin_no") for d in switched(store) if not d.get("reverted")}
    rows = [r for r in p.get("targets") or [] if str(r.get("origin_no")) in held and r.get("origin_no") not in done_o
            and str(r.get("channel_no")) in sale]
    if not rows:
        return {"ok": False, "why": f"판매중으로 돌아온 줄 없음(못 보낸 줄 {len(held)})"}
    targets = [{"origin_no": r["origin_no"], "channel_no": r.get("channel_no"), "name": r.get("name"), "want": r.get("want") or p["want"],
                "to": str(p["want"].get("shippingAddressId") or r.get("after")), "from": r.get("before")} for r in rows]
    rec = {"store": store, "total": len(targets), "by": "자동(품절→판매중 · 매일 실측 뒤)", "revert": False, "probe": False, "auto_restock": True,
           "plan_at": p.get("at"), "targets": targets, "done": [], "stop": False}
    r = DJ.begin(RUN_KEY.format(store), KIND, rec, by_uid="")
    return {"ok": True, "n": len(targets), "queued": not r.get("started")}


def _register():
    from src.services import durable_job as DJ
    DJ.register(KIND, lambda key, rec, deadline: _step(key, rec, deadline))


_register()
