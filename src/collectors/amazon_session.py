"""오너 11-29 감독 4 — 아마존 화면을 「손님 한 명」처럼 읽는다(볼트 `scripts/amz_http.py`의 앱 판).

운영 원문(11-28 02:40 · OKNIFE b22f4104): 서버 「다시 가져오기」 4/4 실패 — 「아마존 화면을 읽지 못했어요(막힘·빈 화면)」.
같은 오라클 IP에서 볼트 `amz_http`(쿠키 통 하나로 이어 읽기 · 확인 화면이면 「계속 쇼핑」 단추 주소를 한 번 따라감)는
11-29 셰고가 아마존 129줄 중 122줄을 읽었다. 앱의 `_fetch_html`은 요청마다 쿠키 없는 새 손님이었다 — 약한 고리.

`fetch(url)` → 화면 글자(열렸으면) 또는 None. 그림 문자를 풀어야 하는 화면은 건드리지 않는다(단추만 있는 확인 화면만).
"""
from __future__ import annotations

import html as _html
import logging
import os
import random
import re
import threading
import time
from typing import Dict, Optional
from urllib.parse import urlencode, urlparse

from src.utils.safe_fetch import guarded

logger = logging.getLogger(__name__)

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
HD = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9",
      "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
      "Accept-Encoding": "gzip, deflate", "Upgrade-Insecure-Requests": "1", "Sec-Fetch-Dest": "document",
      "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "none", "Sec-Fetch-User": "?1"}
GAP = (1.2, 2.6)
_LOCK = threading.Lock()
_SESS: Dict[str, object] = {}
_LAST = {"t": 0.0}
STATS = {"open": 0, "btn": 0, "block": 0, "err": 0}


def blocked(h: str) -> bool:
    """확인 화면 · 로봇 안내 화면인가(amz_http.blocked와 같은 규칙)."""
    h = h or ""
    return len(h) < 50000 and ("validateCaptcha" in h or "api-services-support" in h or "continue shopping" in h.lower())


def enabled() -> bool:
    if os.getenv("ADAPTER_DRY_RUN", "0") == "1" or os.getenv("AMAZON_SESSION_FETCH", "1") == "0":
        return False
    return "PYTEST_CURRENT_TEST" not in os.environ or os.getenv("AMAZON_SESSION_FETCH") == "1"


def _session(dom: str):
    import requests
    s = _SESS.get(dom)
    if s is None:
        s = requests.Session()
        s.headers.update(HD)
        _SESS[dom] = s
    return s


def _raw(s, url: str, extra: Optional[dict] = None, timeout: int = 30):
    w = _LAST["t"] + random.uniform(*GAP) - time.time()
    if w > 0:
        time.sleep(w)                                              # 손님 한 명이 화면을 넘기는 간격
    _LAST["t"] = time.time()
    r = guarded(s.get, url, headers=extra or None, timeout=timeout, allow_redirects=True)
    return r.status_code, r.text or ""


def _has_sid(s) -> bool:
    return any(c.name == "session-id" for c in s.cookies)


def _warm(s, dom: str) -> bool:
    for path in ("/gp/bestsellers/", "/gp/new-releases/kitchen"):
        try:
            _raw(s, f"https://{dom}{path}")
        except Exception:                                          # noqa: BLE001
            continue
        if _has_sid(s):
            return True
    return False


def fetch(url: str, tries: int = 3) -> Optional[str]:
    """열리면 화면 글자 · 404면 None(상품 없음) · 끝내 막히면 None. 이유는 `STATS`·로그에."""
    if not enabled():
        return None
    dom = (urlparse(url).hostname or "").lower()
    if "amazon." not in dom:
        return None
    with _LOCK:
        s = _session(dom)
        if not _has_sid(s):
            _warm(s, dom)
        for k in range(tries):
            try:
                code, h = _raw(s, url)
            except Exception as exc:                               # noqa: BLE001
                STATS["err"] += 1
                logger.warning("[아마존 세션] 열기 실패 %s: %s", url[:80], exc)
                time.sleep(2 + 2 * k)
                continue
            if code < 400 and not blocked(h):
                STATS["open"] += 1
                return h
            if code == 404:
                return None
            m = re.search(r'<form[^>]*action="([^"]*validateCaptcha[^"]*)"', h)
            if m and not re.search(r"<img[^>]+captcha", h, re.I):
                f = {a: _html.unescape(b) for a, b in re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', h)}
                try:
                    _raw(s, f"https://{dom}" + _html.unescape(m.group(1)) + "?" + urlencode(f),
                         {"Referer": url, "Sec-Fetch-Site": "same-origin"})
                    STATS["btn"] += 1
                except Exception:                                  # noqa: BLE001
                    pass
            else:
                time.sleep(2 + 2 * k)
            if not _has_sid(s):
                _warm(s, dom)
        STATS["block"] += 1
        logger.warning("[아마존 세션] 끝내 막힘 %s · %s", url[:80], STATS)
        return None
