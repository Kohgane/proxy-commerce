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


def protected_shipment(incoming, current):
    """같은 가게·배송 건의 늦은 조회만 정상 보호로 센다. 나머지는 확인 대상으로 남긴다."""
    from .models import pending_sync
    if not pending_sync(incoming) or current.get("status") != "shipped" or not str(current.get("tracking_no") or "").strip():
        return False
    if (current.get("user_id") or "") != (incoming.get("user_id") or ""):
        return False
    if incoming.get("tracking_no") and incoming["tracking_no"] != current.get("tracking_no"):
        return False
    account = saved_account(current)
    if not account or account != saved_account(incoming):
        return False
    if incoming["marketplace"] == "coupang":
        def boxes(row):
            options = [item["options"] for item in json.loads(row["items_json"])]
            if any(opt["cancel_count"] != 0 or opt["hold_count_for_cancel"] != 0 for opt in options):
                return set()
            return {str(opt["shipment_box_id"] or "") for opt in options}
        try:
            original = boxes(current)
            return len(original) == 1 and "" not in original and original == boxes(incoming)
        except (ValueError, KeyError, TypeError):
            return False
    return True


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


#: 셀러가 자기 키로 주문을 읽어 올 수 있는 마켓. 주문번호가 마켓 전체에서 겹치지 않는 곳만
#: (Shopify·자체몰은 가게마다 1001번부터라 다른 셀러의 주문과 번호가 겹친다).
OWN_MARKETS = {"coupang": "쿠팡", "smartstore": "스마트스토어"}
_OWN_KEYS = {"coupang": ("COUPANG_ACCESS_KEY", "COUPANG_SECRET_KEY", "COUPANG_VENDOR_ID"),
             "smartstore": ("NAVER_CLIENT_ID", "NAVER_CLIENT_SECRET")}


def _own_keys(seller_id, market):
    """셀러가 「마켓 연동」에 저장한 값만 — 서버 환경변수로 채우지 않는다.

    `None` = 연동한 적 없음 · `()` = 저장은 했는데 못 읽었거나 칸이 빔(조용히 건너뛰지 않고 실패로 알린다).
    """
    if not seller_id or market not in _OWN_KEYS:
        return None
    from ..market_credentials import saved_links
    saved = saved_links(seller_id).get(market)
    if saved is None:
        return None
    keys = tuple(str(saved.get(name) or "").strip() for name in _OWN_KEYS[market])
    if saved and not any(keys):          # 배송 칸만 적어 둔 경우 — 아직 연동 전이다
        return None
    return keys if all(keys) else ()


def own_markets(seller_id):
    """이 셀러가 키를 넣어 둔 마켓 코드 목록(못 읽는 키도 포함 — 동기화 결과에서 사유를 말한다)."""
    return [market for market in OWN_MARKETS if _own_keys(seller_id, market) is not None]


def own_ready_markets(seller_id):
    """키를 빠짐없이 읽은 마켓만 — 송장은 이 마켓으로만 보낸다."""
    return [market for market in OWN_MARKETS if _own_keys(seller_id, market)]


def own_taken(marketplace, own, key, orders, existing):
    """이 가게를 다른 계정이 이미 가져오고 있는가 — 먼저 가져온 쪽의 주문을 빼앗거나 막지 않는다."""
    ids = {order.order_id for order in orders} if marketplace == "smartstore" else set()   # 네이버 앱 번호는 가게가 아니라 앱마다 다르다
    return any((row.get("user_id") or "") != own and (saved_account(row) == key or oid in ids)
               for oid, row in existing.items())


def own_linked(seller_id, market):
    """셀러 본인 키로 만든 어댑터(주문 읽기 · 송장) — `linked()`와 같은 모양 `(이름, 계정 표시, 어댑터)`."""
    keys = _own_keys(seller_id, market)
    if not keys:
        return
    if market == "coupang":
        from ..market_adapters.coupang_adapter import CoupangAdapter
        adapter = CoupangAdapter()
        adapter.order_credentials = keys
        ident = keys[2]
    else:
        from src.uploaders.naver_uploader import NaverSmartStoreUploader
        from ..market_adapters.smartstore_adapter import SmartStoreAdapter
        store = NaverSmartStoreUploader()
        store.client_id, store.client_secret = keys
        adapter = SmartStoreAdapter()
        adapter.order_store = store
        ident = keys[0]
    adapter.is_active = True
    yield "내 가게", tag(market, ident), adapter


def own_store_labels(seller_id, market):
    """셀러 본인 가게의 `{계정 표시: 이름}`. 키를 못 읽으면 빈 값(가게를 추측하지 않는다)."""
    try:
        return {key: name for name, key, _adapter in own_linked(seller_id, market)}
    except Exception:
        return {}


def store_labels(market):
    """같은 계정으로 연결한 두 가게 중 하나를 임의로 고르지 않는다."""
    labels = {}
    try:
        for name, key, _adapter in linked(market):
            labels[key] = name if key not in labels else ""
    except Exception:
        return {}
    return labels
