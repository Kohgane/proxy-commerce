"""오너 12-03 오후 감독 4 — 「1건 먼저 → **다시 읽어 대조** → 나머지 자동 이어서」의 대조 한 칸.

보내기 응답이 성공이어도 실제 상품이 바뀌었는지는 다시 읽어야 안다(12-01 해외 출고지 1건 시험이 6칸 대조를 먼저 한 이유).
판매중 고치기 · 값 올려 켜기 · 판매 재개 · 카테고리 고치기 실행의 **첫 1건이 성공하면** 그 상품을 `GET origin-products`로 다시 읽어
기대한 값(가격 · 재고 0 · 판매 상태 · 카테고리)과 같은지 본다. 다르면 그 실행을 멈추고(`verify_fail`) 원문 한 줄을 남긴다 — 나머지는 안 보냄.
읽기만(마켓에 쓰지 않음). 대조할 수 없으면(업로더 없음 — 시험용 주입) `None` = 건너뜀.
"""
from __future__ import annotations

from typing import Dict, Optional

#: 시험용 — store → 읽기 함수(origin_no → originProduct dict)
_READER: Dict = {}

KINDS = ("price", "stock0", "suspend", "sale", "price_sale", "category")
HALT_WHY = "첫 1건을 다시 읽어 대조했는데 기대한 값과 달라서 멈췄어요(나머지는 안 보냄)"


def _read(store: str, origin_no: str, up=None) -> Optional[Dict]:
    fn = _READER.get(store)
    if fn is not None:
        return fn(str(origin_no))
    if up is None:
        return None
    cur = up._api_request("GET", f"/v2/products/origin-products/{origin_no}")
    if not isinstance(cur, dict) or "error" in cur:
        return {"_error": str((cur or {}).get("error") if isinstance(cur, dict) else cur)[:200]}
    return cur.get("originProduct") if isinstance(cur.get("originProduct"), dict) else {"_error": "originProduct 없음"}


def _combos(op: Dict) -> list:
    return [c for c in ((((op.get("detailAttribute") or {}).get("optionInfo") or {}).get("optionCombinations")) or []) if isinstance(c, dict)]


def check(store: str, kind: str, t: Dict, up=None) -> Optional[Dict]:
    """`{ok, line}` 또는 None(대조할 길 없음). `t` = 보낸 줄(origin_no · fit_price · to)."""
    if kind not in KINDS or not t.get("origin_no"):
        return None
    op = _read(store, str(t["origin_no"]), up)
    if op is None:
        return None
    if op.get("_error"):
        return {"ok": False, "line": "다시 읽기 실패 — " + op["_error"]}
    price, st, stock = op.get("salePrice"), str(op.get("statusType") or ""), op.get("stockQuantity")
    want = t.get("fit_price")
    if kind in ("price", "price_sale") and want is not None:
        try:
            if int(float(price or 0)) != int(want):
                return {"ok": False, "line": f"가격이 {price}원(기대 {want}원)"}
        except (TypeError, ValueError):
            return {"ok": False, "line": f"가격을 못 읽음({price})"}
    if kind in ("sale", "price_sale") and st != "SALE":
        return {"ok": False, "line": f"판매 상태가 {st or '미상'}(기대 SALE)"}
    if kind == "suspend" and st != "SUSPENSION":
        return {"ok": False, "line": f"판매 상태가 {st or '미상'}(기대 SUSPENSION)"}
    if kind == "stock0":
        left = [c.get("stockQuantity") for c in _combos(op) if int(c.get("stockQuantity") or 0) != 0]
        if int(stock or 0) != 0 or left:
            return {"ok": False, "line": f"재고가 {stock}(옵션 {len(left)}개 남음 · 기대 0)"}
    if kind == "category" and t.get("to") and str(op.get("leafCategoryId") or "") != str(t["to"]):
        return {"ok": False, "line": f"카테고리가 {op.get('leafCategoryId')}(기대 {t['to']})"}
    return {"ok": True, "line": "다시 읽어 대조 통과"}


def first_halt(store: str, kind: str, t: Dict, dn: list, *, up=None, revert: bool = False, first: int = 1) -> str:
    """실행 루프에서 부른다 — 첫 1건이 성공했을 때만 대조 · 다르면 `dn[-1]`에 `verify`를 붙이고 'verify_fail'."""
    if revert or not dn or not dn[-1].get("ok") or dn[-1].get("skipped"):
        return ""
    sent = [d for d in dn if d.get("ok") and not d.get("skipped")]   # 안 보낸 줄(이미 더 높은 값 · 건너뜀)은 「첫 1건」에 안 센다
    if len(sent) != first:
        return ""
    if dn[-1].get("sent_price") is not None:                      # 감독 12-05 오후 3: 즉시할인 줄은 판매가로 맞춘가 + 할인을 보냈다 — 보낸 값과 대조
        t = {**t, "fit_price": dn[-1]["sent_price"]}
    v = check(store, kind, t, up)
    if v is None:
        return ""
    dn[-1]["verify"] = v
    if not v.get("ok"):
        dn[-1]["raw"] = "대조 실패 — " + str(v.get("line") or "")
        return "verify_fail"
    return ""
