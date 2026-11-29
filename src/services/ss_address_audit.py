"""오너 11-29 감독 1 — 스마트스토어 「해외상품 판매권한」을 **읽기만으로** 사실 확정한다(지어내지 않음).

읽는 것(전부 네이버 조회 · 전송 0 · 상품·주문은 안 건드림):
  ① 판매자 주소록 `GET /v1/seller/addressbooks-for-page`(전 쪽) — 주소 id · 이름 · 국내/해외 구분(네이버가 준 칸 그대로).
     **주소 글자·우편번호·전화는 싣지 않는다**(오너: 소싱처·손님 주소 outbox 금지 — 칸 이름째 뺌).
  ② 판매중 3건 · 판매중지 3건의 `GET /v2/products/origin-products/{no}` → `deliveryInfo`(출고지·반품지 id · 배송 종류·속성 · 참/거짓 칸).
  ③ 전수 집계(긴 작업 `ss_addr_census` — 서버 줄에서 돌고 재시작에도 이어짐): 판매중·판매중지 전 상품의 출고지·반품지 id 분포.
     한 건마다 조회 1번(네이버 스로틀 큐 경유) · 걸음마다 저장 · 결과는 `ss_addr:census:<스토어>` 한 줄.

판정은 주소록의 구분 칸과 분포를 맞대어 낸다 — 구분 칸이 없거나 못 읽으면 「모른다」고 말한다.
"""
from __future__ import annotations

import logging
import time
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

CENSUS_KEY = "ss_addr:census:{}"
KIND = "ss_addr_census"
PAGE_SIZE = 100
MAX_PAGES = 40
STATUSES = ("SALE", "SUSPENSION")
INLINE_SEC = 150                                                  # 진단 한 번에 집계를 이만큼 잇는다
#: 주소록 칸 중 **싣지 않는 것**(주소 글자·우편번호·전화·받는 사람) — 이름에 이 낱말이 들면 뺀다
_DROP = ("address", "addr", "zip", "postal", "post", "phone", "tel", "mobile", "receiver", "detail", "road", "jibun", "base", "email")
#: 해외 구분으로 읽을 칸 이름(네이버가 주는 이름이 바뀌어도 잡게 — 값이 참/거짓이거나 OVERSEAS 같은 글자)
_OVERSEAS_KEYS = ("overseas", "abroad", "foreign", "global", "international")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _up(store: str):
    from src.uploaders.naver_uploader import NaverSmartStoreUploader
    return NaverSmartStoreUploader(account=store)


def _err(res) -> str:
    if isinstance(res, dict) and "error" in res:
        return str(res.get("error"))[:300]
    if not isinstance(res, (dict, list)):
        return f"응답 꼴이 아님: {str(res)[:120]}"
    return ""


def _list_in(res) -> List[Dict]:
    """주소록 응답에서 줄 목록 — 칸 이름(addressBooks · contents · data …)이 무엇이든 첫 dict 목록."""
    if isinstance(res, list):
        return [x for x in res if isinstance(x, dict)]
    if isinstance(res, dict):
        for k in ("addressBooks", "addressBookList", "contents", "data", "list", "items"):
            v = res.get(k)
            if isinstance(v, list) and all(isinstance(x, dict) for x in v):
                return v
            if isinstance(v, dict):
                got = _list_in(v)
                if got:
                    return got
        for v in res.values():
            if isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
                return v
    return []


def _safe_key(k: str) -> str:
    return str(k).replace("Address", "Ad").replace("address", "ad")


def book_entry(e: Dict) -> Dict:
    """주소록 한 줄 → `{id, name, kind, overseas, flags}`. 주소 글자·전화는 빼고, 짧은 구분 칸(참/거짓·코드)만 그대로."""
    bid = e.get("addressBookNo") or e.get("addressBookId") or e.get("id") or e.get("no")
    flags = {}
    for k, v in e.items():
        kl = str(k).lower()
        if k in ("addressBookNo", "addressBookId", "id", "no", "name"):
            continue
        if any(d in kl for d in _DROP) and not any(o in kl for o in _OVERSEAS_KEYS) and kl not in ("addresstype",):
            continue
        if isinstance(v, bool) or (isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) < 10 ** 6) \
                or (isinstance(v, str) and 0 < len(v) <= 24 and not any(ch.isdigit() for ch in v[:1])):
            flags[_safe_key(k)] = v
    kind = str(e.get("addressType") or e.get("type") or e.get("addressBookType") or "")
    ov = None
    for k, v in e.items():
        kl = str(k).lower()
        if any(o in kl for o in _OVERSEAS_KEYS):
            if isinstance(v, bool):
                ov = v
            elif isinstance(v, str) and v.strip():
                ov = v.strip().upper() in ("Y", "TRUE", "OVERSEAS", "ABROAD", "FOREIGN")
    if ov is None and kind:
        ku = kind.upper()
        if any(w in ku for w in ("OVERSEA", "ABROAD", "FOREIGN", "GLOBAL")):
            ov = True
    return {"id": str(bid or ""), "name": str(e.get("name") or "")[:40], "kind": kind[:30], "overseas": ov, "flags": flags}


def address_book(up) -> Dict:
    rows, err, keys = [], "", set()
    for page in range(1, 11):
        res = up._api_request("GET", f"/v1/seller/addressbooks-for-page?page={page}&size=100")
        err = _err(res)
        if err:
            break
        got = _list_in(res)
        for e in got:
            keys |= {_safe_key(k) for k in e}
            rows.append(book_entry(e))
        total = res.get("totalElements") if isinstance(res, dict) else None
        if len(got) < 100 or (isinstance(total, int) and len(rows) >= total):
            break
    return {"ok": not err, "rows": rows, "error": err, "field_names": sorted(keys)}


def _search(up, status: str, page: int, size: int) -> Dict:
    return up._api_request("POST", "/v1/products/search", data={"productStatusTypes": [status], "page": page, "size": size})


def _nos(res, status: str) -> List[Dict]:
    out = []
    for c in (res or {}).get("contents") or []:
        for ch in (c or {}).get("channelProducts") or []:
            if str(ch.get("statusType") or status) != status:
                continue
            out.append({"origin_no": str((c or {}).get("originProductNo") or ch.get("originProductNo") or ""),
                        "channel_no": str(ch.get("channelProductNo") or ""), "name": str(ch.get("name") or "")[:60],
                        "category": str(ch.get("wholeCategoryName") or "")[:60]})
    return out


def delivery_of(up, origin_no: str) -> Dict:
    """원상품 한 건의 배송 칸 — 출고지·반품지 id · 배송 종류·속성 · 참/거짓 칸 · 원산지 코드(주소 글자는 없음)."""
    res = up._api_request("GET", f"/v2/products/origin-products/{origin_no}")
    err = _err(res)
    if err:
        return {"origin_no": origin_no, "error": err}
    op = (res or {}).get("originProduct") or {}
    di = op.get("deliveryInfo") or {}
    cl = di.get("claimDeliveryInfo") or {}
    flags = {_safe_key(k): v for k, v in di.items() if isinstance(v, bool)}
    flags.update({"claim." + _safe_key(k): v for k, v in cl.items() if isinstance(v, bool)})
    oa = ((op.get("detailAttribute") or {}).get("originAreaInfo") or {})
    return {"origin_no": origin_no, "ship_id": str(cl.get("shippingAddressId") or ""), "return_id": str(cl.get("returnAddressId") or ""),
            "delivery_type": str(di.get("deliveryType") or ""), "attr_type": str(di.get("deliveryAttributeType") or ""),
            "company": str(di.get("deliveryCompany") or ""), "flags": flags,
            "origin_area": str(oa.get("originAreaCode") or ""), "import": bool(oa.get("importer"))}


def samples(up, n: int = 3) -> Dict:
    out = {}
    for s in STATUSES:
        res = _search(up, s, 1, max(n, 10))
        err = _err(res)
        if err:
            out[s] = {"error": err}
            continue
        rows = _nos(res, s)[:n]
        out[s] = {"rows": [{**r, **delivery_of(up, r["origin_no"])} for r in rows]}
    return out


# ── 전수 집계(긴 작업) ───────────────────────────────────────────────────────

def census_key(store: str) -> str:
    return CENSUS_KEY.format(store)


def start_census(store: str, *, by_uid: str = "", force: bool = False) -> Dict:
    from src.services import durable_job as DJ
    cur = DJ.status(census_key(store))
    if cur.get("state") == "running" and not force:
        return {"ok": True, "already": True}
    if cur.get("state") == "done" and not force and str(cur.get("finished_at") or "")[:10] == _now()[:10]:
        return {"ok": True, "already": True, "done": True}
    rec = {"store": store, "phase": "list", "status_i": 0, "page_next": 1, "targets": [], "cursor": 0,
           "counts": {}, "errors": 0, "error_head": [], "progress": {"label": "목록 읽는 중"}}
    r = DJ.begin(census_key(store), KIND, rec, by_uid=by_uid)
    return {"ok": True, "started": r.get("started")}


def _step(key: str, rec: Dict, deadline: float, *, up=None) -> Dict:
    store = str(rec.get("store") or "")
    up = up or _up(store)
    while time.time() < deadline:
        if rec.get("phase") == "list":
            si = int(rec.get("status_i") or 0)
            if si >= len(STATUSES):
                rec["phase"] = "read"
                continue
            s = STATUSES[si]
            page = int(rec.get("page_next") or 1)
            res = _search(up, s, page, PAGE_SIZE)
            err = _err(res)
            if err:
                rec.update(state="failed", error=f"{s} 목록 {page}쪽 못 읽음 — {err}")
                return rec
            got = _nos(res, s)
            rec["targets"] = (rec.get("targets") or []) + [{"s": s, "o": g["origin_no"]} for g in got if g["origin_no"]]
            rec.setdefault("listed", {})[s] = len([t for t in rec["targets"] if t["s"] == s])
            rec.setdefault("total", {})[s] = (res or {}).get("totalElements")
            if len(got) < PAGE_SIZE or page >= MAX_PAGES:
                rec.update(status_i=si + 1, page_next=1)
            else:
                rec["page_next"] = page + 1
            rec["progress"] = {"label": f"목록 {sum((rec.get('listed') or {}).values()):,}건 읽음"}
            continue
        tg = rec.get("targets") or []
        i = int(rec.get("cursor") or 0)
        if i >= len(tg):
            rec["state"] = "done"
            rec["progress"] = {"n": i, "total": len(tg), "label": f"출고지 집계 끝 {i:,}/{len(tg):,}"}
            return rec
        t = tg[i]
        d = delivery_of(up, t["o"])
        c = rec.setdefault("counts", {}).setdefault(t["s"], {})
        if d.get("error"):
            rec["errors"] = int(rec.get("errors") or 0) + 1
            if len(rec.setdefault("error_head", [])) < 5:
                rec["error_head"].append({"origin_no": t["o"], "error": d["error"][:200]})
            k = "읽기 실패"
        else:
            k = f"{d.get('ship_id') or '없음'}|{d.get('return_id') or '없음'}"
        c[k] = int(c.get(k) or 0) + 1
        rec["cursor"] = i + 1
        rec["progress"] = {"n": i + 1, "total": len(tg), "label": f"출고지 집계 {i + 1:,}/{len(tg):,}"}
    return rec


def census(store: str) -> Dict:
    from src.services import durable_job as DJ
    st = DJ.status(census_key(store))
    return {k: v for k, v in st.items() if k != "targets"}


# ── 판정 ─────────────────────────────────────────────────────────────────────

def verdict(book: Dict, smp: Dict, cen: Dict) -> Dict:
    """`{sale, suspension, lines}` — 판매중·판매중지가 가리키는 출고지가 국내인가 해외인가(주소록 구분 칸으로). 모르면 모른다."""
    ov = {r["id"]: r.get("overseas") for r in (book.get("rows") or []) if r.get("id")}
    names = {r["id"]: r.get("name") for r in (book.get("rows") or []) if r.get("id")}

    def side(s: str) -> Dict:
        counts = ((cen or {}).get("counts") or {}).get(s) or {}
        src = "전수"
        if not counts:
            counts = dict(Counter(f"{r.get('ship_id') or '없음'}|{r.get('return_id') or '없음'}"
                                  for r in ((smp.get(s) or {}).get("rows") or []) if not r.get("error")))
            src = "표본"
        kinds = Counter()
        for k, n in counts.items():
            if k == "읽기 실패":
                kinds["읽기 실패"] += n
                continue
            sid, _, rid = k.partition("|")
            o1, o2 = ov.get(sid), ov.get(rid)
            if o1 is None and o2 is None:
                kinds["구분 모름"] += n
            elif o1 or o2:
                kinds["해외 출고지·반품지"] += n
            else:
                kinds["국내 출고지·반품지"] += n
        return {"src": src, "n": sum(counts.values()), "by_kind": dict(kinds),
                "top": [{"ship": k.partition("|")[0], "ship_name": names.get(k.partition("|")[0], ""), "return": k.partition("|")[2],
                         "return_name": names.get(k.partition("|")[2], ""), "n": n}
                        for k, n in sorted(counts.items(), key=lambda kv: -kv[1])[:8]]}

    sale, sus = side("SALE"), side("SUSPENSION")
    lines = []
    if not book.get("ok"):
        lines.append(f"주소록을 못 읽었어요 — {book.get('error')} → 국내/해외 판정 못 함")
    elif not any(r.get("overseas") is not None for r in book.get("rows") or []):
        lines.append("주소록에 국내/해외 구분 칸이 없어요(네이버 응답 칸: " + ", ".join(book.get("field_names") or [])[:200] + ") → 판정 못 함")
    for lab, d in (("판매중", sale), ("판매중지", sus)):
        k = d["by_kind"]
        lines.append(f"{lab} {d['n']:,}건({d['src']}) — " + " · ".join(f"{a} {b:,}" for a, b in k.items()) if k else f"{lab} — 읽은 것 없음")
    return {"sale": sale, "suspension": sus, "lines": lines}


def build(store: str, *, up=None, start: bool = True) -> Dict:
    """진단 한 판 — 주소록 + 표본 6건(바로) · 전수 집계는 긴 작업(없으면 띄움)."""
    up = up or _up(store)
    book = address_book(up)
    smp = samples(up)
    if start:
        try:
            start_census(store)
            # 11-29 운영: 띄운 집계가 30분 넘게 「목록 읽는 중」 그대로(서버 스레드가 못 돎) — 진단을 부를 때마다 이 자리에서도
            #   INLINE_SEC만큼 잇는다(저장한 커서부터 · 다른 일꾼이 살아서 잡고 있으면 손대지 않음 — durable_job.drive 규칙).
            from src.services import durable_job as DJ
            if DJ.status(census_key(store)).get("state") == "running":
                DJ.drive(census_key(store), budget=INLINE_SEC)
        except Exception as exc:                                   # noqa: BLE001
            logger.warning("[주소록 집계] 시작·잇기 실패: %s", exc)
    cen = census(store)
    return {"store": store, "at": _now(), "book": book, "samples": smp,
            "census": {k: cen.get(k) for k in ("state", "progress", "counts", "listed", "total", "errors", "error_head",
                                               "started_at", "finished_at", "error")},
            "verdict": verdict(book, smp, cen if cen.get("state") == "done" else {})}


def _register():
    from src.services import durable_job as DJ
    DJ.register(KIND, lambda key, rec, deadline: _step(key, rec, deadline))


_register()
