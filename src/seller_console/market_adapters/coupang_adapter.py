"""src/seller_console/market_adapters/coupang_adapter.py — 쿠팡 윙 어댑터 (Phase 128).

실 API 연동: 쿠팡 윙 OpenAPI HMAC-SHA256 서명.
상품 기능은 stub 상태를 반환하며, 주문은 자격 누락 시 명시적으로 실패합니다.
ADAPTER_DRY_RUN=1 시 실 API 호출 없이 dry-run 응답 반환.

환경변수:
  COUPANG_VENDOR_ID    — 쿠팡 벤더 ID
  COUPANG_ACCESS_KEY   — 액세스 키
  COUPANG_SECRET_KEY   — 시크릿 키
  ADAPTER_DRY_RUN      — 1 이면 실 API 호출 차단 (테스트용)
"""
from __future__ import annotations

import hashlib
import hmac
import logging

from src.market_relay import RelayHostDenied, RelayRequired, relay_request
import os
from datetime import datetime, timezone
from typing import List, Optional
from urllib.parse import urlencode

from src.seller_console.market_status import MarketStatusItem
from .base import MarketAdapter

logger = logging.getLogger(__name__)

_BASE_URL = "https://api-gateway.coupang.com"


def _api_active() -> bool:
    return all(os.getenv(v) for v in ["COUPANG_VENDOR_ID", "COUPANG_ACCESS_KEY", "COUPANG_SECRET_KEY"])


def _dry_run() -> bool:
    return os.getenv("ADAPTER_DRY_RUN", "0") == "1"


def _hmac_sign(method: str, url_path: str, query: str = "", *, credentials=None) -> dict:
    """쿠팡 HMAC-SHA256 서명 헤더 생성.

    Returns:
        Authorization 헤더를 포함한 dict
    """
    access_key, secret_key = credentials or (
        os.getenv("COUPANG_ACCESS_KEY", "").strip(), os.getenv("COUPANG_SECRET_KEY", "").strip())

    dt = datetime.now(tz=timezone.utc)
    # 쿠팡 윙 OpenAPI 규격: 2자리 연도 (%y) 사용 (예: 261023T143512Z)
    # 참고: https://developers.coupang.com/doc/OpenAPI_v2_20230427.pdf
    datetime_str = dt.strftime("%y%m%dT%H%M%SZ")
    # HMAC 서명: 날짜시간 + HTTP메서드 + 경로 + 쿼리 (순서 고정)
    message = f"{datetime_str}{method}{url_path}{query}"
    signature = hmac.new(
        secret_key.encode("utf-8"),
        message.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    auth = (
        f"CEA algorithm=HmacSHA256, access-key={access_key}, "
        f"signed-date={datetime_str}, signature={signature}"
    )
    return {
        "Authorization": auth,
        "Content-Type": "application/json;charset=UTF-8",
    }


def _stub_response(action: str = "fetch_inventory") -> dict:
    return {
        "status": "stub",
        "action": action,
        "detail": "COUPANG_VENDOR_ID/ACCESS_KEY/SECRET_KEY 미설정 — stub 모드",
    }


def _dry_run_response(action: str = "upload_product") -> dict:
    return {
        "status": "dry_run",
        "action": action,
        "detail": "ADAPTER_DRY_RUN=1 — 실제 API 호출 차단됨",
    }


class CoupangAdapter(MarketAdapter):
    """쿠팡 윙 OpenAPI 어댑터 (Phase 128).

    API 키 없으면 stub 모드, ADAPTER_DRY_RUN=1 이면 dry-run 모드.
    """

    marketplace = "coupang"
    requires_shipment_box = True
    order_credentials = None

    def _order_sign(self, method, path, query=""):
        if self.order_credentials:
            return _hmac_sign(method, path, query, credentials=self.order_credentials[:2])
        return _hmac_sign(method, path, query)

    def _order_vendor(self):
        return self.order_credentials[2] if self.order_credentials else os.getenv("COUPANG_VENDOR_ID", "")

    def __init__(self) -> None:
        self.is_active = _api_active()

    def fetch_inventory(self) -> List[MarketStatusItem]:
        """쿠팡 API에서 재고/상품 상태 조회."""
        if not _api_active():
            logger.warning("쿠팡 API 키 미설정 — stub 모드")
            return []

        if _dry_run():
            logger.info("ADAPTER_DRY_RUN=1 — 쿠팡 fetch_inventory dry-run")
            return []

        vendor_id = os.getenv("COUPANG_VENDOR_ID", "")
        url_path = f"/v2/providers/seller_api/apis/api/v1/marketplace/seller-products"
        try:
            import requests
            headers = _hmac_sign("GET", url_path)
            resp = relay_request("GET", f"{_BASE_URL}{url_path}",
                headers=headers,
                params={"vendorId": vendor_id, "status": "APPROVED"},
                timeout=10, market="coupang",
            )
            resp.raise_for_status()
            data = resp.json()
            items = []
            for p in data.get("data", []):
                items.append(MarketStatusItem(
                    marketplace="coupang",
                    product_id=str(p.get("sellerProductId", "")),
                    state="active" if p.get("statusName") == "승인완료" else "error",
                    sku=str(p.get("sellerProductCode", "")) or None,
                    title=p.get("sellerProductName"),
                    price_krw=int(p.get("salePrice", 0)) or None,
                ))
            return items
        except Exception as exc:
            logger.warning("쿠팡 fetch_inventory 실패: %s", exc)
            return []

    def upload_product(self, product: dict) -> dict:
        """쿠팡에 상품 등록.

        Args:
            product: 상품 데이터 dict

        Returns:
            등록 결과 dict
        """
        if not _api_active():
            return _stub_response("upload_product")

        if _dry_run():
            return _dry_run_response("upload_product")

        url_path = "/v2/providers/seller_api/apis/api/v1/marketplace/seller-products"
        try:
            import requests
            import json
            headers = _hmac_sign("POST", url_path)
            resp = relay_request("POST", f"{_BASE_URL}{url_path}",
                headers=headers,
                json=product,
                timeout=10, market="coupang",
            )
            resp.raise_for_status()
            return {"status": "ok", "data": resp.json()}
        except Exception as exc:
            logger.warning("쿠팡 upload_product 실패: %s", exc)
            return {"status": "error", "detail": str(exc)}

    def update_price(self, sku: str, new_price_krw: int) -> dict:
        """쿠팡 상품 가격 업데이트 (Phase 136).

        쿠팡 윙 OpenAPI:
            PUT /v2/providers/seller_api/apis/api/v1/marketplace/seller-products/{vendorItemId}/prices

        SKU로 vendorItemId를 조회한 뒤 가격을 업데이트합니다.

        Args:
            sku: 상품 SKU
            new_price_krw: 새 판매가 (원)

        Returns:
            {"updated": True|False, "reason": str, ...}
        """
        if not _api_active():
            return {"updated": False, "reason": "missing_credentials"}

        if _dry_run():
            logger.info("ADAPTER_DRY_RUN=1 — 쿠팡 update_price 차단: %s → %d원", sku, new_price_krw)
            return {"updated": False, "_dry_run": True, "sku": sku, "price": new_price_krw}

        vendor_id = os.getenv("COUPANG_VENDOR_ID", "")
        # Step 1: SKU로 vendorItemId 조회
        vendor_item_id = self._find_vendor_item_id(sku, vendor_id)
        if not vendor_item_id:
            logger.warning("쿠팡 vendorItemId 조회 실패: sku=%s", sku)
            return {"updated": False, "reason": "vendor_item_not_found", "sku": sku}

        # Step 2: 가격 업데이트
        url_path = (
            f"/v2/providers/seller_api/apis/api/v1/marketplace/"
            f"seller-products/{vendor_item_id}/prices"
        )
        try:
            import requests
            from src.uploaders.coupang_uploader import CoupangUploader as _CU
            headers = _hmac_sign("PUT", url_path)
            resp = relay_request("PUT", f"{_BASE_URL}{url_path}",
                headers=headers,
                json={"vendorItemId": vendor_item_id, "salePrice": new_price_krw,
                      "originalPrice": _CU.list_price(new_price_krw)},   # 정가 = 판매가 × (1+표시 할인율)
                timeout=10, market="coupang",
            )
            if resp.status_code in (200, 201):
                logger.info("쿠팡 가격 업데이트 성공: %s → %d원", sku, new_price_krw)
                return {"updated": True, "sku": sku, "price": new_price_krw, "marketplace_response": resp.json()}
            logger.warning("쿠팡 가격 업데이트 실패 HTTP %s: %s", resp.status_code, resp.text[:200])
            return {"updated": False, "reason": f"HTTP {resp.status_code}", "sku": sku}
        except Exception as exc:
            logger.warning("쿠팡 update_price 오류 (%s): %s", sku, exc)
            return {"updated": False, "reason": str(exc), "sku": sku}

    def _find_vendor_item_id(self, sku: str, vendor_id: str) -> Optional[str]:
        """SKU로 쿠팡 vendorItemId 조회."""
        url_path = "/v2/providers/seller_api/apis/api/v1/marketplace/seller-products"
        try:
            import requests
            headers = _hmac_sign("GET", url_path)
            resp = relay_request("GET", f"{_BASE_URL}{url_path}",
                headers=headers,
                params={"vendorId": vendor_id, "sellerProductCode": sku},
                timeout=10, market="coupang",
            )
            if resp.status_code == 200:
                for product in resp.json().get("data", []):
                    for item in product.get("items", []):
                        if item.get("sellerProductItemCode") == sku or product.get("sellerProductCode") == sku:
                            return str(item.get("vendorItemId", ""))
        except Exception as exc:
            logger.warning("쿠팡 vendorItemId 조회 오류: %s", exc)
        return None

    def fetch_orders_unified(self, since=None, until=None) -> list:
        """Primary-account v5 orders; invalid rows abort before any local upsert."""
        from src.seller_console.orders.coupang_reader import normalize
        rows = self.fetch_orders(created_at_from=since, created_at_to=until)
        try:
            return [normalize(row) for row in rows]
        except Exception:
            raise RuntimeError("쿠팡 주문 응답을 확인할 수 없습니다. 저장하지 않았습니다.") from None

    def update_tracking(self, order_id: str, shipment_box_id: str = None, courier: str = "", tracking_no: str = "", *, vendor_item_ids=()) -> dict:
        """쿠팡 운송장 등록 — `{ok, http_status, body, error}` (F45).

        ## 왜 dict인가

        예전엔 `bool`이었고 **실패 사유(응답 원문)를 로그로만** 흘렸다. 화면엔
        「실패」 석 자도 아니고 **「성공」**이 떴다(호출부가 우리 DB 성공으로 덮었다).
        원문이 화면에 와야 무엇이 틀렸는지 사람이 안다 — **F41과 같은 규율**이다.

        `body`는 **마스킹 후 300자**. 분리배송 및 식별자가 불완전한 주문은 보내지 않는다.
        """
        if not self.is_active:
            return {"ok": False, "http_status": None, "body": "",
                    "error": "쿠팡 자격증명이 설정되지 않았습니다"}

        if _dry_run():
            return {"ok": False, "error": "시험 모드라 전송하지 않았습니다."}

        # https://developers.coupang.com/en/api/shipments/uploading-waybills
        vendor_id = self._order_vendor()
        url_path = f"/v2/providers/openapi/apis/api/v4/vendors/{vendor_id}/orders/invoices"
        from src.seller_console.orders.coupang_reader import identifier
        try:
            oid = int(identifier(order_id))
            box_id = int(identifier(shipment_box_id))
            ids = [int(identifier(raw)) for raw in vendor_item_ids]
            if not vendor_id or not ids or len(set(ids)) != len(ids):
                raise ValueError()
        except (TypeError, ValueError):
            return {"ok": False, "error": "묶음배송번호와 상품번호를 확인하세요. 주문을 다시 동기화하세요."}
        attempted = False
        try:
            headers = self._order_sign("POST", url_path)
            payload = {"vendorId": vendor_id, "orderSheetInvoiceApplyDtos": [
                {"shipmentBoxId": box_id, "orderId": oid, "vendorItemId": vid,
                 "deliveryCompanyCode": courier, "invoiceNumber": tracking_no,
                 "splitShipping": False, "preSplitShipped": False, "estimatedShippingDate": ""}
                for vid in ids]}
            attempted = True
            resp = relay_request("POST", f"{_BASE_URL}{url_path}", headers=headers, json=payload,
                                 timeout=10, market="coupang", key=vendor_id, retries=0)
            rejected = 400 <= resp.status_code < 500 and resp.status_code not in (408, 409)
            if resp.status_code == 200:
                decoded = resp.json()
                data = decoded.get("data") or {}
                cases = data.get("responseList")
                rejected = isinstance(cases, list) and bool(cases) and all(
                    str(c.get("shipmentBoxId")) == str(box_id) and c.get("succeed") is False
                    and c.get("retryRequired") is not True for c in cases)
                if (str(decoded.get("code")) == "200" and str(data.get("responseCode")) == "0"
                        and isinstance(cases, list) and cases and all(
                            str(c.get("shipmentBoxId")) == str(box_id) and c.get("succeed") is True
                            and c.get("retryRequired") is not True for c in cases)):
                    return {"ok": True, "http_status": 200, "body": "", "error": ""}
            # 실패 원문은 **로그에 전문, 화면에 300자**(F41 규율). 마스킹은 항상 거친다 —
            #   쿠팡이 우리 요청을 되울려 주면 거기에 자격증명이 섞일 수 있다.
            from src.utils.secret_mask import mask_text
            raw = mask_text(resp.text or "", secrets=(self.order_credentials or
                (os.getenv("COUPANG_SECRET_KEY", ""), os.getenv("COUPANG_ACCESS_KEY", ""))))
            logger.warning("쿠팡 운송장 등록 실패 HTTP %s: %s", resp.status_code, raw[:2000])
            return {
                "ok": False,
                "http_status": resp.status_code,
                "tracking_unknown": not rejected,
                "body": raw[:300] if raw.strip() else "본문을 주지 않았습니다(빈 응답)",
                "error": f"쿠팡 운송장 등록을 확인하지 못했습니다. 재전송 전 윙에서 확인하세요 (HTTP {resp.status_code})",
            }
        except (RelayRequired, RelayHostDenied):
            raise
        except Exception as exc:
            logger.warning("쿠팡 update_tracking 오류: %s", type(exc).__name__)
            return {"ok": False, "http_status": None, "body": "", "tracking_unknown": attempted,
                    "error": f"쿠팡 호출 중 오류: {type(exc).__name__}"}

    def _order_request(self, method, path, params=None, payload=None):
        query = urlencode(params or {})
        resp = relay_request(method, f"{_BASE_URL}{path}",
            headers=self._order_sign(method, path, query), params=params, json=payload,
            timeout=20, market="coupang", key=self._order_vendor(), retries=0)
        resp.raise_for_status()
        return resp.json()

    def fetch_orders(self, created_at_from=None, created_at_to=None, *, box_group=None) -> list:
        """Read all six v5 states and pages within a bounded, explicit time window."""
        if not self.order_credentials and not _api_active():
            raise RuntimeError("쿠팡 주문 자격증명이 설정되지 않았습니다.")
        if _dry_run():
            raise RuntimeError("시험 모드에서는 실제 주문을 동기화하지 않습니다.")
        from src.seller_console.orders.coupang_reader import fetch
        try:
            self.split_ids = set()
            return fetch(self._order_request, self._order_vendor(), since=created_at_from,
                         until=created_at_to, split_ids=self.split_ids, box_group=box_group)
        except Exception:
            raise RuntimeError("쿠팡 주문 조회가 완료되지 않았습니다. 저장하지 않았습니다.") from None

    def health_check(self) -> dict:
        """쿠팡 API 상태 확인."""
        if not _api_active():
            return {
                "status": "missing",
                "detail": "COUPANG_VENDOR_ID/ACCESS_KEY/SECRET_KEY 미설정",
                "hint": "https://wing.coupang.com 에서 API 키 발급",
            }

        if _dry_run():
            return {"status": "dry_run", "detail": "ADAPTER_DRY_RUN=1"}

        try:
            vendor_id = os.getenv("COUPANG_VENDOR_ID", "").strip()
            # 연결 확인용: 셀러 상품 목록 1건 조회(상품 등록 키가 가진 권한과 동일 — 권한 false-403 방지).
            url_path = "/v2/providers/seller_api/apis/api/v1/marketplace/seller-products"
            query = f"vendorId={vendor_id}&maxPerPage=1"
            import requests
            headers = _hmac_sign("GET", url_path, query)
            resp = relay_request("GET", f"{_BASE_URL}{url_path}?{query}", headers=headers, timeout=5, market="coupang")
            if resp.status_code == 200:
                return {"status": "ok", "detail": "쿠팡 API 연결 성공"}
            body = (resp.text or "").strip().replace("\n", " ")[:300]
            low = body.lower()
            hint = ""
            if resp.status_code == 401:
                hint = "COUPANG_ACCESS_KEY/SECRET_KEY 값을 확인하세요(앞뒤 공백 없이 정확히)."
            elif "ip address" in low and "not allowed" in low:
                # 쿠팡 IP 허용목록 차단 — 서버 IP를 Wing에 등록해야 함
                import re as _re
                m = _re.search(r"ip address\s+([0-9.]+)", body, _re.IGNORECASE)
                ip = m.group(1) if m else "이 서버 IP"
                hint = (f"이 서버 IP({ip})가 쿠팡 허용목록에 없습니다. 쿠팡 Wing → 오픈API 발급/관리 →"
                        f" 'API 호출 허용 IP'에 {ip} 를 등록하세요. (키는 정상)")
            elif resp.status_code == 403:
                hint = "쿠팡 Wing에서 해당 API 권한/허용 IP를 확인하세요. Vendor ID가 이 키의 업체와 일치하는지도 확인."
            elif resp.status_code == 404:
                hint = "COUPANG_VENDOR_ID 값이 올바른지(A+숫자 형식) 확인하세요."
            return {"status": "fail", "detail": f"HTTP {resp.status_code}: {body}", "hint": hint}
        except Exception as exc:
            logger.warning("쿠팡 health_check 실패: %s", exc)
            return {"status": "fail", "detail": str(exc)}
