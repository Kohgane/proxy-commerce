"""외부 업체에 연결되지 않은 배송 API의 테스트 전용 가드."""
from functools import wraps

from flask import current_app, jsonify, request


def simulation_only(view):
    """기본 공급자는 외부 접수 없이 임의 번호를 생성한다."""
    @wraps(view)
    def guarded(*args, **kwargs):
        if not current_app.testing or current_app.config.get("FORWARDING_SIMULATION") is not True:
            if request.blueprint == "fulfillment":
                return jsonify(ok=False, error="carrier_not_connected",
                               message="실제 배송 서비스와 연결되지 않았습니다. 마켓이나 택배사에서 확인하세요."), 503
            return jsonify(ok=False, error="forwarder_not_connected",
                           message="실제 배송대행지와 연결되지 않았습니다. 배송대행지에서 직접 확인하세요."), 503
        return view(*args, **kwargs)
    return guarded
