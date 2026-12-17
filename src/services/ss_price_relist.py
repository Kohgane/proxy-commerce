"""오너 12-02 감독 2 — 「값 올려 켜기」: 마진만 걸린 판매중지 줄을 **맞춘가로 값을 올리고 판매 재개**(한 묶음).

  · 후보 = 목록(`smartstore_relist.plan`) 줄 중 현재가 확인(`cost_live`) · 뺄 사유가 「마진 하한 미만」 하나뿐.
    12-02 오후 감독 2: 시장가 조건·10% 상한은 뺀다(재고 없는 구매대행 — 비싸서 안 팔리는 건 손해가 아니고 싸게 팔리는 게 손해).
      인상 ≤ 30% = 전부 후보. 30% 넘는 줄은 **값이 틀렸을 가능성부터**: 실측 ÷ 장부 옛 원가(원화로) ≥ 1.5 · 변형 최고 원가로 판정한 줄 ·
      실측 통화 ≠ 옛 장부 통화 → 「실측 가격 이상」(안 보냄 · 줄마다 사유). 이상 없으면 후보에 넣고 「인상 30%↑」 표시.
    순서(빈자리보다 후보가 많을 때): 팔린 적 있는 줄 → 스토어 주제 → 인상 폭 작은 순.
  · 한 줄 = ① 판매가를 맞춘가로(`_modify_origin` — 조회한 몸통 위에 `salePrice` 한 칸) ② 판매 재개(`_resume_one` —
    판매 재개와 같은 함수 · 해외 출고지 6칸 맞추기 포함). ②가 실패하면 ①을 바로 원래 가격으로 되돌린다(값만 오른 판매중지 줄 안 남김).
  · 1건 먼저(실패면 멈춤) · 같은 사유 연속 5건 멈춤 · 빈자리(등록 한도) 안쪽만 · 권한 잠금이면 안 보냄.
  · 되돌리기 = 바꾼 줄의 판매가를 원래 값으로 + 판매중지로(바꾸기 전 상태 그대로).
  · 켠 줄은 2시간 지켜보기(`ss_relist_watch`) — 판매중지·금지로 돌아가면 그 상품만 반려 목록.
  · 전송은 오너 탭(관리자 화면 두 번 누름). 후보 목록은 읽기만.
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional

from src.services.sale_margin_guard import DOMESTIC_HOLD, domestic_held_row, domestic_krw

logger = logging.getLogger(__name__)

RUN_KEY = "ss_price_relist:run:{}"
DONE_KEY = "ss_price_relist:done:{}"
KIND = "ss_price_relist"
MAX_PCT = 30.0                                                         # 12-02 오후 감독 2: 이 폭까지는 묻지 않고 후보
ODD_RATIO = 1.5                                                        # 30% 넘는 줄 — 실측 ÷ 옛 장부 원가가 이 배 이상이면 「실측 가격 이상」


#: 12-03 감독 1: 실측 주소가 묶음·세트 상품인지 — 소싱처 상품명·주소 끝 이름에서. 우리 상품명에도 같은 말이 있으면 묶음을 파는 것(괜찮음).
#:   「kit」·「double」처럼 상품 이름 자체에 흔한 낱말은 넣지 않는다(오탐).
_BUNDLE = re.compile(r"(set\s*of\s*\d+|pack\s*of\s*\d+|\b\d+\s*-?\s*(?:pack|pk|pcs|pieces|count|ct)\b|\bbundle\b|\bcombo\b|"
                     r"\b\d+\s*er\s*-?\s*(?:pack|set)\b|\b(?:duo|trio)\b|\d+\s*개\s*(?:입|세트)|세트|묶음)", re.I)


#: 12-03 감독 1: 가게가 같은 상품을 Pack 묶음 변형(1·2·4·10 Pack)으로 판다고 **실측으로 확인한** 가게 — 실측 원가가 묶음 값일 수 있다.
#:   creative.lighting: 블루호스트 `.js` 표본 2/2(StellarOrb 1 Pack $44.95 · 4 Pack $149.95 ↔ 장부 실측 $204.95 /
#:   Solar Powered Garden Spotlight 2·4·10 Pack ↔ 실측 $219.95) · 가게 목록은 두 IP 다 429(전수 못 읽음).
BUNDLE_HOSTS = ("creative.lighting",)


def _vf_why() -> str:
    from src.services import first_verify as _FV
    return _FV.HALT_WHY


def bundle_host(x: Dict) -> str:
    """실측 주소 가게가 묶음 변형으로 파는 가게면 그 가게 이름 — 우리 상품명에 묶음 낱말이 있으면(묶음을 판다) 빈 글자."""
    u = str(x.get("src_url") or "").lower()
    host = u.split("//", 1)[-1].split("/", 1)[0].replace("www.", "")
    if host in BUNDLE_HOSTS and not _BUNDLE.search(str(x.get("name") or "")):
        return host
    return ""


def bundle_word(x: Dict) -> str:
    """실측 주소(상품명 · 주소 끝 이름)에만 있는 묶음 낱말 — 없으면 빈 글자."""
    src = " ".join([str(x.get("src_title") or ""),
                    re.sub(r"[-_/]+", " ", str(x.get("src_url") or "").split("?")[0].rstrip("/").rsplit("/", 1)[-1])])
    m = _BUNDLE.search(src)
    if not m:
        return ""
    if _BUNDLE.search(str(x.get("name") or "")):
        return ""                                                  # 우리도 묶음을 판다
    return m.group(0).strip()


def odd_reasons(x: Dict) -> List[str]:
    """인상 30%↑ 줄이 값이 틀렸을 가능성 — 사유 목록(빈 목록 = 이상 없음). 판매중 값 맞추기(`ss_sale_margin`)도 같은 검증을 쓴다."""
    out = []
    r = x.get("price_ratio")
    if r is not None and float(r) >= ODD_RATIO:
        out.append(f"실측 ÷ 장부 옛 원가 {float(r):.2f}배")
    via = str(x.get("cost_via") or "")
    if "변형 모름" in via or "최고 원가" in via:
        out.append("변형을 몰라 가장 비싼 변형 값으로 판정")
    pc, c = str(x.get("prev_currency") or ""), str(x.get("currency") or "")
    if pc and c and pc != c:
        out.append(f"통화가 바뀜({pc} → {c})")
    if domestic_krw(x):
        out.append(DOMESTIC_HOLD)
    if x.get("url_by_name"):
        # 12-03 오후 감독 2: 실측 주소를 이름으로만 찾은 줄 — 사진·용량·품번으로 같은 상품인지 대조하기 전엔 30%↑ 묶음에서 뺀다
        out.append("실측 주소를 이름으로 찾음 — 같은 상품 대조 전")
    if (b := bundle_word(x)):
        out.append(f"실측 상품이 묶음·세트({b})")
    elif (h := bundle_host(x)):
        out.append(f"가게가 Pack 묶음 변형으로 팜({h}) — 낱개 값 확인 전")
    return out


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _st():
    from src.db import image_translate_queue_pg as st
    return st


def candidates(store: str, *, plan: Optional[Dict] = None) -> Dict:
    """읽기만 — `{ok, at, n, room_left, total, rows[…], over_room, odd[…], by_band}`. 순서 = 팔린 줄 → 스토어 주제 → 인상 폭 작은 순 ·
    빈자리 넘는 줄은 `over_room`으로 따로."""
    from src.services import smartstore_relist as SR
    p = plan if plan is not None else SR.plan(store)
    rows = [x for x in p.get("rows") or [] if isinstance(x, dict)]
    done_o = {d.get("origin_no") for d in done_rows(store) if not d.get("reverted")}
    from src.services import row_drop as RD                       # 12-04 오후 감독 2: 오너가 이 목록에서 뺀 줄
    dropped = RD.ids(RD.scope("price", store))
    c, odd, domestic = [], [], []
    # 감독 12-05 오후 3: 즉시할인 걸린 줄도 넣는다 — 맞춘가 = 손님 값, 판매가는 보내기 직전 할인을 다시 읽어 정함(`_set_price` buyer_plan)
    for x in rows:
        if x.get("origin_no") in done_o or str(x.get("channel_no")) in dropped:
            continue
        if domestic_krw(x):
            ex = list(x.get("exclude") or [])
            if ex in (["margin_low"], ["domestic_krw"]) and not x.get("owner_ok"):
                domestic.append(domestic_held_row(x))
            continue
        if not (x.get("cost_live") and list(x.get("exclude") or []) == ["margin_low"]
                and x.get("fit_price") and x.get("fit_pct") is not None):
            continue
        if float(x["fit_pct"]) <= MAX_PCT:
            c.append(x)
            continue
        why = odd_reasons(x)
        if why:
            odd.append({**{k: x.get(k) for k in ("channel_no", "name", "sale_price", "fit_price", "fit_pct", "cost", "currency")},
                        "why": " · ".join(why)})
        else:
            c.append(x)
    odd += domestic                                                # 화면은 앞 20건만 — 국내 원가 보류가 외화 보류 사유를 밀어내지 않게 뒤로
    c.sort(key=lambda x: (0 if (int(x.get("sold_ss") or 0) + int(x.get("sold_cp") or 0)) > 0 else 1,
                          0 if x.get("tier") == 3 else 1, float(x["fit_pct"]), str(x.get("channel_no"))))
    room, room_at = p.get("room"), p.get("at")
    try:                                                           # 감독 12-08 밤: 목록을 만든 뒤 다시 읽은 상태별 수가 있으면 그 빈자리가 맞다
        live = SR.counts_live(store, p)                            #   (12-08 셰고가 — 593건을 켠 뒤에도 「빈자리 388」로 보였다 · 실제 28)
        if isinstance(live.get("room"), int):
            room, room_at = int(live["room"]), live.get("at")
    except Exception as exc:                                       # noqa: BLE001 — 못 읽으면 목록의 수 그대로
        logger.warning("[값 올려 켜기] 실측 빈자리 못 읽음(목록 수 사용): %s", type(exc).__name__)
    # 빈자리를 잰 때(목록 만든 때 또는 다시 읽은 때) **뒤에** 값 올려 켜기로 켠 줄은 그만큼 자리를 이미 썼다(앱이 직접 켠 사실 · 조회 0).
    #   12-08 셰고가: 목록 빈자리 388에서 값 올려 켜기 360건이 안 빠져 「빈자리 388」로 남았다 — 다시 읽은 수가 없는 스토어였다(실제 28).
    used = sum(1 for d in done_rows(store) if not d.get("reverted") and str(d.get("at") or "") > str(room_at or ""))
    room_n = max(0, int(room) - int(p.get("on") or 0) - used) if isinstance(room, int) else None   # 켤 목록이 먼저 빈자리를 쓴다
    keep = ("origin_no", "channel_no", "name", "sale_price", "fit_price", "fit_up", "fit_pct", "margin", "floor", "cost", "currency",
            "cost_src", "switch_to", "tier", "sold_ss", "sold_cp", "list_price")
    from src.services.ss_sale_margin import discount_note
    pick = [{**{k: x.get(k) for k in keep}, "over30": float(x["fit_pct"]) > MAX_PCT, "disc": discount_note(x)} for x in c]
    total = len(pick)
    all_rows = list(pick)                                          # 12-04 감독 5: 넘침 계산(판매 재개와 합쳐 자를 순서)은 자르기 전 전체로
    over = pick[room_n:] if room_n is not None else []
    pick = pick[:room_n] if room_n is not None else pick

    def band(v):
        v = float(v)
        return "≤5%" if v <= 5 else "5~10%" if v <= 10 else "10~15%" if v <= 15 else "15~30%" if v <= 30 else "30%↑"
    by_band: Dict[str, int] = {}
    for x in pick:
        by_band[band(x["fit_pct"])] = by_band.get(band(x["fit_pct"]), 0) + 1
    return {"ok": bool(p.get("rows") is not None), "at": p.get("at"), "store": store, "n": len(pick), "rows": pick, "all_rows": all_rows, "total": total,
            "dropped": RD.listing(RD.scope("price", store)),
            "over_room": len(over), "room_left": room_n, "room_at": room_at, "room_used": used, "max_pct": MAX_PCT, "odd": odd, "odd_n": len(odd), "by_band": by_band,
            "sold_n": sum(1 for x in pick if (int(x.get("sold_ss") or 0) + int(x.get("sold_cp") or 0)) > 0),
            "theme_n": sum(1 for x in pick if x.get("tier") == 3)}


def done_rows(store: str) -> List[Dict]:
    return [d for d in (_st().state_get(DONE_KEY.format(store)) or {}).get("rows") or [] if isinstance(d, dict)]


def _ceil10(v: float) -> int:
    import math
    return int(math.ceil(round(float(v), 6) / 10.0) * 10)


def discount_of(op: Dict) -> Dict:
    """원상품의 즉시할인 — `{kind: none|WON|PERCENT|odd, value, line}`. 감독 12-05 오후 3: 할인 걸린 줄도 값 맞추기에 넣는다.
    PC(discountMethod)와 모바일(mobileDiscountMethod)이 다르면 손님 값이 하나가 아니라 `odd`(보내지 않음)."""
    pol = ((op or {}).get("customerBenefit") or {}).get("immediateDiscountPolicy") or {}
    dm, mm = pol.get("discountMethod") or {}, pol.get("mobileDiscountMethod") or {}

    def key(m):
        return (str(m.get("unitType") or "").upper(), float(m.get("value") or 0)) if m else None
    if not dm and not mm:
        return {"kind": "none", "value": 0, "line": ""}
    if mm and key(mm) != key(dm):
        return {"kind": "odd", "value": 0, "line": f"PC 즉시할인 {key(dm)}과 모바일 즉시할인 {key(mm)}이 달라 손님 값이 하나가 아님"}
    unit, v = key(dm)
    if v <= 0:
        return {"kind": "none", "value": 0, "line": ""}
    if unit == "WON":
        return {"kind": "WON", "value": int(v), "line": f"즉시할인 {int(v):,}원"}
    if unit == "PERCENT" and 0 < v < 100:
        return {"kind": "PERCENT", "value": v, "line": f"즉시할인 {v:g}%"}
    return {"kind": "odd", "value": v, "line": f"즉시할인 꼴을 모름({unit} {v:g})"}


def buyer_of(sale: int, d: Dict) -> int:
    """판매가(salePrice)에 할인을 걸었을 때 손님이 내는 값."""
    if d.get("kind") == "WON":
        return int(sale) - int(d["value"])
    if d.get("kind") == "PERCENT":
        return int(round(int(sale) * (1 - float(d["value"]) / 100.0)))
    return int(sale)


def list_for(buyer: int, d: Dict) -> int:
    """손님 값을 `buyer`로 만들 판매가 — 원 할인: 맞춘가 + 할인액 · 율 할인: 맞춘가 ÷ (1 − 율), 10원 단위 올림(감독 12-05 오후 3)."""
    if d.get("kind") == "WON":
        return int(buyer) + int(d["value"])
    if d.get("kind") == "PERCENT":
        return _ceil10(int(buyer) / (1 - float(d["value"]) / 100.0))
    return int(buyer)


#: 목록 만든 때 손님 값과 지금 손님 값이 이만큼 넘게 다르면 할인이 바뀐 것으로 본다(율 할인 끝자리 반올림 여유)
BUYER_TOL = 10


def _set_price(up, origin_no: str, price: int, *, up_only: bool = False, expect: Optional[Dict] = None,
               buyer_plan: Optional[int] = None) -> Dict:
    """`up_only` = 올리기 작업(판매중 값 맞추기 · 값 올려 켜기) — 보내기 직전 다시 읽은 지금 값이 맞춘가 이상이면 안 보낸다.
    12-03 자동 첫 회: 목록 뒤에 다른 손이 58,700원으로 올려 둔 줄을 맞춘가 54,000원으로 **내렸다**(「값 내리기 제외」 위반) — 그 길을 막는다.
    되돌리기는 `up_only=False`(원래 값으로 돌아가는 건 내려가도 맞다)."""
    seen: Dict = {}

    def mutate(op):
        cur = int(float(op.get("salePrice") or 0))
        seen["cur"] = cur
        why = LG.changed(op, expect)                               # 12-04 감독 3: 목록 만든 뒤 다른 손이 바꾼 줄은 안 보냄
        if why:
            seen["changed"] = why
            return None
        if buyer_plan is not None:
            # 감독 12-05 오후 3: `price` = 손님이 낼 값(맞춘가). 보내기 직전 할인을 다시 읽어 판매가를 정하고,
            #   목록 만든 때 손님 값(할인가)과 지금 손님 값이 다르면(할인이 생김·바뀜·꺼짐) 안 보낸다.
            d = discount_of(op)
            if d["kind"] == "odd":
                seen["changed"] = d["line"] + " — 안 보냄"
                return None
            now_buyer = buyer_of(cur, d)
            if abs(now_buyer - int(buyer_plan)) > BUYER_TOL:
                seen["changed"] = (f"즉시할인이 목록 만든 뒤 바뀜(목록 때 손님 값 {int(buyer_plan):,}원 · 지금 {now_buyer:,}원"
                                   + (f" · 지금 {d['line']}" if d["line"] else " · 지금 할인 없음") + ") — 안 보냄")
                return None
            want = list_for(int(price), d)
            seen.update(target=want, discount=d["line"], buyer_now=now_buyer)
            if cur == want or (up_only and now_buyer >= int(price)):
                return None
            return {"salePrice": want}
        if cur == int(price) or (up_only and cur >= int(price)):
            return None
        seen["target"] = int(price)
        return {"salePrice": int(price)}
    from src.services import live_guard as LG
    r = up._modify_origin(origin_no, mutate)
    before = int(float(((r.get("before") or {}).get("salePrice")) or 0)) or int(seen.get("cur") or 0)
    if seen.get("changed"):
        return LG.skip_row(seen["changed"], before)
    disc = {k: seen[k] for k in ("discount",) if seen.get(k)}
    if r.get("unchanged"):
        nb = int(seen.get("buyer_now") or before)
        if up_only and nb > int(price):
            why = f"이미 손님 값 {nb:,}원(맞춘가 {int(price):,}원보다 높음)" if disc else f"이미 {before:,}원(맞춘가 {int(price):,}원보다 높음)"
            return {"ok": True, "before": before, "skipped": True, "raw": why + " — 안 내림", **disc}
        return {"ok": True, "before": before, "raw": "이미 그 가격", **disc}
    out = {"ok": bool(r.get("success")), "before": before, "raw": "" if r.get("success") else str(r.get("error") or r.get("raw") or "")[:400], **disc}
    if seen.get("target") is not None:
        out["sent_price"] = int(seen["target"])                    # 판매가로 보낸 값(할인 걸린 줄은 맞춘가 + 할인) — 첫 1건 대조가 이 값을 본다
    from src.uploaders import naver_tags as NT
    return NT.carry(out, r)                                        # 감독 12-08 밤 14b · 12-10 오후 6: 네이버가 거부한 태그를 빼고 보낸 줄


def _go_one(up, t: Dict, want6: Dict) -> Dict:
    """값 올림 → 재개. 재개가 실패하면 값을 원래대로(판매중지 줄에 값만 오른 채로 두지 않음)."""
    from src.services import smartstore_relist as SR
    if domestic_krw(t):  # 배포 전 만든 실행 목록도 보호
        return {"ok": True, "skipped": True, "raw": DOMESTIC_HOLD}
    pr = _set_price(up, t["origin_no"], int(t["fit_price"]), up_only=True,
                    expect={"salePrice": t.get("list_price") or t.get("sale_price"), "statusType": "SUSPENSION"},
                    buyer_plan=_buyer_plan(t))
    if pr.get("skipped") and "다른 손" in str(pr.get("raw") or ""):
        return {"ok": True, "skipped": True, "raw": pr["raw"], "before_price": pr.get("before")}   # 값도 상태도 안 건드림
    if not pr.get("ok"):
        return {"ok": False, "raw": "가격 바꾸기 실패 — " + pr["raw"], "before_price": pr.get("before")}
    rs = SR._resume_one(up, t["origin_no"], t.get("switch_to") or "", want6)
    if not rs.get("ok"):
        back = (_set_price(up, t["origin_no"], int(pr["before"])) if not pr.get("skipped") else {"ok": True}) if pr.get("before") else {"ok": False}
        return {"ok": False, "raw": "판매 재개 실패 — " + str(rs.get("raw") or "")[:360] + ("" if back.get("ok") else " · 가격 되돌리기도 실패(확인 필요)"),
                "before_price": pr.get("before"), "price_restored": bool(back.get("ok")),
                **({"sent": rs["sent"], "naver_full": rs.get("naver_full", "")} if rs.get("sent") else {})}
    out = {"ok": True, "raw": "", "before_price": pr.get("before"), **{k: pr[k] for k in ("sent_price", "discount") if pr.get(k)}}
    td = list(dict.fromkeys(list(pr.get("tags_dropped") or []) + list(rs.get("tags_dropped") or [])))   # 값 단계 + 재개(출고지) 단계에서 뺀 태그
    return {**out, **({"tags_dropped": td} if td else {})}


def _buyer_plan(t: Dict) -> Optional[int]:
    """목록 만든 때 손님 값(할인가) — 목록에 판매가(list_price)가 없던 옛 목록은 None(할인 확인 길 없이 예전처럼)."""
    if t.get("list_price") in (None, "") or t.get("sale_price") in (None, ""):
        return None
    try:
        return int(float(t["sale_price"]))
    except (TypeError, ValueError):
        return None


def _revert_one(up, t: Dict) -> Dict:
    pr = _set_price(up, t["origin_no"], int(t["before_price"]))
    if not pr.get("ok"):
        return {"ok": False, "raw": "가격 되돌리기 실패 — " + pr["raw"]}
    res = up._api_request("PUT", f"/v1/products/origin-products/{t['origin_no']}/change-status", data={"statusType": "SUSPENSION"})
    if not isinstance(res, dict) or "error" in res:
        return {"ok": False, "raw": "가격은 되돌렸고 판매중지 실패 — " + str((res or {}).get("error") if isinstance(res, dict) else res)[:300]}
    return {"ok": True, "raw": ""}


_RUNNER: Dict = {}


def start(store: str, confirm: int, by: str, *, by_uid: str = "", revert: bool = False, runner=None) -> Dict:
    from src.services import durable_job as DJ
    from src.services import smartstore_relist as SR
    key = RUN_KEY.format(store)
    if DJ.status(key).get("state") == "running":
        return {"ok": False, "error": "이미 도는 중이에요."}
    lk = SR.authority(store)
    if lk.get("locked"):
        return {"ok": False, "locked": True, "error": lk.get("line") or "판매 재개 권한이 잠겨 있어요"}
    try:                                                           # 감독 12-08 밤 14a: 새 실행이 지난 기록을 덮어쓰기 전에 인증 거부 줄을 적어 둔다
        SR.remember_cert(store, _st().state_get(key) or {})
    except Exception as exc:                                       # noqa: BLE001
        logger.warning("[값 올려 켜기] 지난 인증 거부 줄 적기 실패(계속): %s", type(exc).__name__)
    if revert:
        targets = [{k: d.get(k) for k in ("origin_no", "channel_no", "name", "before_price", "fit_price")}
                   for d in done_rows(store) if not d.get("reverted") and d.get("before_price")]
    else:
        c = candidates(store)
        targets = c["rows"]
    if not targets:
        return {"ok": False, "error": "보낼 줄이 없어요." if not revert else "되돌릴 줄이 없어요."}
    if confirm is not None and int(confirm) != len(targets):
        return {"ok": False, "error": f"건수가 바뀌었어요(지금 {len(targets)}건) — 화면을 새로 고친 뒤 다시 눌러 주세요."}
    if runner is not None:
        _RUNNER[store] = runner
    rec = {"store": store, "total": len(targets), "by": str(by or "")[:200], "revert": bool(revert), "targets": targets,
           "done": [], "stop": False}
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
        if rec.get("revert"):
            runner = lambda t: _revert_one(up, t)                                     # noqa: E731
        else:
            runner = lambda t: _go_one(up, t, rec.get("want6") or {})                 # noqa: E731
    targets = rec.get("targets") or []
    while time.time() < deadline:
        cur = _st().state_get(key) or rec
        if cur.get("stop"):
            cur.update(state="stopped", stopped_at=_now())
            return _finish(cur)
        if not cur.get("revert") and "want6" not in cur and _RUNNER.get(store) is None:
            from src.services import ss_ship_switch as SW
            bw = SW.base_want(store)
            cur["want6"] = bw.get("want") or {}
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
        cur.setdefault("done", []).append({**{k: t.get(k) for k in ("origin_no", "channel_no", "name", "fit_price", "sale_price")},
                                           "before_price": r.get("before_price") or t.get("before_price") or t.get("sale_price"),
                                           "ok": bool(r.get("ok")), "raw": r.get("raw", ""), "skipped": bool(r.get("skipped")),
                                           "code": "" if r.get("ok") else SR.reason_code(r.get("raw")),
                                           **{k: r[k] for k in ("sent_price", "discount", "tags_dropped") if r.get(k)},
                                           **({"sent": r["sent"], "naver_full": r.get("naver_full", ""),
                                               "fix_ver": __import__("src.services.ss_ship_switch", fromlist=["x"]).CUSTOMS_FIX_VER}
                                              if r.get("sent") else {})})
        dn = cur["done"]
        halt = ""
        if len(dn) == SR.FIRST_PROBE and not dn[-1]["ok"] and len(targets) > SR.FIRST_PROBE:
            halt = "first_fail"
        elif len(dn) >= SR.SAME_REASON_STOP and all(not d["ok"] for d in dn[-SR.SAME_REASON_STOP:]) \
                and len({d.get("code") for d in dn[-SR.SAME_REASON_STOP:]}) == 1 and len(dn) < len(targets):
            halt = "same_reason"
        if not halt:                                                 # 12-03 오후 감독 4: 첫 1건 다시 읽어 대조
            from src.services import first_verify as _FV
            halt = _FV.first_halt(store, "price_sale", t, dn, up=up, revert=bool(cur.get("revert")))
        cur["progress"] = {"n": len(dn), "total": len(targets), "label": f"{'되돌리기' if cur.get('revert') else '값 올려 켜기'} {len(dn):,}/{len(targets):,}"}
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
    ok = [d for d in rec.get("done") or [] if d.get("ok") and not d.get("skipped")]   # 건너뛴 줄(다른 손이 바꿈)은 되돌릴 것·지켜볼 것 없음
    if rec.get("revert"):
        back = {d["origin_no"] for d in ok}
        for d in acc:
            if d.get("origin_no") in back:
                d["reverted"] = True
    else:
        acc += [{**d, "at": rec["finished_at"]} for d in ok]
        try:                                                       # 12-02 감독 2: 켠 줄 2시간 지켜보기
            from src.services import ss_relist_watch as W
            W.add(store, ok)
        except Exception as exc:                                   # noqa: BLE001
            logger.warning("[값 올려 켜기] 지켜보기 못 넣음: %s", exc)
    _st().state_set(DONE_KEY.format(store), {"rows": acc})
    _st().state_set(RUN_KEY.format(store), rec)
    try:                                                           # 감독 12-08 밤 14a: 인증 정보가 없어 거부된 줄은 다음부터 후보에서 뺀다
        SR.remember_cert(store, rec)
    except Exception as exc:                                       # noqa: BLE001
        logger.warning("[값 올려 켜기] 인증 거부 줄 적기 실패(계속): %s", type(exc).__name__)
    if ok:
        try:                                                       # 감독 12-08 오후 12: 요약 「상태별 수」가 실행 전 값으로 남지 않게
            SR.refresh_counts(store, None, "값 올려 켜기 되돌리기 끝" if rec.get("revert") else "값 올려 켜기 끝")
        except Exception as exc:                                   # noqa: BLE001
            logger.warning("[값 올려 켜기] 상태별 수 다시 읽기 실패(계속): %s", type(exc).__name__)
        try:                                                       # 감독 12-08 오후 10: 켠 줄이 생겼으니 출고지 목록을 다시(전수 집계부터 · 읽기만)
            from src.services import ss_ship_switch as SW
            if not rec.get("revert"):                               # 되돌리기는 다시 판매중지로 — 목록에 새로 잡힐 줄이 없다
                sw_by = {str(t.get("channel_no")): str(t.get("switch_to") or "") for t in rec.get("targets") or []}
                SW.request_rebuild(store, "값 올려 켜기 끝", [{"channel_no": d.get("channel_no"), "switch_to": sw_by.get(str(d.get("channel_no")), "")} for d in ok])
        except Exception as exc:                                   # noqa: BLE001
            logger.warning("[값 올려 켜기] 출고지 목록 다시 만들기 요청 실패(계속): %s", type(exc).__name__)
    return rec


def run_state(store: str) -> Dict:
    from src.services import durable_job as DJ
    return DJ.status(RUN_KEY.format(store))


def _register():
    from src.services import durable_job as DJ
    DJ.register(KIND, lambda key, rec, deadline: _step(key, rec, deadline))


_register()
