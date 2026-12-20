"""src/seller_console/market_adapters/smartstore_adapter.py — 스마트스토어 어댑터 (Phase 128).

실 API 연동: 네이버 커머스 API OAuth 2.0 client_credentials.
환경변수 미설정 시 stub 모드 자동 폴백.
ADAPTER_DRY_RUN=1 시 실 API 호출 없이 dry-run 응답 반환.

환경변수:
  NAVER_COMMERCE_CLIENT_ID       — 네이버 커머스 API 클라이언트 ID
  NAVER_COMMERCE_CLIENT_SECRET   — 클라이언트 시크릿
  ADAPTER_DRY_RUN                — 1 이면 실 API 호출 차단 (테스트용)
"""
from __future__ import annotations

import logging
import os
import time
from typing import List, Optional

from src.seller_console.market_status import MarketStatusItem
# F45 실측(2026-09-21): `relay_request`가 **함수 안에서만** import돼 있었고(토큰 발급 함수),
#   `update_tracking`·상품조회는 그 이름을 **모듈 스코프에서 맨 채로** 썼다 → 호출 즉시
#   `NameError` → `except`가 삼키고 False. **스마트스토어 운송장 등록은 한 번도 성공한 적이 없다.**
#   그런데 호출부가 `sheets_ok or api_ok`였던 탓에 화면엔 「성공」이 떴다.
#   쿠팡 어댑터와 같은 방식(모듈 최상단 import)으로 맞춘다.
from src.market_relay import RelayHostDenied, RelayRequired, relay_request
from .base import MarketAdapter

logger = logging.getLogger(__name__)

_NAVER_AUTH_URL = "https://api.commerce.naver.com/external/v1/oauth2/token"
_NAVER_BASE_URL = "https://api.commerce.naver.com"

# 토큰 캐시 (메모리)
_token_cache: dict = {}


def _naver_creds() -> tuple[str, str]:
    """네이버 커머스 자격증명(client_id, client_secret).

    인앱 연결/Render 환경변수 명명 혼용을 흡수: NAVER_COMMERCE_* 우선,
    없으면 NAVER_CLIENT_* 폴백.
    """
    # Y15 P0-3: `NAVER_CLIENT_*`(서버 = 네이버 로그인 OAuth)로 떨어지지 않는다 — 커머스 이름만
    client_id = os.getenv("NAVER_COMMERCE_CLIENT_ID", "")
    client_secret = os.getenv("NAVER_COMMERCE_CLIENT_SECRET", "")
    return (client_id or "").strip(), (client_secret or "").strip()


def _api_active() -> bool:
    client_id, client_secret = _naver_creds()
    return bool(client_id and client_secret)


def _naver_signature(client_id: str, client_secret: str, timestamp_ms: str) -> Optional[str]:
    """네이버 커머스 API 전자서명 생성.

    규칙: bcrypt(password=f"{client_id}_{timestamp}", salt=client_secret) → base64.
    client_secret 은 네이버가 발급한 bcrypt salt($2a$…) 그대로 사용한다.
    """
    try:
        import base64
        import bcrypt
    except Exception as exc:  # pragma: no cover - bcrypt 미설치
        logger.warning("bcrypt 임포트 실패 — 네이버 서명 불가: %s", exc)
        return None
    try:
        password = f"{client_id}_{timestamp_ms}".encode("utf-8")
        hashed = bcrypt.hashpw(password, client_secret.encode("utf-8"))
        return base64.b64encode(hashed).decode("utf-8")
    except Exception as exc:
        logger.warning("네이버 전자서명 생성 실패(시크릿 형식 확인 필요): %s", exc)
        return None


def _dry_run() -> bool:
    return os.getenv("ADAPTER_DRY_RUN", "0") == "1"


def _get_access_token() -> Optional[str]:
    """OAuth 2.0 client_credentials로 액세스 토큰 발급/갱신."""
    now = time.time()
    client_id, client_secret = _naver_creds()
    cache_key = ("smartstore", client_id)
    cached = _token_cache.get(cache_key)
    if cached and cached.get("expires_at", 0) > now + 60:
        return cached["access_token"]

    # 네이버 커머스 API는 client_secret 평문이 아니라 bcrypt 전자서명을 요구한다.
    timestamp = str(int(now * 1000))
    sign = _naver_signature(client_id, client_secret, timestamp)
    if not sign:
        _token_cache["last_error"] = "전자서명 생성 실패 — Client Secret이 '$2a$…' 형식인지 확인하세요."
        logger.warning("스마트스토어 토큰 발급 실패: 전자서명 생성 불가(시크릿 형식 확인)")
        return None

    try:
        # v87-S7: 토큰 발급도 릴레이 경유(단일 관문). 오너 실측에서 이 경로만 직결로 남아
        #   커머스API센터에 릴레이 IP를 등록했는데도 GW.IP_NOT_ALLOWED가 났다.
        from src.market_relay import relay_request
        resp = relay_request(
            "POST", _NAVER_AUTH_URL,
            data={
                "grant_type": "client_credentials",
                "client_id": client_id,
                "timestamp": timestamp,
                "client_secret_sign": sign,
                "type": "SELF",
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=10, market="smartstore", key=str(client_id or ""),
        )
        if resp.status_code != 200:
            body = (resp.text or "").strip().replace("\n", " ")[:200]
            _token_cache["last_error"] = f"HTTP {resp.status_code}: {body}"
            logger.warning("스마트스토어 토큰 발급 실패 HTTP %s: %s", resp.status_code, body)
            return None
        token_data = resp.json()
        access_token = token_data.get("access_token")
        expires_in = int(token_data.get("expires_in", 3600))
        _token_cache[cache_key] = {
            "access_token": access_token,
            "expires_at": now + expires_in,
        }
        _token_cache.pop("last_error", None)
        logger.info("스마트스토어 OAuth 토큰 발급 성공")
        return access_token
    except Exception as exc:
        _token_cache["last_error"] = str(exc)
        logger.warning("스마트스토어 토큰 발급 실패: %s", exc)
        return None


def _stub_response(action: str = "fetch_inventory") -> dict:
    return {
        "status": "stub",
        "action": action,
        "detail": "NAVER_COMMERCE_CLIENT_ID/SECRET 미설정 — stub 모드",
    }


def _dry_run_response(action: str = "upload_product") -> dict:
    return {
        "status": "dry_run",
        "action": action,
        "detail": "ADAPTER_DRY_RUN=1 — 실제 API 호출 차단됨",
    }


class SmartStoreAdapter(MarketAdapter):
    """스마트스토어 네이버 커머스 API 어댑터 (Phase 128)."""

    marketplace = "smartstore"
    order_store = None

    def _order_token(self):
        if self.order_store:
            return self.order_store._get_access_token()
        return _get_access_token()

    def __init__(self) -> None:
        self.is_active = _api_active()

    def fetch_inventory(self) -> List[MarketStatusItem]:
        """스마트스토어 API에서 상품 목록 조회."""
        if not _api_active():
            logger.warning("스마트스토어 API 키 미설정 — stub 모드")
            return []

        if _dry_run():
            logger.info("ADAPTER_DRY_RUN=1 — 스마트스토어 fetch_inventory dry-run")
            return []

        token = _get_access_token()
        if not token:
            return []

        try:
            import requests
            resp = relay_request("GET", f"{_NAVER_BASE_URL}/external/v2/products",
                headers={"Authorization": f"Bearer {token}"},
                params={"size": 50, "page": 1},
                timeout=10, market="smartstore",
            )
            resp.raise_for_status()
            data = resp.json()
            items = []
            for p in data.get("contents", []):
                items.append(MarketStatusItem(
                    marketplace="smartstore",
                    product_id=str(p.get("originProductNo", "")),
                    state="active" if p.get("saleStatus") == "ON_SALE" else "suspended",
                    sku=str(p.get("channelProducts", [{}])[0].get("channelProductNo", "")) or None,
                    title=p.get("name"),
                    price_krw=int(p.get("salePrice", 0)) or None,
                ))
            return items
        except Exception as exc:
            logger.warning("스마트스토어 fetch_inventory 실패: %s", exc)
            return []

    def upload_product(self, product: dict) -> dict:
        """스마트스토어에 상품 등록."""
        if not _api_active():
            return _stub_response("upload_product")

        if _dry_run():
            return _dry_run_response("upload_product")

        token = _get_access_token()
        if not token:
            return {"status": "error", "detail": "토큰 발급 실패"}

        try:
            import requests
            resp = relay_request("POST", f"{_NAVER_BASE_URL}/external/v2/products",
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                json=product,
                timeout=10, market="smartstore",
            )
            resp.raise_for_status()
            return {"status": "ok", "data": resp.json()}
        except Exception as exc:
            logger.warning("스마트스토어 upload_product 실패: %s", exc)
            return {"status": "error", "detail": str(exc)}

    def update_price(self, sku: str, new_price_krw: int) -> dict:
        """스마트스토어 상품 가격 업데이트 (Phase 136).

        네이버 커머스 API:
            PUT /external/v2/products/{originProductNo}/sale-price

        Args:
            sku: 상품 SKU (originProductNo 또는 sellerProductId로 사용)
            new_price_krw: 새 판매가 (원)

        Returns:
            {"updated": True|False, "reason": str, ...}
        """
        if not _api_active():
            return {"updated": False, "reason": "missing_credentials"}

        if _dry_run():
            logger.info("ADAPTER_DRY_RUN=1 — 스마트스토어 update_price 차단: %s → %d원", sku, new_price_krw)
            return {"updated": False, "_dry_run": True, "sku": sku, "price": new_price_krw}

        token = _get_access_token()
        if not token:
            return {"updated": False, "reason": "token_error", "sku": sku}

        # originProductNo 조회
        origin_no = self._find_origin_product_no(sku, token)
        if not origin_no:
            logger.warning("스마트스토어 originProductNo 조회 실패: sku=%s", sku)
            return {"updated": False, "reason": "product_not_found", "sku": sku}

        try:
            import requests
            resp = relay_request("PATCH", f"{_NAVER_BASE_URL}/external/v2/products/{origin_no}/sale-price",
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                json={"salePrice": new_price_krw},
                timeout=10, market="smartstore",
            )
            if resp.status_code in (200, 204):
                logger.info("스마트스토어 가격 업데이트 성공: %s → %d원", sku, new_price_krw)
                return {"updated": True, "sku": sku, "price": new_price_krw}
            logger.warning("스마트스토어 가격 업데이트 실패 HTTP %s: %s", resp.status_code, resp.text[:200])
            return {"updated": False, "reason": f"HTTP {resp.status_code}", "sku": sku}
        except Exception as exc:
            logger.warning("스마트스토어 update_price 오류 (%s): %s", sku, exc)
            return {"updated": False, "reason": str(exc), "sku": sku}

    def _find_origin_product_no(self, sku: str, token: str) -> Optional[str]:
        """SKU로 originProductNo 조회."""
        try:
            import requests
            resp = relay_request("GET", f"{_NAVER_BASE_URL}/external/v2/products",
                headers={"Authorization": f"Bearer {token}"},
                params={"sellerCode": sku, "size": 1},
                timeout=10, market="smartstore",
            )
            if resp.status_code == 200:
                contents = resp.json().get("contents", [])
                if contents:
                    return str(contents[0].get("originProductNo", ""))
        except Exception as exc:
            logger.warning("스마트스토어 originProductNo 조회 오류: %s", exc)
        return None

    def fetch_orders_unified(self, since=None, until=None) -> list:
        """Read all requested daily windows before allowing any order save."""
        from src.seller_console.smartstore_orders import fetch
        try:
            if (not self.order_store and not _api_active()) or _dry_run():
                raise ValueError("orders_not_configured")
            token = self._order_token()
            if not token:
                raise ValueError("orders_token_unavailable")
            return fetch(relay_request, _NAVER_BASE_URL, token, since, until)
        except Exception as exc:
            logger.warning("스마트스토어 주문 조회 실패: %s", type(exc).__name__)
            raise RuntimeError("스마트스토어 주문 조회가 완료되지 않아 저장하지 않았습니다. 설정과 연결 상태를 확인하세요.") from None

    def fetch_orders(self) -> list:
        """스마트스토어 주문 조회 (하위 호환)."""
        return self.fetch_orders_unified()

    def update_tracking(self, order_id: str, courier: str = "", tracking_no: str = "") -> bool:
        """스마트스토어 운송장 등록."""
        if not self.is_active:
            return False

        if _dry_run():
            return False
        if not courier.isascii() or not courier.isalnum() or not tracking_no:
            return False
        from datetime import datetime, timezone, timedelta

        token = self._order_token()
        if not token:
            return False

        from ..orders.tracking_claim import TrackingUnconfirmed
        try:
            resp = relay_request("POST", f"{_NAVER_BASE_URL}/external/v1/pay-order/seller/product-orders/dispatch",
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                json={
                    "dispatchProductOrders": [
                        {
                            "productOrderId": order_id,
                            "deliveryMethod": "DELIVERY",
                            "deliveryCompanyCode": courier,
                            "trackingNumber": tracking_no,
                            "dispatchDate": datetime.now(timezone(timedelta(hours=9))).isoformat(timespec="milliseconds"),
                        }
                    ]
                },
                timeout=10, market="smartstore", retries=0,
            )
            # https://apicenter.commerce.naver.com/docs/commerce-api/current/seller-dispatch-product-orders-pay-order-seller
            if resp.status_code == 200:
                data = resp.json().get("data") or {}
                approved = data.get("successProductOrderIds")
                rejected = data.get("failProductOrderInfos")
                if approved == [str(order_id)] and not rejected:
                    return True
                if not approved and isinstance(rejected, list) and len(rejected) == 1 and (
                        str(rejected[0].get("productOrderId")) == str(order_id)):
                    return False
            if 400 <= resp.status_code < 500 and resp.status_code not in (408, 409):
                return False
        except (RelayRequired, RelayHostDenied):
            raise
        except Exception as exc:
            logger.warning("스마트스토어 송장 결과 미확인: %s", type(exc).__name__)
        raise TrackingUnconfirmed()

    def health_check(self) -> dict:
        """스마트스토어 API 상태 확인."""
        if not _api_active():
            return {
                "status": "missing",
                "detail": "NAVER_COMMERCE_CLIENT_ID/SECRET 미설정",
                "hint": "https://commerce.naver.com 에서 API 키 발급",
            }

        if _dry_run():
            return {"status": "dry_run", "detail": "ADAPTER_DRY_RUN=1"}

        token = _get_access_token()
        if token:
            return {"status": "ok", "detail": "스마트스토어 OAuth 토큰 발급 성공"}
        last_error = _token_cache.get("last_error") or "클라이언트 ID/시크릿 확인 필요"
        if "IP" in last_error:
            hint = ("네이버 커머스 API센터 → 애플리케이션 설정 → ‘허용 IP’에 서버 고정 IP를 등록하세요"
                    "(또는 IP 제한을 해제). 인증 자체는 성공한 상태입니다.")
        else:
            hint = "Client ID/Secret 값과 형식($2a$…)을 확인하세요. 네이버 커머스 API센터에서 발급한 값이어야 합니다."
        return {
            "status": "fail",
            "detail": f"토큰 발급 실패 — {last_error}",
            "hint": hint,
        }
