"""Y7(오너 2026-10-04) — 「쿠팡 노출」 대표 사진 자동 판정. 쿠팡 검색 카드에 실제로 뜰 장(= 등록이 보낼 첫 장)을 잰다.

판정 줄(전부 **재서** 낸다 — 못 재면 「판정 못 함」, 통과로 치지 않고 보류도 하지 않는다):
- 정사각인가 — 아니면 쿠팡 검색 카드는 **가운데를 잘라** 보여 준다(미리보기도 그렇게 자른다).
- 긴 변 < 500px — 「반려 예상 — 500px 미만」(사전검증 보류).
- 글자·워터마크 — 텐센트 OCR API(Z7: 로컬 RapidOCR 제거)가 두 글자 이상 읽으면 「텍스트 있음 — 반려 가능」(사전검증 보류).
  OCR 호출이 실패하면 「글자 판정 못 함」(사유코드 `ocr_unavailable`) — 보류하지 않고 결과도 캐시하지 않는다(다음에 다시 잰다).
- 흰 배경 비율 — 가장자리 띠(사방 6%)에서 흰색(RGB 모두 240 이상)인 화소의 비율. 보류하지 않고 숫자만 보인다.

`COUPANG_IMAGE_CHECK=0`이면 끈다(사전검증 보류도 안 건다 — 테스트 기본값).
"""
from __future__ import annotations

import io
import logging
import os
import re
import threading
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

MIN_LONG_SIDE = 500
SQUARE_TOL = 0.02            # 가로세로 차가 긴 변의 2% 이내면 정사각
WHITE_MIN = 240
BORDER_FRAC = 0.06
_CACHE: "OrderedDict[str, dict]" = OrderedDict()
_LOCK = threading.Lock()
_CACHE_MAX = 256
_INTERNAL = re.compile(r"^/seller/collect/image-ko/([A-Za-z0-9_-]+)/(\d+)(?:\?kind=(detail|gallery))?")


def enabled() -> bool:
    return str(os.getenv("COUPANG_IMAGE_CHECK", "1")).strip() != "0"


# Z7(2026-10-08): OCR은 텐센트 API — 로컬 모델 메모리는 사라졌지만 동시 호출 수는 그대로 1로 묶는다(공급사 QPS·비용).
# Y6-C B(오너 2026-10-07): 쿠팡 노출 미리보기 502. OCR(RapidOCR)이 원본 해상도 그대로 요청 안에서 돌았다 —
#   로컬 4코어 실측 800px 0.8초 · 1920px 4.5초, Render 작은 CPU에선 몇 배. 미리보기·사전검증·이미지 번역 사전판정이
#   한꺼번에 OCR을 돌리면 워커가 gunicorn 120초를 넘겨 죽고 프록시가 502 HTML을 준다. → OCR은 프로세스당 동시 1개,
#   미리보기는 요청 밖(백그라운드)에서 재고 화면은 3초마다 묻는다.
_OCR_SEM = threading.BoundedSemaphore(max(1, int(os.getenv("COUPANG_IMAGE_CHECK_CONCURRENCY", "1") or 1)))


def _read_text(raw: bytes):
    """OCR은 프로세스당 동시 1개 — Z8: 줄이 5초 넘게 밀리면 기다리지 않고 「판정 못 함」(ocr_busy, 막지 않음)."""
    from src.services import image_text_precheck as P
    from src.utils.locks import try_lock
    with try_lock(_OCR_SEM, code="ocr_busy", what="대표 사진 글자 판정(OCR 동시 1개)") as got:
        if not got:
            return None, ""
        return P.all_text(raw)


_FACE = {"c": None}


def _faces(img) -> int:
    """오너 11-25 ②: 사람이 나온 사진인가 — OpenCV 얼굴 검출(줄인 사진에서 · 정면 얼굴). 못 재면 0(막지 않음)."""
    try:
        import cv2
        import numpy as np
        if _FACE["c"] is None:
            _FACE["c"] = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        g = cv2.cvtColor(np.asarray(img.convert("RGB")), cv2.COLOR_RGB2GRAY)
        side = max(g.shape[:2])
        found = _FACE["c"].detectMultiScale(g, scaleFactor=1.1, minNeighbors=6, minSize=(max(20, side // 12), max(20, side // 12)))
        return int(len(found))
    except Exception:                                              # noqa: BLE001
        return 0


def check_bytes(raw: bytes) -> Dict[str, Any]:
    """`{state, w, h, square, long_side, small, white_pct, text, seen, flags[]}` — state: ok|unknown."""
    # Z10-B(오너 2026-10-11 02:24 — 사전검증 3초 사이 +261MB): 예전엔 `draft`(JPEG 전용) 뒤 `load`·`convert("RGB")`를
    #   **원본 크기에서** 했다 — 1번 장이 PNG면 원본 화소(RGBA)를 다 풀고 RGB 사본을 한 벌 더 만들었다(이 스레드는
    #   `cpx-check` — 쿠팡이 같이 골라진 사전검증이 시작될 때 뜬다). 이제 크기는 머리말에서, 화소는 줄여서(한 장씩) 푼다.
    #   서버가 풀면 안 되는 큰 PNG는 흰 배경을 재지 않는다(크기·글자 판정은 그대로 — 막지 않음).
    from src.collectors.image_norm import image_head, open_small
    fmt, w, h = image_head(raw)
    if not (w and h):
        return {"state": "unknown", "why": "이미지를 열지 못했어요(형식 미상)", "flags": []}
    long_side = max(w, h)
    square = abs(w - h) <= SQUARE_TOL * long_side
    small, _f, _w, _h, decode_why = open_small(raw, max(1, long_side // 4) if long_side > 400 else long_side)
    white_pct = None
    faces = 0
    if small is not None:
        sw, sh = small.size
        sbw, sbh = max(1, int(sw * BORDER_FRAC)), max(1, int(sh * BORDER_FRAC))
        px = small.load()
        total = white = 0
        for y in range(sh):
            for x in range(sw):
                if sbw <= x < sw - sbw and sbh <= y < sh - sbh:
                    continue
                r, g, b = px[x, y]
                total += 1
                white += r >= WHITE_MIN and g >= WHITE_MIN and b >= WHITE_MIN
        white_pct = round(white / total * 100) if total else 0
        faces = _faces(small)
        small.close()
        del px
    text, seen = _read_text(raw)
    flags = []
    if long_side < MIN_LONG_SIDE:
        flags.append({"key": "small", "hold": True, "line": f"반려 예상 — 500px 미만(긴 변 {long_side}px)"})
    geom = _text_geometry(raw, w, h) if text else {}
    exempt_flag = _text_flag(text, seen, geom.get("all") or {})        # Y11-G: 소품 규칙을 끈 상품(책·포스터)에서 쓸 줄
    if text and geom.get("prop_only"):
        # Y11-G(오너): 소품(책등·책 표지·포장) 글자뿐이면 글자가 아니다 — 「텍스트 있음」「소품 글자(작음)」 둘 다 안 띄운다(줄 자체가 없다)
        pass
    elif text and geom.get("minor"):
        # Y11-D: 소품(책등 등)의 작고 흐린 글자 — 차단이 아니라 주의. 지우려면 사진 편집(지우면 주소가 바뀌어 바로 다시 잰다).
        flags.append({"key": "text_small", "hold": False,
                      "line": f"소품 글자(작음) — 지우려면 사진 편집(읽은 글자 「{seen}」 · 면적 {geom['area_pct']}%)"})
    elif text:
        flags.append({"key": "text", "hold": True, "line": f"텍스트 있음 — 반려 가능(읽은 글자 「{seen}」)"})
    ocr_why = ""
    if text is None:
        from src.services.image_text_precheck import last_unavailable
        ocr_why = last_unavailable() or "텐센트 OCR 실패"
        flags.append({"key": "ocr_unavailable", "code": "ocr_unavailable", "hold": False,
                      "line": f"글자 판정 못 함({ocr_why}) — 등록은 막지 않아요"})
    if faces:
        # 오너 11-25 ②: 보류는 아니다 — 대표 자동 고르기·대표 제안이 제품 단독 컷을 먼저 고르는 재료
        flags.append({"key": "person", "hold": False, "line": "사람이 나온 사진 — 대표는 제품 단독 컷이 좋아요"})
    if not square:
        flags.append({"key": "not_square", "hold": False,
                      "line": f"정사각 아님({w}×{h}) — 쿠팡 검색 카드엔 가운데를 잘라 보여요"})
    return {"state": "ok", "w": w, "h": h, "square": square, "long_side": long_side,
            "small": long_side < MIN_LONG_SIDE, "white_pct": white_pct, "decode_why": decode_why, "person": bool(faces),
            "text": (False if (text and geom.get("prop_only")) else text), "seen": seen, "flags": flags,
            "ocr": "unavailable" if text is None else "ok", "ocr_why": ocr_why,
            "text_geometry": {k: v for k, v in geom.items() if k != "all"},
            "prop_only": bool(text and geom.get("prop_only")), "prop_n": int(geom.get("prop_n") or 0),
            "exempt_flag": exempt_flag if (text and geom.get("prop_only")) else None}


def _text_flag(text, seen: str, geom: dict) -> Optional[Dict[str, Any]]:
    """글자 줄 하나 — Y11-D 규칙(작고 흐리면 「소품 글자(작음)」 주의, 아니면 「반려 가능」)."""
    if not text:
        return None
    if geom.get("minor"):
        return {"key": "text_small", "hold": False,
                "line": f"소품 글자(작음) — 지우려면 사진 편집(읽은 글자 「{seen}」 · 면적 {geom['area_pct']}%)"}
    return {"key": "text", "hold": True, "line": f"텍스트 있음 — 반려 가능(읽은 글자 「{seen}」)"}


def apply_exempt(res: Dict[str, Any], exempt: bool) -> Dict[str, Any]:
    """Y11-G 반례 — 상품이 곧 글자(책·포스터·간판·문구)면 소품 규칙을 끈다: 소품으로 지운 글자 줄을 되살린다."""
    if not exempt or not (res or {}).get("prop_only") or not res.get("exempt_flag"):
        return res
    out = dict(res, prop_only=False, text=True, flags=list(res.get("flags") or []) + [res["exempt_flag"]])
    return out


#: Y11-D(오너 2026-10-14) — 「소품 글자(작음)」 기준: 글자 상자 총면적이 사진의 0.5% 미만 **이고** OCR 확신이 낮을 때만.
MINOR_AREA = float(os.getenv("COUPANG_TEXT_MINOR_AREA", "0.005") or 0.005)
MINOR_CONF = float(os.getenv("COUPANG_TEXT_MINOR_CONF", "85") or 85)
_ALNUM_RUN = re.compile(r"[A-Za-z0-9]{3,}")


def _known_words() -> set:
    """반례 예외 — 상품 사진·워터마크 낱말 + 쿠팡 브랜드 목록(소문자)."""
    import json as _json
    base = os.path.join(os.path.dirname(os.path.dirname(__file__)), "uploaders")
    out = set()
    try:
        with open(os.path.join(base, "photo_text_words.json"), encoding="utf-8") as f:
            out |= {str(w).lower() for w in (_json.load(f).get("words") or [])}
    except Exception:                                            # noqa: BLE001
        pass
    try:
        with open(os.path.join(base, "coupang_brands.json"), encoding="utf-8") as f:
            for b in (_json.load(f).get("brands") or []):
                for tok in _ALNUM_RUN.findall(str(b if isinstance(b, str) else (b or {}).get("name") or "")):
                    out.add(tok.lower())
    except Exception:                                            # noqa: BLE001
        pass
    return out


def real_word_hit(text: str) -> str:
    """상자 글자 안에 「진짜 낱말」이 있나 — 영숫자 3자 이상 낱말이 목록에 있거나, 상표(risk_tokens)에 걸리면 그 낱말. 없으면 ""."""
    t = str(text or "")
    words = _known_words()
    for run in _ALNUM_RUN.findall(t):
        if run.lower() in words:
            return run
    try:
        from src.services import risk_gate as _rg
        for e in _rg._trademark_entries():
            if _rg._find(t, e.get("names") or [], bool(e.get("case"))):
                return str((e.get("names") or [""])[0])
    except Exception:                                            # noqa: BLE001
        pass
    return ""


def _text_geometry(raw: bytes, w: int, h: int) -> Dict[str, Any]:
    """글자 상자 면적·확신 — `{area_pct, conf, minor, word}`. 상자를 못 읽으면 `{}`(= 예전처럼 「반려 가능」, 내리지 않는다).
    작은 워터마크·로고는 진짜 반려 사유라, **진짜 낱말·상표**가 있으면 면적과 상관없이 내리지 않는다(오너 반례)."""
    try:
        from src.services import ocr_tencent as O
        from src.utils.locks import try_lock
        with try_lock(_OCR_SEM, code="ocr_busy", what="대표 사진 글자 상자(OCR 동시 1개)") as got:
            if not got:
                return {}
            got_boxes = O.read_boxes(raw)
    except Exception:                                            # noqa: BLE001
        return {}
    boxes = got_boxes.get("boxes") or [] if got_boxes.get("ok") else []
    W, H = (got_boxes.get("size") or [w, h])[:2] if got_boxes.get("ok") else (w, h)
    if not boxes or not (W and H):
        return {}
    # Y11-G: 상자마다 소품 판정(면적 < 0.5% 그리고 기울기 ≥ 20°·확신 < 70) · 사진이 통째 돌아갔으면(OCR 각도 ±45° 밖) 전부 소품
    from src.services import prop_text as PT
    ang = float(got_boxes.get("angle") or 0.0)
    frame = "rot180" if abs(ang) > 135 else ("rot90a" if abs(ang) > 45 else "")
    PT.mark(boxes, [W, H], frame=frame)
    real, prop = PT.split(boxes)

    def _geom(bs):
        area = sum(max(0, b.get("w", 0)) * max(0, b.get("h", 0)) for b in bs) / float(W * H)
        confs = [float(b.get("conf")) for b in bs if b.get("conf") is not None]
        conf = round(sum(confs) / len(confs), 1) if confs else 100.0
        word = real_word_hit(" ".join(str(b.get("src") or "") for b in bs))
        return {"area_pct": round(area * 100, 2), "conf": conf, "minor": area < MINOR_AREA and conf < MINOR_CONF and not word,
                "word": word, "boxes": len(bs)}
    out = _geom(real) if real else {"area_pct": 0.0, "conf": 100.0, "minor": False, "word": "", "boxes": 0}
    out.update(prop_n=len(prop), prop_only=not real, prop_text=" ".join(str(b.get("src") or "") for b in prop)[:200],
               all=_geom(boxes))
    return out


def _bytes_for(url: str) -> tuple:
    """`(bytes, 사유)` — 우리 번역본 주소는 저장소에서, 그 밖은 내려받는다."""
    m = _INTERNAL.match(str(url or ""))
    if m:
        from src.services.image_translate_store import read_translated
        raw = read_translated(m.group(1), int(m.group(2)), kind=m.group(3) or "gallery")
        return (raw, "") if raw else (b"", "번역본 바이트가 없어요")
    from src.collectors.image_norm import abs_image_url
    url = abs_image_url(url)                                       # Y13-A: `//cdn…`도 받는다
    if not str(url or "").startswith(("http://", "https://")):
        return b"", "읽을 수 없는 주소예요"
    from src.services.image_translate_tencent import fetch_image
    return fetch_image(url)


def check_url(url: str) -> Dict[str, Any]:
    """주소 하나 판정(프로세스 캐시 256장). 꺼져 있거나 못 읽으면 state=unknown + why."""
    if not enabled():
        return {"state": "unknown", "why": "판정 꺼짐(COUPANG_IMAGE_CHECK=0)", "flags": []}
    key = str(url or "")
    with _LOCK:
        if key in _CACHE:
            _CACHE.move_to_end(key)
            return _CACHE[key]
    raw, why = _bytes_for(key)
    res = check_bytes(raw) if raw else {"state": "unknown", "why": why or "이미지를 읽지 못했어요", "flags": []}
    if res.get("state") == "ok" and res.get("ocr") != "unavailable":       # Z7: 판정 못 한 결과는 굳히지 않는다
        with _LOCK:
            _CACHE[key] = res
            while len(_CACHE) > _CACHE_MAX:
                _CACHE.popitem(last=False)
    return res


def reset_cache() -> None:
    with _LOCK:
        _CACHE.clear()
        _FAIL.clear()
        _RUNNING.clear()


# ── 요청 밖에서 재기(미리보기) ─────────────────────────────────────────────────
_FAIL: Dict[str, dict] = {}          # 주소 → 못 잰 결과(사유) — 5분 동안 같은 사유를 돌려준다(폴링이 사유를 받게)
_RUNNING: Dict[str, float] = {}      # 주소 → 시작 시각
_FAIL_TTL = 300.0


def cached(url: str) -> Optional[dict]:
    """잰 결과가 있으면(성공 캐시 또는 5분 안 실패) 그것, 없으면 None."""
    import time as _t
    key = str(url or "")
    with _LOCK:
        if key in _CACHE:
            return _CACHE[key]
        f = _FAIL.get(key)
        if f and _t.time() - f.get("_at", 0) < _FAIL_TTL:
            return {k: v for k, v in f.items() if k != "_at"}
    return None


def _bg(url: str) -> None:
    import time as _t
    try:
        res = check_url(url)
    except Exception as exc:                                  # noqa: BLE001 — 백그라운드는 죽지 않는다
        res = {"state": "unknown", "why": f"판정 실패 {type(exc).__name__}: {str(exc)[:120]}", "flags": []}
    with _LOCK:
        if res.get("state") == "ok" and res.get("ocr") != "unavailable":
            _CACHE[url] = res
            _CACHE.move_to_end(url)
            while len(_CACHE) > _CACHE_MAX:
                _CACHE.popitem(last=False)
        else:
            _FAIL[url] = dict(res, _at=_t.time())
        _RUNNING.pop(url, None)


def start_check(url: str) -> dict:
    """미리보기용 — 결과가 있으면 그대로, 없으면 백그라운드로 재기 시작하고 `{state: pending}`(요청은 기다리지 않는다)."""
    import time as _t
    if not enabled():
        return {"state": "unknown", "why": "판정 꺼짐(COUPANG_IMAGE_CHECK=0)", "flags": []}
    key = str(url or "")
    if not key:
        return {"state": "unknown", "why": "이미지 0장", "flags": []}
    hit = cached(key)
    if hit is not None:
        return hit
    with _LOCK:
        started = _RUNNING.get(key)
        if not started:
            _RUNNING[key] = _t.time()
            threading.Thread(target=_bg, args=(key,), daemon=True, name="cpx-check").start()
    return {"state": "pending", "why": "대표 사진을 재는 중", "flags": [],
            "since": round(_t.time() - (started or _RUNNING.get(key) or _t.time()), 1)}


def _coupang_imgs(pd: dict) -> list:
    """쿠팡이 보낼 목록 — 순찰 148 H-rep 대표 정리본이 있으면 첫 장만 그것(등록 `_payload_for_market_core`와 같은 함수)."""
    try:
        from src.services.rep_auto_clean import coupang_rep_images
        return coupang_rep_images(pd)
    except Exception:                                              # noqa: BLE001
        return [u for u in (pd.get("images_effective") or pd.get("images") or []) if isinstance(u, str) and u.strip()]


def rep_url(pd: dict, market: str) -> str:
    """판정 대상 대표 장(등록이 보낼 첫 장) — 쿠팡 아님·꺼짐·이미지 0장·「그래도 등록」이면 ''."""
    if not str(market or "").startswith("coupang") or not enabled():
        return ""
    imgs = _coupang_imgs(pd)
    if not imgs:
        return ""
    ov = pd.get("rep_image_override") or {}
    if isinstance(ov, dict) and ov.get("url") == imgs[0]:
        return ""
    return imgs[0]


def kick(pd: dict, market: str) -> None:
    """Z9 — 사전검증용: 결과가 없으면 백그라운드로 재기 시작만 한다(기다리지 않음)."""
    rep = rep_url(pd, market)
    if rep and cached(rep) is None:
        start_check(rep)


def rep_pending(pd: dict, market: str) -> bool:
    """대표 장 판정이 아직 안 끝났나(재 둔 결과도, 5분 안 실패 기록도 없음)."""
    rep = rep_url(pd, market)
    return bool(rep) and cached(rep) is None


def wait_done(urls, until_ts: float, step: float = 0.5) -> bool:
    """주어진 장들의 판정이 끝날 때까지(또는 `until_ts`까지) 기다린다 — 잡 스레드 전용(요청 스레드에서 부르지 않는다)."""
    import time as _t
    keys = [str(u) for u in urls if u]
    while _t.time() < until_ts:
        if all(cached(k) is not None for k in keys):
            return True
        _t.sleep(step)
    return all(cached(k) is not None for k in keys)


def hold(pd: dict, market: str, cached_only: bool = False) -> Optional[Dict[str, str]]:
    """쿠팡 사전검증 보류 줄(없으면 None) — 대표 사진(등록이 보낼 첫 장)이 500px 미만이거나 글자가 박혔을 때.

    「그래도 등록」(`rep_image_override.url`이 지금 대표 장과 같을 때)이면 보류하지 않는다 — 대표 장을 바꾸면 다시 잰다.
    """
    if not str(market or "").startswith("coupang") or not enabled():
        return None
    imgs = _coupang_imgs(pd)
    if not imgs:
        return None
    rep = imgs[0]
    ov = pd.get("rep_image_override") or {}
    if isinstance(ov, dict) and ov.get("url") == rep:
        return None
    try:
        # 미리보기는 요청 안에서 재지 않는다(cached_only) — 아직 안 쟀으면 보류 줄은 결과가 오면 그린다.
        res = (cached(rep) or {}) if cached_only else check_url(rep)
        from src.services import prop_text as _pt
        res = apply_exempt(res, _pt.exempt(pd, title=str(pd.get("title_ko") or pd.get("title") or "")))   # Y11-G 반례
    except Exception as exc:                                  # noqa: BLE001 — 판정 실패는 보류 사유가 아니다
        logger.warning("[쿠팡 대표 사진] 판정 실패(보류 안 함): %s", exc)
        return None
    bad = [f for f in res.get("flags") or [] if f.get("hold")]
    if not bad:
        return None
    return {"short": "대표 사진 " + "·".join("500px 미만" if f["key"] == "small" else "텍스트 있음" for f in bad),
            "fix": "rep_image",
            "line": "쿠팡 대표 사진: " + " · ".join(f["line"] for f in bad)
                    + " — 「쿠팡 노출」 탭에서 다른 장을 대표로 고르거나 「그래도 등록」"}


# ── 순찰 123(오너 2026-10-26 「제품 하나하나 다 수정해 나가야 하냐」): 대표 사진 글자 → 사람에게 묻지 않고 **글자 없는 갤러리 장을 자동으로 대표로** ──

AUTO_REP_MAX_CANDIDATES = 5


def auto_rep_pick(extra: dict, *, images_effective=None, by: str = "auto") -> dict:
    """지금 대표(나갈 첫 장)에 「텍스트 있음」 판정이 있으면 다음 갤러리 장을 차례로 재서(최대 5장) 글자 없는 첫 장을 대표(`rep_image`,
    원본 주소)로 적는다. `{changed, picked_idx, why}`. 못 찾으면 바꾸지 않는다(보류 줄은 그대로 사람에게).
    오너가 이미 대표를 정했으면(`rep_image`가 사람 결정) 건드리지 않는다 — 자동 기록(`rep_auto_pick`)만 덮는다."""
    out = {"changed": False, "picked_idx": -1, "why": ""}
    if not enabled():
        out["why"] = "판정 꺼짐"
        return out
    originals = [u for u in (extra.get("images") or []) if isinstance(u, str) and u.strip()]
    if len(originals) < 2:
        out["why"] = "후보 장 없음"
        return out
    prev = extra.get("rep_auto_pick") if isinstance(extra.get("rep_auto_pick"), dict) else {}
    if extra.get("rep_image") and extra.get("rep_image") != prev.get("url"):
        out["why"] = "사람이 정한 대표"
        return out
    eff = [u for u in (images_effective or []) if isinstance(u, str) and u.strip()]
    rep = eff[0] if eff else originals[0]
    try:
        res = check_url(rep)
    except Exception as exc:                                       # noqa: BLE001
        out["why"] = f"대표 판정 실패: {str(exc)[:80]}"
        return out
    rep_person = bool(res.get("person"))
    if not any(f.get("hold") and f.get("key") == "text" for f in res.get("flags") or []) and not rep_person:
        out["why"] = "대표에 글자·사람 없음"
        return out
    excluded = {int(e.get("idx", -1)) for e in (extra.get("images_ko") or []) if isinstance(e, dict) and e.get("risk_exclude")}
    tried = []
    for i, u in enumerate(originals):
        if i == 0 or i in excluded or u == rep or len(tried) >= AUTO_REP_MAX_CANDIDATES:
            continue
        try:
            r = check_url(u)
        except Exception as exc:                                   # noqa: BLE001
            tried.append({"idx": i, "why": f"판정 실패: {str(exc)[:60]}"})
            continue
        bad = [f["key"] for f in r.get("flags") or [] if f.get("hold")] + (["person"] if r.get("person") else [])
        tried.append({"idx": i, "flags": bad})
        if not bad:
            extra["rep_image"] = u
            extra["rep_auto_pick"] = {"url": u, "idx": i, "from": rep, "by": by, "at": datetime.now(timezone.utc).isoformat(),
                                      "reason": "원래 대표에 글자(반려 가능) — 글자 없는 장으로 자동 교체", "tried": tried}
            out.update(changed=True, picked_idx=i, why="")
            logger.info("[쿠팡 대표 사진] 자동 교체 %s → %d번째(글자 없음)", rep[-32:], i + 1)
            return out
    out["why"] = f"후보 {len(tried)}장 모두 글자가 있거나 못 쟀어요"
    out["tried"] = tried
    return out


# ── 오너 11-23 23:58 ④: 대표 500px 보류를 그 자리에서 고치는 재료 — 갤러리 장 **크기만**(글자 판정 없음) ─────────────
_SIZE: "OrderedDict[str, dict]" = OrderedDict()
_SIZE_MAX = 512


def size_of(url: str) -> Dict[str, Any]:
    """`{w, h, long_side, ok}` — 재 둔 판정이 있으면 그 크기, 없으면 내려받아 머리만 읽는다(픽셀 풀기 0). 못 읽으면 `{why}`."""
    key = str(url or "")
    if not key:
        return {"why": "주소 없음"}
    with _LOCK:
        if key in _SIZE:
            return _SIZE[key]
    have = cached(key) or {}
    if have.get("w") and have.get("h"):
        w, h = int(have["w"]), int(have["h"])
    else:
        raw, why = _bytes_for(key)
        if not raw:
            return {"why": why or "이미지를 읽지 못했어요"}
        from src.collectors.image_norm import image_head
        _fmt, w, h = image_head(raw)
        del raw
        if not w or not h:
            return {"why": "크기를 읽지 못했어요"}
    res = {"w": w, "h": h, "long_side": max(w, h), "ok": max(w, h) >= MIN_LONG_SIDE,
           "text": bool([f for f in (have.get("flags") or []) if f.get("key") == "text" and f.get("hold")]),
           "person": bool(have.get("person"))}
    with _LOCK:
        _SIZE[key] = res
        while len(_SIZE) > _SIZE_MAX:
            _SIZE.popitem(last=False)
    return res


HEAD_BYTES = 65536


def head_size(url: str, *, first: int = HEAD_BYTES, timeout: float = 8.0) -> Dict[str, Any]:
    """오너 11-27 ②: **머리 바이트만** 읽어 긴 변을 잰다(Range 64KB → 못 읽으면 256KB 한 번) — 사진 한 장을 통째로 받지 않는다.
    `{w, h, long_side, ok, read_bytes}` · 못 읽으면 `{why}`. 결과는 `size_of`와 같은 캐시에 둔다."""
    key = str(url or "")
    if not key:
        return {"why": "주소 없음"}
    with _LOCK:
        if key in _SIZE:
            return _SIZE[key]
    from src.collectors.image_norm import abs_image_url, image_head
    u = abs_image_url(key)
    if not str(u or "").startswith(("http://", "https://")):
        return {"why": "읽을 수 없는 주소예요"}
    import requests
    from src.utils.safe_fetch import guarded
    got = b""
    for n in (first, first * 4):
        try:
            with guarded(requests.get, u, headers={"User-Agent": "gogabridj/1.0", "Range": f"bytes=0-{n - 1}"}, timeout=timeout,
                              stream=True) as r:
                if r.status_code not in (200, 206):
                    return {"why": f"HTTP {r.status_code}"}
                got = r.raw.read(n)                                # 서버가 Range를 무시해도 n 바이트에서 끊는다
        except Exception as exc:                                   # noqa: BLE001
            return {"why": f"{type(exc).__name__}"}
        _fmt, w, h = image_head(got)
        if w and h:
            res = {"w": w, "h": h, "long_side": max(w, h), "ok": max(w, h) >= MIN_LONG_SIDE, "read_bytes": len(got)}
            with _LOCK:
                _SIZE[key] = res
                while len(_SIZE) > _SIZE_MAX:
                    _SIZE.popitem(last=False)
            return res
    return {"why": f"머리 {len(got)}바이트로 크기를 못 읽음"}


def best_rep(cands: list) -> int:
    """500px 이상 장 중 쿠팡 대표로 가장 알맞은 장의 idx(없으면 -1) — 글자 없음 > 사람 없음(제품 단독 컷) > 정사각에 가까움 > 큰 장."""
    ok = [c for c in cands if c.get("ok") and not c.get("is_rep")]
    if not ok:
        return -1
    def _score(c):
        w, h = c["w"], c["h"]
        return (0 if c.get("text") else 1, 0 if c.get("person") else 1, -abs(1 - (min(w, h) / max(w, h))), c["long_side"])
    return max(ok, key=_score)["idx"]
