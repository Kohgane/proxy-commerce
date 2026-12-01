"""오너 12-01 감독 2 — 스마트스토어 카테고리 전수(반려동물 말고 전부) · 읽기만(전송 0).

감독은 「브랜드 뺀 상품명으로 네이버 쇼핑 검색(무료 오픈API) 상위 결과 카테고리 최빈값」을 지시했지만 그 API는 **없다**:
운영 12-01 블루호스트 `catbrand_1201` — `openapi.naver.com/v1/search/shop.json` → HTTP 404 · `SE05` 「존재하지 않는 검색 api 입니다.」
(볼트 10-02 기록 「2026-07-31 종료」 그대로). 그래서 **이미 운영에서 쓰는 무료 길** — 쿠팡 카테고리 예측(셀러 키) → 네이버 트리 다리
(`naver_categories.suggest`, 등록·사전검증과 같은 함수 · 같은 상품명은 기억한 답) — 로 줄마다 「브랜드 뺀 상품명」의 카테고리를 낸다.

  · 어긋남 = 다리가 **확신해 고른** 리프(`id` 있음)의 대분류가 지금 대분류와 다름. 후보만 낸 줄은 「후보 — 확인」(빼지 않음).
  · 고칠 수 있나: 네이버는 **등록 후 대분류를 못 바꾼다**(운영 11-06 원문 `NotChangable.product.category.id`
    「상품 등록 후 대분류는 변경할 수 없습니다.」). 대분류가 다른 어긋남은 카테고리 수정으로 못 고친다 → 「다시 등록해야 함」(삭제는 오너 결정).
    같은 대분류 안(예: 생활/건강>주방용품 → 생활/건강>반려동물)만 수정 가능.
  · 일일 한도·속도: 쿠팡 예측은 스로틀 큐 경유 · durable(10분 틱이 잇는다) · 같은 이름은 기억한 답(쿠팡에 두 번 안 묻는다).
"""
from __future__ import annotations

import logging
import random
import time
from collections import Counter
from datetime import datetime, timezone
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

KEY = "ss_cat_scan:{}"
KIND = "ss_cat_scan"
SAVE_EVERY = 20


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def root(path: str) -> str:
    return str(path or "").split(">")[0].strip()


def start(store: str, *, by_uid: str = "", force: bool = False) -> Dict:
    from src.services import durable_job as DJ
    from src.services import ss_address_audit as A
    cur = DJ.status(KEY.format(store))
    if cur.get("state") == "running" and not force:
        return {"ok": True, "already": True}
    cr = A.census_rows(store)
    if not cr.get("ok"):
        return {"ok": False, "error": cr.get("why")}
    rows = [{"s": t.get("s"), "o": t.get("o"), "c": t.get("c"), "n": t.get("n"), "k": t.get("k"), "g": t.get("g"), "sh": t.get("sh")}
            for t in cr["rows"]]
    rec = {"store": store, "census_at": cr.get("at"), "rows": rows, "cursor": 0, "out": [], "errors": 0,
           "progress": {"n": 0, "total": len(rows), "label": f"카테고리 전수 0/{len(rows):,}"}}
    r = DJ.begin(KEY.format(store), KIND, rec, by_uid=by_uid)
    return {"ok": True, "total": len(rows), "started": r.get("started")}


#: 12-01 손검수(표본 60 · 고정 씨앗): 대분류는 달라도 **같은 물건의 바른 자리**인 쌍 — 어긋남이 아니다.
#:   시계줄 ↔ 웨어러블 액세서리(셰고가 44 · 고코스모스 28 — 표본 12쌍 전부 시계줄이 맞음) · 패션잡화 가방 → 스포츠 보스턴백(19 · 표본 전부 지금이 맞음) ·
#:   사이드테이블 ↔ 테이블세트(16 · 접이식 식탁) · 차량용 휴대폰 거치대 ↔ 휴대폰 거치대.
SAME_THING = (({"시계줄"}, {"웨어러블 디바이스 액세서리"}),
              ({"크로스백", "메신저백", "숄더백", "토트백", "백팩", "힙색", "슬링백"}, {"보스턴백"}),
              ({"사이드테이블"}, {"테이블세트"}),
              ({"차량용휴대폰거치대"}, {"휴대폰거치대"}))


def same_thing(now: str, sug: str) -> bool:
    a, b = str(now or "").split(">")[-1].strip(), str(sug or "").split(">")[-1].strip()
    return any((a in x and b in y) or (a in y and b in x) for x, y in SAME_THING)


def judge(name: str, now: str, sug: Dict) -> Dict:
    """한 줄 판정 — `{mode, sug_id, sug_path, score, verdict, why}`. verdict: 어긋남 · 후보 · 맞음 · 못 정함."""
    sid, spath = str(sug.get("id") or ""), str(sug.get("name") or "")
    if sid and spath:
        mode = "auto"
    elif sug.get("candidates"):
        top = sug["candidates"][0]
        sid, spath, mode = str(top.get("id") or ""), str(top.get("name") or ""), "candidate"
    else:
        return {"mode": "none", "sug_id": "", "sug_path": "", "score": 0.0, "verdict": "못 정함",
                "why": str(sug.get("why") or "쿠팡 예측·네이버 다리가 고르지 못함")[:120]}
    same = root(spath) == root(now) or same_thing(now, spath)
    if same:
        verdict = "맞음"
    else:
        verdict = "어긋남" if mode == "auto" else "후보"
    return {"mode": mode, "sug_id": sid, "sug_path": spath, "score": float(sug.get("score") or 0.0), "verdict": verdict,
            "why": f"쿠팡 예측 「{sug.get('coupang') or ''}」 → 네이버 「{spath}」" + ("" if mode == "auto" else " (후보 — 확신 아님)")}


def _step(key: str, rec: Dict, deadline: float, *, suggest=None) -> Dict:
    from src.services import durable_job as DJ
    from src.uploaders import naver_categories as NC
    sg = suggest or NC.suggest
    rows = rec.get("rows") or []
    i = int(rec.get("cursor") or 0)
    n_since = 0
    while time.time() < deadline and i < len(rows):
        t = rows[i]
        name = NC.strip_brand(str(t.get("n") or ""))
        try:
            s = sg({"title_ko": name}) or {}
        except Exception as exc:                                   # noqa: BLE001 — 한 줄 실패가 나머지를 막지 않는다
            s = {"why": f"{type(exc).__name__}: {str(exc)[:80]}"}
            rec["errors"] = int(rec.get("errors") or 0) + 1
        j = judge(name, str(t.get("g") or ""), s)
        rec.setdefault("out", []).append({"s": t.get("s"), "o": t.get("o"), "c": t.get("c"), "n": str(t.get("n") or "")[:70],
                                          "k": t.get("k"), "now": t.get("g"), "sh": t.get("sh"), "q": name[:70], **j})
        i += 1
        n_since += 1
        rec["cursor"] = i
        if n_since >= SAVE_EVERY:
            rec["progress"] = {"n": i, "total": len(rows), "label": f"카테고리 전수 {i:,}/{len(rows):,}"}
            DJ.save(key, rec)
            n_since = 0
    rec["progress"] = {"n": i, "total": len(rows), "label": f"카테고리 전수 {i:,}/{len(rows):,}"}
    if i >= len(rows):
        rec["state"] = "done"
        rec["finished_at"] = _now()
    return rec


def result(store: str, *, sample: int = 30, seed: int = 1201) -> Dict:
    """끝난 전수 요약 — 묶음별 건수 · 어긋남 표 · 손검수 표본(고정 씨앗) · 고칠 수 있나(같은 대분류만)."""
    from src.services import durable_job as DJ
    from src.services import ss_address_audit as A
    st = DJ.get(KEY.format(store))
    out = [r for r in st.get("out") or [] if isinstance(r, dict)]
    for r in out:                                                  # 판정 규칙이 나중에 바뀌어도 다시 돌리지 않고 같은 기준으로
        if r.get("verdict") in ("어긋남", "후보") and same_thing(r.get("now"), r.get("sug_path")):
            r["verdict"] = "맞음"
            r["why"] = f"{r.get('why') or ''} · 같은 물건 다른 갈래(지금 자리도 맞음)".strip(" ·")
    if st.get("state") != "done":
        return {"ok": False, "state": st.get("state") or "없음", "progress": st.get("progress"), "n": len(out)}
    cr = A.census_rows(store)
    authority = any(t.get("s") == "SALE" and A.ship_scope(t.get("sh"), cr) == "overseas" for t in cr.get("rows") or [])
    bad = [r for r in out if r["verdict"] == "어긋남"]
    for r in bad:
        r["fixable"] = root(r["sug_path"]) == root(r["now"])                      # 대분류가 다르면 수정 불가(네이버 원문)
        r["when"] = "지금 가능" if (A.ship_scope(r.get("sh"), cr) == "domestic" or authority) else "권한 뒤"
    groups = Counter(f"{root(r['now'])} → {root(r['sug_path'])}" for r in bad)
    rng = random.Random(seed)
    smp = rng.sample(bad, min(sample, len(bad)))
    return {"ok": True, "store": store, "at": st.get("finished_at"), "census_at": st.get("census_at"), "n": len(out),
            "verdicts": dict(Counter(r["verdict"] for r in out)), "groups": dict(groups.most_common()),
            "bad_n": len(bad), "bad_by_status": dict(Counter(r["s"] for r in bad)), "errors": st.get("errors", 0),
            "bad": bad, "sample": smp, "all": out, "none_why": dict(Counter(r["why"][:60] for r in out if r["verdict"] == "못 정함").most_common(8))}


def bad_channels(store: str) -> Dict[str, Dict]:
    """켤 목록용 — 확신한 어긋남(대분류 다름) 채널 → 줄. 전수가 없으면 빈 사전(지어내지 않음)."""
    try:
        r = result(store, sample=0)
    except Exception:                                              # noqa: BLE001
        return {}
    if not r.get("ok"):
        return {}
    return {str(x["c"]): {"now": x["now"], "want_root": root(x["sug_path"]), "suggest_id": x["sug_id"], "suggest_path": x["sug_path"],
                          "why": x["why"], "src": "scan"} for x in r["bad"] if x.get("c")}


def _register():
    from src.services import durable_job as DJ
    DJ.register(KIND, lambda key, rec, deadline: _step(key, rec, deadline))


_register()
