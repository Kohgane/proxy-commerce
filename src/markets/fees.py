"""마켓 판매수수료율을 찾는 **한 곳**.

수수료율은 그 마켓에 대해 **실제로 정해져 있을 때만** 숫자로 돌려준다. 정해져 있지 않으면 「모름」이다 —
다른 마켓의 수수료율로 대신하지 않는다. 「모름」이면 등록은 보류되고(`upload_dispatcher`의 판매가 관문),
가격 미리보기는 숫자 대신 「수수료율 미정」을 말한다. 수수료 숫자를 짐작해서 여기 적지 않는다.

수수료율이 정해지는 길은 둘이고, 둘 다 여기서 읽는다.

1. `commission(market)` — 등록 관문이 읽는 판매수수료율.
   `MARKET_COMMISSION_PCT_<마켓>` 환경변수 → 실측 상수(쿠팡). 그 밖에는 기본값이 없다.
2. `policy_pct(table, market)` — 셀러 가격 정책의 수수료 표(`fees.market_pct`)에서 그 마켓 줄.
   표의 기본 줄은 `policy_table_from_env()`가 만든다(`PRICING_FEE_<마켓>` 환경변수).

지금 등록이 도는 마켓(쿠팡·스마트스토어·11번가·Shopify·WooCommerce)의 결과는 이 모듈로 옮기기 전과 같다
(`tests/test_market_fee_lookup.py`가 옛 식을 다시 세워 견준다).
"""
from __future__ import annotations

import os
from decimal import Decimal
from typing import Dict, Mapping, Optional, Tuple

#: 화면이 수수료율 자리에 숫자 대신 적는 말.
UNKNOWN_LABEL = "수수료율 미정"


class FeeRateUnknown(ValueError):
    """그 마켓의 수수료율이 정해져 있지 않다. 호출부는 판매가를 내지 않고 보류한다."""

    def __init__(self, market: str = ""):
        self.market = str(market or "").strip()
        super().__init__(unknown_reason(self.market))


#: 「수수료율 미정」 앞에 붙이는 마켓 이름(등록부에 아직 줄이 없는 마켓 — 이름일 뿐 수수료와 무관하다). 지금은 없다.
_UNREGISTERED_LABELS: Dict[str, str] = {}


def _label(market: str) -> str:
    code = str(market or "").strip()
    head = code.lower().split(":", 1)[0]
    if head in _UNREGISTERED_LABELS:
        return _UNREGISTERED_LABELS[head]
    from src.markets import registry

    found = registry.get(head)
    return found.label if found else code


def unknown_reason(market: str = "") -> str:
    name = _label(market)
    head = f"{name} {UNKNOWN_LABEL}" if name else UNKNOWN_LABEL
    return head + " — 실제 수수료율을 넣기 전에는 판매가를 계산하지 않습니다."


# ── 1. 등록 관문이 읽는 판매수수료율 (%) ─────────────────────────────────────
#
# ★ **실측값만 적는다.** 짐작한 수수료로 가격을 매기면 틀린 값으로 파는 것이다.
#   쿠팡 10.8% = 실측(2026-09-04). 나머지 마켓은 **비어 있는 게 맞다** —
#   실측해 환경변수로 넣으면 그때 등록된다.
#   ※ 수수료가 여러 부분인 마켓은 **합친 값**을 넣는다. 카카오 톡스토어(`MARKET_COMMISSION_PCT_TALKSTORE`)는
#     기본수수료 + 노출수수료를 합친 값이어야 한다 — 손해 검사는 이 한 값만 본다. 톡딜 수수료는 따로라 이 값이 맡지 않는다.
MEASURED_COMMISSION_PCT: Dict[str, Decimal] = {
    "coupang": Decimal("10.8"),
}

#: 판매수수료 환경변수 이름의 머리(`registry.FEE_ENV_HEAD`와 같은 값 — 등록부 시험이 견준다).
COMMISSION_ENV_HEAD = "MARKET_COMMISSION_PCT_"

# 마켓별 코드 별칭 — 한 마켓이 두 이름으로 불리면 한쪽만 고쳐진다.
COMMISSION_ALIASES: Dict[str, str] = {
    "11st": "elevenst",
    "naver": "smartstore",
    "naver_commerce": "smartstore",
    "kohganemultishop": "woocommerce",
    "woo": "woocommerce",
}


def market_key(market) -> str:
    key = str(market or "").strip().lower()
    return COMMISSION_ALIASES.get(key, key)


def commission_env(market) -> str:
    """그 마켓 판매수수료율을 넣는 환경변수 이름."""
    return COMMISSION_ENV_HEAD + market_key(market).upper()


def commission(market) -> Tuple[Optional[Decimal], str]:
    """`(수수료율 %, 사유)` — 모르면 `(None, 사유)`.

    우선순위: `MARKET_COMMISSION_PCT_<마켓>` 환경변수 → 실측 상수.
    **기본값은 없다.** 모르는 채로 0%를 쓰면 수수료만큼 그대로 손해다.
    """
    key = market_key(market)
    if not key:
        return None, "마켓을 알 수 없어 판매수수료를 적용하지 못했습니다"
    name = COMMISSION_ENV_HEAD + key.upper()
    env = os.getenv(name)
    if env is not None and str(env).strip() != "":
        try:
            pct = Decimal(str(env).strip())
            if not pct.is_finite() or not 0 <= pct < 100:
                return None, "판매수수료율은 0% 이상 100% 미만이어야 합니다"
            return pct, ""
        except Exception:
            return None, f"{name} 값을 숫자로 읽지 못했습니다: {env!r}"
    if key in MEASURED_COMMISSION_PCT:
        return MEASURED_COMMISSION_PCT[key], ""
    return None, (f"{key} 판매수수료율이 없습니다 — 실측값을 "
                  f"{name}에 넣어 주세요"
                  " (짐작한 수수료로 가격을 매기지 않습니다)")


# ── 2. 가격 정책의 수수료 표 ─────────────────────────────────────────────────
#
# 줄 이름 → (환경변수, 기본 비율). 기본이 None인 줄은 **값이 들어와야만 생긴다** — 숫자를 지어내지 않는다.
#   지마켓은 코드에 0.12와 0.13이 따로 적혀 있었다(출처 없음). 둘 다 쓰지 않는다.
POLICY_ROWS: Dict[str, Tuple[str, Optional[float]]] = {
    "coupang": ("PRICING_FEE_COUPANG", 0.108),
    "smartstore": ("PRICING_FEE_SMARTSTORE", 0.0585),
    "11st": ("PRICING_FEE_11ST", 0.12),
    "gmarket": ("PRICING_FEE_GMARKET", None),
    "auction": ("PRICING_FEE_AUCTION", None),
    "talkstore": ("PRICING_FEE_TALKSTORE", None),
}

#: 지금 등록이 도는 마켓의 코드 가운데, 정책 표에 제 줄이 없으면 **쿠팡 줄**로 계산해 온 것들.
#: 옮기기 전 동작 그대로다(살아 있는 마켓의 판매가를 이 변경이 바꾸지 않는다). **새 마켓은 여기 넣지 않는다** —
#: 새 마켓은 제 수수료율이 정해질 때까지 「모름」이다(`tests/test_market_fee_lookup.py`가 지킨다).
LIVE_POLICY_CODES = frozenset({
    "coupang",
    "smartstore", "naver", "naver_commerce",
    "11st", "elevenst", "eleven",
    "shopify",
    "woocommerce", "woo", "wc", "kohganemultishop",
})


def _ratio_to_pct(ratio: float) -> float:
    # 비율을 퍼센트로 바꿀 때 3.3%가 3.3000000000000003%가 되면 하한에서 오판한다.
    return float(Decimal(str(ratio)) * 100)


def policy_table_from_env() -> Dict[str, float]:
    """정책 수수료 표의 기본 줄(%). 기본값이 없는 줄은 환경변수가 바르게 들어와 있을 때만 넣는다."""
    table: Dict[str, float] = {}
    for row, (env, default) in POLICY_ROWS.items():
        if default is not None:
            try:
                ratio = float(os.getenv(env, default))
            except Exception:
                ratio = float(default)
            table[row] = _ratio_to_pct(ratio)
            continue
        raw = str(os.getenv(env) or "").strip()
        if not raw:
            continue
        try:
            ratio_d = Decimal(raw)
        except Exception:
            continue
        if ratio_d.is_finite() and 0 <= ratio_d < 1:
            table[row] = _ratio_to_pct(float(ratio_d))
    return table


def policy_pct(table: Optional[Mapping], market) -> Optional[float]:
    """정책 수수료 표에서 그 마켓의 수수료율(%). 정해져 있지 않으면 None.

    - 표에 그 마켓 줄이 있으면 그 값.
    - 지금 등록이 도는 마켓 코드(`LIVE_POLICY_CODES`)는 옮기기 전과 같이 쿠팡 줄.
    - 그 밖의 마켓은 `commission()`이 아는 값(그 마켓 환경변수). 그것도 없으면 None —
      **다른 마켓의 줄을 빌리지 않는다.**
    """
    table = table or {}
    code = str(market or "").strip().lower()
    if code in table:
        return float(table[code])
    if code.split(":", 1)[0] in LIVE_POLICY_CODES:
        if "coupang" in table:
            return float(table["coupang"])
        return policy_table_from_env()["coupang"]
    pct, _why = commission(code.split(":", 1)[0])
    return None if pct is None else float(pct)
