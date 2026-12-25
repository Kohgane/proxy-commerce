"""src/utils/safe_fetch.py — 사용자가 준 주소를 서버가 읽을 때 쓰는 한 입구.

    resp = guarded(requests.get, url, timeout=10)

부르는 함수는 그대로 두고, 그 안에서 새로 여는 연결만 검사한다. 이름이 아니라 **실제로 붙을 번호**를
보므로 주소 이동(리다이렉트)·이름 풀이 결과까지 같은 검사를 지난다. 공개 인터넷 주소가 아니면 연결하지 않는다.

셀러 격리 안(`market_credentials`의 겹이 켜진 요청·작업)에서는 `guarded`를 부르지 않아도 같은 검사가 켜져 있다 —
마켓 연결에 셀러가 적은 사이트 주소처럼, 그 요청이 여는 모든 연결이 대상이다.
"""
from __future__ import annotations

import contextvars
import ipaddress
import socket
from contextlib import contextmanager
from urllib.parse import urlparse
from urllib.request import getproxies

import requests

_ON: contextvars.ContextVar = contextvars.ContextVar("kgp_public_only", default=False)
_ALSO: list = []                                               # 이 중 하나라도 참이면 검사를 켠다
_SCHEMES = ("http", "https")
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


class BlockedAddress(requests.exceptions.ConnectionError):
    """공개 인터넷 주소가 아니라 읽지 않았다(호출부는 다른 연결 실패와 똑같이 다룬다)."""


def _is_public_ip(raw: str) -> bool:
    try:
        ip = ipaddress.ip_address(str(raw).split("%", 1)[0])
    except ValueError:
        return False
    if ip.version == 6:
        if ip.is_site_local or int(ip) >> 32 == 0:               # 옛 사설 대역 · 옛 v4 겸용 표기
            return False
        inner = ip.ipv4_mapped or ip.sixtofour or (ip.teredo[1] if ip.teredo else None)
        if inner is None and ip in _NAT64:
            inner = ipaddress.ip_address(int(ip) & 0xFFFFFFFF)
        if inner is not None:
            return _is_public_ip(str(inner))
    return bool(ip.is_global) and not ip.is_multicast


def looks_public(url) -> bool:
    """이름 풀이 없이 보는 첫 검사 — http(s)이고, 호스트가 있고, 번호로 적었다면 공개 번호인가."""
    try:
        p = urlparse(str(url or "").strip())
        host = (p.hostname or "").rstrip(".").lower()
        if p.scheme.lower() not in _SCHEMES or not host:
            return False
        if host == "localhost" or host.endswith((".localhost", ".internal", ".local")):
            return False
        try:
            # 127.1 · 0x7f000001 · 2130706433 처럼 줄여 쓴 번호도 같은 번호로 읽는다
            host = socket.inet_ntoa(socket.inet_aton(host))
        except (OSError, UnicodeError):
            if ":" not in host:
                return True                                      # 이름이다 — 붙을 때 번호를 본다
        return _is_public_ip(host)
    except ValueError:
        return False


def _addresses(host: str, port) -> list:
    host = str(host or "").strip("[]")
    try:
        found = [a[4][0] for a in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]
    except UnicodeError as exc:
        raise BlockedAddress("주소 이름이 올바르지 않아요") from exc
    if not found or not all(_is_public_ip(a) for a in found):
        raise BlockedAddress("공개 인터넷 주소가 아니에요")
    return list(dict.fromkeys(found))


def _our_proxy(host, port) -> bool:
    """서버 환경에 적힌 프록시인가 — 우리가 정한 곳이라 사설 번호여도 붙는다."""
    for v in getproxies().values():
        p = urlparse(v if "://" in v else "http://" + v)
        try:
            if (p.hostname or "").lower() == str(host).lower() and (p.port or 80) == int(port):
                return True
        except ValueError:
            continue
    return False


def also_when(check) -> None:
    """검사를 켜는 조건을 더한다(인자 없는 함수 · 참이면 켠다)."""
    if check not in _ALSO:
        _ALSO.append(check)


def active() -> bool:
    return _ON.get() or any(check() for check in _ALSO)


def _wrap(orig):
    def create_connection(address, *args, **kwargs):
        host, port = address[0], address[1]
        if not active() or _our_proxy(host, port):
            return orig(address, *args, **kwargs)
        last = None
        for ip in _addresses(host, port):                        # 검사한 그 번호로 붙는다 — 다시 풀지 않는다
            try:
                return orig((ip, port), *args, **kwargs)
            except OSError as exc:
                last = exc
        raise last
    create_connection._kgp_public_only = True
    return create_connection


def _install() -> None:
    """연결을 여는 두 자리(urllib3 · 표준 http.client)에 한 번만 얹는다. 표시가 꺼져 있으면 원래 그대로다."""
    from urllib3.util import connection
    for mod in (connection, socket):
        if not getattr(mod.create_connection, "_kgp_public_only", False):
            mod.create_connection = _wrap(mod.create_connection)


@contextmanager
def public_only():
    token = _ON.set(True)
    try:
        yield
    finally:
        _ON.reset(token)


def guarded(fn, target, *args, **kwargs):
    """`fn(target, …)`을 공개 주소만 열리는 상태로 부른다. `target`은 주소 글자 또는 urllib Request.

    `proxies`를 준 호출(세션에 적힌 프록시 포함)은 붙는 곳이 우리가 정한 프록시라 주소 글자만 본다.
    """
    url = getattr(target, "full_url", target)
    if not looks_public(url):
        raise BlockedAddress("공개 인터넷 주소가 아니에요")
    if kwargs.get("proxies") or getattr(getattr(fn, "__self__", None), "proxies", None):
        return fn(target, *args, **kwargs)
    with public_only():
        return fn(target, *args, **kwargs)


_install()
