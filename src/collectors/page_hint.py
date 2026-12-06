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
    """JSON-LD 문서에서 Product 노드(@graph·배열·ProductGroup 의 hasVariant 포함) — **문서에 적힌 순서대로**.
    감독 12-06 아침 3: 쇼피파이 새 테마는 `ProductGroup` 아래 `hasVariant[]` 에 옵션마다 Product+offers 를 둔다(샤지 실측 — 묶음 자체엔 offers 없음)."""
    out: List[dict] = []

    def walk(n: Any, depth: int = 0) -> None:
        if depth > 6:
            return
        if isinstance(n, list):
            for x in n:
                walk(x, depth + 1)
        elif isinstance(n, dict):
            t = n.get("@type")
            types = t if isinstance(t, list) else [t]
            if any(str(x).lower() in ("product", "productgroup") for x in types):
                out.append(n)
            for k in ("@graph", "hasVariant"):
                if isinstance(n.get(k), list):
                    walk(n[k], depth + 1)
    walk(doc)
    return out


def _variant_of(url: str) -> str:
    m = re.search(r"[?&]variant=(\d{6,})", str(url or ""))
    return m.group(1) if m else ""


def jsonld_price(raw: str, url: str = "") -> Dict[str, str]:
    """JSON-LD 글(여러 덩어리는 줄바꿈·`\\x1e`로 이어 옴) → `{price, currency, title, image}` — 못 찾으면 빈 dict.
    옵션이 여럿이면: 주소의 `?variant=<번호>` 와 맞는 것 → 없으면 문서에 처음 적힌 것(가게가 기본으로 보여 주는 옵션)."""
    found: List[Dict[str, str]] = []
    docs: List[Any] = []
    for chunk in str(raw or "").split("\x1e"):
        chunk = chunk.strip()
        if not chunk:
            continue
        try:
            docs.append(json.loads(chunk))
        except (ValueError, TypeError):
            # 한 덩어리에 문서가 줄바꿈으로 이어 붙어 온 꼴만 다시 쪼갠다 — 여러 줄로 쓴 JSON(라쿠텐 실측)은 위에서 통째로 읽힌다.
            #   (12-06: 줄바꿈마다 먼저 쪼개서 여러 줄 JSON-LD 를 못 읽었다)
            for part in re.split(r"\n(?=\s*[\[{])", chunk):
                try:
                    docs.append(json.loads(part.strip()))
                except (ValueError, TypeError):
                    continue
    for doc in docs:
        for p in _products(doc):
            for o in _offers(p.get("offers")):
                price = o.get("price") or o.get("lowPrice") or ((o.get("priceSpecification") or {}).get("price")
                                                                 if isinstance(o.get("priceSpecification"), dict) else None)
                if price in (None, ""):
                    continue
                img = p.get("image")
                img = img[0] if isinstance(img, list) and img else img
                img = img.get("url") if isinstance(img, dict) else img
                found.append({"price": str(price), "currency": str(o.get("priceCurrency") or "").upper(),
                              "title": str(p.get("name") or ""), "image": str(img or ""),
                              "_id": " ".join(str(x or "") for x in (o.get("@id"), o.get("url"), p.get("@id"), p.get("url")))})
    if not found:
        return {}
    v = _variant_of(url)
    pick = next((f for f in found if v and ("variant=" + v) in f["_id"]), found[0])
    return {k: pick[k] for k in ("price", "currency", "title", "image")}


_ISO_RE = re.compile(r"(?<![A-Z])(USD|KRW|JPY|EUR|GBP|CNY|CAD|AUD|HKD|SGD|TWD)(?![A-Z])")
_DOLLARS = ("USD", "CAD", "AUD", "HKD", "SGD", "TWD")


def text_currency(raw: str, url: str = "") -> str:
    """화면 값 글자에서 통화(감독 12-06 아침 3 — 아마존 말고 다른 가게): `₩ 9,200` · `3,490円` · `US $12.34` · `C$19` · `€` · `£` · `KRW107,003`.
    `$`·`¥`만 있으면 그 도메인의 통화가 달러류/엔·위안일 때 그쪽을 따른다. 모르면 빈칸(지어내지 않음)."""
    from .collect_sanitize import domain_currency
    t = str(raw or "")
    m = _ISO_RE.search(t.upper())
    if m:
        return m.group(1)
    if "₩" in t or re.search(r"\d\s*원", t):
        return "KRW"
    if "円" in t:
        return "JPY"
    if "€" in t:
        return "EUR"
    if "£" in t:
        return "GBP"
    if "元" in t:
        return "CNY"
    for rx, cur in ((r"US\s?\$", "USD"), (r"(?:CA|C)\s?\$", "CAD"), (r"(?:AU|A)\s?\$", "AUD"), (r"HK\s?\$", "HKD"), (r"(?:SG|S)\s?\$", "SGD"), (r"(?:NT|TW)\s?\$", "TWD")):
        if re.search(rx, t):
            return cur
    dom = domain_currency(url)
    if "$" in t:
        return dom if dom in _DOLLARS else "USD"
    if "¥" in t or "￥" in t:
        return dom if dom in ("JPY", "CNY") else "JPY"
    return ""


def _decimal_comma(raw: str, cur: str) -> str:
    """`24,90 €` · `1.299,00 €` 처럼 소수점이 쉼표인 표기(유럽)를 점 표기로 — 안 고치면 2490 으로 읽힌다(100배).
    끝이 「쉼표 + 숫자 2자리」일 때만, 소수를 쓰는 통화에서만(엔·원은 `3,490` 이 천 단위)."""
    t = str(raw or "")
    if cur in ("JPY", "KRW") or not re.search(r"\d,\d{2}(?!\d)", t) or re.search(r"\d\.\d{1,2}(?!\d)\D*$", t):
        return t
    m = re.search(r"\d[\d.\s\u00a0]*,\d{2}(?!\d)", t)
    if not m:
        return t
    num = re.sub(r"[.\s\u00a0]", "", m.group(0)).replace(",", ".")
    return t[:m.start()] + num + t[m.end():]


def resolve(hint: Optional[Dict[str, str]], url: str) -> Dict[str, str]:
    """화면 값 → `{price, currency, title, image, source}`. 값을 못 정하면 price ""(제목·사진은 있는 대로)."""
    h = hint or {}
    if not h:
        return {}
    from .collect_sanitize import check_currency_domain, domain_currency, sanitize_price
    ld = jsonld_price(h.get("jsonld", ""), url) if h.get("jsonld") else {}
    out = {"price": "", "currency": "", "source": "",
           "title": (h.get("title") or ld.get("title") or "").strip(), "image": (h.get("image") or ld.get("image") or "").strip()}
    cands = []
    if h.get("price"):
        cur = str(h.get("currency") or "").strip().upper()
        cur = cur if re.fullmatch(r"[A-Z]{3}", cur) else ""
        cands.append((h["price"], cur or text_currency(h["price"], url) or domain_currency(url), "page"))
    if ld.get("price"):
        cands.append((ld["price"], ld.get("currency") or domain_currency(url), "page_jsonld"))
    for raw, cur, src in cands:
        price, status, _w = sanitize_price(_decimal_comma(raw, cur) if src == "page" else raw, cur)
        if not price or status:
            continue
        if check_currency_domain(url, cur):                       # 도메인 통화와 어긋남(amazon.com인데 KRW 등) — 이 값은 안 쓴다
            continue
        out.update(price=price, currency=cur, source=src)
        break
    return out
