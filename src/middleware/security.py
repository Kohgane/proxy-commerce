"""src/middleware/security.py — 보안 미들웨어.

Flask 앱에 다음 보안 기능을 추가한다:
  - Security 헤더 (X-Content-Type-Options, X-Frame-Options, X-XSS-Protection, HSTS)
  - CORS 강화 (CORS_ALLOWED_ORIGINS 환경변수)
  - 요청 크기 제한 (MAX_CONTENT_LENGTH)
  - JSON 페이로드 기본 검증

환경변수:
  CORS_ALLOWED_ORIGINS  — 허용 오리진 쉼표 구분 (기본 "*")
  MAX_CONTENT_LENGTH    — 최대 요청 본문 크기 bytes (기본 1048576 = 1MB)
  SECURITY_HSTS_ENABLED — HSTS 헤더 활성화 여부 (기본 "0", HTTPS 환경에서만 "1")

CSP 정책 (경로별 분기):
  HTML 페이지 (/admin/*, /seller/*, /api/docs, /):
      우리 출처만('self') — Bootstrap·폰트는 /static/vendor(순찰 95), unsafe-inline 허용
  API/웹훅 응답 (/api/v1/*, /api/dashboard, /webhook/*, /health/*):
      default-src 'none' — strict CSP
"""

import logging
import os

logger = logging.getLogger(__name__)

_MAX_CONTENT_LENGTH = int(os.getenv("MAX_CONTENT_LENGTH", str(1 * 1024 * 1024)))  # 1MB
_HSTS_ENABLED = os.getenv("SECURITY_HSTS_ENABLED", "0") == "1"
_HSTS_MAX_AGE = int(os.getenv("SECURITY_HSTS_MAX_AGE", "31536000"))  # 1년

# HTML 페이지용 CSP — Bootstrap CDN 및 인라인 스타일/스크립트 허용
_CSP_HTML_PAGES = (
    "default-src 'self'; "
    # 순찰 95(오너 2026-10-25): Bootstrap·아이콘·웹폰트는 /static/vendor(우리 출처) — jsdelivr·구글 폰트는 중국에서 막혀
    #   화면이 깨지고 「등록」 모달(bootstrap.Modal)이 안 열렸다. CSP도 우리 출처만.
    "style-src 'self' 'unsafe-inline'; "
    "script-src 'self' 'unsafe-inline'; "
    "font-src 'self' data:; "
    "img-src 'self' data: https:; "
    # Y6-C D(오너 2026-10-07): 상품 동영상은 Cloudinary(res.cloudinary.com)에 있다. media-src가 없으면 default-src
    #   'self'로 떨어져 브라우저가 <video>를 막는다(포스터 jpg는 img-src라 보여서 「재생만 안 됨」으로 보였다).
    "media-src 'self' https://res.cloudinary.com; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "frame-ancestors 'none'"
)

# 결제창은 별도 문서로 열어 토스 권한이 다른 콘솔 화면에 남지 않게 한다.
_CSP_BILLING = _CSP_HTML_PAGES.replace(
    "script-src 'self' 'unsafe-inline';",
    "script-src 'self' 'unsafe-inline' https://js.tosspayments.com;",
).replace(
    "connect-src 'self';",
    "connect-src 'self' https://*.tosspayments.com; frame-src 'self' https://*.tosspayments.com;",
)

# v39 C: 편집 드로어(iframe)용 — 같은 출처(self) 프레이밍만 허용(외부 프레이밍은 여전히 차단=클릭재킹 방어 유지).
_CSP_HTML_SELFFRAME = _CSP_HTML_PAGES.replace("frame-ancestors 'none'", "frame-ancestors 'self'")
# 자기 출처 iframe 임베드를 허용할 경로(우리 편집 페이지를 우리 목록 위 드로어로 띄움).
_SELF_FRAME_PREFIXES = ("/seller/collect/preview/",)

# API/웹훅 응답용 CSP — strict (리소스 로드 불필요)
_CSP_API = (
    "default-src 'none'; "
    "frame-ancestors 'none'"
)

# API 경로 prefix (이 prefix로 시작하면 strict CSP 적용)
# 각 prefix는 trailing slash 포함 — "/healthy" 같은 의도치 않은 매칭 방지
_API_PREFIXES = ("/api/v1/", "/api/dashboard/", "/webhook/", "/health/")
# 단, /api/docs 는 HTML 페이지이므로 제외
_API_DOCS_PREFIX = "/api/docs"


class SecurityMiddleware:
    """Flask 앱에 보안 헤더 및 요청 검증을 적용하는 미들웨어.

    사용 예:
        sec = SecurityMiddleware()
        sec.init_app(app)
    """

    def __init__(self, app=None):
        if app is not None:
            self.init_app(app)

    def init_app(self, app) -> None:
        """Flask 앱에 보안 설정과 after_request 훅을 등록한다."""
        # 요청 크기 제한
        app.config.setdefault("MAX_CONTENT_LENGTH", _MAX_CONTENT_LENGTH)

        # after_request 훅 — 보안 헤더 추가
        app.after_request(self._add_security_headers)

        # before_request 훅 — Content-Type 검증
        app.before_request(self._validate_request)

        logger.debug(
            "보안 미들웨어 초기화 완료: MAX_CONTENT_LENGTH=%d, HSTS=%s",
            _MAX_CONTENT_LENGTH,
            _HSTS_ENABLED,
        )

    def _add_security_headers(self, response):
        """응답에 보안 헤더를 추가한다.

        경로별 CSP 분기:
          - HTML 페이지 (/admin/*, /seller/*, /api/docs 등): CDN 허용 정책
          - API/웹훅 응답 (/api/v1/*, /webhook/*, /health/*): strict 정책
        """
        from flask import request
        path = request.path

        # v39 C: 편집 드로어 — 우리 편집 페이지를 우리 목록 위 same-origin iframe으로 띄우려면
        #         self 프레이밍 허용(외부 프레이밍은 여전히 차단). 그 외 전 경로는 DENY 유지.
        self_frame = path.startswith(_SELF_FRAME_PREFIXES)

        # /api/docs 는 HTML 문서이므로 먼저 확인 → HTML 정책 적용
        if path.startswith(_API_DOCS_PREFIX):
            csp = _CSP_HTML_PAGES
        elif path.startswith(_API_PREFIXES):
            csp = _CSP_API
        elif (path == "/seller/billing" and response.mimetype == "text/html"
              and response.status_code == 200 and os.getenv("TOSS_CLIENT_KEY") and os.getenv("TOSS_SECRET_KEY")):
            csp = _CSP_BILLING
        elif self_frame:
            csp = _CSP_HTML_SELFFRAME
        else:
            csp = _CSP_HTML_PAGES

        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN" if self_frame else "DENY")
        response.headers.setdefault("X-XSS-Protection", "1; mode=block")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Content-Security-Policy", csp)
        if _HSTS_ENABLED:
            response.headers.setdefault(
                "Strict-Transport-Security",
                f"max-age={_HSTS_MAX_AGE}; includeSubDomains",
            )
        return response

    def _validate_request(self):
        """POST/PUT/PATCH 요청의 Content-Type을 검증한다."""
        from flask import request, jsonify
        if request.method in ("POST", "PUT", "PATCH") and request.content_length:
            ct = request.content_type or ""
            # JSON 또는 form-data 허용
            if not (
                "application/json" in ct
                or "application/x-www-form-urlencoded" in ct
                or "multipart/form-data" in ct
                or "text/plain" in ct
            ):
                logger.warning(
                    "잘못된 Content-Type: %s path=%s", ct, request.path
                )
                return jsonify({"error": "Unsupported Media Type"}), 415
        return None
