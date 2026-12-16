"""소싱처 **엔진** 판별 — 한 함수(오너 브리프 2026-12-16 21:14 · 2).

사이트별 분기를 만들지 않는다. 가게가 무엇으로 만들어졌는지(Shopify / WooCommerce / Amazon / 그 밖)만 가르고,
그 뒤의 일(결제 링크 · 폼 채우기 · 값 읽기)은 엔진별로만 갈린다.

판별 근거는 셋 중 있는 것만 쓴다 — 주소 · 화면 HTML · 응답 머리말. 네트워크는 부르지 않는다
(`probe` 를 넘기면 그 함수로 공개 목록 주소 하나만 물어 확정한다 — 넘기지 않으면 0회).

의존 없음(표준 라이브러리만) — 볼트 `scripts/site_engine.py` 에 같은 파일을 두어 서버도 같은 규칙을 쓴다.
"""
from __future__ import annotations

import re
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlsplit

SHOPIFY, WOO, AMAZON, OTHER = "shopify", "woocommerce", "amazon", "other"
ENGINES = (SHOPIFY, WOO, AMAZON, OTHER)

#: 아마존은 엔진이 곧 도메인 가족이다(나라별 최상위만 다르다) — 가게 이름 목록이 아니라 엔진 표지.
_AMAZON_HOST = re.compile(r"(^|\.)amazon\.(com|ca|co\.jp|co\.uk|de|fr|it|es|nl|se|pl|in|sg|ae|sa|eg|com\.au|com\.mx|com\.br|com\.tr|com\.be)$")
_AMAZON_SHORT = re.compile(r"(^|\.)(a\.co|amzn\.to|amzn\.asia|amzn\.eu|amzn\.com)$")

_SHOPIFY_HTML = (
    ("cdn.shopify.com", 2), ("window.Shopify", 2), ("Shopify.shop", 3), ("Shopify.theme", 2), ("shopify-section", 2),
    ("/cdn/shop/", 2), ("myshopify.com", 3), ("shopify-digital-wallet", 3), ("ShopifyAnalytics", 2),
)
_WOO_HTML = (
    ("wp-content/plugins/woocommerce", 3), ("woocommerce-no-js", 3), ("wc_add_to_cart_params", 3), ("wc-ajax=", 2),
    ("woocommerce-product-gallery", 2), ('class="woocommerce', 2), ("wc-block-", 1), ("/wp-json/wc/", 2),
)
_SHOPIFY_HEAD = ("x-shopid", "x-shopify-stage", "x-sorting-hat-shopid", "x-shardid", "x-storefront-renderer-rendered")
_SURE, _LIKELY = 3, 2


def _host(url: str) -> str:
    try:
        return (urlsplit(url if "//" in url else "//" + url).hostname or "").lower().strip(".")
    except ValueError:
        return ""


def _score(text: str, marks) -> Tuple[int, List[str]]:
    n, why = 0, []
    for mark, w in marks:
        if mark in text:
            n += w
            why.append(mark)
    return n, why


def detect_engine(url: str = "", html: str = "", headers: Optional[Dict[str, str]] = None, *,
                  probe: Optional[Callable[[str], Tuple[int, str]]] = None) -> Dict:
    """`{"engine": shopify|woocommerce|amazon|other, "sure": bool, "why": [근거…]}`.

    `sure` 는 엔진 표지가 뚜렷할 때만 True 다(주소 꼴만으로는 False). 근거가 없으면 `other` — 맞히려고 꾸미지 않는다.
    `probe(주소) -> (HTTP 상태, 본문 앞부분)` 을 넘기면 화면 근거가 약할 때 공개 목록 주소 하나로 확정한다.
    """
    host = _host(url)
    path = ""
    query: Dict[str, List[str]] = {}
    try:
        sp = urlsplit(url if "//" in url else "//" + url)
        path, query = sp.path or "", parse_qs(sp.query or "")
    except ValueError:
        pass
    low_head = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    why: List[str] = []

    if host and (_AMAZON_HOST.search(host) or _AMAZON_SHORT.search(host)):
        return {"engine": AMAZON, "sure": True, "why": ["host:amazon"]}

    s_n, s_why = _score(html or "", _SHOPIFY_HTML)
    w_n, w_why = _score(html or "", _WOO_HTML)
    if host.endswith(".myshopify.com"):
        s_n += _SURE
        s_why.append("host:myshopify")
    for h in _SHOPIFY_HEAD:
        if h in low_head:
            s_n += _SURE
            s_why.append("head:" + h)
    if "shopify" in low_head.get("powered-by", "").lower() or "shopify" in low_head.get("server", "").lower():
        s_n += _SURE
        s_why.append("head:powered-by")
    if "/wp-json/" in low_head.get("link", ""):
        w_n += 1
        w_why.append("head:wp-json")
    # 주소 꼴은 약한 근거다(확정하지 않는다) — /products/<핸들> 은 Shopify 꼴, /product/<슬러그>·?add-to-cart= 는 Woo 꼴
    if re.search(r"/products/[^/?#]+", path) or re.fullmatch(r"/cart/\d+:\d+.*", path):
        s_n += 1
        s_why.append("path:/products/")
    if re.search(r"/product/[^/?#]+", path) or "add-to-cart" in query:
        w_n += 1
        w_why.append("path:/product/")

    if probe and host and max(s_n, w_n) < _SURE:
        for eng, tail, mark in ((SHOPIFY, "/products.json?limit=1", '"products"'), (WOO, "/wp-json/wc/store/v1/products?per_page=1", '"id"')):
            try:
                status, body = probe(f"https://{host}{tail}")
            except Exception as exc:                                    # noqa: BLE001 — 못 물은 것은 근거가 아니다
                why.append(f"probe:{eng}:{type(exc).__name__}")
                continue
            if status == 200 and mark in (body or "")[:4000]:
                if eng == SHOPIFY:
                    s_n += _SURE
                    s_why.append("probe:products.json")
                else:
                    w_n += _SURE
                    w_why.append("probe:wc/store")
                break

    if s_n >= _LIKELY and s_n >= w_n:
        return {"engine": SHOPIFY, "sure": s_n >= _SURE, "why": s_why + why}
    if w_n >= _LIKELY:
        return {"engine": WOO, "sure": w_n >= _SURE, "why": w_why + why}
    return {"engine": OTHER, "sure": False, "why": (s_why + w_why + why) or ["근거 없음"]}


#: 엔진별로 결제 직전까지 가는 길 — 위에서부터 시도한다(오너 브리프 3 · 4). 사이트 이름으로 갈리는 줄은 없다.
CHECKOUT_PATHS = {
    SHOPIFY: ("cart_permalink", "extension_fill", "fields"),
    WOO: ("add_to_cart_link", "extension_fill", "fields"),
    AMAZON: ("extension_fill", "fields"),
    OTHER: ("extension_fill", "fields"),
}


def checkout_paths(engine: str) -> Tuple[str, ...]:
    return CHECKOUT_PATHS.get(engine, CHECKOUT_PATHS[OTHER])
