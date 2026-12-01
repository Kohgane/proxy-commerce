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

import json
import logging
import re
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
                        "channel_no": str(ch.get("channelProductNo") or ""), "name": str(ch.get("name") or "")[:80],
                        "category": str(ch.get("wholeCategoryName") or "")[:80],
                        "code": str(ch.get("sellerManagementCode") or (c or {}).get("sellerManagementCode") or "")[:40]})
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
    # 오너 12-01 감독 1: 해외 출고지로 맞출 때 같이 바꿀 배송 칸 5개 — 줄마다 남겨 스토어 해외 출고지 줄의 최빈값을 낸다(없는 칸은 None)
    dv = {"deliveryType": di.get("deliveryType"), "deliveryCompany": di.get("deliveryCompany"),
          "returnDeliveryFee": cl.get("returnDeliveryFee"), "exchangeDeliveryFee": cl.get("exchangeDeliveryFee"),
          "businessCustomsClearanceSaleYn": di.get("businessCustomsClearanceSaleYn")}
    # 오너 12-02 감독 4: 옵션 조합 이름(색·사이즈·용량) — 소싱처 변형 이름과 대조해 변형 원가를 고른다(이름·값만 · 손님 정보 없음)
    oi = (op.get("detailAttribute") or {}).get("optionInfo") or {}
    opt = []
    for cmb in (oi.get("optionCombinations") or [])[:40]:
        if isinstance(cmb, dict):
            nm = "/".join(str(cmb.get(f"optionName{i}") or "").strip() for i in (1, 2, 3) if str(cmb.get(f"optionName{i}") or "").strip())
            if nm:
                opt.append([nm[:60], int(cmb.get("price") or 0)])
    return {"origin_no": origin_no, "ship_id": str(cl.get("shippingAddressId") or ""), "return_id": str(cl.get("returnAddressId") or ""),
            "delivery_type": str(di.get("deliveryType") or ""), "attr_type": str(di.get("deliveryAttributeType") or ""),
            "company": str(di.get("deliveryCompany") or ""), "flags": flags, "dv": dv, "opt": opt,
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
    fresh = str(cur.get("finished_at") or "")[:10] == _now()[:10]
    has_rows = any("sh" in t and "dv" in t and "opt" in t for t in (cur.get("targets") or [])[:5])   # 12-02 옵션 이름도     # 11-30 출고지 · 12-01 배송 5칸 — 그 전 판이면 다시
    if cur.get("state") == "done" and not force and fresh and has_rows:
        return {"ok": True, "already": True, "done": True}
    rec = {"store": store, "phase": "list", "status_i": 0, "page_next": 1, "targets": [], "cursor": 0,
           "counts": {}, "errors": 0, "error_head": [], "progress": {"label": "목록 읽는 중"}}
    r = DJ.begin(census_key(store), KIND, rec, by_uid=by_uid)
    return {"ok": True, "started": r.get("started")}


def _step(key: str, rec: Dict, deadline: float, *, up=None) -> Dict:
    store = str(rec.get("store") or "")
    up = up or _up(store)
    if "book" not in rec:
        b = address_book(up)
        rec["book"] = [{k: r.get(k) for k in ("id", "name", "kind", "overseas")} for r in b.get("rows") or []]
        rec["book_error"] = b.get("error") or ""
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
            # 11-30: 줄마다 이름·관리 코드·카테고리·채널 번호까지 — 재개 잠금(줄 단위)·출고지 맞추기·카테고리 전수가 같은 줄을 쓴다
            rec["targets"] = (rec.get("targets") or []) + [{"s": s, "o": g["origin_no"], "c": g["channel_no"], "n": g["name"],
                                                            "k": g["code"], "g": g["category"]} for g in got if g["origin_no"]]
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
            t["sh"], t["rt"] = d.get("ship_id") or "", d.get("return_id") or ""
            t["dv"] = d.get("dv") or {}
            t["opt"] = d.get("opt") or []
        c[k] = int(c.get(k) or 0) + 1
        rec["cursor"] = i + 1
        rec["progress"] = {"n": i + 1, "total": len(tg), "label": f"출고지 집계 {i + 1:,}/{len(tg):,}"}
    return rec


def census(store: str) -> Dict:
    from src.services import durable_job as DJ
    st = DJ.status(census_key(store))
    return {k: v for k, v in st.items() if k != "targets"}


def census_rows(store: str) -> Dict:
    """`{ok, at, book, overseas_ids, domestic_ids, rows}` — 끝난 전수 집계의 줄(상태·원상품·채널·이름·관리 코드·카테고리·출고지·반품지).
    끝나지 않았거나 줄마다 출고지를 남기기 전 판이면 `ok=False`(지어내지 않음 — 쓰는 쪽은 「출고지 모름」)."""
    from src.services import durable_job as DJ
    st = DJ.get(census_key(store))
    rows = [t for t in st.get("targets") or [] if "sh" in t]
    if st.get("state") != "done" or not rows:
        return {"ok": False, "why": f"출고지 전수 집계가 아직 없어요({st.get('state') or '없음'})", "rows": [], "book": st.get("book") or []}
    book = st.get("book") or []
    return {"ok": True, "at": st.get("finished_at"), "book": book, "rows": rows,
            "overseas_ids": sorted(str(b["id"]) for b in book if b.get("overseas") is True),
            "domestic_ids": sorted(str(b["id"]) for b in book if b.get("overseas") is False)}


def ship_scope(ship_id: str, cr: Dict) -> str:
    """출고지 id → `overseas` · `domestic` · `unknown`(주소록 구분 칸이 없거나 집계 없음)."""
    sid = str(ship_id or "")
    if sid and sid in (cr.get("overseas_ids") or []):
        return "overseas"
    if sid and sid in (cr.get("domestic_ids") or []):
        return "domestic"
    return "unknown"


# ── 해외 배송 칸 비교(오너 11-30 감독 8 — 칸을 추측으로 더하지 않게 읽어서 확정) ─────────────────────

_SHIP_KEYS = ("shippingAddressId", "returnAddressId")
_HINT = re.compile(r"customs|import|overseas|abroad|foreign|purchase|agent|commerce|business|delivery|claim|origin|tax|seller|code",
                   re.I)


def _walk(obj, path=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _walk(v, f"{path}.{k}" if path else str(k))
    elif isinstance(obj, list):
        for i, v in enumerate(obj[:3]):
            yield from _walk(v, f"{path}[{i}]")
    else:
        yield path, obj


def _deliv_full(up, origin_no: str) -> Dict:
    res = up._api_request("GET", f"/v2/products/origin-products/{origin_no}")
    err = _err(res)
    if err:
        return {"origin_no": origin_no, "error": err}
    op = (res or {}).get("originProduct") or {}
    di = op.get("deliveryInfo") or {}
    flat = {p: v for p, v in _walk(di) if not any(d in p.lower() for d in ("detailaddress", "baseaddress", "phone", "zipcode"))}
    hints = {p: v for p, v in _walk({"originProduct": {k: v for k, v in op.items() if k not in ("detailContent", "images")},
                                     "smartstoreChannelProduct": (res or {}).get("smartstoreChannelProduct") or {}})
             if _HINT.search(p.rsplit(".", 1)[-1]) and not isinstance(v, (dict, list)) and len(str(v)) <= 60
             and not p.startswith("originProduct.deliveryInfo")}
    return {"origin_no": origin_no, "deliveryInfo": flat, "hints": hints}


def deliv_compare(store: str, *, up=None, n: int = 5) -> Dict:
    """해외 출고지 판매중 n건 vs 국내 출고지 판매중 n건의 `deliveryInfo` 전체(평탄 · 주소 글자 없음) — 출고지·반품지 id 말고
    값이 갈리는 칸을 뽑는다. 상품 몸통에서 통관·수입·구매대행·사업자 부호 같은 이름의 칸도 이름째 보여 준다(값은 짧은 것만)."""
    up = up or _up(store)
    cr = census_rows(store)
    if not cr["ok"]:
        return {"error": cr["why"]}
    sale = [t for t in cr["rows"] if t["s"] == "SALE"]
    ov = [t for t in sale if ship_scope(t.get("sh"), cr) == "overseas"][:n]
    do = [t for t in sale if ship_scope(t.get("sh"), cr) == "domestic"][:n]
    A = [{"channel_no": t.get("c"), "name": t.get("n"), **_deliv_full(up, t["o"])} for t in ov]
    B = [{"channel_no": t.get("c"), "name": t.get("n"), **_deliv_full(up, t["o"])} for t in do]

    def vals(rows, key):
        return sorted({json.dumps(r.get("deliveryInfo", {}).get(key), ensure_ascii=False, default=str) for r in rows if not r.get("error")})
    keys = sorted({k for r in A + B for k in (r.get("deliveryInfo") or {})})
    diff = []
    for k in keys:
        if k.rsplit(".", 1)[-1] in _SHIP_KEYS:
            continue
        va, vb = vals(A, k), vals(B, k)
        if va != vb:
            diff.append({"key": k, "overseas": va[:4], "domestic": vb[:4]})
    hint_keys = sorted({k for r in A + B for k in (r.get("hints") or {})})
    return {"store": store, "overseas": A, "domestic": B, "diff": diff, "hint_keys": hint_keys,
            "line": ("출고지·반품지 id 말고 값이 갈리는 칸 없음" if not diff else
                     f"출고지·반품지 id 말고 값이 갈리는 칸 {len(diff)}개: " + ", ".join(d["key"] for d in diff[:12]))}


def seller_codes(up) -> Dict:
    """판매자 쪽 읽기 — 전자상거래업자부호 같은 칸이 API에 있는지(읽기만 · 응답 칸 이름과 짧은 값)."""
    out = {}
    for path in ("/v1/seller/channels", "/v1/seller/account"):
        res = up._api_request("GET", path)
        err = _err(res)
        out[path] = {"error": err} if err else {
            "keys": sorted({p for p, _v in _walk(res)})[:60],
            "hints": {p: v for p, v in _walk(res) if _HINT.search(p.rsplit(".", 1)[-1]) and len(str(v)) <= 60}}
    return out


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
            # 진단을 부를 때마다 이 자리에서도 INLINE_SEC만큼 잇는다(저장한 커서부터 · 다른 일꾼이 살아서 잡고 있으면 손대지 않음).
            #   (11-29 정정: 「30분 넘게 목록 읽는 중」은 집계가 멈춘 게 아니라 진단 사본이 16:10 것이었다 — 집계는 16:35에 끝나 있었다.)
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
