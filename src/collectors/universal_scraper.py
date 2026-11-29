"""src/collectors/universal_scraper.py — 범용 수집기 (Phase 135).

도메인 입력 → 자동 메타 추출.

추출 우선순위:
1. JSON-LD schema.org Product (가장 정확)
2. Open Graph 태그 (og:title, og:image, product:price:amount, ...)
3. Twitter Card
4. Microdata
5. meta name="description"
6. <title> + 첫 <h1>
7. 가격 휴리스틱 (₩, $, ¥, € 패턴)

raw HTML 1MB까지만 다운, 그 안에서 BS4 파싱.
robots.txt 준수 (User-Agent: KohganePercentiii/1.0).
ADAPTER_DRY_RUN=1 시 실제 HTTP 요청 없이 fixture 반환.
"""
from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Optional
from urllib.parse import urlparse, urljoin

logger = logging.getLogger(__name__)

_USER_AGENT = os.getenv(
    "SCRAPER_USER_AGENT", "KohganePercentiii/1.0 (+https://kohganepercentiii.com)"
)
_MAX_HTML_BYTES = 1_000_000  # 1MB
# 오너 11-26 진단 1: 아마존 상품 화면은 1MB보다 길고 사진 데이터(colorImages)·옵션(twister)이 그 뒤에 있다 — 끊으면 못 본다.
_MAX_HTML_BYTES_AMAZON = int(os.getenv("AMAZON_MAX_HTML_BYTES", str(4_000_000)))
_TIMEOUT = int(os.getenv("SCRAPER_TIMEOUT_SEC", "15"))
_DRY_RUN = os.getenv("ADAPTER_DRY_RUN", "0") == "1"

# 허용 URL 스키마 (SSRF 방지)
_ALLOWED_SCHEMES = frozenset({"http", "https"})
_PRIVATE_HOST_RE = re.compile(
    r"^(localhost|127\.|10\.|172\.(1[6-9]|2\d|3[01])\.|192\.168\.|::1|0\.0\.0\.0)",
    re.IGNORECASE,
)

# 가격 통화 심볼 → ISO 코드
_CURRENCY_SYMBOLS: dict = {
    "$": "USD",
    "＄": "USD",
    "€": "EUR",
    "£": "GBP",
    "¥": "JPY",
    "￥": "JPY",
    "₩": "KRW",
    "￦": "KRW",
    "元": "CNY",
    "yuan": "CNY",
}


@dataclass
class ScrapedProduct:
    """범용 수집 결과."""

    source_url: str
    domain: str
    title: str
    description: str
    images: list = field(default_factory=list)
    price: Optional[Decimal] = None
    currency: str = "USD"
    brand: Optional[str] = None
    sku: Optional[str] = None
    in_stock: Optional[bool] = None
    options: list = field(default_factory=list)   # [{name, values}]
    specs: list = field(default_factory=list)     # [(label, value)] — 상세 스펙표(원산지 등 실측 소스)
    raw_meta: dict = field(default_factory=dict)
    extraction_method: str = ""   # "json-ld" / "og" / "heuristic"
    confidence: float = 0.0       # 0.0~1.0

    def to_dict(self) -> dict:
        """JSON 직렬화용 딕셔너리."""
        return {
            "source_url": self.source_url,
            "domain": self.domain,
            "title": self.title,
            "description": self.description,
            "images": self.images,
            "price": str(self.price) if self.price is not None else None,
            "currency": self.currency,
            "brand": self.brand,
            "specs": self.specs,
            "sku": self.sku,
            "in_stock": self.in_stock,
            "options": self.options,
            "extraction_method": self.extraction_method,
            "confidence": self.confidence,
        }

    @property
    def needs_adapter(self) -> bool:
        """신뢰도 미달 → 어댑터 필요."""
        return self.confidence < 0.5


def _is_safe_url(url: str) -> bool:
    """SSRF 방지: http/https 스키마, 내부 IP 차단."""
    try:
        parsed = urlparse(url)
        if parsed.scheme not in _ALLOWED_SCHEMES:
            return False
        host = parsed.hostname or ""
        if _PRIVATE_HOST_RE.match(host):
            logger.warning("내부 호스트 차단 (SSRF 방지): %s", host)
            return False
        return True
    except Exception:
        return False


def _fetch_html(url: str, timeout: int = _TIMEOUT) -> Optional[str]:
    """URL에서 HTML fetch (최대 1MB)."""
    if _DRY_RUN:
        logger.debug("ADAPTER_DRY_RUN=1 — HTTP 요청 생략: %s", url)
        return None
    if not _is_safe_url(url):
        logger.warning("안전하지 않은 URL 거부: %s", url[:100])
        return None
    try:
        import requests
        headers = {
            "User-Agent": _USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8,ja;q=0.7",
        }
        from .amazon_pdp import is_amazon_page as _is_amz
        amazon = _is_amz(None, url)
        if amazon:
            # 오라클 실측(10-07, vault scripts/amz_http.py): Accept-Encoding까지 갖춘 요청은 70/70 열렸다 · en-US로 읽는다
            headers.update({"Accept-Language": "en-US,en;q=0.9", "Accept-Encoding": "gzip, deflate"})
        cap = _MAX_HTML_BYTES_AMAZON if amazon else _MAX_HTML_BYTES
        resp = requests.get(url, headers=headers, timeout=timeout, stream=True)
        resp.raise_for_status()
        # 상한 이상 다운로드 방지(아마존은 더 길게 — 사진 데이터가 뒤에 있다)
        content = b""
        for chunk in resp.iter_content(chunk_size=65536):
            content += chunk
            if len(content) >= cap:
                break
        text = content.decode(resp.apparent_encoding or "utf-8", errors="replace")
        if amazon:
            from . import amazon_session as _as
            if _as.blocked(text) and _as.enabled():
                # 오너 11-29 감독 4: 쿠키 없는 새 손님이라 확인 화면 — 한 손님 세션(쿠키 통 · 「계속 쇼핑」 단추 한 번)으로 다시
                return _as.fetch(url) or text
        return text
    except Exception as exc:
        logger.warning("HTML fetch 실패 (%s): %s", url[:100], exc)
        try:
            from .amazon_pdp import is_amazon_page as _is_amz2
            from . import amazon_session as _as
            if _is_amz2(None, url) and _as.enabled():
                return _as.fetch(url)                               # 503 등으로 막힌 아마존도 세션으로 한 번 더
        except Exception:                                           # noqa: BLE001
            pass
        return None


def _parse_price(price_str: str) -> Optional[Decimal]:
    """가격 문자열 → Decimal. 통화 심볼 제거 후 파싱."""
    if not price_str:
        return None
    try:
        cleaned = price_str.replace(",", "").strip()
        # 통화 심볼 제거
        for sym in _CURRENCY_SYMBOLS:
            cleaned = cleaned.replace(sym, "")
        cleaned = cleaned.strip()
        m = re.fullmatch(r"\d+(?:\.\d{1,6})?", cleaned)
        if m:
            val = Decimal(m.group())
            return val if val > 0 else None
    except (InvalidOperation, Exception):
        pass
    return None


def _detect_currency_from_symbol(text: str) -> str:
    """가격 문자열에서 통화 코드 감지."""
    for sym, code in _CURRENCY_SYMBOLS.items():
        if sym in text:
            return code
    return "USD"


def _extract_domain(url: str) -> str:
    """URL → 도메인 (www. 제거)."""
    try:
        host = urlparse(url).netloc.lower()
        return host[4:] if host.startswith("www.") else host
    except Exception:
        return ""


# 상품 이미지가 아닌 것으로 보이는 URL 패턴(로고/아이콘/배너/플래그/추적픽셀/문서아이콘 등)
# v11 P0: 무관 이미지(태극기 flags·openingemail·supplier-public-tag·*.slim.png·pdf/doc·화살표 등) 제외.
_NON_PRODUCT_IMG_RE = re.compile(
    r"(logo|sprite|icon|favicon|avatar|placeholder|loading|blank|pixel|spinner|"
    r"banner|badge|button|arrow|chevron|caret|star_|rating|flags?|emoji|"
    r"openingemail|supplier-public-tag|public-tag|\.slim\.|tracking|beacon|"
    r"watermark|qr[-_]?code|coupon|thumb_nav|nav_|/pdf|pdf[-_]|\.pdf|"
    r"\.doc|doc[-_]icon|/doc/|/document/|1x1|transparent\.|spacer)",
    re.IGNORECASE,
)


def is_product_image(url: str) -> bool:
    """상품 이미지로 보이는 URL인가? (data:/빈값/블랙리스트 패턴 제외)"""
    s = (url or "").strip()
    if not s or s.startswith("data:"):
        return False
    if not s.startswith("http") and not s.startswith("//"):
        return False
    return not _NON_PRODUCT_IMG_RE.search(s)


def filter_product_images(urls) -> list:
    """이미지 URL 목록에서 무관 이미지를 제거하고 순서 유지·중복 제거(첫 번째=대표).

    오너 11-26 저녁 ⑤: 썸네일 주소는 원본 주소로 바꾼 뒤 거른다 — **실측으로 커짐이 확인된 규칙만**(알리 `_480x480q75.jpg_.avif` 꼬리 ·
    테무 `?imageView2` 질의, `image_fullsize.to_fullsize`). 다른 소싱처 주소는 그대로. 바꾼 뒤 중복을 거르므로 썸네일·원본 두 장이 한 장이 된다."""
    from src.collectors.image_fullsize import to_fullsize
    out, seen = [], set()
    for u in (urls or []):
        s = str(u or "").strip()
        if s:
            s = to_fullsize(s) or s
        if not s or s in seen or not is_product_image(s):
            continue
        seen.add(s)
        out.append(s)
    return out


# v16 P0: og:description 등에 들어오는 '사이트 공통 마케팅 필러'(상품 설명 아님) 탐지.
# Temu/알리/쇼핑몰 공통 카피를 실제 상품 설명으로 저장/번역하지 않기 위함. 보수적(알려진 카피만).
_FILLER_DESC_RE = re.compile(
    r"("
    r"절약을\s*시작|쇼핑하여\s*절약|에서\s*쇼핑하여|최저가로\s*쇼핑|지금\s*쇼핑하세요|"
    r"가장\s*저렴한\s*가격으로|최저가로\s*구매|에서\s*구매하세요|"   # v39-E2 #3: Temu 류 한 줄 템플릿 필러
    r"여기를\s*눌러|링크를\s*확인하세요|"
    # v42 1-6: Temu류 자동 필러 — "{사이트}에서 이 {상품}을 확인하세요" + "…제품도 좋아할 수 있습니다".
    r"[A-Za-z가-힣]+에서\s*이\s*.{0,60}?[을를]\s*확인하세요|"
    r"(제품|상품)도\s*좋아(할|하실)\s*수\s*있(습니다|어요|을)|"
    r"(당신은|여러분은|귀하는)?\s*.{0,20}?(제품|상품)도\s*좋아하실\s*(수|것)|"
    r"smarter\s+shopping,?\s*better\s+living|"
    r"start\s+saving|save\s+big\b|shop\b.{0,30}\band\s+save\b|"
    r"free\s+shipping\s+on\s+(all\s+)?orders|"
    r"latest\s+.{0,24}(styles|trends|fashion).{0,24}(best|low(est)?)\s+price|"
    r"discover\s+(quality|amazing)\s+products\s+at"
    r")",
    re.IGNORECASE,
)


# F42b 실측(오너 2026-09-20 카나리 1호): 티몰 **셀러 카드**가 상세설명에 들어갔다 —
#   `旗舰店`(플래그십 스토어) · `88VIP` · `发货`(발송) · `回复`(응답률).
#   이건 상품 설명이 아니라 **판매자 정보 블록**이다. 마켓에 그대로 나가면 남의 가게 광고를
#   우리 상세에 싣는 셈이고, 한국 구매자에겐 읽히지도 않는다.
#   **오너가 실제로 본 토큰만** 넣는다 — 비슷해 보이는 말을 더 넣으면 그게 발명이고,
#   진짜 상세("发货地"가 스펙표에 있는 경우 등)를 지울 위험이 생긴다.
_SELLER_CARD_TOKENS = ("旗舰店", "88VIP", "发货", "回复")


def strip_seller_card(text: str) -> str:
    """상세설명에서 **판매자 카드 줄**을 덜어낸다. 남는 게 없으면 빈 문자열 (F42b).

    줄 단위로 덜어낸다 — 통째로 버리면 같은 블록에 붙어 온 **진짜 상세**까지 잃는다.

    > ★ **쓰레기를 보내느니 빈 설명이 낫다.** (오너: 「상세 없으면 빈 설명이 낫다」)
    > 빈 설명은 마켓 템플릿이 받아 주고, 셀러가 채울 자리가 남는다.
    > 남의 가게 광고는 받아 주는 데가 없다.
    """
    raw = str(text or "")
    if not raw.strip():
        return ""
    kept = [ln for ln in raw.splitlines()
            if not any(tok in ln for tok in _SELLER_CARD_TOKENS)]
    out = "\n".join(kept).strip()
    # 줄을 덜어낸 뒤 남은 게 부스러기면(공백·구두점뿐) 빈 설명으로 둔다.
    return "" if not re.sub(r"[\s·,./|–—-]+", "", out) else out


def is_filler_description(text: str, url: str = "") -> bool:
    """상품 설명이 아니라 사이트 공통 마케팅 필러인가? (알려진 카피만 — 보수적, 오탐 최소화)"""
    t = (text or "").strip()
    if not t:
        return False
    return bool(_FILLER_DESC_RE.search(t))


# v39-E2 #3: PDP 상세 영역에서 본문 텍스트 + 스펙/속성 표를 추출(광고/리뷰/네비 제외).
def extract_amazon_pdp(html: Optional[str], url: str = "") -> dict:
    """아마존 PDP **실측 추출** — 제목·브랜드·스펙표. 마크업 없으면 빈값(가짜 생성 0).

    범용 detail-scope 셀렉터가 아마존 마크업을 하나도 못 잡아(root None → specs 0) 제목이 'Subtotal'로
    오추출되고 브랜드가 None이던 근원 수리. 실 스냅샷(2.4MB)에서 확인된 마크업만 타깃:
      - 제목 `#productTitle` · 브랜드 `tr.po-brand` 값 셀 → 폴백 `#bylineInfo`("Visit the X Store")
      - 스펙 `tr[class*=po-]`(제품 개요 표) · `#productDetails_techSpec_section_1 tr` · `#detailBullets_feature_div li`
    반환 {"title","brand","specs":[(label,value)]}. 원산지(Country of Origin)는 이 스펙표에 있으면 잡힌다.
    """
    out = {"title": "", "brand": "", "specs": []}
    if not html:
        return out
    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "html.parser")
    except Exception:
        return out

    def _txt(el):
        return re.sub(r"\s+", " ", el.get_text(" ", strip=True)) if el is not None else ""

    try:
        out["title"] = _txt(soup.select_one("#productTitle"))
    except Exception:
        pass
    # 브랜드: 제품 개요 표의 Brand 행이 가장 깨끗(값만) → 없으면 byline 문구 정제.
    try:
        for tr in soup.select('tr[class*="po-brand"]'):
            tds = tr.find_all("td")
            if len(tds) >= 2:
                out["brand"] = _txt(tds[1])
                break
        if not out["brand"]:
            t = _txt(soup.select_one("#bylineInfo"))
            m = (re.search(r"Visit the (.+?) Store", t, re.I)
                 or re.search(r"Brand\s*[:：]\s*(.+)", t, re.I))
            if m:
                out["brand"] = m.group(1).strip()
    except Exception:
        pass

    specs, seen = [], set()

    def _add(label, value):
        # 아마존 detailBullets는 양방향 마크(‏ ‎)와 콜론이 섞인다 — 정리 후 저장.
        label = re.sub(r"[‎‏]", "", str(label or "")).strip(" :：·- ")
        value = re.sub(r"[‎‏]", "", str(value or "")).strip(" :： ")
        label, value = re.sub(r"\s+", " ", label), re.sub(r"\s+", " ", value)
        if not label or not value or len(label) > 60 or len(value) > 200:
            return
        k = label.lower()
        if k in seen:
            return
        seen.add(k)
        specs.append((label, value))

    try:
        for sel in ('tr[class*="po-"]', "#productDetails_techSpec_section_1 tr",
                    "#productDetails_detailBullets_sections1 tr", "#prodDetails tr"):
            for tr in soup.select(sel):
                cells = tr.find_all(["th", "td"])
                if len(cells) >= 2:
                    _add(_txt(cells[0]), _txt(cells[1]))
        for li in soup.select("#detailBullets_feature_div li, #detailBulletsWrapper_feature_div li"):
            t = _txt(li)
            if ":" in t or "：" in t:
                lbl, _, val = t.replace("：", ":").partition(":")
                _add(lbl, val)
    except Exception:
        pass
    out["specs"] = specs[:40]
    return out


def extract_detail_description(html: Optional[str], url: str = "") -> dict:
    """상세설명 영역의 ① 본문 텍스트 ② 스펙/속성 표를 추출.

    Returns: {"text": str, "specs": [(label, value), ...]}
    못 찾거나 필러뿐이면 빈값(가짜 생성 0 — 호출부가 AI 초안으로 폴백).
    """
    out = {"text": "", "specs": []}
    if not html:
        return out
    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "html.parser")
    except Exception:
        return out

    # 상세 영역 컨테이너 후보
    root = None
    for sel in _DETAIL_SCOPE_SELECTORS:
        try:
            el = soup.select_one(sel)
        except Exception:
            el = None
        if el is not None and not _in_non_product_region(el, max_depth=4):
            root = el
            break
    if root is None:
        # 범용 스코프 미매칭(아마존 등) → 사이트 실측 추출로 폴백(specs 0 → 실값).
        amz = extract_amazon_pdp(html, url)
        if amz.get("specs"):
            out["specs"] = amz["specs"]
        return out

    # ① 스펙/속성 표: <table> th/td, <dl> dt/dd, '라벨: 값' li
    specs: list = []
    seen_lbl = set()

    def _add_spec(label, value):
        label = re.sub(r"\s+", " ", str(label or "")).strip(" :·-")
        value = re.sub(r"\s+", " ", str(value or "")).strip()
        if not label or not value or len(label) > 40 or len(value) > 200:
            return
        key = label.lower()
        if key in seen_lbl:
            return
        seen_lbl.add(key)
        specs.append((label, value))

    try:
        for tr in root.find_all("tr"):
            cells = tr.find_all(["th", "td"])
            if len(cells) >= 2:
                _add_spec(cells[0].get_text(" ", strip=True), cells[1].get_text(" ", strip=True))
        for dl in root.find_all("dl"):
            dts, dds = dl.find_all("dt"), dl.find_all("dd")
            for dt, dd in zip(dts, dds):
                _add_spec(dt.get_text(" ", strip=True), dd.get_text(" ", strip=True))
    except Exception:
        pass

    # ② 본문 텍스트: 단락/리스트(스펙 행 제외), 필러 제외, 너무 짧은 조각 제외
    parts: list = []
    try:
        for node in root.find_all(["p", "li", "span", "div"], recursive=True):
            if node.find(["p", "li", "table", "dl"]):   # 컨테이너성 노드 스킵(중복 방지)
                continue
            txt = node.get_text(" ", strip=True)
            if not txt or len(txt) < 8 or is_filler_description(txt):
                continue
            if ":" in txt and len(txt) < 60:            # 스펙 라인은 specs로 이미 처리
                continue
            parts.append(txt)
            if len(" ".join(parts)) > 4000:
                break
    except Exception:
        pass

    # 중복 제거(순서 유지)
    uniq, seen_t = [], set()
    for t in parts:
        if t not in seen_t:
            seen_t.add(t)
            uniq.append(t)
    out["text"] = "\n".join(uniq)[:4000]
    out["specs"] = specs[:30]
    return out


# v39-E2 #1: 가격 노드 후보 / 할인전(취소선·원가) 표식.
_PRICE_NODE_RE = re.compile(r"(price|amount|cost|sale[-_]?price|current[-_]?price)", re.IGNORECASE)
_ORIG_PRICE_RE = re.compile(
    r"(original|was[-_ ]?price|strike|line[-_]?through|regular|list[-_]?price|"
    r"old[-_]?price|del|compare[-_]?at|before|정가|원가|할인전)",
    re.IGNORECASE,
)
_PRICE_TEXT_RE = re.compile(
    r"([\$＄€£¥￥₩￦])\s*([\d,]+(?:\.\d{1,2})?)"
    r"|([\d,]+(?:\.\d{1,2})?)\s*(USD|EUR|GBP|JPY|KRW|CNY|원)",
    re.IGNORECASE,
)


def _node_is_original_price(el) -> bool:
    """이 노드(또는 조상)가 '할인전/정가'(취소선) 표식인가 → 현재가 아님(제외)."""
    cur = el
    depth = 0
    while cur is not None and depth < 4:
        try:
            if cur.name in ("del", "s", "strike"):
                return True
            tok = " ".join((cur.get("class") or []) + [cur.get("id") or ""])
            if tok and _ORIG_PRICE_RE.search(tok):
                return True
            style = (cur.get("style") or "").lower()
            if "line-through" in style:
                return True
        except Exception:
            pass
        cur = getattr(cur, "parent", None)
        depth += 1
    return False


def _extract_scoped_price(soup, base_url: str = ""):
    """PDP 컨테이너 안에서 '현재가(판매가)'를 추출. 추천/리뷰 영역·취소선(할인전) 제외.

    Returns: (Decimal|None, currency_str). 못 찾으면 (None, "")  — 호출부가 정직 폴백.
    """
    try:
        scope = _find_product_scope(soup)
    except Exception:
        scope = soup
    if scope is None:
        return (None, "")

    def _parse_from(text):
        m = _PRICE_TEXT_RE.search(text or "")
        if not m:
            return (None, "")
        sym = m.group(1) or ""
        num = m.group(2) or m.group(3) or ""
        code = m.group(4) or ""
        val = _parse_price(num)
        if not val:
            return (None, "")
        cur = code.upper() if code else _CURRENCY_SYMBOLS.get(sym, "USD")
        if cur == "원" or sym in ("₩", "￦"):
            cur = "KRW"
        return (val, cur)

    # 가격 클래스/속성을 가진 노드 후보 — 현재가(취소선 아님) 우선.
    candidates = []
    try:
        nodes = scope.select(
            '[class*="price" i], [class*="Price"], [itemprop="price"], [data-price], '
            '[class*="amount" i]'
        )
    except Exception:
        nodes = []
    for el in nodes:
        try:
            if _in_non_product_region(el, max_depth=6) or _node_is_original_price(el):
                continue
            # 컨테이너성 노드(자식에 가격노드/취소선 포함)는 스킵 → 리프 현재가 노드 우선.
            if el.find(["del", "s", "strike"]) or el.select_one('[class*="price" i], [itemprop="price"]'):
                continue
            # 알려진 가격 속성(itemprop=price content / data-price)은 통화기호 없는 bare 숫자도 허용.
            attr = el.get("content") or el.get("data-price")
            if attr:
                val = _parse_price(str(attr))
                if val is not None:
                    _, cur = _parse_from(el.get_text(" ", strip=True))
                    candidates.append((val, cur or "USD"))
                    continue
            val, cur = _parse_from(el.get_text(" ", strip=True))
            if val is not None:
                candidates.append((val, cur))
        except Exception:
            continue

    if candidates:
        return candidates[0]   # DOM 순서상 첫 현재가(메인 PDP 가격 영역)
    return (None, "")


# v39 D: 치환 실패 플레이스홀더 토큰 — 소스 사이트가 미치환한 템플릿 변수가 제목/상세에 그대로 노출되는 것 방지.
#   예: "{REGION_NAME - Temu Republic of Korea}", "{site_name}", "{{title}}", "%PRODUCT_NAME%".
#   보수적: CAPS 식별자(REGION_NAME 등) 또는 명백한 템플릿 토큰만 제거 — 정상 텍스트 오탐 최소.
_PLACEHOLDER_RE = re.compile(
    r"\{\{[^{}]*\}\}"                       # {{ ... }} 이중 중괄호 템플릿
    r"|\{[^{}]*[A-Z][A-Z0-9_]{2,}[^{}]*\}"  # { ... CAPS_TOKEN ... } (REGION_NAME 등 포함)
    r"|%[A-Z][A-Z0-9_]{2,}%"               # %PRODUCT_NAME% 류
    r"|\$\{[^{}]*\}"                        # ${...}
)


def strip_placeholder_tokens(text: str) -> str:
    """사용자 노출 제목/상세에서 치환 실패 플레이스홀더 토큰을 제거(가짜값 대체 금지 — 그냥 빼고 공백 정리)."""
    t = text or ""
    if not t or ("{" not in t and "%" not in t):
        return t
    t = _PLACEHOLDER_RE.sub(" ", t)
    # 토큰 제거 후 남은 군더더기 정리: 연속 공백·고립 구분자(- · | ,) 다듬기.
    t = re.sub(r"\s{2,}", " ", t)
    t = re.sub(r"^[\s\-·|,]+|[\s\-·|,]+$", "", t)
    return t.strip()


def extract_reviews(html: str, limit: int = 20) -> list:
    """페이지 HTML에서 해당 상품 리뷰(별점·본문·작성자)를 best-effort 추출. JSON-LD Product.review 우선.

    없으면 빈 리스트(가짜 리뷰 생성 금지). 추천/연관 상품 리뷰 혼입을 줄이기 위해 JSON-LD를 우선한다.
    """
    reviews: list = []
    if not html:
        return reviews
    try:
        import json as _json
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "html.parser")
        for sc in soup.find_all("script", attrs={"type": "application/ld+json"}):
            try:
                obj = _json.loads(sc.string or sc.get_text() or "")
            except Exception:
                continue
            nodes = obj if isinstance(obj, list) else [obj]
            for node in nodes:
                if not isinstance(node, dict):
                    continue
                revs = node.get("review") or node.get("reviews")
                if isinstance(revs, dict):
                    revs = [revs]
                if not isinstance(revs, list):
                    continue
                for r in revs:
                    if not isinstance(r, dict):
                        continue
                    body = str(r.get("reviewBody") or r.get("description") or "").strip()
                    rating = None
                    rr = r.get("reviewRating") or {}
                    if isinstance(rr, dict):
                        try:
                            rating = float(rr.get("ratingValue"))
                        except (TypeError, ValueError):
                            rating = None
                    author = r.get("author")
                    if isinstance(author, dict):
                        author = author.get("name", "")
                    if body or rating is not None:
                        reviews.append({"body": body[:500], "rating": rating,
                                        "author": str(author or "")[:60]})
                    if len(reviews) >= limit:
                        return reviews
    except Exception:
        return reviews
    return reviews


# v16 P0: '현재 상품(PDD)'이 아닌 영역 — 추천/연관/함께 본/스폰서/랭킹/최근 본/푸터 등.
# 이런 컨테이너 안의 이미지·가격은 '다른 상품' 것이므로 수집에서 제외해 혼입을 막는다(class/id 의미 기반).
_NON_PRODUCT_REGION_RE = re.compile(
    r"(recommend|related|similar|also[-_ ]?(bought|viewed|like)|you[-_ ]?may|"
    r"frequently[-_ ]?bought|sponsored|advert|promotion|ranking|best[-_ ]?seller|"
    r"recently[-_ ]?viewed|history|carousel|slider|cross[-_ ]?sell|up[-_ ]?sell|"
    r"comparison|footer|site[-_ ]?footer|navbar|header[-_ ]?nav|breadcrumb|"
    r"more[-_ ]?to[-_ ]?explore|other[-_ ]?products|popular|trending|"
    # v33: 리뷰/문의/댓글 영역의 썸네일도 '상품 이미지' 아님 → 제외
    r"review|comment|reply|\bqna\b|q[-_ ]?and[-_ ]?a|feedback|testimonial)",
    re.IGNORECASE,
)

# v33: 상품 상세(PDP) 메인 컨테이너 후보 — 여기로 이미지 수집 스코프를 좁혀 '엉뚱한' 이미지 차단.
_PRODUCT_SCOPE_SELECTORS = (
    '[itemtype*="Product"]', '[itemtype*="product"]',
    '#productDetail', '#product-detail', '#productInfo', '#goods_detail',
    '.product-detail', '.product-info', '.product-gallery', '.product-images',
    '.goods-detail', '.goodsDetail', '.pdp', '.detail-gallery',
    '[class*="product-detail"]', '[class*="productDetail"]', '[class*="goodsView"]',
)


def _find_product_scope(soup):
    """상품 상세 메인 컨테이너를 찾으면 그걸 반환(이미지 수집 스코프 한정), 못 찾으면 soup 전체.

    보수적: 컨테이너가 비-상품 영역이 아니고 이미지를 2장 이상 가질 때만 스코프로 채택
    (recall 손실 방지 — 명확할 때만 좁힌다).
    """
    for sel in _PRODUCT_SCOPE_SELECTORS:
        try:
            el = soup.select_one(sel)
        except Exception:
            el = None
        if el is None:
            continue
        try:
            if _in_non_product_region(el, max_depth=4):
                continue
            if len(el.find_all("img")) >= 2:
                return el
        except Exception:
            continue
    return soup


def _in_non_product_region(node, max_depth: int = 8) -> bool:
    """노드의 조상 중 추천/연관/푸터 등 '다른 상품' 영역이 있으면 True (최대 max_depth 단계)."""
    cur = getattr(node, "parent", None)
    depth = 0
    while cur is not None and depth < max_depth:
        try:
            tokens = " ".join(
                (cur.get("class") or []) + [cur.get("id") or "", cur.get("data-section") or ""]
            )
        except Exception:
            tokens = ""
        if tokens and _NON_PRODUCT_REGION_RE.search(tokens):
            return True
        cur = getattr(cur, "parent", None)
        depth += 1
    return False


def _collect_dom_images(soup, base_url: str) -> list:
    """페이지 DOM에서 상품 이미지를 최대한 수집한다.

    - src + lazy-load 속성(data-src/data-original/data-lazy/data-srcset) + srcset(최대 해상도)
    - data: URI, 로고/아이콘/배너/플레이스홀더/플래그/추적픽셀/문서 패턴 제외
    - width/height 속성이 명시돼 있고 작으면(아이콘/픽셀) 제외
    - v16: 추천/연관/함께 본/스폰서/푸터 등 '다른 상품' 영역의 이미지는 제외(PDD 스코프, 혼입 방지)
    - 상대경로 절대화, 순서 유지 중복 제거
    """
    out: list = []
    seen = set()
    scope = _find_product_scope(soup)   # v33: PDP 컨테이너로 스코프 한정(엉뚱 이미지 차단)

    def _abs(s: str) -> str:
        s = (s or "").strip()
        if not s or s.startswith("data:"):
            return ""
        if s.startswith("//"):
            s = "https:" + s
        elif s.startswith("/"):
            s = urljoin(base_url, s)
        return s if s.startswith("http") else ""

    def _from_srcset(val: str) -> str:
        # "url1 320w, url2 800w" → 가장 큰 후보(마지막) URL
        best = ""
        for part in (val or "").split(","):
            cand = part.strip().split(" ")[0].strip()
            if cand:
                best = cand
        return best

    def _too_small(img) -> bool:
        # width/height 속성이 명시돼 있고 둘 중 하나가 작으면 아이콘/픽셀로 보고 제외.
        for attr in ("width", "height"):
            v = (img.get(attr) or "").strip().replace("px", "")
            try:
                if v and float(v) < 100:
                    return True
            except (TypeError, ValueError):
                pass
        return False

    for img in scope.find_all("img"):
        cand = ""
        for attr in ("src", "data-src", "data-original", "data-lazy",
                     "data-lazy-src", "data-image", "data-zoom-image"):
            v = img.get(attr)
            if v:
                cand = v
                break
        if not cand:
            ss = img.get("srcset") or img.get("data-srcset")
            if ss:
                cand = _from_srcset(ss)
        url = _abs(cand)
        if not url or url in seen:
            continue
        if _NON_PRODUCT_IMG_RE.search(url):
            continue
        if _too_small(img):
            continue
        if _in_non_product_region(img):    # v16: 추천/연관/푸터 영역의 다른 상품 이미지 제외
            continue
        seen.add(url)
        out.append(url)

    # <source srcset> (picture 요소) 도 수집 — 동일 PDP 스코프
    for src in scope.find_all("source"):
        ss = src.get("srcset") or src.get("data-srcset")
        url = _abs(_from_srcset(ss)) if ss else ""
        if url and url not in seen and not _NON_PRODUCT_IMG_RE.search(url):
            seen.add(url)
            out.append(url)

    return out


# v39-E2 #2: 갤러리(대표·썸네일) vs 상세(본문) 이미지 영역 선택자.
_GALLERY_SCOPE_SELECTORS = (
    '.product-gallery', '.product-images', '.product-image', '.image-gallery',
    '[class*="gallery"]', '[class*="thumbnail"]', '[class*="thumb"]',
    '[class*="carousel"]', '[class*="swiper"]', '[class*="main-image"]',
    '[class*="mainImage"]', '[class*="productImage"]', '[data-gallery]',
)
_DETAIL_SCOPE_SELECTORS = (
    '#description', '#productDescription', '#detail', '#goods_detail', '#detailArea',
    '.product-description', '.description', '.detail-content', '.detail',
    '[class*="detail-content"]', '[class*="detailContent"]', '[class*="description"]',
    '[class*="goods-detail"]', '[class*="goodsDetail"]', '[id*="description"]',
)


def _imgs_from_root(root, base_url: str, seen: set) -> list:
    """주어진 컨테이너 안의 상품 이미지를 추출(무관/소형/비-상품영역 제외, 중복 제거). seen은 누적 공유."""
    out: list = []
    if root is None:
        return out

    def _abs(s: str) -> str:
        s = (s or "").strip()
        if not s or s.startswith("data:"):
            return ""
        if s.startswith("//"):
            s = "https:" + s
        elif s.startswith("/"):
            s = urljoin(base_url, s)
        return s if s.startswith("http") else ""

    def _from_srcset(val: str) -> str:
        best = ""
        for part in (val or "").split(","):
            cand = part.strip().split(" ")[0].strip()
            if cand:
                best = cand
        return best

    def _too_small(img) -> bool:
        for attr in ("width", "height"):
            v = (img.get(attr) or "").strip().replace("px", "")
            try:
                if v and float(v) < 100:
                    return True
            except (TypeError, ValueError):
                pass
        return False

    for img in root.find_all("img"):
        cand = ""
        for attr in ("src", "data-src", "data-original", "data-lazy",
                     "data-lazy-src", "data-image", "data-zoom-image"):
            if img.get(attr):
                cand = img.get(attr)
                break
        if not cand:
            ss = img.get("srcset") or img.get("data-srcset")
            if ss:
                cand = _from_srcset(ss)
        url = _abs(cand)
        if not url or url in seen or _NON_PRODUCT_IMG_RE.search(url) or _too_small(img):
            continue
        if _in_non_product_region(img):
            continue
        seen.add(url)
        out.append(url)
    return out


def collect_image_buckets(html: Optional[str], url: str) -> dict:
    """이미지를 갤러리(대표·썸네일)와 상세(본문) 두 버킷으로 분리.

    - 갤러리: PDP 상단 메인 이미지 캐러셀/썸네일 = 마켓 대표·상품 이미지(첫 번째=대표).
    - 상세: 상세설명(description/detail) 영역 안의 이미지 = 상세페이지 본문용.
    - 양쪽 모두 로고·아이콘·배너·추천/리뷰 영역 이미지 제외. 중복은 갤러리 우선(대표).
    못 찾으면 빈 리스트(가짜 생성 0). 둘 다 비면 호출부가 기존 통합 이미지로 폴백.
    """
    result = {"gallery": [], "detail": []}
    if not html:
        return result
    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "html.parser")
    except Exception:
        return result

    seen: set = set()
    # 갤러리 먼저(대표 우선 → seen 선점)
    for sel in _GALLERY_SCOPE_SELECTORS:
        try:
            for el in soup.select(sel):
                if _in_non_product_region(el, max_depth=4):
                    continue
                result["gallery"].extend(_imgs_from_root(el, url, seen))
        except Exception:
            continue
    # 상세(본문)
    for sel in _DETAIL_SCOPE_SELECTORS:
        try:
            for el in soup.select(sel):
                if _in_non_product_region(el, max_depth=4):
                    continue
                result["detail"].extend(_imgs_from_root(el, url, seen))
        except Exception:
            continue
    return result


# 옵션 그룹 라벨로 인정할 키워드(한/영) — 색상·사이즈·수량·규격·스타일·변형 등.
_OPTION_LABEL_RE = re.compile(
    r"(색상|컬러|색깔|사이즈|크기|치수|규격|용량|수량|개수|스타일|종류|타입|모델|구성|"
    r"옵션|선택|color|colour|size|quantity|qty|variant|variation|style|type|model|spec)",
    re.IGNORECASE,
)
# 옵션 값으로 보기 어려운 잡텍스트(가격/안내문 등) — 너무 길거나 가격 문자열은 제외.
_OPTION_VALUE_BAD_RE = re.compile(r"(원|₩|\$|¥|€|£|장바구니|구매|cart|add to|배송|리뷰|review)", re.IGNORECASE)


def _collect_dom_options(soup) -> list:
    """렌더된 DOM에서 옵션(색상/사이즈/수량 등)을 보수적으로 수집.

    1) <select> 드롭다운 → {name, values}(placeholder 제외).
    2) 라벨 텍스트가 옵션 키워드인 그룹의 클릭 가능 자식(버튼/스와치/li/img[alt]) 값.
    확신 없으면 비움(거짓 데이터 금지). 값은 짧은 텍스트만, 캡 적용.
    """
    options: list = []
    seen_names = set()

    def _clean(v: str) -> str:
        return re.sub(r"\s+", " ", (v or "")).strip()

    def _add(name: str, values: list) -> None:
        name = _clean(name)[:40] or "옵션"
        vals, seenv = [], set()
        for v in values:
            cv = _clean(v)
            if not cv or len(cv) > 40 or _OPTION_VALUE_BAD_RE.search(cv):
                continue
            if cv in seenv:
                continue
            seenv.add(cv)
            vals.append(cv)
            if len(vals) >= 40:
                break
        key = name.lower()
        if len(vals) >= 2 and key not in seen_names:   # 값이 2개 이상일 때만 옵션으로 인정
            seen_names.add(key)
            options.append({"name": name, "values": vals})

    # 1) <select>
    try:
        for sel in soup.find_all("select"):
            opts = [o.get_text() for o in sel.find_all("option")
                    if (o.get_text() or "").strip() and not o.get("disabled")]
            # placeholder("선택하세요" 류) 첫 항목 제거 추정
            if opts and re.search(r"(선택|choose|select|please)", opts[0], re.IGNORECASE):
                opts = opts[1:]
            name = sel.get("aria-label") or sel.get("name") or sel.get("id") or "옵션"
            _add(name, opts)
    except Exception:
        pass

    # 2) 라벨된 스와치 그룹
    try:
        for lab in soup.find_all(["label", "h2", "h3", "h4", "span", "div", "dt"]):
            txt = _clean(lab.get_text())
            if not txt or len(txt) > 24 or not _OPTION_LABEL_RE.search(txt):
                continue
            # 라벨 다음 형제/부모 내에서 클릭 가능 후보 텍스트 수집
            group = lab.find_next_sibling() or lab.parent
            if not group:
                continue
            cands = group.find_all(["button", "li", "a"], limit=60)
            values = []
            for c in cands:
                v = _clean(c.get_text()) or _clean(c.get("aria-label") or "")
                if not v:
                    img = c.find("img")
                    if img:
                        v = _clean(img.get("alt") or "")
                if v:
                    values.append(v)
            if values:
                _add(txt, values)
    except Exception:
        pass

    return options[:8]   # 옵션 그룹 과다 방지


class UniversalScraper:
    """범용 수집기 — 도메인 불문 상품 메타 추출."""

    name = "universal"

    def fetch(self, url: str) -> ScrapedProduct:
        """URL에서 상품 정보 수집. ADAPTER_DRY_RUN=1이면 빈 결과 반환."""
        html = _fetch_html(url)
        return self.parse_html(html, url)

    def parse_html(self, html: Optional[str], url: str) -> ScrapedProduct:
        """제공된 HTML에서 상품 정보 파싱 (네트워크 fetch 없음).

        크롬확장이 사용자 브라우저의 페이지 HTML을 보내면, 서버가 직접 fetch할 수 없는
        봇 차단(403) 사이트도 동일한 JSON-LD/OG/Microdata/Heuristic 파이프라인으로 수집한다.
        """
        domain = _extract_domain(url)
        empty = ScrapedProduct(
            source_url=url,
            domain=domain,
            title="",
            description="",
            extraction_method="heuristic",
            confidence=0.0,
        )

        if not html:
            return empty

        try:
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(html, "html.parser")
        except ImportError:
            logger.warning("beautifulsoup4 미설치 — 범용 수집기 제한 모드")
            return empty

        # 1~4: JSON-LD → OG → Microdata → Heuristic (순서대로 첫 성공 사용)
        result = (
            self._parse_jsonld(soup, url, domain)
            or self._parse_opengraph(soup, url, domain)
            or self._parse_microdata(soup, url, domain)
            or self._heuristic(soup, url, domain)
        )

        # v11 P0 후처리: 옵션이 비었으면 렌더된 DOM에서 보수적으로 보강(색상/사이즈/수량 등),
        #               이미지는 무관 패턴을 한 번 더 필터(첫 번째=대표 유지).
        if result is not None:
            try:
                if not getattr(result, "options", None):
                    result.options = _collect_dom_options(soup)
            except Exception:
                pass
            try:
                if getattr(result, "images", None):
                    result.images = filter_product_images(result.images)
            except Exception:
                pass
            # 아마존 PDP 실측 보강: 범용 셀렉터가 아마존 마크업을 못 잡아 제목이 'Subtotal'로 오추출되고
            #   브랜드 None, 스펙 0이던 근원 수리. **실측값이 있을 때만** 덮어씀(다른 사이트 영향 0).
            try:
                if "productTitle" in html or "po-brand" in html or "bylineInfo" in html:
                    amz = extract_amazon_pdp(html, url)
                    if amz.get("title"):
                        result.title = amz["title"]
                    if amz.get("brand") and not getattr(result, "brand", None):
                        result.brand = amz["brand"]
                    if amz.get("specs") and not getattr(result, "specs", None):
                        result.specs = amz["specs"]
            except Exception:
                pass
            # 오너 11-26 진단 1: 아마존은 img 태그를 긁지 않는다 — 페이지의 사진 데이터(colorImages·dynamic-image)·
            #   옵션(twister)·가격(priceAmount)·A+에서 읽는다. 사진 데이터를 못 찾으면 사진은 **비워 둔다**(썸네일·배지·추천으로 메우지 않음).
            try:
                from .amazon_pdp import is_amazon_page as _is_amz, parse as _amz_parse
                if _is_amz(html, url):
                    _ap = _amz_parse(html)
                    result.images = list(_ap["images"])
                    if _ap["options"]:
                        result.options = [{"name": o["name"], "values": o["values"]} for o in _ap["options"]]
                    if _ap["price"] and _ap["currency"]:        # 통화를 모르는 가격은 쓰지 않는다(USD로 지어내지 않음)
                        result.price = _parse_price(_ap["price"]) or result.price
                        result.currency = _ap["currency"]
                    if _ap["bullets"] and not (result.description or "").strip():
                        result.description = "\n".join(_ap["bullets"])
                    from .amazon_pdp import variants as _amz_variants
                    result.raw_meta["amazon_pdp"] = {"image_source": _ap["image_source"], "price_source": _ap["price_source"],
                                                     "options": _ap["options"], "detail_images": _ap["detail_images"],
                                                     "images": len(_ap["images"]),
                                                     "variants": _amz_variants(html) if _ap["options"] else {}}
                    result.raw_meta["gallery_images"] = list(_ap["images"])
                    result.raw_meta["detail_images"] = list(_ap["detail_images"])
                    return result
            except Exception as _aexc:
                logger.warning("아마존 페이지 데이터 읽기 실패(범용으로 계속): %s", _aexc)
            # v39-E2 #2: 갤러리(대표) vs 상세(본문) 이미지 버킷 분리 → raw_meta에 저장(호출부가 분리 표시).
            try:
                buckets = collect_image_buckets(html, url)
                gal = filter_product_images(buckets.get("gallery") or [])[:40]
                det = filter_product_images(buckets.get("detail") or [])[:40]
                if gal or det:
                    result.raw_meta["gallery_images"] = gal
                    result.raw_meta["detail_images"] = det
            except Exception:
                pass
        return result

    def _parse_jsonld(self, soup, url: str, domain: str) -> Optional[ScrapedProduct]:
        """JSON-LD schema.org Product 파싱."""
        for script in soup.find_all("script", type="application/ld+json"):
            try:
                raw = script.string or script.get_text() or ""
                data = json.loads(raw)
                schemas = data if isinstance(data, list) else [data]
                for schema in schemas:
                    # Graph 형태 지원
                    if schema.get("@type") == "ItemList":
                        continue
                    if "@graph" in schema:
                        schemas.extend(schema["@graph"])
                        continue
                    if schema.get("@type") not in ("Product", "product"):
                        continue

                    title = schema.get("name", "")
                    desc = schema.get("description", "")
                    brand_raw = schema.get("brand") or {}
                    brand = brand_raw.get("name", "") if isinstance(brand_raw, dict) else str(brand_raw)
                    sku = schema.get("sku") or schema.get("mpn") or ""

                    imgs = schema.get("image", [])
                    if isinstance(imgs, str):
                        imgs = [imgs]
                    elif isinstance(imgs, dict):
                        imgs = [imgs.get("url", "")]
                    images = [i for i in imgs if i]

                    price_val: Optional[Decimal] = None
                    currency = "USD"
                    in_stock: Optional[bool] = None
                    options: list = []

                    offers = schema.get("offers") or {}
                    if isinstance(offers, list):
                        offers = offers[0] if offers else {}
                    if isinstance(offers, dict):
                        price_raw = str(offers.get("price", ""))
                        price_val = _parse_price(price_raw)
                        currency = offers.get("priceCurrency", "USD") or "USD"
                        avail = offers.get("availability", "")
                        if "InStock" in avail:
                            in_stock = True
                        elif "OutOfStock" in avail:
                            in_stock = False

                    # hasVariant / hasMeasurement → options
                    for variant in schema.get("hasVariant", []):
                        opt_name = variant.get("name", "")
                        opt_val = variant.get("value", variant.get("description", ""))
                        if opt_name:
                            options.append({"name": opt_name, "value": opt_val})

                    if not title:
                        continue

                    confidence = 0.4
                    if title:
                        confidence += 0.2
                    if images:
                        confidence += 0.2
                    if price_val:
                        confidence += 0.2

                    return ScrapedProduct(
                        source_url=url,
                        domain=domain,
                        title=title,
                        description=desc,
                        images=list(dict.fromkeys(list(images) + _collect_dom_images(soup, url)))[:40],
                        price=price_val,
                        currency=currency,
                        brand=brand or None,
                        sku=sku or None,
                        in_stock=in_stock,
                        options=options,
                        extraction_method="json-ld",
                        confidence=min(confidence, 1.0),
                    )
            except (json.JSONDecodeError, AttributeError, TypeError):
                continue
        return None

    def _parse_opengraph(self, soup, url: str, domain: str) -> Optional[ScrapedProduct]:
        """Open Graph + Twitter Card 메타태그 파싱."""
        data: dict = {}
        images: list = []

        for tag in soup.find_all("meta"):
            prop = (tag.get("property") or tag.get("name") or "").lower()
            content = tag.get("content") or ""
            if not content or not prop:
                continue

            if prop == "og:title":
                data["title"] = content
            elif prop == "og:description":
                # v16 P0: 사이트 공통 마케팅 필러는 상품 설명으로 저장하지 않는다(정직).
                if not is_filler_description(content):
                    data["description"] = content
            elif prop in ("og:image", "og:image:url"):
                images.append(content)
            elif prop == "product:price:amount":
                data["price"] = content
            elif prop == "product:price:currency":
                data["currency"] = content
            elif prop == "og:site_name":
                data["site_name"] = content
            elif prop == "og:brand":
                data["brand"] = content
            # Twitter Card
            elif prop == "twitter:title" and not data.get("title"):
                data["title"] = content
            elif prop == "twitter:description" and not data.get("description"):
                data["description"] = content
            elif prop == "twitter:image" and not images:
                images.append(content)
            # 가격 관련 추가 메타
            elif prop in ("product:price", "price"):
                if not data.get("price"):
                    data["price"] = content
            elif prop in ("product:availability",):
                data["availability"] = content

        title = data.get("title", "")
        if not title:
            return None

        price_raw = data.get("price", "")
        price_val = _parse_price(price_raw) if price_raw else None
        currency = data.get("currency", "USD") or "USD"
        if not currency and price_raw:
            currency = _detect_currency_from_symbol(price_raw)

        in_stock = None
        avail = data.get("availability", "").lower()
        if "instock" in avail or "in stock" in avail:
            in_stock = True
        elif "outofstock" in avail or "out of stock" in avail:
            in_stock = False

        confidence = 0.3
        if title:
            confidence += 0.2
        if images:
            confidence += 0.2
        if price_val:
            confidence += 0.2
        if data.get("description"):
            confidence += 0.1

        return ScrapedProduct(
            source_url=url,
            domain=domain,
            title=title,
            description=data.get("description", ""),
            images=list(dict.fromkeys(images + _collect_dom_images(soup, url)))[:40],
            price=price_val,
            currency=currency,
            brand=data.get("brand"),
            extraction_method="og",
            confidence=min(confidence, 1.0),
            in_stock=in_stock,
        )

    def _parse_microdata(self, soup, url: str, domain: str) -> Optional[ScrapedProduct]:
        """Microdata (schema.org) 파싱."""
        product_el = soup.find(attrs={"itemtype": re.compile(r"schema\.org/Product", re.I)})
        if not product_el:
            return None

        def _prop(name: str) -> str:
            el = product_el.find(attrs={"itemprop": name})
            if el:
                return el.get("content") or el.get_text(strip=True) or ""
            return ""

        title = _prop("name")
        if not title:
            return None

        desc = _prop("description")
        brand = _prop("brand") or _prop("manufacturer")
        sku = _prop("sku") or _prop("productID")

        price_raw = _prop("price")
        price_val = _parse_price(price_raw) if price_raw else None
        currency = _prop("priceCurrency") or "USD"

        # 이미지
        imgs = []
        for img_el in product_el.find_all(attrs={"itemprop": "image"}):
            src = img_el.get("src") or img_el.get("content") or ""
            if src:
                if src.startswith("//"):
                    src = "https:" + src
                elif src.startswith("/"):
                    src = urljoin(url, src)
                imgs.append(src)

        confidence = 0.35
        if imgs:
            confidence += 0.2
        if price_val:
            confidence += 0.2
        if desc:
            confidence += 0.1

        return ScrapedProduct(
            source_url=url,
            domain=domain,
            title=title,
            description=desc,
            images=imgs[:10],
            price=price_val,
            currency=currency,
            brand=brand or None,
            sku=sku or None,
            extraction_method="microdata",
            confidence=min(confidence, 1.0),
        )

    def _heuristic(self, soup, url: str, domain: str) -> ScrapedProduct:
        """Heuristic: <title> + <h1> + 가격 패턴 + 이미지."""
        scoped = _extract_scoped_price(soup, url)   # v39-E2 #1: PDP 현재가 우선(추천/리뷰·취소선 제외)
        # 제목
        title = ""
        title_tag = soup.find("title")
        if title_tag:
            title = title_tag.get_text(strip=True)
        h1 = soup.find("h1")
        if h1:
            h1_text = h1.get_text(strip=True)
            # h1이 title보다 짧고 더 정확할 수 있음
            if h1_text and len(h1_text) < len(title):
                title = h1_text

        # 설명 — 사이트 공통 마케팅 필러는 제외(정직, v16 P0)
        desc = ""
        meta_desc = soup.find("meta", attrs={"name": "description"})
        if meta_desc:
            _d = meta_desc.get("content", "")
            if not is_filler_description(_d):
                desc = _d

        # 이미지 — og:image 없으면 페이지의 상품 이미지를 최대한 수집
        # (src + lazy-load 속성 + srcset 최대해상도, 로고/배너/아이콘 제외)
        images = _collect_dom_images(soup, url)[:40]

        # 가격 휴리스틱
        price_val: Optional[Decimal] = None
        currency = "USD"
        _price_pattern = re.compile(
            r"([\$\$€£¥₩￦])\s*([\d,]+(?:\.\d{1,2})?)"
            r"|(\d[\d,]*(?:\.\d{1,2})?)\s*(USD|EUR|GBP|JPY|KRW|CNY)",
            re.IGNORECASE,
        )
        # v39-E2 #1: PDP 컨테이너 스코프 현재가(판매가) 우선 — 추천/리뷰·취소선(할인전) 제외.
        if scoped[0] is not None:
            price_val = scoped[0]
            currency = scoped[1] or currency
        else:
            page_text = soup.get_text(" ", strip=True)[:5000]
            for m in _price_pattern.finditer(page_text):
                sym = m.group(1) or ""
                num = m.group(2) or m.group(3) or ""
                cur_code = m.group(4) or ""
                if not num:
                    continue
                val = _parse_price(num)
                if val:
                    price_val = val
                    if cur_code:
                        currency = cur_code.upper()
                    elif sym:
                        currency = _CURRENCY_SYMBOLS.get(sym, "USD")
                    break

        confidence = 0.1
        if title:
            confidence += 0.1
        if images:
            confidence += 0.1
        if price_val:
            confidence += 0.1
        if desc:
            confidence += 0.05

        return ScrapedProduct(
            source_url=url,
            domain=domain,
            title=title,
            description=desc,
            images=images,
            price=price_val,
            currency=currency,
            extraction_method="heuristic",
            confidence=min(confidence, 1.0),
        )
