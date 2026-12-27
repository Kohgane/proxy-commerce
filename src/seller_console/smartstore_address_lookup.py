"""스마트스토어 주소록 불러오기 — 셀러 **자기 키로 읽기만** 한다(저장은 사람이 고른 뒤 「저장」).

상품 등록에 필요한 「주소록 번호」는 판매자센터 화면에 나오지 않고 커머스 API로만 알 수 있다. 그래서 직접 적으라고 하면
셀러는 막힌다. 쿠팡의 「출고지·반품지 불러오기」(`coupang_shipping_lookup`)와 같은 자리다.
"""
from __future__ import annotations

PATH = "/v1/seller/addressbooks-for-page?page={page}&size=100"
SHIP_TYPE = "RELEASE"
RETURN_TYPE = "REFUND_OR_EXCHANGE"
_MAX_PAGES = 5


def _entry(row: dict) -> dict:
    from src.services.ss_address_audit import book_entry
    e = book_entry(row)
    address = " ".join(str(row.get(k) or "").strip() for k in ("baseAddress", "detailAddress")).strip()
    return {"id": e["id"], "name": e["name"], "address": (address or str(row.get("address") or "").strip())[:120],
            "overseas": bool(e["overseas"]), "type": str(row.get("addressType") or "").strip().upper()}


def _only(rows: list, kind: str) -> str:
    """그 용도로 등록된 주소가 **하나뿐일 때만** 미리 고른다 — 여럿이면 사람이 고른다."""
    hit = [r["id"] for r in rows if r["type"] == kind]
    return hit[0] if len(hit) == 1 else ""


def fetch(*, expected_client_id=None) -> dict:
    """`{ok, rows: [{id, name, address, overseas, type}], ship, ret}` · 실패면 `{ok: False, reason}`.

    반드시 그 셀러의 자격 컨텍스트(`seller_market_env`) 안에서 부른다."""
    from src.services.ss_address_audit import _err
    from src.uploaders.naver_uploader import NaverSmartStoreUploader
    from .smartstore_routing import own_key_why
    up = NaverSmartStoreUploader()
    if expected_client_id is not None and expected_client_id != up.client_id:
        return {"ok": False, "reason": "연결된 가게가 바뀌었어요. 새로고침한 뒤 다시 확인해 주세요."}
    if not (up.client_id and up.client_secret):
        return {"ok": False, "reason": "Client ID와 Client Secret을 먼저 저장해 주세요."}
    incomplete = {"ok": False, "reason": "주소록 전체를 확인하지 못했어요. 스마트스토어센터에서 주소록 번호를 확인해 주세요."}
    rows, seen = [], set()
    total = None
    for page in range(1, _MAX_PAGES + 1):
        res = up._api_request("GET", PATH.format(page=page))
        if not isinstance(res, dict):
            return incomplete
        err = _err(res)
        if err:
            return {"ok": False, "reason": own_key_why(err)}
        got = res.get("addressBooks")
        if not isinstance(got, list) or len(got) > 100:
            return incomplete
        current = res.get("page", page)
        if type(current) is not int or current != page:
            return incomplete
        # Naver uses 1-based page / totalPage and 100 rows per page.
        if "totalPage" in res:
            count = res["totalPage"]
            if type(count) is not int or not 0 <= count <= _MAX_PAGES:
                return incomplete
            if page == 1:
                total = count
            if total != count or (count < page and (page != 1 or got)):
                return incomplete
            if (page < count and len(got) != 100) or (page > 1 and not got):
                return incomplete
        elif total is not None:
            return incomplete
        for row in got:
            if not isinstance(row, dict):
                return incomplete
            bid = str(row.get("addressBookNo", ""))
            if not bid.isascii() or not bid.isdigit() or bid.startswith("0") or bid in seen:
                return incomplete
            if not isinstance(row.get("addressType"), str) or not row["addressType"].strip():
                return incomplete
            seen.add(bid)
            rows.append(_entry(row))
        if (total is not None and page >= total) or len(got) < 100:
            break
    else:
        # Five full pages without a declared last page cannot prove uniqueness.
        return incomplete
    if not rows:
        return {"ok": False, "reason": "스마트스토어 주소록이 비어 있어요 — 스마트스토어센터에서 출고지와 반품지를 먼저 등록해 주세요."}
    return {"ok": True, "rows": rows, "ship": _only(rows, SHIP_TYPE), "ret": _only(rows, RETURN_TYPE)}
