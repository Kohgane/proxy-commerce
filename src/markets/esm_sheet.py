"""지마켓 · 옥션(ESM PLUS) 등록 시트 — 셀러가 ESM PLUS 화면에 **직접 넣을 값**을 상품 하나에 대해 모으고 점검한다.

이 모듈은 마켓에 아무것도 보내지 않는다(API 클라이언트가 아니다). 값과 점검 결과만 만든다.

점검 규칙은 ESM 공식 문서(상품 등록)에서 확인된 것만 적는다.
- 판매가: 10원 이상 10억 원 미만, 10원 단위.
- 재고 수량: 1 ~ 99,999 (0은 넣을 수 없다).
- 대표 이미지: 600×600 이상, 2MB 이하.
- 상세 설명 HTML: iframe · script · max-width 를 쓸 수 없다.

정직 규칙
- 상품 자료에 **실린 값만** 점검한다. 모르는 값(재고 · 이미지 크기 · 용량)은 「확인 필요」다 — 통과라고 하지 않는다.
- 판매수수료율은 여기 적지 않는다. 수수료율을 모르면 시트는 「보류」이고(`ready`가 False), 판매가 줄에
  `FEE_WARNING`이 붙는다. 다른 마켓의 수수료율로 대신 계산하지 않는다.
- 판매가는 **손해 검사(판매가 관문)를 지난 값**만 받는다(`price_krw`). 이 모듈이 판매가를 새로 만들지 않는다 —
  10원 단위 올림만 한다(올림은 판매가를 낮추지 않는다).
- 옵션마다 판매가가 다르면(`options`) 판매가 줄은 「통과」가 아니라 「확인 필요」이고, 옵션별 판매가 줄이 따로 나온다 —
  판매가 한 값을 모든 옵션에 넣으면 비싼 옵션이 손해로 팔린다.
- 준비한 뒤 수수료율 · 환율 · 원가가 바뀌어 그 판매가가 더는 손해 검사를 지나지 못하면(`stale`) 판매가를 보이지 않고
  「다시 준비」라고 말한다.
- 재고 수량과 이미지 크기 · 용량은 지금 상품 자료에 실리지 않는다. 그 두 줄은 실제 상품에서 늘 「확인 필요」이고,
  그래서 `ready`도 실제 상품에서는 True가 되지 않는다(시트는 「복사해 넣을 값」이지 「등록해도 된다」는 판정이 아니다).

문장은 한국어 원문(자리표시 `{이름}`)으로 돌려준다. 화면이 그 문장을 사전 열쇠로 써서 옮긴다.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Optional, Tuple

from src.markets import sheet_common as C

#: 이 시트를 쓰는 마켓(등록부 코드). ESM PLUS 한 화면에서 두 사이트를 함께 등록한다.
MARKETS: Tuple[str, ...] = ("gmarket", "auction")

#: 셀러가 직접 등록하는 화면 — 공식 ESM PLUS 주소만.
ESM_PLUS_URL = "https://www.esmplus.com"

#: 시트 맨 위에 늘 붙는 말 — 시트는 등록이 아니다.
NOT_UPLOADED = "아직 올라가지 않았습니다 — ESM PLUS에서 직접 등록"
# 점검 결과의 모양 · 판매가 줄에 붙는 말은 시트 공통(`sheet_common`)이다 — 여기서는 같은 이름으로 다시 내보낸다.
FEE_WARNING = C.FEE_WARNING
STALE_PRICE = C.STALE_PRICE
OPTION_PRICES_DIFFER = C.OPTION_PRICES_DIFFER
PASS, FAIL, UNKNOWN = C.PASS, C.FAIL, C.UNKNOWN
STATUS_WORDS: Dict[str, str] = C.STATUS_WORDS

#: 화면이 이 시트에 붙이는 말(한국어 원문 — 화면이 사전을 지나 옮긴다).
VALUES_TITLE = "ESM PLUS에 넣을 값"
OPEN_LABEL = "ESM PLUS 열기 (새 탭)"
RULES: Tuple[str, ...] = (
    "판매가는 10원 이상 10억 원 미만, 10원 단위예요.",
    "재고 수량은 1~99,999예요. 0은 넣을 수 없어요.",
    "대표 이미지는 600×600 이상, 2MB 이하예요.",
    "상세 설명에는 iframe · script · max-width를 쓸 수 없어요.",
)
BY_HAND_NOTE = "재고 수량과 이미지 크기 · 용량은 상품 자료에 실려 있지 않아서 여기서 점검하지 못했어요. 그 두 규칙은 ESM PLUS에 넣을 때 직접 확인해 주세요."
#: 마켓 화면에서 「등록 시트 보기」 아래에 붙는 설명.
SHEET_WHY = ("등록 시트는 마켓 판매자 화면에 복사해 넣을 값을 모은 것이에요. 판매가 형식과 상세 설명은 점검하고, "
             "재고 수량과 이미지 크기 · 용량은 직접 확인해야 해요. 시트를 열어도 마켓에는 아무것도 보내지 않아요.")

PRICE_MIN = 10
PRICE_BELOW = 1_000_000_000          # 10억 원 **미만**
PRICE_UNIT = 10
STOCK_MIN = 1
STOCK_MAX = 99_999
IMAGE_MIN_SIDE = 600
#: 2MB — 십진(2,000,000바이트)으로 잰다. 이진(2,097,152)보다 좁아서, 여기서 통과한 파일이 마켓에서 넘치지 않는다.
IMAGE_MAX_BYTES = 2_000_000

_BANNED_HTML: Tuple[Tuple[str, "re.Pattern[str]"], ...] = (
    ("iframe", re.compile(r"<\s*iframe\b", re.I)),
    ("script", re.compile(r"<\s*script\b", re.I)),
    ("max-width", re.compile(r"max-width", re.I)),
)


_check = C.check
_whole = C.whole
ceil_to_unit = C.ceil_to_unit
option_prices = C.option_prices
_main_image = C.main_image
_image_meta = C.image_meta


def check_price(value: Any) -> Dict[str, Any]:
    """판매가 — 10원 이상 10억 원 미만, 10원 단위. 값이 없으면 「확인 필요」."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return _check("price", UNKNOWN, "확인 필요 — 판매가가 아직 없어요.")
    n = _whole(value)
    if n is None:
        return _check("price", FAIL, "판매가는 원 단위 정수여야 해요.")
    if n < PRICE_MIN:
        return _check("price", FAIL, "판매가가 10원보다 낮아요. 10원 이상으로 넣어 주세요.")
    if n >= PRICE_BELOW:
        return _check("price", FAIL, "판매가는 10억 원 미만이어야 해요.")
    if n % PRICE_UNIT:
        return _check("price", FAIL, "10원 단위가 아니에요. ESM PLUS는 10원 단위만 받아요.")
    return _check("price", PASS, "10원 이상 10억 원 미만 · 10원 단위예요.")


def check_stock(value: Any) -> Dict[str, Any]:
    """재고 수량 — 1 ~ 99,999. 0은 넣을 수 없다. 상품 자료에 값이 없으면 「확인 필요」."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return _check("stock", UNKNOWN,
                      "확인 필요 — 상품 자료에 재고 수량이 없어요. 1~99,999 사이로 직접 정해 넣어 주세요(0은 넣을 수 없어요).")
    n = _whole(value)
    if n is None:
        return _check("stock", FAIL, "재고 수량은 정수여야 해요.")
    if n == 0:
        return _check("stock", FAIL, "재고 0은 넣을 수 없어요. 1~99,999 사이로 넣어 주세요.")
    if n < STOCK_MIN or n > STOCK_MAX:
        return _check("stock", FAIL, "재고 수량은 1~99,999 사이여야 해요.")
    return _check("stock", PASS, "1~99,999 사이예요.")


def check_main_image(url: Any, meta: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """대표 이미지 — 600×600 이상, 2MB 이하. `meta`(`width` · `height` · `bytes`)에 **실린 값만** 본다.

    하나라도 규칙을 어기면 「고쳐야 해요」. 어긴 것이 없어도 모르는 값이 하나라도 있으면 「확인 필요」(통과라고 하지 않는다)."""
    if not str(url or "").strip():
        return _check("main_image", FAIL, "대표 이미지가 없어요.")
    meta = meta if isinstance(meta, Mapping) else {}
    w, h, size = _whole(meta.get("width")), _whole(meta.get("height")), _whole(meta.get("bytes"))
    w = w if (w is not None and w > 0) else None
    h = h if (h is not None and h > 0) else None
    size = size if (size is not None and size > 0) else None
    if w is not None and h is not None and (w < IMAGE_MIN_SIDE or h < IMAGE_MIN_SIDE):
        return _check("main_image", FAIL, "이미지가 {w}×{h}예요. 600×600 이상이어야 해요.", w=w, h=h)
    if size is not None and size > IMAGE_MAX_BYTES:
        return _check("main_image", FAIL, "이미지 파일이 2MB를 넘어요. 2MB 이하로 줄여 주세요.")
    if w is None or h is None:
        if size is not None:
            return _check("main_image", UNKNOWN, "확인 필요 — 용량은 2MB 이하예요. 크기(600×600 이상)는 알 수 없어 직접 확인해 주세요.")
        return _check("main_image", UNKNOWN,
                      "확인 필요 — 이미지 크기와 용량을 알 수 없어요. 600×600 이상 · 2MB 이하인지 직접 확인해 주세요.")
    if size is None:
        return _check("main_image", UNKNOWN, "확인 필요 — 크기는 {w}×{h}로 맞아요. 용량(2MB 이하)은 알 수 없어 직접 확인해 주세요.",
                      w=w, h=h)
    return _check("main_image", PASS, "{w}×{h} · 2MB 이하예요.", w=w, h=h)


def banned_in_html(html: Any) -> List[str]:
    """상세 설명에서 찾은 금지 요소 이름(`iframe` · `script` · `max-width`)."""
    text = str(html or "")
    return [name for name, pat in _BANNED_HTML if pat.search(text)]


def check_detail_html(html: Any) -> Dict[str, Any]:
    """상세 설명 — iframe · script · max-width 금지. 비어 있으면 「확인 필요」."""
    if not str(html or "").strip():
        return _check("detail_html", UNKNOWN, "확인 필요 — 상세 설명이 비어 있어요. ESM PLUS에서 직접 채워 주세요.")
    found = banned_in_html(html)
    if found:
        return _check("detail_html", FAIL, "상세 설명에 {found}이(가) 있어요. ESM PLUS는 받지 않으니 빼 주세요.",
                      found=" · ".join(found))
    return _check("detail_html", PASS, "iframe · script · max-width가 없어요.")


_OPTION_PRICE_FAIL = "옵션 「{label}」의 판매가가 규칙에 맞지 않아요(10원 이상 10억 원 미만 · 10원 단위)."


def build(product: Optional[Mapping[str, Any]], market: str, *, price_krw: Any = None, fee_known: bool = False,
          options: Any = None, stale: bool = False, prepared_at: str = "") -> Dict[str, Any]:
    """상품 하나의 등록 시트.

    - `price_krw` : 판매가 관문(손해 검사)을 지난 원화 판매가. 없으면 None — 시트는 판매가를 만들지 않는다.
    - `options`   : 옵션별 판매가 `[{label, sell_krw}]`(옵션마다 제 원가로 손해 검사를 지난 값). 값이 서로 다르면
      판매가 줄은 「확인 필요」이고 옵션별 판매가 줄이 나온다.
    - `stale`     : 준비해 둔 판매가가 **지금은** 손해 검사를 지나지 못한다. 판매가와 옵션별 판매가를 보이지 않는다.
    - `prepared_at` : 판매가를 준비한 시각(화면에 그대로 보일 글자). 판매가 줄에 붙는다.
    - `fee_known` : 그 마켓의 판매수수료율이 정해져 있는가. False면 `hold="fee_unknown"`, `ready=False`,
      판매가 줄에 `FEE_WARNING`.
    - `ready`는 「셀러가 그대로 넣어도 되는가」의 자동 판단이다 — 수수료율을 알고, 모든 점검이 통과일 때만 True.
      True여도 `not_uploaded`는 늘 True다(시트는 등록이 아니다).
    """
    code = str(market or "").strip().lower()
    if code not in MARKETS:
        raise KeyError(market)
    pd: Mapping[str, Any] = product if isinstance(product, Mapping) else {}
    title = str(pd.get("title_ko") or pd.get("title") or "").strip()
    stale = bool(stale)
    image = _main_image(pd)
    stock = pd.get("stock")
    detail = str(pd.get("description_html") or "").strip() or str(pd.get("description_ko") or pd.get("description") or "").strip()
    price_rows, differ = C.price_rows(price_krw, options, stale=stale, prepared_at=prepared_at, fee_known=bool(fee_known),
                                      check_price=check_price, option_fail_text=_OPTION_PRICE_FAIL)

    rows: List[Dict[str, Any]] = [
        {"key": "title", "label": "상품명", "value": title, "multiline": False, "notes": [],
         "check": None if title else _check("title", FAIL, "상품명이 비어 있어요.")},
        *price_rows,
        {"key": "stock", "label": "재고 수량", "value": "" if _whole(stock) is None else str(_whole(stock)),
         "multiline": False, "notes": [], "check": check_stock(stock)},
        {"key": "main_image", "label": "대표 이미지 주소", "value": image, "multiline": False, "notes": [],
         "check": check_main_image(image, _image_meta(pd, image))},
        {"key": "detail_html", "label": "상세 설명", "value": detail, "multiline": True, "notes": [],
         "check": check_detail_html(detail)},
    ]
    counts = C.count_checks(rows)
    hold = C.hold_code(bool(fee_known), stale)
    #: 상품 자료에 값이 실리지 않아 자동으로 점검하지 못한 줄(재고 · 이미지) — 화면이 「직접 확인」이라고 말한다.
    by_hand = [r["key"] for r in rows if r["key"] in ("stock", "main_image") and r["check"]["status"] == UNKNOWN]
    return {
        "market": code, "not_uploaded": True, "banner": NOT_UPLOADED, "manual_url": ESM_PLUS_URL,
        "fee_known": bool(fee_known), "fee_warning": "" if fee_known else FEE_WARNING, "hold": hold,
        "stale": stale, "options_differ": differ, "check_by_hand": by_hand,
        "ready": bool(fee_known) and not stale and counts[FAIL] == 0 and counts[UNKNOWN] == 0,
        "rows": rows, "counts": counts,
    }
