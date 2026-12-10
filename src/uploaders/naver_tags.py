"""감독 12-08 밤 14b — 네이버가 거부한 **판매자 태그만** 빼고 다시 보내기.

배경(12-08 셰고가 값 올려 켜기 실패 3건): 값만 바꾸려 했는데 네이버가
「태그로 등록할 수 없는 단어가 포함되었습니다. (태그명: extra)」로 거부했다. 원상품 수정은 조회한 몸통을 통째로 다시 보내는 꼴이라,
예전에 붙여 둔 태그 낱말을 네이버가 지금은 안 받으면 **다른 칸을 고치려는 요청도 전부 막힌다**.

규칙
- 거부 응답에 적힌 태그 이름만 뺀다(그 밖의 태그·몸통은 조회한 값 그대로).
- 한 요청에 **한 번만** 다시 보낸다. 두 번째도 막히면 그대로 실패(원문을 남긴다).
- 뺀 태그는 줄마다 적는다(`ss_tag_drop:{스토어}` — 낱말·코드·시각) → 되돌릴 근거. 값·손님 정보는 없다.
- 같은 상품에서 전에 거부됐던 태그는 다시 보낼 때 같이 뺀다(태그가 둘 이상 걸린 상품이 한 번에 하나씩만 알려 줄 때 제자리걸음하지 않게).
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

KEY = "ss_tag_drop:{}"
MARK = "태그로 등록할 수 없는 단어"
#: 감독 12-10 낮 4: 같은 거부인데 문구가 다른 꼴 — 「유효하지 않는 판매자 입력 태그 코드 (코드: 189598 태그명: 포터가방) 입니다.」
#   (12-10 고코스모스 값 맞추기 30%↑ 50건 중 2건이 이 문구로 실패 — 앞 문구만 알아봐서 태그를 빼고 다시 보내지 못했다.)
MARKS = (MARK, "유효하지 않는 판매자 입력 태그")
_NAME_RE = re.compile(r"태그명\s*[:：]\s*([^)）]+)[)）]")
_CODE_RE = re.compile(r"코드\s*[:：]\s*(\d+)\s*태그명")


def _st():
    from src.db import image_translate_queue_pg as st
    return st


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _norm(s) -> str:
    return re.sub(r"\s+", "", str(s or "")).lower()


def rejected_tags(text) -> List[str]:
    """거부 응답(원문·오류 글)에서 태그 이름들. 태그 거부가 아니면 []."""
    t = str(text or "")
    if not any(m in t for m in MARKS):
        return []
    out: List[str] = []
    for m in _NAME_RE.finditer(t):
        for name in re.split(r"[,，]", m.group(1)):
            name = name.strip().strip("\"'「」")
            if name and name not in out:
                out.append(name)
    return out


def rejected_codes(text) -> List[str]:
    """거부 응답에 태그 **코드**가 같이 적혀 있으면 그 코드들(이름 표기가 몸통과 조금 달라도 같은 태그를 집으려고). 없으면 []."""
    t = str(text or "")
    if not any(m in t for m in MARKS):
        return []
    out: List[str] = []
    for m in _CODE_RE.finditer(t):
        if m.group(1) not in out:
            out.append(m.group(1))
    return out


def _seller_tags(body: Dict) -> Optional[List]:
    seo = (((body or {}).get("originProduct") or {}).get("detailAttribute") or {}).get("seoInfo")
    tags = (seo or {}).get("sellerTags") if isinstance(seo, dict) else None
    return tags if isinstance(tags, list) else None


def drop(body: Dict, names: List[str], codes: Optional[List[str]] = None) -> Tuple[Dict, List[Dict]]:
    """`body`(보낼 몸통)에서 이름이 `names`이거나 코드가 `codes`인 판매자 태그만 뺀 **새 몸통**과 뺀 태그 목록(`[{text, code}]`). 못 찾으면 (body, [])."""
    tags = _seller_tags(body)
    want = {_norm(n) for n in names or [] if _norm(n)}
    want_code = {str(c) for c in codes or [] if str(c)}
    if not tags or not (want or want_code):
        return body, []
    keep, gone = [], []
    for t in tags:
        text = t.get("text") if isinstance(t, dict) else t
        code = str(t.get("code")) if isinstance(t, dict) and t.get("code") not in (None, "") else ""
        if _norm(text) in want or (code and code in want_code):
            gone.append({"text": str(text), "code": (t.get("code") if isinstance(t, dict) else None)})
        else:
            keep.append(t)
    if not gone:
        return body, []
    op = dict(body["originProduct"])
    da = dict(op["detailAttribute"])
    da["seoInfo"] = {**da["seoInfo"], "sellerTags": keep}
    op["detailAttribute"] = da
    return {**body, "originProduct": op}, gone


def carry(row: Dict, r) -> Dict:
    """`_modify_origin` 결과(또는 그 결과를 실은 줄) `r`에 `tags_dropped`가 있으면 `row`에 실어 그대로 돌려준다.

    감독 12-10 오후 6: 「거부된 태그만 빼고 한 번 더」는 `_modify_origin` 한 곳에 있고 원상품 몸통을 고치는 모든 길이 그곳을 지난다.
    줄마다 「무슨 태그를 뺐나」를 남기는 것도 이 한 함수로 — 값 맞추기 · 판매 재개 · 카테고리 · 출고지 · 대표 사진 · 값 올려 켜기."""
    td = r.get("tags_dropped") if isinstance(r, dict) else None
    if td and isinstance(row, dict):
        row["tags_dropped"] = [str(x) for x in td]
    return row


def log(store: str) -> Dict:
    """`{origin_no: {dropped: [{text, code, at}], rejected: [낱말…], name}}` — 줄마다 뺀 태그 · 거부됐던 태그."""
    try:
        return dict((_st().state_get(KEY.format(store)) or {}).get("rows") or {})
    except Exception as exc:                                       # noqa: BLE001 — 기록을 못 읽어도 보내기는 그대로
        logger.warning("태그 기록 못 읽음: %s", type(exc).__name__)
        return {}


def known_rejected(store: str, origin_no: str) -> List[str]:
    return list((log(store).get(str(origin_no)) or {}).get("rejected") or [])


def remember(store: str, origin_no: str, *, rejected: Optional[List[str]] = None, dropped: Optional[List[Dict]] = None, name: str = "") -> None:
    """거부된 태그 이름·실제로 빼고 보낸 태그를 줄에 적는다(같은 낱말은 한 번만)."""
    try:
        rows = log(store)
        r = dict(rows.get(str(origin_no)) or {})
        rej = list(r.get("rejected") or [])
        for n in rejected or []:
            if n not in rej:
                rej.append(n)
        dr = list(r.get("dropped") or [])
        have = {_norm(d.get("text")) for d in dr}
        at = _now()
        for d in dropped or []:
            if _norm(d.get("text")) not in have:
                dr.append({**d, "at": at})
                have.add(_norm(d.get("text")))
        rows[str(origin_no)] = {**r, "rejected": rej, "dropped": dr, **({"name": str(name)[:60]} if name else {})}
        _st().state_set(KEY.format(store), {"rows": rows, "at": at})
    except Exception as exc:                                       # noqa: BLE001
        logger.warning("태그 기록 못 적음: %s", type(exc).__name__)


def listing(store: str) -> List[Dict]:
    """화면용 — 태그를 빼고 보낸 줄(뺀 게 있는 줄만) `[{origin_no, name, tags: [낱말…], at}]` 최근 것부터."""
    out = []
    for o, r in log(store).items():
        dr = [d for d in (r.get("dropped") or []) if isinstance(d, dict)]
        if dr:
            out.append({"origin_no": o, "name": r.get("name") or "", "tags": [d.get("text") for d in dr],
                        "at": max(str(d.get("at") or "") for d in dr)})
    return sorted(out, key=lambda x: x["at"], reverse=True)


def restore_change(store: str, origin_no: str):
    """되돌리기 재료 — 뺀 태그를 다시 붙이는 `mutate`(원상품 몸통 → 바꿀 칸). 뺀 기록이 없으면 None.
    (네이버가 그 낱말을 여전히 안 받으면 다시 거부된다 — 그건 네이버 원문 그대로 실패로 남는다.)"""
    dr = [d for d in ((log(store).get(str(origin_no)) or {}).get("dropped") or []) if isinstance(d, dict)]
    if not dr:
        return None

    def mutate(op):
        da = dict(op.get("detailAttribute") or {})
        seo = dict(da.get("seoInfo") or {})
        tags = list(seo.get("sellerTags") or [])
        have = {_norm(t.get("text") if isinstance(t, dict) else t) for t in tags}
        add = [{k: v for k, v in (("code", d.get("code")), ("text", d.get("text"))) if v is not None} for d in dr if _norm(d.get("text")) not in have]
        if not add:
            return None
        seo["sellerTags"] = tags + add
        da["seoInfo"] = seo
        return {"detailAttribute": da}
    return mutate
