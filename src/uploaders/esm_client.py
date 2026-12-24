"""ESM Trading API(지마켓 · 옥션) **읽기 전용** 클라이언트 — 기본 꺼짐.

지마켓 · 옥션은 아직 자동 등록이 안 된다(등록부 상태 `review` — `src/markets/registry.py`). 이 모듈은 이용 승인과 키가
온 날 바로 「연결 확인」을 돌릴 수 있게 미리 둔 것이고, 그 전에는 **어느 화면도 이 모듈을 부르지 않는다.**

- **꺼짐이 기본.** `ESM_API_ENABLED=1` 이고 `ESM_SECRET_KEY` 가 있어야만 움직인다. 하나라도 없으면 토큰을 만들지 않고,
  밖으로 아무것도 보내지 않는다. 두 이름 모두 등록부의 `ESM_` 접두라 격리 중인 셀러에게는 보이지 않는다
  (오너 서버 값으로 남의 셀러 요청이 나가지 않는다).
- **읽기만.** 밖으로 나가는 길은 `_get_json` 하나이고, 그 길은 GET만 보낸다. 부르는 쪽은 주소가 아니라
  `READ_PATHS` 의 **이름**만 넘긴다 — 방식 · 주소 · 본문을 고르는 인자가 없다. 등록 · 수정 · 삭제 주소는 이 모듈에 없다.
- **비밀은 환경변수에서만**, 서명하는 순간에만 읽는다. 어디에도 보관하지 않고, 로그 · 오류 문장 · 결과에 싣지 않는다.
  통신 오류는 종류 이름만 남긴다(원문에 요청 머리말이 섞여 올 수 있다).
- **릴레이를 아직 타지 않는다.** ESM은 호출 서버 IP를 등록해야 하는데, 고정 IP 릴레이가 받는 호스트를 늘리는 일은
  서버 쪽 변경이다. 그때 고칠 주소는 `BASE_URL` 한 곳이다.

확인된 사실(ESM 공식 문서)은 셋이다: API 호스트 · 서명 방식 HS256 · 토큰 머리말의 `kid` = ESM+ 마스터 ID.
그 밖의 값은 전부 아래에 「확인 필요」로 적었다 — 승인 뒤 공식 문서와 대조하기 전에는 실제 호출에 쓰지 않는다.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import time
from types import MappingProxyType
from typing import Any, Dict, Mapping, Optional, Tuple

logger = logging.getLogger(__name__)

#: 켜는 스위치 — 값이 정확히 "1" 일 때만 켜진다.
ENABLE_ENV = "ESM_API_ENABLED"
#: 서명 비밀 값(ESM이 발급). 환경변수에서만 읽는다 — 「마켓 연동」 칸으로 받지 않는다.
SECRET_ENV = "ESM_SECRET_KEY"

#: ESM Trading API 주소 — 릴레이로 돌릴 때 고칠 곳은 여기 하나다.
BASE_URL = "https://sa2.esmplus.com"

#: 서명 방식(확인됨).
JWT_ALG = "HS256"

# 확인 필요: 토큰 본문(claims)의 이름과 값. 공식 가이드에서 대조된 것은 머리말의 alg · kid 뿐이다.
#   아래 iss · sub · aud · ssi 와 사이트 글자(G · A)는 대조 전 값이다 — 승인 뒤 가이드와 맞춰 보고 고친다.
CLAIM_ISS = "www.esmplus.com"
CLAIM_SUB = "sell"
CLAIM_AUD = "sa.esmplus.com"
SITE_CODES: Mapping[str, str] = MappingProxyType({"gmarket": "G", "auction": "A"})
# 확인 필요: ESM이 iat · exp 를 받는지 · 요구하는지. 새는 토큰의 수명을 줄이려고 짧게 넣는다.
TOKEN_TTL_SEC = 60
# 확인 필요: 비밀 값을 글자 그대로(UTF-8) 서명 키로 쓰는지, 다른 풀이(예: 16진)가 필요한지.

#: 연결 확인이 보는 네 가지(사이트마다 ESM PLUS에 미리 만들어 둬야 하는 것) → 조회 주소.
# 확인 필요: 네 조회 주소와 응답 모양. 대조 전이라 **어떤 200 응답도 「있음」 · 「없음」으로 읽지 않는다**(아래 `LIST_KEYS`).
READ_PATHS: Mapping[str, str] = MappingProxyType({
    "address": "/item/v1/sellers/address",                       # 판매자 주소록
    "shipping_place": "/item/v1/shipping/places",                # 출하지
    "bundle_policy": "/item/v1/shipping/policies",               # 묶음배송비 정책
    "dispatch_policy": "/item/v1/shipping/dispatch-policies",    # 발송정책
})
CHECK_LABELS: Mapping[str, str] = MappingProxyType({
    "address": "주소록",
    "shipping_place": "출하지",
    "bundle_policy": "묶음배송비 정책",
    "dispatch_policy": "발송정책",
})

# 확인 필요: 조회마다 목록이 실리는 응답 칸의 이름. 공식 문서에서 대조한 조회만 여기에 `조회 이름 → 칸 이름`으로 적는다.
#   **지금은 비어 있다** — 그래서 200 응답은 전부 `unknown`이고 `ok`는 True가 되지 않는다. 오류 봉투(`errors` 목록 등)를
#   「한 건 있음」으로 읽는 일을 막는 자리다. 칸 이름을 짐작해서 채우지 않는다.
LIST_KEYS: Mapping[str, str] = MappingProxyType({})

#: (연결, 응답) 대기 상한(초). 전역 상한(`src/utils/http_timeouts`)이 더 짧으면 그쪽이 이긴다.
TIMEOUT: Tuple[float, float] = (5.0, 15.0)

# 결과 낱말 — 화면 문장이 아니다(화면은 나중에 제 말로 적는다).
STATE_EXISTS = "exists"          # 조회됨 · 한 건 이상
STATE_MISSING = "missing"        # 조회됨 · 0건 → 셀러가 ESM PLUS에서 만들어야 한다
STATE_UNKNOWN = "unknown"        # 응답은 왔지만 모양을 대조하지 못함 → 확인 필요(있다고도 없다고도 하지 않는다)
STATE_ERROR = "error"            # 조회 실패
STATE_SKIPPED = "skipped"        # 앞선 인증 실패로 부르지 않음

_ID_OK = re.compile(r"[A-Za-z0-9._@\-]{1,100}")
_AUTH_FAIL = (401, 403)


class EsmError(Exception):
    """이 모듈의 오류. 문장은 고정 글자다 — 비밀 · 토큰 · 요청 머리말을 싣지 않는다."""


class EsmDisabled(EsmError):
    """스위치가 꺼졌거나 비밀 값이 없다."""


class EsmNotAllowed(EsmError):
    """허용 목록에 없는 조회."""


def disabled_reason() -> str:
    """꺼져 있는 이유 한 낱말(켜져 있으면 빈 문자열)."""
    if (os.getenv(ENABLE_ENV) or "").strip() != "1":
        return "flag_off"
    if not (os.getenv(SECRET_ENV) or "").strip():
        return "secret_missing"
    return ""


def enabled() -> bool:
    return not disabled_reason()


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _clean_id(value: Any) -> str:
    """ID 한 개 — 토큰 안에서 구분자로 읽힐 글자(쉼표 · 쌍점 · 빈칸)가 섞이면 빈 문자열."""
    text = str(value or "").strip()
    return text if _ID_OK.fullmatch(text) else ""


def _secret_bytes() -> bytes:
    """서명 키. 글자로 옮기지 못하는 값이면 `EsmError("bad_secret")` — 원래 예외는 값을 품고 있어 버린다."""
    try:
        return (os.getenv(SECRET_ENV) or "").strip().encode("utf-8")
    except UnicodeError:
        raise EsmError("bad_secret") from None


def sign_token(master_id: str, site: str, seller_id: str, *, now: Optional[float] = None) -> str:
    """그 사이트 판매자 한 명을 가리키는 HS256 토큰. 꺼져 있으면 `EsmDisabled`.

    돌려준 토큰은 요청 머리말에만 싣는다 — 로그 · 결과 · 오류 문장에 넣지 않는다.
    """
    why = disabled_reason()
    if why:
        raise EsmDisabled(why)
    kid = _clean_id(master_id)
    seller = _clean_id(seller_id)
    code = SITE_CODES.get(str(site or "").strip().lower())
    if not kid or not seller or not code:
        raise EsmError("bad_id")
    issued = int(time.time() if now is None else now)
    header = {"alg": JWT_ALG, "typ": "JWT", "kid": kid}
    claims = {"iss": CLAIM_ISS, "sub": CLAIM_SUB, "aud": CLAIM_AUD, "ssi": f"{code}:{seller}",
              "iat": issued, "exp": issued + TOKEN_TTL_SEC}
    signing_input = ".".join(_b64url(json.dumps(part, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
                             for part in (header, claims))
    digest = hmac.new(_secret_bytes(), signing_input.encode("ascii"), hashlib.sha256).digest()
    return f"{signing_input}.{_b64url(digest)}"


def _get_json(check: str, token: str) -> Dict[str, Any]:
    """허용 목록의 조회 한 건을 GET으로 부른다 → `{"http_status", "data", "error"}`.

    밖으로 나가는 **유일한** 길이다. 방식은 GET으로 박혀 있고, 주소는 `READ_PATHS[check]` 뿐이다.
    다른 호스트로 넘기는 응답(3xx)은 따라가지 않는다 — 토큰이 다른 곳으로 가지 않게.
    """
    path = READ_PATHS.get(check)
    if path is None:
        raise EsmNotAllowed("not_allowed")
    if not enabled():
        raise EsmDisabled(disabled_reason())
    import requests          # 함수 안에서 부를 뿐이다 — 이 패키지의 다른 모듈이 이미 불러와 있을 수 있다

    # 확인 필요: 토큰을 싣는 머리말 이름과 꼴(`Authorization: Bearer …`). 공식 문서에서 대조한 값이 아니다.
    try:
        resp = requests.get(BASE_URL + path, timeout=TIMEOUT, allow_redirects=False,
                            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
    except Exception as exc:     # 원문에는 주소 · 머리말이 섞일 수 있다 — 종류 이름만 남긴다
        kind = type(exc).__name__
        logger.warning("[ESM] 조회 실패 check=%s kind=%s", check, kind)
        return {"http_status": 0, "data": None, "error": f"network:{kind}"}
    status = int(getattr(resp, "status_code", 0) or 0)
    if status != 200:
        logger.warning("[ESM] 조회 실패 check=%s http=%s", check, status)
        return {"http_status": status, "data": None, "error": "http"}
    try:
        data = resp.json()
    except Exception:
        logger.warning("[ESM] 응답을 읽지 못함 check=%s", check)
        return {"http_status": status, "data": None, "error": "bad_json"}
    return {"http_status": status, "data": data, "error": ""}


def _real_item(item: Any) -> bool:
    """목록의 한 줄로 셀 수 있는 것 — 내용이 있는 객체만. `null` · 빈 객체 · 글자 · 숫자는 세지 않는다."""
    return isinstance(item, dict) and bool(item)


def _count_items(check: str, answer: Any) -> Optional[int]:
    """그 조회의 목록 칸(`LIST_KEYS[check]`)이 대조돼 있고, 응답이 그 모양일 때만 건수. 아니면 None(추측하지 않는다).

    목록이 하나뿐이라는 이유로 그것을 목록으로 읽지 않는다 — 오류 봉투의 `errors` 도 목록이다.
    """
    key = LIST_KEYS.get(check)
    if not key or not isinstance(answer, dict):
        return None
    items = answer.get(key)
    if not isinstance(items, list) or not all(_real_item(i) for i in items):
        return None
    return len(items)


def _check_one(check: str, master_id: str, site: str, seller_id: str) -> Dict[str, Any]:
    """조회 한 건. 토큰은 **요청마다 새로** 서명한다 — 앞선 조회가 느려도 다음 조회가 수명이 다한 토큰으로 나가지 않는다."""
    got = _get_json(check, sign_token(master_id, site, seller_id))
    if got["error"]:
        return {"state": STATE_ERROR, "error": got["error"], "http_status": got["http_status"]}
    count = _count_items(check, got["data"])
    if count is None:
        return {"state": STATE_UNKNOWN, "error": "", "http_status": got["http_status"]}
    return {"state": STATE_EXISTS if count > 0 else STATE_MISSING, "count": count, "error": "",
            "http_status": got["http_status"]}


def check_connection(master_id: str, seller_ids: Mapping[str, str]) -> Dict[str, Any]:
    """읽기 전용 연결 확인 — 사이트마다 주소록 · 출하지 · 묶음배송비 정책 · 발송정책이 있는지.

    `seller_ids` 는 `{"gmarket": 판매자 ID, "auction": 판매자 ID}`(비밀이 아닌 값 — 「마켓 연동」의 직접 등록 칸).
    꺼져 있으면 아무 데도 부르지 않고 `{"enabled": False, "reason": …}` 을 돌려준다.

    결과: `{"enabled", "reason", "ok", "sites": {사이트: {"seller_id_set", "checks": {이름: {"state", …}}}}}`.
    `ok` 는 판매자 ID가 있는 사이트가 한 곳 이상이고 그 사이트들의 네 가지가 모두 `exists` 일 때만 True다.
    응답 모양을 대조하기 전(`LIST_KEYS` 가 빈 동안)에는 `exists` 가 나오지 않으므로 `ok` 도 True가 되지 않는다.
    비밀 값을 서명 키로 쓰지 못하면 아무 데도 부르지 않고 `reason: "bad_secret"` 이다.
    """
    why = disabled_reason()
    if why:
        return {"enabled": False, "reason": why, "ok": False, "sites": {}}
    if not _clean_id(master_id):
        return {"enabled": True, "reason": "master_id_missing", "ok": False, "sites": {}}
    try:
        _secret_bytes()
    except EsmError:
        return {"enabled": True, "reason": "bad_secret", "ok": False, "sites": {}}
    sites: Dict[str, Any] = {}
    for site in SITE_CODES:
        seller = _clean_id((seller_ids or {}).get(site))
        if not seller:
            sites[site] = {"seller_id_set": False, "checks": {}}
            continue
        checks: Dict[str, Any] = {}
        auth_failed = False
        for check in READ_PATHS:
            if auth_failed:      # 인증이 막혔으면 더 두드리지 않는다
                checks[check] = {"state": STATE_SKIPPED, "error": "", "http_status": 0}
                continue
            checks[check] = _check_one(check, master_id, site, seller)
            auth_failed = checks[check]["http_status"] in _AUTH_FAIL
        sites[site] = {"seller_id_set": True, "checks": checks}
    asked = [s for s in sites.values() if s["seller_id_set"]]
    ok = bool(asked) and all(c["state"] == STATE_EXISTS for s in asked for c in s["checks"].values())
    return {"enabled": True, "reason": "" if asked else "seller_id_missing", "ok": ok, "sites": sites}
