"""src/middleware/request_logger.py — 구조화된 요청/응답 로깅 미들웨어.

JSON 형식으로 요청과 응답을 기록하며, X-Request-ID 헤더를 생성한다.
민감 데이터(API 키, 토큰, 비밀번호 등)는 마스킹 처리한다.

환경변수:
  REQUEST_LOG_LEVEL       — 로그 레벨 (기본 "info")
  REQUEST_LOG_MASK_FIELDS — 마스킹할 필드명 쉼표 구분 (기본 "api_key,token,secret,password,authorization")
"""

import json
import logging
import os
import time
import uuid
from typing import Any, Dict, Optional, Set

logger = logging.getLogger(__name__)

# ──────────────────────────────────────────────────────────
# 설정
# ──────────────────────────────────────────────────────────

_LOG_LEVEL_MAP = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warning": logging.WARNING,
    "error": logging.ERROR,
}

_LOG_LEVEL = _LOG_LEVEL_MAP.get(
    os.getenv("REQUEST_LOG_LEVEL", "info").lower(),
    logging.INFO,
)

# F21-3: 이 시간을 넘긴 요청은 **경고**로 따로 남긴다(라우트·쿼리수·외부호출·구간).
#   평시 INFO에 섞이면 느린 요청을 찾는 데만 시간이 든다 —
#   찾는 데 드는 시간이 곧 안 고쳐지는 이유다.
_SLOW_MS = float(os.getenv("SLOW_REQUEST_MS", "1000"))

_DEFAULT_MASK_FIELDS = "api_key,token,secret,password,authorization,x-api-key"
_MASK_FIELDS: Set[str] = {
    f.strip().lower()
    for f in os.getenv("REQUEST_LOG_MASK_FIELDS", _DEFAULT_MASK_FIELDS).split(",")
    if f.strip()
}

_MASK_VALUE = "***MASKED***"


# ──────────────────────────────────────────────────────────
# 민감 데이터 마스킹
# ──────────────────────────────────────────────────────────

def _mask_dict(data: Any, mask_fields: Optional[Set[str]] = None) -> Any:
    """딕셔너리(또는 중첩 구조)에서 민감 필드 값을 마스킹한다.

    Args:
        data: 마스킹할 데이터 (dict, list, scalar 모두 가능)
        mask_fields: 마스킹할 필드명 집합 (소문자). None이면 전역 설정 사용.

    Returns:
        마스킹된 복사본
    """
    fields = mask_fields if mask_fields is not None else _MASK_FIELDS
    if isinstance(data, dict):
        return {
            k: _MASK_VALUE if k.lower() in fields else _mask_dict(v, fields)
            for k, v in data.items()
        }
    if isinstance(data, list):
        return [_mask_dict(item, fields) for item in data]
    return data


def _safe_query(raw_qs: str) -> str:
    """쿼리 원문을 로그에 싣기 전에 비밀을 지운다(M3-iOS 실측 결함 2026-09-28).

    공유 시트(`/seller/collect/share?url=https://e.tb.cn/…?tk=…`)의 `tk`가 이 로그에 **인코딩된 채 그대로**
    남고 있었다. 풀어서(`unquote_plus`) 스크럽한다 — 안에 든 주소는 경로+상품 id만, `token=` 같은 키는 `***`.
    """
    if not raw_qs:
        return ""
    try:
        from urllib.parse import unquote_plus
        from src.collectors.secret_scrub import scrub_line
        s = raw_qs
        for _ in range(3):              # 로그인 복귀 `next=`는 한 번 더 인코딩돼 있다 — 풀릴 때까지(최대 3번)
            u = unquote_plus(s)
            if u == s:
                break
            s = u
        return scrub_line("?" + s)[1:]
    except Exception:
        return "(query 생략 — 스크럽 실패)"


# Z8(오너 2026-10-08): `request_headers`에 X-Cron-Secret이 평문으로 찍혔다 — 정확히 같은 이름만 가리던 목록
#   (`authorization`·`x-api-key`…)에 없어서. 헤더는 **이름에 비밀 낱말이 들어 있으면** 가린다(env로 끌 수 없음):
#   Authorization·Proxy-Authorization·Cookie·Set-Cookie·X-Cron-Secret·X-Api-Key·X-Dashboard-Key·X-KGP-Relay-Key·
#   X-Relay-Signature·*-Token·*-Session 등.
_HEADER_SECRET_WORDS = ("authorization", "cookie", "secret", "token", "key", "password", "passwd",
                        "session", "signature", "credential", "auth")
_HEADER_MASK = "***"


def _is_secret_header(name: str) -> bool:
    n = str(name or "").lower()
    return n in _MASK_FIELDS or any(w in n for w in _HEADER_SECRET_WORDS)


def _mask_headers(headers: Dict[str, str]) -> Dict[str, str]:
    """요청 헤더에서 민감 값을 마스킹한다 — 비밀 낱말이 이름에 든 헤더는 「***」."""
    return {k: (_HEADER_MASK if _is_secret_header(k) else v) for k, v in headers.items()}


# ──────────────────────────────────────────────────────────
# 요청 로거
# ──────────────────────────────────────────────────────────

class RequestLogger:
    """Flask 애플리케이션의 요청/응답을 구조화된 JSON으로 로깅하는 미들웨어.

    사용 예 (Flask):
        request_logger = RequestLogger()
        request_logger.init_app(app)
    """

    def __init__(self, app=None, log_body: bool = False, max_body_length: int = 2048):
        """초기화.

        Args:
            app: Flask 앱 인스턴스. None이면 init_app() 호출 필요.
            log_body: 요청/응답 본문을 로그에 포함할지 여부 (기본 False).
            max_body_length: 본문 로그 최대 길이 (기본 2048 bytes).
        """
        self._log_body = log_body
        self._max_body_length = max_body_length
        self._request_log: logging.Logger = logging.getLogger("proxy_commerce.request")
        if app is not None:
            self.init_app(app)

    def init_app(self, app) -> None:
        """Flask 앱에 before/after_request 훅을 등록한다."""
        app.before_request(self._before_request)
        app.after_request(self._after_request)
        app.teardown_request(self._teardown_request)

    @staticmethod
    def _teardown_request(_exc=None):
        """처리 중 요청 수를 꼭 내린다 — 응답 훅이 안 돈 요청(예외)에서도 수가 새지 않게."""
        try:
            from flask import g
            if getattr(g, "_kgp_inflight_on", False):
                g._kgp_inflight_on = False
                from src.services import perf_log as _pl
                _pl.leave()
        except Exception:
            pass

    def _before_request(self):
        """요청 시작 시각을 기록하고 Request-ID를 생성한다."""
        from flask import g, request
        g.request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        g.request_start = time.perf_counter()
        try:                                                       # 감독 12-09 아침 3: 같은 순간 처리 중인 다른 요청 수(밀림 근거)
            from src.services import perf_log as _pl
            g._kgp_inflight = _pl.enter()
            g._kgp_inflight_on = True
        except Exception:
            pass

    def _after_request(self, response):
        """요청 완료 후 로그를 기록하고 응답에 헤더를 추가한다."""
        from flask import g, request

        request_id = getattr(g, "request_id", str(uuid.uuid4()))
        start = getattr(g, "request_start", time.perf_counter())
        elapsed_ms = round((time.perf_counter() - start) * 1000, 2)

        # 응답 헤더에 Request-ID 추가
        response.headers["X-Request-ID"] = request_id

        # 속도 진단: 구간(쿼리/렌더 등) 타이밍을 Server-Timing 헤더(브라우저 네트워크 탭)와 로그에 노출.
        perf = {}
        counts = {}
        try:
            from src.utils.perf import (perf_snapshot, perf_server_timing, perf_counts,
                                        perf_ms_list, perf_external_hosts, perf_external_ms_by_host)
            perf = perf_snapshot()
            counts = perf_counts()
            st = perf_server_timing()
            # v47 STEP1: app 시간(=total - db - render) 명시 → 오너가 네트워크 탭에서 TTFB의 서버시간
            #   구성(db/렌더/앱)을 바로 판정(서버시간 비중 ≥50%면 Render Standard 승급 근거).
            _db = float(perf.get("db", 0) or 0)
            _render = float(perf.get("render", 0) or 0)
            # F21-3: `external`·`auth`도 빼야 `app`이 **나머지**라는 뜻을 유지한다.
            #   안 빼면 외부 호출 시간이 app에 섞여 "앱이 느리다"는 오진이 된다.
            _ext = float(perf.get("external", 0) or 0)
            _auth = float(perf.get("auth", 0) or 0)
            _app = round(max(0.0, elapsed_ms - _db - _render - _ext - _auth), 2)
            total = f"app;dur={_app}, total;dur={elapsed_ms}"
            # v49 STEP2: 요청당 총 쿼리 수를 Server-Timing에 명시(N+1 진단, 목표 페이지당 ≤3).
            _q = int(counts.get("db_query", 0) or 0)
            if _q:
                total = f'dbq;desc="{_q} queries";dur=0, ' + total
            if counts.get("db_conn"):
                total = f"dbconn;desc={counts['db_conn']};dur=0, " + total
            response.headers["Server-Timing"] = (st + ", " + total) if st else total
            # v49 STEP2: 개별 쿼리 ms(느린 순 상위 10)를 로그에 — 어떤 쿼리가 왕복을 먹는지 규명.
            _mslist = perf_ms_list("db")
            if _mslist:
                perf["db_ms_each"] = sorted(_mslist, reverse=True)[:10]
            # F21-3: 외부 호출은 **어디로 나갔는지**까지 남긴다 — 건수만 알면
            #   "느린데 어디로 나가는지 모르는" 상태가 그대로다.
            _hosts = perf_external_hosts()
            if _hosts:
                perf["external_hosts"] = _hosts
            # Z9: 호스트별 누적 ms·건수 — 「어디서 시간을 먹었나」
            _byh = perf_external_ms_by_host()
            if _byh:
                perf["external_ms_by_host"] = _byh
        except Exception:
            pass

        # F21-3: **1초 초과는 눈에 띄게** 남긴다. 평시 INFO 줄에 섞여 있으면
        #   느린 요청을 찾으려고 로그를 훑어야 한다 — 찾는 데 드는 시간이 곧 안 고쳐지는 이유다.
        try:
            if elapsed_ms > _SLOW_MS:
                self._request_log.warning(json.dumps({
                    "event": "slow_request",
                    "route": getattr(request, "endpoint", "") or "",
                    "path": request.path,
                    "elapsed_ms": elapsed_ms,
                    "segments_ms": {k: perf.get(k) for k in ("auth", "db", "db_connect", "external", "render")
                                    if perf.get(k) is not None},
                    "db_queries": int(counts.get("db_query", 0) or 0),
                    "db_conns": int(counts.get("db_conn", 0) or 0),
                    "external_calls": int(counts.get("external_call", 0) or 0),
                    "external_hosts": perf.get("external_hosts") or [],
                    "external_ms_by_host": perf.get("external_ms_by_host") or {},
                    "db_ms_each": perf.get("db_ms_each") or [],
                }, ensure_ascii=False))
        except Exception:
            pass

        # 감독 12-09 아침 1~3: 느린 요청·지켜보는 화면은 운영에서 읽을 수 있게 한 줄 남긴다(요청이 끝난 뒤 따로 쓴다 — `perf_log`).
        try:
            from src.services import perf_log as _pl
            if getattr(g, "_kgp_inflight_on", False):
                g._kgp_inflight_on = False
                _pl.leave()
            _pl.remember_hosts(request.path, perf)
            if _pl.wanted(request.path, elapsed_ms):
                from flask import session as _sess
                _who = "anon"
                try:
                    if _sess.get("user_id") or _sess.get("user_email"):
                        _who = "admin" if str(_sess.get("user_role") or "") == "admin" else "user"
                except Exception:
                    _who = "?"
                _pl.note(_pl.make_row(path=request.path, method=request.method, status=response.status_code, elapsed_ms=elapsed_ms,
                                      perf=perf, counts=counts, inflight_at_start=getattr(g, "_kgp_inflight", 0), who=_who))
        except Exception:
            pass

        log_entry = self._build_log_entry(request, response, request_id, elapsed_ms)
        if perf:
            log_entry["perf_ms"] = perf
        if counts:
            log_entry["perf_count"] = counts
        self._request_log.log(_LOG_LEVEL, json.dumps(log_entry, ensure_ascii=False))
        return response

    def _build_log_entry(
        self,
        request,
        response,
        request_id: str,
        elapsed_ms: float,
    ) -> Dict[str, Any]:
        """로그 엔트리 딕셔너리를 구성한다."""
        entry: Dict[str, Any] = {
            "request_id": request_id,
            "method": request.method,
            "path": request.path,
            "query": _safe_query(request.query_string.decode("utf-8", errors="replace")),
            "remote_addr": request.remote_addr,
            "status_code": response.status_code,
            "elapsed_ms": elapsed_ms,
            "content_length": response.content_length,
        }

        # 요청 헤더 (마스킹)
        entry["request_headers"] = _mask_headers(dict(request.headers))

        # 요청 본문 (선택적)
        if request.path == "/cron/operator-price-holds":
            entry["request_body"] = "<private operator policy omitted>"
        elif self._log_body and request.content_length and request.content_length > 0:
            try:
                body_raw = request.get_data(as_text=True)
                body_preview = body_raw[: self._max_body_length]
                # JSON이면 민감 필드 마스킹
                try:
                    parsed = json.loads(body_preview)
                    entry["request_body"] = _mask_dict(parsed)
                except json.JSONDecodeError:
                    entry["request_body"] = body_preview
            except Exception:
                entry["request_body"] = "<읽기 실패>"

        return entry

    @staticmethod
    def make_request_id() -> str:
        """새 Request-ID를 생성한다."""
        return str(uuid.uuid4())

    @staticmethod
    def mask_sensitive(data: Any) -> Any:
        """외부에서 민감 데이터 마스킹에 사용할 수 있는 유틸리티."""
        return _mask_dict(data)
