"""상품 생성은 응답이 끊겨도 마켓에서 완료됐을 수 있다."""

UNKNOWN = "registration_unknown"
MESSAGE = "등록 결과 확인 필요 — 마켓 판매자센터에서 상품이 생성됐는지 먼저 확인해 주세요."


def unknown(detail=""):
    """전송 계층의 진단은 내부에서만 쓰고 등록 응답에는 안내 문구만 보낸다."""
    return {"success": False, "reason_code": UNKNOWN, "error": f"{MESSAGE} {detail}" if detail else MESSAGE}


def valid_id(value):
    return isinstance(value, (str, int)) and str(value).isascii() and str(value).isdigit() and bool(str(value).strip("0"))


def naver_result(result):
    if not isinstance(result, dict):
        return unknown()
    if "error" in result:
        return result
    return result if valid_id(result.get("originProductNo")) else unknown()
