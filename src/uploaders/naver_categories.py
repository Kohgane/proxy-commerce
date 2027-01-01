"""Y7-B(오너 2026-10-08) — 네이버 리프 카테고리 가드.

실측(오너 폰 16:26 KST, 플리츠 세트 셰고가): `POST /v2/products` → 400
`invalidInputs[originProduct.leafCategoryId] NotValid 「리프 카테고리ID 항목이 유효하지 않습니다」`.
원인(코드·운영 DB): 상품 `category_code=CLO` → 업로더 `CATEGORY_MAP['CLO']='50000000'`(최상위 「패션의류」).
`CATEGORY_MAP`은 전부 최상위 ID라 어떤 상품이든 리프가 아니다 — 운영 DB 등록 기록에 스마트스토어 성공은 0건.
「고코스모스엔 『자동 배정 — 카테고리 CLO』」는 **스토어 배정 규칙**(`smartstore_routing.json`: 고코스모스 categories에
CLO가 있고 셰고가엔 없음)이지 카테고리 ID 매핑이 아니다 — 두 스토어 모두 같은 `50000000`을 보냈다.

여기서 하는 일:
- 네이버 카테고리 트리(`GET /v1/categories`, 문서: id·name·wholeCategoryName·last)를 **하루 1회** 받아
  `app_state`에 캐시한다.
- 등록이 보낼 `leafCategoryId`를 고르는 순서: 오너가 지정한 `naver_category_id` → 정본 사전 매칭(상품명).
  둘 다 없으면 **보류**(`category_unset`) — 정본 기본 리프(`50004132`)로 옷을 보내면 등록 후 카테고리를 못 바꾼다
  (네이버 `NotChangable.product.category`).
- 고른 ID가 캐시에서 `last=true`가 아니면 **보류**(`category_not_leaf`) — 네이버까지 가서 400을 받지 않게.
  캐시를 못 받았으면(키·네트워크) 판정 못 함 = 막지 않는다(네이버가 답한다).
"""
from __future__ import annotations

import logging
import re
import threading
import time
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

STATE_KEY = "naver_categories"
TTL_SEC = 24 * 3600
REASON_NOT_LEAF = "category_not_leaf"
REASON_UNSET = "category_unset"
#: 오너 11-30 감독 3 — 상품명·관리 코드가 뚜렷이 말하는 갈래와 다른 리프(반려 목줄 → 「화장품/미용>네일케어>네일아트」, 05-17 등록 119줄)
REASON_MISMATCH = "category_mismatch"
_MEM: Dict = {"at": 0.0, "data": None}
_LOCK = threading.Lock()


def _store():
    from src.db import image_translate_queue_pg as st
    return st


def _fetch(account: str = "") -> Optional[list]:
    """네이버에서 전체 카테고리 — 실패하면 None(사유는 로그)."""
    from src.uploaders.naver_uploader import NaverSmartStoreUploader
    accounts = [account] if account else []
    accounts += [a for a in NaverSmartStoreUploader.ACCOUNT_PREFIXES if a not in accounts]
    for acct in accounts:
        try:
            up = NaverSmartStoreUploader(account=acct)
            if not (up.client_id and up.client_secret):
                continue
            res = up._api_request("GET", "/v1/categories")
        except Exception as exc:                            # noqa: BLE001
            logger.warning("[네이버 카테고리] %s 조회 예외: %s", acct, exc)
            continue
        if isinstance(res, list):
            return res
        logger.warning("[네이버 카테고리] %s 조회 실패: %s", acct, str((res or {}).get("error") or res)[:200])
    return None


def _pack(rows: list) -> dict:
    leaves, parents = {}, []
    for r in rows or []:
        if not isinstance(r, dict) or not r.get("id"):
            continue
        cid = str(r["id"])
        if r.get("last"):
            leaves[cid] = str(r.get("wholeCategoryName") or r.get("name") or "")
        else:
            parents.append(cid)
    return {"fetched_at": time.time(), "leaves": leaves, "parents": parents}


# Z8(오너 2026-10-08 23:3x 워커 교착): 전체 카테고리 받기(수천 줄·릴레이 경유)는 **요청 스레드에서 하지 않는다.**
#   캐시가 없거나 하루가 지났으면 백그라운드 스레드 하나가 받고(동시에 하나만), 그동안 요청은 저장본(낡았어도)을
#   쓰거나 저장본도 없으면 「트리 미수신 → 리프 검사 생략」으로 지나간다. 실패하면 다음 요청이 다시 띄운다
#   (실패 직후 `RETRY_SEC` 동안은 다시 안 띄운다). 부팅 직후엔 `start_background_refresh()`가 한 번 띄운다.
BACKGROUND = True          # 테스트는 False로 바꿔 예전처럼 그 자리에서 받는다(계약 재현용)
RETRY_SEC = 60.0
_REFRESH: Dict = {"thread": None, "last_fail": 0.0, "last_ok": 0.0}


def _fetch_and_store(account: str = "") -> Optional[dict]:
    rows = _fetch(account)
    if not rows:
        with _LOCK:
            _REFRESH["last_fail"] = time.time()
        return None
    d = _pack(rows)
    try:
        _store().state_set(STATE_KEY, d)
    except Exception as exc:                            # noqa: BLE001
        logger.warning("[네이버 카테고리] 저장 실패(메모리만): %s", exc)
    logger.info("[네이버 카테고리] 갱신 — 리프 %d · 상위 %d", len(d["leaves"]), len(d["parents"]))
    with _LOCK:
        _MEM["data"] = d
        _REFRESH["last_ok"] = time.time()
    return d


def start_background_refresh(account: str = "", *, force: bool = False) -> bool:
    """백그라운드로 받기 시작 — 이미 도는 중이거나 실패 직후 `RETRY_SEC` 안이면 False."""
    with _LOCK:
        t = _REFRESH["thread"]
        if t is not None and t.is_alive():
            return False
        if not force and time.time() - float(_REFRESH["last_fail"] or 0) < RETRY_SEC:
            return False
        t = threading.Thread(target=_fetch_and_store, args=(account,), daemon=True, name="naver-category-tree")
        _REFRESH["thread"] = t
    t.start()
    return True


def tree(*, refresh: bool = False, account: str = "") -> Optional[dict]:
    """`{fetched_at, leaves: {id: 전체 이름}, parents: [id]}` — 하루 1회 갱신(백그라운드). 저장본이 없으면 None.

    `refresh=True`는 백그라운드·관리자 진단처럼 **요청 밖**에서만 — 그 자리에서 받는다.
    """
    now = time.time()
    with _LOCK:
        d = _MEM["data"]
        if d and not refresh and now - float(d.get("fetched_at") or 0) < TTL_SEC:
            return d
    if not d:
        try:
            d = _store().state_get(STATE_KEY) or None
        except Exception:
            d = None
        if d:
            with _LOCK:
                _MEM["data"] = d
    if d and not refresh and now - float(d.get("fetched_at") or 0) < TTL_SEC:
        return d
    if refresh or not BACKGROUND:
        return _fetch_and_store(account) or d
    start_background_refresh(account)                   # 낡았거나 없음 — 받기는 뒤에서, 지금은 있는 것으로
    return d


def leaf_state(cid: str, *, account: str = "") -> str:
    """`leaf` · `not_leaf`(상위 카테고리) · `unknown_id`(트리에 없음) · `unknown`(트리를 못 받음)."""
    t = tree(account=account)
    if not t or not (t.get("leaves") or t.get("parents")):
        return "unknown"
    cid = str(cid or "").strip()
    if cid in (t.get("leaves") or {}):
        return "leaf"
    if cid in set(t.get("parents") or []):
        return "not_leaf"
    return "unknown_id"


def name_of(cid: str) -> str:
    t = tree() or {}
    return str((t.get("leaves") or {}).get(str(cid or ""), ""))


def search(q: str, limit: int = 30) -> List[Dict[str, str]]:
    """리프만 — 낱말(공백 구분)이 전부 전체 이름에 들어 있는 것. 짧은 이름 먼저."""
    t = tree() or {}
    words = [w for w in str(q or "").split() if w]
    if not words:
        return []
    hits = [(cid, whole) for cid, whole in (t.get("leaves") or {}).items() if all(w in whole for w in words)]
    hits.sort(key=lambda x: (len(x[1]), x[1]))
    return [{"id": cid, "name": whole} for cid, whole in hits[:limit]]


# ── Y7-C(오너 2026-10-08) 자동 추천 — 「그분 3클릭」 복원 ─────────────────────────────────────────────
#   네이버 커머스API엔 상품명 → 카테고리 추천 엔드포인트를 찾지 못했다(문서 목록: 전체·단건·하위 카테고리 조회,
#   카테고리별 속성·표준형 옵션, 카탈로그 조회뿐). 그래서 **쿠팡 카테고리 예측**(`categorization/predict`)이 돌려준
#   리프 이름을 네이버 리프 이름과 맞춰 본다. 확신(점수·2등과의 차이)이 모자라면 후보 3개를 보여 주고 1탭으로 고르게,
#   오너가 고른 결과는 상품명 낱말 → 리프로 기억한다(같은 류 다음 상품은 자동).
SUGGEST_KEY = "naver_cat_suggest:v5"     # 동의어·리프 일치·숨은 2등 격차 반영 — 예전(v4) 기억은 쓰지 않는다
#   (v4 = Y11O-1 상품명 규칙·매핑표 50 시절 기억 — 새 점수식과 어긋나 버린다)
LEARN_KEY = "naver_cat_learn:"
REASON_CANDIDATES = "category_candidates"
SOURCE_LABEL = {"map": "자동(고정 매핑표)", "ai": "자동(AI가 고름)", "manual": "지정", "learned": "자동(내가 고른 기록)", "pattern": "자동(상품명 사전)",
                "coupang": "자동(쿠팡 예측)"}


def _env_float(name: str, default: float) -> float:
    import os
    try:
        return float(os.getenv(name, "") or default)
    except ValueError:
        return default


def auto_min() -> float:
    """자동 지정 최소 점수(0~1). Y7-E: 경로 토큰 점수 기준 0.55."""
    return _env_float("NAVER_CATEGORY_AUTO_MIN", 0.55)


def sole_min() -> float:
    """후보가 사실상 하나뿐일 때(2등과 0.25 이상 차) 자동 지정 최소 점수 — 기본 0.45."""
    return _env_float("NAVER_CATEGORY_SOLE_MIN", 0.45)


def auto_margin() -> float:
    """1등과 2등 점수 차 최소 — 기본 0.1."""
    return _env_float("NAVER_CATEGORY_AUTO_MARGIN", 0.1)


_SEP = re.compile(r"[\s>/·,()\[\]_&+\-]+")
_HANJA_KANA = re.compile(r"[぀-ヿ一-鿿]")
_STOP = {"세트", "여성", "남성", "여자", "남자", "공용", "신상", "신상품", "봄", "여름", "가을", "겨울", "사계절", "정품",
         "해외직구", "무료배송", "빅사이즈", "프리사이즈", "사이즈", "패션", "스타일", "데일리", "인기", "고급", "용품", "상품"}


def _norm(s: str) -> str:
    return _SEP.sub("", str(s or ""))


def _bigrams(s: str) -> set:
    s = _norm(s)
    return {s[i:i + 2] for i in range(len(s) - 1)} or ({s} if s else set())


def _dice(a: str, b: str) -> float:
    A, B = _bigrams(a), _bigrams(b)
    return 2 * len(A & B) / (len(A) + len(B)) if A and B else 0.0


def tokens(title: str) -> List[str]:
    """상품명 낱말 — 한글·영문 2자 이상, 숫자·흔한 말(세트·여성·계절…) 제외, 순서 유지·중복 제거."""
    t = re.sub(r"^\s*\[[^\]]*\]\s*", "", str(title or ""))          # 「[해외직구] 」 같은 머리표
    out: List[str] = []
    for w in _SEP.split(t):
        w = w.strip()
        if len(w) < 2 or w.isdigit() or w in _STOP or re.fullmatch(r"[\d.]+\w{0,3}", w):
            continue
        if w not in out:
            out.append(w)
    return out


# ── Y7-E(오너 2026-10-08 23:37 실측) 경로 토큰 매핑 ───────────────────────────────────────────────
#   예전엔 쿠팡 **리프 이름**만 네이버 리프 이름과 맞췄다 → 「여성 캐주얼 세트」의 끝 낱말 「세트」만 걸려
#   후보가 「식품>통조림/캔>세트 · 출산/육아>신생아의류>세트 · 스포츠/레저>등산>등산의류>세트」(전부 0.62 동점).
#   이제: 쿠팡 **전체 경로**(coupang_categories)를 토큰으로 쪼개 네이버 **전체 경로** 토큰과 비교 ·
#   범용 낱말(세트·기타·용품…)은 가중치 0 · 쿠팡 1단계 ↔ 네이버 1단계 대응표(category_top_map.json) 밖은 탈락 ·
#   후보가 전부 다른 1단계면 후보를 내지 않는다(category_unset).
GENERIC = {"세트", "기타", "용품", "상품", "제품", "소품", "잡화", "전용", "기획", "모음", "외", "관련", "류", "등"}
_TOK_SPLIT = re.compile(r"[\s>/·,()\[\]_&+\-]+")


def _core(tok: str) -> str:
    """범용 낱말을 뒤에 붙인 합성어는 앞부분이 실체 — 「정장세트」→「정장」, 「주방용품」→「주방」."""
    for g in sorted(GENERIC, key=len, reverse=True):
        if len(tok) > len(g) + 1 and tok.endswith(g):
            return tok[: -len(g)]
    return tok


def path_tokens(path: str) -> List[Tuple[str, float]]:
    """경로 → `[(토큰, 가중치)]` — 깊을수록 무겁게(리프 1.0, 1단계 0.5). 범용 낱말은 가중치 0으로 뺀다."""
    segs = [x for x in str(path or "").split(">") if x.strip()]
    n = len(segs)
    out: List[Tuple[str, float]] = []
    for i, seg in enumerate(segs):
        w = 0.5 + 0.5 * (i / (n - 1)) if n > 1 else 1.0
        for t in _TOK_SPLIT.split(seg):
            t = t.strip()
            if len(t) < 1 or t in GENERIC:
                continue
            out.append((t, w))
    return out


_SYNONYM_GROUPS: Tuple[Tuple[str, ...], ...] = (
    ("반팔", "반소매"),
    ("긴팔", "긴소매"),
    ("나시", "민소매", "슬리브리스"),
    ("카라티", "카라티셔츠", "폴로티셔츠"),
    ("맨투맨", "스웨트셔츠"),
    ("후드티", "후드티셔츠"),
    ("청바지", "데님팬츠"),
    ("반바지", "숏팬츠"),
    ("바람막이", "윈드브레이커"),
    ("백팩", "배낭"),
    ("키링", "키홀더", "열쇠고리"),
    ("휴대폰", "핸드폰", "스마트폰"),
    ("무선이어폰", "블루투스이어폰"),
    ("무선헤드폰", "블루투스헤드폰"),
    ("슬리퍼", "실내슬리퍼"),
)
_SYNONYM_MAP: Dict[str, Tuple[str, ...]] = {}
for _grp in _SYNONYM_GROUPS:
    for _w in _grp:
        _SYNONYM_MAP[_w] = _grp


def _expand_synonym_forms(tok: str) -> set:
    t = str(tok or "").strip()
    if not t:
        return set()
    forms = {t}
    grp = _SYNONYM_MAP.get(t)
    if grp:
        forms.update(grp)
    for word, aliases in _SYNONYM_MAP.items():
        if len(word) >= 2 and t.startswith(word) and len(t) > len(word):
            tail = t[len(word):]
            for alt in aliases:
                forms.add(alt + tail)
    return forms


def _tok_match(a: str, toks: List[str]) -> float:
    """토큰 하나 ↔ 상대 토큰들 — 같으면 1, 동의어(복합어 앞머리 치환 포함)면 0.88, 핵심 포함 관계면 0.8."""
    ca = _core(a)
    a_forms = _expand_synonym_forms(a) | _expand_synonym_forms(ca)
    best = 0.0
    for b in toks:
        cb = _core(b)
        if a == b or ca == cb:
            return 1.0
        b_forms = _expand_synonym_forms(b) | _expand_synonym_forms(cb)
        if a_forms & b_forms:
            best = max(best, 0.88)
            continue
        if min(len(ca), len(cb)) >= 2 and (ca in cb or cb in ca):
            best = max(best, 0.8)
            continue
        if any(len(fa) >= 3 and len(fb) >= 3 and (fa in fb or fb in fa) for fa in a_forms for fb in b_forms):
            best = max(best, 0.8)
    return best


def _top_map() -> Dict[str, List[str]]:
    import json
    from pathlib import Path
    try:
        return json.loads((Path(__file__).with_name("category_top_map.json")).read_text(encoding="utf-8")).get("map") or {}
    except Exception as exc:                                      # noqa: BLE001
        logger.warning("[네이버 카테고리] 1단계 대응표 읽기 실패: %s", exc)
        return {}


def allowed_tops(cp_path: str) -> Optional[List[str]]:
    """쿠팡 경로 1단계 → 허용 네이버 1단계 목록. 경로가 리프 하나뿐이거나 표에 없으면 None(게이트 없음)."""
    if ">" not in str(cp_path or ""):
        return None
    top = str(cp_path).split(">")[0].strip()
    tops = _top_map().get(top)
    if tops is None:
        logger.info("[네이버 카테고리] 쿠팡 1단계 「%s」가 대응표에 없음 — 1단계 게이트 없이 비교", top)
    return tops


def _norm_seg_match(seg: str, target_norms: List[str]) -> float:
    """공백·구분자를 뺀 카테고리 한 칸 전체 일치(복사·동의어 포함) — 「백 팩」↔「백팩」이 토큰 분리로 0점이 되지 않게."""
    na = _core(_norm(seg))
    if len(na) < 2 or na in GENERIC:
        return 0.0
    a_forms = _expand_synonym_forms(na)
    best = 0.0
    for nb in target_norms:
        if not nb or len(nb) < 2 or nb in GENERIC:
            continue
        if na == nb:
            return 1.0
        if a_forms & _expand_synonym_forms(nb):
            best = max(best, 0.88)
    return best


def score_path(cp_path: str, whole: str, title: str = "") -> float:
    """쿠팡 경로(또는 리프 이름) ↔ 네이버 리프 전체 경로 점수 0~1.

    0.55 × 쿠팡 토큰이 네이버 경로에 덮인 비율(가중) + 0.35 × 네이버 리프 핵심 낱말이 쿠팡 토큰에 있나
    + 0.1 × 네이버 리프 핵심 낱말이 상품명에 있나 − 갈래 어긋남(여성↔남성 0.3 · 아이 말 없이 유아동 0.2).
    네이버 리프 핵심 낱말이 쿠팡 쪽에 없으면 0(상품명만으로는 정하지 않는다 — 「…상의와 스커트 투피스 세트」가 스커트로 가지 않게).
    """
    cp_segs = [x.strip() for x in str(cp_path or "").split(">") if x.strip()]
    nv_segs = [x.strip() for x in str(whole or "").split(">") if x.strip()]
    cp = path_tokens(cp_path)
    nv_all = [t for t, _w in path_tokens(whole)]
    leaf_core = [t for t, _w in path_tokens(nv_segs[-1])] if nv_segs else []
    nv_leaf_norm = _core(_norm(nv_segs[-1])) if nv_segs else ""
    if not cp or (not leaf_core and not nv_leaf_norm):
        return 0.0
    cp_seg_norms = [_core(_norm(s)) for s in cp_segs if _core(_norm(s))]
    nv_seg_norms = [_core(_norm(s)) for s in nv_segs if _core(_norm(s))]
    n_cp = len(cp_segs)
    weighted_hits = 0.0
    wsum = 0.0
    for i, seg in enumerate(cp_segs):
        w = 0.5 + 0.5 * (i / (n_cp - 1)) if n_cp > 1 else 1.0
        seg_hit = _norm_seg_match(seg, nv_seg_norms)
        for t in _TOK_SPLIT.split(seg):
            t = t.strip()
            if len(t) < 1 or t in GENERIC:
                continue
            wsum += w
            weighted_hits += w * max(_tok_match(t, nv_all), seg_hit)
    s1 = weighted_hits / (wsum or 1.0)
    cp_toks = [t for t, _w in cp]
    tok_s2 = max((_tok_match(t, cp_toks) for t in leaf_core), default=0.0)
    seg_s2 = _norm_seg_match(nv_segs[-1], cp_seg_norms) if nv_segs else 0.0
    s2 = max(tok_s2, seg_s2)
    tnorm = _norm(title)
    s3 = 0.0
    if tnorm:
        if (nv_leaf_norm and len(nv_leaf_norm) >= 2 and nv_leaf_norm in tnorm) or any(
            len(_core(t)) >= 2 and _core(t) in tnorm for t in leaf_core
        ):
            s3 = 1.0
        else:
            for t in leaf_core:
                forms = _expand_synonym_forms(t) | _expand_synonym_forms(_core(t))
                if any(len(_core(f)) >= 2 and _core(f) in tnorm for f in forms):
                    s3 = 0.88
                    break
    if s2 == 0.0:                                     # 네이버 리프 낱말을 쿠팡이 말하지 않았으면 근거 없음(상품명만으론 안 정한다)
        return 0.0
    said = str(cp_path or "") + " " + str(title or "")
    pen = 0.0
    if any(g in said for g in ("여성", "여자", "우먼")) and "남성" in whole and "여성" not in whole:
        pen += 0.3
    if any(g in said for g in ("남성", "남자", "맨즈")) and "여성" in whole and "남성" not in whole:
        pen += 0.3
    if any(k in whole for k in ("유아", "아동", "키즈", "신생아")) and not any(
            k in said for k in ("유아", "아동", "키즈", "아기", "베이비", "주니어", "신생아", "출산")):
        pen += 0.2
    return round(max(0.0, 0.55 * s1 + 0.35 * s2 + 0.1 * s3 - pen), 4)


score_leaf = score_path          # Y7-C 이름 호환(리프 이름 하나도 경로 한 칸으로 받는다)


def _leaf_match_tier(cp_path: str, whole: str) -> int:
    cp_leaf_raw = str(cp_path or "").split(">")[-1]
    nv_leaf_raw = str(whole or "").split(">")[-1]
    cp_norm = _norm(cp_leaf_raw)
    nv_norm = _norm(nv_leaf_raw)
    if cp_norm and nv_norm and cp_norm == nv_norm:
        return 3
    cp_leaf = {_core(t) for t, _w in path_tokens(cp_leaf_raw)}
    nv_leaf = {_core(t) for t, _w in path_tokens(nv_leaf_raw)}
    if cp_leaf and nv_leaf:
        if nv_leaf == cp_leaf:
            return 2
        if nv_leaf < cp_leaf:
            return 1
    return 0


def _has_conflict_penalty(cp_path: str, whole: str, title: str = "") -> bool:
    said = str(cp_path or "") + " " + str(title or "")
    if any(g in said for g in ("여성", "여자", "우먼")) and "남성" in whole and "여성" not in whole:
        return True
    if any(g in said for g in ("남성", "남자", "맨즈")) and "여성" in whole and "남성" not in whole:
        return True
    if any(k in whole for k in ("유아", "아동", "키즈", "신생아")) and not any(
            k in said for k in ("유아", "아동", "키즈", "아기", "베이비", "주니어", "신생아", "출산")):
        return True
    return False


def _has_exact_leaf_match(cp_path: str, whole: str) -> bool:
    return _leaf_match_tier(cp_path, whole) >= 1


def rank(cp_path: str, title: str = "", *, limit: int = 3) -> List[Dict]:
    """네이버 리프 상위 `limit`개 `[{id, name, score}]` — 쿠팡 1단계 대응표 밖은 뺀다. 트리를 못 받았으면 빈 목록."""
    t = tree() or {}
    if not cp_path or not t.get("leaves"):
        return []
    tops = allowed_tops(cp_path)
    scored = []
    for cid, whole in t["leaves"].items():
        if tops is not None and str(whole).split(">")[0] not in tops:
            continue
        sc = score_path(cp_path, whole, title)
        if sc > 0:
            tier = _leaf_match_tier(cp_path, whole)
            penalized = _has_conflict_penalty(cp_path, whole, title)
            full_exact = tier if (tier >= 2 and not penalized) else 0
            literal_leaf = 1 if (
                str(cp_path or "").split(">")[-1].strip()
                and str(cp_path or "").split(">")[-1].strip() == str(whole or "").split(">")[-1].strip()
            ) else 0
            subset_exact = 1 if (tier == 1 and not penalized) else 0
            scored.append((full_exact, sc, literal_leaf, subset_exact, len(whole), cid, whole))
    scored.sort(key=lambda x: (-x[0], -x[1], -x[2], -x[3], x[4], x[6]))
    picked = scored if limit <= 0 else scored[:limit]
    return [{"id": cid, "name": whole, "score": sc} for _fe, sc, _ll, _se, _l, cid, whole in picked]


def _predict_input(p: dict) -> Tuple[str, str]:
    """쿠팡 예측에 넣을 (상품명, 설명) — 한국어 상품명(등록 몸통의 「[해외직구] 」 머리표는 뗀다)과 설명.

    사전검증(`title_ko`)과 등록(`[해외직구] ` + 같은 이름)이 **같은 이름**이 되게 한다 — 그래야 기억해 둔 답을 같이 쓴다.
    설명은 한자·가나가 섞이면 뺀다(번역 전 원문 잡음)."""
    name = (str(p.get("title_ko") or "").strip()
            or re.sub(r"^\s*\[[^\]]*\]\s*", "", str(p.get("title") or "")).strip())
    name = strip_gift(name) or name                # Y14 R2: 쿠팡 등록(`category_for`)과 같은 재료 — 증정품이 예측을 끌지 않게
    name = strip_brand(name, str(p.get("brand") or p.get("brand_name") or "")) or name   # 12-01 감독 2: 브랜드 낱말이 카테고리로 먹지 않게
    raw = str(p.get("description_ko") or p.get("description") or p.get("description_html") or "")
    desc = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", raw)).strip()[:300]
    if _HANJA_KANA.search(desc):
        desc = ""
    return name, desc


def _suggest_cache_get(name: str) -> Optional[dict]:
    try:
        return (_store().state_get(SUGGEST_KEY) or {}).get(name)
    except Exception:
        return None


def _suggest_cache_put(name: str, row: dict) -> None:
    try:
        st = _store()
        cur = st.state_get(SUGGEST_KEY) or {}
        if len(cur) > 500:                                        # 오래된 것부터 버린다(넣은 순서)
            for k in list(cur)[: len(cur) - 400]:
                cur.pop(k, None)
        cur[name] = row
        st.state_set(SUGGEST_KEY, cur)
    except Exception as exc:                                      # noqa: BLE001
        logger.warning("[네이버 카테고리] 추천 기억 저장 실패: %s", exc)


def coupang_guess(p: dict) -> dict:
    """쿠팡 예측 `{id, name, why}` — 키가 없거나 실패하면 id·name 빈칸 + 사유."""
    name, desc = _predict_input(p)
    if not name:
        return {"id": "", "name": "", "why": "상품명이 없어요"}
    try:
        from src.channel_sync.coupang_uploader import make_uploader
        up, _acct = make_uploader()
        if not (up.access_key and up.secret_key):
            return {"id": "", "name": "", "why": "쿠팡 키가 없어 쿠팡 예측을 쓰지 못했어요"}
        r = up.predict(name, desc)
    except Exception as exc:                                      # noqa: BLE001
        return {"id": "", "name": "", "why": f"쿠팡 예측 오류 — {type(exc).__name__}: {str(exc)[:80]}"}
    if not r.get("name"):
        return {"id": r.get("id", ""), "name": "", "path": "", "why": "쿠팡 예측이 카테고리 이름을 돌려주지 않았어요"
                + (f"({r.get('why')})" if r.get("why") else "")}
    # Y7-E: 예측 ID의 전체 경로(쿠팡 노출 카테고리 표, 백그라운드 하루 1회). 표가 아직 없으면 리프 이름만.
    try:
        from src.uploaders.coupang_categories import path_of
        path = path_of(r.get("id", ""))
    except Exception:
        path = ""
    if is_book_guess(path, r["name"], name):
        return {"id": "", "name": "", "path": "", "why": f"쿠팡 예측이 「{path or r['name']}」인데 상품명에 책 낱말이 없어 쓰지 않아요"}
    out = {"id": r.get("id", ""), "name": r["name"], "path": path, "why": ""}
    # Y11O-1(오너): 상품명 리클라이너·라운지·안락·오토만 + 의자류 예측 → 쿠팡 안락의자(쿠팡 등록과 같은 규칙)
    from src.uploaders.category_rules import coupang_fix
    fx = coupang_fix(p, out["id"])
    if fx:
        out.update(id=fx["id"], name=fx["name"], path=fx["path"] or path, rule_why=fx["why"],
                   predicted={"id": r.get("id", ""), "name": r["name"], "path": path})
    return out


def suggest(product: dict) -> dict:
    """쿠팡 예측 다리 — `{id, name, score, coupang, candidates, why}`.

    id가 있으면 자동 지정(점수 ≥ auto_min · 2등과 차 ≥ auto_margin — 또는 사실상 단독 후보: 점수 ≥ sole_min · 차 ≥ 0.3),
    없으면 candidates(최대 3)로 고르게 한다.
    같은 상품명은 저장해 둔 답을 쓴다(사전검증·등록이 같은 답 — 쿠팡에 두 번 묻지 않는다). 트리를 못 받았으면 기억하지 않는다.
    """
    p = product or {}
    name, _desc = _predict_input(p)
    if not name:
        return {"id": "", "name": "", "score": 0.0, "coupang": "", "candidates": [], "why": "상품명이 없어요"}
    hit = _suggest_cache_get(name)
    if p.get("coupang_category_no_override"):          # 오너가 쿠팡 상품명 규칙을 되돌린 상품 — 기억 말고 지금 계산
        return compute_suggestion(p, remember=False)
    if hit and (hit.get("id") or hit.get("candidates") or hit.get("coupang")):
        # Z9: 쿠팡 경로 표 없이(리프 이름만) 낸 추정이면, 표가 들어온 뒤엔 다시 계산한다(추정을 굳히지 않는다).
        if not (hit.get("estimated") and _coupang_paths_ready()):
            return dict(hit)
    return compute_suggestion(p, remember=True)


def _coupang_paths_ready() -> bool:
    try:
        from src.uploaders.coupang_categories import table as _ctable
        return bool((_ctable() or {}).get("paths"))
    except Exception:
        return False


_FIXED: dict = {"mtime": None, "map": {}}


def fixed_map() -> Dict[str, dict]:
    """Y11-O 쿠팡 리프 → 네이버 리프 고정 매핑표(`naver_category_map.json`) — 키 = 쿠팡 displayCategoryCode."""
    import json
    from pathlib import Path
    f = Path(__file__).with_name("naver_category_map.json")
    try:
        mt = f.stat().st_mtime
        if _FIXED["mtime"] != mt:
            _FIXED.update(mtime=mt, map=json.loads(f.read_text(encoding="utf-8")).get("map") or {})
    except Exception as exc:                                      # noqa: BLE001
        logger.warning("[네이버 카테고리] 고정 매핑표 읽기 실패: %s", exc)
    return _FIXED["map"]


def fixed_for(coupang_id: str, coupang_path: str = "") -> Optional[dict]:
    """쿠팡 예측(ID, 없으면 전체 경로) → 매핑표 한 줄 또는 None."""
    m = fixed_map()
    row = m.get(str(coupang_id or "").strip())
    if row is None and coupang_path:
        row = next((r for r in m.values() if r.get("coupang") == str(coupang_path).strip()), None)
    return row


def compute_suggestion(p: dict, *, remember: bool = False) -> dict:
    """기억(캐시)을 보지 않고 지금 계산 — 관리자 표(운영 상품명 일괄)는 이걸로, 사전검증·등록은 `suggest`."""
    name, _desc = _predict_input(p or {})
    if not name:
        return {"id": "", "name": "", "score": 0.0, "coupang": "", "candidates": [], "why": "상품명이 없어요"}
    if not (tree() or {}).get("leaves"):                          # 맞춰 볼 목록이 없으면 쿠팡에 묻지도 않는다
        return {"id": "", "name": "", "score": 0.0, "coupang": "", "candidates": [],
                "why": "네이버 카테고리 목록을 받지 못해 자동 추천을 못 했어요"}
    g = coupang_guess(p)
    cp = g.get("path") or g.get("name", "")
    out = {"id": "", "name": "", "score": 0.0, "coupang": g.get("name", ""), "coupang_id": g.get("id", ""),
           "coupang_path": g.get("path", ""), "candidates": [], "why": g.get("why", ""),
           # Z9: 쿠팡 전체 경로 표(백그라운드)가 아직 없어 **리프 이름만**으로 맞춘 결과 — 화면에 「추정」으로 표시
           "estimated": bool(g.get("name")) and not g.get("path")}
    if not g.get("name"):
        return out
    leaves = (tree() or {}).get("leaves") or {}
    if g.get("rule_why"):
        out["coupang_rule"] = {"why": g["rule_why"], "predicted": g.get("predicted") or {}}
    from src.uploaders.category_rules import naver_fix
    nf = naver_fix(p, g.get("id", ""))
    if nf and nf["id"] in leaves:
        # Y11O-1(오너): 리클라이너·라운지·안락·오토만 — 라운지 신호가 있으면 인테리어의자, 없으면 안락의자
        out.update(id=nf["id"], name=leaves[nf["id"]], score=1.0, mapped=True, why="", map_why=nf["why"],
                   alts=[{"id": a, "name": leaves[a]} for a in nf["alt"] if a in leaves])
        if remember:
            _suggest_cache_put(name, out)
        logger.info("[네이버 카테고리] 상품명 규칙 %s → %s", nf["why"], leaves[nf["id"]])
        return out
    fx = fixed_for(g.get("id", ""), g.get("path", ""))
    if fx and str(fx.get("naver")) in leaves:
        # Y11-O(오너): 고정 매핑표에 있는 쿠팡 리프면 점수 비교 없이 바로 채운다(같이 보여 줄 다른 후보 = alt)
        nid = str(fx["naver"])
        out.update(id=nid, name=leaves[nid], score=1.0, mapped=True, why="",
                   alts=[{"id": str(a), "name": leaves[str(a)]} for a in fx.get("alt") or [] if str(a) in leaves])
        if remember:
            _suggest_cache_put(name, out)
        logger.info("[네이버 카테고리] 쿠팡 「%s」 → 고정 매핑표 %s", cp, leaves[nid])
        return out
    if fx:
        logger.warning("[네이버 카테고리] 고정 매핑표의 네이버 ID %s가 트리에 리프로 없음 — 점수 비교로", fx.get("naver"))
    raw_ranked = rank(cp, name, limit=0)
    top = [c for c in raw_ranked if c["score"] >= 0.25][:3]   # 거의 안 닮은 후보는 보이지 않는다
    if not top:
        out["why"] = f"쿠팡 예측 「{cp}」와 닮은 네이버 카테고리가 없어요"
        if remember:
            _suggest_cache_put(name, out)
        return out
    # 2등 점수는 보이기 기준(0.25) 아래 후보까지 포함해 잰다 — 숨긴 경쟁 후보 때문에 격차가 부풀면 안 된다
    second = max((c["score"] for c in raw_ranked[1:]), default=0.0)
    gap = top[0]["score"] - second
    if (top[0]["score"] >= auto_min() and gap >= auto_margin()) or (top[0]["score"] >= sole_min() and gap >= 0.25):
        out.update(id=top[0]["id"], name=top[0]["name"], score=top[0]["score"])
    else:
        if len(top) >= 2 and len({c["name"].split(">")[0] for c in top}) == len(top):
            # Y7-E: 후보가 전부 다른 1단계 — 갈래부터 갈린다. Y11-O(오너): 실패로 두지 않고 후보를 남겨 AI(상품명·사진)가 하나 고른다
            #   (사전검증 AI 자동수정 「카테고리」 — 고른 것 + 다른 후보 2개를 같이 보인다).
            out["candidates"] = top
            out["split"] = True
            out["why"] = (f"쿠팡 예측 「{cp}」로는 네이버 1단계부터 갈려요("
                          + " · ".join(c["name"].split(">")[0] for c in top) + ") — AI가 상품명·사진으로 하나 골라요")
            if remember:
                _suggest_cache_put(name, out)
            return out
        out["candidates"] = top
        out["why"] = (f"쿠팡 예측 「{cp}」와 딱 맞는 네이버 카테고리를 하나로 정하지 못했어요"
                      f"(1등 {top[0]['score']:.2f}" + (f" · 2등 {second:.2f}" if len(top) > 1 else "") + ")")
    if remember:
        _suggest_cache_put(name, out)
    logger.info("[네이버 카테고리] 쿠팡 예측 「%s」 → %s", cp,
                out["name"] or "후보 " + " / ".join(c["name"] for c in top))
    return out


# ── 학습: 오너가 고른 리프를 상품명 낱말에 붙여 둔다 ────────────────────────────────────────────────

def scope_for(product: Optional[dict] = None) -> str:
    """학습 범위 — 오너 서버 공유 마켓 사용자(관리자·가족)는 한 벌(`shared`), 그 밖은 셀러별(`s:<id>`)."""
    p = product or {}
    if p.get("cat_scope"):
        return str(p["cat_scope"])
    sid = ""
    try:
        from flask import has_request_context, session
        if has_request_context():
            from src.seller_console.market_pick import session_is_shared
            if session_is_shared():
                return "shared"
            sid = str(session.get("user_id") or session.get("user_email") or "")
    except Exception:
        pass
    return "s:" + (sid or str(p.get("seller_id") or "") or "default")


def learn(scope: str, title: str, cid: str) -> None:
    """상품명 낱말마다 이 리프 한 표. 같은 상품명 자체도 기억한다(다시 들어오면 그대로)."""
    cid = str(cid or "").strip()
    if not cid:
        return
    key = LEARN_KEY + str(scope or "s:default")
    try:
        st = _store()
        cur = st.state_get(key) or {}
        tok = cur.setdefault("tok", {})
        for w in tokens(title):
            row = tok.setdefault(w, {})
            row[cid] = int(row.get(cid) or 0) + 1
        exact = cur.setdefault("exact", {})
        exact[_norm(re.sub(r"^\s*\[[^\]]*\]\s*", "", str(title or "")))] = cid
        st.state_set(key, cur)
    except Exception as exc:                                      # noqa: BLE001
        logger.warning("[네이버 카테고리] 학습 저장 실패: %s", exc)


def learned(scope: str, title: str) -> str:
    """기억에서 리프 — 같은 상품명이면 그대로, 아니면 **낱말 2개 이상이 같은 리프**를 가리키고 다른 리프와 비기지 않을 때만."""
    try:
        cur = _store().state_get(LEARN_KEY + str(scope or "s:default")) or {}
    except Exception:
        return ""
    ex = (cur.get("exact") or {}).get(_norm(re.sub(r"^\s*\[[^\]]*\]\s*", "", str(title or ""))))
    if ex:
        return str(ex)
    votes: Dict[str, float] = {}
    for w in tokens(title):
        row = (cur.get("tok") or {}).get(w) or {}
        if not row:
            continue
        tot = sum(int(v) for v in row.values()) or 1
        for cid, n in row.items():                                # 여러 리프를 가리키는 낱말은 나눠서 센다
            votes[cid] = votes.get(cid, 0.0) + int(n) / tot
    if not votes:
        return ""
    best = sorted(votes.items(), key=lambda x: -x[1])
    if best[0][1] >= 2 and (len(best) == 1 or best[0][1] - best[1][1] >= 1):
        return best[0][0]
    return ""


#: Y14-4(10-20 리브러쉬 구강스프레이 → 네이버 「패션잡화>패션소품>키링」): 상품명의 **증정품**이 카테고리 낱말로 잡혔다
#:   (「… 더블기획 15ml 3종 택1 (과일키링 증정)」). 카테고리를 고를 때만 증정·사은품 묶음을 뺀다(상품명 자체는 그대로).
_GIFT_GROUP = re.compile(r"[\(\[（【][^\)\]）】]*(?:증정|사은품|선물|덤|赠|送|gift)[^\)\]）】]*[\)\]）】]", re.I)
_GIFT_WORD = re.compile(r"[\w·+&]+\s*(?:증정|사은품\s*증정|무료\s*증정)", re.I)


_BOOK_SIGNAL = re.compile(r"책|도서|에세이|소설|만화|코믹스|그림책|잡지|매거진|교재|문제집|수험서|참고서|ISBN|저자|지음|옮김|출판|단행본|전집|"
                          r"\bbook\b|\bnovel\b|\bmagazine\b", re.I)


def is_book_guess(path: str, leaf: str, title: str) -> bool:
    """Y14 R2(리브러쉬 구강스프레이 → 쿠팡 예측 「도서>국내도서>건강 취미>건강에세이/건강기타」) — 예측이 도서인데
    상품명에 책 낱말이 하나도 없으면 참(그 예측은 버린다). 경로를 모르면 리프 이름에 「도서」가 든 경우만 본다."""
    p = str(path or "").strip()
    book = p.startswith("도서") if p else "도서" in str(leaf or "")
    return book and not _BOOK_SIGNAL.search(str(title or ""))


def strip_gift(title: str) -> str:
    t = _GIFT_GROUP.sub(" ", str(title or ""))
    t = _GIFT_WORD.sub(" ", t)
    return re.sub(r"\s{2,}", " ", t).strip()


#: 한글 첫소리 → 그 소리로 시작하는 로마자(브랜드 음역 짝 알아보기 — 「트레이백스 TRAYVAX」·「토라스 TORRAS」)
_CHO_LATIN = {"ㄱ": "GK", "ㄲ": "GK", "ㄴ": "N", "ㄷ": "DT", "ㄸ": "DT", "ㄹ": "RL", "ㅁ": "M", "ㅂ": "BV", "ㅃ": "BP", "ㅅ": "SC",
              "ㅆ": "S", "ㅇ": "AEIOUWY", "ㅈ": "JZG", "ㅉ": "JZ", "ㅊ": "C", "ㅋ": "KCQ", "ㅌ": "T", "ㅍ": "PF", "ㅎ": "H"}
_CHO = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"


def _cho(ch: str) -> str:
    o = ord(ch) - 0xAC00
    return _CHO[o // 588] if 0 <= o < 11172 else ""


def strip_brand(title: str, brand: str = "") -> str:
    """오너 12-01 감독 2 — 카테고리 판정에서 **브랜드 칸을 뺀다**. 「트레이백스 TRAYVAX 카드지갑」이 정본 사전의 「트레이」에 걸려
    「주방잡화>쟁반」이 됐다(블루호스트 nv_register CATMAP · 운영 12-01 확인). 브랜드를 알면 그 낱말과 바로 앞 한글 음역 한 낱말을 뺀다.
    모르면 맨 앞 「한글 낱말 + 로마자 대문자 낱말(4자 이상)」이 같은 소리로 시작할 때만(음역 짝) 뺀다 — 「카드지갑 TRAYVAX」는 안 뺀다."""
    t = str(title or "")
    b = str(brand or "").strip()
    if b and len(b) >= 2:
        m = re.search(r"(?:(?<=\s)|^)(?:([가-힣]{2,})\s+)?" + re.escape(b) + r"(?![A-Za-z0-9])", t, re.I)
        if m:
            t = (t[:m.start()] + " " + t[m.end():])
            return re.sub(r"\s{2,}", " ", t).strip() or str(title or "")
        # 브랜드 로마자가 이름에 없고 맨 앞이 그 음역 한 낱말뿐(「토라스 Product 1 …」·브랜드 TORRAS) — 같은 소리로 시작할 때만
        m = re.match(r"^\s*(?:\[[^\]]*\]\s*)?([가-힣]{2,})(?=\s)", t)
        if m and b[0].upper() in _CHO_LATIN.get(_cho(m.group(1)[0]), ""):
            t = t[:m.start(1)] + t[m.end(1):]
            return re.sub(r"\s{2,}", " ", t).strip() or str(title or "")
    m = re.match(r"^\s*(?:\[[^\]]*\]\s*)?([가-힣]{2,})\s+([A-Z][A-Z0-9&'.-]{3,})(?![a-z])", t)
    if m and m.group(2)[0] in _CHO_LATIN.get(_cho(m.group(1)[0]), ""):
        t = t[:m.start(1)] + t[m.end(2):]
    return re.sub(r"\s{2,}", " ", t).strip() or str(title or "")


def pick(product: dict) -> Tuple[str, str]:
    """`(leafCategoryId, 출처)` — 출처: manual(오너 지정) · learned(오너가 고른 기록) · pattern(정본 사전 매칭) ·
    coupang(쿠팡 예측 다리) · ""(못 정함). 등록·사전검증·카드가 **이 한 함수**로 정한다."""
    from src.uploaders.naver_uploader import NaverSmartStoreUploader as SS
    p = product or {}
    manual = str(p.get("naver_category_id") or "").strip()
    if manual:
        # Y11-O: 고정 매핑표·AI가 적어 둔 값이면(오너가 고른 게 아니면) 출처를 그대로 — 카드가 「지정」이 아니라 「자동」으로
        fx = p.get("naver_category_auto") if isinstance(p.get("naver_category_auto"), dict) else (
            ((p.get("ai_fixes") or {}).get("naver_category") or {}) if isinstance(p.get("ai_fixes"), dict) else {})
        if fx and str(fx.get("after") or "") == manual:
            return manual, ("map" if fx.get("provider") == "map" else "ai")
        return manual, "manual"
    brand = str(p.get("brand") or p.get("brand_name") or "")
    title = strip_gift(p.get("title_ko") or p.get("title") or "")
    hit = learned(scope_for(p), title)
    if hit:
        return hit, "learned"
    hit = SS.match_category(strip_brand(strip_gift(p.get("title") or p.get("title_ko") or ""), brand))
    if hit:
        return hit, "pattern"
    if p.get("naver_category_no_auto"):
        return "", ""                         # Y11-O: 오너가 자동 카테고리를 「되돌리기」 했다 — 다시 자동으로 채우지 않는다
    s = suggest(p)
    if not s.get("id"):
        return "", ""
    return s["id"], ("map" if s.get("mapped") else "coupang")


def describe(product: dict) -> dict:
    """카드·사전검증이 보일 한 줄 재료 `{id, name, source, label, candidates, why, change_url}`."""
    p = product or {}
    cid, src = pick(p)
    out = {"id": cid, "name": name_of(cid) if cid else "", "source": src, "label": SOURCE_LABEL.get(src, ""),
           "candidates": [], "why": "", "coupang": "", "change_url": picker_url(str(p.get("item_id") or "")),
           "estimated": False}
    if not cid:
        s = suggest(p)
        out.update(candidates=[{"id": c["id"], "name": c["name"]} for c in s.get("candidates") or []],
                   why=s.get("why", ""), coupang=s.get("coupang", ""), estimated=bool(s.get("estimated")))
    elif src in ("coupang", "map", "ai"):
        s = suggest(p)
        out["coupang"] = s.get("coupang", "")
        out["alts"] = list(s.get("alts") or [])
        out["name"] = out["name"] or s.get("name", "")
        out["estimated"] = bool(s.get("estimated"))
    return out


def hold(product: dict, *, account: str = "") -> Optional[Dict[str, str]]:
    """보류 `{code, line}` 또는 None. 판정 못 함(트리 없음)은 막지 않는다."""
    cid, src = pick(product)
    if not cid:
        s = suggest(product)
        if s.get("candidates"):
            return {"code": REASON_CANDIDATES,
                    "line": f"네이버 카테고리를 하나로 정하지 못했어요 — 아래 후보 {len(s['candidates'])}개 중 하나를 눌러 주세요"
                            + (f"(쿠팡 예측 「{s['coupang']}」)" if s.get("coupang") else ""),
                    "candidates": [{"id": c["id"], "name": c["name"]} for c in s["candidates"]]}
        return {"code": REASON_UNSET,
                "line": "네이버 카테고리를 정하지 못했어요 — 카테고리를 다시 지정하세요(카테고리 지정 →)"
                        + (f" · {s['why']}" if s.get("why") else "")}
    st = leaf_state(cid, account=account)
    if st == "not_leaf":
        return {"code": REASON_NOT_LEAF,
                "line": f"네이버 카테고리 {cid}는 하위 분류가 있는 상위 카테고리예요(리프 아님) — 카테고리를 다시 지정하세요(카테고리 지정 →)"}
    if st == "unknown_id":
        return {"code": REASON_NOT_LEAF,
                "line": f"네이버 카테고리 {cid}가 네이버 목록에 없어요 — 카테고리를 다시 지정하세요(카테고리 지정 →)"}
    if src != "manual":
        # 오너 11-30 감독 3: 자동으로 정한 리프가 상품명·관리 코드의 뚜렷한 갈래와 어긋나면 보낸 뒤엔 못 고친다 — 보내기 전에 보류.
        #   판정은 카테고리 전수(`ss_category_audit`)와 같은 함수 · 강한 단서만(애매하면 안 걸림) · 오너가 직접 고른 리프는 오너 뜻.
        path = name_of(cid)
        if path:
            from src.services import ss_category_audit as _CA
            p = product or {}
            mm = _CA.mismatch(p.get("title") or p.get("title_ko") or "", path,
                              str(p.get("seller_code") or p.get("sku") or ""))
            if mm:
                return {"code": REASON_MISMATCH,
                        "line": f"네이버 카테고리 「{path}」가 상품과 안 맞아요({mm['why']} → 「{mm['want_root']}」 아래여야) — "
                                f"카테고리를 다시 지정하세요(카테고리 지정 →)"}
    return None


def reset() -> None:
    """테스트·진단용 — 메모리 캐시만 비운다(저장본은 그대로)."""
    with _LOCK:
        _MEM.update(at=0.0, data=None)
        _REFRESH.update(thread=None, last_fail=0.0, last_ok=0.0)


def boot_refresh() -> bool:
    """워커 부팅 직후 1회 — 저장본이 없거나 하루 지났으면 백그라운드로 받기 시작(요청은 기다리지 않는다)."""
    import os
    if not BACKGROUND or os.getenv("PYTEST_CURRENT_TEST"):
        return False
    try:
        d = _MEM["data"] or _store().state_get(STATE_KEY) or None
    except Exception:
        d = None
    if d and time.time() - float(d.get("fetched_at") or 0) < TTL_SEC:
        with _LOCK:
            _MEM["data"] = _MEM["data"] or d
        return False
    return start_background_refresh()


def picker_url(item_id: str) -> str:
    return f"/seller/collect/{item_id}/naver-category" if item_id else ""
