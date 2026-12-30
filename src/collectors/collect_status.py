"""src/collectors/collect_status.py — v47 STEP2: 수집 필드 상태(성공/부분) 단일 판정.

수집 1건이 어떤 필드를 실제로 담았는지 서버가 단일 소스로 판정한다(가짜 성공·무음 실패 금지).
- 성공: 핵심 필드(제목·가격·이미지) 완비 + 7개 필드 전부 present.
- 부분: 하나라도 누락 → 누락 필드명 나열('가격·이미지 누락' 식).
- 실패는 여기서 다루지 않는다(저장 자체가 안 되면 레코드가 없음 — 토스트/HTTP가 사유 표기).

확장/북마클릿 어느 경로로 수집돼도 저장된 extra dict만 보고 동일하게 판정 → 목록 상태 컬럼과
드로어 수집 로그가 같은 판정을 쓴다.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

# 필드 순서 = 표시 순서. (키, 한글 라벨, 핵심 여부)
# v54 STEP3: 상태 배지를 **드로어 5탭 기준**으로 카운트(가격·갤러리·옵션·상세·리뷰). 제목은 거의 항상
#   있어 판정에서 제외(소스 로그용으로만 표시) → '7/7' 표기 오류 정리. '상세'=상세설명 또는 상세이미지 present.
# 이름표는 판매자가 읽는 말이다 — 빠진 항목 문장(「가격·사진 정보가 없어요」)·목록 줄·고가수집기 알림에 그대로 실린다.
#   상품 사진 칸은 화면 어디서나 「사진」이다(「가격과 사진을 읽지 못했어요」·「사진 자리를 찾지 못했어요」와 같은 말).
#   「갤러리」는 화면을 만드는 쪽의 이름이라 여기서 쓰지 않는다. 키(`images`)는 그대로다 — 읽는 쪽은 키로 가른다.
FIELDS = [
    ("price", "가격", True),
    ("images", "사진", True),
    ("options", "옵션", False),
    ("detail", "상세", False),
    ("reviews", "리뷰·평점", False),
]
TOTAL = len(FIELDS)   # 5
_LABEL = {k: lbl for k, lbl, _ in FIELDS}
_CORE = {k for k, _, core in FIELDS if core}   # {price, images}


def _nonempty(v: Any) -> bool:
    if v is None:
        return False
    if isinstance(v, str):
        return bool(v.strip())
    if isinstance(v, (list, tuple, dict)):
        return len(v) > 0
    return bool(str(v).strip())


def _field_present(key: str, extra: Dict[str, Any], title_fallback: str = "") -> bool:
    """extra dict에서 해당 필드가 실제로 채워졌는지(정직 present) 판정."""
    if key == "title":
        return _nonempty(extra.get("title_ko") or extra.get("title") or title_fallback)
    if key == "price":
        # 가격은 값이 있고 + '확인 필요'(needs_check)가 아닐 때만 present(임의 확정 금지).
        return _nonempty(extra.get("price")) and str(extra.get("price_status") or "") != "needs_check"
    if key == "images":
        return _nonempty(extra.get("images")) or _nonempty(extra.get("gallery_images"))
    if key == "options":
        return _nonempty(extra.get("options"))
    if key == "detail":
        # v54: '상세' = 상세설명(≥20자) 또는 상세이미지 배열(테무 상세 본체) present.
        d = extra.get("description_ko") or extra.get("description") or ""
        return len(str(d).strip()) >= 20 or _nonempty(extra.get("detail_images"))
    if key == "description":   # 하위호환(개별 조회용)
        d = extra.get("description_ko") or extra.get("description") or ""
        return len(str(d).strip()) >= 20
    if key == "detail_images":
        return _nonempty(extra.get("detail_images"))
    if key == "reviews":
        return (_nonempty(extra.get("reviews"))
                or _nonempty(extra.get("rating"))
                or _nonempty(extra.get("review_count")))
    return False


def _field_confirmed_none(key: str, extra: Dict[str, Any], core_ok: bool) -> bool:
    """v87-W9 item6: 필드가 '해당 없음 확인'(N/A)인가 — '수집 실패'와 구분(분모 제외 대상).
    - options: 핵심(가격·이미지)을 제대로 읽었는데 옵션이 비었으면 = 단일 상품(옵션 없음 확인).
    - reviews: review_count가 명시적으로 0이면 = 리뷰 없음 확인(수집 실패 아님).
    보수적: 확인 근거가 없으면 False(수집 실패로 남겨 정직 표기)."""
    if key == "options":
        # F49-T — 페이지에 **옵션 자리가 있었다**고 확장이 쟀으면(`page_diag.sel.options > 0`)
        #   「단일 상품 확인」이 아니다. 자리는 있는데 못 읽은 것이다(수집 실패로 남긴다).
        _sel = ((extra.get("page_diag") or {}).get("sel") or {}) if isinstance(extra.get("page_diag"), dict) else {}
        try:
            if int(_sel.get("options", 0)) > 0:
                return False
        except (TypeError, ValueError):
            pass
        return core_ok and not _nonempty(extra.get("options"))
    if key == "reviews":
        rc = extra.get("review_count")
        try:
            if rc is not None and int(str(rc).replace(",", "").strip() or "x") == 0:
                return True
        except (TypeError, ValueError):
            pass
        if extra.get("reviews_none") is True:
            return True
    return False


# ─────────────────────────────────────────────────────────────────────────────
# F49-T — 필드별 **실패 사유**(오너: 「4/5의 빠진 1개가 뭔지부터 화면이 말하게」)
# ─────────────────────────────────────────────────────────────────────────────
#
# 사유는 **확장이 잰 페이지 상태**(`page_diag`)에서만 나온다. 재지 않은 것은 「사유 미상」이다 —
# 「셀렉터 없음」을 짐작으로 붙이면 다음 수리가 엉뚱한 곳을 판다.
#
# | 사유 | 근거(page_diag) |
# |---|---|
# | 로그인 필요 | `wall` — 로그인·검증 화면 감지(확장 `_kgpDetectWall`) |
# | lazy 미로딩 | `lazy.pending` > 0 — data-src 계열인데 아직 안 불러온 이미지(이미지 필드만) |
# | 셀렉터 없음 | `sel.<그룹>` == 0 — 이 레포가 아는 타오바오·티몰 자리가 페이지에 0개 |

#: 필드 → 셀렉터 그룹(확장 `_KGP_TB_SELECTORS` 키). 대응이 없는 필드는 셀렉터 사유를 쓰지 않는다.
_FIELD_SEL = {"images": "gallery", "detail": "detail", "options": "options"}
_IMAGE_FIELDS = ("images", "detail")
#: 페이지에서 그 자리를 하나도 못 찾았을 때 판매자에게 보이는 한 줄 — 자리 이름(gallery·detail·options)은 화면에 내지 않는다.
_NO_SLOT_REASON = {
    "gallery": "이 페이지에서 사진 자리를 찾지 못했어요. 상품 상세 화면에서 다시 수집해 주세요.",
    "detail": "이 페이지에서 상세 사진 자리를 찾지 못했어요. 상품 상세 화면에서 다시 수집해 주세요.",
    "options": "이 페이지에서 옵션 자리를 찾지 못했어요. 상품 상세 화면에서 다시 수집해 주세요.",
}


def clean_page_diag(raw) -> Dict[str, Any]:
    """확장이 보낸 `page_diag`를 **알려진 키·짧은 값**만 남겨 저장한다(크기·모양 방어)."""
    if not isinstance(raw, dict):
        return {}
    # SEC-1: 옛 확장(1.5.156 이하)은 주소에 로그인 쿠키를 그대로 실었다 — 서버도 경로까지만 저장한다.
    from src.collectors.secret_scrub import scrub_line, scrub_text, scrub_url
    out: Dict[str, Any] = {"at": str(raw.get("at") or "")[:40],
                           "url": scrub_url(raw.get("url") or "")[:300],
                           "wall": str(raw.get("wall") or "")[:120]}
    nav = raw.get("nav") if isinstance(raw.get("nav"), dict) else {}
    st = nav.get("status")
    out["nav"] = {"status": st if isinstance(st, int) else None,
                  "redirects": int(nav.get("redirects") or 0) if str(nav.get("redirects") or "0").isdigit() else 0,
                  "type": str(nav.get("type") or "")[:20],
                  "requested": scrub_url(nav.get("requested") or "")[:300]}
    lz = raw.get("lazy") if isinstance(raw.get("lazy"), dict) else {}
    out["lazy"] = {k: int(lz.get(k) or 0) for k in ("total", "pending")
                   if str(lz.get(k) or "0").lstrip("-").isdigit()}
    sel = raw.get("sel") if isinstance(raw.get("sel"), dict) else {}
    out["sel"] = {str(k)[:20]: int(v) for k, v in sel.items()
                  if str(v).lstrip("-").isdigit()}
    # F49-T 3부: 한 줄에 종류·메시지·위치·스택이 실린다(확장 `_kgpErrLine`) — 200자면 스택이 잘린다.
    out["errors"] = [scrub_line(e)[:600] for e in (raw.get("errors") or [])[:5]]
    # F49-T 2부-b: __ICE_APP_CONTEXT__는 있는데 파싱 실패 — 그 덩어리 앞 200자와 사유.
    if raw.get("ice_error"):
        out["ice_error"] = scrub_text(str(raw.get("ice_error")))[:300]
    # F49-T 4부: 목록 지속 감시 상태(스크롤 뒤) — 숫자·불리언·시각만.
    wt = raw.get("watch") if isinstance(raw.get("watch"), dict) else {}
    if wt:
        w = {}
        for k in ("scan_count", "cards_total", "cards_tiled", "containers", "new_cards", "lazy_pending"):
            try:
                w[k] = int(wt.get(k) or 0)
            except (TypeError, ValueError):
                w[k] = 0
        for k in ("last_scan_ms", "max_scan_ms"):
            try:
                w[k] = float(wt.get(k) or 0)
            except (TypeError, ValueError):
                w[k] = 0.0
        w["observer_alive"] = bool(wt.get("observer_alive"))
        w["lazy"] = bool(wt.get("lazy"))
        w["last_scan_at"] = str(wt.get("last_scan_at") or "")[:40]
        out["watch"] = w
    # F49-T 5부-c: 확장 저장소 쓰기 실패(lastError) — 횟수와 마지막 한 건(키 이름·문장·시각)만.
    se = raw.get("storage_err") if isinstance(raw.get("storage_err"), dict) else {}
    if se:
        try:
            n = int(se.get("count") or 0)
        except (TypeError, ValueError):
            n = 0
        last = se.get("last") if isinstance(se.get("last"), dict) else {}
        out["storage_err"] = {"count": n, "last": {k: scrub_text(str(last.get(k) or ""))[:160]
                                                   for k in ("keys", "msg", "at")} if last else None}
    # F50: 확장이 어느 규칙 버전으로 읽었나(remote=서버에서 받은 것 / bundled=확장 기본값).
    rl = raw.get("rules") if isinstance(raw.get("rules"), dict) else {}
    if rl:
        out["rules"] = {k: str(rl.get(k) or "")[:40] for k in ("version", "hash", "source")}
    return out


def field_reason(key: str, diag: Optional[Dict[str, Any]]) -> str:
    """빠진 필드의 사유 — **잰 값에서만**. 못 대면 「사유 미상」(진단이 없으면 그렇다고)."""
    if not diag:
        return "왜 없는지는 확인하지 못했어요"
    wall = str(diag.get("wall") or "")
    if wall:
        return f"로그인 필요 — {wall}"
    lz = diag.get("lazy") or {}
    if key in _IMAGE_FIELDS and int(lz.get("pending") or 0) > 0:
        return f"사진 {int(lz['pending'])}장이 아직 안 떠 있었어요. 화면을 끝까지 내린 뒤 다시 수집해 주세요."
    grp = _FIELD_SEL.get(key)
    sel = diag.get("sel") or {}
    if grp and grp in sel:
        n = int(sel[grp])
        if n == 0:
            return _NO_SLOT_REASON[grp]
        if n > 0:
            return "페이지에는 있는데 읽지 못했어요. 다시 수집해 보시고, 계속되면 직접 넣어 주세요."
    return "왜 빠졌는지 확인하지 못했어요. 다시 수집하거나 직접 넣어 주세요."


def compute_collect_status(
    extra: Optional[Dict[str, Any]],
    title_fallback: str = "",
    sources: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """수집 필드 상태를 단일 판정한다.

    Args:
        extra: 저장된 수집 상세 dict(images/price/options/…).
        title_fallback: extra에 제목이 없을 때 행 title로 폴백.
        sources: (선택) 필드키→추출소스("json"/"dom"/"server"). 있으면 로그에 소스 표기.

    Returns:
        {status: '성공'|'부분', filled: N, total: 7, present: [...], missing: [...라벨],
         core_missing: [...라벨], fields: [{key,label,ok,core,source}]}
    """
    extra = extra if isinstance(extra, dict) else {}
    sources = sources if isinstance(sources, dict) else {}
    present_labels: List[str] = []
    missing_labels: List[str] = []
    core_missing: List[str] = []
    fields: List[Dict[str, Any]] = []
    filled = 0
    effective_total = 0     # v87-W9 item6: '해당 없음 확인' 필드는 분모에서 제외(5/5 아닌 4/4 만점)
    _core_ok = (_field_present("price", extra, title_fallback)
                and _field_present("images", extra, title_fallback))
    for key, label, core in FIELDS:
        ok = _field_present(key, extra, title_fallback)
        # v87-W9 item6: '없음 확인'(N/A) vs '수집 실패' 구분 — 확인된 해당 없음은 분모 제외.
        na = (not ok) and (not core) and _field_confirmed_none(key, extra, _core_ok)
        src = str(sources.get(key) or "").strip().lower()
        # 소스가 안 넘어오면 present는 '있음', 누락은 '없음'(가짜 소스 날조 금지).
        # v51: Tier 라벨(Tier1=캡처 API/초기상태·Tier2=렌더 DOM·Tier3=og/meta) + 하위호환(json/dom/server).
        src_label = {
            "tier1": "Tier1(API/상태)", "tier2": "Tier2(DOM)", "tier3": "Tier3(og)",
            "ldjson": "ld+json", "json": "JSON", "dom": "DOM", "server": "서버파싱",
            "ice_context": "ICE(티몰 상태)",
        }.get(src, ("해당 없음" if na else ("있음" if ok else "없음")))
        fields.append({"key": key, "label": label, "ok": ok, "core": core, "na": na, "source": src_label,
                       # F49-T — 빠진 필드엔 **잰 근거로** 사유를 붙인다(없으면 「사유 미상」).
                       "reason": "" if (ok or na) else field_reason(key, extra.get("page_diag"))})
        if na:
            continue                      # 분모(effective_total)에서 제외 — 만점 계산에 미포함
        effective_total += 1
        if ok:
            filled += 1
            present_labels.append(label)
        else:
            missing_labels.append(label)
            if core:
                core_missing.append(label)
    # v54 STEP3: 제목은 카운트 제외(거의 항상 있음) — 소스 로그용으로만 fields 앞에 표시.
    _t_ok = _field_present("title", extra, title_fallback)
    _t_src = str(sources.get("title") or "").strip().lower()
    _t_label = {
        "tier1": "Tier1(API/상태)", "tier2": "Tier2(DOM)", "tier3": "Tier3(og)",
        "ldjson": "ld+json", "json": "JSON", "dom": "DOM", "server": "서버파싱",
            "ice_context": "ICE(티몰 상태)",
    }.get(_t_src, ("있음" if _t_ok else "없음"))
    fields.insert(0, {"key": "title", "label": "제목", "ok": _t_ok, "core": False, "source": _t_label, "count": False})
    # v49 STEP5: 3단계 — 성공(전 필드)/부분(일부 누락)/실패(핵심 3 전부 미확보=추출 실패).
    #   저장은 됐으나 제목·가격·이미지가 모두 없으면 '부분'이 아니라 '실패'로 정직 표기(원인 명시).
    _core_total = len(_CORE)
    if filled == effective_total:          # v87-W9 item6: '없음 확인' 제외한 유효 필드 전부 present → 만점
        status = "성공"
        cause = ""
    elif len(core_missing) >= _core_total:
        status = "실패"
        cause = "가격과 사진을 읽지 못했어요. 상품 상세 화면에서 다시 수집해 주세요."
    else:
        status = "부분"
        cause = ""
    # 뱃지·토스트용 간결 누락 목록: 핵심 누락이 있으면 핵심만(가장 급함), 없으면 부가 누락 최대 3개.
    missing_short = core_missing if core_missing else missing_labels[:3]
    return {
        "status": status,
        "cause": cause,
        "filled": filled,
        "total": effective_total,      # v87-W9 item6: '없음 확인' 제외한 유효 분모(4/4 만점 가능)
        "present": present_labels,
        "missing": missing_labels,
        "missing_short": missing_short,
        "core_missing": core_missing,
        "fields": fields,
    }


def status_summary(st: Dict[str, Any]) -> str:
    """토스트/뱃지용 한 줄 요약. 성공(7/7)/부분(누락)/실패(원인)."""
    if not st:
        return ""
    if st.get("status") == "성공":
        return f"수집 완료({st.get('filled')}/{st.get('total')} 필드)"
    if st.get("status") == "실패":
        return f"수집 실패 — {st.get('cause') or '핵심 정보 미확보'}"
    miss = "·".join(st.get("missing_short") or st.get("missing") or [])
    return f"부분 수집 — {miss} 누락" if miss else "부분 수집"


# ─────────────────────────────────────────────────────────────────────────────
# C-F14: 보강 축 — **등록 가능**(`gate_ready`)과 **보강 진행**(`enrich_state`)은 다른 축이다
# ─────────────────────────────────────────────────────────────────────────────

# C-F15-6: **보강 축을 읽는 자리 전수.** F14에서 목록·등록 게이트·폴러 셋을 `enrich_axes`로
#   돌렸는데 「이미지 처리 대기」(내가 F13에서 만든 화면)를 빠뜨렸다 — 그래서 이미지 0장인
#   F11 잔재가 그 화면에서만 「완료」로 떴다. 세 곳을 고치고 네 번째를 놓친 것이다.
#
#   그래서 목록을 상수로 둔다(F8 입구 전수와 같은 방식): 계약이 이걸 순회하며
#   "그 파일이 `enrich_axes`를 부르는가"를 검사한다. 새 읽는 자리가 생기면 계약이 먼저 깨진다.
ENRICH_STATE_READERS = (
    ("수집한 상품 목록",   "src/seller_console/views.py",              "_shape_collect_items"),
    ("이미지 처리 대기",   "src/seller_console/views.py",              "media_queue"),
    ("등록 게이트",        "src/seller_console/views.py",              "enrich_required"),
    ("보강 대기 큐(폴러)", "src/api/extension_api.py",                 "/enrich/pending"),
    ("막힘 기록",          "src/api/extension_api.py",                 "/enrich/blocked"),
    ("비상품 위생 판정",   "src/seller_console/collect_hygiene.py",     "classify_row"),
    # C-F20-2: **일곱 번째 자리.** 편집 서랍의 수집 로그 머리줄이 완전 수집 잣대
    #   (`compute_collect_status`)만 보고 「수집 실패 / 부분 수집 — X 누락」이라 적었다.
    #   목록 배지는 F14에서 고쳤는데 서랍은 따라오지 않았다 — 같은 항목이 목록에선
    #   「보강 대기」, 열어 보면 「수집 실패」였다.
    ("편집 서랍 수집 로그", "src/seller_console/views.py",              "collect_preview_by_id"),
)


def humanize_block_reason(reason: Optional[str]) -> str:
    """막힘 사유를 **셀러의 말**로. 상태코드는 셀러의 말이 아니다.

    F22 실측: 서랍·목록에 「3회 시도 실패 — 서버 보강 실패 HTTP 502」가 그대로 떴다.
    셀러가 `502`로 할 수 있는 일은 없다 — 무엇이 안 됐고 뭘 하면 되는지만 말한다.
    숫자는 확장 콘솔·서버 로그에 남으니 부검에는 지장이 없다.

    이미 저장된 행에도 그 문장이 들어 있으므로 **읽을 때 바로잡는다**
    (이관을 손으로 돌려야만 고쳐진다면, 안 돌린 동안 화면은 계속 그 말을 한다 — F14와 같은 규칙).

    벤치 화면에서 지운 규칙을 **두 번째 화면**에도 적용하는 것이다.
    """
    txt = str(reason or "").strip()
    if not txt:
        return ""
    # `서버 보강 실패 HTTP 502` 처럼 코드를 달고 오는 문장을 통째로 사람 말로.
    txt = re.sub(r"서버\s*보강\s*실패\s*HTTP\s*\d{3}", "서버가 받지 못했어요", txt)
    # 남은 `HTTP 502`·`(HTTP 502)` 조각도 지운다(어느 문장에 붙어 왔든).
    txt = re.sub(r"\(?\s*HTTP\s*\d{3}\s*\)?", "", txt)
    txt = re.sub(r"\s{2,}", " ", txt).strip(" —-·,")
    return txt


def enrich_axes(extra: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """저장된 `extra` → `{gate_ready, enrich_state, reason, attempts, is_draft}`.

    ## 왜 읽는 쪽에서 보정하나

    F11이 가격 확보 시 `enrich_state="done"`을 세웠고 그 뜻은 「등록 게이트 열림」이었다.
    목록은 같은 필드를 「보강 완료」로 읽었다 — 한 필드에 두 뜻이 얹혀 있었다.
    이미 저장된 행들이 그 상태로 남아 있으므로, **읽을 때 바로잡는다**:
    이관 스크립트를 손으로 돌려야만 고쳐진다면, 안 돌린 동안 화면은 계속 거짓말을 한다.

    보정 규칙(둘 다 **관측에서 나온다** — 추측 없음):
      · `gate_ready`가 없으면 **가격 유무**로 정한다(F11이 원래 담으려던 뜻).
      · `enrich_state == "done"`인데 **이미지가 0장**이면 `pending`이다 —
        보강은 "큐가 돌았다"가 아니라 "채워졌다"가 기준이다.
    """
    ex = extra if isinstance(extra, dict) else {}
    has_price = bool(str(ex.get("price") or "").strip()
                     and str(ex.get("price")).strip() not in ("0", "0.0", "0.00"))
    # lean projection은 이미지를 **첫 장만** 싣고 개수를 따로 보낸다 — 그 값을 우선한다.
    #   안 그러면 20장짜리도 1장으로 세고, 화면이 "이미지 1장 · 보강 완료"라 적는다.
    _ic = ex.get("images_count")
    n_images = int(_ic) if isinstance(_ic, int) else len(ex.get("images") or [])

    gate_ready = ex.get("gate_ready")
    if gate_ready is None:                       # 옛 행 — 원래 의도한 뜻으로 되살린다
        gate_ready = has_price

    state = str(ex.get("enrich_state") or "")
    if state == "done" and n_images < 1:
        state = "pending"                        # 이미지가 없으면 보강은 안 끝났다
    elif state == "pending" and n_images >= 1:
        # F49-T 5부: **목록 타일**은 썸네일 1장을 이미 갖고 온다 — 그건 보강이 아니다. 상세 보강(`enriched`)이
        #   실제로 돌기 전엔 대기로 둔다(예전엔 여기서 done이 돼 대기열에서 영영 빠졌다 → 「이미지 1장만」).
        # F49-T 5부-b: 오너가 감사 화면에서 「상세 보강 다시 실행」으로 되돌린 행(`enrich_rerun`)도
        #   보강이 **실제로 다시 돌 때까지** 대기다 — 옛 보강이 남긴 1장 때문에 곧장 완료로 돌아가면 큐가 못 집는다.
        if not ((str(ex.get("mode") or "") == "simple" and not ex.get("enriched")) or ex.get("enrich_rerun")):
            state = "done"

    return {
        "gate_ready": bool(gate_ready),
        "enrich_state": state,                   # "" = 보강 축이 없는 항목(일반 수집)
        "reason": humanize_block_reason(ex.get("enrich_blocked_reason")),
        "attempts": int(ex.get("enrich_attempts") or 0),
        # 보강 축이 붙어 있으면 **부분 초안**이다 — 완전 수집 잣대로 재면 안 된다.
        "is_draft": bool(state),
        "images": n_images,
    }


def enrich_badge(extra: Optional[Dict[str, Any]]) -> Optional[Dict[str, str]]:
    """부분 초안의 목록 배지. 보강 축이 없으면 `None`(일반 수집은 기존 판정을 쓴다).

    C-F14 실측: 제목·상품번호·가격이 다 담긴 초안이 목록에 **「실패 · 추출 실패」**로 떴다.
    완전 수집 잣대(7필드)를 부분 초안에 들이댄 것이다 — 초안은 **아직 반쪽인 게 정상**이다.
    「실패」는 **초안 자체가 없을 때만** 쓴다.
    """
    ax = enrich_axes(extra)
    if not ax["is_draft"]:
        return None
    if ax["enrich_state"] == "blocked":
        reason = ax["reason"] or "사유 미기재"    # 서버가 적은 그대로 — 지어내지 않는다
        return {"kind": "blocked", "label": f"막힘 · {reason}",
                "title": f"{ax['attempts']}회 시도 후 멈춤 — {reason}"}
    if ax["enrich_state"] == "done":
        return {"kind": "done", "label": "완료",
                "title": f"이미지 {ax['images']}장 · 보강 완료"}
    return {"kind": "pending", "label": "보강 대기",
            "title": ("가격까지 담겼어요 — 이미지·옵션은 PC 고가수집기가 채웁니다."
                      if ax["gate_ready"] else
                      "제목·링크만 담겼어요 — 가격·이미지는 PC 고가수집기가 채웁니다.")}


# ── Y1(오너 2026-10-04) — 보강 결과 판정은 **실제 값**으로 ────────────────────────────────────────────
import re as _re_y1

# 상세 이미지 자리에 끼어드는 **가게 아이콘·추적 픽셀**(실측 301c02cd…: `…-24-24.png` 가게 아이콘 · `s.gif`).
#   TB 아이콘 이름은 `<id>-<가로>-<세로>.<확장자>`, tps 리소스는 `tps-<가로>-<세로>` — 200px 이하만 쓰레기로 본다.
_JUNK_RE = _re_y1.compile(r"(?:/s\.gif|spacer\.gif|blank\.gif|pixel\.gif)(?:$|[?_])", _re_y1.I)
_DIM_RE = _re_y1.compile(r"(?:tps-|-)(\d{1,4})-(\d{1,4})\.(?:png|jpe?g|gif|webp)", _re_y1.I)


def is_junk_asset(url) -> bool:
    u = str(url or "").strip()
    if not u:
        return True
    if _JUNK_RE.search(u):
        return True
    m = _DIM_RE.search(u)
    if m:
        try:
            return int(m.group(1)) <= 200 and int(m.group(2)) <= 200
        except ValueError:
            return False
    return False


def real_detail_images(urls) -> list:
    return [u for u in (urls or []) if isinstance(u, str) and not is_junk_asset(u)]


def still_uncollected(extra: dict) -> list:
    """`uncollected`(공유 글 초안이 「아직 없음」이라 적은 칸) 중 **지금도 실제로 비어 있는** 것만.
    예전엔 보강·재수집이 `price`만 지웠다 — 이미지·옵션·상세가 채워져도 「보강 필요」 배너가 남았다."""
    ex = extra or {}
    out = []
    for f in ex.get("uncollected") or []:
        if f == "price":
            p = str(ex.get("price") or "").strip()
            empty = (not p) or p in ("0", "0.0", "0.00")
        elif f == "images":
            empty = not [u for u in (ex.get("images") or []) if isinstance(u, str) and u.strip()]
        elif f == "options":
            empty = not [o for o in (ex.get("options") or []) if isinstance(o, dict) and (o.get("values") or [])]
        elif f == "description":
            d = str(ex.get("description_ko") or ex.get("description") or "").strip()
            empty = len(d) < 2 and not real_detail_images(ex.get("detail_images"))
        else:
            empty = not ex.get(f)
        if empty:
            out.append(f)
    return out


def bot_wall_reason(payload: dict) -> str:
    """보강 페이로드가 **빈 페이지**(봇 확인·로그인 벽)에서 온 것인가 — 제목 길이·상세 셀렉터 적중 수로만 본다.
    pass.tmall·pass.fliggy 리소스는 티몰 공통 비컨이라 근거로 쓰지 않는다(오너 Y1 교체). 진단이 없으면 판정 안 함."""
    pd = (payload or {}).get("page_diag")
    sel = pd.get("sel") if isinstance(pd, dict) else None
    if not isinstance(sel, dict):
        return ""
    def _n(k):
        try:
            return int(sel.get(k) or 0)
        except (TypeError, ValueError):
            return 0
    title_len = len(str((payload or {}).get("title") or "").strip())
    # 갤러리·가격이 실려 왔으면 빈 페이지가 아니다(타일 초안 보강은 제목을 안 실어 보내기도 한다 — F49-T 계약).
    got_data = bool((payload or {}).get("gallery") or (payload or {}).get("images")
                    or (payload or {}).get("gallery_images") or str((payload or {}).get("price") or "").strip())
    if title_len == 0 and _n("title") == 0 and _n("detail") == 0 and not got_data:
        return "보강 실패: 봇 확인 페이지로 보임 — 제목 0자 · 상세 셀렉터 0개(이번 결과는 버리고 다시 보강)"
    return ""
