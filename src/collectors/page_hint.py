"""감독 12-05 밤 2 — 공유 확장이 넘긴 **그 페이지가 보여 준 값**(사파리에서 본 화면)을 서버 재수집보다 먼저 쓴다.

심사 계정으로 아마존 상품을 공유했더니 값 칸이 빈칸이었다 — 서버가 다시 받은 화면엔 값이 없었다(배송지·봇 화면).
사용자가 보고 있던 화면엔 값이 있다. 공유 확장(아이폰)이 화면에서 읽은 것을 그대로 넘기고(`page_price`·`page_currency`·
`page_title`·`page_image`·`page_jsonld`), 여기서 **읽을 수 있는 값만** 꺼낸다. 못 읽으면 빈칸 — 지어내지 않는다.

순서: ① 화면 값 글자(`$1,299.00` · `KRW107,003`) ② JSON-LD Product offers ③ 없음.
통화: 넘긴 통화(ISO 3자) → 값 글자 기호·접두 → 그 도메인의 단일 통화(amazon.com = USD). 도메인 통화와 어긋나면 값을 버린다.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

MAX_JSONLD = 120_000
MAX_TEXT = 300
KEYS = ("page_price", "page_currency", "page_title", "page_image", "page_jsonld")


def from_values(values) -> Dict[str, str]:
    """요청(form·args)에서 화면 값 칸만 — 길이 상한. 하나도 없으면 빈 dict."""
    out: Dict[str, str] = {}
    for k in KEYS:
        v = str((values.get(k) if values is not None else "") or "").strip()
        if not v:
            continue
        out[k[5:]] = v[:MAX_JSONLD] if k == "page_jsonld" else v[:(2000 if k == "page_image" else MAX_TEXT)]
    return out


def _offers(node: Any) -> List[dict]:
    if isinstance(node, dict):
        return [node]
    if isinstance(node, list):
        return [x for x in node if isinstance(x, dict)]
    return []


def _products(doc: Any) -> List[dict]:
    """JSON-LD 문서에서 Product 노드(@graph·배열 포함)."""
    out: List[dict] = []
    stack = [doc]
    while stack:
        n = stack.pop()
        if isinstance(n, list):
            stack.extend(n)
        elif isinstance(n, dict):
            t = n.get("@type")
            types = t if isinstance(t, list) else [t]
            if any(str(x).lower() in ("product", "productgroup") for x in types):
                out.append(n)
            if isinstance(n.get("@graph"), list):
                stack.extend(n["@graph"])
    return out


def jsonld_price(raw: str) -> Dict[str, str]:
    """JSON-LD 글(여러 덩어리는 줄바꿈·`\\x1e`로 이어 옴) → `{price, currency, title, image}` — 못 찾으면 빈 dict."""
    for chunk in re.split(r"\x1e|\n(?=\s*[\[{])", str(raw or "")):
        chunk = chunk.strip()
        if not chunk:
            continue
        try:
            doc = json.loads(chunk)
        except (ValueError, TypeError):
            continue
        for p in _products(doc):
            for o in _offers(p.get("offers")):
                price = o.get("price") or o.get("lowPrice") or ((o.get("priceSpecification") or {}).get("price")
                                                                 if isinstance(o.get("priceSpecification"), dict) else None)
                if price in (None, ""):
                    continue
                img = p.get("image")
                img = img[0] if isinstance(img, list) and img else img
                img = img.get("url") if isinstance(img, dict) else img
                return {"price": str(price), "currency": str(o.get("priceCurrency") or "").upper(),
                        "title": str(p.get("name") or ""), "image": str(img or "")}
    return {}


def resolve(hint: Optional[Dict[str, str]], url: str) -> Dict[str, str]:
    """화면 값 → `{price, currency, title, image, source}`. 값을 못 정하면 price ""(제목·사진은 있는 대로)."""
    h = hint or {}
    if not h:
        return {}
    from .amazon_pdp import _currency_of
    from .collect_sanitize import check_currency_domain, domain_currency, sanitize_price
    ld = jsonld_price(h.get("jsonld", "")) if h.get("jsonld") else {}
    out = {"price": "", "currency": "", "source": "",
           "title": (h.get("title") or ld.get("title") or "").strip(), "image": (h.get("image") or ld.get("image") or "").strip()}
    cands = []
    if h.get("price"):
        cur = str(h.get("currency") or "").strip().upper()
        cur = cur if re.fullmatch(r"[A-Z]{3}", cur) else ""
        cands.append((h["price"], cur or _currency_of(h["price"]) or domain_currency(url), "page"))
    if ld.get("price"):
        cands.append((ld["price"], ld.get("currency") or domain_currency(url), "page_jsonld"))
    for raw, cur, src in cands:
        price, status, _w = sanitize_price(raw, cur)
        if not price or status:
            continue
        if check_currency_domain(url, cur):                       # 도메인 통화와 어긋남(amazon.com인데 KRW 등) — 이 값은 안 쓴다
            continue
        out.update(price=price, currency=cur, source=src)
        break
    return out
