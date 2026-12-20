"""src/market_relay.py — 마켓 API 호출을 고정 IP 릴레이로 경유 (v8 P0, Phase 265).

쿠팡·네이버 OpenAPI는 호출 IP를 화이트리스트에 등록해야 한다. Render는 아웃바운드 IP가
고정이 아니라서 화이트리스트가 안 맞는다. → 서명까지 끝난 요청을 Bluehost 고정 IP 릴레이로
전달해 거기서 실제 호출(고정 IP)하고 결과만 돌려받는다.

- `MARKET_RELAY_URL` + `MARKET_RELAY_TOKEN` 둘 다 설정 + market이 릴레이 대상일 때만 경유.
  미설정이면 기존처럼 직접 호출(폴백 — 회귀 없음).
- Bearer 토큰 + HMAC(timestamp+body) 서명으로 인증/재전송 차단.
- 무상태: 릴레이는 자격증명/페이로드를 저장하지 않고 키도 로깅하지 않는다(릴레이 서버 책임).

서명은 호출 앱(여기)에서 이미 끝났고, 릴레이는 단순 포워딩만 한다(마켓별 로직 없음).
"""
from __future__ import annotations

import hashlib
import hmac
import json as _json
import logging
import os
import time

import base64
from urllib.parse import urlencode, urlparse

import requests

logger = logging.getLogger(__name__)

# ── v87-S6-2: mkt.php 릴레이(오너가 Bluehost에 설치) ────────────────────────────
#   ※ 고정 IP는 여기 적지 않는다 — `relay_outbound_ip()`가 설정에서 파생한다(볼트 지뢰
#     「Render 공유 대역 IP 안내 금지」). 주석에 박아둔 값이 실제와 어긋난 전례가 있다.
#   프로토콜(오너 확정): POST {url, method, headers, body_b64} + 헤더 X-KGP-Relay-Key
#                        → {status, content_type, body_b64}
#   서명은 **호출부에서 원 URL 기준으로 이미 끝난다**(쿠팡 CEA는 path+query로 서명). 릴레이는
#   헤더·바디를 무가공 전달하므로 서명이 유효하다 — 여기서 URL을 바꾸거나 헤더를 만지면 안 된다.
# Z3(2026-10-04): h5api.m.taobao.com — 타오바오 모바일 상세 API(조회만, 서울 IP 실측·서버측 수집). mkt.php와 같은 집합.
_API_RELAY_ALLOWED_HOSTS = {"api-gateway.coupang.com", "api.commerce.naver.com", "h5api.m.taobao.com"}

# IP 화이트리스트가 걸린 마켓 — 이 마켓의 요청은 **토큰 발급까지 포함해** 반드시 릴레이를 타야 한다.
#   v87-S7 실측: 쿠팡은 릴레이로 그린이었는데 스마트스토어만 GW.IP_NOT_ALLOWED였다. 원인은 상품 API가
#   아니라 **OAuth 토큰 발급이 직결로 나가서** — 토큰을 못 받으니 그 뒤가 전부 막힌 것.
_IP_GATED_MARKETS = {"coupang", "smartstore", "naver", "naver_commerce"}

# v87-S8: 릴레이 호출용 UA. 기본값 `python-requests/…`는 Bluehost mod_security가 406으로 끊는다.
#   봇 UA로 위장하지 않고 우리 서비스를 밝히는 문자열을 쓴다(차단 규칙 회피가 아니라 정상 식별).
_RELAY_USER_AGENT = "gogabridj-relay/1.0 (+https://kohganepercentiii.com)"


def relay_wait_plan() -> dict:
    """릴레이가 **몇 번, 얼마나** 기다리는가 — `{attempts, timeout_sec, backoff_sec, total_sec, sentence}`.

    ## F35 실측 (2026-09-19 06:3x UTC — 오너/채팅이 직접 curl)

    | 대상 | 결과 |
    |---|---|
    | relay 정적 파일 | 0.4s 즉답 |
    | `mkt.php` | **45s · 0바이트** |
    | `kohganemultishop.org` | **45s · 0바이트** |

    정적은 살아 있고 PHP만 죽었다 — **코드 결함이 아니라 호스팅 장애**다.

    ## 왜 계획을 숫자로 만들어 두나

    릴레이 호출은 `throttled_request`가 감싸고, 그건 **예외도 재시도한다**(기본 3회 재시도 =
    총 4회 시도, 백오프 1→2→4s). 릴레이 타임아웃이 35s면 최악 **4×35 + 7 = 147초**다.

    그런데 gunicorn은 `--timeout 120`이다. **147초짜리 요청은 문장을 내기 전에 워커가 죽는다** —
    셀러는 사유는커녕 응답 자체를 못 받는다. 기다린 시간을 적어 주려면 **먼저 그 시간이
    응답으로 돌아올 수 있어야 한다.**

    > ★ **기다리는 시간은 워커가 살아 있는 시간 안에 들어와야 한다.**
    > 안 그러면 재시도는 사용자에게 「느림」이 아니라 **「아무 말 없음」**이다.

    그래서 시도 횟수를 상수로 박지 않고 **워커 타임아웃에서 역산한다**(여유분을 뺀 예산).
    """
    timeout = _as_int_env("MARKET_RELAY_TIMEOUT_SEC", 35)
    # Z8(오너 2026-10-08 워커 교착): 외부 호출 read 상한(기본 15s, `src/utils/http_timeouts`)보다 길게 기다린다고
    #   적지 않는다 — 실제로는 상한에서 끊기므로 계획·문장도 상한 기준(그래야 「몇 초씩 몇 번」이 사실).
    try:
        from src.utils.http_timeouts import caps as _http_caps
        timeout = max(1, min(timeout, int(_http_caps()[1])))
    except Exception:
        pass
    worker = _as_int_env("GUNICORN_TIMEOUT", 120)
    margin = _as_int_env("MARKET_RELAY_BUDGET_MARGIN_SEC", 20)
    budget = max(timeout, worker - margin)          # 최소 1회는 시도한다
    attempts, total, backoff = 1, timeout, 0
    while attempts < _RELAY_MAX_ATTEMPTS:
        wait = int(_RELAY_BASE_DELAY * (2 ** (attempts - 1)))
        if total + wait + timeout > budget:
            break
        total += wait + timeout
        backoff += wait
        attempts += 1
    return {
        "attempts": attempts, "timeout_sec": timeout, "backoff_sec": backoff,
        "total_sec": total,
        "sentence": (f"{timeout}초씩 {attempts}번, 총 {total}초 기다렸습니다"
                     if attempts > 1 else f"1회, {timeout}초 기다렸습니다"),
    }


def _as_int_env(name: str, default: int) -> int:
    try:
        v = int(str(os.getenv(name) or "").strip())
        return v if v > 0 else default
    except (TypeError, ValueError):
        return default


_RELAY_MAX_ATTEMPTS = 4          # throttled_request 기본(재시도 3 = 총 4회)과 같은 상한
_RELAY_BASE_DELAY = 1.0          # throttled_request의 백오프 기준(1→2→4s)과 같아야 한다


class RelayError(requests.exceptions.RequestException):
    """릴레이 경유 자체의 실패 — 마켓 직결 오류와 **구분해** 표기한다.

    requests 예외를 상속해 기존 호출부의 예외 처리 흐름을 타되, 메시지에 '릴레이 오류'를 달아
    마켓 카드에서 '쿠팡이 거부함'과 '우리 릴레이가 죽음'을 혼동하지 않게 한다.
    """


class RelayHostDenied(RelayError):
    """릴레이에 보내기 전 로컬 허용 목록 검사에서 차단된 요청."""


class RelayTooLarge(RelayError):
    """Y13-F F2 — 릴레이(nginx `client_max_body_size`)가 413으로 끊었다. 같은 몸통은 몇 번을 보내도 같은 답 → 재시도 금지."""

    no_retry = True


def api_relay_url() -> str:
    return (os.getenv("MARKET_API_RELAY_URL") or "").strip().rstrip("/")


def api_relay_enabled() -> bool:
    """MARKET_API_RELAY_URL이 있으면 전 마켓 요청을 릴레이 경유(없으면 현행 직결)."""
    return bool(api_relay_url())


def _api_relay_key() -> str:
    return (os.getenv("MARKET_API_RELAY_KEY") or os.getenv("MARKET_RELAY_TOKEN") or "").strip()


_NAVER_HOST = "api.commerce.naver.com"


def _naver_endpoint():
    """공통 릴레이가 없는 서비스 전용. 공통 키와 전용 주소를 섞지 않는다."""
    if api_relay_enabled():
        return None
    url = (os.getenv("NAVER_API_RELAY_URL") or "").strip()
    key = (os.getenv("NAVER_API_RELAY_KEY") or "").strip()
    if not url and not key:
        return None
    try:
        parts = urlparse(url)
        if (key and parts.scheme == "https" and parts.hostname and not parts.username
                and not parts.password and not parts.fragment and parts.port in (None, 443)):
            return url, key
    except ValueError:
        pass
    raise RelayRequired("네이버 전용 릴레이의 HTTPS 주소와 인증 키를 확인해 주세요.")


def ip_gated(market: str) -> bool:
    """이 마켓이 **IP 화이트리스트 게이트**라 릴레이를 타야 하는가.

    화면(마켓 연동)이 "허용 목록에 등록할 IP"를 안내할 때 이 판정으로 갈린다. 게이트 마켓이면
    릴레이 고정 IP, 아니면 우리 서버 아웃바운드 IP다 — **판정을 화면에서 다시 쓰면 갈라진다.**
    """
    return (market or "").strip().lower() in _IP_GATED_MARKETS


_RELAY_IP_CACHE = {"ip": None}


def relay_outbound_ip(market: str = "") -> str:
    """릴레이가 마켓에 대고 나가는 **고정 IP**. 하드코딩하지 않고 릴레이 설정에서 파생한다.

    ★ 지뢰(오너 2026-09-02): 게이트 마켓 안내에 **Render 아웃바운드 IP를 적으면 안 된다.**
      Render는 공유 대역이고 값이 바뀐다 — 오너가 그 IP를 마켓 허용 목록에 등록하고 며칠 뒤
      다시 막히는 재발 경로다. 게이트 마켓의 실제 발신자는 릴레이 서버 하나뿐이다.

    네이버 전용 경로는 전용 주소에서만 IP를 구한다. 공통 경로의 파생 순서: `MARKET_RELAY_IP`(명시) → 릴레이 URL 호스트가 IP 리터럴이면 그 값 → DNS 해석.
    셋 다 안 되면 **빈 문자열**을 돌려주고 화면이 "릴레이 IP 미확인"이라고 말한다(추측 금지).
    """
    endpoint = _naver_endpoint() if market in _NAVER_MARKETS else None
    explicit = (os.getenv("MARKET_RELAY_IP") or "").strip()
    if explicit and not endpoint:
        return explicit
    cache_key = urlparse(endpoint[0]).hostname if endpoint else "ip"
    if _RELAY_IP_CACHE.get(cache_key) is not None:
        return _RELAY_IP_CACHE[cache_key]
    host = ""
    for u in (endpoint[0] if endpoint else api_relay_url(), (os.getenv("MARKET_RELAY_URL") or "").strip()):
        if u:
            host = (urlparse(u).hostname or "").strip()
            if host:
                break
    ip = ""
    if host:
        try:
            import ipaddress
            ipaddress.ip_address(host)
            ip = host                                  # 이미 IP 리터럴
        except ValueError:
            try:
                import socket
                ip = socket.gethostbyname(host)
            except Exception:
                ip = ""
    if ip:
        _RELAY_IP_CACHE[cache_key] = ip
    return ip


def assert_host_allowed(url: str) -> str:
    """허용 외 호스트는 **클라이언트 단에서도** 거부(릴레이 검증에만 기대지 않는다)."""
    host = (urlparse(url).hostname or "").lower()
    if host not in _API_RELAY_ALLOWED_HOSTS:
        raise RelayHostDenied(f"릴레이 오류: 허용되지 않은 호스트({host or 'unknown'})")
    return host


def _body_bytes(json_body, data) -> bytes:
    """요청 바디를 바이트로. **requests와 같은 규칙으로 인코딩해야 한다.**

    v87-S7 함정: 네이버 OAuth 토큰 발급은 `data={...}` 폼 전송이다. requests는 dict data를
    x-www-form-urlencoded로 보내는데, 여기서 JSON으로 바꿔 보내면 릴레이 너머에서 네이버가
    폼을 못 읽어 토큰 발급이 조용히 실패한다(직결일 땐 되던 게 릴레이만 켜면 깨짐).
    """
    if json_body is not None:
        return _json.dumps(json_body, ensure_ascii=False).encode("utf-8")
    if data is None:
        return b""
    if isinstance(data, (bytes, bytearray)):
        return bytes(data)
    if isinstance(data, str):
        return data.encode("utf-8")
    return urlencode(data, doseq=True).encode("utf-8")      # dict → 폼 인코딩(requests 동일)


def _content_type_for(json_body, data, headers) -> str:
    """requests가 자동으로 붙여주던 Content-Type을 명시한다(릴레이는 헤더를 그대로 넘기므로)."""
    for k in (headers or {}):
        if k.lower() == "content-type":
            return ""                                        # 호출부가 이미 지정했으면 존중
    if json_body is not None:
        return "application/json"
    if isinstance(data, dict):
        return "application/x-www-form-urlencoded"
    return ""


def _product_create(method, url):
    return str(method).upper() == "POST" and urlparse(url).path.rstrip("/").endswith(("/seller-products", "/v2/products"))


def _api_relay_send(method, url, headers, json_body, data, timeout):
    """mkt.php 경유 1회 전송. 릴레이 계층 실패는 RelayError로 올린다."""
    hdrs = dict(headers or {})
    ct = _content_type_for(json_body, data, hdrs)
    if ct:
        hdrs["Content-Type"] = ct
    payload = {
        "url": url,                                   # 원 URL 그대로(서명 대상과 동일해야 한다)
        "method": str(method).upper(),
        "headers": hdrs,
        "body_b64": base64.b64encode(_body_bytes(json_body, data)).decode("ascii"),
    }
    endpoint = _naver_endpoint() if urlparse(url).hostname == _NAVER_HOST else None
    relay_url, relay_key = endpoint or (api_relay_url(), _api_relay_key())
    try:
        r = requests.post(
            relay_url,
            **({"allow_redirects": False} if endpoint or _product_create(method, url) else {}),
            json=payload,
            # v87-S8: **릴레이 봉투 헤더에만** UA·Accept를 명시한다(마켓 원 요청 헤더는 payload 안에
            #   무가공 유지 — 서명 불변). requests 기본 UA(`python-requests/x.y.z`)는 Bluehost의
            #   Apache mod_security가 406 'Not Acceptable'로 끊는다(실측: 같은 요청에 UA만 브라우저로
            #   바꾸면 406이 사라지고 스크립트까지 도달). 이 프로젝트엔 같은 선례가 있다 —
            #   WooCommerce 406도 원인이 UA/Accept 누락이었다.
            headers={
                "X-KGP-Relay-Key": relay_key,
                "Content-Type": "application/json",
                "User-Agent": _RELAY_USER_AGENT,
                "Accept": "application/json",
            },
            timeout=timeout,
        )
    except requests.exceptions.RequestException as exc:
        if endpoint:
            raise RelayError("네이버 전용 릴레이 연결 실패") from None
        raise RelayError(f"릴레이 오류: 릴레이에 닿지 못했습니다 ({exc})") from exc
    if r.status_code == 413:
        raise RelayTooLarge(f"릴레이 오류: 릴레이가 HTTP 413(몸통 너무 큼 · 봉투 {len(payload['body_b64']):,}B)")
    if r.status_code != 200:
        raise RelayError(f"릴레이 오류: 릴레이가 HTTP {r.status_code}")
    try:
        out = r.json()
    except ValueError as exc:
        raise RelayError("릴레이 오류: 릴레이 응답이 JSON이 아닙니다") from exc
    if out.get("error"):
        if endpoint:
            raise RelayError("네이버 전용 릴레이가 요청을 거절했습니다.")
        raise RelayError(f"릴레이 오류: {out.get('error')}")
    if "status" not in out:
        raise RelayError("릴레이 오류: 응답에 status가 없습니다")
    try:
        body = base64.b64decode(out.get("body_b64") or "").decode("utf-8", "replace")
    except Exception as exc:                                   # noqa: BLE001 — 형식 위반은 릴레이 문제
        raise RelayError("릴레이 오류: body_b64를 해석하지 못했습니다") from exc
    hdrs = {"Content-Type": out.get("content_type") or ""}
    # Z3: 새 mkt.php는 Set-Cookie·Location을 돌려준다(옛 릴레이면 키가 없다 — 그대로 빈 값)
    if out.get("set_cookie"):
        hdrs["Set-Cookie"] = list(out.get("set_cookie") or [])
    if out.get("location"):
        hdrs["Location"] = str(out.get("location"))
    return RelayResponse(int(out["status"]), body, headers=hdrs)


def _relay_markets() -> set:
    raw = os.getenv("MARKET_RELAY_MARKETS") or "coupang,smartstore,naver"
    return {m.strip().lower() for m in raw.split(",") if m.strip()}


def relay_enabled(market: str = "") -> bool:
    """릴레이 경유 조건: URL+TOKEN 설정 + market이 대상."""
    if not (os.getenv("MARKET_RELAY_URL") and os.getenv("MARKET_RELAY_TOKEN")):
        return False
    m = (market or "").strip().lower()
    return (not m) or (m in _relay_markets())


class RelayResponse:
    """requests.Response 호환 최소 shim (status_code/json()/text/raise_for_status)."""

    def __init__(self, status_code: int, text: str = "", headers=None):
        self.status_code = int(status_code)
        self.text = text or ""
        self.headers = headers or {}

    @property
    def content(self) -> bytes:
        """requests.Response.content 호환 — 10-03 운영 실측: 이게 없어서 릴레이 경유 네이버 2xx가 전부
        `AttributeError`로 끝났다(`naver_uploader._api_request`가 `if resp.content:`로 본문 유무를 본다)."""
        return self.text.encode("utf-8")

    def json(self):
        return _json.loads(self.text) if self.text else {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(f"{self.status_code} via relay", response=self)


# V1'(오너 2026-10-03): 네이버 커머스는 **릴레이 경유 고정**. Render 아웃바운드 IP는 유동이라 허용 IP에 못 넣는다 —
#   배포 컨테이너에서 릴레이 설정이 없으면 직결로 보내 IP 벽에 부딪히느니 **보내지 않고** 그렇게 말한다.
_NAVER_MARKETS = {"smartstore", "naver", "naver_commerce"}


class RelayRequired(RuntimeError):
    """릴레이 고정 마켓인데 배포 환경에 릴레이 설정이 없다."""


def route_for(market: str, url: str = "") -> dict:
    """이 호출이 **실제로** 어디로 나가는가 — `{via, host, ip}`. relay_request와 같은 판정(단일 소스).

    via: `relay`(MARKET_API_RELAY_URL) · `legacy_relay`(MARKET_RELAY_URL+TOKEN) · `direct`(직결).
    """
    m = (market or "").strip().lower()
    via = "direct"
    target = urlparse(url)
    host_name = target.hostname
    naver = m in _NAVER_MARKETS or host_name == _NAVER_HOST
    endpoint = _naver_endpoint() if naver else None
    if endpoint:
        if url and (target.scheme != "https" or target.netloc.lower() != _NAVER_HOST):
            raise RelayRequired("네이버 커머스 API 주소를 확인해 주세요.")
        via = "relay"
    elif api_relay_enabled() and (m in _IP_GATED_MARKETS
                                or host_name in _API_RELAY_ALLOWED_HOSTS):
        via = "relay"
    elif relay_enabled(m):
        via = "legacy_relay"                  # _send의 구 경로와 같은 판정
    host = ""
    if via == "relay":
        host = urlparse(endpoint[0] if endpoint else api_relay_url()).hostname or ""
    elif via == "legacy_relay":
        host = urlparse(os.getenv("MARKET_RELAY_URL", "")).hostname or ""
    ip = ""
    if via != "direct":
        try:
            ip = relay_outbound_ip("smartstore" if endpoint else m)
        except Exception:
            ip = ""
    return {"via": via, "host": host, "ip": ip}


def route_text(market: str, url: str = "") -> str:
    try:
        r = route_for(market, url)
    except RelayRequired as exc:
        return str(exc)
    if r["via"] == "direct":
        return "직결(릴레이 미설정 — MARKET_API_RELAY_URL 없음)"
    name = "MARKET_API_RELAY_URL" if r["via"] == "relay" else "MARKET_RELAY_URL"
    if r["via"] == "relay" and not api_relay_enabled():
        name = "NAVER_API_RELAY_URL"
    return f"릴레이 경유({name} · {r['host'] or '호스트 미상'} → 나가는 IP {r['ip'] or '미확인'})"


def relay_request(method, url, *, headers=None, json=None, data=None, params=None, timeout=30, market="", key="", retries=None):
    """릴레이 설정 시 고정 IP 경유, 아니면 직접 requests 호출(폴백).

    v45: 모든 마켓 호출은 market_throttle을 타 페이싱(마켓별 초당 한도) + 429/5xx 지수
    백오프 재시도(최대 3회)한다. key=자격 단위(vendorId/앱ID; 없으면 마켓 전역).

    Returns: requests.Response 또는 RelayResponse(호환).
    """
    from src.market_throttle import throttled_request
    if retries is not None and (type(retries) is not int or not 0 <= retries <= 3):
        raise ValueError("retries must be between 0 and 3")

    # v87-S7: 릴레이는 URL 하나만 받으므로 params를 URL에 합쳐 보낸다(직결은 requests에 그대로 넘긴다).
    #   ※ 쿠팡 CEA 서명은 path+query 기준이므로, 서명한 쪽과 실제 URL이 어긋나지 않게 호출부가
    #     서명 대상에 쿼리를 포함했는지 확인해야 한다(이 함수는 URL을 바꾸지 않고 합치기만 한다).
    if params:
        _q = urlencode(params, doseq=True)
        url = url + ("&" if "?" in url else "?") + _q
        params = None

    # v87-S6-2: 허용 호스트 검증은 **스로틀/재시도 바깥**에서 — 설정 오류를 3회 재시도해봐야 소용없다.
    # v87-S7: 이 함수가 **모든 마켓 아웃바운드의 단일 관문**이다. IP 화이트리스트가 걸린 마켓
    #   (쿠팡·스마트스토어/네이버)은 반드시 릴레이를 타야 하고, 그 외 마켓(쇼피파이·우커머스·11번가)은
    #   같은 관문을 지나되 직결로 나간다 — 릴레이 허용 호스트가 아니기 때문이다.
    _route = route_for(market, url)
    _via_relay = _route["via"] == "relay"
    if _via_relay and (market or "").strip().lower() in _IP_GATED_MARKETS:
        assert_host_allowed(url)              # IP 게이트 마켓이 엉뚱한 호스트로 나가면 즉시 거부
    if _route["via"] == "direct" and (market or "").strip().lower() in _NAVER_MARKETS:
        try:
            from src.db.pg import is_deployed as _deployed
            _dep = _deployed()
        except Exception:
            _dep = False
        if _dep:
            raise RelayRequired("네이버 호출은 릴레이 경유로 고정 — MARKET_API_RELAY_URL 또는 NAVER_API_RELAY_URL 설정이 없어 보내지 않았습니다"
                                "(서버 직결 IP는 유동이라 커머스API 허용 IP에 넣을 수 없음)")

    _plan = relay_wait_plan()
    if retries == 0:
        _plan = {**_plan, "attempts": 1, "sentence": f"1회, {_plan['timeout_sec']}초 기다렸습니다"}

    def _send():
        # mkt.php 릴레이가 설정돼 있으면 경유(구 MARKET_RELAY_URL 경로보다 우선).
        if _via_relay:
            return _api_relay_send(method, url, headers, json, data, _plan["timeout_sec"])
        if not relay_enabled(market):
            # 직결도 관문을 지난 뒤 **한 가지 방식**(requests.request)으로 나간다.
            #   v87-S7: 호출부를 이 관문으로 옮기면 그 모듈의 테스트도 requests.request를 목해야 한다
            #   (동사별 함수로 분기하면 반대로 쿠팡 쪽 기존 목이 빗나간다 — 실측으로 확인).
            _kw = {"headers": headers, "timeout": timeout}
            if json is not None:
                _kw["json"] = json
            if data is not None:
                _kw["data"] = data
            if params is not None:
                _kw["params"] = params
            if _product_create(method, url):
                _kw["allow_redirects"] = False
            return requests.request(method, url, **_kw)
        relay_url = os.getenv("MARKET_RELAY_URL", "").rstrip("/")
        token = os.getenv("MARKET_RELAY_TOKEN", "")
        body = None
        if json is not None:
            body = _json.dumps(json, ensure_ascii=False)
        elif data is not None:
            body = data if isinstance(data, str) else _json.dumps(data, ensure_ascii=False)
        spec = {"method": str(method).upper(), "url": url, "headers": dict(headers or {}), "body": body}
        payload = _json.dumps(spec, ensure_ascii=False)
        ts = str(int(time.time()))
        sig = hmac.new(token.encode(), (ts + payload).encode(), hashlib.sha256).hexdigest()
        r = requests.post(
            relay_url + "/relay",
            **({"allow_redirects": False} if _product_create(method, url) else {}),
            data=payload.encode("utf-8"),
            headers={
                "Authorization": f"Bearer {token}",
                "X-Relay-Timestamp": ts,
                "X-Relay-Signature": sig,
                "Content-Type": "application/json",
            },
            timeout=timeout + 10,
        )
        r.raise_for_status()
        out = r.json()
        return RelayResponse(int(out.get("status", 502)), out.get("body", ""), headers=out.get("headers"))

    _m = (market or "").strip().lower() or "generic"
    if not _via_relay:
        return throttled_request(_send, market=_m, key=key or "", **({"retries": retries} if retries is not None else {}))
    # F35: 릴레이가 무응답이면 **몇 번 얼마나 기다렸는지**를 문장에 적는다. 예전엔
    #   「릴레이에 닿지 못했습니다」 한 줄이라, 셀러는 1초 만에 포기한 건지 2분을 기다린 건지
    #   알 수 없었다(오너 실측: 45초 0바이트가 조용히 반복됐다).
    try:
        return throttled_request(_send, market=_m, key=key or "",
                                 retries=min(retries, max(0, int(_plan["attempts"]) - 1)) if retries is not None else max(0, int(_plan["attempts"]) - 1))
    except RelayTooLarge:
        raise                                 # Y13-F F2: 413은 기다린 횟수 문장이 아니라 그 자체가 사유(1회 · 대기 0)
    except RelayError as exc:
        raise RelayError(f"{exc} — {_plan['sentence']}") from exc
