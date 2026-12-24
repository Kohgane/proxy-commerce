"""카카오 톡스토어 등록 시트 — 셀러가 톡스토어 판매자센터에 **직접 넣을 값**을 상품 하나에 대해 모으고 점검한다.

이 모듈은 카카오에 아무것도 보내지 않는다(API 클라이언트가 아니다). 값과 점검 결과만 만든다.

점검 규칙은 카카오 공식 문서에서 확인된 것만 적는다. 그 문서는 **카카오 쇼핑 API의 요청 문서**다 — 판매자센터 화면이
같은 기준을 쓰는지는 확인하지 못했다. 그래서 화면에는 「카카오 쇼핑 API 문서 기준」이라고 출처를 적고, 판매자센터의 기준이라고 하지 않는다.
- 상품명: 70자 이하.
- 판매가: 1억 원 미만, 10원 단위.
- 이미지: jpg 또는 png, 10MB 이하, 1:1 또는 3:4 비율, 375px 이상.
- 필수 항목: 원산지 · 이미지 · 상품정보제공고시 · 배송 정보 · 옵션.

정직 규칙
- 상품 자료에 **실린 값만** 점검한다. 모르는 값은 「확인 필요」다 — 통과라고 하지 않는다.
  이미지 형식 · 용량 · 크기는 지금 상품 자료에 실리지 않고, 원산지 · 고시 · 배송 · 옵션 항목의 입력 형식은 확인하지 못했다.
  그래서 그 줄들은 늘 「확인 필요」이고 `ready`도 True가 되지 않는다(시트는 「복사해 넣을 값」이지 「등록해도 된다」는 판정이 아니다).
- 카테고리 표는 두지 않는다 — 2026-12-30에 카테고리가 개편된다. 셀러가 판매자센터에서 직접 고른다.
- 수수료는 **구조만** 공식 확인됐다(기본수수료 + 노출수수료, 톡딜은 따로). 요율 숫자는 여기 적지 않는다.
  수수료율을 모르면 시트는 「보류」이고 판매가 줄에 경고가 붙는다 — 다른 마켓의 수수료율로 대신 계산하지 않는다.
- 판매가 줄은 시트 공통(`sheet_common.price_rows`)이다: 손해 검사를 지난 값만, 옵션마다 값이 다르면 옵션별 판매가,
  준비한 뒤 조건이 바뀌면 값을 감추고 「다시 준비」.
- 이미지 비율 「3:4」는 가로:세로로 읽는다. 가로로 긴 4:3과, 한 변만 375px에 못 미치는 경우는 기준을 단정하지 않고 「확인 필요」다.
- 「고쳐야 해요」는 **분명히 어긴 것**에만 쓴다. 문서가 정하지 않은 엄격함을 지어내지 않는다: 반올림된 3:4(1000×1333)처럼 비율이
  거의 맞는 것, 10MB를 십진으로 재면 넘고 이진으로 재면 안 넘는 용량은 「확인 필요」다.
- 수수료율이 정해져 있을 때 손해 검사는 운영자가 넣은 **한 값**으로만 한다. 그 값이 기본수수료 + 노출수수료를 합친 값이어야 하고
  톡딜은 맡지 않는다는 말을 판매가 줄에 붙인다(`_fee_note`) — 「통과」가 무엇을 확인한 것인지 셀러가 알게.

문장은 한국어 원문(자리표시 `{이름}`)으로 돌려준다. 화면이 그 문장을 사전 열쇠로 써서 옮긴다.
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Tuple

from src.markets import sheet_common as C

#: 이 시트를 쓰는 마켓(등록부 코드).
MARKETS: Tuple[str, ...] = ("talkstore",)

#: 셀러가 직접 등록하는 화면 — 이 주소만 쓴다(옛 판매자센터 주소는 2027-01-01부터 막힌다).
SELLER_CENTER_URL = "https://shopping-seller.kakao.com"

#: 시트 맨 위에 늘 붙는 말 — 시트는 등록이 아니다.
NOT_UPLOADED = "아직 올라가지 않았습니다 — 톡스토어 판매자센터에서 직접 등록"
FEE_WARNING = C.FEE_WARNING
PASS, FAIL, UNKNOWN = C.PASS, C.FAIL, C.UNKNOWN
STATUS_WORDS: Dict[str, str] = C.STATUS_WORDS
ceil_to_unit = C.ceil_to_unit

#: 화면이 이 시트에 붙이는 말(한국어 원문 — 화면이 사전을 지나 옮긴다).
VALUES_TITLE = "톡스토어 판매자센터에 넣을 값"
OPEN_LABEL = "톡스토어 판매자센터 열기 (새 탭)"
RULES: Tuple[str, ...] = (
    "아래 기준은 카카오 쇼핑 API 문서에서 확인한 것이에요. 판매자센터 화면의 기준이 같은지는 확인 필요예요.",
    "상품명은 70자 이하예요.",
    "판매가는 1억 원 미만, 10원 단위예요.",
    "이미지는 jpg 또는 png, 10MB 이하, 1:1 또는 3:4 비율, 375px 이상이에요.",
    "카카오 쇼핑 API 문서에는 원산지 · 이미지 · 상품정보제공고시 · 배송 정보 · 옵션이 필수 항목으로 적혀 있어요.",
)
BY_HAND_NOTE = ("이미지 조건과 원산지 · 상품정보제공고시 · 배송 정보 · 옵션 · 카테고리 · 수수료는 상품 자료로 점검하지 못했어요. "
                "톡스토어 판매자센터에 넣을 때 직접 확인해 주세요.")
#: 마켓 화면에서 「등록 시트 보기」 아래에 붙는 설명.
SHEET_WHY = ("등록 시트는 톡스토어 판매자센터에 복사해 넣을 값을 모은 것이에요. 상품명 길이와 판매가 형식은 점검하고, "
             "이미지 조건과 필수 항목은 직접 확인해야 해요. 시트를 열어도 마켓에는 아무것도 보내지 않아요.")

#: 카테고리 줄 — 표를 두지 않는다.
CATEGORY_LINE = "2026-12-30 카테고리 개편 뒤 판매자센터에서 직접 고르세요"
#: 수수료 줄 — 구조만(숫자 없음).
FEE_LINE = ("확인 필요 — 수수료는 기본수수료 + 노출수수료이고, 톡딜 수수료는 따로예요. 요율은 여기 적지 않아요. "
            "카카오의 공식 안내에서 직접 확인해 주세요.")

NAME_MAX = 70
PRICE_BELOW = 100_000_000            # 1억 원 **미만**
PRICE_UNIT = C.PRICE_UNIT
IMAGE_MIN_SIDE = 375
#: 10MB — 「통과」는 십진(10,000,000바이트) 이하일 때만 말한다(이진보다 좁아서, 여기서 통과한 파일이 마켓에서 넘치지 않는다).
IMAGE_MAX_BYTES = 10_000_000
#: 「고쳐야 해요」는 이진(10MiB)으로 재도 넘을 때만 말한다. 그 사이는 문서가 어느 쪽인지 정하지 않아 「확인 필요」다.
IMAGE_FAIL_BYTES = 10 * 1024 * 1024
#: 비율이 「거의 맞다」고 보는 폭(1%) — 반올림된 크기(1000×1333)를 「고쳐야 해요」라고 하지 않으려는 것이다. 이 안은 「확인 필요」다.
RATIO_NEAR_PCT = 1
IMAGE_FORMATS: Tuple[str, ...] = ("jpg", "jpeg", "png")

_IMAGE_UNKNOWN = ("확인 필요 — 상품 자료로는 이미지 조건을 다 확인하지 못해요. "
                  "jpg 또는 png · 10MB 이하 · 1:1 또는 3:4 비율 · 375px 이상인지 직접 확인해 주세요.")
_BLOCK_UNKNOWN = "확인 필요 — 카카오 쇼핑 API 문서 기준으로 필수 항목이에요. 상품 자료로는 점검하지 못해요. 판매자센터에서 직접 확인해 주세요."
#: 옵션이 없는 상품의 옵션 줄 — 「필수」라고 하지 않는다(옵션 없는 상품에 판매자센터가 무엇을 요구하는지 확인하지 못했다).
_OPTION_NONE = "확인 필요 — 상품 자료에 옵션이 없어요. 옵션이 없는 상품을 판매자센터에서 어떻게 넣는지는 확인하지 못했어요. 등록할 때 직접 확인해 주세요."
#: 수수료율이 정해져 있을 때 판매가 줄에 붙는 말 — 손해 검사가 본 것은 그 한 값뿐이다.
_FEE_NOTE = ("손해 검사는 운영자가 정한 수수료율 {pct}% 한 값으로 했어요. 그 값은 기본수수료와 노출수수료를 합친 값이어야 하고, "
             "톡딜 수수료는 들어 있지 않아요.")
_FEE_NOTE_NO_PCT = ("손해 검사는 운영자가 정한 수수료율 한 값으로 했어요. 그 값은 기본수수료와 노출수수료를 합친 값이어야 하고, "
                    "톡딜 수수료는 들어 있지 않아요.")
_OPTION_PRICE_FAIL = "옵션 「{label}」의 판매가가 규칙에 맞지 않아요(1억 원 미만 · 10원 단위)."

#: 필수 항목 가운데 상품 자료로 점검하지 못하는 것 (줄 이름, 표시 이름). 이미지는 제 줄이 따로 있다.
REQUIRED_BLOCKS: Tuple[Tuple[str, str], ...] = (
    ("notice", "상품정보제공고시"), ("delivery", "배송 정보"), ("option", "옵션"),
)


def check_name(value: Any) -> Dict[str, Any]:
    """상품명 — 70자 이하. 비어 있으면 「고쳐야 해요」."""
    name = str(value or "").strip()
    if not name:
        return C.check("title", FAIL, "상품명이 비어 있어요.")
    if len(name) > NAME_MAX:
        return C.check("title", FAIL, "상품명이 {count}자예요. 70자 이하로 줄여 주세요.", count=len(name))
    return C.check("title", PASS, "{count}자 · 70자 이하예요.", count=len(name))


def check_price(value: Any) -> Dict[str, Any]:
    """판매가 — 1억 원 미만, 10원 단위. 값이 없으면 「확인 필요」."""
    if C.is_blank(value):
        return C.check("price", UNKNOWN, "확인 필요 — 판매가가 아직 없어요.")
    n = C.whole(value)
    if n is None:
        return C.check("price", FAIL, "판매가는 원 단위 정수여야 해요.")
    if n <= 0:
        return C.check("price", FAIL, "판매가는 0원보다 커야 해요.")
    if n >= PRICE_BELOW:
        return C.check("price", FAIL, "판매가는 1억 원 미만이어야 해요.")
    if n % PRICE_UNIT:
        return C.check("price", FAIL, "10원 단위가 아니에요. 톡스토어는 10원 단위만 받아요.")
    return C.check("price", PASS, "1억 원 미만 · 10원 단위예요.")


def _format(meta: Mapping[str, Any]) -> str:
    """상품 자료에 실린 이미지 형식(`format` 또는 `mime`) → `jpg` · `png` 같은 낱말. 없으면 빈 글자(주소의 확장자로 짐작하지 않는다)."""
    raw = str(meta.get("format") or meta.get("mime") or "").strip().lower()
    return raw.rsplit("/", 1)[-1].lstrip(".")


def _near(w: int, h: int, rw: int, rh: int) -> bool:
    """`w:h`가 `rw:rh`에서 `RATIO_NEAR_PCT`% 안쪽인가(정수 셈 — 반올림 오차가 없다)."""
    return abs(w * rh - h * rw) * 100 <= h * rw * RATIO_NEAR_PCT


def _fee_note() -> Dict[str, Any]:
    """판매가 줄에 붙는 수수료 말. 요율은 운영자가 넣은 값을 그대로 읽어 보인다(여기서 정하지 않는다) — 못 읽으면 숫자 없이."""
    from src.markets import fees
    pct, _why = fees.commission(MARKETS[0])
    if pct is None:
        return {"text": _FEE_NOTE_NO_PCT, "params": {}}
    return {"text": _FEE_NOTE, "params": {"pct": format(pct.normalize(), "f")}}


def check_image(url: Any, meta: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """대표 이미지 — jpg/png · 10MB 이하 · 1:1 또는 3:4 · 375px 이상. `meta`(`format` · `bytes` · `width` · `height`)에 **실린 값만** 본다.

    하나라도 규칙을 분명히 어기면 「고쳐야 해요」. 어긴 것이 없어도 모르는 값이 하나라도 있으면 「확인 필요」."""
    if not str(url or "").strip():
        return C.check("main_image", FAIL, "이미지가 없어요. 카카오 쇼핑 API 문서 기준으로 이미지는 필수예요.")
    meta = meta if isinstance(meta, Mapping) else {}
    fmt, size = _format(meta), C.positive(meta.get("bytes"))
    w, h = C.positive(meta.get("width")), C.positive(meta.get("height"))
    if fmt and fmt not in IMAGE_FORMATS:
        return C.check("main_image", FAIL, "이미지 형식이 {fmt}예요. jpg 또는 png만 받아요.", fmt=fmt)
    if size is not None and size > IMAGE_FAIL_BYTES:
        return C.check("main_image", FAIL, "이미지 파일이 10MB를 넘어요. 10MB 이하로 줄여 주세요.")
    # 십진 10MB는 넘고 이진 10MB는 안 넘는 용량 — 어느 쪽으로 재는지 문서가 정하지 않았다.
    unsure = not fmt or size is None or w is None or h is None or size > IMAGE_MAX_BYTES
    if w is not None and h is not None:
        if w < IMAGE_MIN_SIDE and h < IMAGE_MIN_SIDE:
            return C.check("main_image", FAIL, "이미지가 {w}×{h}예요. 375px 이상이어야 해요.", w=w, h=h)
        exact = w == h or w * 4 == h * 3
        if not exact:
            if not (_near(w, h, 1, 1) or _near(w, h, 3, 4) or _near(w, h, 4, 3)):
                return C.check("main_image", FAIL, "이미지가 {w}×{h}예요. 1:1 또는 3:4 비율이어야 해요.", w=w, h=h)
            unsure = True      # 거의 맞는 비율(반올림된 크기) · 가로로 긴 4:3 — 기준을 단정하지 않는다
        unsure = unsure or min(w, h) < IMAGE_MIN_SIDE      # 한 변만 375px 미만 — 어느 변인지 단정하지 않는다
    if unsure:
        return C.check("main_image", UNKNOWN, _IMAGE_UNKNOWN)
    return C.check("main_image", PASS, "{w}×{h} · {fmt} · 10MB 이하예요.", w=w, h=h, fmt=fmt)


def _row(key: str, label: str, value: str = "", check: Optional[Dict[str, Any]] = None, multiline: bool = False) -> Dict[str, Any]:
    return {"key": key, "label": label, "value": value, "multiline": multiline, "notes": [], "check": check}


def build(product: Optional[Mapping[str, Any]], market: str, *, price_krw: Any = None, fee_known: bool = False,
          options: Any = None, stale: bool = False, prepared_at: str = "") -> Dict[str, Any]:
    """상품 하나의 등록 시트. 인자와 돌려주는 모양은 `esm_sheet.build`와 같다(화면이 두 시트를 같은 틀로 그린다)."""
    code = str(market or "").strip().lower()
    if code not in MARKETS:
        raise KeyError(market)
    pd: Mapping[str, Any] = product if isinstance(product, Mapping) else {}
    title = str(pd.get("title_ko") or pd.get("title") or "").strip()
    stale = bool(stale)
    image = C.main_image(pd)
    origin = str(pd.get("origin") or "").strip()
    detail = str(pd.get("description_html") or "").strip() or str(pd.get("description_ko") or pd.get("description") or "").strip()
    price_rows, differ = C.price_rows(price_krw, options, stale=stale, prepared_at=prepared_at, fee_known=bool(fee_known),
                                      check_price=check_price, option_fail_text=_OPTION_PRICE_FAIL)
    origin_text = ("확인 필요 — 카카오 쇼핑 API 문서 기준으로 필수 항목이에요. 상품 자료에 적힌 원산지예요. 판매자센터에서 맞는 원산지를 직접 골라 주세요." if origin
                   else "확인 필요 — 카카오 쇼핑 API 문서 기준으로 필수 항목이에요. 상품 자료에 원산지가 없어요. 판매자센터에서 직접 넣어 주세요.")
    # 수수료율이 정해져 있고 판매가가 보일 때 — 그 「통과」가 어떤 한 값으로 확인된 것인지 판매가 줄에 적는다.
    if fee_known and price_rows[0].get("amount") is not None:
        price_rows[0]["notes"].append(_fee_note())
    has_options = any(isinstance(o, Mapping) for o in (pd.get("options") if isinstance(pd.get("options"), (list, tuple)) else ()))
    block_text = {key: _BLOCK_UNKNOWN for key, _label in REQUIRED_BLOCKS}
    if not has_options:
        block_text["option"] = _OPTION_NONE
    rows: List[Dict[str, Any]] = [
        _row("title", "상품명", title, check_name(title)),
        *price_rows,
        _row("fee", "수수료", check=C.check("fee", UNKNOWN, FEE_LINE)),
        _row("category", "카테고리", check=C.check("category", UNKNOWN, CATEGORY_LINE)),
        _row("main_image", "대표 이미지 주소", image, check_image(image, C.image_meta(pd, image))),
        _row("origin", "원산지", origin, C.check("origin", UNKNOWN, origin_text)),
        *[_row(key, label, check=C.check(key, UNKNOWN, block_text[key])) for key, label in REQUIRED_BLOCKS],
        _row("detail_html", "상세 설명", detail, multiline=True),
    ]
    counts = C.count_checks(rows)
    skip = ("title", "price", "option_prices")
    by_hand = [r["key"] for r in rows if r["key"] not in skip and r["check"] is not None and r["check"]["status"] == UNKNOWN]
    return {
        "market": code, "not_uploaded": True, "banner": NOT_UPLOADED, "manual_url": SELLER_CENTER_URL,
        "fee_known": bool(fee_known), "fee_warning": "" if fee_known else FEE_WARNING, "hold": C.hold_code(bool(fee_known), stale),
        "stale": stale, "options_differ": differ, "check_by_hand": by_hand,
        "ready": bool(fee_known) and not stale and counts[FAIL] == 0 and counts[UNKNOWN] == 0,
        "rows": rows, "counts": counts,
    }
