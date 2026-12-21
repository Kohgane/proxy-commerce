"""배송 추적 + Shopify/WooCommerce Fulfillment 업데이트 모듈."""

import os
import logging

import requests

logger = logging.getLogger(__name__)

# 택배사 코드 → Shopify/WooCommerce 호환 코드 매핑
CARRIER_MAP: dict[str, dict] = {
    'yamato': {
        'shopify': 'Yamato Transport',
        'tracking_url': 'https://jizen.kuronekoyamato.co.jp/jizen/servlet/crjz.b.NQ0010?id={}',
    },
    'ems': {
        'shopify': 'EMS',
        'tracking_url': 'https://service.epost.go.kr/trace.RetrieveEmsRi498TraceDe.postal?ems_gubun=E&POST_CODE={}',
    },
    'fedex': {
        'shopify': 'FedEx',
        'tracking_url': 'https://www.fedex.com/fedextrack/?trknbr={}',
    },
    'cj': {
        'shopify': 'CJ Logistics',
        'tracking_url': 'https://www.cjlogistics.com/ko/tool/parcel/tracking?gnbInvcNo={}',
    },
    'hanjin': {
        'shopify': 'Hanjin',
        'tracking_url': 'https://www.hanjin.com/kor/CMS/DeliveryMgr/WaybillResult.do?mession-id=0&wblnum={}',
    },
}


class OrderTracker:
    """주문 배송 추적 + 스토어 Fulfillment 업데이트."""

    # ── 공개 API ────────────────────────────────────────────

    def process_tracking(self, tracking_data: dict) -> dict:
        """인증된 배대지 요청 한 건을 지정한 마켓에만 보낸다."""
        result = dict(ok=False, shopify_updated=False, woo_updated=False, notification_sent=False)
        if not isinstance(tracking_data, dict):
            return dict(result, error="invalid_tracking")
        market = tracking_data.get("marketplace")
        oid = str(tracking_data.get("order_id", ""))
        number = tracking_data.get("tracking_number")
        carrier = tracking_data.get("carrier")
        sku = tracking_data.get("sku")
        if (market not in ("shopify", "woocommerce") or not oid.isascii() or not oid.isdecimal()
                or oid.startswith("0") or len(oid) > 20
                or tracking_data.get("status") not in ("shipped", "in_transit", "delivered")
                or not all(isinstance(v, str) and v.strip() and v.isprintable() and len(v) <= 100
                           for v in (number, carrier, sku))):
            return dict(result, error="invalid_tracking")
        if os.getenv("ADAPTER_DRY_RUN") == "1":
            return dict(result, error="dry_run")
        if market == "shopify":
            from src.seller_console.orders.sync_service import OrderSyncService
            sent = OrderSyncService(viewer=None).update_tracking(
                oid, market, self._map_carrier_code(carrier.strip()), number.strip(), expected_sku=sku,
                **({"single_unit": True} if tracking_data.get("single_unit") is True else {}))
            result["duplicate"] = bool(sent.get("duplicate"))
            result["shopify_updated"] = sent.get("ok") is True
            result["tracking_unknown"] = bool(sent.get("tracking_unknown"))
            result["tracking_not_sent"] = bool(sent.get("tracking_not_sent"))
            result["local_ok"] = bool(sent.get("local_ok"))
        else:
            from src.seller_console.orders.tracking_claim import claim_tracking
            # 동시 실행만 직렬화한다. 응답 유실 뒤에는 아래 pending 기록이 PUT을 막고 GET은 허용한다.
            with claim_tracking(market, oid) as blocked:
                if blocked:
                    return dict(result, error="tracking_blocked")
                result["woo_updated"] = self._update_woo_tracking(
                    oid, number.strip(), carrier.strip(), sku=sku, outcome=result)
        result["ok"] = result["shopify_updated"] or result["woo_updated"]
        return result

    def _update_woo_tracking(
        self,
        order_id,
        tracking_number: str,
        carrier: str,
        *, sku, outcome,
    ) -> bool:
        """WooCommerce REST API로 주문 노트 추가 + 상태 변경 (processing → completed).

        PUT /wp-json/wc/v3/orders/{order_id} with status + customer_note
        """
        base_url = os.getenv('WOO_BASE_URL')
        ck = os.getenv('WOO_CK')
        cs = os.getenv('WOO_CS')
        api_version = os.getenv('WOO_API_VERSION', 'wc/v3')

        if not base_url or not ck or not cs:
            logger.warning("WooCommerce env vars not set — tracking update skipped")
            return False

        carrier_display = self._map_carrier_code(carrier)
        note = f'[발송 완료] 택배사: {carrier_display} / 송장번호: {tracking_number}'

        payload = {
            'status': 'completed',
            'customer_note': note,
        }
        url = f"{base_url.rstrip('/')}/wp-json/{api_version}/orders/{order_id}"
        try:
            current = requests.get(url, auth=(ck, cs), timeout=15, allow_redirects=False)
            order = current.json() if current.status_code == 200 else {}
            lines = order.get("line_items")
            if (str(order.get("id")) != str(order_id) or order.get("refunds") != [] or not order.get("date_paid")
                    or not lines or any(item.get("sku") != sku for item in lines)):
                return False
            from src.db.image_translate_queue_pg import state_update
            from src.seller_console.orders.accounts import tag
            import uuid
            key = "forwarder:woo:" + tag(base_url, order_id)
            attempt = uuid.uuid4().hex
            fingerprint = tag(sku, note)
            if order.get("status") == "completed" and order.get("customer_note") == note:
                # 완료 응답을 잃은 요청만 복구한다. 같은 이벤트를 다시 알리지 않는다.
                def recover(cur):
                    if cur.get("pending") == fingerprint:
                        return {"confirmed": attempt}
                    return cur
                outcome["duplicate"] = state_update(key, recover).get("confirmed") != attempt
                return True
            if order.get("status") != "processing":
                return False
            saved = state_update(key, lambda cur: cur or {"attempt": attempt, "pending": fingerprint})
            if saved.get("attempt") != attempt:
                outcome["tracking_unknown"] = bool(saved.get("pending"))
                return False
            outcome["tracking_unknown"] = True
            r = requests.put(url, auth=(ck, cs), json=payload, timeout=30, allow_redirects=False)
            if 400 <= r.status_code < 500 and r.status_code not in (408, 409):
                state_update(key, lambda cur: {} if cur.get("attempt") == attempt else cur)
                outcome["tracking_unknown"] = False
                return False
            saved = r.json() if r.status_code == 200 else {}
            if (str(saved.get("id")) != str(order_id) or saved.get("status") != "completed"
                    or saved.get("customer_note") != note):
                return False
            state_update(key, lambda cur: {"confirmed": attempt} if cur.get("attempt") == attempt else cur)
            outcome["tracking_unknown"] = False
            return True
        except Exception as exc:
            logger.error("WooCommerce tracking update failed: %s", type(exc).__name__)
            return False

    def _map_carrier_code(self, carrier: str) -> str:
        """택배사 코드 → Shopify/WooCommerce 호환 코드 매핑."""
        info = CARRIER_MAP.get(carrier.lower(), {})
        return info.get('shopify', carrier)
