"""이전 호출자도 같은 범위·조건을 평가하고 전송 이력을 만들지 않는다."""
from src.pricing.engine import PricingEngine


class PricingAutoAdjuster(PricingEngine):
    """호환용 이름. 규칙 계산은 PricingEngine에서만 한다."""
