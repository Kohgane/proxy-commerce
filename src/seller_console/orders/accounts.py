"""계정별 주문 자격을 분리하고 동기화한 계정에서만 송장을 전송한다."""
from hashlib import sha256
import json


def tag(market, ident):
    # 앱 식별자·판매자 번호를 화면에 내보내지 않는다.
    return sha256(f"{market}:{ident}".encode()).hexdigest()


def shopify_account():
    from src.markets.adapters.shopify import ShopifyAdapter
    store = ShopifyAdapter()
    return tag("shopify", store._shop_domain()) if store.is_configured() else None


def saved_account(row):
    try:
        items = json.loads(row.get("items_json") or "[]")
        tags = {it.get("order_account") for it in items}
        return tags.pop() if len(tags) == 1 else None
    except (ValueError, TypeError, AttributeError):
        return None


LABELS = {"coupang": ("고가네", "우주대행"), "smartstore": ("셰고가", "고코스모스")}


def linked(market):
    """요청마다 계정별 어댑터 생성. 공용 로그인 자격이나 다른 계정 토큰으로 대체하지 않는다."""
    if market == "coupang":
        from src.pipeline.coupang_replicate import _account_creds
        from ..market_adapters.coupang_adapter import CoupangAdapter
        for account, label in (("gogane", "고가네"), ("woojoo", "우주대행")):
            creds = _account_creds(account)
            if all(creds):
                adapter = CoupangAdapter()
                adapter.order_credentials = creds
                adapter.is_active = True
                yield label, tag(market, creds[2]), adapter
    elif market == "smartstore":
        from src.uploaders.naver_uploader import NaverSmartStoreUploader
        from ..market_adapters.smartstore_adapter import SmartStoreAdapter
        for account, label in (("chezgoga", "셰고가"), ("gocosmos", "고코스모스")):
            store = NaverSmartStoreUploader(account=account)
            if store.client_id and store.client_secret:
                adapter = SmartStoreAdapter()
                adapter.order_store = store
                adapter.is_active = True
                yield label, tag(market, store.client_id), adapter


def store_labels(market):
    """같은 계정으로 연결한 두 가게 중 하나를 임의로 고르지 않는다."""
    labels = {}
    try:
        for name, key, _adapter in linked(market):
            labels[key] = name if key not in labels else ""
    except Exception:
        return {}
    return labels
