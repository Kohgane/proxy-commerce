"""감독 12-15 밤 ② — 스마트스토어 **한 줄만** 오너 승인으로 고치기: 카테고리 리프 + 「미성년자 구매 가능」 칸.

셰고가 13510445052(Laffizz 토치라이터 2팩)가 성인 인증 표시 없이 캠핑용품 리프에 올라가 있었다(12-15 `ssbody` 읽기 —
같은 가게·다른 가게의 라이터 두 줄은 `minorPurchasable: false`). 묶음 도구가 아니라 **그 줄 하나**만 고치는 길이다.

순서(감독 지시 그대로):
  1. GET 채널 상품 → 몸통 통째로 백업(`ss:onefix:backup:<채널번호>` — 되돌릴 때 쓰는 원문).
  2. PUT 원상품 — 조회한 몸통 위에 **두 칸만**(`leafCategoryId` · `detailAttribute.minorPurchasable`). 다른 수정과 같은 한 함수(`_modify_origin`).
     새 리프가 KC 대상이면 「카테고리 고치기」와 같은 함수로 구매대행 특례 칸을 같이 싣는다.
  3. 카테고리가 거부되면(대분류가 다르면 네이버가 안 받는다) **성인 인증 칸만** 한 번 더 보내고, 거부 원문은 그대로 돌려준다(카테고리는 보고만).
  4. GET 채널 상품 → 두 칸과 판매 상태·판매가를 다시 읽어 대조한다. 읽은 값만 적는다(지어내지 않음).

마켓 전송이다 — 운영 줄(`ss_one_fix`)에 넣는 것은 오너·감독이 그 줄을 지목해 승인했을 때만.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, Optional

BACKUP_PREFIX = "ss:onefix:backup:"


def _line(res) -> Dict:
    """몸통에서 이 길이 보는 칸만 — 상태 · 리프 · 미성년자 구매 · 판매가 · 이름(앞 50자)."""
    op = (res or {}).get("originProduct") or {}
    da = op.get("detailAttribute") or {}
    return {"status": op.get("statusType"), "leaf": str(op.get("leafCategoryId") or ""),
            "minor": da.get("minorPurchasable") if "minorPurchasable" in da else "(칸 없음)",
            "price": op.get("salePrice"), "name": str(op.get("name") or "")[:50]}


def _origin_of(store: str, channel_no: str) -> str:
    """채널 번호 → 원상품 번호(끝난 전수 집계에서). 없으면 빈 문자열 — 추측해 보내지 않는다."""
    from src.services import ss_address_audit as A
    for t in (A.census_rows(store) or {}).get("rows") or []:
        if str(t.get("c") or "") == str(channel_no):
            return str(t.get("o") or "")
    return ""


def _read(up, channel_no: str):
    from src.services import ss_address_audit as A
    res = up._api_request("GET", f"/v2/products/channel-products/{channel_no}")
    return res, A._err(res)


def fix_one(store: str, channel_no: str, leaf: str = "", minor: Optional[bool] = None, origin_no: str = "",
            by: str = "", up=None) -> Dict:
    """한 줄 고치기 — 반환 `{ok, before, after, sent, cat_rejected, verify, …}`. `ok` 는 다시 읽은 값이 맞을 때만 참."""
    from src.db import image_translate_queue_pg as S
    from src.services import ss_address_audit as A
    ch, leaf = str(channel_no or "").strip(), str(leaf or "").strip()
    out: Dict = {"ok": False, "store": store, "channel_no": ch, "by": str(by or "")[:80], "sent": [], "cat_rejected": ""}
    if not ch.isdigit() or (leaf and not leaf.isdigit()) or (not leaf and minor is None):
        return dict(out, error="채널 번호·리프 번호가 숫자가 아니거나 바꿀 칸이 없어요 — 보내지 않았어요")
    up = up or A._up(store)
    res0, err = _read(up, ch)
    if err:
        return dict(out, error=f"고치기 전 조회 실패 — 보내지 않았어요: {err[:200]}")
    before = _line(res0)
    out["before"] = before
    key = BACKUP_PREFIX + ch
    S.state_set(key, {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "store": store, "channel_no": ch, "body": res0})
    out["backup_key"] = key
    ono = str(origin_no or "").strip() or _origin_of(store, ch)
    if not ono.isdigit():
        return dict(out, error="원상품 번호를 찾지 못했어요(전수 집계에 그 채널 번호 없음) — 보내지 않았어요")
    out["origin_no"] = ono

    def build(with_leaf: bool):
        sent: list = []

        def mutate(op):
            change: Dict = {}
            da = dict(op.get("detailAttribute") or {})
            if with_leaf and leaf and str(op.get("leafCategoryId") or "") != leaf:
                change["leafCategoryId"] = leaf
                sent.append("leafCategoryId")
                from src.services import ss_reregister as RR
                probe = {"leafCategoryId": leaf, "detailAttribute": da, "detailContent": op.get("detailContent") or ""}
                if RR._fill_kc_exemption(probe, up) and probe["detailAttribute"] is not da:
                    da = dict(probe["detailAttribute"])
                    change.update(detailAttribute=da, detailContent=probe["detailContent"])
                    sent.append("KC 특례")
            if minor is not None and da.get("minorPurchasable") is not minor:
                da["minorPurchasable"] = bool(minor)
                change["detailAttribute"] = da
                sent.append("minorPurchasable")
            return change or None
        return mutate, sent

    def why(r) -> str:
        # 거부 원문 — 사람 말로 푼 줄(`error`)과 네이버 응답 몸통(`raw`)을 둘 다(한쪽만 있으면 그쪽만)
        e, raw = str(r.get("error") or ""), str(r.get("raw") or "")
        return (e if (not raw or raw in e) else f"{e} · {raw}" if e else raw)[:500]

    mutate, sent = build(True)
    r = up._modify_origin(ono, mutate)
    if not r.get("success") and "leafCategoryId" in sent and minor is not None:
        # 카테고리 때문에 통째로 거부됐을 수 있다 — 성인 인증 칸만 한 번 더(1회). 거부 원문은 지우지 않는다.
        out["cat_rejected"] = why(r)
        mutate, sent = build(False)
        r = up._modify_origin(ono, mutate)
    out["sent"] = [] if r.get("unchanged") else list(sent)
    if not r.get("success"):
        return dict(out, error=f"수정 실패: {why(r)}", status_type=r.get("status_type"))
    if r.get("tags_dropped"):
        out["tags_dropped"] = r.get("tags_dropped")
    res1, err = _read(up, ch)
    if err:
        return dict(out, error=f"보낸 뒤 조회 실패 — 반영 여부 미확인: {err[:200]}")
    after = _line(res1)
    out["after"] = after
    verify = {"minor": minor is None or after["minor"] is minor,
              "leaf": (not leaf) or after["leaf"] == leaf,
              "status_same": after["status"] == before["status"], "price_same": after["price"] == before["price"]}
    out["verify"] = verify
    # 카테고리는 거부되면 「보고만」 — 그 경우 리프가 안 바뀐 것은 실패가 아니다(나머지 셋이 맞아야 한다)
    need = [k for k in verify if not (k == "leaf" and out["cat_rejected"])]
    out["ok"] = all(verify[k] for k in need)
    return out
