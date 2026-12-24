"""등록 시트 공통 — 자동 등록이 안 되는 마켓의 시트(`esm_sheet` · `talkstore_sheet`)가 함께 쓰는 조각.

마켓마다 다른 것(한도 · 규칙 문장 · 줄 구성)은 각 시트 모듈에 있다. 여기에는 마켓과 무관한 것만 둔다:
점검 결과의 모양, 값 읽기, 10원 단위 올림, 대표 이미지 찾기, 그리고 **판매가 줄**(손해 검사를 지난 값만 · 옵션별 판매가 ·
다시 준비 · 수수료율 미정)을 만드는 식. 판매가 줄은 손해를 막는 자리라 마켓마다 따로 적지 않는다.

이 모듈은 마켓에 아무것도 보내지 않고, 판매가를 새로 만들지 않는다.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

PASS, FAIL, UNKNOWN = "pass", "fail", "unknown"
#: 점검 결과 낱말(배지).
STATUS_WORDS: Dict[str, str] = {PASS: "통과", FAIL: "고쳐야 해요", UNKNOWN: "확인 필요"}

#: 판매수수료율을 모를 때 판매가 줄에 붙는 말.
FEE_WARNING = "수수료율 미정 — 판매가를 확정하기 전에 수수료를 확인하세요"
#: 준비해 둔 판매가가 지금은 손해 검사를 지나지 못할 때 판매가 줄에 붙는 말.
STALE_PRICE = "다시 준비해 주세요 — 준비한 뒤 수수료율 · 환율 · 원가가 바뀌어, 준비해 둔 판매가가 지금은 손해 검사를 지나지 못해요."
#: 옵션마다 판매가가 다를 때 판매가 줄에 붙는 말.
OPTION_PRICES_DIFFER = ("확인 필요 — 옵션마다 판매가가 달라요. 이 값은 가장 싼 옵션의 판매가예요. "
                        "이 값 하나를 모든 옵션에 넣으면 비싼 옵션은 손해로 팔려요. 아래 옵션별 판매가대로 넣어 주세요.")

PRICE_UNIT = 10


def check(rule: str, status: str, text: str, **params: Any) -> Dict[str, Any]:
    return {"rule": rule, "status": status, "word": STATUS_WORDS[status], "text": text, "params": params}


def whole(value: Any) -> Optional[int]:
    """정수로 읽히는 값만 정수로. 불리언 · 소수 · 글자는 None(지어내지 않는다)."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value == int(value) else None
    s = str(value).strip().replace(",", "")
    return int(s) if re.fullmatch(r"-?\d+", s) else None


def positive(value: Any) -> Optional[int]:
    """0보다 큰 정수로 읽히는 값만. 그 밖은 None(모르는 값이다)."""
    n = whole(value)
    return n if (n is not None and n > 0) else None


def is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def ceil_to_unit(price: int) -> int:
    """10원 단위로 **올림**. 올림은 판매가를 낮추지 않으므로 손해 검사를 지난 값이 손해로 바뀌지 않는다."""
    return -(-int(price) // PRICE_UNIT) * PRICE_UNIT


def main_image(product: Mapping[str, Any]) -> str:
    for key in ("thumbnail",):
        if str(product.get(key) or "").strip():
            return str(product[key]).strip()
    for key in ("images_effective", "images"):
        urls = product.get(key)
        if isinstance(urls, (list, tuple)):
            for u in urls:
                if isinstance(u, str) and u.strip():
                    return u.strip()
    return ""


def image_meta(product: Mapping[str, Any], url: str) -> Mapping[str, Any]:
    """상품 자료에 실린 대표 이미지 크기 · 용량(있을 때만). 없으면 빈 값 — 재러 나가지 않는다."""
    meta = product.get("main_image_meta")
    if isinstance(meta, Mapping):
        return meta
    table = product.get("image_meta")
    if isinstance(table, Mapping) and isinstance(table.get(url), Mapping):
        return table[url]
    return {}


def option_prices(options: Any) -> List[Dict[str, Any]]:
    """옵션별 판매가(손해 검사를 지난 값) → `[{label, price}]`. 이름과 양수 판매가가 있는 줄만, 10원 단위 올림."""
    out: List[Dict[str, Any]] = []
    for o in options if isinstance(options, (list, tuple)) else ():
        if not isinstance(o, Mapping):
            continue
        label, n = str(o.get("label") or "").strip(), whole(o.get("sell_krw"))
        if label and n is not None and n > 0:
            out.append({"label": label, "price": ceil_to_unit(n)})
    return out


def _options_row(opts: List[Dict[str, Any]], check_price: Callable[[Any], Dict[str, Any]], fail_text: str) -> Dict[str, Any]:
    bad = [o["label"] for o in opts if check_price(o["price"])["status"] != PASS]
    if bad:
        result = check("option_prices", FAIL, fail_text, label=bad[0])
    else:
        result = check("option_prices", PASS, "옵션 {count}개 모두 손해 검사를 지난 값이에요 · 10원 단위예요.", count=len(opts))
    return {"key": "option_prices", "label": "옵션별 판매가", "multiline": True, "notes": [], "check": result,
            "value": "\n".join(f"{o['label']}\t{o['price']}" for o in opts), "options": opts}


def price_rows(price_krw: Any, options: Any, *, stale: bool, prepared_at: str, fee_known: bool,
               check_price: Callable[[Any], Dict[str, Any]], option_fail_text: str) -> Tuple[List[Dict[str, Any]], bool]:
    """판매가 줄(과, 옵션마다 값이 다르면 옵션별 판매가 줄) → `(줄들, 옵션마다 다른가)`.

    - `price_krw`는 판매가 관문(손해 검사)을 지난 값이다. 여기서는 10원 단위 올림만 한다.
    - `stale`이면 판매가도 옵션별 판매가도 보이지 않는다.
    - 옵션마다 값이 다르면 판매가 줄은 가장 싼 옵션의 값이고 「통과」가 아니라 「확인 필요」다.
    - `check_price` · `option_fail_text`는 마켓의 판매가 규칙(한도가 마켓마다 다르다).
    """
    stale = bool(stale)
    opts = [] if stale else option_prices(options)
    differ = len({o["price"] for o in opts}) > 1
    raw_price = None if stale else whole(price_krw)
    if differ:
        raw_price = min(o["price"] for o in opts)                # 판매가 줄 = 가장 싼 옵션(「통과」라고 하지 않는다)
    price = ceil_to_unit(raw_price) if (raw_price is not None and raw_price > 0) else None

    price_check = check_price(price)
    if stale:
        price_check = check("price", UNKNOWN, STALE_PRICE)
    elif differ and price_check["status"] == PASS:
        price_check = check("price", UNKNOWN, OPTION_PRICES_DIFFER)
    price_row: Dict[str, Any] = {"key": "price", "label": "판매가", "value": "" if price is None else str(price),
                                 "amount": price, "multiline": False, "check": price_check, "notes": []}
    if price is not None and raw_price != price:
        price_row["notes"].append({"text": "준비한 판매가 {raw}원을 10원 단위로 올렸어요.", "params": {"raw": f"{raw_price:,}"}})
    if price is not None and len(opts) > 1 and not differ:
        price_row["notes"].append({"text": "옵션 {count}개의 판매가가 모두 같아요.", "params": {"count": len(opts)}})
    if price is not None and str(prepared_at or "").strip():
        price_row["notes"].append({"text": "{when}에 준비한 값이에요. 이 화면을 열 때 지금 수수료율 · 환율 · 원가로 다시 확인했어요.",
                                   "params": {"when": str(prepared_at).strip()}})
    if price is None and fee_known and not stale:
        price_row["notes"].append({"text": "「준비하기」에서 손해 검사를 지난 판매가만 여기에 보여요.", "params": {}})
    if not fee_known:
        price_row["warning"] = FEE_WARNING
    rows = [price_row]
    if differ:
        rows.append(_options_row(opts, check_price, option_fail_text))
    return rows, differ


def count_checks(rows: List[Dict[str, Any]]) -> Dict[str, int]:
    counts = {PASS: 0, FAIL: 0, UNKNOWN: 0}
    for row in rows:
        if row["check"] is not None:
            counts[row["check"]["status"]] += 1
    return counts


def hold_code(fee_known: bool, stale: bool) -> str:
    """시트가 보류인 까닭 — 수수료율을 모른다(`fee_unknown`)가 먼저, 다음이 다시 준비(`stale_price`). 아니면 빈 글자."""
    return "fee_unknown" if not fee_known else ("stale_price" if stale else "")
