"""오너 12-02 오후 감독 1·2 — **판매중** 줄 마진 전수(지금 손해로 팔리는 줄) · 판매중 값 맞추기 · 품절 처리 · 자리 비우기.

  · 판정은 판매 재개 목록과 **같은 함수**(`smartstore_relist._judge_row` — 현재가 실측·관부가세·배송·수수료·변형 최고 원가 ·
    팔린 줄은 하한 15%). 원가·소싱처는 같은 장부(`relist_ledger` — 판매중 줄도 12-02부터 같은 파일로 들어온다).
  · 결과(읽기만 · 저장): 마진 하한 미만 · 그중 역마진(팔면 손해) · 현재가 미확인 · 소싱처 품절·내려감인데 판매중 · 중복 판매중 ·
    다시 등록 묶음의 옛 줄(손검수 대분류 틀림).
  · 보내기(오너 탭 · 두 번 누름 · 1건 먼저 · 같은 사유 연속 5건 멈춤 · 되돌리기):
      price   = 판매중 값 맞추기 — 지금가 → 맞춘가(현재가 확인 · 원가를 믿을 수 있는 줄 · 인상 30% 이하). 판매 상태는 그대로.
                12-03 감독 1: 「1건 먼저」가 고르는 줄 = 인상 폭이 가장 작은 줄 → 그 뒤 역마진 → 마진 미달(마진 낮은 순).
      price_big = 인상 30%↑ — 값 올려 켜기와 같은 검증(실측 ÷ 옛 원가 · 변형 최고 원가 · 통화 · 원화 국내 가게 · 실측 상품이 묶음·세트)을
                통과한 줄만 따로 한 묶음(「30%↑ n건」 따로 누름). 못 통과한 줄은 「실측 가격 이상」으로 빼고 보내지 않는다.
      soldout = 품절 처리 — 소싱처 **품절** 줄의 재고를 0으로(판매중지 아님 · 되돌리기 = 원래 재고).
      suspect = 원가 의심 · 역마진 가능 — 역마진인데 값 검증을 못 통과한 줄(원가가 이 상품 값이 아닐 수 있음 · 그래도 손해 위험) →
                재고 0(품절 처리와 같은 길 · 되돌리기 = 원래 재고). 원화 국내 가게 줄은 넣지 않는다(마진식이 틀린 것이지 손해가 아님).
      free    = 자리 비우기 — 소싱처에서 **내려간** 줄 · 같은 상품 중복 판매중 줄 → 판매중지(되돌리기 = 판매 재개).
      restock = 재고 되살리기(12-03 감독 3) — 우리가 품절 처리한 줄이 매일 실측에서 다시 「재고 있음」이면 원래 재고로(오너 탭).
  · 매일(12-03 감독 3 — Claude 없이): 오라클 일과가 두 스토어 소싱처 실측을 장부에 넣으면 마지막 조각에서 판매중 판정을 다시 만들고
    `daily_summary`가 「판매중인데 역마진 n · 품절 n · 내려감 n · 재입고 n」을 오너에게 **하루 한 통**(전부 0이면 안 보냄).
    실측이 이틀 넘게 안 들어오면 `live_stale_check`가 하루 한 통(끊김 감시).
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

from src.services.sale_margin_guard import DOMESTIC_HOLD, domestic_held_row, domestic_krw

logger = logging.getLogger(__name__)

PLAN_KEY = "ss_sale_margin:plan:{}"
RUN_KEY = "ss_sale_fix:run:{}"
DONE_KEY = "ss_sale_fix:done:{}"
LAST_KEY = "ss_sale_fix:last:{}:{}"                                  # (스토어, 작업) — 작업마다 지난 실행 원문
KIND = "ss_sale_fix"
MODES = ("confirm", "price", "price_big", "soldout", "suspect", "free", "restock")
MODE_KO = {"confirm": "상품 확인 필요 — 재고 0(이름·사진이 서로 다른 상품)", "price": "판매중 값 맞추기", "price_big": "판매중 값 맞추기 — 인상 30%↑", "soldout": "품절 처리",
           "suspect": "원가 의심 · 역마진 가능 — 재고 0", "free": "자리 비우기", "restock": "재고 되살리기"}
DAILY_KEY = "ss_sale_margin:daily:{}"
STALE_HOURS = 48
STOCK_MODES = ("soldout", "suspect", "confirm")
WATCH_MODES = ("price", "price_big", "soldout", "suspect", "confirm")
PAGE = 500
MAX_PAGES = 10


def _vf_why() -> str:
    from src.services import first_verify as _FV
    return _FV.HALT_WHY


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


DISC_BIG = 0.40          # 즉시할인이 판매가의 이 비율 이상이면 「할인이 큼」 — 등록 때 값·지금 값·원가를 나란히 보인다(감독 12-05 밤 5)


def _reg_price(o: Optional[Dict], channel_no: str) -> Dict:
    """우리 등록 기록에 남은 등록 때 판매가(`uploaded[].price.sell_krw`) — 앱으로 올린 줄만 있다(없으면 빈 dict · 지어내지 않음)."""
    for u in (((o or {}).get("ex") or {}).get("uploaded") or []):
        if isinstance(u, dict) and str(channel_no) in (str(u.get("channel_product_no") or ""), str(u.get("product_id") or "")):
            pr = u.get("price") if isinstance(u.get("price"), dict) else {}
            if pr.get("sell_krw"):
                return {"krw": int(float(pr["sell_krw"])), "at": str(pr.get("at") or u.get("at") or "")[:10]}
    return {}


def fill_discount(up, rows: List[Dict], *, budget_sec: float = 25.0, max_rows: int = 300) -> Dict:
    """감독 12-05 밤 5 — 즉시할인 걸린 값 맞추기 후보 줄: 원상품을 **GET만** 해서 할인 꼴(원·율)을 확정하고 실제 보낼 판매가(`send_price`)를 적는다.
    화면의 「약」을 실제 값으로 바꾸려는 것 — 보낼 때는 여전히 보내기 직전에 다시 읽는다. 시간(`budget_sec`) 안에 못 본 줄은 「약」으로 남는다."""
    from src.services import ss_price_relist as PR
    t0, n, left = time.time(), 0, 0
    cand = [x for x in rows if x.get("disc") and x.get("fit_price") and x.get("below") and x.get("origin_no")]
    cand.sort(key=lambda x: (float(x.get("fit_pct") or 0), str(x.get("channel_no"))))
    for x in cand[:max_rows]:
        if time.time() - t0 > budget_sec:
            left += 1
            continue
        try:
            res = up._api_request("GET", f"/v2/products/origin-products/{x['origin_no']}")
        except Exception:                                            # noqa: BLE001 — 한 줄 못 읽어도 나머지는 본다
            res = None
        op = res.get("originProduct") if isinstance(res, dict) else None
        if not isinstance(op, dict):
            left += 1
            continue
        d = PR.discount_of(op)
        x["disc_kind"], x["disc_value"] = d["kind"], d["value"]
        if d["kind"] in ("WON", "PERCENT"):
            x["send_price"] = PR.list_for(int(x["fit_price"]), d)
        elif d["kind"] == "odd":
            x["odd"] = " · ".join(v for v in (x.get("odd"), d["line"]) if v)
        n += 1
    return {"checked": n, "left": left, "candidates": len(cand)}


def build_plan(store: str, *, up=None, fetched: Optional[Dict] = None, disc_budget: float = 25.0) -> Dict:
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
                                            "sold_ss", "sold_cp", "tier", "category", "price_ratio", "cost_via", "prev_currency",
                                            "src_url", "src_title", "url_by_name", "ship_krw", "ship_src", "ship_at", "duty_krw", "ship_unknown")}
                    | {"odd": odd_reason(j), "check": " · ".join(_check(j)), "conflict": str((L or {}).get("conflict") or "")}
                    | {"src_state": src_state, "rereg": bool(rereg.get(r["channel_no"])),
                       "below": m is not None and fl is not None and m < fl, "neg": m is not None and m < 0})
        apply_ship_rule(rows[-1], j)
        rows[-1]["list_price"] = r.get("list_price")
        # 감독 12-05 오후 3: 즉시할인 걸린 줄도 값 맞추기에 넣는다(12-05 오후 5에 뺐던 것 되돌림) — 마진·30% 검증은 손님 값(할인가),
        #   보낼 판매가는 보내기 직전 할인을 다시 읽어 정한다(`ss_price_relist._set_price` buyer_plan). 화면엔 한 줄만.
        rows[-1]["disc"] = discount_note(r)
        try:
            _lp, _sp = int(float(r.get("list_price") or 0)), int(float(r.get("sale_price") or 0))
        except (TypeError, ValueError):
            _lp = _sp = 0
        if _lp and _sp and _lp > _sp and (_lp - _sp) / _lp >= DISC_BIG:
            rows[-1]["disc_big"] = True                              # 할인이 판매가의 40%↑ — 화면에 등록 때 값·지금 값·원가를 나란히
            rows[-1]["reg_price"] = _reg_price(ours.get(r["channel_no"]), r["channel_no"])
        if rows[-1]["conflict"]:
            # 감독 12-05 밤 3: 이름과 대표 사진이 서로 다른 상품 — 가려질 때까지 값은 건드리지 않는다(재고 0 후보 「상품 확인 필요」)
            if not domestic_krw(rows[-1]):                           # 원화 원가 줄은 `apply_ship_rule`이 이미 붙였다
                rows[-1]["odd"] = " · ".join(x for x in ("상품 확인 필요 — " + rows[-1]["conflict"], rows[-1]["odd"]) if x)
    dup = _dups(rows)
    for x in rows:
        x["dup_of"] = dup.get(str(x["channel_no"]), "")
    disc_fill = {}
    if up is not None and disc_budget > 0:
        try:
            disc_fill = fill_discount(up, [x for x in rows if not x["dup_of"]], budget_sec=disc_budget)
        except Exception as exc:                                     # noqa: BLE001 — 할인 꼴 확인 실패가 판정을 막지 않는다(화면은 「약」)
            logger.warning("[판매중 마진] 할인 꼴 확인 실패(계속): %s", exc)
    rule = R.rules()
    limit = int(rule.get("limit") or 1000)
    out = {"ok": True, "store": store, "at": _now(), "total": fetched.get("total"), "read": len(rows), "complete": bool(fetched.get("complete")),
           "limit": limit, "rows": rows, "disc_fill": disc_fill}
    out.update(summary(rows))
    _st().state_set(PLAN_KEY.format(store), out)
    logger.info("[판매중 마진] %s — 판매중 %d · 손해(올릴 줄) %d · 역마진 %d · 미확인 %d · 품절 %d · 내려감 %d · 중복 %d", store, len(rows),
                out["below"], out["neg"], out["unmeasured"], out["soldout"], out["gone"], out["dup"])
    return out


_UNKNOWN_SHIP_NOTE = "운임 미확인(줄별로 잰 해외배송 없음) — 값 맞추기에서 뺌"


def apply_ship_rule(x: Dict, j: Dict) -> Dict:
    """감독 12-15 14:25 편지 1·2 — 판매중 줄의 값 맞추기 규칙(줄 `x` 를 그 자리에서 고친다).

    - **해외배송을 줄별로 잰 줄**: 마진은 오너 정책 식 값. **손해(마진 0% 미만)일 때만** 올릴 줄(`below`)이고 맞출 값은 27% 값(`loss_price` · 100원 올림).
      손해가 아닌 줄은 건드리지 않는다(12-02 오너: 27% 일괄 인상 뒤 주문 끊겨 되돌림).
    - **못 잰 줄**(원가는 있음): 「운임 미확인」 — 마진은 예전 식(기본 운임) 값이라 판정 근거로 쓰지 않는다. 올리지도 내리지도 않는다
      (`below`·`neg`·맞춘가를 비우고 `ship_unknown` 으로 따로 센다).
    원가가 없는 줄은 그대로(원가 미확인)."""
    if domestic_krw(x) or domestic_krw(j):
        conflict = str(x.get("conflict") or "").strip()
        odd = f"상품 확인 필요 — {conflict} · {DOMESTIC_HOLD}" if conflict else DOMESTIC_HOLD
        x.update(margin=None, below=False, neg=False, fit_price=None, fit_up=None, fit_pct=None,
                 ship_unknown=False, ship_note=DOMESTIC_HOLD, odd=odd)
        for key in ("send_price", "loss_price", "policy_price"):
            x.pop(key, None)
        note = str(x.get("cost_note") or "").removesuffix(_UNKNOWN_SHIP_NOTE).rstrip(" ·")
        x["cost_note"] = note if DOMESTIC_HOLD in note else " · ".join(filter(None, (note, DOMESTIC_HOLD)))
        return x
    if x.get("cost") is None or x.get("margin") is None:
        return x
    if j.get("ship_krw") is None:
        x.update(ship_unknown=True, below=False, neg=False, fit_price=None, fit_up=None, fit_pct=None)
        x["cost_note"] = " · ".join(t for t in (str(x.get("cost_note") or ""), _UNKNOWN_SHIP_NOTE) if t)
        return x
    sale = int(float(x.get("sale_price") or 0))
    loss = float(x["margin"]) < 0
    x["below"] = loss
    x["ship_note"] = f"해외배송 {int(float(j['ship_krw'])):,}원({j.get('ship_src') or '운임 실측'}" + (f" · {j.get('ship_at')}" if j.get("ship_at") else "") + ")"
    if loss and j.get("loss_price") and sale > 0:
        fp = -(-int(j["loss_price"]) // 100) * 100
        x.update(fit_price=fp, fit_up=fp - sale, fit_pct=round((fp - sale) / sale * 100, 1))
    else:
        x.update(fit_price=None, fit_up=None, fit_pct=None)
    return x


def _check(j: Dict) -> List[str]:
    """12-03 감독 1: 값 올려 켜기와 같은 검증 사유(인상 30%↑ 줄에 건다 · 빈 목록 = 통과)."""
    from src.services import ss_price_relist as PR
    return PR.odd_reasons(j)


def discount_note(r: Dict) -> str:
    """판매가(salePrice)와 할인가(discountedPrice)가 다르면 한 줄 — 같거나 모르면 ""."""
    try:
        lp, sp = int(float(r.get("list_price") or 0)), int(float(r.get("sale_price") or 0))
    except (TypeError, ValueError):
        return ""
    if lp and sp and lp > sp:
        return f"즉시할인 걸림(판매가 {lp:,} · 손님 값 {sp:,}) — 손님 값을 맞춘가로, 판매가는 보내기 직전 할인을 다시 읽어 정함"
    return ""


def _expect_price(t: Dict):
    """보내기 직전 대조할 판매가 = 목록의 **판매가(salePrice)** — 할인가와 비교하면 할인 걸린 줄은 늘 「다른 손이 바꿈」(12-05 25건)."""
    return t.get("list_price") or t.get("sale_price")


def odd_reason(j: Dict) -> str:
    """값 맞추기 보류 사유 — 실측 원가가 이 줄 값이 아닐 수 있다(12-02 오후 손검수: 크리에이티브라이팅 조명 역마진 −555%는
    「변형 모름 → 가장 비싼 변형(묶음) 값」이었다 · 우리는 낱개를 판다). 켤 목록엔 보수적이지만 판매중 값을 올리면 틀린 값이 된다.
    빈 글자 = 그대로 써도 됨."""
    if domestic_krw(j):
        return DOMESTIC_HOLD
    if "price_odd" in (j.get("exclude") or []):
        return "실측 가격 이상(옛 장부 원가와 2배 넘게 다름)"
    via = str(j.get("cost_via") or "")
    if "변형 모름" in via or "최고 원가" in via:
        return "변형을 몰라 가장 비싼 변형 값으로 잼(묶음일 수 있음)"
    from src.services import ss_price_relist as PR
    if (h := PR.bundle_host(j)):
        # 12-03 감독 1: 가게가 Pack 묶음 변형으로 파는 줄 — 실측 원가가 묶음 값일 수 있어 인상 폭과 무관하게 값 맞추기 보류
        return f"가게가 Pack 묶음 변형으로 팜({h}) — 낱개 값 확인 전"
    return ""


def summary(rows: List[Dict]) -> Dict:
    overseas = [x for x in rows if not domestic_krw(x)]
    measured = [x for x in overseas if x.get("cost") is not None and x.get("cost_live")]
    return {"n": len(rows), "measured": sum(1 for x in rows if x.get("cost") is not None and x.get("cost_live")),
            "domestic_krw": len(rows) - len(overseas),
            "unmeasured": sum(1 for x in rows if x.get("cost") is None or not x.get("cost_live")),
            "no_cost": sum(1 for x in rows if x.get("cost") is None),
            "below": sum(1 for x in overseas if x.get("below")), "neg": sum(1 for x in overseas if x.get("neg")),
            "below_live": sum(1 for x in measured if x.get("below")), "neg_live": sum(1 for x in measured if x.get("neg")),
            # 값 맞추기 보류(실측 가격 이상 · 변형 최고 원가) — 하한 미만·역마진 중 원가를 믿을 수 있는 줄만 따로
            "below_sure": sum(1 for x in measured if x.get("below") and not x.get("odd")),
            "neg_sure": sum(1 for x in measured if x.get("neg") and not x.get("odd")),
            "odd": sum(1 for x in measured if x.get("below") and x.get("odd")),
            "soldout": sum(1 for x in rows if x.get("src_state") == "soldout"),
            "gone": sum(1 for x in rows if x.get("src_state") == "gone"),
            "dup": sum(1 for x in rows if x.get("dup_of")), "rereg_old": sum(1 for x in rows if x.get("rereg")),
            # 감독 12-15 14:25 편지 1: 해외배송을 줄별로 잰 줄 · 못 잰 줄(원가는 있는데 운임 미확인 — 올리지도 내리지도 않음)
            "ship_known": sum(1 for x in overseas if x.get("ship_krw") is not None),
            "ship_unknown": sum(1 for x in overseas if x.get("ship_unknown"))}


def plan(store: str) -> Dict:
    p = dict(_st().state_get(PLAN_KEY.format(store)) or {})
    # 예전 판정의 해외식 손해·맞춘가를 화면과 진단에 다시 내보내지 않는다. 저장본은 그대로 둔다.
    if "domestic_krw" not in p and any(domestic_krw(x) for x in p.get("rows") or []):
        p["rows"] = [apply_ship_rule(dict(x), x) if domestic_krw(x) else x for x in p["rows"]]
        p.update(summary(p["rows"]))
    return p


def done_rows(store: str) -> List[Dict]:
    return [d for d in (_st().state_get(DONE_KEY.format(store)) or {}).get("rows") or [] if isinstance(d, dict)]


_KEEP = ("origin_no", "channel_no", "name", "sale_price", "fit_price", "fit_up", "fit_pct", "margin", "floor", "cost", "currency",
         "cost_src", "stock", "src_state", "dup_of", "neg", "odd", "check", "url_by_name", "list_price", "disc", "conflict",
         "disc_kind", "disc_value", "send_price", "disc_big", "reg_price", "ship_krw", "ship_src")
BIG_PCT = 30.0


def _big(x: Dict) -> bool:
    return x.get("fit_pct") is not None and float(x.get("fit_pct") or 0) > BIG_PCT


def _price_base(rows: List[Dict]) -> List[Dict]:
    """값 맞추기 바탕 — 마진 하한 미만 · 현재가 확인 · 맞춘가 있음 · 소싱처 품절·내려감 아님(그 줄은 품절 처리·자리 비우기) ·
    중복·다시 등록 옛 줄 아님."""
    return [x for x in rows if not domestic_krw(x) and x.get("below") and x.get("cost_live") and x.get("fit_price") and x.get("src_state") not in ("soldout", "gone")
            and not x.get("dup_of") and not x.get("rereg")]


def _probe_first(c: List[Dict]) -> List[Dict]:
    """12-03 감독 1: 1건 먼저 = 인상 폭이 가장 작은 줄 · 그 뒤 역마진 → 마진 미달(마진 낮은 순)."""
    if not c:
        return c
    first = min(c, key=lambda x: (float(x.get("fit_pct") or 0), str(x.get("channel_no"))))
    rest = sorted([x for x in c if x is not first], key=lambda x: (not x.get("neg"), float(x.get("margin") or 0), str(x.get("channel_no"))))
    return [first] + rest


def held(rows: List[Dict]) -> List[Dict]:
    """값 맞추기 보류 — 외화 보류를 먼저 두고, 국내 원가는 인상 폭·실측 여부와 무관하게 뒤에 사유만 표시한다."""
    out = []
    for x in _price_base(rows):
        why = x.get("odd") or (x.get("check") if _big(x) else "")
        if why:
            out.append({**{k: x.get(k) for k in ("channel_no", "name", "sale_price", "fit_price", "fit_pct", "margin", "neg", "cost", "currency")},
                        "why": why})
    out.extend(domestic_held_row(x) for x in rows if domestic_krw(x))
    return out


def restock_targets(store: str, *, p: Optional[Dict] = None) -> List[Dict]:
    """재고 되살리기 — 우리가 품절 처리(재고 0)한 줄 중 지금 판정에서 소싱처 재고가 돌아온 줄(src_state가 품절·내려감 아님 ·
    현재가 확인). 되살릴 값 = 품절 처리 때 적어 둔 원래 재고."""
    p = p if p is not None else plan(store)
    now = {str(x.get("channel_no")): x for x in p.get("rows") or [] if isinstance(x, dict)}
    out = []
    for d in done_rows(store):
        if d.get("mode") != "soldout" or d.get("reverted"):
            continue
        x = now.get(str(d.get("channel_no")))
        if x and x.get("cost_live") and x.get("src_state") not in ("soldout", "gone"):
            out.append({**{k: d.get(k) for k in ("origin_no", "channel_no", "name", "before_stock")}, "stock": x.get("stock")})
    return out


def targets(store: str, mode: str, *, p: Optional[Dict] = None) -> List[Dict]:
    """보낼 줄 — 이미 보내고 안 되돌린 줄은 뺀다."""
    p = p if p is not None else plan(store)
    if mode == "restock":
        return restock_targets(store, p=p)
    sent = {(d.get("mode"), d.get("channel_no")) for d in done_rows(store) if not d.get("reverted")}
    rows = [x for x in p.get("rows") or [] if isinstance(x, dict) and (mode, x.get("channel_no")) not in sent]
    if mode == "confirm":
        # 감독 12-05 밤 3: 이름과 대표 사진이 서로 다른 상품 — 손님이 다른 상품을 받을 수 있다. 가려질 때까지 재고 0 후보(값·상태는 그대로)
        c = [dict(x, check=x.get("conflict")) for x in rows if x.get("conflict") and not x.get("rereg") and int(x.get("stock") or 0) > 0]
    elif mode == "price":
        # 현재가 확인 · 원가를 믿을 수 있는 줄(옛 원가·변형 최고 원가·원화 국내 가게로 값을 바꾸지 않음) · 인상 30% 이하
        c = _probe_first([x for x in _price_base(rows) if not x.get("odd") and not _big(x)])
    elif mode == "price_big":
        # 인상 30%↑ — 검증 통과 줄만(맨 뒤 별도 묶음)
        c = _probe_first([x for x in _price_base(rows) if not x.get("odd") and _big(x) and not x.get("check")])
    elif mode == "soldout":
        c = [x for x in rows if x.get("src_state") == "soldout" and not x.get("rereg") and int(x.get("stock") or 0) > 0]
    elif mode == "suspect":
        # 역마진인데 값 검증을 못 통과(원가 의심) — 손해 위험이 남아 재고 0으로 둘 수 있게. 원화 국내 가게 줄은 손해가 아니라 빼고.
        sus = []
        for x in _price_base(rows):
            if not x.get("neg") or int(x.get("stock") or 0) <= 0:
                continue
            why = [w for w in str(x.get("odd") or "").split(" · ") if w and "원화" not in w]
            if _big(x):
                why += [w for w in str(x.get("check") or "").split(" · ") if w and "원화" not in w]
            if why:
                sus.append(dict(x, check=" · ".join(dict.fromkeys(why))))
        c = sorted(sus, key=lambda x: float(x.get("margin") or 0))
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


def _set_stock(up, origin_no: str, want: Optional[int], before: Optional[Dict] = None, expect: Optional[Dict] = None) -> Dict:
    """재고 — want=0이면 0으로(옵션 조합마다 0) · before가 있으면 그 값으로 되돌림. `{ok, before, raw}`.
    `expect`(12-04 감독 3): 목록 만든 때 판매가·상태 — 지금 다르면 안 보냄(건너뜀)."""
    from src.services import live_guard as LG
    snap: Dict = {}

    def mutate(op):
        why = LG.changed(op, expect)
        if why:
            snap["changed"] = why
            return None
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
    if snap.get("changed"):
        return LG.skip_row(snap.pop("changed"), snap)
    if r.get("unchanged"):
        return {"ok": True, "before": snap, "raw": "이미 그 재고"}
    from src.uploaders import naver_tags as NT
    return NT.carry({"ok": bool(r.get("success")), "before": snap,
                     "raw": "" if r.get("success") else str(r.get("error") or r.get("raw") or "")[:400]}, r)


def _status(up, origin_no: str, st: str) -> Dict:
    res = up._api_request("PUT", f"/v1/products/origin-products/{origin_no}/change-status", data={"statusType": st})
    if not isinstance(res, dict) or "error" in res:
        return {"ok": False, "raw": str((res or {}).get("error") if isinstance(res, dict) else res)[:400]}
    return {"ok": True, "raw": ""}


def _go_one(up, mode: str, t: Dict) -> Dict:
    if mode in ("price", "price_big", "suspect") and domestic_krw(t):
        return {"ok": True, "skipped": True, "raw": DOMESTIC_HOLD}
    from src.services import ss_price_relist as PR
    from src.services import live_guard as LG
    exp = {"salePrice": _expect_price(t), "statusType": "SALE"}        # 12-04 감독 3: 목록 만든 때 값 · 판매중 — 다르면 다른 손(12-05: 판매가끼리)
    if mode in ("price", "price_big"):                             # 올리기만 — 지금 값이 맞춘가 이상이면 안 보냄(12-03 내림 사고)
        pr = PR._set_price(up, t["origin_no"], int(t["fit_price"]), up_only=True, expect=exp, buyer_plan=PR._buyer_plan(t))
        return {"ok": pr.get("ok"), "raw": pr.get("raw", ""), "before_price": pr.get("before"), "skipped": bool(pr.get("skipped")),
                **{k: pr[k] for k in ("sent_price", "discount", "tags_dropped") if pr.get(k)}}
    if mode in STOCK_MODES:
        sr = _set_stock(up, t["origin_no"], 0, expect=exp)
        from src.uploaders import naver_tags as NT
        return NT.carry({"ok": sr.get("ok"), "raw": sr.get("raw", ""), "before_stock": sr.get("before"), "skipped": bool(sr.get("skipped"))}, sr)
    if mode == "free":
        g = LG.check(up, t["origin_no"], {"statusType": "SALE"})
        if g.get("changed"):
            return LG.skip_row(g["changed"])
        return _status(up, t["origin_no"], "SUSPENSION")
    return {"ok": False, "raw": "모르는 작업"}


def store_of(up) -> str:
    return str(getattr(up, "account", "") or "")


def _revert_one(up, mode: str, t: Dict) -> Dict:
    from src.services import ss_price_relist as PR
    if mode in ("price", "price_big"):
        pr = PR._set_price(up, t["origin_no"], int(t["before_price"]))
        if not pr.get("ok"):
            return {"ok": False, "raw": pr.get("raw", "")}
        from src.services import first_verify as FV                # 12-04 감독 3: 되돌리기도 보낸 뒤 다시 읽어 값 대조
        v = FV.check(store_of(up), "price", {"origin_no": t["origin_no"], "fit_price": int(t["before_price"])}, up)
        if v is not None and not v.get("ok"):
            return {"ok": False, "raw": "되돌림 대조 실패 — " + str(v.get("line") or "")}
        return {"ok": True, "raw": pr.get("raw", ""), "verify": (v or {}).get("line", ""),
                **({"tags_dropped": pr["tags_dropped"]} if pr.get("tags_dropped") else {})}
    if mode in STOCK_MODES:
        sr = _set_stock(up, t["origin_no"], None, before=t.get("before_stock") or {})
        from src.uploaders import naver_tags as NT
        return NT.carry({"ok": sr.get("ok"), "raw": sr.get("raw", "")}, sr)
    if mode == "free":
        return _status(up, t["origin_no"], "SALE")
    return {"ok": False, "raw": "모르는 작업"}


_RUNNER: Dict = {}


def start(store: str, mode: str, confirm: int, by: str, *, by_uid: str = "", revert: bool = False, runner=None,
          only: Optional[List[Dict]] = None, auto: bool = False) -> Dict:
    from src.services import durable_job as DJ
    if mode not in MODES:
        return {"ok": False, "error": "그런 작업이 없어요."}
    key = RUN_KEY.format(store)
    if DJ.status(key).get("state") == "running":
        return {"ok": False, "error": "이미 도는 중이에요."}
    lk = authority(store)
    if lk.get("locked"):
        return {"ok": False, "locked": True, "error": lk.get("line") or "권한이 잠겨 있어요"}
    restock = mode == "restock"
    if restock:                                                    # 재고 되살리기 = 품절 처리 줄을 원래 재고로(그 줄만 되돌리기)
        tg, mode, revert = restock_targets(store), "soldout", True
    elif revert:
        tg = [d for d in done_rows(store) if d.get("mode") == mode and not d.get("reverted")]
        if only is not None:                                       # 한 줄만 되돌리기(12-03 내림 사고 1건) — 나머지는 그대로
            pick = {str(x.get("channel_no") or "") for x in only}
            tg = [d for d in tg if str(d.get("channel_no") or "") in pick]
    else:
        tg = targets(store, mode) if only is None else list(only)
        if only is not None and mode in ("price", "price_big", "suspect"):
            tg = [t for t in tg if not domestic_krw(t)]
    if not tg:
        return {"ok": False, "error": "보낼 줄이 없어요." if not revert else "되돌릴 줄이 없어요."}
    if confirm is not None and int(confirm) != len(tg):
        return {"ok": False, "error": f"건수가 바뀌었어요(지금 {len(tg)}건) — 화면을 새로 고친 뒤 다시 눌러 주세요."}
    if runner is not None:
        _RUNNER[store] = runner
    DJ.begin(key, KIND, {"store": store, "mode": mode, "revert": bool(revert), "restock": restock, "auto": bool(auto), "total": len(tg), "by": str(by or "")[:200],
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
                                           "mode": mode, "ok": bool(r.get("ok")), "raw": r.get("raw", ""), "skipped": bool(r.get("skipped")),
                                           "before_price": r.get("before_price") or t.get("before_price") or t.get("sale_price"),
                                           "before_stock": r.get("before_stock") or t.get("before_stock"),
                                           "code": "" if r.get("ok") else SR.reason_code(r.get("raw")),
                                           **{k: r[k] for k in ("sent_price", "discount", "tags_dropped") if r.get(k)}})
        dn = cur["done"]
        halt = ""
        if len(dn) == SR.FIRST_PROBE and not dn[-1]["ok"] and len(tg) > SR.FIRST_PROBE:
            halt = "first_fail"
        elif len(dn) >= SR.SAME_REASON_STOP and all(not d["ok"] for d in dn[-SR.SAME_REASON_STOP:]) \
                and len({d.get("code") for d in dn[-SR.SAME_REASON_STOP:]}) == 1 and len(dn) < len(tg):
            halt = "same_reason"
        if not halt:                                                 # 12-03 오후 감독 4: 첫 1건 다시 읽어 대조
            from src.services import first_verify as _FV
            halt = _FV.first_halt(store, {"price": "price", "price_big": "price", "soldout": "stock0", "suspect": "stock0", "confirm": "stock0", "free": "suspend"}.get(mode, ""), t, dn, up=up, revert=bool(cur.get("revert")))
        lab = MODE_KO["restock"] if cur.get("restock") else ("되돌리기 — " if cur.get("revert") else "") + MODE_KO.get(mode, mode)
        cur["progress"] = {"n": len(dn), "total": len(tg), "label": f"{lab} {len(dn):,}/{len(tg):,}"}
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
    store, mode = str(rec.get("store") or ""), str(rec.get("mode") or "")
    rec["finished_at"] = _now()
    rec["tally"] = SR.tally(rec)
    acc = done_rows(store)
    ok = [d for d in rec.get("done") or [] if d.get("ok") and not d.get("skipped")]   # 건너뛴 줄은 되돌릴 것도 없다
    if rec.get("revert"):
        back = {d["channel_no"] for d in ok}
        for d in acc:
            if d.get("mode") == mode and d.get("channel_no") in back:
                d["reverted"] = True
    else:
        acc += [{**d, "at": rec["finished_at"]} for d in ok]
        if mode in WATCH_MODES:
            try:                                                   # 값·재고 바꾼 판매중 줄도 2시간 지켜보기(판매중지·금지로 돌아가면 반려 목록)
                from src.services import ss_relist_watch as W
                W.add(store, ok)
            except Exception as exc:                               # noqa: BLE001
                logger.warning("[판매중 고치기] 지켜보기 못 넣음: %s", exc)
    _st().state_set(DONE_KEY.format(store), {"rows": acc})
    _st().state_set(RUN_KEY.format(store), rec)
    # 12-04 감독 1: 작업마다 지난 실행을 따로 — 한 칸(RUN_KEY)을 모든 작업이 덮어써 12-03 자리 비우기 실패 원문이 사라졌다
    kind = ("revert_" if rec.get("revert") else "") + ("auto_" if rec.get("auto") else "") + mode
    _st().state_set(LAST_KEY.format(store, kind), {**{k: rec.get(k) for k in ("state", "mode", "revert", "auto", "total", "by", "started_at",
                                                                             "finished_at", "halt", "halt_why", "halt_raw", "tally")},
                                                   "done": [{k: (str(d.get(k))[:300] if k == "raw" else d.get(k)) for k in
                                                             ("origin_no", "channel_no", "name", "ok", "skipped", "raw", "code", "sale_price",
                                                              "fit_price", "before_price", "sent_price", "discount") if k in d} for d in (rec.get("done") or [])[:300]]})
    if rec.get("auto"):
        dn = rec.get("done") or []
        a = dict(_st().state_get(AUTO_KEY.format(store)) or {})
        a["last"] = {"at": rec["finished_at"], "ok": sum(1 for d in dn if d.get("ok") and not d.get("skipped")),
                     "skip": sum(1 for d in dn if d.get("skipped")), "fail": sum(1 for d in dn if not d.get("ok")),
                     "total": rec.get("total"), "halt": rec.get("halt") or "", "halt_why": rec.get("halt_why") or "",
                     "halt_raw": str(rec.get("halt_raw") or "")[:300]}
        _st().state_set(AUTO_KEY.format(store), a)
    return rec


# ── 오너 12-03 15:41 「값 올리게 해라」 — 판매중 값 맞추기를 매일 실측 뒤 자동으로 ─────────────────────────
AUTO_KEY = "ss_sale_margin:auto:{}"
#: 첫 회는 스토어마다 50건 — 결과 원문을 보고한 뒤 상한을 푼다(op `sale_auto_cap` · 0 = 상한 없음)
AUTO_FIRST_CAP = 50


def auto_targets(store: str, *, p: Optional[Dict] = None) -> List[Dict]:
    """자동으로 올릴 줄 = 판매중 값 맞추기(역마진·마진 미달 · 인상 30% 이하 · 현재가 실측 · 변형 확정 · 통화 확인 — `targets(price)`)에서
    **실측 주소를 이름으로만 찾은 줄** · 30%↑ 검증 사유가 하나라도 있는 줄 · 오늘(KST) 이미 올린 줄을 뺀다. 순서는 그대로(1건 먼저 = 인상 최소)."""
    today = _kst_day()
    up_today = {d.get("channel_no") for d in done_rows(store) if d.get("mode") in ("price", "price_big") and not d.get("reverted")
                and _kst_of(str(d.get("at") or "")) == today}
    return [x for x in targets(store, "price", p=p) if not x.get("url_by_name") and not x.get("check") and x.get("channel_no") not in up_today]


def _kst_of(iso: str) -> str:
    from datetime import timedelta
    try:
        return (datetime.fromisoformat(iso.replace("Z", "+00:00")) + timedelta(hours=9)).strftime("%Y-%m-%d")
    except Exception:                                              # noqa: BLE001
        return ""


def auto_state(store: str) -> Dict:
    return dict(_st().state_get(AUTO_KEY.format(store)) or {})


def set_auto_cap(store: str, cap: int) -> Dict:
    a = auto_state(store)
    a["cap"] = max(0, int(cap))
    _st().state_set(AUTO_KEY.format(store), a)
    return {"ok": True, "store": store, "cap": a["cap"]}


def auto_run(store: str) -> Dict:
    """매일 실측 판정 뒤(또는 op `sale_auto_run`) — 도는 중이면 안 함 · 이 작업 권한 잠금이면 「권한 뒤」 · 같은 날 두 번 안 띄움.
    실행은 손으로 누를 때와 같은 길(1건 먼저 → 다시 읽어 대조 → 이어서 · 같은 사유 5건 멈춤 · 되돌리기 값 보관 · 2시간 지켜보기)."""
    from src.seller_console import smartstore_routing as R
    if store not in R.STORES:
        return {"ok": False, "why": "그런 스토어가 없어요"}
    a = auto_state(store)
    day = _kst_day()
    if a.get("day") == day:
        return {"ok": False, "why": "오늘 이미 띄움"}
    if run_state(store).get("state") == "running":
        return {"ok": False, "why": "판매중 고치기가 도는 중"}
    if authority(store).get("locked"):
        return {"ok": False, "why": "권한 뒤(값 수정이 권한에 걸림)"}
    cap = int(a.get("cap", AUTO_FIRST_CAP))
    tg = auto_targets(store)
    if cap:
        tg = tg[:cap]
    if not tg:
        a.update(day=day, last_none=_now())
        _st().state_set(AUTO_KEY.format(store), a)
        return {"ok": False, "why": "올릴 줄 없음"}
    out = start(store, "price", len(tg), "자동(매일 실측 · 오너 12-03 승인)", by_uid=_owner_uid(), only=tg, auto=True)
    if out.get("ok"):
        a.update(day=day, started=_now(), n=len(tg), cap=cap)
        _st().state_set(AUTO_KEY.format(store), a)
    return {**out, "n": len(tg), "cap": cap}


def big_run(store: str, *, cap: int = 20, by: str = "오너 「올려」(12-19)") -> Dict:
    """손해로 팔리는 줄 중 **인상 30%↑ 검증을 통과한** 줄만 맞춘가로 올린다(`targets(price_big)` ∩ 마진 0 미만).
    손 탭과 같은 길(1건 먼저 → 다시 읽어 대조 → 이어서 · 같은 사유 5건 멈춤 · 되돌리기 값 보관 · 2시간 지켜보기).
    도는 중이거나 권한 잠금이면 안 하고, 오늘(KST) 이미 올린 줄은 뺀다. 검증 못 통과한 줄·원화 국내 가게 줄은 건드리지 않는다."""
    from src.seller_console import smartstore_routing as R
    if store not in R.STORES:
        return {"ok": False, "why": "그런 스토어가 없어요"}
    if run_state(store).get("state") == "running":
        return {"ok": False, "why": "판매중 고치기가 도는 중"}
    if authority(store).get("locked"):
        return {"ok": False, "why": "권한 뒤(값 수정이 권한에 걸림)"}
    today = _kst_day()
    up_today = {d.get("channel_no") for d in done_rows(store) if d.get("mode") in ("price", "price_big") and not d.get("reverted")
                and _kst_of(str(d.get("at") or "")) == today}
    tg = [x for x in targets(store, "price_big") if x.get("neg") and float(x.get("margin") or 0) < 0
          and not x.get("check") and not x.get("odd") and not x.get("url_by_name")
          and x.get("channel_no") not in up_today]
    if cap and int(cap) > 0:
        tg = tg[:int(cap)]
    if not tg:
        return {"ok": False, "why": "올릴 줄 없음"}
    out = start(store, "price_big", len(tg), by, by_uid=_owner_uid(), only=tg)
    return {**out, "n": len(tg)}


AUTO_FRESH_SEC = 30 * 3600


def _fresh(last: Dict, now: Optional[datetime] = None) -> bool:
    try:
        at = datetime.fromisoformat(str(last.get("at") or ""))
        if at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        return ((now or datetime.now(timezone.utc)) - at).total_seconds() <= AUTO_FRESH_SEC
    except Exception:                                              # noqa: BLE001
        return False


def auto_total_line(store: str, *, with_cp: bool = True, now: Optional[datetime] = None) -> str:
    """12-04 오후 감독 4 — 하루 한 통 첫 줄: 「자동으로 올린 n건(쿠팡 고가네 a · 우주대행 b · 스스 c)」.
    지난 30시간 안에 돈 회차만 센다(그 전 회차는 0 — 어제 숫자를 오늘 것처럼 싣지 않음). 실패·멈춤은 뒤에 붙인다."""
    parts, total, tails = [], 0, []
    if with_cp:
        try:
            from src.services import cp_sale_fix as _CP
            for acc in _CP.ACCOUNTS:
                last = _CP.auto_state(acc).get("last") or {}
                n = int(last.get("ok") or 0) if _fresh(last, now) else 0
                total += n
                parts.append(f"쿠팡 {_CP.ACC_KO[acc]} {n}" if not parts else f"{_CP.ACC_KO[acc]} {n}")
                if _fresh(last, now) and last.get("fail"):
                    tails.append(f"{_CP.ACC_KO[acc]} 실패 {last['fail']}")
                if _fresh(last, now) and last.get("halt"):
                    tails.append(f"{_CP.ACC_KO[acc]} 멈춤: {last.get('halt_why') or last.get('halt')}")
                if _fresh(last, now) and last.get("watch_bad"):
                    tails.append(f"{_CP.ACC_KO[acc]} 2시간 뒤 승인완료 아님 {len(last['watch_bad'])}")
        except Exception:                                          # noqa: BLE001
            pass
    last = auto_state(store).get("last") or {}
    n = int(last.get("ok") or 0) if _fresh(last, now) else 0
    total += n
    parts.append(f"스스 {n}")
    if _fresh(last, now) and last.get("fail"):
        tails.append(f"스스 실패 {last['fail']}")
    if _fresh(last, now) and last.get("halt"):
        tails.append(f"스스 멈춤: {last.get('halt_why') or last.get('halt')}")
    if not total and not tails:
        return ""
    return f"자동으로 올린 {total}건({' · '.join(parts)})" + (" · " + " · ".join(tails) if tails else "")


def auto_line(store: str) -> str:
    """하루 요약에 붙일 한 줄 — 지난 자동 실행 결과(멈췄으면 사유)."""
    last = auto_state(store).get("last") or {}
    if not last:
        return ""
    s_ = f"자동으로 올린 {last.get('ok', 0)}건(실패 {last.get('fail', 0)}"
    s_ += (f" · 이미 더 높아 안 내림 {last['skip']}" if last.get("skip") else "") + ")"
    if last.get("halt"):
        s_ += f" · 멈춤: {last.get('halt_why') or last.get('halt')}"
    return s_


def _owner_uid() -> str:
    try:
        from src.auth.identity import OWNER_USER_ID
        return str(OWNER_USER_ID or "")
    except Exception:                                              # noqa: BLE001
        return ""


def _push(title: str, body: str, path: str) -> bool:
    uid = _owner_uid()
    if not uid:
        return False
    try:
        from src.notifications.apns import notify
        notify(uid, title, body, path)
        return True
    except Exception as exc:                                       # noqa: BLE001 — 알림 실패가 판정을 바꾸지 않는다
        logger.warning("[판매중 마진] 하루 요약 푸시 실패: %s", exc)
        return False


def _kst_day() -> str:
    from datetime import timedelta
    return (datetime.now(timezone.utc) + timedelta(hours=9)).strftime("%Y-%m-%d")


def daily_counts(store: str, p: Optional[Dict] = None) -> Dict:
    """하루 요약 숫자 — 판매중인데 역마진(원가를 믿을 수 있는 줄) · 품절(재고 0 할 줄) · 내려감 · 재입고(되살릴 줄)."""
    p = p if p is not None else plan(store)
    rows = [x for x in p.get("rows") or [] if isinstance(x, dict)]
    return {"neg": sum(1 for x in rows if not domestic_krw(x) and x.get("neg") and x.get("cost_live") and not x.get("odd")),
            "soldout": len(targets(store, "soldout", p=p)),
            "gone": sum(1 for x in rows if x.get("src_state") == "gone" and not x.get("rereg")),
            "restock": len(restock_targets(store, p=p))}


def daily_summary(store: str, *, force: bool = False) -> Dict:
    """12-03 감독 3: 하루 한 통 — 전부 0이면 안 보냄 · 같은 날(KST) 두 번 안 보냄(`force` = 시험)."""
    from src.seller_console import smartstore_routing as R
    c = daily_counts(store)
    day = _kst_day()
    last = dict(_st().state_get(DAILY_KEY.format(store)) or {})
    if not any(c.values()):
        return {"sent": False, "why": "전부 0", **c}
    if last.get("day") == day and not force:
        return {"sent": False, "why": "오늘 이미 보냄", **c}
    title = (f"{R.store_label(store)} 판매중 — 역마진 {c['neg']} · 품절 {c['soldout']} · 내려감 {c['gone']} · 재입고 {c['restock']}")
    body = "매일 실측으로 다시 판정했어요 — 「오늘 누를 것」에서 순서대로 눌러 주세요."
    al = auto_total_line(store, with_cp=(store == "gocosmos"))     # 쿠팡 자동 값 올리기는 한 통(고코스모스)에만
    if al:
        body = al + "\n" + body
    note = str(last.get("note") or "").strip()
    if note:                                                       # 12-03 오후 감독 5: 정정 한 통 대신 다음 요약 맨 위 한 줄(보낸 뒤 지움)
        body = note + "\n" + body
    ok = _push(title, body, f"/seller/admin/smartstore-relist?store={store}#rl-today")
    rec = {**last, "day": day, "at": _now(), "counts": c, "sent": ok, "title": title[:200], "body": body[:1000]}   # 12-04 오후 4: 보낸 원문
    if ok and note:
        rec.pop("note", None)
        rec["note_sent"] = {"at": _now(), "note": note}
    _st().state_set(DAILY_KEY.format(store), rec)
    return {"sent": ok, "note": note if ok else "", **c}


def set_daily_note(store: str, note: str) -> Dict:
    """다음 하루 요약 맨 위에 붙일 한 줄(정정 한 통을 따로 보내지 않는다 · 한 번 붙으면 지워짐). 마켓 전송 0."""
    from src.seller_console import smartstore_routing as R
    if store not in R.STORES:
        return {"ok": False, "why": "그런 스토어가 없어요"}
    n = str(note or "").strip()[:200]
    if not n:
        return {"ok": False, "why": "빈 글"}
    last = dict(_st().state_get(DAILY_KEY.format(store)) or {})
    last["note"] = n
    _st().state_set(DAILY_KEY.format(store), last)
    return {"ok": True, "store": store, "note": n}


def live_stale_check(store: str, *, now: Optional[datetime] = None) -> Dict:
    """12-03 감독 3 끊김 감시: 장부 「소싱처 실측」을 받은 때가 `STALE_HOURS` 넘게 지났으면 하루 한 통."""
    from src.services import relist_ledger as RL
    from src.seller_console import smartstore_routing as R
    src = ((RL._get(store).get("sources") or {}).get("소싱처 실측") or {})
    at = str(src.get("at") or "")
    if not at:
        return {"stale": False, "why": "실측을 아직 한 번도 안 받음"}
    try:
        age_h = ((now or datetime.now(timezone.utc)) - datetime.fromisoformat(at)).total_seconds() / 3600
    except ValueError:
        return {"stale": False, "why": "받은 때 꼴이 아님"}
    if age_h < STALE_HOURS:
        return {"stale": False, "age_h": round(age_h, 1)}
    last = dict(_st().state_get(DAILY_KEY.format(store)) or {})
    day = _kst_day()
    if last.get("stale_day") == day:
        return {"stale": True, "sent": False, "age_h": round(age_h, 1)}
    ok = _push(f"{R.store_label(store)} 매일 실측이 {int(age_h // 24)}일째 안 들어왔어요",
               f"마지막으로 받은 때 {at[:16].replace('T', ' ')} UTC — 오라클 일과(daily_live)를 확인해 주세요.",
               f"/seller/admin/smartstore-relist?store={store}")
    _st().state_set(DAILY_KEY.format(store), {**last, "stale_day": day, "stale_at": at})
    return {"stale": True, "sent": ok, "age_h": round(age_h, 1)}


def last_runs(store: str) -> Dict:
    """작업마다 지난 실행(되돌리기·자동 따로) — 진단·보고용."""
    out = {}
    for m in MODES:
        for pre in ("", "auto_", "revert_"):
            v = _st().state_get(LAST_KEY.format(store, pre + m))
            if v:
                out[pre + m] = v
    return out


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
    out["daily"] = dict(_st().state_get(DAILY_KEY.format(store)) or {})
    out["auth"] = authority(store)
    hd = held(p.get("rows") or [])
    out["held"] = {"n": len(hd), "big": sum(1 for x in hd if float(x.get("fit_pct") or 0) > BIG_PCT), "rows": hd[:20]}
    return out


def _register():
    from src.services import durable_job as DJ
    DJ.register(KIND, lambda key, rec, deadline: _step(key, rec, deadline))


_register()
