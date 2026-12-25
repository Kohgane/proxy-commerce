"""오너 12-02 감독 3 — 대분류가 틀린 줄은 **지우지 않고 다시 등록**(새 상품 등록 + 옛 줄은 판매중지로 두고 「대체됨 → 새 번호」).

  · 대상은 손검수로 확실한 묶음만(쿠팡 예측 다리만으로 어긋난 줄은 안 함 — 표본 오탐 절반):
      pet_nail  = 화장품/미용>네일아트에 앉은 반려용품(반려 단서 줄 · 셰고가)
      boardgame = 옛 업로더 기본 리프 「보드게임」에 앉은 줄(고코스모스)
      trayvax   = 생활/건강>쟁반에 앉은 TRAYVAX(같은 대분류로 고칠 수 있는 리드줄 2건 제외)
  · 줄마다 판매 수(우리 주문 기록 — 스마트스토어·쿠팡) · 리뷰 수 · 찜 수. **커머스 API엔 리뷰·찜 수를 읽는 길이 없다**
    (리뷰는 노출 설정 칸뿐) → 블루호스트가 공개 상품 화면에서 읽어 `rereg_load`로 넣은 값만 쓴다. 못 읽은 줄은 「못 읽음」(0으로 치지 않음).
  · 다시 등록 후보 = 리프가 정해진 줄 전부(12-02 오후 감독 정정: 리뷰·찜 0 확인 조건 뺌 — 옛 줄을 안 지우니 잃는 게 없다).
    판매·리뷰·찜은 표로만. 판매중이던 옛 줄은 **새 줄 등록 성공을 다시 읽어 확인한 뒤에만** 판매중지(순서가 뒤바뀌면 상품이 잠깐 사라진다).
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

from src.services.sale_margin_guard import domestic_krw

logger = logging.getLogger(__name__)

PLAN_KEY = "ss_rereg:plan:{}"
RUN_KEY = "ss_rereg:run:{}"
MAP_KEY = "ss_rereg:replaced:{}"
LEAF_KEY = "ss_rereg:leaf:{}"
SIG_KEY = "ss_rereg:signals:{}"
KIND = "ss_rereg"
TRAYVAX = re.compile(r"trayvax|트레이백스", re.I)
GROUP_KO = {"pet_nail": "네일아트에 앉은 반려용품", "boardgame": "보드게임 기본 리프", "trayvax": "쟁반에 앉은 TRAYVAX"}
#: 감독 12-10 저녁 2: 상품이 아닌 줄(적립금·상품권)은 목록에 싣지 않는다 — 다시 등록할 것이 아니다(「edelkrone Store Credit」).
NOT_PRODUCT = re.compile(r"store\s*credit|gift\s*card|e-?gift|적립금|상품권|기프트\s*카드", re.I)
#: 쿠팡 카테고리 예측 한 줄을 네이버 리프로 옮긴 것(`ss_category_fix` 제안 사유) — 이것만으로는 다시 등록하지 않는다.
#:   12-10 표: 카메라 슬라이더 → 「셀카봉」 · 차량용 충전기 → 「이어폰 거치대」 · 에스프레소 세트 → 「바디소품」 · 금속 퍼즐 → 「골프 헤드커버」.
BRIDGE_MARK = "쿠팡 예측"
NAME_DECIDED = "상품명·브랜드로 정함"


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
    bad: List[Dict] = []
    for r in rows or []:
        c = str((r or {}).get("channel_no") or "")
        if not c:
            continue
        if kind == "leaf":
            if r.get("none"):
                # 감독 12-10 저녁 2: 「이 줄은 리프를 못 정한다」도 기록한다 — 쿠팡 예측이나 옛 판정이 다시 살아나지 않게
                cur[c] = {"leaf_id": "", "leaf_path": "", "none": True, "why": str(r.get("why") or "")[:300]}
                n += 1
                continue
            lid, lpath = str(r.get("leaf_id") or ""), str(r.get("leaf_path") or "")
            if not lid.isdigit() and r.get("leaf_q"):
                # 블루호스트는 리프 번호를 모른다 — 낱말로 운영 트리에서 찾되 **반려동물 아래 딱 하나**일 때만(여럿·없음이면 비움)
                lid, lpath = resolve_pet_leaf(str(r["leaf_q"]))
            if not lid.isdigit():
                continue
            st = _leaf_state(lid)
            if st in ("not_leaf", "unknown_id"):                   # 손으로 정한 번호가 운영 트리의 리프가 아니면 받지 않는다(지어낸 번호 방지)
                bad.append({"channel_no": c, "leaf_id": lid, "why": st})
                continue
            if st == "leaf":
                lpath = _leaf_name(lid) or lpath                   # 이름은 운영 트리 것으로(손으로 적은 이름을 믿지 않는다)
            cur[c] = {"leaf_id": lid, "leaf_path": lpath[:200], "why": str(r.get("why") or "")[:300],
                      **({"by": str(r["by"])[:40]} if r.get("by") else {})}
        else:
            cur[c] = {k: (int(r[k]) if str(r.get(k, "")).isdigit() else None) for k in ("reviews", "wish")}
        n += 1
    _st().state_set(key.format(store), {"rows": cur, "at": _now()})
    return {"ok": True, "store": store, "kind": kind, "n": n, **({"bad": bad} if bad else {})}


def _leaf_state(lid: str) -> str:
    try:
        from src.uploaders import naver_categories as NC
        return NC.leaf_state(lid)
    except Exception:                                              # noqa: BLE001
        return "unknown"


def _leaf_name(lid: str) -> str:
    try:
        from src.uploaders import naver_categories as NC
        return NC.name_of(lid)
    except Exception:                                              # noqa: BLE001
        return ""


def resolve_pet_leaf(q: str) -> tuple:
    """`q`(공백 낱말) → 반려동물 아래 리프 하나 `(id, 전체 이름)` · 여럿·없음이면 `("", "")`(지어내지 않음)."""
    try:
        from src.uploaders import naver_categories as NC
        hits = [h for h in NC.search(q, limit=50) if "반려동물" in str(h.get("name") or "")]
    except Exception:                                              # noqa: BLE001
        return "", ""
    return (str(hits[0]["id"]), str(hits[0]["name"])) if len(hits) == 1 else ("", "")


def _fit_or_hold(t: Dict, cur: Dict[str, str]) -> Dict:
    """맞춘가는 **원가 통화가 외화로 확인될 때만** 쓴다 — 원화(국내 가게)이거나 통화를 모르면 비워서 옛 상품 값 그대로 등록한다.
    `cur` = 지금 판매 재개 목록의 `{채널 번호: 원가 통화}` · 거기 없으면 목록을 만들 때 적어 둔 `fit_cur`."""
    if not t.get("fit_price"):
        return t
    known = [c for c in (cur.get(str(t.get("channel_no"))), t.get("fit_cur")) if str(c or "").strip()]
    if known and not any(domestic_krw({"currency": c}) for c in known):
        return dict(t, fit_cur=known[0])
    return dict(t, fit_price=None)


def _currencies(relist: Dict) -> Dict[str, str]:
    return {str(x.get("channel_no")): str(x.get("currency") or "") for x in relist.get("rows") or []}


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
        fits = {str(x.get("channel_no")): {"fit_price": x["fit_price"], "fit_cur": x.get("currency")} for x in SR.plan(store).get("rows") or []
                if x.get("fit_price") and not domestic_krw(x)}
    except Exception:                                              # noqa: BLE001
        fits = {}
    rows, seen, removed = [], set(), []
    for r in list(cf.get("redo") or []) + list(cf.get("none") or []):
        c = str(r.get("channel_no") or "")
        g = group_of(r)
        if not c or c in seen or not g or c in fix_c:
            continue
        seen.add(c)
        if NOT_PRODUCT.search(str(r.get("name") or "")):           # 상품이 아닌 줄 — 목록에서 뺀다(수만 남김)
            removed.append({"channel_no": c, "name": r.get("name"), "status": r.get("status"), "why": "상품이 아닌 줄(적립금·상품권)"})
            continue
        to_id, to_path, to_why = str(r.get("to_id") or ""), str(r.get("to_path") or ""), str(r.get("why") or "")
        lf = leaves.get(c)
        if lf and (lf.get("none") or not lf.get("leaf_id")):
            to_id, to_path, to_why = "", "", "리프 못 정함 — " + str(lf.get("why") or "상품명·브랜드로 정하지 못함")
        elif lf:
            to_id, to_path, to_why = lf["leaf_id"], lf["leaf_path"], str(lf.get("by") or "소싱처 상품 화면으로 정함") + " — " + lf.get("why", "")
        elif g == "pet_nail" and "반려동물" not in to_path:
            to_id, to_path = "", ""
            to_why = "리프 못 정함 — 상품명만으론 반려용품 종류를 몰라요(소싱처 상품 화면을 읽어야 함)"
        elif g in ("boardgame", "trayvax") and to_id and BRIDGE_MARK in to_why:
            # 감독 12-10 저녁 2: 쿠팡 예측 한 줄을 그대로 옮긴 리프는 후보가 아니다 — 상품명·브랜드로 정한 줄만(`rereg_load` kind=leaf)
            to_why = f"리프 못 정함 — 쿠팡 예측 한 줄뿐({leaf(to_path)}) · 상품명·브랜드로 확인 안 됨"
            to_id, to_path = "", ""
        s = sales.get(c) or {"ss": 0, "cp": 0}
        sg = sig.get(c) or {}
        sold = int(s.get("ss") or 0) + int(s.get("cp") or 0)
        rev, wish = sg.get("reviews"), sg.get("wish")
        # 12-02 오후 감독 정정 ①: 「리뷰·찜 0 확인」 조건은 뺀다 — 옛 줄을 안 지우니(판매중지로 남김) 잃는 게 없다.
        #   후보 = 손검수 세 묶음 중 리프가 정해진 줄 전부(판매·리뷰·찜은 표로만)
        verdict = "다시 등록 후보" if to_id else "리프 못 정함"
        rows.append({"channel_no": c, "origin_no": r.get("origin_no"), "name": r.get("name"), "status": r.get("status"),
                     "group": g, "now": r.get("now"), "to_id": to_id, "to_path": to_path, "to_why": to_why[:200],
                     "fit_price": (fits.get(c) or {}).get("fit_price"), "fit_cur": (fits.get(c) or {}).get("fit_cur"), "sold_ss": int(s.get("ss") or 0), "sold_cp": int(s.get("cp") or 0), "reviews": rev, "wish": wish,
                     "verdict": verdict if c not in done else "다시 등록함", "replaced_by": (done.get(c) or {}).get("new_channel_no")})
    from src.services import row_drop as RD                       # 12-04 오후 감독 2: 오너가 이 목록에서 뺀 줄(다음 목록에도 빠진 채)
    dr = RD.rows(RD.scope("rereg", store))
    for r in rows:
        if r["channel_no"] in dr and r["verdict"] == "다시 등록 후보":
            r["verdict"], r["drop_why"] = DROPPED, RD.why_line(dr[r["channel_no"]])
    hd = holds(store)                                              # 감독 12-10 밤 ② 3: 줄 자체의 사유로 거부된 줄 — 같은 리프로는 다시 안 보낸다
    for r in rows:
        h = hd.get(r["channel_no"])
        if h and r["verdict"] == "다시 등록 후보" and str(h.get("to_id") or "") == str(r.get("to_id") or ""):
            r["verdict"], r["hold_why"] = str(h.get("label") or FIELD_NEEDED), _hold_text(h)
    # 감독 12-10 밤 ② 4: 화면은 앞 20줄만 그린다 — 「다시 등록함」 줄이 앞을 채우면 후보 줄(「이 줄 빼기」가 붙는 줄)이 안 보였다.
    #   후보 → 사유로 뺀 줄 → 리프 못 정함 → 오너가 뺌 → 다시 등록함 순서(같은 판정 안의 순서는 그대로 — 보내는 순서가 바뀌지 않는다).
    rows.sort(key=lambda r: _VERDICT_ORDER.get(r["verdict"], 1))
    oc = orders_cover()
    for r in rows:                                                 # 주문 기록이 안 덮는 기간이 있으면 판매 0을 「미확인」으로(그래도 후보)
        r["sold_unknown"] = not oc.get("covers") and not (r["sold_ss"] or r["sold_cp"])
    out = {"ok": True, "store": store, "at": _now(), "catfix_at": cf.get("at"), "n": len(rows), "orders_cover": oc,
           "by_group": dict(Counter(r["group"] for r in rows)), "by_verdict": dict(Counter(r["verdict"] for r in rows)),
           "candidates": sum(1 for r in rows if r["verdict"] == "다시 등록 후보"), "rows": rows, "removed": removed}
    _st().state_set(PLAN_KEY.format(store), out)
    return out


DROPPED = "오너가 뺌"
HOLD_KEY = "ss_rereg:hold:{}"
#: 줄 사유 기록 판 — 등록 몸통 조립을 고치면 올린다(옛 판에서 적힌 사유는 더는 그 줄을 막지 않는다 → 다음 실행에서 다시 보낸다).
HOLD_VER = 1
CERT_NEEDED = "인증 정보 필요"
FIELD_NEEDED = "필수 칸 누락"
_INVALID_RE = re.compile(r'"name"\s*:\s*"([^"]+)"\s*,\s*"type"\s*:\s*"([^"]+)"(?:\s*,\s*"message"\s*:\s*"([^"]*)")?')


def row_reason(raw) -> Dict:
    """실패 원문이 **그 줄 자체의 사유**인가 — 감독 12-10 밤 ② 3.

    네이버가 칸 이름을 짚어 돌려준 입력 거부(`invalidInputs` — 인증 정보 · 모델명 · 그 밖의 필수 칸)는 그 줄의 몸통·리프 문제다.
    다음 줄은 통과할 수 있으니 멈추지 않고 그 줄만 사유를 적어 후보에서 뺀다. 권한·한도·서버 오류·네트워크처럼 모든 줄이 같이 겪는
    사유는 `{}` — 그쪽만 「첫 1건 실패」 · 「같은 사유 연속 5건」 멈춤에 센다.
    `{label, field, code, line}` — label: 「인증 정보 필요」 · 「필수 칸 누락」."""
    t = str(raw or "")
    if "salesAuthority" in t or "해외상품 판매권한" in t:
        return {}                                                  # 권한 — 스토어 전체 사유(칸 이름이 붙어 와도 줄 사유가 아니다)
    hits = _INVALID_RE.findall(t)
    if not hits:
        return {}
    name, typ, msg = hits[0]
    field = name.split(".")[-1]
    from src.services import smartstore_relist as SR
    label = CERT_NEEDED if (field == "productCertificationInfos" or SR.is_cert_reject(t)) else FIELD_NEEDED
    return {"label": label, "field": field, "code": f"{field}:{typ}"[:120], "line": (msg or typ)[:160]}


_FIELD_KO = {"productCertificationInfos": "인증 정보", "modelName": "모델명", "customsTaxType": "관부가세 칸", "brandName": "브랜드",
             "leafCategoryId": "카테고리", "channelProductDisplayStatusType": "전시 상태"}


def _hold_text(why: Dict) -> str:
    """화면·기록에 적는 한 줄 — 칸 이름은 사람 말로(모르는 칸은 네이버가 준 이름 그대로) + 네이버 문구."""
    f = str((why or {}).get("field") or "")
    return f"{_FIELD_KO.get(f, f)} — {(why or {}).get('line') or ''}".strip(" —")[:200]


def _fail_code(raw) -> str:
    """같은 사유인지 비교하는 코드 — 칸 이름을 짚은 거부는 「칸:종류」(앞 60자가 전부 같은 `BAD_REQUEST` 머리라 서로 다른 칸이 한 사유로 묶였다)."""
    from src.services import smartstore_relist as SR
    return (row_reason(raw) or {}).get("code") or SR.reason_code(raw)


def holds(store: str) -> Dict[str, Dict]:
    """`{채널 번호: {label, field, line, to_id, raw, at}}` — 줄 자체의 사유로 거부돼 후보에서 뺀 줄(지금 판에서 적힌 것만)."""
    rows = (_st().state_get(HOLD_KEY.format(store)) or {}).get("rows") or {}
    return {c: v for c, v in rows.items() if isinstance(v, dict) and int(v.get("ver") or 0) == HOLD_VER}


def _remember_hold(store: str, t: Dict, why: Dict, raw: str) -> None:
    cur = dict(_st().state_get(HOLD_KEY.format(store)) or {})
    rows = dict(cur.get("rows") or {})
    rows[str(t.get("channel_no"))] = {"label": why["label"], "field": why.get("field"), "line": why.get("line"), "to_id": str(t.get("to_id") or ""),
                                      "name": str(t.get("name") or "")[:60], "raw": str(raw or "")[:300], "at": _now(), "ver": HOLD_VER}
    _st().state_set(HOLD_KEY.format(store), {"rows": rows, "at": _now()})


_VERDICT_ORDER = {"다시 등록 후보": 0, "리프 못 정함": 2, DROPPED: 3, "다시 등록함": 4}


def _recount(p: Dict) -> Dict:
    rows = p.get("rows") or []
    p.update(by_verdict=dict(Counter(r["verdict"] for r in rows)), candidates=sum(1 for r in rows if r["verdict"] == "다시 등록 후보"))
    return p


def drop(store: str, channel_nos, why: str, by: str = "") -> Dict:
    """12-04 오후 감독 2: 다시 등록 목록에서 한 줄 빼기(사유) — 저장소에 남겨 다음 목록에도 빠짐 · 마켓 전송 0."""
    from src.services import row_drop as RD
    p = plan(store)
    want = {str(c) for c in (channel_nos or []) if str(c).strip()}
    names = {r["channel_no"]: str(r.get("name") or "") for r in p.get("rows") or [] if r.get("channel_no") in want}
    out = RD.drop(RD.scope("rereg", store), want, why, by, names)
    if not out.get("ok"):
        return out
    e = RD.rows(RD.scope("rereg", store))
    for r in p.get("rows") or []:
        if r.get("channel_no") in want and r.get("verdict") == "다시 등록 후보":
            r["verdict"], r["drop_why"] = DROPPED, RD.why_line(e.get(r["channel_no"]))
    _st().state_set(PLAN_KEY.format(store), _recount(p))
    return {"ok": True, "dropped": out["dropped"], "candidates": p["candidates"]}


def undrop(store: str, channel_nos) -> Dict:
    from src.services import row_drop as RD
    want = {str(c) for c in (channel_nos or [])}
    out = RD.undrop(RD.scope("rereg", store), want)
    p = plan(store)
    for r in p.get("rows") or []:
        if r.get("channel_no") in want and r.get("verdict") == DROPPED:
            r["verdict"] = "다시 등록 후보" if r.get("to_id") else "리프 못 정함"
            r.pop("drop_why", None)
    _st().state_set(PLAN_KEY.format(store), _recount(p))
    return {"ok": True, "back": out["back"], "candidates": p["candidates"]}


REG_FROM = "2026-05-17"                   # 오너 12-02 오후: 두 스토어 상품 등록 시작일


def orders_cover() -> Dict:
    """우리 주문 기록이 스마트스토어 판매를 등록 시작일부터 덮는가 — `{n, first, last, covers, line}`.
    12-02 오후 운영 원문(ordcover_1202): 주문 표에 스마트스토어 주문이 0건(쿠팡 2026-08 1건뿐) → 판매 수는 「미확인」이다(0이 아님)."""
    try:                                                           # 오너 12-03 감독 2: 앱 스마트스토어 주문 기록(두 스토어 · 05-17부터)이 먼저
        from src.services import ss_orders as _so
        from src.seller_console import smartstore_routing as _R
        cs = {s: _so.cover(s) for s in _R.STORES}
        if all(c.get("from") for c in cs.values()):
            ok = all(c.get("covers") for c in cs.values())
            n = sum(int(c.get("n") or 0) for c in cs.values())
            frm = min(str(c.get("from")) for c in cs.values())
            to = min(str(c.get("to") or "") for c in cs.values())
            if ok:
                line = f"스마트스토어 주문 기록(앱) {frm}~{to} · {n}건 — 등록 시작일({REG_FROM})부터 덮어요"
            elif not all(c.get("history_ok") for c in cs.values()):
                line = (f"스마트스토어 주문 기록(앱) {n}건 — 커머스 API가 지난 기간 주문을 돌려주지 않아(30일 넘은 주문 0건) "
                        f"{REG_FROM}부터의 판매 수는 「미확인」(새 주문은 주문 알림 길로 쌓여요)")
            else:
                line = f"스마트스토어 주문 기록(앱)이 {frm}~{to}까지만 — 그 뒤 판매 수는 「미확인」(채우는 중)"
            return {"n": n, "first": frm, "last": to, "covers": ok, "line": line, "src": "ss_orders"}
    except Exception as exc:                                       # noqa: BLE001
        logger.warning("[다시 등록] 앱 주문 기록 못 읽음: %s", exc)
    try:
        from src.seller_console.orders.sheets_adapter import _order_backend
        ds = sorted(str(o.get("placed_at") or "")[:10] for o in _order_backend().all_row_dicts() or []
                    if not o.get("user_id") and str(o.get("marketplace") or "").lower().startswith(("smartstore", "naver"))
                    and o.get("placed_at"))
    except Exception as exc:                                       # noqa: BLE001
        return {"n": None, "covers": False, "line": f"주문 기록을 못 읽었어요({type(exc).__name__}) — 판매 수 미확인"}
    covers = bool(ds) and ds[0] <= REG_FROM
    if not ds:
        line = f"우리 주문 기록에 스마트스토어 주문이 없어요 — {REG_FROM}부터 지금까지 판매 수는 「미확인」(0이 아님)"
    elif not covers:
        line = f"우리 주문 기록이 {ds[0]}부터예요 — {REG_FROM}~{ds[0]} 판매 수는 「미확인」"
    else:
        line = f"우리 주문 기록이 {ds[0]}부터 {ds[-1]}까지 — 등록 시작일({REG_FROM})부터 덮어요"
    return {"n": len(ds), "first": ds[0] if ds else "", "last": ds[-1] if ds else "", "covers": covers, "line": line}


def _sales(store: str) -> Dict:
    try:
        from src.services import smartstore_relist as SR
        return SR._sales_index(SR._ours_index(store))                # 스마트스토어 = 채널번호 · 쿠팡 = 같은 수집 행의 쿠팡 등록번호
    except Exception as exc:                                       # noqa: BLE001 — 못 읽으면 빈 사전(판매 0으로 치지 않게 아래에서 막음)
        logger.warning("[다시 등록] 판매 기록 못 읽음: %s", exc)
        return {}


def plan(store: str) -> Dict:
    return dict(_st().state_get(PLAN_KEY.format(store)) or {})


def clone_register(up, origin_no: str, to_leaf: str, *, target=None, job=None, price: Optional[int] = None, want6: Optional[Dict] = None) -> Dict:
    """옛 원상품 몸통 그대로 + 카테고리·가격·해외 출고지 6칸만 바꿔 새로 등록. `{ok, new_origin_no, new_channel_no, raw}`."""
    from src.services import ss_ship_switch as SW
    cur = up._api_request("GET", f"/v2/products/origin-products/{origin_no}")
    if not isinstance(cur, dict) or "error" in cur or not isinstance(cur.get("originProduct"), dict):
        return {"ok": False, "raw": f"옛 상품 조회 실패 — {(cur or {}).get('error') if isinstance(cur, dict) else cur}"[:400]}
    from src.services.ss_relist_guard import check_sale
    hold = check_sale(cur, {**(target or {}), "origin_no": origin_no}, job or {}, replacement=price)
    if hold:
        return hold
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
    _fill_overseas_customs(op, want6)
    _fill_kc_exemption(op, up)
    body = {"originProduct": op}
    ch_body = cur.get("smartstoreChannelProduct")
    if isinstance(ch_body, dict):
        # 감독 12-10 밤: 전시 상태 칸은 등록에 꼭 있어야 한다 — 빼고 보내면 네이버가 「NotValidEnum」으로 거부(고코스모스 13747288917 · 12-10 21:41 KST).
        #   옛 줄의 값(판매중지 줄은 SUSPENSION 일 수 있다)을 옮기지 않고 새 줄은 전시중(ON)으로 등록한다 — 등록 템플릿과 같은 값.
        body["smartstoreChannelProduct"] = {k: v for k, v in ch_body.items() if k not in ("channelProductNo", "channelProductDisplayStatusType")}
        body["smartstoreChannelProduct"]["channelProductDisplayStatusType"] = "ON"
    res = up._api_request("POST", "/v2/products", data=body)
    if not isinstance(res, dict) or "error" in res:
        return {"ok": False, "raw": str((res or {}).get("body") or (res or {}).get("error") if isinstance(res, dict) else res)[:400]}
    return {"ok": True, "raw": "", "new_origin_no": str(res.get("originProductNo") or ""),
            "new_channel_no": str(res.get("smartstoreChannelProductNo") or "")}


def _fill_overseas_customs(op: Dict, want6: Optional[Dict]) -> bool:
    """감독 12-10 밤 ② 2c: 새 줄의 출고지가 해외 출고지면 관부가세 칸(customsTaxType)을 **항상** 싣는다.

    12-10 22:14 KST 고코스모스 13747281290: 옛 몸통에 그 칸이 없었고(해외 출고지로 맞춘 적 없는 줄) 새 줄은 해외 출고지로 올라가
    「출고지가 해외 주소인 경우 … 관부가세 입력이 필수」로 거부됐다. 통과한 줄들은 옛 몸통에 이미 값이 있었다.
    값·규칙은 「해외 출고지 맞추기」와 같다(`ss_ship_switch`): 비었거나 목록 밖 값일 때만 `NOT_APPLICABLE`, 이미 있는 값은 그대로."""
    from src.services import ss_ship_switch as SW
    want_sid = str((want6 or {}).get("shippingAddressId") or "")
    if not want_sid or str(SW.six_of(op).get("shippingAddressId") or "") != want_sid:
        return False                                               # 해외 출고지 기준이 없거나 새 줄이 그 출고지가 아니면 손대지 않는다
    da = dict(op.get("detailAttribute") or {})
    if str(da.get("customsTaxType") or "") in SW.CUSTOMS_VALID:
        return False
    da["customsTaxType"] = SW.CUSTOMS_TAX_TYPE
    op["detailAttribute"] = da
    return True


def _fill_kc_exemption(op: Dict, up) -> Optional[bool]:
    """감독 12-10 밤 ② 2a: 새 리프가 KC 인증 대상이면 KC 특례(해외구매대행) 칸을 싣는다 — 등록·카테고리 고치기와 같은 조립(`naver_kc`).

    12-10 22:14 KST 고코스모스 5건(블랙박스·충전기·에스프레소머신): 옛 리프(보드게임)는 KC 대상이 아니라 옛 몸통의 특례 칸이 비어 있었고,
    그대로 새 리프로 올려 「KC 인증대상 인증 종류를 선택하셔야 합니다」로 거부됐다. 근거 = 커머스API 기술지원 토론 #704(`naver_kc` 머리말):
    KC 대상 카테고리는 `kcCertifiedProductExclusionYn: KC_EXEMPTION_OBJECT` + `kcExemptionType: OVERSEAS`(구매대행)로 인증 정보 없이 등록할 수 있다.
    인증 번호는 지어 넣지 않는다. 이미 특례·「대상 아님」이 적힌 줄은 그대로. 반환 = KC 대상 여부(None = 판정 못 함 — 손대지 않음)."""
    from src.uploaders import naver_kc as KC
    req = KC.kc_required(str(op.get("leafCategoryId") or ""), up)
    if not req:
        return req
    da = dict(op.get("detailAttribute") or {})
    if KC.hold({"originProduct": {"detailAttribute": da}}, True) is None:
        return True                                                # 이미 특례(또는 대상 아님)로 적혀 있다
    ex = dict(da.get("certificationTargetExcludeContent") or {})
    ex.update(KC.exemption_for({}))
    da["certificationTargetExcludeContent"] = ex
    op["detailAttribute"] = da
    op["detailContent"] = KC.with_notice(op.get("detailContent") or "")     # 특례로 올리는 상품의 구매대행 고지(등록과 같은 문구 · 두 번 안 붙음)
    return True


def confirm_new(up, new_channel_no: str) -> Dict:
    """새 줄 등록 성공을 다시 읽어 확인 — `GET channel-products/{no}`가 판매중(SALE)이면 ok. 못 읽거나 다른 상태면 그 원문."""
    if not str(new_channel_no or "").strip():
        return {"ok": False, "raw": "새 줄 번호가 응답에 없어요"}
    res = up._api_request("GET", f"/v2/products/channel-products/{new_channel_no}")
    if not isinstance(res, dict) or "error" in res:
        return {"ok": False, "raw": "새 줄 다시 읽기 실패 — " + str((res or {}).get("error") if isinstance(res, dict) else res)[:300]}
    st = str(((res.get("originProduct") or {}).get("statusType")) or "")
    ch = str(((res.get("smartstoreChannelProduct") or {}).get("channelProductDisplayStatusType")) or "")
    if st != "SALE":
        return {"ok": False, "raw": f"새 줄 상태가 판매중이 아니에요({st or '미상'}{(' · 전시 ' + ch) if ch else ''})"}
    return {"ok": True, "raw": "", "status": st}


def _go_one(up, t: Dict, want6: Dict, job=None) -> Dict:
    from src.services import live_guard as LG                      # 12-04 감독 3: 옛 줄을 목록 만든 뒤 다른 손이 바꿨으면 새로 안 만듦
    g = LG.check(up, t["origin_no"], {"statusType": t.get("status"), "leafCategoryId": t.get("now")})
    if g.get("error"):
        return {"ok": False, "raw": "옛 상품 조회 실패"}
    if g.get("changed"):
        return LG.skip_row(g["changed"])
    price = None if domestic_krw(t) else t.get("fit_price")
    r = clone_register(up, t["origin_no"], t["to_id"], price=price, want6=want6, target=t, job=job)
    if not r.get("ok") or r.get("skipped"):
        return r
    if t.get("status") == "SALE":
        # 12-02 오후 감독 3: 새 줄이 판매중으로 읽혀야만 옛 줄 판매중지(자리: 새 줄 +1 · 옛 줄 −1) — 못 읽으면 옛 줄 그대로(두 줄 판매중 표시)
        cf = confirm_new(up, r.get("new_channel_no") or "")
        if not cf.get("ok"):
            r["raw"] = "새 줄 등록됨 · 판매중 확인 못 해 옛 줄은 그대로 판매중 — " + cf["raw"]
            r["old_still_selling"] = True
            return r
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
    # 감독 12-10 밤 ② 5: 실행이 끝난 뒤 목록을 다시 만들기 전에 또 누르면 방금 다시 등록한 줄이 「후보」로 남아 있었다(버튼 「42건」).
    #   목록의 판정만 믿지 않고 **옛→새 기록**과 줄 사유 기록을 여기서 한 번 더 뺀다 — 같은 상품이 세 번째 줄로 올라가지 않게.
    done_before, hd = set(replaced(store)), holds(store)

    def _sendable(r: Dict) -> bool:
        c = str(r.get("channel_no"))
        if r.get("verdict") != "다시 등록 후보" or not r.get("to_id") or c in done_before:
            return False
        return str((hd.get(c) or {}).get("to_id") or "-") != str(r.get("to_id") or "")

    targets = [{k: r.get(k) for k in ("origin_no", "channel_no", "name", "status", "now", "to_id", "to_path", "group", "fit_price", "fit_cur")}
               for r in p.get("rows") or [] if _sendable(r)]
    relist = SR.plan(store)
    prices = {str(x.get("channel_no")): x.get("sale_price") for x in relist.get("rows") or []}
    active_prices = {}
    if any(t.get("status") == "SALE" for t in targets):
        from src.services import ss_sale_margin
        active_prices = {str(x.get("channel_no")): x.get("sale_price") for x in ss_sale_margin.plan(store).get("rows") or []}
    for t in targets:
        source = active_prices if t.get("status") == "SALE" else prices
        t["sale_price"] = source.get(str(t["channel_no"]))
    room = relist.get("room")
    cur = _currencies(relist)
    targets = [_fit_or_hold(t, cur) for t in targets]
    sale_n = sum(1 for t in targets if t.get("status") == "SALE")
    if isinstance(room, int) and len(targets) - sale_n > room:
        targets = [t for t in targets if t.get("status") == "SALE"] + [t for t in targets if t.get("status") != "SALE"][:max(0, room)]
    if not targets:
        return {"ok": False, "error": "다시 등록할 줄이 없어요(리프 정한 줄만)."}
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
        runner = lambda t: _go_one(up, t, rec.get("want6") or {}, job=rec)                     # noqa: E731
    targets = rec.get("targets") or []
    fit_cur = _currencies(SR.plan(store))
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
        t = _fit_or_hold(targets[len(done)], fit_cur)              # 배포 전에 만든 실행 목록에는 통화가 없다
        try:
            r = runner(t) or {}
        except Exception as exc:                                   # noqa: BLE001
            r = {"ok": False, "raw": f"{type(exc).__name__}: {str(exc)[:200]}"}
        cur.setdefault("done", []).append({**{k: t.get(k) for k in ("origin_no", "channel_no", "name", "to_path", "group")},
                                           "ok": bool(r.get("ok")), "raw": r.get("raw", ""), "new_origin_no": r.get("new_origin_no"),
                                           "skipped": bool(r.get("skipped")),
                                           "new_channel_no": r.get("new_channel_no"), "old_still_selling": bool(r.get("old_still_selling")),
                                           "code": "" if r.get("ok") else _fail_code(r.get("raw"))})
        dn = cur["done"]
        why = {} if (r.get("ok") or r.get("skipped")) else row_reason(r.get("raw"))
        if why:                                                    # 그 줄 자체의 사유 — 사유를 적어 후보에서 빼고 다음 줄로(멈춤에 세지 않는다)
            dn[-1].update(row_hold=why["label"], hold_line=_hold_text(why))
            _remember_hold(store, t, why, r.get("raw"))
        halt = ""
        common = [d for d in dn if not d.get("row_hold")]          # 권한·한도·서버 오류처럼 모든 줄이 같이 겪는 사유만 멈춤에 센다
        if not why and not dn[-1]["ok"] and sum(not d.get("skipped") for d in dn) == SR.FIRST_PROBE and len(dn) < len(targets):
            halt = "first_fail"
        elif not why and len(common) >= SR.SAME_REASON_STOP and all(not d["ok"] for d in common[-SR.SAME_REASON_STOP:]) \
                and len({d.get("code") for d in common[-SR.SAME_REASON_STOP:]}) == 1 and len(dn) < len(targets):
            halt = "same_reason"
        elif why and len(dn) >= SR.SAME_REASON_STOP and len(dn) < len(targets) and not any(d["ok"] for d in dn) \
                and len({d.get("code") for d in dn}) == 1 and all(d.get("row_hold") for d in dn):
            # 줄 사유는 멈춤에 세지 않지만, **처음부터 한 줄도 통과하지 못하고 같은 칸으로만** 거부되면 줄이 아니라 우리 몸통 조립이 틀린 것일 수 있다
            #   (12-10 21:41 KST 전시 상태 칸 — 모든 줄이 같은 칸으로 거부됐을 조립 실수). 남은 줄을 다 태우지 않고 멈춘다.
            halt = "same_field"
        cur["progress"] = {"n": len(dn), "total": len(targets), "label": f"다시 등록 {len(dn):,}/{len(targets):,}"}
        if halt:
            cur.update(state="stopped", stopped_at=_now(), halt=halt, halt_raw=str(dn[-1].get("raw") or "")[:400],
                       halt_line=SR.guide_line(dn[-1].get("raw"), store),
                       halt_why=("첫 1건이 실패해서 멈췄어요" if halt == "first_fail"
                                 else f"처음 {SR.SAME_REASON_STOP}건이 전부 같은 칸으로 거부돼 멈췄어요(한 줄도 통과 못 함 — 등록 몸통 확인 필요)" if halt == "same_field"
                                 else f"같은 사유 실패가 연속 {SR.SAME_REASON_STOP}건이라 멈췄어요"))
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
    held = [d for d in rec.get("done") or [] if d.get("row_hold")]
    if held:
        rec["tally"] += f" · 그중 줄 사유로 후보에서 뺌 {len(held):,}"
    _st().state_set(RUN_KEY.format(store), rec)
    try:                                                           # 감독 12-10 밤 ② 5: 끝나면 후보 목록을 저절로 다시(저장된 고칠 목록으로 · 전송 0)
        build_plan(store)
    except Exception as exc:                                       # noqa: BLE001 — 목록 다시 만들기 실패가 실행 기록을 버리지 않는다
        logger.warning("[다시 등록] 끝난 뒤 목록 다시 만들기 실패(계속): %s", exc)
    return rec


def run_state(store: str) -> Dict:
    from src.services import durable_job as DJ
    return DJ.status(RUN_KEY.format(store))


def _register():
    from src.services import durable_job as DJ
    DJ.register(KIND, lambda key, rec, deadline: _step(key, rec, deadline))


_register()
