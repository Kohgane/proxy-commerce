"""오너 12-04 감독 3 — 「목록 만든 때 값」으로 보내는 길의 공통 가드(보내기 직전 그 줄을 다시 읽어 대조).

같은 상품을 여러 세션(값 지킴 · MARGIN27 · LADDERDOWN · 오너 손)이 만진다. 목록을 만든 뒤 다른 손이 값을 바꾼 줄에
목록 값으로 보내면 그 손의 결정을 덮는다(12-03: 58,700원으로 올려 둔 줄을 54,000원으로 내림).
→ 보내는 길마다 목록 만든 때의 칸(`expect`)을 넘기고, 지금 값이 다르면 **보내지 않고 건너뜀**(실패 아님 · 첫 1건 대조·되돌리기에 안 섞임).

`changed(op, expect)` — 이미 읽은 원상품 몸통(`_modify_origin`의 mutate가 받는 것)으로 대조.
`check(up, origin_no, expect)` — 몸통을 따로 읽어야 하는 길(판매 상태 바꾸기)용 GET 1번.
"""
from __future__ import annotations

from typing import Dict, Optional

SKIP = "다른 손이 바꿈 — 건너뜀"
LABEL = {"salePrice": "판매가", "statusType": "판매 상태", "leafCategoryId": "카테고리", "shippingAddressId": "출고지"}


def _get(op: Dict, key: str):
    if key == "shippingAddressId":
        return ((op or {}).get("deliveryInfo") or {}).get("shippingAddressId")
    return (op or {}).get(key)


def _same(key: str, got, want) -> bool:
    if key == "salePrice":
        try:
            return int(float(got or 0)) == int(float(want or 0))
        except (TypeError, ValueError):
            return False
    return str(got if got is not None else "") == str(want if want is not None else "")


UNSURE = "확인 못 함"


def _cat_name(cid) -> str:
    """네이버 카테고리 번호 → 전체 이름 경로(앱이 하루 한 번 받아 둔 표 · `naver_categories.name_of`). 모르면 ""."""
    try:
        from src.uploaders import naver_categories as NC
        return NC.name_of(str(cid or ""))
    except Exception:                                              # noqa: BLE001 — 표를 못 읽으면 「모름」으로
        return ""


def _path_key(path) -> str:
    return ">".join(seg.strip() for seg in str(path or "").split(">"))


def _category_changed(got, want) -> str:
    """감독 12-08 후속 3 — 목록의 「지금 카테고리」가 **이름 경로**일 때(카테고리 전수는 이름만 준다) 네이버가 돌려준 **번호**와의 대조.

    전에는 번호와 이름을 글자 그대로 비교해 **늘 다르다**고 나왔다 — 12-04부터 카테고리 고치기·다시 등록 줄이 전부
    「다른 손이 바꿈」으로 건너뛰었다(12-08 고코스모스 같은 2건이 두 번 연속 · 「목록 …>쟁반 → 지금 50004828」).
    번호를 카테고리 표의 이름으로 바꿔 비교한다. 이름을 못 찾으면 바뀌었는지 알 수 없다 — 보내지 않고 그 사실을 적는다(「다른 손」이라고 하지 않는다)."""
    name = _cat_name(got)
    if not name:
        return f"{UNSURE} — 지금 카테고리({got or '없음'})의 이름을 카테고리 표에서 못 찾아 목록({want})과 같은지 모름"
    return "" if _path_key(name) == _path_key(want) else f"카테고리 목록 {want} → 지금 {name}"


def changed(op: Optional[Dict], expect: Optional[Dict]) -> str:
    """다른 칸이 있으면 「판매가 목록 44,500 → 지금 58,700」 꼴 한 줄 · 같으면 ""(expect의 빈 값은 안 봄)."""
    if not expect or not isinstance(op, dict):
        return ""
    out = []
    for k, want in expect.items():
        if want in (None, ""):
            continue
        got = _get(op, k)
        if k == "leafCategoryId" and not str(want).strip().isdigit():
            why = _category_changed(got, want)
            if why:
                out.append(why)
            continue
        if not _same(k, got, want):
            fmt = (lambda v: f"{int(float(v)):,}" if v not in (None, "") else "없음") if k == "salePrice" else (lambda v: str(v or "없음"))
            try:
                out.append(f"{LABEL.get(k, k)} 목록 {fmt(want)} → 지금 {fmt(got)}")
            except (TypeError, ValueError):
                out.append(f"{LABEL.get(k, k)} 목록 {want} → 지금 {got}")
    return " · ".join(out)


def check(up, origin_no: str, expect: Optional[Dict]) -> Dict:
    """`{changed: str, error: str}` — 읽기 실패는 error(보내지 않는 쪽으로 판단은 부르는 쪽이)."""
    if not expect:
        return {"changed": "", "error": ""}
    res = up._api_request("GET", f"/v2/products/origin-products/{origin_no}")
    if not isinstance(res, dict) or "error" in res:
        return {"changed": "", "error": str((res or {}).get("error") if isinstance(res, dict) else res)[:200]}
    return {"changed": changed(res.get("originProduct") or {}, expect), "error": ""}


def skip_row(why: str, before=None) -> Dict:
    if str(why).startswith(UNSURE):                                 # 바뀐 걸 본 게 아니라 **확인을 못 한** 줄 — 「다른 손」이라고 쓰지 않는다
        return {"ok": True, "skipped": True, "raw": f"{why} — 건너뜀", "before": before}
    return {"ok": True, "skipped": True, "raw": f"{SKIP}({why})", "before": before}
