"""src/api/fulfillment_api.py — 풀필먼트 API Blueprint (Phase 103 + Phase 84).

Blueprint: /api/v1/fulfillment

엔드포인트:
  POST /orders                        — 풀필먼트 주문 생성
  GET  /orders                        — 주문 목록 조회
  GET  /orders/<id>                   — 주문 상세 조회
  POST /orders/<id>/inspect           — 검수 실행
  POST /orders/<id>/pack              — 포장 실행
  POST /orders/<id>/ship              — 발송 요청
  GET  /orders/<id>/tracking          — 배송 추적
  POST /tracking/register             — 운송장 등록
  GET  /tracking/<tracking_number>    — 운송장 추적
  GET  /carriers                      — 택배사 목록
  POST /carriers/recommend            — 최적 택배사 추천
  GET  /dashboard                     — 대시보드 데이터
  GET  /stats                         — 처리량 통계
  POST /batch-ship                    — 일괄 발송

  Phase 84 — 풀필먼트 자동화:
  POST /dispatch                      — 자동 발송 처리 (outbound-confirmed 이벤트 소비)
  POST /automation/tracking/register  — 자동화 운송장 등록
  GET  /status/<order_id>             — 자동화 주문 상태 조회
"""
from __future__ import annotations

import logging

from flask import Blueprint, jsonify, request

from .shipping_simulation import simulation_only

logger = logging.getLogger(__name__)

fulfillment_bp = Blueprint('fulfillment', __name__, url_prefix='/api/v1/fulfillment')

# 지연 초기화 서비스
_engine = None
_inspection_service = None
_packing_service = None
_shipping_manager = None
_tracking_manager = None
_delivery_tracker = None
_dashboard = None

# Phase 84 — 풀필먼트 자동화 서비스
_auto_dispatcher = None
_tracking_registry = None


def _get_engine():
    global _engine
    if _engine is None:
        from ..fulfillment.engine import FulfillmentEngine
        _engine = FulfillmentEngine()
    return _engine


def _get_inspection():
    global _inspection_service
    if _inspection_service is None:
        from ..fulfillment.inspection import InspectionService
        _inspection_service = InspectionService()
    return _inspection_service


def _get_packing():
    global _packing_service
    if _packing_service is None:
        from ..fulfillment.packing import PackingService
        _packing_service = PackingService()
    return _packing_service


def _get_shipping():
    global _shipping_manager
    if _shipping_manager is None:
        from ..fulfillment.shipping import DomesticShippingManager
        _shipping_manager = DomesticShippingManager()
    return _shipping_manager


def _get_tracking_manager():
    global _tracking_manager
    if _tracking_manager is None:
        from ..fulfillment.tracking import TrackingNumberManager
        _tracking_manager = TrackingNumberManager()
    return _tracking_manager


def _get_delivery_tracker():
    global _delivery_tracker
    if _delivery_tracker is None:
        from ..fulfillment.tracking import DeliveryTracker
        _delivery_tracker = DeliveryTracker()
    return _delivery_tracker


def _get_dashboard():
    global _dashboard
    if _dashboard is None:
        from ..fulfillment.dashboard import FulfillmentDashboard
        _dashboard = FulfillmentDashboard(
            engine=_get_engine(),
            inspection_service=_get_inspection(),
            packing_service=_get_packing(),
            shipping_manager=_get_shipping(),
            tracking_manager=_get_tracking_manager(),
            delivery_tracker=_get_delivery_tracker(),
        )
    return _dashboard


def _order_to_dict(o) -> dict:
    return {
        'order_id': o.order_id,
        'status': o.status.value,
        'items': o.items,
        'tracking_number': o.tracking_number,
        'carrier': o.carrier,
        'recipient': o.recipient,
        'inspection_result': o.inspection_result,
        'packing_result': o.packing_result,
        'timestamps': o.timestamps,
        'metadata': o.metadata,
    }


# ─── 주문 ────────────────────────────────────────────────────────────────────

@fulfillment_bp.post('/orders')
def create_order():
    data = request.get_json(silent=True) or {}
    items = data.get('items', [])
    recipient = data.get('recipient', {})
    metadata = data.get('metadata', {})
    engine = _get_engine()
    order = engine.create_order(items=items, recipient=recipient, metadata=metadata)
    return jsonify(_order_to_dict(order)), 201


@fulfillment_bp.get('/orders')
def list_orders():
    status_filter = request.args.get('status')
    engine = _get_engine()
    from ..fulfillment.engine import FulfillmentStatus
    status = None
    if status_filter:
        try:
            status = FulfillmentStatus(status_filter)
        except ValueError:
            return jsonify({'error': f'알 수 없는 상태: {status_filter}'}), 400
    orders = engine.list_orders(status=status)
    return jsonify([_order_to_dict(o) for o in orders])


@fulfillment_bp.get('/orders/<order_id>')
def get_order(order_id: str):
    engine = _get_engine()
    order = engine.get_order(order_id)
    if not order:
        return jsonify({'error': '주문을 찾을 수 없습니다'}), 404
    return jsonify(_order_to_dict(order))


@fulfillment_bp.post('/orders/<order_id>/inspect')
def inspect_order(order_id: str):
    engine = _get_engine()
    order = engine.get_order(order_id)
    if not order:
        return jsonify({'error': '주문을 찾을 수 없습니다'}), 404
    data = request.get_json(silent=True) or {}
    items = data.get('items', order.items)
    engine.advance_to_inspecting(order_id)
    svc = _get_inspection()
    result = svc.inspect(order_id, items)
    inspection_dict = {
        'inspection_id': result.inspection_id,
        'grade': result.grade.value,
        'defect_types': result.defect_types,
        'photo_urls': result.photo_urls,
        'comment': result.comment,
        'requires_return': result.requires_return,
        'inspected_at': result.inspected_at.isoformat(),
    }
    if not result.requires_return:
        engine.advance_to_packing(order_id, inspection_dict)
    return jsonify({'order': _order_to_dict(engine.get_order(order_id)), 'inspection': inspection_dict})


@fulfillment_bp.post('/orders/<order_id>/pack')
def pack_order(order_id: str):
    engine = _get_engine()
    order = engine.get_order(order_id)
    if not order:
        return jsonify({'error': '주문을 찾을 수 없습니다'}), 404
    packing_svc = _get_packing()
    result = packing_svc.pack(order_id, order.items)
    packing_dict = {
        'packing_id': result.packing_id,
        'packing_type': result.packing_type.value,
        'weight_kg': result.weight_kg,
        'dimensions_cm': result.dimensions_cm,
        'materials_used': result.materials_used,
        'packed_at': result.packed_at.isoformat(),
    }
    engine.advance_to_ready(order_id, packing_dict)
    return jsonify({'order': _order_to_dict(engine.get_order(order_id)), 'packing': packing_dict})


@fulfillment_bp.post('/orders/<order_id>/ship')
@simulation_only
def ship_order(order_id: str):
    engine = _get_engine()
    order = engine.get_order(order_id)
    if not order:
        return jsonify({'error': '주문을 찾을 수 없습니다'}), 404
    data = request.get_json(silent=True) or {}
    carrier_id = data.get('carrier_id')
    strategy = data.get('strategy', 'balanced')
    packing_info = order.packing_result or {}
    package_info = {
        'weight_kg': packing_info.get('weight_kg', 1.0),
        'dimensions_cm': packing_info.get('dimensions_cm', {}),
    }
    shipping_mgr = _get_shipping()
    shipment = shipping_mgr.ship(
        order_id=order_id,
        recipient=order.recipient,
        package_info=package_info,
        carrier_id=carrier_id,
        strategy=strategy,
    )
    tracking_mgr = _get_tracking_manager()
    tracking_mgr.register(
        order_id=order_id,
        tracking_number=shipment['tracking_number'],
        carrier_id=shipment['carrier_id'],
        platform=data.get('platform', 'internal'),
    )
    delivery_tracker = _get_delivery_tracker()
    delivery_tracker.start_tracking(shipment['tracking_number'], shipment['carrier_id'])
    engine.advance_to_shipped(order_id, shipment['tracking_number'], shipment['carrier_id'])
    return jsonify({'order': _order_to_dict(engine.get_order(order_id)), 'shipment': shipment, 'simulation': True})


@fulfillment_bp.get('/orders/<order_id>/tracking')
@simulation_only
def get_order_tracking(order_id: str):
    engine = _get_engine()
    order = engine.get_order(order_id)
    if not order:
        return jsonify({'error': '주문을 찾을 수 없습니다'}), 404
    if not order.tracking_number:
        return jsonify({'error': '운송장이 없습니다'}), 404
    delivery_tracker = _get_delivery_tracker()
    tracking = delivery_tracker.get_status(order.tracking_number)
    return jsonify({**tracking, "simulation": True})


# ─── 운송장 ──────────────────────────────────────────────────────────────────

@fulfillment_bp.post('/tracking/register')
@simulation_only
def register_tracking():
    data = request.get_json(silent=True) or {}
    order_id = data.get('order_id', '')
    tracking_number = data.get('tracking_number', '')
    carrier_id = data.get('carrier_id', '')
    platform = data.get('platform', 'internal')
    if not order_id or not tracking_number or not carrier_id:
        return jsonify({'error': 'order_id, tracking_number, carrier_id 필수'}), 400
    tracking_mgr = _get_tracking_manager()
    record = tracking_mgr.register(order_id, tracking_number, carrier_id, platform)
    return jsonify({
        'tracking_id': record.tracking_id,
        'order_id': record.order_id,
        'tracking_number': record.tracking_number,
        'carrier_id': record.carrier_id,
        'platform': record.platform,
        'simulation': True,
        'registration_success': record.registration_success,
        'registered_at': record.registered_at.isoformat(),
    }), 201


@fulfillment_bp.get('/tracking/<tracking_number>')
@simulation_only
def get_tracking(tracking_number: str):
    delivery_tracker = _get_delivery_tracker()
    tracking = delivery_tracker.get_status(tracking_number)
    return jsonify({**tracking, "simulation": True})


# ─── 택배사 ──────────────────────────────────────────────────────────────────

@fulfillment_bp.get('/carriers')
def list_carriers():
    from ..fulfillment.shipping import CarrierSelector
    selector = CarrierSelector()
    return jsonify(selector.list_carriers())


@fulfillment_bp.post('/carriers/recommend')
def recommend_carrier():
    data = request.get_json(silent=True) or {}
    weight_kg = float(data.get('weight_kg', 1.0))
    region = data.get('region', '')
    strategy = data.get('strategy', 'balanced')
    from ..fulfillment.shipping import CarrierSelector
    selector = CarrierSelector()
    carrier = selector.recommend(weight_kg=weight_kg, region=region, strategy=strategy)
    return jsonify({
        'carrier_id': carrier.carrier_id,
        'name': carrier.name,
        'base_cost_krw': carrier.base_cost_krw,
        'avg_delivery_days': carrier.avg_delivery_days,
    })


# ─── 대시보드 / 통계 ──────────────────────────────────────────────────────────

@fulfillment_bp.get('/dashboard')
def get_dashboard():
    dashboard = _get_dashboard()
    return jsonify(dashboard.get_summary())


@fulfillment_bp.get('/stats')
def get_stats():
    engine = _get_engine()
    return jsonify(engine.get_stats())


# ─── 일괄 발송 ───────────────────────────────────────────────────────────────

@fulfillment_bp.post('/batch-ship')
@simulation_only
def batch_ship():
    data = request.get_json(silent=True) or {}
    order_ids = data.get('order_ids', [])
    carrier_id = data.get('carrier_id')
    strategy = data.get('strategy', 'balanced')
    if not order_ids:
        return jsonify({'error': 'order_ids 필수'}), 400

    engine = _get_engine()
    shipping_mgr = _get_shipping()
    tracking_mgr = _get_tracking_manager()
    delivery_tracker = _get_delivery_tracker()

    results = []
    errors = []
    for oid in order_ids:
        order = engine.get_order(oid)
        if not order:
            errors.append({'order_id': oid, 'error': '주문을 찾을 수 없습니다'})
            continue
        try:
            packing_info = order.packing_result or {}
            package_info = {
                'weight_kg': packing_info.get('weight_kg', 1.0),
                'dimensions_cm': packing_info.get('dimensions_cm', {}),
            }
            shipment = shipping_mgr.ship(
                order_id=oid,
                recipient=order.recipient,
                package_info=package_info,
                carrier_id=carrier_id,
                strategy=strategy,
            )
            tracking_mgr.register(
                order_id=oid,
                tracking_number=shipment['tracking_number'],
                carrier_id=shipment['carrier_id'],
                platform='internal',
            )
            delivery_tracker.start_tracking(shipment['tracking_number'], shipment['carrier_id'])
            engine.advance_to_shipped(oid, shipment['tracking_number'], shipment['carrier_id'])
            results.append({'order_id': oid, 'tracking_number': shipment['tracking_number'], 'status': 'shipped'})
        except Exception as exc:
            logger.error("batch-ship 오류 order=%s: %s", oid, exc)
            errors.append({'order_id': oid, 'error': '발송 처리 중 오류가 발생했습니다'})
    return jsonify({'results': results, 'errors': errors, 'total': len(order_ids), 'success': len(results), 'simulation': True})


# ─── Phase 84: 풀필먼트 자동화 엔드포인트 ────────────────────────────────────


def _get_auto_dispatcher():
    global _auto_dispatcher
    if _auto_dispatcher is None:
        from ..fulfillment_automation.dispatcher import AutoDispatcher
        _auto_dispatcher = AutoDispatcher()
    return _auto_dispatcher


def _get_tracking_registry():
    global _tracking_registry
    if _tracking_registry is None:
        from ..fulfillment_automation.tracking_registry import TrackingRegistry
        _tracking_registry = TrackingRegistry()
    return _tracking_registry


@fulfillment_bp.post('/dispatch')
@simulation_only
def dispatch():
    """자동 발송 처리 — outbound-confirmed 이벤트를 소비해 국내 배송을 자동 발송한다."""
    data = request.get_json(force=True, silent=True) or {}
    dispatcher = _get_auto_dispatcher()
    registry = _get_tracking_registry()
    order = dispatcher.consume_outbound_confirmed(data)
    if order.tracking_number:
        registry.register_from_order(order)
    return jsonify({**order.to_dict(), "simulation": True}), 201


@fulfillment_bp.post('/automation/tracking/register')
def automation_register_tracking():
    """자동화 운송장 등록 — 주문 ID와 운송장 번호를 연결해 등록한다."""
    data = request.get_json(force=True, silent=True) or {}
    order_id = data.get('order_id', '')
    tracking_number = data.get('tracking_number', '')
    carrier_id = data.get('carrier_id', '')
    if not order_id or not tracking_number or not carrier_id:
        return jsonify({'error': 'order_id, tracking_number, carrier_id 필수'}), 400
    registry = _get_tracking_registry()
    info = registry.register(
        order_id=order_id,
        tracking_number=tracking_number,
        carrier_id=carrier_id,
        metadata=data.get('metadata', {}),
    )
    registry.notify_order_tracking(order_id, tracking_number, carrier_id)
    return jsonify(info.to_dict()), 201


@fulfillment_bp.get('/status/<order_id>')
def get_fulfillment_status(order_id: str):
    """자동화 주문 상태 조회 — 자동 발송 처리된 주문의 현재 상태를 반환한다."""
    dispatcher = _get_auto_dispatcher()
    order = dispatcher.get_order(order_id)
    if order is None:
        return jsonify({'error': '주문을 찾을 수 없습니다'}), 404
    registry = _get_tracking_registry()
    tracking_records = registry.get_by_order(order_id)
    return jsonify({
        'order': order.to_dict(),
        'tracking': [t.to_dict() for t in tracking_records],
    })

