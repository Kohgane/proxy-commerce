"""오너 11-30 감독 3 — 스마트스토어 카테고리 오매칭 전수 + 고칠 목록(읽기만 · 전송 0).

운영: 셰고가 반려동물 용품(관리 코드 `PT-CLOUD7/MIACARA/MUNGOMAUD/FOUNDMY-`)이 「화장품/미용>네일케어>네일아트」 —
05-17 등록 때부터(블루호스트 기록 06-19·08-06·08-30 · 08-30 스냅샷 211개). 11-29 보고의 「11-09 23:47~23:58」은 수정 시각이었다.

판정은 **강한 단서만**(오탐을 줄이려고 — 애매하면 안 걸린다):
  · 반려동물: 관리 코드 `PT-CLOUD7/MIACARA/MUNGOMAUD/FOUNDMY-` · 반려동물 브랜드 이름 · 또는 상품명에 **동물 말 + 반려 용품 말**
    (dog·강아지… + collar·leash·목줄·이동장·사료…) → 「생활/건강>반려동물」 아래여야(`PT-`만으로는 안 됨 — 포터도 `PT-707-…`).
    네이버 운영 트리에 「반려동물용품」 루트는 없다(루트 11개 · 반려 리프 120개 전부 `생활/건강>반려동물>…`).
  · (12-01 뺌) 분류기 갈래 — 운영 전수에서 Softears 이어폰·커피 그라인더·티포트를 「식품」으로 걸었다(오탐 29·26줄)
지금 카테고리가 기대 경로 앞머리 아래가 아니면 「어긋남」. 제안 = 운영 네이버 트리(`naver_categories.tree`)에서 기대 경로 아래 리프 중
상품명 낱말과 이름이 맞는 리프(목줄·리드줄·가슴줄·레인코트·패딩·이동장/이동가방·쿠션/방석·침대/해먹·식기/식탁·장난감/토이) —
못 찾으면 「제안 못 함」(지어내지 않음).
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Dict, List, Optional

PET_ROOT = "생활/건강>반려동물"
#: 상품명 낱말만으로는 **동물 말 + 반려 용품 말이 둘 다** 있을 때만(12-01 운영 전수 오탐: 고양이털 테이프클리너 · DOGS 동전지갑 ·
#   「What The Dog Doing」 피젯토이 · Kitten Paw 화장 브러시 · BLACK DOG 캠핑 의자 — 동물 말 하나로는 반려용품이 아니다)
PET_ANIMAL = re.compile(r"(?<![a-z])(dog|dogs|puppy|puppies|cat|cats|kitten|kittens|pet|pets)(?![a-z])|강아지|고양이|반려견|반려묘|반려동물|애견|애묘", re.I)
PET_GEAR = re.compile(r"(?<![a-z])(collar|leash|lead|harness|carrier|kennel|crate|poop bags?|litter|kibble|dog food|cat food|feeder)(?![a-z])|"
                      r"목줄|리드줄|하네스|가슴줄|이동장|이동가방|켄넬|배변|사료|급식기|모래", re.I)
#: 상품명 낱말 → 반려동물용품 아래 리프 이름에 들 낱말(앞이 먼저)
_PET_LEAF = (
    (re.compile(r"harness|하네스|가슴줄", re.I), ("가슴줄",)),
    (re.compile(r"leash|(?<![a-z])lead(?![a-z])|리드줄", re.I), ("리드줄",)),
    (re.compile(r"collar|목줄", re.I), ("목줄",)),
    (re.compile(r"raincoat|rain coat|우비|레인코트", re.I), ("레인코트",)),
    (re.compile(r"puffer|padded|패딩", re.I), ("패딩",)),
    (re.compile(r"jacket|coat|fleece|점퍼|플리스", re.I), ("플리스/점퍼",)),
    (re.compile(r"sweater|jumper|hoodie|t-?shirt|티셔츠|니트", re.I), ("티셔츠",)),
    (re.compile(r"carrier|travel bag|이동장|캐리어|이동가방", re.I), ("이동장/이동가방",)),
    (re.compile(r"(?<![a-z])bed(?![a-z])|hammock|침대|해먹", re.I), ("침대/해먹",)),
    (re.compile(r"cushion|방석|쿠션", re.I), ("쿠션/방석",)),
    (re.compile(r"(?<![a-z])mat(?![a-z])|매트", re.I), ("매트",)),
    (re.compile(r"bowl|feeder|식기|밥그릇", re.I), ("식기/식탁",)),
    (re.compile(r"(?<![a-z])(toy|ball)(?![a-z])|장난감", re.I), ("장난감/토이", "토이/쿠션/공")),
)


#: 반려동물 브랜드(운영 11-29: 네일아트로 간 119줄의 브랜드 · 관리 코드 PT-<브랜드>-). `PT-`만으로는 안 된다 —
#   포터(요시다카반)도 `PT-707-15164`처럼 같은 앞머리를 쓴다(11-30 고코스모스 장부).
PET_BRANDS = re.compile(r"cloud\s*7|miacara|mia\s*cara|mungo\s*(&amp;|&|and)?\s*maud|found\s*my\s*animal", re.I)
PET_CODES = re.compile(r"^PT-(CLOUD7|MIACARA|MUNGOMAUD|FOUNDMY)-", re.I)


def expected_root(name: str, code: str = "") -> Optional[Dict]:
    """`{root, why}` 또는 None(강한 단서 없음)."""
    nm = str(name or "")
    if PET_CODES.match(str(code or "")):
        return {"root": PET_ROOT, "why": f"관리 코드 {code}(반려동물 브랜드 라인)"}
    mb = PET_BRANDS.search(nm)
    if mb:
        return {"root": PET_ROOT, "why": f"반려동물 브랜드 「{mb.group(0)}」"}
    ma, mg = PET_ANIMAL.search(nm), PET_GEAR.search(nm)
    if ma and mg:
        return {"root": PET_ROOT, "why": f"상품명 낱말 「{ma.group(0)}」+「{mg.group(0)}」"}
    # 12-01: 분류기(category_classifier) 갈래는 뺐다 — 운영 전수에서 「Softears」 이어폰(tea 포함)·커피 그라인더·티포트가
    #   「식품」으로 걸렸다(제자리 주방·음향 용품). 강한 단서만 남긴다.
    return None


def under(category: str, want: str) -> bool:
    """`category`가 `want` 경로 앞머리 아래인가(칸 단위 비교 — 「생활/건강>반려동물」은 「생활/건강>반려동물용…」과 다르다)."""
    cat = [c.strip() for c in str(category or "").split(">") if c.strip()]
    w = [c.strip() for c in str(want or "").split(">") if c.strip()]
    return bool(w) and cat[:len(w)] == w


def mismatch(name: str, category: str, code: str = "") -> Optional[Dict]:
    exp = expected_root(name, code)
    if not exp:
        return None
    if not str(category or "").strip() or under(category, exp["root"]):
        return None
    parts = [c.strip() for c in str(category).split(">")]
    now_root = ">".join(parts[:len(exp["root"].split(">"))])
    return {"now": category, "now_root": now_root, "want_root": exp["root"], "why": exp["why"]}


def suggest(name: str, want_root: str, leaves: Optional[Dict[str, str]] = None) -> Dict:
    """`{leaf_id, path, why}` — 운영 트리에서 기대 루트 아래 리프. 못 찾으면 `leaf_id=''`."""
    if leaves is None:
        try:
            from src.uploaders import naver_categories as NC
            leaves = (NC.tree() or {}).get("leaves") or {}
        except Exception:                                          # noqa: BLE001
            leaves = {}
    if not leaves:
        return {"leaf_id": "", "path": "", "why": "네이버 카테고리 트리를 못 받음 — 제안 못 함"}
    below = {i: p for i, p in leaves.items() if under(p, want_root)}
    if want_root == PET_ROOT:
        nm = str(name or "")
        animal = "고양이" if re.search(r"(?<![a-z])(cat|cats|kitten|kittens)(?![a-z])|고양이|애묘|반려묘", nm, re.I) else "강아지"
        for rx, words in _PET_LEAF:
            m = rx.search(nm)
            if not m:
                continue
            leafs = [(w, p, i) for w in words for i, p in below.items() if w == str(p).split(">")[-1].strip()]
            # 동물 이름이 경로에 든 리프 먼저(고양이 장난감이 「강아지 장난감/훈련」으로 가지 않게) → 없으면 동물 말 없는 리프
            pick = next((x for x in leafs if animal in x[1]), None) or next(
                (x for x in leafs if "강아지" not in x[1] and "고양이" not in x[1]), None) or (leafs[0] if leafs else None)
            if pick:
                return {"leaf_id": pick[2], "path": pick[1], "why": f"상품명 「{m.group(0)}」 → 「{pick[0]}」 리프({animal})"}
        return {"leaf_id": "", "path": "", "why": f"「{want_root}」 아래 맞는 리프 낱말 없음 — 오너가 고름"}
    return {"leaf_id": "", "path": "", "why": f"「{want_root}」 아래 리프는 오너가 고름(자동 제안은 반려동물만)"}


def audit(store: str, *, leaves: Optional[Dict[str, str]] = None, cr: Optional[Dict] = None, limit: int = 400) -> Dict:
    """전수(판매중·판매중지) — 출고지 집계 줄(`ss_address_audit.census_rows`)을 쓴다. 줄마다 지금 → 제안 · 근거 · 전송 가능 여부."""
    from src.services import ss_address_audit as A
    cr = cr or A.census_rows(store)
    if not cr.get("ok"):
        return {"error": cr.get("why"), "rows": []}
    authority = _store_has_authority(store, cr)
    out, groups = [], Counter()
    for t in cr["rows"]:
        mm = mismatch(t.get("n") or "", t.get("g") or "", t.get("k") or "")
        if not mm:
            continue
        sg = suggest(t.get("n") or "", mm["want_root"], leaves)
        scope = A.ship_scope(t.get("sh"), cr)
        can_now = scope == "domestic" or authority
        groups[f"{mm['now_root']} → {mm['want_root']}"] += 1
        out.append({"status": t.get("s"), "channel_no": t.get("c"), "origin_no": t.get("o"), "name": (t.get("n") or "")[:60],
                    "code": t.get("k"), "now": mm["now"], "want_root": mm["want_root"], "why": mm["why"],
                    "suggest_id": sg["leaf_id"], "suggest_path": sg["path"], "suggest_why": sg["why"],
                    "ship": scope, "when": "지금 가능" if can_now else "권한 뒤"})
    by_status = Counter(r["status"] for r in out)
    return {"store": store, "n": len(out), "by_status": dict(by_status), "groups": dict(groups.most_common()),
            "now_n": sum(1 for r in out if r["when"] == "지금 가능"), "suggested_n": sum(1 for r in out if r["suggest_id"]),
            "authority": authority, "rows": out[:limit]}


def _store_has_authority(store: str, cr: Dict) -> bool:
    """해외 출고지 상품이 판매중이면 그 스토어는 권한이 있는 쪽(고코스모스 270건) — 읽은 사실로만."""
    from src.services import ss_address_audit as A
    return any(t.get("s") == "SALE" and A.ship_scope(t.get("sh"), cr) == "overseas" for t in cr.get("rows") or [])


def bad_channels(store: str) -> Dict[str, Dict]:
    """재개 목록용 — 채널 번호 → 어긋남(켜기 전에 고치기가 먼저 · 「카테고리 확인 필요」)."""
    a = audit(store, limit=10 ** 6)
    return {r["channel_no"]: r for r in a.get("rows") or []}
