from __future__ import annotations

from unittest.mock import Mock

import pytest


def _mock_response(status_code: int, body: dict, headers: dict | None = None):
    response = Mock()
    response.status_code = status_code
    response.json.return_value = body
    response.headers = headers or {}
    response.reason = "mock"
    return response


@pytest.fixture
def shopify_env(monkeypatch):
    monkeypatch.setenv("SHOPIFY_SHOP", "phase183-test.myshopify.com")
    monkeypatch.setenv("SHOPIFY_AUTO_TOKEN", "atk_test_token")
    monkeypatch.setenv("SHOPIFY_API_VERSION", "2026-04")
    monkeypatch.setenv("SHOPIFY_SHOP_CURRENCY", "USD")
    monkeypatch.setenv("SHOPIFY_SHOP_LOCALE", "en-US")


@pytest.fixture(autouse=True)
def _clear_idempotency_cache():
    from src.markets.adapters.shopify import ShopifyAdapter

    ShopifyAdapter._idempotency_map.clear()


def test_is_configured(monkeypatch):
    from src.markets.adapters.shopify import ShopifyAdapter

    monkeypatch.delenv("SHOPIFY_SHOP", raising=False)
    monkeypatch.delenv("SHOPIFY_AUTO_TOKEN", raising=False)
    monkeypatch.delenv("SHOPIFY_ACCESS_TOKEN", raising=False)
    assert ShopifyAdapter().is_configured() is False

    monkeypatch.setenv("SHOPIFY_SHOP", "test.myshopify.com")
    monkeypatch.setenv("SHOPIFY_AUTO_TOKEN", "atk_token")
    assert ShopifyAdapter().is_configured() is True


def test_is_configured_with_legacy_token_fallback(monkeypatch):
    from src.markets.adapters.shopify import ShopifyAdapter

    monkeypatch.setenv("SHOPIFY_SHOP", "test.myshopify.com")
    monkeypatch.delenv("SHOPIFY_AUTO_TOKEN", raising=False)
    monkeypatch.setenv("SHOPIFY_ACCESS_TOKEN", "shpat_token")
    assert ShopifyAdapter().is_configured() is True


def test_access_token_prefers_auto_token_header(shopify_env, monkeypatch):
    from src.markets.adapters.shopify import ShopifyAdapter

    monkeypatch.setenv("SHOPIFY_ACCESS_TOKEN", "shpat_legacy")
    session = Mock()
    session.request.return_value = _mock_response(200, {"data": {"shop": {"name": "Phase184"}}})

    adapter = ShopifyAdapter(session=session, sleep_fn=lambda _: None)
    result = adapter.check_connection()

    assert result["ok"] is True
    args, kwargs = session.request.call_args
    assert kwargs["headers"]["X-Shopify-Access-Token"] == "atk_test_token"
    assert "2026-04" in args[1]


def test_client_credentials_grant_and_connect(monkeypatch):
    """atkn_ 대신 client_id/secret으로 shpat_ 발급 → 그 토큰으로 GraphQL 연결."""
    from src.markets.adapters import shopify as shopify_mod
    from src.markets.adapters.shopify import ShopifyAdapter

    shopify_mod._cc_token_cache.clear()
    monkeypatch.setenv("SHOPIFY_SHOP", "catdyy-p0.myshopify.com")
    monkeypatch.setenv("SHOPIFY_CLIENT_ID", "68aa23f31fbb")
    monkeypatch.setenv("SHOPIFY_CLIENT_SECRET", "shpss_secret")
    monkeypatch.setenv("SHOPIFY_API_VERSION", "2026-04")
    monkeypatch.delenv("SHOPIFY_AUTO_TOKEN", raising=False)
    monkeypatch.delenv("SHOPIFY_ACCESS_TOKEN", raising=False)

    session = Mock()
    session.post.return_value = _mock_response(200, {"access_token": "shpat_minted", "expires_in": 3600})
    session.request.return_value = _mock_response(
        200,
        {"data": {"shop": {"name": "KOHGANE", "myshopifyDomain": "catdyy-p0.myshopify.com",
                           "currencyCode": "KRW", "plan": {"displayName": "Basic"}}}},
    )

    adapter = ShopifyAdapter(session=session, sleep_fn=lambda _: None)
    result = adapter.check_connection()

    assert result["ok"] is True
    assert result["shop_name"] == "KOHGANE"
    # grant가 client_credentials였고
    assert session.post.call_args.kwargs["json"]["grant_type"] == "client_credentials"
    assert "/admin/oauth/access_token" in session.post.call_args.args[0]
    # GraphQL 호출 헤더에 발급된 shpat_ 토큰 사용
    _, kwargs = session.request.call_args
    assert kwargs["headers"]["X-Shopify-Access-Token"] == "shpat_minted"
    shopify_mod._cc_token_cache.clear()


def test_client_credentials_grant_failure(monkeypatch):
    from src.markets.adapters import shopify as shopify_mod
    from src.markets.adapters.shopify import ShopifyAdapter

    shopify_mod._cc_token_cache.clear()
    monkeypatch.setenv("SHOPIFY_SHOP", "catdyy-p0.myshopify.com")
    monkeypatch.setenv("SHOPIFY_CLIENT_ID", "cid")
    monkeypatch.setenv("SHOPIFY_CLIENT_SECRET", "shpss_bad")
    monkeypatch.delenv("SHOPIFY_AUTO_TOKEN", raising=False)
    monkeypatch.delenv("SHOPIFY_ACCESS_TOKEN", raising=False)

    session = Mock()
    session.post.return_value = _mock_response(401, {"error": "invalid_client"})

    adapter = ShopifyAdapter(session=session, sleep_fn=lambda _: None)
    result = adapter.check_connection()

    assert result["ok"] is False
    # 12-31 6차: 판매자 문장은 한 줄, 발급 실패 원문은 관리자 칸(요청 밖 = 서버 자신)으로 간다
    assert "client_credentials" not in result["message"] and "연결 키가 맞지 않거나 권한이 부족해요" in result["message"]
    assert "client_credentials 토큰 발급 실패" in result["admin_detail"]
    shopify_mod._cc_token_cache.clear()


def test_check_connection_success(shopify_env):
    from src.markets.adapters.shopify import ShopifyAdapter

    session = Mock()
    # GraphQL Admin API 응답 형식
    session.request.return_value = _mock_response(
        200,
        {
            "data": {
                "shop": {
                    "name": "Catdyy",
                    "myshopifyDomain": "phase183-test.myshopify.com",
                    "currencyCode": "USD",
                    "plan": {"displayName": "Developer Preview"},
                }
            }
        },
    )
    result = ShopifyAdapter(session=session, sleep_fn=lambda _: None).check_connection()
    assert result["ok"] is True
    assert result["shop_name"] == "Catdyy"
    assert result["currency"] == "USD"


@pytest.mark.parametrize(
    ("status_code", "expected"),
    [(401, "연결 정보"), (403, "권한"), (404, "상점")],      # 12-31 5차: 응답 번호·설정 이름 없이 판매자 말로
)
def test_check_connection_http_errors(shopify_env, status_code, expected):
    from src.markets.adapters.shopify import ShopifyAdapter

    session = Mock()
    session.request.return_value = _mock_response(status_code, {"errors": "fail"})
    result = ShopifyAdapter(session=session, sleep_fn=lambda _: None).check_connection()
    assert result["ok"] is False
    assert result["http_status"] == status_code
    assert expected in result["message"]


def test_validate_listing_errors(shopify_env):
    from src.markets.adapters.base import ListingPayload
    from src.markets.adapters.shopify import ShopifyAdapter

    payload = ListingPayload(title="", description="", price=-1, currency="USD", qty=-1)
    result = ShopifyAdapter().validate_listing(payload)
    assert result.ok is False
    assert result.raw["status"] == "invalid_payload"
    assert len(result.raw["errors"]) >= 2


def test_validate_listing_currency_warning(shopify_env):
    from src.markets.adapters.base import ListingPayload
    from src.markets.adapters.shopify import ShopifyAdapter

    payload = ListingPayload(title="상품", description="desc", price=10000, currency="KRW")
    result = ShopifyAdapter().validate_listing(payload)
    assert result.ok is True
    assert result.raw["status"] == "validated"
    assert result.raw["warnings"]


def test_upload_product_success_create(shopify_env):
    from src.markets.adapters.base import ListingPayload
    from src.markets.adapters.shopify import ShopifyAdapter

    session = Mock()
    session.request.side_effect = [
        _mock_response(200, {"shop": {"currency": "USD", "primary_locale": "en-US", "country_code": "US"}}),
        _mock_response(201, {"product": {"id": 1234, "handle": "phase183"}}),
    ]
    adapter = ShopifyAdapter(session=session, sleep_fn=lambda _: None)

    payload = ListingPayload(
        title="원문 제목",
        description="원문 설명",
        price=25,
        currency="USD",
        sku="SKU-183",
        qty=3,
        options={"images": ["https://example.com/p.jpg"]},
    )
    result = adapter.upload_product(payload)
    assert result.ok is True
    assert result.external_id == "1234"
    assert result.raw["admin_url"].endswith("/1234")


def test_upload_product_retries_on_429(shopify_env):
    from src.markets.adapters.base import ListingPayload
    from src.markets.adapters.shopify import ShopifyAdapter

    session = Mock()
    session.request.side_effect = [
        _mock_response(200, {"shop": {"currency": "USD", "primary_locale": "en-US", "country_code": "US"}}),
        _mock_response(429, {"errors": "Too Many Requests"}, headers={"Retry-After": "0"}),
        _mock_response(201, {"product": {"id": 999, "handle": "rate-limit-ok"}}),
    ]
    adapter = ShopifyAdapter(session=session, sleep_fn=lambda _: None)
    payload = ListingPayload(title="Retry", description="desc", price=10, currency="USD")
    result = adapter.upload_product(payload)
    assert result.ok is True
    assert result.external_id == "999"


def test_upload_product_idempotent_update(shopify_env):
    from src.markets.adapters.base import ListingPayload
    from src.markets.adapters.shopify import ShopifyAdapter

    session = Mock()
    session.request.side_effect = [
        _mock_response(200, {"shop": {"currency": "USD", "primary_locale": "en-US", "country_code": "US"}}),
        _mock_response(201, {"product": {"id": 555, "handle": "first"}}),
        _mock_response(200, {"shop": {"currency": "USD", "primary_locale": "en-US", "country_code": "US"}}),
        _mock_response(200, {"product": {"id": 555, "handle": "first"}}),
    ]
    adapter = ShopifyAdapter(session=session, sleep_fn=lambda _: None)
    payload = ListingPayload(
        title="Idempotent Product",
        description="desc",
        price=30,
        currency="USD",
        sku="SKU-IDEMPOTENT",
    )

    first = adapter.upload_product(payload)
    second = adapter.upload_product(payload)
    assert first.ok and second.ok
    assert second.raw["status"] == "updated"
