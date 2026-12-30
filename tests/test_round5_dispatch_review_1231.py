"""tests/test_round5_dispatch_review_1231.py — 5차 손질 검수(등록 결과 줄).

판매자 문장에서 원문을 뺀 뒤에도 (1) 관리자는 무엇이 터졌는지 화면에서 보고, (2) 기록에는 늘 남으며,
(3) 쇼피파이가 상품 내용을 거절했을 때 문장과 힌트가 서로 다른 말을 하지 않는지 본다. 함수는 진짜를 부른다.
"""
from __future__ import annotations

import importlib
import logging

import pytest

RAW = "HTTPSConnectionPool(host='api'): Max retries exceeded"


def _app():
    from src.order_webhook import app
    app.config["TESTING"] = True
    return app


class _As:
    """요청 안에서 그 사람으로 — 관리자 판정이 세션을 진짜로 읽는다."""

    def __init__(self, role):
        self.role = role

    def __enter__(self):
        from flask import session
        self.ctx = _app().test_request_context("/seller/collect")
        self.ctx.push()
        session.update(user_id="r5v-" + self.role, user_email=f"r5v-{self.role}@example.com", user_role=self.role)
        return self

    def __exit__(self, *exc):
        self.ctx.pop()


def _real_reason():
    from src.markets.adapters.shopify import ShopifyAdapter
    return ShopifyAdapter._friendly_http_reason


_REAL_REASON = _real_reason()                                         # 가짜 어댑터로 바꿔 끼우기 전의 진짜 문장(수집 때 한 번)


class _FakeShopify:
    result = None
    boom = None

    def validate_listing(self, payload):
        from src.markets.adapters.base import ListingResult
        return ListingResult(ok=True, market="shopify", message="ok", raw={})

    def upload_product(self, payload):
        if type(self).boom:
            raise type(self).boom
        return type(self).result


def _shopify(monkeypatch, *, http=0, status="api_error", boom=None):
    from src.markets.adapters import shopify as S
    from src.markets.adapters.base import ListingResult
    from src.seller_console import upload_dispatcher as U
    _FakeShopify.boom = boom
    _FakeShopify.result = ListingResult(
        ok=False, market="shopify", message=_REAL_REASON(http, "x", action="쇼피파이 상품 등록"),
        raw={"status": status, **({"http_status": http} if http else {}), "reason": "raw body"})
    monkeypatch.setattr(S, "ShopifyAdapter", _FakeShopify)
    monkeypatch.setattr(U.UploadDispatcher, "sell_price_in", staticmethod(lambda *a, **k: (12.5, "")))
    monkeypatch.setattr(U, "shopify_title", lambda p: "Blue mug")
    return U.UploadDispatcher()._upload_shopify({"title": "Blue mug", "images": ["https://example.com/a.jpg"]})


@pytest.mark.parametrize("market, module", [
    ("coupang", "src.channel_sync.coupang_uploader"),
    ("smartstore", "src.channel_sync.smartstore_uploader"),
    ("elevenst", "src.channel_sync.elevenst_uploader"),
])
def test_unexpected_upload_error_still_reaches_admin_and_log(monkeypatch, caplog, market, module):
    from src.seller_console import upload_dispatcher as U
    mod = importlib.import_module(module)

    def boom(*a, **k):
        raise ValueError(RAW + "\nsecond line")
    monkeypatch.setattr(mod, "upload", boom)
    run = lambda: getattr(U.UploadDispatcher(), "_upload_" + market)({"title": "머그컵", "price": 1000})  # noqa: E731
    with caplog.at_level(logging.WARNING, logger=U.logger.name):
        with _As("seller"):
            seller = run()
        with _As("admin"):
            admin = run()
    assert seller.success is False and seller.details == []
    assert "ValueError" not in seller.message + (seller.hint or "")
    assert admin.details == ["ValueError: " + RAW]                    # 첫 줄만, 예외 이름과 함께
    assert admin.message == seller.message                            # 문장은 같고 원문 줄만 더 붙는다
    assert RAW in caplog.text                                         # 누가 보든 기록에는 남는다


def test_woocommerce_unexpected_error_detail_is_admin_only(monkeypatch):
    from src.channel_sync import _channel_bridge as B
    from src.seller_console import upload_dispatcher as U

    def boom(p):
        raise RuntimeError("woocommerce_rest_cannot_create")
    monkeypatch.setattr(B, "to_collected", boom)
    with _As("seller"):
        seller = U.UploadDispatcher()._upload_woocommerce({"title": "머그컵"})
    with _As("admin"):
        admin = U.UploadDispatcher()._upload_woocommerce({"title": "머그컵"})
    assert seller.details == [] and admin.details == ["RuntimeError: woocommerce_rest_cannot_create"]


def test_shopify_crash_detail_is_admin_only(monkeypatch):
    with _As("seller"):
        seller = _shopify(monkeypatch, boom=KeyError("variants"))
    with _As("admin"):
        admin = _shopify(monkeypatch, boom=KeyError("variants"))
    assert seller.details == []
    assert len(admin.details) == 1 and admin.details[0].startswith("KeyError")


def test_admin_detail_without_text_is_just_the_name():
    from src.seller_console import upload_dispatcher as U
    with _As("admin"):
        assert U._admin_detail(RuntimeError()) == ["RuntimeError"]
    with _As("seller"):
        assert U._admin_detail(RuntimeError("x")) == []


@pytest.mark.parametrize("http, status, want", [
    (422, "api_error", "product"),        # 상품 내용 거절 — 키를 다시 넣으라고 하지 않는다
    (400, "api_error", "product"),
    (401, "api_error", "key"),
    (403, "api_error", "key"),
    (404, "api_error", "key"),
    (429, "api_error", "later"),
    (503, "api_error", "later"),
    (0, "network_error", "later"),
    (0, "internal_error", "later"),
    (0, "not_configured", "key"),
])
def test_shopify_hint_matches_the_sentence(monkeypatch, http, status, want):
    from src.seller_console import upload_dispatcher as U
    with _As("seller"):
        out = _shopify(monkeypatch, http=http, status=status)
    hints = {"product": U._SHOPIFY_PRODUCT_HINT, "key": U._MARKET_TOKEN_HINTS["shopify"], "later": U._RETRY_HINT}
    assert out.success is False and out.error_code == "api_error"
    assert out.hint == hints[want]
    if want == "product":
        assert "상품 정보를 확인" in out.message and "키를 입력" not in out.hint


def test_coupang_lookup_blocked_key_is_not_called_a_passing_outage():
    """서명 전에 막힌 키(섞인 쌍·깨진 값)는 기다려서 풀리지 않는다 — 「키는 그대로 두고」라고 하지 않는다."""
    from src.seller_console.coupang_shipping_lookup import seller_error
    said = seller_error("쿠팡 키 사용 안 함 — 두 이름에 다른 값이 들어 있어요")
    assert "다시 확인해 주세요" in said and "키는 그대로" not in said
    assert "키는 그대로" in seller_error("쿠팡 서버 오류 — stage=GET /v2/x http_status=502 body=")
