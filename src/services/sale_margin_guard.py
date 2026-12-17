"""해외 직구 손익 판정에서 제외할 국내 원가 — 국내 마진 기준 확정 전까지 보류."""

DOMESTIC_HOLD = "확인 필요 — 원화 원가(국내 가게)"


def domestic_krw(row: dict) -> bool:
    """스마트스토어는 currency, 쿠팡 판정 목록은 cur에 원가 통화를 담는다."""
    return str(row.get("currency") or "").strip().upper() == "KRW" or str(row.get("cur") or "").strip().upper() == "KRW"


def domestic_held_row(row: dict) -> dict:
    """옛 목록의 해외식 마진·인상 폭도 보류 표에 노출하지 않는다."""
    return {**{k: row.get(k) for k in ("channel_no", "name", "sale_price", "cost", "currency")},
            "fit_price": None, "fit_pct": None, "margin": None, "neg": False, "why": DOMESTIC_HOLD}
