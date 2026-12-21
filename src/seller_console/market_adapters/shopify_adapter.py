"""src/seller_console/market_adapters/shopify_adapter.py — Shopify 자체몰 어댑터 (Phase 130, 주문수집·배송추적 Phase 206).

키 미설정 시 stub 모드. ADAPTER_DRY_RUN=1 시 실 API 호출 차단.

주문수집/배송추적은 검증된 토큰 발급(client_credentials → shpat_)과 GraphQL Admin API를
재사용한다(`src/markets/adapters/shopify.py`). 신규 개발자대시보드 앱은 REST가 막혀 GraphQL만 동작.

환경변수:
  SHOPIFY_CLIENT_ID / SHOPIFY_CLIENT_SECRET — client_credentials 발급(권장, 주문/배송에 사용)
  SHOPIFY_AUTO_TOKEN    — Admin API 앱 자동화 토큰(레거시 인벤토리/업로드 경로)
  SHOPIFY_ACCESS_TOKEN  — 하위호환 토큰
  SHOPIFY_SHOP          — 숍 도메인 (예: myshop.myshopify.com)
"""
from __future__ import annotations

import logging
import os
from datetime import datetime
from typing import List, Optional

from src.seller_console.market_status import MarketStatusItem
from .base import MarketAdapter

logger = logging.getLogger(__name__)

def _access_token() -> str:
    return (os.getenv("SHOPIFY_AUTO_TOKEN") or os.getenv("SHOPIFY_ACCESS_TOKEN") or os.getenv("SHOPIFY_ADMIN_TOKEN") or "").strip()


def _api_active() -> bool:
    return bool(_access_token()) and bool(os.getenv("SHOPIFY_SHOP"))


def _dry_run() -> bool:
    return os.getenv("ADAPTER_DRY_RUN", "0") == "1"


def _base_url() -> str:
    shop = os.getenv("SHOPIFY_SHOP", "")
    api_version = os.getenv("SHOPIFY_API_VERSION", "2026-04")
    return f"https://{shop}/admin/api/{api_version}"


def _mask_name(name: str) -> str:
    """이름 마스킹 (첫 글자만 공개)."""
    if not name:
        return ""
    return name[0] + "*" * max(len(name) - 1, 0)


def _mask_phone(phone: str) -> str:
    """전화번호 마스킹 (뒤 4자리 마스킹)."""
    if not phone:
        return ""
    if len(phone) > 4:
        return phone[:-4] + "****"
    return "****"


def _gid_tail(gid: str) -> str:
    """gid://shopify/Order/12345 → '12345'."""
    return str(gid or "").rsplit("/", 1)[-1]


class ShopifyAdapter(MarketAdapter):
    """Shopify Admin API 어댑터 (Phase 130).

    API 키 없으면 stub 모드, ADAPTER_DRY_RUN=1 이면 dry-run 모드.
    """

    marketplace = "shopify"

    def fetch_inventory(self) -> List[MarketStatusItem]:
        """Shopify 상품 목록 조회."""
        if not _api_active():
            logger.warning("Shopify API 키 미설정 — stub 모드")
            return []

        if _dry_run():
            logger.info("ADAPTER_DRY_RUN=1 — Shopify fetch_inventory dry-run")
            return []

        try:
            import requests
            token = _access_token()
            resp = requests.get(
                f"{_base_url()}/products.json",
                headers={"X-Shopify-Access-Token": token, "Content-Type": "application/json"},
                params={"limit": 50, "status": "active"},
                timeout=10,
            )
            resp.raise_for_status()
            products = resp.json().get("products", [])
            items = []
            for p in products:
                variant = p.get("variants", [{}])[0]
                price_str = variant.get("price", "0") or "0"
                try:
                    price_krw = int(float(price_str))
                except (ValueError, TypeError):
                    price_krw = None
                items.append(MarketStatusItem(
                    marketplace="shopify",
                    product_id=str(p.get("id", "")),
                    state="active" if p.get("status") == "active" else "error",
                    sku=variant.get("sku") or None,
                    title=p.get("title"),
                    price_krw=price_krw,
                ))
            return items
        except Exception as exc:
            logger.warning("Shopify fetch_inventory 실패: %s", exc)
            return []

    def upload_product(self, product: dict) -> dict:
        """Shopify에 상품 등록.

        Args:
            product: 상품 데이터 dict (Shopify product 형식)

        Returns:
            등록 결과 dict
        """
        if not _api_active():
            return {"status": "stub", "detail": "SHOPIFY_AUTO_TOKEN/SHOPIFY_SHOP 미설정"}

        if _dry_run():
            return {"status": "dry_run", "detail": "ADAPTER_DRY_RUN=1 — API 호출 차단"}

        try:
            import requests
            token = _access_token()
            resp = requests.post(
                f"{_base_url()}/products.json",
                headers={"X-Shopify-Access-Token": token, "Content-Type": "application/json"},
                json={"product": product},
                timeout=10,
            )
            resp.raise_for_status()
            return {"status": "ok", "data": resp.json()}
        except Exception as exc:
            logger.warning("Shopify upload_product 실패: %s", exc)
            return {"status": "error", "detail": str(exc)}

    # ------------------------------------------------------------------
    # 주문수집 · 배송추적 (Phase 206) — GraphQL Admin API + client_credentials
    # ------------------------------------------------------------------
    def _market(self):
        """검증된 토큰 발급·GraphQL 실행을 담당하는 markets 어댑터 인스턴스."""
        if getattr(self, "_market_adapter", None) is None:
            from src.markets.adapters.shopify import ShopifyAdapter as _MarketShopify
            self._market_adapter = _MarketShopify()
        return self._market_adapter

    def _orders_configured(self) -> bool:
        """주문/배송용 자격증명 존재 여부(client_credentials 또는 직접 토큰)."""
        try:
            return bool(self._market().is_configured())
        except Exception:
            return False

    def fetch_orders(self, since: Optional[datetime] = None) -> list:
        """Shopify 주문 목록 조회 (GraphQL, 커서 페이지네이션).

        Args:
            since: 이 시각 이후 변경된 주문만 조회 (None이면 마켓 기본)

        Returns:
            통합 주문 dict 리스트 (자격증명 미설정·dry-run·실패 시 빈 리스트)
        """
        if not self._orders_configured():
            logger.warning("Shopify 자격증명 미설정 — fetch_orders stub")
            raise RuntimeError("Shopify 주문 조회를 완료하지 못했습니다. 설정과 연결 상태를 확인하세요.") from None
        if _dry_run():
            logger.info("ADAPTER_DRY_RUN=1 — Shopify fetch_orders dry-run")
            raise RuntimeError("Shopify 주문 조회를 완료하지 못했습니다. 설정과 연결 상태를 확인하세요.") from None

        search = ""
        if since is not None:
            try:
                search = f"updated_at:>={since.strftime('%Y-%m-%dT%H:%M:%SZ')}"
            except Exception:
                search = ""

        query = """
        query($q: String, $after: String) {
          orders(first: 50, after: $after, query: $q, sortKey: UPDATED_AT) {
            edges {
              node {
                id name createdAt processedAt cancelledAt
                displayFinancialStatus displayFulfillmentStatus
                totalPriceSet { shopMoney { amount currencyCode } }
                netPaymentSet { shopMoney { amount currencyCode } }
                totalShippingPriceSet { shopMoney { amount } }
                customer { firstName lastName }
                shippingAddress { phone city }
                lineItems(first: 50) {
                  edges { node { sku title quantity originalUnitPriceSet { shopMoney { amount } } } }
                }
              }
            }
            pageInfo { hasNextPage endCursor }
          }
        }
        """
        orders: list = []
        after: Optional[str] = None
        seen = set()
        try:
            for _ in range(20):  # 최대 1000건 안전 캡
                resp = self._market().graphql(query, {"q": search or None, "after": after})
                if not (200 <= resp.status_code < 300):
                    logger.warning("Shopify fetch_orders HTTP %s", resp.status_code)
                    raise ValueError("orders_http_error")
                body = resp.json() if callable(getattr(resp, "json", None)) else {}
                if body.get("errors"):
                    logger.warning("Shopify fetch_orders GraphQL 오류: %s", body["errors"])
                    raise ValueError("orders_graphql_error")
                conn = body["data"]["orders"]
                if not isinstance(conn.get("edges"), list):
                    raise ValueError("invalid_orders_response")
                for edge in conn.get("edges") or []:
                    node = edge.get("node") or {}
                    orders.append(self._shopify_order_to_unified(node))
                page = conn["pageInfo"]
                if type(page.get("hasNextPage")) is not bool:
                    raise ValueError("invalid_page_info")
                if not page["hasNextPage"]:
                    return orders
                after = page.get("endCursor")
                if not isinstance(after, str) or not after or after in seen:
                    raise ValueError("invalid_order_cursor")
                seen.add(after)
            raise ValueError("order_page_budget_exhausted")
        except Exception as exc:
            logger.warning("Shopify fetch_orders 실패: %s", type(exc).__name__)
            raise RuntimeError("Shopify 주문 조회가 완료되지 않아 저장하지 않았습니다.") from None

    def fetch_orders_unified(self, since=None, until=None) -> list:
        """OrderSyncService 호환 메서드 — fetch_orders() 위임."""
        return self.fetch_orders(since=since)

    def _shopify_order_to_unified(self, node: dict) -> dict:
        """Shopify GraphQL 주문 노드 → 통합 주문 dict 변환."""
        total = (((node.get("totalPriceSet") or {}).get("shopMoney")) or {})
        if not node.get("cancelledAt") and node.get("displayFinancialStatus") == "PARTIALLY_REFUNDED":
            # 환불 전 주문 합계로 대체하지 않는다.
            total = (node.get("netPaymentSet") or {}).get("shopMoney") or {}
            if total.get("amount") is None:
                total = {}
        shipping = (((node.get("totalShippingPriceSet") or {}).get("shopMoney")) or {})
        customer = node.get("customer") or {}
        full_name = ((customer.get("firstName") or "") + (customer.get("lastName") or "")).strip()
        ship_addr = node.get("shippingAddress") or {}

        items = []
        for edge in ((node.get("lineItems") or {}).get("edges") or []):
            li = edge.get("node") or {}
            unit = (((li.get("originalUnitPriceSet") or {}).get("shopMoney")) or {})
            items.append({
                "sku": li.get("sku") or "",
                "title": li.get("title", ""),
                "qty": li.get("quantity", 1),
                "unit_price_krw": unit.get("amount") if unit.get("amount") is not None else "0",
            })

        return {
            "order_id": _gid_tail(node.get("id", "")),
            "marketplace": "shopify",
            "status": self._map_order_status(
                str(node.get("displayFinancialStatus") or ""),
                str(node.get("displayFulfillmentStatus") or ""),
                bool(node.get("cancelledAt")),
            ),
            "placed_at": node.get("createdAt", ""),
            "paid_at": node.get("processedAt", "") or "",
            "buyer_name_masked": _mask_name(full_name),
            "buyer_phone_masked": _mask_phone(ship_addr.get("phone", "") or ""),
            "buyer_address_masked": ship_addr.get("city", "") or "",
            "total_krw": total.get("amount", "0") if total.get("amount") is not None else "0",
            "shipping_fee_krw": shipping.get("amount", "0") if shipping.get("amount") is not None else "0",
            "order_name": node.get("name", ""),
            "currency": total.get("currencyCode", "") or "",
            "items": items,
            "raw": node,
        }

    def _map_order_status(self, financial: str, fulfillment: str, cancelled: bool) -> str:
        """Shopify 재무/배송 상태 → 통합 상태 매핑."""
        if cancelled:
            return "canceled"
        fin = (financial or "").upper()
        ful = (fulfillment or "").upper()
        if fin == "REFUNDED":
            return "returned"
        if ful == "FULFILLED":
            return "delivered"
        if fin in ("PAID", "PARTIALLY_REFUNDED"):
            return "paid"
        return "new"

    def update_tracking(self, order_id: str, courier: str = "", tracking_no: str = "", *, before_send=None, expected_sku=None, single_unit=False) -> bool:
        """Shopify 주문에 운송장 등록 (GraphQL fulfillmentCreateV2).

        주문의 open fulfillmentOrder를 조회해 운송장 정보로 이행(fulfillment) 생성.
        출고 직전 차단은 DispatchBlocked, 결과 불명은 TrackingUnconfirmed. 명시적 거절은 False.
        """
        from src.markets.adapters.shopify import DispatchBlocked

        def blocked(reason: str) -> bool:
            # 주문 서비스에는 차단 사유를 전달하고 직접 호출의 bool 계약은 유지한다.
            if before_send is not None:
                raise DispatchBlocked(reason)
            return False

        if not self._orders_configured():
            logger.warning("Shopify 자격증명 미설정 — update_tracking stub")
            return blocked("auth")
        if _dry_run():
            logger.info("ADAPTER_DRY_RUN=1 — Shopify update_tracking dry-run (%s)", order_id)
            return True

        gid = order_id if str(order_id).startswith("gid://") else f"gid://shopify/Order/{order_id}"
        try:
            fo_query = """
            query($id: ID!, $single: Boolean!) {
              order(id: $id) {
                cancelledAt displayFinancialStatus
                displayFulfillmentStatus @include(if: $single)
                fulfillments(first: 1) @include(if: $single) { id }
                lineItems(first: 2) @include(if: $single) {
                  pageInfo { hasNextPage }
                  nodes { sku quantity }
                }
                netPaymentSet { shopMoney { amount currencyCode } }
                fulfillmentOrders(first: 10) {
                  pageInfo { hasNextPage }
                  edges { node {
                    id status
                    lineItems(first: 100) {
                      pageInfo { hasNextPage }
                      nodes { id remainingQuantity requiresShipping sku }
                    }
                  } }
                }
              }
            }
            """
            resp = self._market().graphql(fo_query, {"id": gid, "single": single_unit})
            if not (200 <= resp.status_code < 300):
                logger.warning("Shopify fulfillmentOrders HTTP %s", resp.status_code)
                return blocked("auth" if resp.status_code in (401, 403) else "lookup")
            body = resp.json() if callable(getattr(resp, "json", None)) else {}
            if body.get("errors"):
                logger.warning("Shopify fulfillmentOrders 오류")
                return blocked("lookup")
            order = ((body.get("data") or {}).get("order") or {})
            from decimal import Decimal
            payment = (order.get("netPaymentSet") or {}).get("shopMoney") or {}
            paid = Decimal(str(payment.get("amount")))
            if (order.get("cancelledAt") or order.get("displayFinancialStatus") not in ("PAID", "PARTIALLY_REFUNDED")
                    or payment.get("currencyCode") != "KRW" or not paid.is_finite() or paid <= 0):
                return blocked("payment")
            connection = order["fulfillmentOrders"]
            if connection["pageInfo"]["hasNextPage"] is not False:
                return blocked("items")
            if single_unit:
                # 남은 수량 1개만으로는 이전 소포의 송장 재사용을 막을 수 없다.
                original = order["lineItems"]
                items = original["nodes"]
                if (order.get("displayFulfillmentStatus") != "UNFULFILLED"
                        or order.get("fulfillments") != [] or len(connection["edges"]) != 1
                        or original["pageInfo"]["hasNextPage"] is not False or len(items) != 1
                        or items[0].get("sku") != expected_sku or type(items[0].get("quantity")) is not int
                        or items[0]["quantity"] != 1):
                    return blocked("items")
            groups = []
            for edge in connection["edges"]:
                fo = edge["node"]
                if fo["status"] in ("CLOSED", "CANCELLED"):
                    continue
                lines = fo["lineItems"]
                if fo["status"] != "OPEN" or not fo["id"] or lines["pageInfo"]["hasNextPage"] is not False:
                    return blocked("items")
                remaining = []
                for line in lines["nodes"]:
                    qty = line["remainingQuantity"]
                    if type(qty) is not int or qty < 0 or type(line["requiresShipping"]) is not bool:
                        return blocked("items")
                    if qty and line["requiresShipping"]:
                        if expected_sku is not None and line.get("sku") != expected_sku:
                            return blocked("items")
                        if not line["id"]:
                            return blocked("items")
                        remaining.append({"id": line["id"], "quantity": qty})
                if remaining:
                    groups.append({"fulfillmentOrderId": fo["id"], "fulfillmentOrderLineItems": remaining})
            if len(groups) != 1:
                return blocked("split" if groups else "no_open")

            if single_unit:
                units = groups[0]["fulfillmentOrderLineItems"]
                if not expected_sku or len(units) != 1 or units[0]["quantity"] != 1:
                    return blocked("items")

            mutation = """
            mutation($fulfillment: FulfillmentV2Input!) {
              fulfillmentCreateV2(fulfillment: $fulfillment) {
                fulfillment { id status }
                userErrors { field message }
              }
            }
            """
            tracking_info: dict = {}
            if tracking_no:
                tracking_info["number"] = tracking_no
            if courier:
                tracking_info["company"] = courier
            variables = {
                "fulfillment": {
                    "lineItemsByFulfillmentOrder": groups,
                    "trackingInfo": tracking_info,
                    "notifyCustomer": False,
                }
            }
        except DispatchBlocked:
            raise
        except Exception as exc:
            logger.warning("Shopify 출고 전 조회 실패: %s", type(exc).__name__)
            return blocked("lookup")

        from ..orders.tracking_claim import TrackingUnconfirmed
        try:
            resp2 = self._market().graphql(mutation, variables, single_attempt=True, before_send=before_send)
            if not 200 <= resp2.status_code < 300:
                if 400 <= resp2.status_code < 500 and resp2.status_code not in (408, 409):
                    return False
                raise TrackingUnconfirmed()
            body2 = resp2.json()
            if body2.get("errors"):
                raise TrackingUnconfirmed()
            result = body2["data"]["fulfillmentCreateV2"]
            errors = result["userErrors"]
            fulfillment = result["fulfillment"]
            if (fulfillment is None and isinstance(errors, list) and errors
                    and all(isinstance(e, dict) and e.get("message") for e in errors)):
                return False
            if errors == [] and fulfillment.get("status") == "SUCCESS":
                fid = fulfillment.get("id")
                if isinstance(fid, str) and fid.strip():
                    return True
        except DispatchBlocked:
            raise
        except TrackingUnconfirmed:
            raise
        except Exception as exc:
            logger.warning("Shopify 출고 응답 확인 실패: %s", type(exc).__name__)
            raise TrackingUnconfirmed() from None
        raise TrackingUnconfirmed()

    def health_check(self) -> dict:
        """Shopify API 상태 확인."""
        if not _api_active():
            return {
                "status": "missing",
                "detail": "SHOPIFY_AUTO_TOKEN/SHOPIFY_SHOP 미설정",
                "hint": "https://partners.shopify.com 에서 Private App 생성",
            }

        if _dry_run():
            return {"status": "dry_run", "detail": "ADAPTER_DRY_RUN=1"}

        try:
            import requests
            token = _access_token()
            resp = requests.get(
                f"{_base_url()}/shop.json",
                headers={"X-Shopify-Access-Token": token},
                timeout=5,
            )
            if resp.status_code == 200:
                return {"status": "ok", "detail": "Shopify API 연결 성공"}
            return {"status": "fail", "detail": f"HTTP {resp.status_code}"}
        except Exception as exc:
            logger.warning("Shopify health_check 실패: %s", exc)
            return {"status": "fail", "detail": str(exc)}
