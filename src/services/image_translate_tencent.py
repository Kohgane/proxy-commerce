"""src/services/image_translate_tencent.py — 텐센트 이미지 번역 클라이언트 한 겹 (D1).

## 무엇을 하나

상품 이미지에 박힌 중국어(·일/영) 글자를 **한국어가 박힌 이미지**로 바꿔 받는다.
지우고 다시 얹는 일(인페인팅·재렌더)은 공급사가 한다 — 우리가 만들지 않는다(D0 원칙).

## 어디서 확인한 스펙인가 — **문서가 아니라 SDK 원문**

이 세션은 텐센트 문서 사이트에 못 닿는다(프록시 403). 그래서 파라미터·응답 필드·에러 코드를
**공식 SDK 소스**에서 읽었다(`tencentcloud-sdk-python-tmt` v3.1.129,
`tencentcloud/tmt/v20180321/{models.py, tmt_client.py, errorcodes.py}`).
스키마는 문서보다 정확하다 — 공급사가 실제로 그 필드로 통신한다.

| 확인한 것 | 값 |
|---|---|
| 액션 | `ImageTranslateLLM` (옛 `ImageTranslate`는 **현행 SDK에 없다**) |
| API 버전 | `2018-03-21` |
| 엔드포인트 | `tmt.tencentcloudapi.com`(중국판 패키지) / `tmt.intl.tencentcloudapi.com`(국제판) |
| 요청 | `Data`(base64, 인코딩 후 9MB 이하) \\| `Url`(10MB 미만) · `Target` · `Mode`(0=pro, 1=lite) |
| 응답 | `Data`(번역 이미지 base64 **JPG**) · `Source` · `Target` · `SourceText` · `TargetText` · `Angle` · `TransDetails` |

## 원본 언어(`Source`)는 **보내지 않는다**

요청 모델에 `Source` 필드가 **없다.** 자동 감지이고, 감지 결과가 응답 `Source`로 온다.
그래서 「Source=auto」는 파라미터가 아니라 **이 API의 동작 자체**다 —
없는 필드를 만들어 보내지 않는다(발명 0).

## 타임아웃 — 오너 요청과 SDK가 줄 수 있는 것이 다르다

오너 요청은 `(connect 3s, read 20s)`였다. 그런데 SDK가 노출하는 것은
`HttpProfile(reqTimeout=<초>)` **하나뿐**이다(초 단위 정수). 연결/읽기를 나눠 줄 수 없다.
그래서 **읽기 예산 하나**로 두고(기본 20초), 연결 시간도 그 안에 포함된다는 것을 여기 적는다.
`(3, 20)`을 받은 척하지 않는다.

## 재시도 0

오너 지시. 이미지 번역은 장당 과금이라 **조용한 재시도가 곧 조용한 청구**다.
실패는 실패로 올리고, 다시 할지는 사람이 정한다.
"""
from __future__ import annotations

import base64
import logging
import os
import threading
import time
from typing import Optional

logger = logging.getLogger(__name__)

VENDOR = "tencent"
ACTION = "ImageTranslateLLM"
API_VERSION = "2018-03-21"
TARGET_LANG = "ko"

# 둘 다 **SDK 패키지에서 확인한 값**이다(기억 아님).
#   intl  = tencentcloud-sdk-python-intl-en 의 TmtClient._endpoint
#   cn    = tencentcloud-sdk-python-tmt     의 TmtClient._endpoint
ENDPOINTS = {
    "intl": "tmt.intl.tencentcloudapi.com",
    "cn": "tmt.tencentcloudapi.com",
}
DEFAULT_ENDPOINT_KEY = "intl"     # 오너 계정은 국제 콘솔 가입분(한국 리전 카드 게이트 우회)

# 호출 예산(초). SDK는 단일 값만 받는다 — 위 독스트링 참고.
DEFAULT_TIMEOUT_SEC = int(os.getenv("TENCENT_TMT_TIMEOUT_SEC", "20"))

# ── F25: 실측이 고친 두 가지 (2026-09-14 첫 라이브) ────────────────────────────
#
# ① **URL 입력은 받지 않는다.** SDK 주석은 「Url을 쓸 때 Data에 ""를 넣으라」고 적혀 있고
#    우리는 실제로 그렇게 보냈다. 전선에 실려 나간 것까지 확인했다:
#        {'Data': '', 'Target': 'ko', 'Url': 'https://…', 'Mode': 0}
#    그런데 공급사는 **「Data: is required」**로 거절했다 — **빈 문자열을 「없음」으로 본다.**
#    주석이 시킨 대로 해도 안 되는 길이다. 그래서 URL이 와도 **우리가 내려받아 base64로** 보낸다.
#
# ② **초당 1회가 계정 한도다.** 5장을 나란히 보내니 2~5번이 전부 `LimitExceeded`였다.
#    한도는 **계정 단위**라 사용자가 둘이어도 합쳐서 1회다 → 프로세스 전역으로 직렬화한다.
#
# 크기 상한은 **SDK 원문 그대로**다(지어낸 값 없음):
#   Data — 「经Base64编码后不超过 9M」 · 600×800 이상 권장 · PNG/JPG/JPEG
MAX_BASE64_BYTES = 9 * 1024 * 1024
DOWNLOAD_TIMEOUT_SEC = int(os.getenv("TENCENT_IMAGE_FETCH_TIMEOUT_SEC", "10"))

# 장 사이 최소 간격. 한도가 「초당 1회」라 1.0초로 두면 경계에서 계속 걸린다 — 여유를 둔다.
MIN_INTERVAL_SEC = float(os.getenv("TENCENT_TMT_MIN_INTERVAL_SEC", "1.1"))
RATE_RETRY_WAIT_SEC = float(os.getenv("TENCENT_TMT_RATE_RETRY_WAIT_SEC", "2"))

# 한도에 걸렸는지 알아보는 표식. 코드는 SDK 표에 실재하고(`LimitExceeded`),
#   메시지 조각은 **오너 실측 원문**에서 가져왔다.
_RATE_CODES = ("LimitExceeded",)
_RATE_TEXTS = ("频率", "每秒", "rate limit", "too many requests")

# 같은 워커 안 스레드끼리의 게이트. **이것만으로는 부족하다** —
#   실측: gunicorn `--workers 2`(start_render.sh:30) · gthread × threads 4(gunicorn.conf.py:6-7).
#   워커가 둘이면 잠금도 둘이라 각자 「하나씩」 보내면서 **합쳐서 둘**이 나간다.
#   그래서 서버 전역 차례표(`rate_slot`)를 함께 쓴다 — 이 잠금은 그 앞의 얕은 턱일 뿐이다.
_GATE = threading.Lock()
_LAST_CALL = [0.0]

# 한도가 걸리는 단위. 계정 하나가 한 줄을 선다(사용자가 여럿이어도 같은 줄이다).
RATE_KEY = "tencent:image-translate"

# 공급사가 돌려주는 에러 코드 → 사람이 읽는 한 줄.
#   **전부 SDK `errorcodes.py`에 실재하는 코드다.** 없는 코드를 지어 넣지 않는다.
#   원문 설명은 중국어라, 뜻을 바꾸지 않는 선에서 우리말로 옮겼다.
ERROR_HINTS = {
    "FailedOperation.DecodeErr": "이미지를 해독하지 못했습니다(형식·손상 확인).",
    "FailedOperation.DownloadErr": "이미지를 내려받지 못했습니다(URL 접근 가능 여부 확인).",
    "FailedOperation.ErrorUserArea": "계정 리전과 요청 리전이 다릅니다 — TENCENT_REGION을 계정 리전으로 맞추세요.",
    "FailedOperation.NoFreeAmount": "이번 달 무료 한도를 다 썼습니다(콘솔에서 유료 전환 필요).",
    "FailedOperation.ServiceIsolate": "미납으로 서비스가 정지됐습니다(계정 충전 필요).",
    "FailedOperation.StopUsing": "계정이 정지됐습니다.",
    "FailedOperation.UserNotRegistered": "기계번역 서비스가 미개통입니다(콘솔에서 개통 필요).",
    "InternalError": "공급사 내부 오류입니다.",
    "InternalError.BackendTimeout": "공급사 백엔드 시간 초과입니다 — 잠시 후 다시.",
    "InternalError.ErrorUnknown": "공급사 알 수 없는 오류입니다.",
    "InternalError.RequestFailed": "공급사 요청이 실패했습니다.",
    "InvalidParameter": "파라미터 오류입니다.",
    "InvalidParameter.MissingParameter": "필수 파라미터가 빠졌습니다.",
    # F25 실측(2026-09-14): 5장을 나란히 보내니 2~5번이 전부 이 코드로 돌아왔다.
    #   원문 「您当前每秒请求 N 次，超过了每秒频率上限 1」 = **초당 1회**가 계정 한도다.
    "LimitExceeded": "초당 1장 한도 — 순서대로 다시 보냅니다.",
    "MissingParameter": "필수 파라미터가 빠졌습니다.",
    "UnauthorizedOperation.ActionNotFound": "액션 이름이 올바르지 않습니다.",
    "UnsupportedOperation": "지원하지 않는 동작입니다.",
    "UnsupportedOperation.UnSupportedTargetLanguage": "지원하지 않는 대상 언어입니다.",
    "UnsupportedOperation.UnsupportedLanguage": "지원하지 않는 언어입니다.",
    "UnsupportedOperation.UnsupportedSourceLanguage": "지원하지 않는 원본 언어입니다.",
}


# ---------------------------------------------------------------------------
# 설정 — 없으면 **기능을 숨긴다**(오류가 아니라 「미연결」)
# ---------------------------------------------------------------------------

def _secret() -> tuple:
    return (os.getenv("TENCENT_SECRET_ID", "").strip(),
            os.getenv("TENCENT_SECRET_KEY", "").strip())


def endpoint() -> str:
    """쓸 엔드포인트. `TENCENT_TMT_ENDPOINT`로 바꿀 수 있고, 별칭 `intl`·`cn`도 받는다."""
    raw = os.getenv("TENCENT_TMT_ENDPOINT", "").strip()
    return ENDPOINTS.get(raw, raw) or ENDPOINTS[DEFAULT_ENDPOINT_KEY]


def region() -> str:
    """`TENCENT_REGION` 그대로. **기본값을 두지 않는다.**

    SDK에는 **리전 목록이 없다**(리전은 그냥 헤더로 실려 나가는 문자열이다).
    확인할 수 없는 값을 기본값으로 두면 그건 발명이다. 비어 있으면 비운 채 보내고,
    계정 리전과 어긋나면 공급사가 `FailedOperation.ErrorUserArea`로 알려 준다 —
    그 코드의 뜻을 위 표에 그대로 적어 두었다.

    오너 계정 실값(2026-09-14)은 **`ap-singapore`**(가입 리전 싱가포르)이고 Render env에 있다.
    그래도 여기에 기본값으로 박지 않는다 — **리전은 계정마다 다르다.** 박아 두면 다른 계정을
    쓰는 날 env가 비어도 조용히 싱가포르로 나가고, 그때는 어긋난 줄도 모른다.
    """
    return os.getenv("TENCENT_REGION", "").strip()


def _download(url: str, proxies=None) -> bytes:
    """원본 바이트 — base64는 원본의 4/3이라 원본 단계에서 미리 끊어 9M 상한을 넘기지 않게. `proxies`가 있으면 그 프록시로."""
    from src.utils.safe_fetch import guarded
    limit = int(MAX_BASE64_BYTES * 3 / 4) + 1
    if proxies:
        import requests
        # Y15: stream=True 응답은 다 읽지 않으면 연결을 쥔 채 남는다 — 닫는다
        with guarded(requests.get, url, headers={"User-Agent": "gogabridj/1.0"}, proxies=proxies, timeout=DOWNLOAD_TIMEOUT_SEC,
                          stream=True) as r:
            r.raise_for_status()
            return r.raw.read(limit)
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "gogabridj/1.0"})
    with guarded(urllib.request.urlopen, req, timeout=DOWNLOAD_TIMEOUT_SEC) as resp:
        return resp.read(limit)


def fetch_image(url: str) -> tuple:
    """이미지를 **우리가** 내려받는다. 반환 `(bytes, 오류문자열)` — 하나만 채워진다.

    F25: 공급사가 URL 입력을 거절해서(위 ① 참고) 우리가 받아 base64로 보낸다.
    받는 데도 예산이 있다 — 소싱처가 느린 날 여기서 워커를 잡으면 F22와 같은 자리다.
    """
    from src.collectors.image_norm import abs_image_url
    url = abs_image_url(url)                                    # Y13-A: `//cdn…`(피샹리 상세 1번) — urllib ValueError 재발 막음
    # Z3-P: 타오바오 주거 프록시는 **mtop(핸드셰이크·h5api)만** — 이미지는 직결(트라이얼 100MB 절약).
    #   TAOBAO_PROXY_SCOPE=all(디버그)일 때만 타오바오 이미지가 프록시를 탄다.
    try:
        from src.collectors.taobao_mtop import image_proxies
        px = image_proxies(url)
    except Exception:
        px = None
    try:
        raw = _download(url, proxies=px)
    except Exception as exc:
        # M5 후속: 이미지 호스트 응답 코드를 그대로 싣는다(「불러오지 못했어요」만으로는 403인지 시간 초과인지 모른다).
        status_ = getattr(exc, "code", None) or getattr(getattr(exc, "response", None), "status_code", None)
        return b"", f"이미지를 내려받지 못했습니다({type(exc).__name__}{f' · HTTP {status_}' if status_ else ''})"
    if not raw:
        return b"", "이미지가 비어 있습니다"
    if len(raw) * 4 / 3 > MAX_BASE64_BYTES:
        return b"", "이미지가 너무 큽니다(공급사 상한 base64 9MB)"
    return raw, ""


def _is_rate_limited(code: str, message: str) -> bool:
    """초당 한도에 걸린 응답인가. 코드가 정본이고, 메시지는 보조 표식이다."""
    if str(code or "") in _RATE_CODES:
        return True
    low = str(message or "").lower()
    return any(t in low for t in _RATE_TEXTS)


def _wait_turn() -> None:
    """직전 호출과 **최소 간격**을 띄운다. 잠금을 쥔 채로 잔다 — 그래야 한 번에 하나다."""
    gap = MIN_INTERVAL_SEC - (time.monotonic() - _LAST_CALL[0])
    if gap > 0:
        time.sleep(gap)


def is_configured() -> bool:
    sid, skey = _secret()
    return bool(sid and skey)


#: Y11-M(오너): 한자가 남은 상자를 AI가 두 번 못 고치면 **한자 덩어리만** 텍스트 번역(TextTranslate — 월 500만 자 무료)으로
#   옮겨 끼운다. 이 SDK 패키지엔 그 요청 모델이 없어(이미지 번역만 실림) 공통 클라이언트로 액션 이름을 부른다(ocr_tencent와 같은 방식).
TEXT_ACTION = "TextTranslate"


#: Y11-Q(오너 2026-10-16): TextTranslate 기본 QPS 5 — 실측 10-15 15:38~15:39 UTC 102회 호출이 1초 안 4~13회 몰려
#:   RequestLimitExceeded 28/40. 프로세스 전체에서 호출 간격 ≥ 0.2초(초당 5회), 넘침(RequestLimitExceeded)은 지수 백오프 3회.
TEXT_QPS = 5
TEXT_MAX_CHARS = 2000
_TEXT_LOCK = threading.Lock()
_TEXT_LAST = [0.0]


def _text_slot() -> None:
    """초당 5회 — 마지막 호출에서 0.2초가 지나기 전이면 기다린다(스레드 사이에 공유)."""
    gap = 1.0 / TEXT_QPS
    with _TEXT_LOCK:
        now = time.monotonic()
        wait = _TEXT_LAST[0] + gap - now
        if wait > 0:
            time.sleep(wait)
        _TEXT_LAST[0] = time.monotonic()


def translate_text(text: str, source: str = "zh", target: str = "ko", timeout_sec: int = 8,
                   max_chars: int = 1500, retries: int = 3) -> dict:
    """`{ok, text, why, code, message, attempts}` — 짧은 글 한 토막을 번역. `why` = 공급사 코드(값·키는 안 남긴다),
    `message` = 공급사 설명 원문 앞 200자(InvalidParameterValue가 왜인지 보이게). RequestLimitExceeded는 0.5·1·2초 백오프."""
    text = str(text or "").strip()
    if not text:
        return {"ok": False, "text": "", "why": "빈 글", "code": "", "message": "", "attempts": 0}
    if not is_configured():
        return {"ok": False, "text": "", "why": "텐센트 키 없음", "code": "", "message": "", "attempts": 0}
    attempts, last = 0, {}
    for i in range(int(retries) + 1):
        attempts += 1
        _text_slot()
        try:
            from tencentcloud.common import credential
            from tencentcloud.common.common_client import CommonClient
            from tencentcloud.common.profile.client_profile import ClientProfile
            from tencentcloud.common.profile.http_profile import HttpProfile
            sid, skey = _secret()
            prof = ClientProfile(httpProfile=HttpProfile(endpoint=endpoint(), reqTimeout=int(timeout_sec)))
            cli = CommonClient("tmt", "2018-03-21", credential.Credential(sid, skey), region(), profile=prof)
            try:
                resp = cli.call_json(TEXT_ACTION, {"SourceText": text[:int(max_chars)], "Source": source, "Target": target,
                                                   "ProjectId": 0})
            finally:
                close_client(cli)
            out = str(((resp or {}).get("Response") or {}).get("TargetText") or "").strip()
            logger.info("[텍스트 번역] %s자 → %s자 (시도 %s)", len(text), len(out), attempts)
            return {"ok": bool(out), "text": out, "why": "" if out else "빈 응답", "code": "", "message": "",
                    "attempts": attempts}
        except Exception as exc:                                    # noqa: BLE001
            code = str(getattr(exc, "code", "") or type(exc).__name__)
            msg = str(getattr(exc, "message", "") or "")[:200]
            last = {"ok": False, "text": "", "why": code[:80], "code": code[:80], "message": msg, "attempts": attempts}
            logger.warning("[텍스트 번역] 실패 %s — %s (시도 %s, %s자)", code, msg, attempts, len(text))
            if "RequestLimitExceeded" in code and i < int(retries):
                time.sleep(0.5 * (2 ** i))
                continue
            return last
    return last


def status() -> dict:
    """화면이 「미연결」을 정직하게 그릴 수 있도록 — 왜 못 쓰는지까지."""
    sid, skey = _secret()
    missing = [n for n, v in (("TENCENT_SECRET_ID", sid), ("TENCENT_SECRET_KEY", skey)) if not v]
    try:
        import tencentcloud  # noqa: F401
        sdk = True
    except Exception:
        sdk = False
    if not sdk:
        missing.append("tencentcloud-sdk-python-tmt(미설치)")
    return {
        "vendor": VENDOR, "configured": not missing, "missing": missing,
        "endpoint": endpoint(), "region": region() or "(미설정)",
        "action": ACTION, "target": TARGET_LANG,
    }


# ---------------------------------------------------------------------------
# 호출
# ---------------------------------------------------------------------------

def close_client(cli) -> None:
    """Y15(운영 10-21 밤 — 잡마다 바닥 +8~34MB · 스레드 9→16): SDK 클라이언트는 호출마다 `requests.Session`을 새로 만들고
    닫지 않는다(`client.request.conn._session`). 다 쓴 자리에서 닫는다 — 소켓·버퍼를 GC에 맡기지 않는다. 실패해도 조용히."""
    try:
        sess = getattr(getattr(getattr(cli, "request", None), "conn", None), "_session", None)
        if sess is not None:
            sess.close()
    except Exception:                                               # noqa: BLE001
        pass


def _client(timeout_sec: int):
    from tencentcloud.common import credential
    from tencentcloud.common.profile.client_profile import ClientProfile
    from tencentcloud.common.profile.http_profile import HttpProfile
    from tencentcloud.tmt.v20180321 import tmt_client

    sid, skey = _secret()
    http = HttpProfile(endpoint=endpoint(), reqTimeout=int(timeout_sec))
    prof = ClientProfile(httpProfile=http)
    return tmt_client.TmtClient(credential.Credential(sid, skey), region(), prof)


def _orient_lines(sent: bytes, img_b64: str, lines: list, angle=None) -> dict:
    """Y11-E(오너 2026-10-14): 줄 상자를 **원본 그림 좌표**로 바로잡는다(제자리에서 `lines[].box`를 바꾼다).

    실측: 거꾸로 놓인 책등 글자 사진(VRSUK 갤러리 3)에서 상자가 180° 돌린 그림 기준으로 와, 빈 벽에 그려졌다.
    각도 숫자만 믿지 않고 원본↔번역본 차이로 틀을 고른다(`box_frame.pick`). 확인 못 하면 상자를 비운다(글자는 남김).
    반환 `{box_frame, box_frame_scores, angle_raw}` · 상자가 없으면 `{}`."""
    idx = [i for i, l in enumerate(lines or []) if isinstance(l.get("box"), dict)]
    if not idx or not img_b64 or not sent:
        return {}
    try:
        from src.services import box_frame as BF
        boxes = []
        for i in idx:
            b = lines[i]["box"]
            boxes.append({"x": int(float(b.get("x") or 0)), "y": int(float(b.get("y") or 0)),
                          "w": int(float(b.get("w") or 0)), "h": int(float(b.get("h") or 0)), "i": i})
        boxes = [b for b in boxes if b["w"] > 0 and b["h"] > 0]
        got = BF.pick(sent, base64.b64decode(img_b64), boxes, angle=angle)
    except Exception as exc:                                     # noqa: BLE001 — 확인 실패면 상자를 쓰지 않는다
        logger.warning("[이미지번역] 상자 틀 확인 실패: %s", exc)
        got = {"frame": "unknown", "boxes": [], "scores": {}}
    fixed = {b["i"]: b for b in got.get("boxes") or []}
    for i in idx:
        nb = fixed.get(i)
        lines[i]["box"] = ({"x": nb["x"], "y": nb["y"], "w": nb["w"], "h": nb["h"]} if nb else None)
    if got.get("frame") not in ("identity",):
        logger.info("[이미지번역] 상자 틀 %s(각도 %s) 점수 %s", got.get("frame"), angle, got.get("scores"))
    # Y11-G: 소품 글자 표시 — 사진이 통째 돌아간 틀(180°·90°)이면 전부, 아니면 면적 < 0.5%(+ 기울기·확신은 번역 상자엔 없음)
    from src.services import prop_text as PT
    size = (got.get("scores") or {}).get("size") or [0, 0]
    boxed = [lines[i] for i in idx if lines[i].get("box")]
    for l in boxed:
        l["prop"] = PT.is_prop(l["box"], size, frame=got.get("frame") or "")
    return {"box_frame": got.get("frame") or "unknown", "box_frame_scores": got.get("scores") or {}, "angle_raw": angle,
            "prop_all": bool(boxed) and all(l["prop"] for l in boxed), "prop_n": sum(1 for l in boxed if l["prop"])}


def translate_image(*, url: str = "", data: bytes = b"", mode: int = 0,
                    timeout_sec: Optional[int] = None) -> dict:
    """이미지 1장 → 한국어가 박힌 이미지.

    `url`이나 `data` 중 하나. **URL이면 우리가 내려받아** base64로 보낸다 —
    공급사가 URL 입력을 거절하기 때문이다(F25 실측: 「Data: is required」).

    반환(성공/실패 공통 키): `ok` · `ms` · `vendor` · `action` · `request_bytes`
    성공: `image_b64`(JPG) · `source_lang` · `target_lang` · `source_text` · `target_text`
          · `lines`[{source, target, box}] · `request_id`
    실패: `error_class`(예외 **클래스명 그대로**) · `error_code` · `error_message` · `hint`

    **재시도는 초당 한도에 걸렸을 때 1회뿐이다.** 그 외에는 하지 않는다 —
    장당 과금이라 조용한 재시도는 조용한 청구다. 한도 재시도는 「같은 장을 다시」가 아니라
    「아직 한 번도 못 보낸 장을 순서대로」라서 청구가 늘지 않는다.
    """
    t0 = time.perf_counter()
    out = {"ok": False, "vendor": VENDOR, "action": ACTION, "ms": 0,
           "request_bytes": len(data or b""), "used": "data"}

    if not is_configured():
        out.update({"error_class": "NotConfigured", "error_code": "",
                    "error_message": "공급사 미연결", "hint": "TENCENT_SECRET_ID/KEY 미설정"})
        out["ms"] = int((time.perf_counter() - t0) * 1000)
        return out
    # Y11-D(오너 10-14): 하루 상한은 **보내기 전에** 본다 — 넘었으면 공급사에 안 보내고(과금 0) 세지도 않는다.
    #   실측: 편집기 「번역하고 글자 상자 받기」·갤러리 「번역」 작업이 상한을 안 보고 보내 320 → 321 → 322가 됐다(진짜 호출이라 과금됐다).
    cap_full = _cap_full()
    if cap_full:
        out.update({"error_class": "DailyCapReached", "error_code": "",
                    "error_message": f"오늘 이미지 번역 상한({cap_full[1]}장)에 닿았어요 — 내일 0시(KST) 이후 다시 보내요",
                    "hint": ""})
        out["ms"] = int((time.perf_counter() - t0) * 1000)
        return out
    if not (url or data):
        out.update({"error_class": "ValueError", "error_code": "",
                    "error_message": "이미지가 없습니다(url 또는 data 필요)", "hint": ""})
        out["ms"] = int((time.perf_counter() - t0) * 1000)
        return out

    # F25 ①: URL이 와도 **우리가 내려받는다.** 공급사가 URL 입력을 거절했다(실측).
    if not data:
        data, why = fetch_image(url)
        if why:
            out.update({"error_class": "FetchFailed", "error_code": "",
                        "error_message": why, "hint": "원본 주소가 아직 열려 있는지 확인하세요."})
            out["ms"] = int((time.perf_counter() - t0) * 1000)
            return out
        out["request_bytes"] = len(data)

    # Y11-B(오너 2026-10-14): **모든** 입력이 Y9 정규화를 지난다(webp·gif → JPEG · 긴 변 ≤ 4096 · ≤ 4MB).
    #   실측: 갤러리 「번역」 작업(`image_translate_job`)은 주소를 그대로 받아 보내 대표사진 picasso.jpg가
    #   `InvalidParameterValue.Data`로 거절됐다 — 정규화는 상세 큐 경로에만 있었다. 이제 공급사 앞 한 곳에서 한다.
    #   이미 한도 안의 JPEG·PNG는 그대로(다시 굽지 않음). 줄 상자 좌표는 **보낸 그림** 기준 → `sent_size`.
    try:
        from src.services.detail_image_plan import prepare_for_tencent
        norm, info = prepare_for_tencent(data, url=url or "")   # Y13-B: 디코드 상한 → Cloudinary 축소 사본
    except Exception as exc:                                   # noqa: BLE001
        norm, info = None, {"note": f"정규화 실패({type(exc).__name__})"}
    if norm is None and str(info.get("fmt") or "") in ("WEBP", "GIF"):
        # 공급사가 받지 않는 형식인데 바꾸지도 못했다 — 보내 봐야 `InvalidParameterValue.Data`다(보내지 않는다).
        out.update({"error_class": "ConvertFailed", "error_code": "",
                    "error_message": f"텐센트 입력으로 바꾸지 못했어요 — {info.get('note') or '사유 불명'}",
                    "hint": "사진 형식·크기를 확인하세요."})
        out["ms"] = int((time.perf_counter() - t0) * 1000)
        return out
    if norm is None and str(info.get("fmt") or "") in ("JPEG", "PNG") and not info.get("w") \
            and not str(info.get("note") or "").startswith("너무 작은"):
        norm = data                                            # 머리를 못 읽은 JPEG·PNG — 예전처럼 그대로(거절되면 아래에서 다시 구워 1회)
    if norm is None:
        # Y13-A(오너 2026-10-18 피샹리 InvalidParameterValue.Data): 예전엔 못 바꾼 장(형식 미상·한도 넘는 PNG·1px 스페이서)을
        #   그대로 보내 공급사가 `Data 无效`로 거절했다(과금 위험 + 사유가 공급사 문구뿐). 이제 보내지 않고 우리 사유를 남긴다.
        out.update({"error_class": "ConvertFailed", "error_code": "",
                    "error_message": f"텐센트 입력으로 바꾸지 못했어요 — {info.get('note') or '사유 불명'}",
                    "hint": "사진 형식·크기를 확인하세요."})
        out["input"] = {k: info.get(k) for k in ("fmt", "w", "h")}
        out["ms"] = int((time.perf_counter() - t0) * 1000)
        return out
    if norm is not data:
        out["converted"] = str(info.get("note") or "")
    data = norm
    out["request_bytes"] = len(data)
    if info.get("w") and info.get("h"):
        try:
            from PIL import Image
            import io as _io
            with Image.open(_io.BytesIO(data)) as _im:      # 헤더만 — 상자 좌표 공간(보낸 그림 크기)
                out["sent_size"] = [int(_im.size[0]), int(_im.size[1])]
        except Exception:                                    # noqa: BLE001
            pass

    called = [False]
    cli = None
    try:
        from tencentcloud.tmt.v20180321 import models
        req = models.ImageTranslateLLMRequest()
        # 요청 모델에 `Source`가 없다 — 자동 감지다(위 독스트링).
        #   `Url`도 보내지 않는다 — 보내면 「Data: is required」로 거절당한다(실측).
        payload = {"Target": TARGET_LANG, "Mode": int(mode),
                   "Data": base64.b64encode(data).decode("ascii")}
        req.from_json_string(__import__("json").dumps(payload))

        # F25 ②: 한도가 **계정 단위 초당 1회**다 → 프로세스 전역으로 하나씩 내보낸다.
        #   한도에 걸리면 **딱 한 번만** 쉬었다 다시 보낸다(그 외 재시도는 여전히 0 —
        #   장당 과금이라 조용한 재시도는 조용한 청구다).
        cli = _client(timeout_sec or DEFAULT_TIMEOUT_SEC)
        # F25b: **서버 전역** 차례표를 먼저 선다(워커가 둘이라 프로세스 잠금만으론 부족).
        #   기다림은 잠금 **밖**이다 — DB 연결을 붙잡은 채 자지 않는다.
        from src.services import rate_slot
        turn = rate_slot.wait_turn(RATE_KEY, MIN_INTERVAL_SEC)
        out["rate_scope"] = turn.get("backend", "")
        if turn.get("too_long"):
            out.update({"error_class": "RateQueueTooLong", "error_code": "",
                        "error_message": "지금은 번역 줄이 깁니다. 잠시 후 다시 시도해 주세요.",
                        "hint": f"앞에 {turn.get('wait', 0):.0f}초치가 밀려 있습니다."})
            out["ms"] = int((time.perf_counter() - t0) * 1000)
            return out
        # Z8: 이 잠금은 공급사 호출(장당 최대 20s)을 쥔다 — 5초 넘게 못 잡으면 기다리지 않고 「지금 줄이 깁니다」(gate_busy).
        from src.utils.locks import try_lock
        from src.utils.http_timeouts import allow as _http_allow
        with try_lock(_GATE, code="gate_busy", what="이미지 번역 공급사 호출 차례") as _got, \
                _http_allow(read=max(15, int(timeout_sec or DEFAULT_TIMEOUT_SEC)), why="텐센트 이미지 번역(장당)"):
            if not _got:
                out.update({"error_class": "GateBusy", "error_code": "gate_busy",
                            "error_message": "지금은 번역 줄이 깁니다. 잠시 후 다시 시도해 주세요.",
                            "hint": "앞 장의 번역이 아직 끝나지 않았어요(5초 넘게 대기)."})
                out["ms"] = int((time.perf_counter() - t0) * 1000)
                return out
            _wait_turn()
            called[0] = True                                  # Y11-C: 공급사에 실제로 보냈다(성공·글자 없음·거절 모두 1회)
            try:
                resp = cli.ImageTranslateLLM(req)
            except Exception as first:
                code = getattr(first, "code", "") or ""
                msg = getattr(first, "message", "") or str(first)
                if code == "InvalidParameterValue.Data" and not out.get("converted"):
                    # Y13-A: 그대로 보낸 JPEG·PNG를 공급사가 거절 — JPEG로 다시 구워(≤4096px · ≤4MB) 딱 한 번만 다시 보낸다
                    from src.services.detail_image_plan import prepare_for_tencent as _prep
                    again, ainfo = _prep(data, force=True)
                    if again is None:
                        _LAST_CALL[0] = time.monotonic()
                        raise
                    out["data_retried"] = str(ainfo.get("note") or "JPEG로 다시 구움")
                    out["converted"] = out["data_retried"]
                    data = again
                    out["request_bytes"] = len(data)
                    payload["Data"] = base64.b64encode(data).decode("ascii")
                    req.from_json_string(__import__("json").dumps(payload))
                    _LAST_CALL[0] = time.monotonic()
                    _wait_turn()
                    resp = cli.ImageTranslateLLM(req)
                    first = None
                elif not _is_rate_limited(code, msg):
                    _LAST_CALL[0] = time.monotonic()
                    raise
                if first is not None:
                    logger.info("[이미지번역] 초당 한도 — %.0f초 쉬고 1회 재시도", RATE_RETRY_WAIT_SEC)
                    out["rate_retried"] = True
                    time.sleep(RATE_RETRY_WAIT_SEC)
                    resp = cli.ImageTranslateLLM(req)
            _LAST_CALL[0] = time.monotonic()

        lines = []
        for d in (getattr(resp, "TransDetails", None) or []):
            box = getattr(d, "BoundingBox", None)
            lines.append({
                "source": getattr(d, "SourceLineText", "") or "",
                "target": getattr(d, "TargetLineText", "") or "",
                "box": ({"x": getattr(box, "X", None), "y": getattr(box, "Y", None),
                         "w": getattr(box, "Width", None), "h": getattr(box, "Height", None)}
                        if box is not None else None),
                # F33: SDK 모델에 실재하는 필드다(`TransDetail.LineHeight`·`LinesCount` —
                #   `tencentcloud.tmt.v20180321.models` 원문 확인, 추측 아님).
                #   **C 축을 이걸로 판정하지는 않는다** — 박스는 「段落文本框位置」,
                #   곧 **원문** 문단의 자리이지 번역문이 그려진 자리가 아니다. 참고 수치다.
                "line_height": getattr(d, "LineHeight", None),
                "lines_count": getattr(d, "LinesCount", None),
            })
        img_b64 = getattr(resp, "Data", "") or ""
        frame = _orient_lines(data, img_b64, lines, getattr(resp, "Angle", None))
        if frame:
            out.update(frame)
        out.update({
            "ok": bool(img_b64),
            "image_b64": img_b64,
            "image_bytes": len(img_b64),
            "source_lang": getattr(resp, "Source", "") or "",
            "target_lang": getattr(resp, "Target", "") or "",
            "source_text": getattr(resp, "SourceText", "") or "",
            "target_text": getattr(resp, "TargetText", "") or "",
            "lines": lines,
            "angle": getattr(resp, "Angle", None),
            "request_id": getattr(resp, "RequestId", "") or "",
        })
        if not img_b64:
            # 200인데 이미지가 비었다 — 성공이라 부르지 않는다(가짜 성공 0).
            out.update({"error_class": "EmptyImage", "error_code": "",
                        "error_message": "응답에 번역 이미지가 없습니다", "hint": ""})
    except Exception as exc:
        code = str(getattr(exc, "code", "") or "")
        out.update({
            "error_class": type(exc).__name__,          # 예외 **클래스명 그대로**(발명 0)
            "error_code": code,
            "error_message": str(getattr(exc, "message", "") or exc)[:400],
            "request_id": str(getattr(exc, "requestId", "") or ""),
            "hint": ERROR_HINTS.get(code, ""),
        })
        logger.warning("[이미지번역] 실패 %s code=%s", type(exc).__name__, code or "-")
    finally:
        close_client(cli)                                         # Y15: 호출마다 새 Session — 다 쓰면 닫는다

    if called[0]:
        out["today"] = _count_call()
    out["ms"] = int((time.perf_counter() - t0) * 1000)
    _remember(out)
    return out


def _cap_full():
    """오늘 텐센트 호출이 하루 상한 이상이면 `(today, cap)` · 아니면 None. 못 읽으면 None(번역을 막지 않는다 — 큐가 한 번 더 본다)."""
    try:
        from src.services import image_translate_auto as _ita
        cap = _ita.daily_cap()
        today = int(_ita._q().day_count(_ita._day_key()) or 0)
        return (today, cap) if cap > 0 and today >= cap else None
    except Exception:                                            # noqa: BLE001
        return None


def _count_call():
    """Y11-C(오너 2026-10-14): 「오늘 n/상한」 = 텐센트에 **실제로 보낸** 수. `PictureWithoutText`도 과금이라 1회로 센다.
    큐·갤러리 「번역」·편집기 「번역하고 글자 상자 받기」·관리자 진단이 모두 이 한 곳을 지난다. 못 세면 None(번역은 그대로)."""
    try:
        from src.services import image_translate_auto as _ita
        return _ita._q().take_start(_ita._day_key(), 10 ** 9)[1]
    except Exception as exc:                                     # noqa: BLE001
        logger.debug("[이미지번역] 오늘 호출 수 기록 실패: %s", exc)
        return None


# ---------------------------------------------------------------------------
# M5 후속(오너 2026-10-07, 실사용 1호): 실패를 숨기지 않는다 — 사유 코드 · 최근 10회
# ---------------------------------------------------------------------------
#: 계정이 연체로 정지돼 있었는데 카드엔 아무 표시가 없었다. 화면·진단이 같은 분류를 쓴다.
FAILURE_LABELS = {
    "tencent_auth": "텐센트 인증 실패(키·권한)",
    "tencent_balance": "텐센트 잔액·연체(계정 정지)",
    "tencent_qps": "텐센트 초당 한도",
    "breaker_open": "번역 큐 멈춤(실패 누적 차단기)",
    "cap_reached": "오늘 번역 상한 도달",
    "tencent_image": "원본 사진을 읽지 못함",
    "tencent_other": "번역 실패",
}
_BALANCE_WORDS = ("Arrears", "Overdue", "InsufficientBalance", "欠费", "余额不足", "ServiceIsolate", "NoFreeAmount",
                  "StopUsing", "UserNotRegistered")
_IMAGE_CODES = ("FailedOperation.DecodeErr", "FailedOperation.DownloadErr")
RECENT_KEY = "tencent:recent_calls"


def failure_code(error_class: str = "", error_code: str = "", message: str = "") -> str:
    """실패 한 건 → 사유 코드. 응답 원문(코드·메시지) 문자열로만 판정한다 — 지어내지 않는다."""
    cls, code, msg = str(error_class or ""), str(error_code or ""), str(message or "")
    text = f"{cls} {code} {msg}"
    if code.startswith("AuthFailure") or "AuthFailure" in text or cls == "NotConfigured":
        return "tencent_auth"
    if code in _IMAGE_CODES or cls in ("FetchFailed", "EmptyImage"):
        return "tencent_image"
    if any(w in text for w in _BALANCE_WORDS) or code.startswith("FailedOperation."):
        return "tencent_balance"
    if cls == "RateQueueTooLong" or code in ("LimitExceeded", "RequestLimitExceeded") or _is_rate_limited(code, msg):
        return "tencent_qps"
    return "tencent_other"


def _remember(out: dict) -> None:
    """공급사에 실제로 가려던 호출(미연결·입력 오류 제외) 최근 10회 — 진단 표. 키·이미지는 남기지 않는다."""
    if out.get("error_class") in ("NotConfigured", "ValueError"):
        return
    try:
        from src.db import image_translate_queue_pg as q
        rows = list((q.state_get(RECENT_KEY) or {}).get("rows") or [])
        rows.insert(0, {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "ok": bool(out.get("ok")),
                        "class": str(out.get("error_class") or ""), "code": str(out.get("error_code") or ""),
                        "message": str(out.get("error_message") or "")[:200], "ms": int(out.get("ms") or 0),
                        "kind": "" if out.get("ok") else failure_code(out.get("error_class"), out.get("error_code"),
                                                                     out.get("error_message"))})
        q.state_set(RECENT_KEY, {"rows": rows[:10]})
    except Exception as exc:                                     # noqa: BLE001 — 기록 실패가 번역을 막지 않는다
        logger.debug("[이미지번역] 최근 호출 기록 실패: %s", exc)


def recent_calls() -> list:
    try:
        from src.db import image_translate_queue_pg as q
        return list((q.state_get(RECENT_KEY) or {}).get("rows") or [])
    except Exception:
        return []
