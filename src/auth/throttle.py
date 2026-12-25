"""src/auth/throttle.py — 로그인 시도 · 가입 · 메일 요청이 너무 잦으면 잠시 쉬게 한다.

세 겹으로 센다(모두 `WINDOW_SEC` 안의 횟수 · 이 프로세스 메모리 — 운영은 워커 1개다).

- 같은 주소에서 같은 계정으로 틀린 로그인: 사람이 헷갈리는 만큼만 받는다.
- 같은 주소에서 틀린 로그인 전부: 통신사 · 사무실은 여럿이 한 주소를 쓰므로 넉넉하다.
- 한 계정으로 틀린 로그인 전부(주소를 바꿔 가며).

**그 계정으로 들어온 적 있는 주소**(로그인 성공 · 메일 링크로 새 비밀번호를 만든 곳)는 첫 줄만 적용한다 — 남이 일부러
틀리거나 메일을 불러 대서 주인을 막을 수 없게. 처음 쓰는 주소는 그동안 함께 쉴 수 있다. 소셜 로그인은 세지 않는다.
메일 요청도 같다: 한 주소에서 한 이메일로는 조금, 그 이메일 전체로는 넉넉히(아는 주소는 이 줄을 뺀다).

맞는 비밀번호는 세지 않는다. 있는 계정과 없는 계정을 똑같이 센다(막힌 응답으로 가입 여부를 알 수 없게).
`AUTH_THROTTLE_ENABLED=0` 이면 전부 꺼진다.
"""
from __future__ import annotations

import ipaddress
import os
import threading
import time
from collections import OrderedDict, deque

WINDOW_SEC = 600
PAIR_FAILS = 8            # 같은 주소 + 같은 계정
ADDRESS_FAILS = 100       # 같은 주소(계정 무관)
ACCOUNT_FAILS = 40        # 같은 계정(주소 무관 · 성공한 적 있는 주소는 뺌)
MAIL_PER_PAIR = 4         # 재설정 · 로그인 링크 · 인증 메일을 한 주소에서 한 이메일로
MAIL_PER_EMAIL = 12       # 한 이메일로 가는 메일 전부(아는 주소는 뺌)
MAIL_PER_ADDRESS = 60     # 한 주소에서 부르는 메일 전부
SIGNUP_PER_ADDRESS = 60   # 한 주소에서 보내는 가입 양식
MAX_KEYS = 20000          # 메모리 상한 — 넘으면 가장 오래 안 쓴 줄부터 버린다

_LOCK = threading.Lock()
_HITS: "OrderedDict[tuple, deque]" = OrderedDict()
_TRUSTED: "OrderedDict[tuple, bool]" = OrderedDict()
_clock = time.monotonic


def enabled() -> bool:
    return os.getenv("AUTH_THROTTLE_ENABLED", "1").strip().lower() not in ("0", "false", "off", "no")


def client_address(request) -> str:
    """요청을 보낸 주소. Render에서는 앞단이 새로 적어 주는 `CF-Connecting-IP`, 그 밖에서는 접속 주소만 믿는다.

    보내는 쪽이 적을 수 있는 `X-Forwarded-For` 첫 값은 쓰지 않는다. IPv6은 한 집이 /64를 통째로 쓰므로 /64로 묶는다."""
    raw = ""
    if os.getenv("RENDER"):
        raw = str(request.headers.get("CF-Connecting-IP") or "").strip()
    raw = raw or str(request.remote_addr or "").strip()
    try:
        ip = ipaddress.ip_address(raw)
    except ValueError:
        return "unknown"
    if ip.version == 6:
        if ip.ipv4_mapped:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network(f"{ip}/64", strict=False).network_address)
    return str(ip)


def _norm(email) -> str:
    return str(email or "").strip().lower()[:254]


def _live(key: tuple, now: float) -> deque:
    """창 안의 기록만 남긴 줄(잠근 채로 부른다)."""
    row = _HITS.get(key)
    if row is None:
        return deque()
    while row and row[0] <= now - WINDOW_SEC:
        row.popleft()
    if not row:
        _HITS.pop(key, None)
    return row


def _wait(key: tuple, cap: int, now: float) -> int:
    """0 = 해도 됨 · 그 밖은 기다릴 초."""
    row = _live(key, now)
    if len(row) < cap:
        return 0
    return max(1, int(row[len(row) - cap] + WINDOW_SEC - now) + 1)


def _add(key: tuple, now: float) -> None:
    _live(key, now)
    _HITS.setdefault(key, deque()).append(now)
    _HITS.move_to_end(key)
    while len(_HITS) > MAX_KEYS:
        _HITS.popitem(last=False)


def _login_keys(email: str, address: str) -> list:
    mail = _norm(email)
    keys = [(("pair", mail, address), PAIR_FAILS)]
    if (mail, address) not in _TRUSTED:
        keys += [(("address", address), ADDRESS_FAILS), (("account", mail), ACCOUNT_FAILS)]
    return keys


def login_wait(email: str, address: str) -> int:
    """비밀번호를 보기 **전에** 부른다. 0이 아니면 그만큼(초) 쉬어야 한다."""
    if not enabled():
        return 0
    with _LOCK:
        now = _clock()
        return max(_wait(key, cap, now) for key, cap in _login_keys(email, address))


def login_failed(email: str, address: str) -> None:
    if not enabled():
        return
    with _LOCK:
        now = _clock()
        for key, _cap in _login_keys(email, address):
            _add(key, now)


def login_ok(email: str, address: str) -> None:
    """맞게 들어왔다 — 이 주소·계정의 틀린 기록을 지우고, 이 주소를 그 계정의 아는 곳으로 적는다."""
    if not enabled():
        return
    with _LOCK:
        pair = (_norm(email), address)
        _HITS.pop(("pair",) + pair, None)
        _TRUSTED[pair] = True
        _TRUSTED.move_to_end(pair)
        while len(_TRUSTED) > MAX_KEYS:
            _TRUSTED.popitem(last=False)


def password_reset(email: str, address: str) -> None:
    """메일 링크로 새 비밀번호를 만들었다 = 메일함 주인 — 그 계정에 쌓인 틀린 기록을 지우고 이 주소를 아는 곳으로 적는다."""
    login_ok(email, address)
    with _LOCK:
        _HITS.pop(("account", _norm(email)), None)


def _take(rows: list) -> int:
    """전부 여유가 있을 때만 한 번에 센다. 막히면 기다릴 초(그때는 세지 않는다 — 계속 눌러도 더 늦어지지 않게)."""
    if not enabled():
        return 0
    with _LOCK:
        now = _clock()
        wait = max(_wait(key, cap, now) for key, cap in rows)
        if not wait:
            for key, _cap in rows:
                _add(key, now)
        return wait


def take_mail(email: str, address: str) -> int:
    mail = _norm(email)
    rows = [(("mail-pair", mail, address), MAIL_PER_PAIR)]
    if (mail, address) not in _TRUSTED:
        rows += [(("mail", mail), MAIL_PER_EMAIL), (("mail-address", address), MAIL_PER_ADDRESS)]
    return _take(rows)


def take_signup(address: str) -> int:
    return _take([(("signup", address), SIGNUP_PER_ADDRESS)])


def reset() -> None:
    with _LOCK:
        _HITS.clear()
        _TRUSTED.clear()
