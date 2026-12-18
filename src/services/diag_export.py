"""오너 11-27 감독 1 — 오너를 진단 배달부로 쓰지 않는다: 운영 진단을 CC가 스스로 읽는 길(읽기 전용).

길: CC(볼트 오라클 작업) → 운영 DB(kg-a1 PostgreSQL, 같은 기계 — 비밀값을 옮기지 않는다)
  ① 부탁: `ops:oneshot:queue`에 `{op: "diag_snapshot", name, arg}` 한 줄을 덧붙인다(오너가 이미 허용한 운영 DB 쓰기 그대로).
  ② 앱 10분 틱이 그 줄을 꺼내 **여기 `snapshot`**을 부른다 — 관리자 진단 화면과 같은 함수로 계산하고, 개인정보 칸을 지운 뒤
     `app_state diag:snap:<name>[:<arg>]` 한 곳에만 적는다(진단 결과 칸 — 상품·주문·마켓은 손대지 않는다).
  ③ CC는 그 키만 읽는다(READ ONLY 트랜잭션).

이 길로 **절대 안 나가는 것**(계약 `tests/test_owner1127_diag_export.py`로 고정):
  · 쓰기 — 상품 행 저장·병합·등록·판매중지·재개·사진 다시 보내기 · 사전검증의 자동 적용(드라이 표시로 막는다).
  · 마켓 전송 — 진단은 마켓에 **읽기 조회**만 한다(스마트스토어 상품 조회·쿠팡 카테고리 메타).
  · 개인정보 — 주문자·수령인·주소·전화·이메일·통관부호 칸은 이름째 지우고, 남은 글자에서 전화·이메일 꼴도 가린다.
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import random
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from src.services.sale_margin_guard import domestic_krw

logger = logging.getLogger(__name__)

SNAP_PREFIX = "diag:snap:"
NAMES = ("restarts", "sources", "relist", "reenrich", "stores", "item", "prevalidate", "jobs", "blacklist", "taobao", "ssaddr",
         "sscat", "ssprod", "ssship", "ssmodel", "sscan", "relgap", "sscatfix", "ssrereg", "ssimgs", "ssopts", "sssale", "ssrep", "tbsearch", "sstoday", "envready", "ssaudit", "ssshipdry", "ssfail", "pagetime", "perflog", "ssflip", "ssbody", "ptinv", "ptdetail", "ssfee")
MAX_BYTES = 400_000

#: 이름째 지우는 칸(대소문자 무시 · 부분 일치) — 주문·배송·개인 연락처
_PII_KEYS = ("buyer", "orderer", "receiver", "recipient", "address", "addr", "zipcode", "zip_code", "postcode", "phone", "tel",
             "mobile", "email", "e_mail", "customs", "pccc", "personal", "birth", "orderer_name", "shipping_name", "주문자", "수령인",
             "주소", "전화", "연락처", "이메일", "통관")
#: 남은 글자 안의 전화·이메일·통관부호 꼴
_PII_RE = [re.compile(p) for p in (r"[\w.+-]+@[\w-]+\.[\w.-]+", r"(?<!\d)01[016789][-\s.]?\d{3,4}[-\s.]?\d{4}(?!\d)",
                                    r"\+82[-\s]?\d{1,2}[-\s]?\d{3,4}[-\s]?\d{4}", r"(?<![A-Z0-9])P\d{12}(?![0-9])")]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


#: 칸 대조에서 빼는 큰 칸(상품 내용 · 고시 · 옵션) — 통관·배송 판단과 무관하고 길다
_FLAT_SKIP = ("optionInfo", "productInfoProvidedNotice", "supplementProductInfo", "seoInfo", "productCertificationInfos",
              "productAttributes", "detailContent", "images", "customerBenefit", "purchaseReviewInfo", "certificationTargetExcludeContent")


def _flat(d, pre: str = "", depth: int = 0, out=None) -> Dict:
    """몸통 칸을 「detailAttribute.originAreaInfo.importer」 꼴 한 줄로 — 칸 이름은 값으로 내보낸다(개인정보 가림이 칸 이름째 지우지 않게)."""
    out = {} if out is None else out
    if isinstance(d, dict) and depth < 4:
        for k, v in d.items():
            if k in _FLAT_SKIP:
                out[f"{pre}{k}"] = "(생략)"
                continue
            _flat(v, f"{pre}{k}.", depth + 1, out)
    else:
        v = d
        if isinstance(v, (list, dict)):
            import json as _j
            v = _j.dumps(v, ensure_ascii=False, default=str)[:80]
        out[pre[:-1]] = v if not isinstance(v, str) else v[:80]
    return out


def _ssfail(arg: str) -> Dict:
    """감독 12-04 밤 1·2 — 판매 재개 「1건 먼저」 관부가세 실패 줄 vs 지금 「판매중 + 해외 출고지」 줄 N개(읽기만 · PUT 0).
    ① 실패 줄 지금 GET의 detailAttribute·deliveryInfo ② 같은 줄을 재개와 **같은 가지·같은 인자**로 dry(보낼 몸통) ③ 통과 줄 N개 GET.
    칸마다 한 줄 — 통과 줄 전부에 있는데 보낼 몸통에 없거나 값이 다른 칸에 표시. `arg` = 「store|n」."""
    from src.services import smartstore_relist as SR, ss_address_audit as A
    from src.uploaders.naver_uploader import NaverSmartStoreUploader
    parts = (str(arg or "") + "||").split("|")
    store = (parts[0] or "gocosmos").strip()
    n = max(1, min(6, int(parts[1] or 3)))
    rs = SR.run_state(store)
    from src.services import ss_ship_switch as SW
    done = rs.get("done") or []
    bad = next((d for d in reversed(done) if not d.get("ok") and "customsTaxType" in str(d.get("raw") or "")), None)
    targets = {str(t.get("channel_no")): t for t in rs.get("targets") or []}
    want6 = rs.get("want6") or {}
    if not want6:
        # 실행은 want6를 기록에 남기지 않는다(매 걸음 base_want로 다시 계산) — 진단도 같은 값으로 dry(빈 값이면 출고지 가지를 안 탄다)
        from src.services import ss_ship_switch as SW
        want6 = (SW.base_want(store) or {}).get("want") or {}
    out = {"store": store, "run": {k: rs.get(k) for k in ("state", "started_at", "finished_at", "halt", "want6_from")},
           "want6": {SW_LABEL(k): v for k, v in want6.items()}}
    up = NaverSmartStoreUploader(account=store)
    cols, names = {}, []
    if bad:
        t = targets.get(str(bad.get("channel_no"))) or {}
        ono = str(t.get("origin_no") or bad.get("origin_no") or "")
        out["fail"] = {"channel_no": bad.get("channel_no"), "origin_no": ono, "switch_to": t.get("switch_to") or "",
                       "raw": str(bad.get("raw") or "")[:400], "naver_full": str(bad.get("naver_full") or "")[:4000]}
        g = up._api_request("GET", f"/v2/products/origin-products/{ono}")
        op = (g or {}).get("originProduct") if isinstance(g, dict) else None
        if isinstance(op, dict):
            cols["실패 줄 지금"] = _flat({"detailAttribute": op.get("detailAttribute"), "deliveryInfo": op.get("deliveryInfo"),
                                       "statusType": op.get("statusType")})
            d = SR._resume_one(up, ono, t.get("switch_to") or "", want6, dry=True)
            sw = d.get("ship") or {}
            body_op = ((sw.get("body") or {}).get("originProduct") or {})
            if body_op:
                cols["실패 줄 보낼 몸통(dry)"] = _flat({"detailAttribute": body_op.get("detailAttribute"),
                                                   "deliveryInfo": body_op.get("deliveryInfo"), "statusType": body_op.get("statusType")})
            out["dry"] = {"unchanged": bool(sw.get("unchanged")), "dry": bool(sw.get("dry")), "raw": str(sw.get("raw") or "")[:200],
                          "kept": str(sw.get("kept") or "")}
        else:
            out["fail_get_error"] = str(g)[:300]
    else:
        out["fail"] = None
    cr = A.census_rows(store)
    # 감독 12-04 밤 2(2회차): 통과 줄을 앞 n개만 고르면 배송 방법이 실패 줄과 달랐다(DIRECT 셋) — 판매중·해외 출고지 줄을
    #   (배송 방법 × 통관 판매 칸)으로 묶어 묶음마다 n개 — 실패 줄과 같은 묶음이 꼭 들어가게
    groups = {}
    for t in cr.get("rows") or []:
        if t.get("s") == "SALE" and A.ship_scope(t.get("sh"), cr) == "overseas":
            dv = t.get("dv") if isinstance(t.get("dv"), dict) else {}
            groups.setdefault((str(dv.get("deliveryType")), str(dv.get("businessCustomsClearanceSaleYn"))), []).append(t)
    out["groups"] = [{"배송 방법": k[0], "통관 판매 칸": k[1], "판매중 해외 줄 수": len(v)} for k, v in sorted(groups.items())]
    picks = [t for _k, v in sorted(groups.items()) for t in v[:n]][:12]
    for i, t in enumerate(picks, 1):
        g = up._api_request("GET", f"/v2/products/origin-products/{t['o']}")
        op = (g or {}).get("originProduct") if isinstance(g, dict) else None
        if isinstance(op, dict):
            cols[f"통과{i}"] = _flat({"detailAttribute": op.get("detailAttribute"), "deliveryInfo": op.get("deliveryInfo"),
                                     "statusType": op.get("statusType")})
            dv = t.get("dv") if isinstance(t.get("dv"), dict) else {}
            names.append({"col": f"통과{i}", "channel_no": t.get("c"), "origin_no": t.get("o"),
                          "배송 방법": dv.get("deliveryType"), "통관 판매 칸": dv.get("businessCustomsClearanceSaleYn"),
                          "관세 칸": str((op.get("detailAttribute") or {}).get("customsTaxType"))})
    out["pass_rows"] = names
    fields = sorted({f for c in cols.values() for f in c})
    passes = [c for k, c in cols.items() if k.startswith("통과")]
    dry_col = cols.get("실패 줄 보낼 몸통(dry)") or {}
    table = []
    for f in fields:
        pv = [c.get(f, "—") for c in passes]
        row = {"field": f, **{k: c.get(f, "—") for k, c in cols.items()}}
        if passes and all(v != "—" for v in pv) and len({str(v) for v in pv}) == 1 and str(dry_col.get(f, "—")) != str(pv[0]):
            row["flag"] = "통과 줄 전부 같은데 보낼 몸통이 다름"
        elif passes and all(v != "—" for v in pv) and dry_col and dry_col.get(f, "—") == "—":
            row["flag"] = "통과 줄에 있고 보낼 몸통에 없음"
        table.append(row)
    out["table"] = table
    out["flags"] = [r for r in table if r.get("flag")]
    return out


def SW_LABEL(k: str) -> str:
    from src.services import ss_ship_switch as SW
    return SW.LABEL.get(k, k)


def _pii_key(k: str) -> bool:
    kl = str(k or "").lower()
    return any(p in kl for p in _PII_KEYS)


def sanitize(obj: Any) -> Any:
    """개인정보 칸을 이름째 지우고 남은 글자의 전화·이메일·통관부호 꼴을 가린다(되살릴 수 없게)."""
    if isinstance(obj, dict):
        return {k: sanitize(v) for k, v in obj.items() if not _pii_key(k)}
    if isinstance(obj, (list, tuple)):
        return [sanitize(v) for v in obj]
    if isinstance(obj, str):
        s = obj
        for rx in _PII_RE:
            s = rx.sub("<가림>", s)
        return s
    return obj


def key_for(name: str, arg: str = "") -> str:
    return SNAP_PREFIX + name + ((":" + str(arg)[:80]) if arg else "")


# ── 진단마다(전부 읽기) ───────────────────────────────────────────────────────

def _restarts(arg: str) -> Dict:
    from src.utils import restart_log as RL
    rows = list(RL.rows() or [])
    return {"rows": rows[-60:], "n": len(rows)}


def _sources(arg: str) -> Dict:
    from src.seller_console.collect_history_store import list_items
    from src.services import source_audit as SA
    days = max(1, min(365, int(arg or 90))) if str(arg or "").isdigit() else 90
    from src.utils.test_accounts import is_test_account
    rows = [r for r in (list_items(days=days, extra_keys=SA.KEYS) or []) if not is_test_account(r.get("seller_id"))]   # 11-28 감독 6: 시험용 행 뺌
    data = {"days": days, **SA.audit(rows)}
    return {**data, "verdict": SA.verdict(data)}


FIT_BANDS = ((5, "≤5%"), (10, "5~10%"), (15, "10~15%"), (30, "15~30%"), (10 ** 9, ">30%"))


def fit_hist(fits) -> Dict:
    """오너 12-01 감독 3 — 마진 미달 줄 전부의 인상 폭 띠(현재가 확인/미확인 따로) · 「마진만 걸린 줄」(값만 맞추면 켤 수 있음) 따로."""
    out = {"live": {}, "unmeasured": {}, "only_margin": {"live": {}, "unmeasured": {}}}
    for x in fits:
        if domestic_krw(x):
            continue
        pct = float(x.get("fit_pct") or 0)
        band = next(lbl for top, lbl in FIT_BANDS if pct <= top)
        side = "live" if x.get("cost_live") else "unmeasured"
        out[side][band] = out[side].get(band, 0) + 1
        if list(x.get("exclude") or []) == ["margin_low"]:
            out["only_margin"][side][band] = out["only_margin"][side].get(band, 0) + 1
    return out


def _relist(arg: str) -> Dict:
    """셰고가(기본) 목록 요약 + 뺄 사유별 표본(사유마다 5 · 고정 시드) + 목록 만들기·판매 재개 진행."""
    from src.services import smartstore_relist as SR
    from src.services import durable_job as DJ
    store = arg or "chezgoga"
    p = SR.plan(store)
    rows = p.get("rows") or []
    rnd = random.Random(1127)
    by: Dict[str, list] = {}
    for x in rows:
        if x.get("action") != "on":
            for k in x.get("exclude") or []:
                by.setdefault(k, []).append(x)
    keep = ("channel_no", "name", "sale_price", "cost", "currency", "margin", "floor", "sold_ss", "sold_cp", "exclude",
            "exclude_detail", "our_reason", "photo_small", "tier", "category", "modified")
    samples = {k: [{f: x.get(f) for f in keep} for x in rnd.sample(xs, min(5, len(xs)))] for k, xs in by.items()}
    # 오너 11-27 11:51 ⑤: 뺄 것 표본 20 · 금지 브랜드 줄 전부를 지금 규칙(호환 액세서리 자리 빼기)으로 다시 판정 · 관리 코드 꼴 · 마지막 수정일
    skips = [x for x in rows if x.get("action") != "on"]
    keep2 = keep + ("seller_code", "vault_reason", "cost_src", "cost_note")
    skip20 = [{f: x.get(f) for f in keep2} for x in rnd.sample(skips, min(20, len(skips)))]
    from src.services import risk_gate as RG
    try:
        _bl = [b for b in RG.active_blacklist() if str(b).strip().lower() not in SR.BRAND_EXCEPT]
    except Exception:                                              # noqa: BLE001
        _bl = []
    brand_rows = []
    for x in [x for x in skips if "brand" in (x.get("exclude") or [])][:400]:
        word = (x.get("exclude_detail") or [""])[(x.get("exclude") or []).index("brand")]
        now = [w for w in RG.blacklist_words(x.get("name") or "", _bl) if SR._words_hit(x.get("name") or "", [w])]
        brand_rows.append({"channel_no": x.get("channel_no"), "name": str(x.get("name") or "")[:80], "word": word,
                           "now": ("그대로 금지 — " + now[0]) if now else "호환 액세서리 — 금지 아님(지금 규칙)"})
    from collections import Counter
    from src.services.relist_ledger import norm_code
    kinds = Counter(("CP" if norm_code(x.get("seller_code")).startswith("CP-") else ("빈칸" if not x.get("seller_code") else "품번"))
                    for x in rows)
    mods = Counter(str(x.get("modified") or "")[:10] for x in rows).most_common(12)
    # 오너 11-27 오후 ①: 마진 손계산 대조용 — 운영 입력값(환율·배대지·국제배송·관부가세·수수료·국내배송)과 켤 후보 표본 20(원가·출처·판매가·마진·사진)
    mi = {}
    try:
        import os as _os
        from src import price as P
        fx = P._build_fx_rates()
        mi = {"fx": {k: float(v) for k, v in (fx or {}).items() if isinstance(v, (int, float)) or hasattr(v, "as_tuple")},
              "forwarder_fee_jpy": _os.getenv("FORWARDER_FEE_JPY", "300"), "shipping_fee_krw": _os.getenv("SHIPPING_FEE_DEFAULT", "12000"),
              "customs_rate": _os.getenv("CUSTOMS_RATE_DEFAULT", "0.20"), "customs_threshold_krw": _os.getenv("CUSTOMS_THRESHOLD_KRW", "150000"),
              "commission_pct": float(P.commission_pct("smartstore")[0] or 0), "domestic_shipping_krw": float(P.domestic_shipping_krw("smartstore"))}
    except Exception as exc:                                       # noqa: BLE001
        mi = {"error": f"{type(exc).__name__}: {str(exc)[:120]}"}
    keep3 = keep + ("cost_src", "cost_note", "policy_price", "seller_code", "vault_reason", "src_url", "owner_ok")
    ons = [x for x in rows if x.get("action") == "on"]
    on20 = [{f: x.get(f) for f in keep3} for x in rnd.sample(ons, min(20, len(ons)))]
    # 오너 12-01 감독 3: 마진 미달 → 값 맞추면 켤 수 있는 줄(현재가 확인된 줄 먼저 · 인상 폭 작은 순)
    fitf = ("channel_no", "name", "sale_price", "fit_price", "fit_up", "fit_pct", "margin", "floor", "cost", "currency", "cost_live",
            "cost_src", "exclude")
    fits = sorted([x for x in rows if x.get("fit_price") and not domestic_krw(x)], key=lambda x: (not x.get("cost_live"), x.get("fit_pct") or 0))
    fit_rows = [{f: x.get(f) for f in fitf} for x in fits[:80]]
    return {"store": store, "plan": {k: v for k, v in p.items() if k != "rows"}, "samples": samples,
            "margin_inputs": mi, "on20": on20, "fit_rows": fit_rows, "fit_hist": fit_hist(fits),
            "skip20": skip20, "brand_rows": brand_rows, "code_kinds": dict(kinds), "modified_top": mods,
            "why_zero": SR.why_zero(p),
            "on_head": [{f: x.get(f) for f in keep} for x in rows if x.get("action") == "on"][:20],
            "build": SR.build_state(store), "run": _run_brief(DJ.status(SR._RUN_KEY.format(store))),
            # 오너 11-29 감독 2·3: 판매 재개 잠금 · 켤 것 중 품목 주의(향수·화장품·건강식품) · 실측 가격 이상 · 금지 브랜드 줄(MEMO 등)
            "auth": SR.authority(store), "policy_on": SR.policy_on(rows),
            "price_odd": [{f: x.get(f) for f in keep3} for x in rows if "price_odd" in (x.get("exclude") or [])][:40],
            "memo_rows": [{f: x.get(f) for f in keep3} for x in rows if "memo" in str(x.get("name") or "").lower()
                          or "메모" in str(x.get("name") or "")][:20],
            # 오너 11-29 감독 5: 켤 것 중 현재가 미확인 줄 — 소싱처 갈래별(아마존 · Shopify 가게 · 요시다카반 · 그 밖)
            "on_unmeasured_by_src": _src_groups([x for x in ons if not x.get("cost_live")])}


def _src_group(url: str) -> str:
    u = str(url or "").lower()
    if "amazon." in u:
        return "아마존"
    if "yoshidakaban" in u:
        return "요시다카반"
    if "/products/" in u:
        return "Shopify 가게"
    return "그 밖" if u.startswith("http") else "주소 없음"


def _src_groups(rows) -> Dict:
    from collections import Counter as _C
    from urllib.parse import urlparse as _u
    g = _C(_src_group(x.get("src_url")) for x in rows)
    hosts = _C((_u(str(x.get("src_url") or "")).hostname or "") for x in rows if _src_group(x.get("src_url")) == "Shopify 가게")
    return {"n": len(rows), "by": dict(g), "shopify_hosts": dict(hosts.most_common(30))}


def _run_brief(st: Dict) -> Dict:
    """판매 재개 기록 — 대상 목록은 빼고, 끝낸 줄은 사유 코드별 수 + 앞 5줄 원문만(크기)."""
    from collections import Counter as _C
    done = st.get("done") or []
    out = {k: v for k, v in st.items() if k not in ("targets", "done")}
    out["done_n"] = len(done)
    out["ok_n"] = sum(1 for d in done if d.get("ok"))
    from src.services.smartstore_relist import reason_code
    # [사유 코드, 수] 쌍으로 — 코드 글자(「NotValid.address…」)가 칸 이름이면 개인정보 지우개가 칸째 지운다(11-29 운영에서 {}로 나옴)
    out["fail_by_code"] = [[k, n] for k, n in _C(d.get("code") or reason_code(d.get("raw")) for d in done if not d.get("ok")).most_common()]
    out["fail_head"] = [{"channel_no": d.get("channel_no"), "raw": str(d.get("raw") or "")[:300]} for d in done if not d.get("ok")][:5]
    return out


def _reenrich(arg: str) -> Dict:
    from src.services import durable_job as DJ
    from src.services import taobao_reenrich_batch as TB
    st = DJ.status(TB.KEY)
    return {k: v for k, v in st.items() if k != "rows"}


def _stores(arg: str) -> Dict:
    from src.services.admin_diag import store_audit, store_verdict
    nos = [n.strip() for n in str(arg or "").split(",") if n.strip().isdigit()][:5]
    d = store_audit(nos)
    return {**d, "verdict": store_verdict(d)}


def _item(arg: str) -> Dict:
    """`arg` = 마켓 상품번호(글자 검색) 또는 수집 행 id 앞 8자리 이상(오너 11-29 감독 4 — 아마존 4행은 행 id로만 안다)."""
    from src.services.admin_diag import item_audit, item_verdict
    d = item_audit(str(arg or "")[:36])
    return {**d, "verdict": item_verdict(d)}


def _prevalidate(arg: str) -> Dict:
    """`arg` = 수집 행 id[|마켓,마켓] — 관리자 진단 화면과 같은 읽기 전용 사전검증(드라이: 행에 쓰지 않음 · 전송 0)."""
    from src.seller_console import collect_history_store as chs
    item_id, _, mk = str(arg or "").partition("|")
    item = chs.get(item_id.strip())
    if not item:
        return {"error": "그 상품을 못 찾았어요."}
    markets = [m.strip() for m in (mk or "coupang:gogane,coupang:woojoo").split(",") if m.strip()][:6]
    from src.order_webhook import app
    from src.seller_console.views import diag_prevalidate_data
    with app.test_request_context("/_diag_export"):
        data, verdict = diag_prevalidate_data(item, markets)
    return {**data, "verdict": verdict}


def _jobs(arg: str) -> Dict:
    """관리자 긴 작업 줄(durable_job) — 상태·진행·멈춤."""
    from src.services import durable_job as DJ
    from src.db import image_translate_queue_pg as st
    idx = dict(st.state_get(DJ.INDEX_KEY) or {})
    out = {}
    for key in list(idx)[:30]:
        s = DJ.status(key)
        out[key] = {k: s.get(k) for k in ("state", "kind", "progress", "stalled", "idle_sec", "started_at", "finished_at", "error", "steps")}
    return {"jobs": out}


def _blacklist_diag(arg: str) -> Dict:
    """오너 11-27 15:18 0-2 — 운영 금지 브랜드 목록 원문(env COUPANG_BLACKLIST85) · 브랜드 낱말로 거른 것 · 허용 목록 · 지금 막는 것(읽기만)."""
    from src.pipeline.coupang_replicate import load_blacklist85
    from src.services import risk_gate as RG
    raw = load_blacklist85()
    return {"source": raw.get("source"), "count": raw.get("count"), "terms": list(raw.get("terms") or []),
            "brand_terms": RG._blacklist(), "allow": sorted(RG.allowlist()), "active": RG.active_blacklist()}


def _taobao_diag(arg: str) -> Dict:
    """오너 11-27 오후 ③ — 온바운드 「5000: data error」 상품번호를 다른 길(mtop)로 읽어 건별 판정(읽기만 · 행 쓰기 0).
    arg = 상품번호 쉼표(최대 10). 경로는 앱 자동 경로(`taobao_auto.effective_route`)와 같다."""
    from src.collectors import taobao_mtop as T
    try:
        from src.services.taobao_auto import effective_route
        via = effective_route() or "relay"
    except Exception:                                              # noqa: BLE001
        via = "relay"
    if via == "onebound":
        via = "relay"
    out = []
    for iid in [x.strip() for x in str(arg or "").split(",") if x.strip().isdigit()][:10]:
        try:
            r = T.probe(iid, via=via)
            d = r.get("detail") or {}
            txt = f"{r.get('reason') or ''} {r.get('kind') or ''}"
            gone = any(w in txt for w in ("下架", "不存在", "已删除", "ITEM_NOT_FOUND", "NOT_EXIST", "宝贝不存在", "delisted", "not found"))
            out.append({"item_id": iid, "via": r.get("via"), "state": r.get("state"), "kind": r.get("kind"), "reason": str(r.get("reason") or "")[:200],
                        "title": str(d.get("title") or "")[:80], "price": d.get("price"), "skus": len(d.get("skus") or []) if isinstance(d.get("skus"), list) else d.get("skus"),
                        "desc_images": r.get("desc_images"), "verdict": ("소싱처에서 내려감" if gone else ("읽힘" if r.get("state") == "ok" else "못 읽음(막힘·오류)"))})
        except Exception as exc:                                   # noqa: BLE001
            out.append({"item_id": iid, "verdict": "못 읽음", "reason": f"{type(exc).__name__}: {str(exc)[:160]}"})
    return {"via": via, "rows": out}


def _ssaddr(arg: str) -> Dict:
    """오너 11-29 감독 1 — 스토어 주소록(id·이름·국내/해외 구분) · 판매중 3·판매중지 3 배송 칸 · 출고지 전수 분포(긴 작업).
    네이버 **조회만** · 주소 글자·전화는 싣지 않는다. arg = 스토어(chezgoga · gocosmos)."""
    from src.seller_console import smartstore_routing as R
    from src.services import ss_address_audit as A
    store, _, opt = (arg or "chezgoga").strip().partition("|")
    if store not in R.STORES:
        return {"error": f"그런 스토어가 없어요: {store[:20]}"}
    if opt == "deliv":
        # 오너 11-30 감독 8: 해외·국내 출고지 판매중 원문 대조(함께 바뀌어야 할 칸) · 전자상거래업자부호 같은 칸이 API에 있나
        up = A._up(store)
        return {"deliv": A.deliv_compare(store, up=up), "seller": A.seller_codes(up)}
    if opt == "force":
        A.start_census(store, force=True)
    return A.build(store)


def _sscat(arg: str) -> Dict:
    """오너 11-30 감독 3 — 카테고리 어긋남 전수(판매중·판매중지) · 줄마다 지금 → 제안 · 근거 · 지금 가능/권한 뒤(읽기만)."""
    from src.services import ss_category_audit as CA
    return CA.audit((arg or "chezgoga").strip(), limit=300)


def _ssprod(arg: str) -> Dict:
    """오너 11-30 감독 5 — 스스 채널 번호 하나를 두 스토어에서 직접 읽어 원상품 번호·관리 코드 → 수집 행 확정(읽기만)."""
    from src.seller_console import smartstore_routing as R
    from src.services import ss_address_audit as A
    no = "".join(ch for ch in str(arg or "") if ch.isdigit())[:15]
    out = {"channel_no": no, "stores": {}}
    for st in R.STORES:
        up = A._up(st)
        res = up._api_request("GET", f"/v2/products/channel-products/{no}")
        err = A._err(res)
        if err:
            out["stores"][st] = {"error": err[:200]}
            continue
        op = (res or {}).get("originProduct") or {}
        ch = (res or {}).get("smartstoreChannelProduct") or {}
        cr = A.census_rows(st)
        hit = next((t for t in cr.get("rows") or [] if str(t.get("c")) == no), {})
        out["stores"][st] = {"name": str(op.get("name") or "")[:80], "status": op.get("statusType"),
                             "seller_code": ((op.get("detailAttribute") or {}).get("sellerCodeInfo") or {}).get("sellerManagementCode"),
                             "channel_name": str(ch.get("channelProductName") or "")[:80], "origin_no": hit.get("o") or "",
                             "census_code": hit.get("k") or ""}
    from src.db import collect_history_pg as P
    found = []
    for st, d in out["stores"].items():
        for q in [d.get("origin_no"), no]:
            if q:
                for r in P.find_by_text(str(q), limit=3) or []:
                    found.append({"store": st, "by": q, "id": r.get("id"), "title": str(r.get("title") or "")[:60], "url": r.get("url")})
    out["collect_rows"] = found
    return out


def _ssship(arg: str) -> Dict:
    """오너 11-30 감독 8 — 해외 출고지로 맞추기 목록(읽기만 · 저장) + 지금 실행 기록."""
    from src.services import ss_ship_switch as SW
    store = (arg or "chezgoga").strip()
    p = SW.build_plan(store)
    if not p.get("ok"):
        return p
    # 12-01: 6칸 이름에 address·customs가 들어 있어 개인정보 가림이 칸째 지웠다 — 진단엔 한글 칸 이름으로(값은 숫자·코드뿐)
    def ko(d):
        return {SW.LABEL.get(k, k): v for k, v in (d or {}).items()}
    pf = dict(p.get("profile") or {})
    for k in ("dist", "unanimous", "dist_sale"):
        pf[k] = ko(pf.get(k))
    head = [{**{k: v for k, v in r.items() if k not in ("before6", "want")}, "전6칸": ko(r.get("before6")), "후6칸": ko(r.get("want"))}
            for r in p["targets"][:40]]
    return {**{k: v for k, v in p.items() if k not in ("targets", "keep", "want", "profile")}, "맞출값": ko(p.get("want")), "근거": pf,
            "targets_head": head, "keep": p["keep"][:80],
            "locked": SW.locked(store), "run": {k: v for k, v in SW.run_state(store).items() if k not in ("targets", "done", "prev_done")}}


def _ssshipdry(arg: str) -> Dict:
    """오너 12-04 오후 감독 6 — 해외 출고지 맞추기 목록을 **보내지 않고** 시험(GET만): 관부가세 칸이 빈 줄(12-03 실패 2건과 같은 꼴) 몇 줄 ·
    채운 뒤 몸통에 관부가세가 들어가는지 · 원산지 칸 모양. `arg` = 「store|시작|개수」(한 번에 많아야 150줄)."""
    from collections import Counter
    from src.services import ss_ship_switch as SW
    from src.uploaders.naver_uploader import NaverSmartStoreUploader
    parts = (str(arg or "") + "||").split("|")
    store = (parts[0] or "gocosmos").strip()
    start, n = int(parts[1] or 0), min(150, int(parts[2] or 150))
    p = SW.plan(store)
    tg = list(p.get("targets") or [])
    want = p.get("want") or {}
    up = NaverSmartStoreUploader(account=store)
    tally, ct_b, ct_a, oa, errs, samp = Counter(), Counter(), Counter(), Counter(), [], []
    for t in tg[start:start + n]:
        r = SW.dry_one(up, str(t.get("origin_no") or ""), t.get("want") or want)
        if not r.get("ok"):
            tally["읽기 실패"] += 1
            errs.append(str(r.get("error") or "")[:120])
            continue
        tally["바뀜" if r["changes"] else "이미 같음"] += 1
        tally["관부가세 빈 줄(실패 2건 꼴)"] += int(bool(r["needs_fill"]))
        ct_b[r["customs_before"]] += 1
        ct_a[r["customs_after"]] += 1
        oa[f"{r['origin_area']}·수입자{'있음' if r['importer'] else '없음'}"] += 1
        if r["needs_fill"] and len(samp) < 5:
            samp.append({"channel_no": t.get("channel_no"), "전": r["customs_before"], "후": r["customs_after"]})
    return {"store": store, "plan_at": p.get("at"), "targets": len(tg), "slice": [start, start + n], "tally": dict(tally),
            "customs_before": dict(ct_b), "customs_after": dict(ct_a), "origin_area": dict(oa.most_common(8)), "errors": errs[:5], "sample": samp}


def _ssmodel(arg: str) -> Dict:
    """오너 12-01 감독 2·3 — 쇼핑 검색 API 대신 쓸 길 확인(읽기만): 커머스 카탈로그 `GET /v1/product-models`를 상품명으로.
    `arg` = 「store|상품명」. 파라미터 이름이 문서에 안 보여 몇 가지로 불러 보고 상태·응답 앞부분·카테고리 칸만 돌려준다.
    + 앱 키로 쇼핑 검색 `openapi.naver.com/v1/search/shop.json` 한 번(상태·오류 코드만 · 키 값 0)."""
    import json as _json
    from src.services import ss_address_audit as A
    store, _, q = str(arg or "").partition("|")
    store, q = (store or "chezgoga").strip(), (q or "").strip()
    if q.startswith("c:"):                                             # 진단 인자는 ASCII만 — 채널 번호로 받아 이름은 집계 줄에서
        hit = next((t for t in A.census_rows(store).get("rows") or [] if str(t.get("c")) == q[2:]), {})
        q = str(hit.get("n") or "")
    q = (q or "TRAYVAX wallet")[:60]
    up = A._up(store)
    out = {"store": store, "query": q, "models": []}
    from urllib.parse import urlencode
    for params in ({"name": q}, {"modelName": q}, {"keyword": q}, {"query": q}):
        res = up._api_request("GET", "/v1/product-models?" + urlencode({**params, "size": 5}))
        err = A._err(res)
        body = res if isinstance(res, dict) else {}
        items = body.get("contents") or body.get("simpleProductModels") or body.get("productModels") or []
        out["models"].append({"param": list(params)[0], "error": err[:300] if err else "", "keys": sorted(body.keys())[:12],
                              "n": len(items) if isinstance(items, list) else None,
                              "head": [{k: v for k, v in (it or {}).items() if k in ("id", "name", "wholeCategoryId", "wholeCategoryName",
                                       "categoryId", "lowestPrice", "lowPrice", "price", "brandName", "manufacturerName")}
                                       for it in (items or [])[:3] if isinstance(it, dict)]})
    import os
    import requests
    key = (os.getenv("NAVER_SEARCH_CLIENT_ID") or "").strip()
    sec = (os.getenv("NAVER_SEARCH_CLIENT_SECRET") or "").strip()
    if not key:
        out["shop"] = {"error": "NAVER_SEARCH_CLIENT_ID 없음(앱 환경)"}
    else:
        try:
            r = requests.get("https://openapi.naver.com/v1/search/shop.json", params={"query": q, "display": 3}, timeout=12,
                             headers={"X-Naver-Client-Id": key, "X-Naver-Client-Secret": sec})
            j = {}
            try:
                j = r.json()
            except Exception:                                          # noqa: BLE001
                pass
            out["shop"] = {"http": r.status_code, "errorCode": j.get("errorCode"), "errorMessage": str(j.get("errorMessage") or "")[:120],
                           "total": j.get("total"), "head": [{k: it.get(k) for k in ("category1", "category2", "category3", "lprice")}
                                                             for it in (j.get("items") or [])[:3]]}
        except Exception as exc:                                       # noqa: BLE001
            out["shop"] = {"error": f"{type(exc).__name__}: {str(exc)[:120]}"}
    return out


def _sscan(arg: str) -> Dict:
    """오너 12-01 감독 2 — 카테고리 전수(쿠팡 예측 다리 · 브랜드 뺀 상품명). 「store」 = 결과(없으면 시작) · 「store|start」 = 다시 시작."""
    from src.services import ss_category_scan as CS
    store, _, opt = str(arg or "chezgoga").partition("|")
    store = store.strip() or "chezgoga"
    r = CS.result(store)
    if opt.strip() == "start" or (not r.get("ok") and r.get("state") in ("없음", "failed", None)):
        st = CS.start(store, force=(opt.strip() == "start"))
        return {"started": st, "result": {k: v for k, v in r.items() if k != "bad"}}
    if not r.get("ok"):
        return r
    r.pop("all", None)                                             # 2천 줄 원문은 진단 한도(240KB)를 넘는다 — 묶음·어긋남만
    keep = ("s", "c", "o", "n", "now", "sug_path", "sug_id", "mode", "score", "why", "fixable", "when", "q")
    r["bad"] = [{k: x.get(k) for k in keep} for x in r["bad"][:400]]
    r["sample"] = [{k: x.get(k) for k in keep} for x in r["sample"]]
    return r


def _sscatfix(arg: str) -> Dict:
    """오너 12-01 감독 2 — 카테고리 고칠 목록 만들기(반려 단서 + 쿠팡 예측 다리 · 읽기만 · 목록 저장 — 화면 「고칠 목록 만들기」와 같음).
    묶음별 건수·지금 가능 · 다시 등록 갈래 · 못 정한 줄은 줄마다 이유."""
    from src.services import ss_category_fix as CF
    store = (arg or "chezgoga").strip() or "chezgoga"
    p = CF.build_plan(store)
    keep = ("channel_no", "name", "status", "now", "to_path", "when", "src", "why")
    return {**{k: v for k, v in p.items() if k not in ("groups", "redo", "none")},
            "groups": [{k: g[k] for k in ("key", "n", "now_n", "to_id")} | {"head": [{f: r.get(f) for f in keep} for r in g["rows"][:5]]}
                       for g in p.get("groups") or []],
            "redo_head": [{f: r.get(f) for f in keep} for r in (p.get("redo") or [])[:40]],
            "none": [{f: r.get(f) for f in ("channel_no", "name", "now", "none_why")} for r in p.get("none") or []]}


def _ssimgs(arg: str) -> Dict:
    """오너 12-02 감독 6 — 사진 재료(읽기만). `store|nm` = 이름 일치 줄마다 우리 사진 전부(대표+추가 · 원상품 조회) + 공식몰 주소 ·
    `store|reps|k` = 목록 줄 대표 사진 주소 500줄씩 k번째 조각(대표 사진이 상품이 아닌 줄 전수용 · 읽기 한도 240KB)."""
    from src.services import smartstore_relist as SR
    store, _, rest = (arg or "chezgoga").strip().partition("|")
    mode, _, part = rest.partition("|")
    rows = SR.plan(store).get("rows") or []
    if mode == "reps":
        k = int(part or 0)
        sl = rows[k * 500:(k + 1) * 500]
        return {"store": store, "part": k, "parts": -(-len(rows) // 500), "n": len(sl),
                "rows": [[str(x.get("channel_no") or ""), str(x.get("rep_image") or "")] for x in sl if x.get("rep_image")]}
    nm = [x for x in rows if "cost_name_only" in (x.get("exclude") or [])]
    from src.uploaders.naver_uploader import NaverSmartStoreUploader
    up = NaverSmartStoreUploader(account=store)
    out = []
    for x in nm[:120]:
        res = up._api_request("GET", f"/v2/products/origin-products/{x.get('origin_no')}")
        im = ((res or {}).get("originProduct") or {}).get("images") or {} if isinstance(res, dict) else {}
        urls = [str((im.get("representativeImage") or {}).get("url") or "")] + [str(o.get("url") or "") for o in im.get("optionalImages") or []
                                                                               if isinstance(o, dict)]
        out.append({"c": str(x.get("channel_no") or ""), "k": x.get("seller_code"), "n": str(x.get("name") or "")[:60],
                    "url": str(x.get("src_url") or ""), "ours": [u for u in urls if u][:10]})
    return {"store": store, "n": len(out), "of": len(nm), "rows": out}


def _ssopts(arg: str) -> Dict:
    """오너 12-02 감독 4 — 옵션 있는 줄의 옵션 조합 이름·추가금(출고지 전수에서 · 읽기만). `store|k` = 400줄씩 k번째 조각.
    줄: [채널, 관리 코드, 상품명 앞 50자, [[조합 이름, 추가금]…]]. 블루호스트 변형 고르기가 이 이름으로 소싱처 변형을 맞춘다."""
    from src.services import ss_address_audit as A
    store, _, part = (arg or "chezgoga").strip().partition("|")
    cr = A.census_rows(store)
    if not cr.get("ok"):
        return {"ok": False, "why": cr.get("why")}
    rows = [t for t in cr["rows"] if t.get("opt")]
    k = int(part or 0)
    sl = rows[k * 400:(k + 1) * 400]
    return {"store": store, "census_at": cr.get("at"), "with_opt": len(rows), "part": k, "parts": -(-len(rows) // 400),
            "no_opt_field": sum(1 for t in cr["rows"] if "opt" not in t),
            "rows": [[str(t.get("c") or ""), str(t.get("k") or ""), str(t.get("n") or "")[:50], t["opt"]] for t in sl]}


def _ssrereg(arg: str) -> Dict:
    """오너 12-02 감독 3 — 다시 등록 목록 만들기(읽기만 · 목록 저장) · 줄마다 판매·리뷰·찜 · 판정."""
    from src.services import ss_reregister as RR
    store = (arg or "chezgoga").strip() or "chezgoga"
    p = RR.build_plan(store)
    if not p.get("ok"):
        return p
    keep = ("channel_no", "name", "status", "group", "now", "to_path", "to_why", "sold_ss", "sold_cp", "sold_unknown", "reviews", "wish", "verdict",
            "fit_price")
    return {**{k: v for k, v in p.items() if k != "rows"}, "rows": [{k: r.get(k) for k in keep} for r in p["rows"][:400]]}


def _sssale(arg: str) -> Dict:
    """오너 12-02 오후 감독 1 — 판매중 줄 마진 전수(읽기만 · 목록 저장 — 화면 「판매중 마진 다시 보기」와 같음).
    `store` = 다시 만들고 요약 · `store|read` = 저장본만. 표본 20(고정 시드) · 손계산 재료 3줄(역마진·하한 미만·통과 각 1) · 작업별 건수."""
    from src.services import ss_sale_margin as SM
    from src.services import smartstore_relist as SR
    store, _, opt = (arg or "chezgoga").strip().partition("|")
    store = store or "chezgoga"
    p = SM.plan(store) if opt == "read" else SM.build_plan(store, disc_budget=150.0)
    if not p.get("ok"):
        return p
    rows = p.get("rows") or []
    keep = ("channel_no", "name", "sale_price", "stock", "cost", "currency", "cost_src", "cost_live", "cost_note", "margin", "floor",
            "fit_price", "fit_pct", "neg", "src_state", "dup_of", "rereg", "sold_ss", "sold_cp", "category", "odd")
    rnd = random.Random(1202)
    pick = lambda xs: [{k: x.get(k) for k in keep} for x in xs]           # noqa: E731
    neg = [x for x in rows if x.get("neg") and x.get("cost_live") and not x.get("odd")]
    low = [x for x in rows if x.get("below") and not x.get("neg") and x.get("cost_live") and not x.get("odd")]
    okr = [x for x in rows if x.get("margin") is not None and not x.get("below") and x.get("cost_live")]
    hand = [x for x in (neg[:1] + low[:1] + okr[:1])]
    mi = SR_margin_inputs()
    modes = {m: {"n": len(SM.targets(store, m, p=p)), "head": SM.targets(store, m, p=p)[:15]} for m in SM.MODES}
    from collections import Counter
    return {**{k: v for k, v in p.items() if k != "rows"}, "modes": modes, "margin_inputs": mi,
            "sample20": pick(rnd.sample(rows, min(20, len(rows)))), "hand3": pick(hand),
            "neg_rows": pick(sorted(neg, key=lambda x: float(x.get("margin") or 0))[:40]),
            "odd_rows": pick([x for x in rows if x.get("below") and x.get("cost_live") and x.get("odd")][:30]),
            "unmeasured_by_src": dict(Counter(str(x.get("cost_src") or "원가 없음").split("(")[0] for x in rows
                                              if x.get("cost") is None or not x.get("cost_live")).most_common(12)),
            "price_run": {k: v for k, v in SM.run_state(store).items() if k != "targets"}, "auth": SM.authority(store)}


def SR_margin_inputs() -> Dict:
    """손계산 재료 — 운영 환율·배대지·국제배송·관부가세·수수료·국내배송(판매 재개 진단과 같은 값)."""
    try:
        import os as _os
        from src import price as P
        fx = P._build_fx_rates()
        return {"fx": {k: float(v) for k, v in (fx or {}).items() if isinstance(v, (int, float)) or hasattr(v, "as_tuple")},
                "forwarder_fee_jpy": _os.getenv("FORWARDER_FEE_JPY", "300"), "shipping_fee_krw": _os.getenv("SHIPPING_FEE_DEFAULT", "12000"),
                "customs_rate": _os.getenv("CUSTOMS_RATE_DEFAULT", "0.20"), "customs_threshold_krw": _os.getenv("CUSTOMS_THRESHOLD_KRW", "150000"),
                "commission_pct": float(P.commission_pct("smartstore")[0] or 0), "domestic_shipping_krw": float(P.domestic_shipping_krw("smartstore"))}
    except Exception as exc:                                       # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {str(exc)[:120]}"}


def _ssrep(arg: str) -> Dict:
    """오너 12-02 오후 감독 4 — 대표 사진 직접 바꾸기 목록·지난 실행·켤 목록에서 뺀 줄 수(읽기만)."""
    from src.services import ss_rep_photo as RP
    store = (arg or "chezgoga").strip() or "chezgoga"
    return {"store": store, **RP.view(store), "bad": sorted(RP.bad_channels(store))}


TB_PRESET = {"tosummer": ["观夏", "观夏 香薰", "To Summer 观夏"]}       # 12-02 오후 감독 5: To Summer(관샤 観夏) — 중국 향 브랜드


def _tbsearch(arg: str) -> Dict:
    """오너 12-02 오후 감독 5 — 온바운드(万邦) 타오바오 **검색**으로 브랜드 공식 가게 찾기(To Summer 등 · 읽기만).
    arg = 검색어(「|」로 여럿 · 최대 3) — 검색어마다 1번(온바운드 일일 한도 한 칸씩 · 막힘이면 안 부름). 제목·값·가게·상품번호만.
    볼트 읽기 길(diagro)은 인자를 ASCII로만 받는다 → 미리 정한 이름(`TB_PRESET`)이면 서버에서 한자 검색어로 바꾼다."""
    from src.collectors import taobao_provider_onebound as OB
    qs = []
    for q in str(arg or "").split("|"):
        q = q.strip()
        qs += TB_PRESET.get(q.lower(), [q] if q else [])
    qs = qs[:3]
    if OB.keys_missing():
        return {"ok": False, "why": "온바운드 키 없음"}
    blk = OB.quota_block()
    if blk:
        return {"ok": False, "why": "온바운드 일일 한도 막힘", "block": blk}
    out = []
    for q in qs:
        if not OB._take():
            out.append({"q": q, "ok": False, "why": "오늘 온바운드 한도 다 씀"}); break
        try:
            st, txt = OB.search_items(q, transport=_tb_transport())
            j = json.loads(txt or "{}")
        except Exception as exc:                                   # noqa: BLE001
            out.append({"q": q, "ok": False, "why": f"{type(exc).__name__}: {str(exc)[:120]}"}); continue
        items = ((j.get("items") or {}).get("item") or []) if isinstance(j.get("items"), dict) else []
        out.append({"q": q, "ok": st == 200 and not j.get("error"), "status": st, "error": str(j.get("error") or j.get("reason") or "")[:160],
                    "n": len(items), "items": [{k: it.get(k) for k in ("title", "price", "promotion_price", "num_iid", "nick", "seller_nick",
                                                                        "shop_title", "sales", "detail_url")} for it in items[:25]]})
    return {"ok": True, "rows": out, "used_today": OB.used_today()}


def _tb_transport():
    """시험이 바꿔 끼우는 자리 — 운영은 None(온바운드 모듈이 직접 부름)."""
    return None


def _relgap(arg: str) -> Dict:
    """오너 12-01 감독 4 — 원가 못 찾은 줄 전부(원본 주소 없음 · 쿠팡 미러 · 이름 일치) — 관리 코드·이름·원가 출처·소싱처 호스트만(읽기만).
    갈래별 건수는 CC가 볼트 장부와 대조해 낸다(쿠팡 미러가 어느 장부에서 왜 빠졌나 · 접두별 공식몰)."""
    from urllib.parse import urlparse
    from collections import Counter
    from src.services import smartstore_relist as SR
    store, _, opt = (arg or "chezgoga").strip().partition("|")
    store = store or "chezgoga"
    rows = SR.plan(store).get("rows") or []
    if opt == "sum":                                                     # 셰고가는 줄 전부가 읽기 한도(240KB)를 넘는다 — 건수만
        def pre(c):
            c = str(c or "")
            if c.startswith("CP-"):
                return "CP"
            if re.match(r"^[0-9a-f]{24}$", c):
                return "24자리 16진"
            if re.match(r"^B0[A-Z0-9]{8}$", c):
                return "ASIN"
            return c.split("-")[0][:10].upper() or "(없음)"
        out = {"store": store, "plan_at": SR.plan(store).get("at")}
        for k in ("no_source", "mirror", "cost_name_only"):
            rs = [x for x in rows if k in (x.get("exclude") or [])]
            out[k] = {"n": len(rs), "prefix": dict(Counter(pre(x.get("seller_code")) for x in rs).most_common(20)),
                      "host": dict(Counter(urlparse(str(x.get("src_url") or "")).netloc or "(없음)" for x in rs).most_common(12)),
                      "also": dict(Counter(e for x in rs for e in (x.get("exclude") or []) if e != k).most_common(8))}
        return out
    want = ("no_source", "mirror", "cost_name_only")
    out = {k: [] for k in want}
    for x in rows:
        ex = x.get("exclude") or []
        for k in want:
            if k in ex:
                out[k].append({"c": x.get("channel_no"), "o": x.get("origin_no"), "k": x.get("seller_code"), "n": str(x.get("name") or "")[:70],
                               "cost": x.get("cost"), "cur": x.get("currency"), "src": x.get("cost_src"),
                               "host": urlparse(str(x.get("src_url") or "")).netloc, "cat": str(x.get("category") or "")[:40],
                               "detail": [d for d in (x.get("exclude_detail") or []) if d][:2],
                               # 12-01 감독 4: 이름 일치 줄 사진 대조용(우리 대표 사진 · 이름으로 찾은 공식몰 상품 주소) — 볼트 파일에만
                               **({"rep": str(x.get("rep_image") or ""), "url": str(x.get("src_url") or "")} if k == "cost_name_only" else {})})
    return {"store": store, "plan_at": SR.plan(store).get("at"), "n": {k: len(v) for k, v in out.items()}, **out}


def _sstoday(arg: str) -> Dict:
    """오너 12-03 감독 7 — 화면 맨 위 「오늘 누를 것」 그대로(읽기만 · 화면과 같은 재료 `owner_today.screen_data`).
    보고 맨 위 「오너가 누를 것」 표를 화면 숫자 그대로 옮기려고 둔다."""
    from src.services import owner_today as OT
    store = (arg or "gocosmos").strip()
    d = OT.screen_data(store)
    t = d.get("today") or {}
    keep = ("no", "key", "label", "n", "when", "sub", "done", "ok", "fail", "undo", "running", "line")
    out = {"store": store, "plan_at": (d.get("plan") or {}).get("at"), "locked": bool((d.get("auth") or {}).get("locked")),
           "todo_n": t.get("todo_n"), "now_n": t.get("now_n"), "first": t.get("first"),
           "steps": [{k: s.get(k) for k in keep} for s in t.get("steps") or []]}
    # 오너 12-03 긴급 3 — 자동 값 올리기 첫 회 원문(상태 · 지난 실행 · 건별 전→후)을 CC가 그대로 읽어 보고한다(읽기만)
    try:
        from src.services import ss_sale_margin as SM
        out["auto"] = SM.auto_state(store)
        r = SM.run_state(store) or {}
        dk = ("channel_no", "name", "mode", "ok", "before_price", "sale_price", "fit_price", "code", "raw")
        out["last_run"] = {**{k: r.get(k) for k in ("state", "kind", "mode", "auto", "total", "ok_count", "started_at", "finished_at",
                                                      "halt", "halt_why", "halt_raw", "tally")},
                           "done": [{k: (str(x.get(k))[:200] if k == "raw" else x.get(k)) for k in dk if k in x} for x in (r.get("done") or [])[:80]]}
    except Exception as exc:                                       # noqa: BLE001 — 진단은 화면 숫자만으로도 쓸모 있다
        out["auto_error"] = str(exc)[:200]
    return out



def _ssaudit(arg: str) -> Dict:
    """오너 12-04 감독 1·3 — 오늘 보낸 것의 결과 원문(읽기만 · 상품 조회 GET만 · 손님 정보 없음).
    `store` 또는 `store|채널번호,채널번호`. 판매중 고치기 오늘 줄(작업별) · 자리 비우기 중복 묶음 표본 · 판매 재개 지난 실행(실패 원문) ·
    이어서 상태 · 2시간 지켜보기 · 판매중 수/빈자리 · 오늘 가격 줄 다시 읽기(맞춘가와 같은지 · 상태) · 지정 채널 지금 값."""
    from collections import Counter
    from datetime import datetime, timedelta, timezone
    from src.services import ss_sale_margin as SM
    from src.services import smartstore_relist as SR
    from src.services import first_verify as FV
    from src.services import ss_relist_watch as W
    from src.services import risk_gate as RG
    from src.seller_console import smartstore_routing as R
    store, _, chs = (arg or "gocosmos").strip().partition("|")
    store = store or "gocosmos"
    want_ch = [c.strip() for c in chs.split(",") if c.strip()]
    kst = (datetime.now(timezone.utc) + timedelta(hours=9)).strftime("%Y-%m-%d")

    def _kday(at: str) -> str:
        try:
            return (datetime.fromisoformat(str(at)) + timedelta(hours=9)).strftime("%Y-%m-%d")
        except Exception:                                          # noqa: BLE001
            return ""
    done = SM.done_rows(store)
    days = sorted({_kday(d.get("at")) for d in done if d.get("at")})[-3:]
    by_day = {dy: dict(Counter(str(d.get("mode")) + (" 되돌림" if d.get("reverted") else "") for d in done if _kday(d.get("at")) == dy)) for dy in days}
    p = SM.plan(store)
    prow = {str(x.get("channel_no")): x for x in (p.get("rows") or [])}
    free = [d for d in done if d.get("mode") == "free" and _kday(d.get("at")) in days]
    dup = [d for d in free if (prow.get(str(d.get("channel_no"))) or {}).get("dup_of")]
    sample = []
    for d in dup[:5]:
        keep = str(prow[str(d["channel_no"])].get("dup_of") or "")
        sample.append({"내린": d.get("channel_no"), "내린_이름": str(d.get("name") or "")[:50], "남긴": keep,
                       "남긴_이름": str((prow.get(keep) or {}).get("name") or "")[:50], "at": d.get("at")})
    rs = SR.run_state(store) or {}
    rdone = rs.get("done") or []
    relist = {**{k: rs.get(k) for k in ("state", "kind", "total", "ok_count", "started_at", "finished_at", "by", "after_counts", "halt", "halt_why")},
              "fail": [{"channel_no": d.get("channel_no"), "name": str(d.get("name") or "")[:50], "raw": str(d.get("raw") or "")[:400],
                        "code": d.get("code")} for d in rdone if not d.get("ok")],
              "ok": [{"channel_no": d.get("channel_no"), "name": str(d.get("name") or "")[:50]} for d in rdone if d.get("ok")][:20]}
    try:
        from src.services import today_chain as TC
        chain = TC.state(store)
    except Exception as exc:                                       # noqa: BLE001
        chain = {"error": str(exc)[:120]}
    lab = R.store_label(store)
    since = days[0] if days else kst
    rej = [{k: r.get(k) for k in ("product_no", "title", "reason", "kind", "date")} for r in RG.rejected_products()
           if lab in str(r.get("market") or "") and str(r.get("date") or "")[:10] >= since]
    rp = SR.plan(store) or {}
    counts = {"relist_plan_at": rp.get("at"), "status_counts": rp.get("status_counts"), "now_count": rp.get("now_count"),
              "limit": rp.get("limit"), "room": rp.get("room"), "sale_plan_at": p.get("at"), "sale_read": p.get("n")}
    up = None
    try:
        from src.uploaders.naver_uploader import NaverSmartStoreUploader
        up = NaverSmartStoreUploader(account=store)
    except Exception as exc:                                       # noqa: BLE001
        counts["up_error"] = str(exc)[:120]
    today_price = [d for d in done if d.get("mode") in ("price", "price_big") and _kday(d.get("at")) in days][:120]
    reread = {"n": len(today_price), "same_as_fit": 0, "differs": [], "status": {}}
    st_c: Counter = Counter()
    for d in today_price:
        op = FV._read(store, str(d.get("origin_no") or ""), up) if d.get("origin_no") else None
        if not op or op.get("_error"):
            reread["differs"].append({"channel_no": d.get("channel_no"), "why": (op or {}).get("_error") or "못 읽음"})
            continue
        now_p = int(float(op.get("salePrice") or 0))
        want = int(d.get("before_price") or 0) if d.get("reverted") else int(d.get("fit_price") or 0)
        st_c[str(op.get("statusType") or "")] += 1
        if now_p == want:
            reread["same_as_fit"] += 1
        else:
            reread["differs"].append({"channel_no": d.get("channel_no"), "name": str(d.get("name") or "")[:40], "now": now_p, "want": want,
                                      "reverted": bool(d.get("reverted"))})
    reread["status"] = dict(st_c)
    picks = []
    for ch in want_ch[:20]:
        org = str((prow.get(ch) or {}).get("origin_no") or next((d.get("origin_no") for d in done if str(d.get("channel_no")) == ch), "") or "")
        op = FV._read(store, org, up) if org else None
        picks.append({"channel_no": ch, "origin_no": org, "price": (op or {}).get("salePrice"), "status": (op or {}).get("statusType"),
                      "error": (op or {}).get("_error") if op else "origin_no 모름"})
    return {"store": store, "kst_today": kst, "days": days, "done_by_day": by_day, "free_dup_sample": sample, "free_rows": len(free),
            "free_dup_rows": len(dup), "relist_last_run": relist, "chain": chain, "watch_rows": [r for r in W.rows() if r.get("store") == store][:40],
            "rejected_recent": rej[:40], "counts": counts, "price_reread": reread, "picks": picks,
            "last_runs": (SM.last_runs(store) if hasattr(SM, "last_runs") else {})}

def apple_start_check() -> Dict:
    """오너 12-04 오후 감독 7 — 애플 키 4칸을 넣은 뒤 「로그인 시작」이 애플로 넘어가는지(앱 안에서 한 번 · 따라가지 않음).
    돌려주는 것: 상태 · 넘어가는 곳(호스트·경로) · client_id가 env와 같은가(값은 싣지 않음) · 돌아올 주소 · 통과 여부."""
    import os
    from urllib.parse import parse_qs, urlparse
    try:
        from src.order_webhook import app
        r = app.test_client().get("/auth/apple/start", follow_redirects=False)
        loc = str(r.headers.get("Location") or "")
        u = urlparse(loc)
        q = parse_qs(u.query)
        cid = str(os.getenv("APPLE_CLIENT_ID", "") or "").strip()
        out = {"status": r.status_code, "to": f"{u.netloc}{u.path}" if u.netloc else (u.path or "(없음)"),
               "client_id_same": bool(cid) and (q.get("client_id") or [""])[0] == cid,
               "redirect_uri": (q.get("redirect_uri") or [""])[0], "response_mode": (q.get("response_mode") or [""])[0]}
        out["pass"] = (out["status"] in (301, 302, 303) and u.netloc == "appleid.apple.com" and out["client_id_same"]
                       and out["redirect_uri"].endswith("/auth/apple/callback"))
        if not out["pass"]:
            out["why"] = ("키가 없어 로그인 화면으로 되돌아감" if u.netloc != "appleid.apple.com" and "/auth/login" in loc
                          else "client_id가 env와 다름" if u.netloc == "appleid.apple.com" and not out["client_id_same"]
                          else "돌아올 주소가 콜백이 아님" if u.netloc == "appleid.apple.com" else f"넘어가지 않음({out['to'][:60]})")
        return out
    except Exception as exc:                                       # noqa: BLE001
        return {"pass": False, "why": f"{type(exc).__name__}: {str(exc)[:160]}"}


def _envready(arg: str) -> Dict:
    """오너 12-03 오후 감독 1·7 — 이름만(값 0): 운영 env에 키 칸이 있는가 · 쿠팡 두 계정이 앱이 읽는 키로 지금 답하는가(조회 1번 · 쓰기 0) ·
    애플 로그인·푸시·패스키 칸 · AASA 응답. 키 값·끝자리는 싣지 않는다(액세스 키 앞 8자리 = 윙 화면에 보이는 값만)."""
    import os
    names = ("COUPANG_ACCESS_KEY", "COUPANG_SECRET_KEY", "COUPANG_VENDOR_ID", "COUPANG_GOGANE_ACCESS_KEY", "COUPANG_GOGANE_SECRET_KEY",
             "COUPANG_WOOJOO_ACCESS_KEY", "COUPANG_WOOJOO_SECRET_KEY", "APPLE_CLIENT_ID", "APPLE_TEAM_ID", "APPLE_KEY_ID", "APPLE_PRIVATE_KEY",
             "APPLE_CLIENT_SECRET", "APNS_KEY_ID", "APNS_KEY_P8", "APNS_TEAM_ID", "APNS_TOPIC", "IOS_APP_ID", "WEBAUTHN_RP_ID", "WEBAUTHN_ORIGIN",
             # 오너 브리프 12-16 21:14 · 1: 모델·번역 키 칸이 있는가(이름만 · 값 0)
             "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "DEEPL_API_KEY", "NCP_PAPAGO_CLIENT_ID", "NCP_PAPAGO_CLIENT_SECRET",
             "AZURE_TRANSLATOR_KEY", "TENCENT_SECRET_ID", "TENCENT_SECRET_KEY", "CLOUDINARY_API_KEY", "FREE_LLM_API_KEY",
             "FREE_LLM_BASE_URL", "FREE_LLM_MODEL", "AI_MONTHLY_BUDGET_USD", "TRANSLATE_CHAIN_ORDER", "REJECT_AUTOFIX_MODEL",
             "CRON_SECRET", "SECRET_KEY", "MARKET_CRED_ENC_KEY")
    out: Dict[str, Any] = {"env": {n: bool(str(os.getenv(n, "") or "").strip()) for n in names}, "coupang": {}}
    try:
        from src.pipeline.coupang_replicate import _cred_detail
        from src.uploaders.coupang_uploader import CoupangUploader
        for acc in ("gogane", "woojoo"):
            d = _cred_detail(acc)
            row = {"access_env": d.get("access_env"), "secret_env": d.get("secret_env"), "vendor_env": d.get("vendor_env"),
                   "access8": str(d.get("access") or "")[:8], "problems": d.get("problems") or []}
            if d.get("access") and d.get("secret") and not d.get("problems"):
                up = CoupangUploader(access_key=d["access"], secret_key=d["secret"], vendor_id=d["vendor"], account=acc)
                res = up._api_request("GET", f"/v2/providers/seller_api/apis/api/v1/marketplace/seller-products?vendorId={d['vendor']}&maxPerPage=1")
                row["probe"] = "ok" if isinstance(res, dict) and "error" not in res else str((res or {}).get("error") if isinstance(res, dict) else res)[:160]
            else:
                row["probe"] = "키 없음 또는 문제 — 조회 안 함"
            out["coupang"][acc] = row
    except Exception as exc:                                       # noqa: BLE001
        out["coupang_error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
    out["apple_start"] = apple_start_check()
    try:
        from src.order_webhook import app
        r = app.test_client().get("/.well-known/apple-app-site-association")
        j = r.get_json(silent=True) or {}
        out["aasa"] = {"status": r.status_code, "webcredentials": (j.get("webcredentials") or {}).get("apps"),
                       "applinks": bool((j.get("applinks") or {}).get("details"))}
    except Exception as exc:                                       # noqa: BLE001
        out["aasa"] = {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}
    return out


#: 화면 이름 → 주소(GET만 · 읽기 화면만). 진단 인자에는 주소를 못 싣는다(글자 제한) — 이름으로 고른다.
_PAGES = {"dash": "/seller/dashboard", "m": "/seller/m", "m-more": "/seller/m?tab=more", "m-orders": "/seller/m?tab=orders",
          "history": "/seller/collect/history", "orders": "/seller/orders", "login": "/auth/login", "collect": "/seller/collect",
          "relist-chezgoga": "/seller/admin/smartstore-relist?store=chezgoga", "relist-gocosmos": "/seller/admin/smartstore-relist?store=gocosmos",
          "cards": "/seller/admin/today-cards.json", "health": "/health"}


@contextlib.contextmanager
def _query_callers(log):
    """이 스레드가 DB에 갈 때마다 **부른 자리**(파일:함수 넷)를 적는다 — 조회 글자·값은 적지 않는다. `log`가 None이면 아무것도 안 한다."""
    if log is None:
        yield
        return
    import threading
    import traceback
    from src.db import pg as _pg
    me, orig = threading.get_ident(), _pg._perf_mark

    def _mark(kind, new_conn=True):
        if threading.get_ident() == me:
            st = [f for f in traceback.extract_stack()[:-1] if "/src/" in f.filename and not f.filename.endswith("db/pg.py")]
            log.append(" < ".join(f"{os.path.basename(f.filename)[:-3]}:{f.name}" for f in st[-4:][::-1])[:200])
        return orig(kind, new_conn)
    #   바깥 호출(HTTP)도 같은 식으로 — **어느 호스트로, 어디서 불렀나**(주소·쿼리·본문은 적지 않는다).
    #   12-09: 관리자 주문 화면에만 시트 호출 3번(1.1초)이 남았는데 로컬에선 재현되지 않아 부른 자리를 운영에서 읽어야 했다.
    from src.utils import perf as _perf
    orig_ext = _perf.perf_note_external

    def _ext(host, ms):
        if threading.get_ident() == me:
            st = [f for f in traceback.extract_stack()[:-1] if "/src/" in f.filename and not f.filename.endswith("utils/perf.py")]
            log.append(("HTTP " + str(host)[:50] + " ← " + " < ".join(f"{os.path.basename(f.filename)[:-3]}:{f.name}" for f in st[-4:][::-1]))[:240])
        return orig_ext(host, ms)
    _pg._perf_mark = _mark
    _perf.perf_note_external = _ext
    try:
        yield
    finally:
        _pg._perf_mark = orig
        _perf.perf_note_external = orig_ext


def _tally(log) -> list:
    import collections
    return [f"{n}× {k}" for k, n in collections.Counter(log).most_common(40)]


_PROC_T0 = __import__("time").time()


def _proc_note() -> Dict:
    """이 진단이 **어느 프로세스에서** 돌았나 — pid · 이 모듈이 올라온 지 몇 초 · 스레드 수 · 화면용 기억(열쇠 → 묵은 초) · 기억 통계.
    12-09: 10분마다 잴 때마다 첫 화면이 식어 있었다 — 재시작 기록은 배포 3번뿐이라, 기억이 실제로 이어지는지 숫자로 봐야 했다."""
    import threading
    import time as _tm
    out: Dict[str, Any] = {"pid": os.getpid(), "ppid": os.getppid(), "module_age_sec": int(_tm.time() - _PROC_T0),
                           "threads": threading.active_count(), "thread": threading.current_thread().name[:40]}
    try:
        from src.utils import swr as _swr
        out["swr_ages"] = _swr.ages()
        out["swr_stats"] = dict(_swr.STATS)
        out["swr_errors"] = _swr.errors()                          # 열쇠 → 마지막 읽기 실패(종류: 글) — 왜 기억되지 않는지
    except Exception as exc:                                       # noqa: BLE001
        out["swr_error"] = type(exc).__name__
    try:
        out["instance"] = str(os.getenv("RENDER_INSTANCE_ID") or "")[-8:]
        out["service"] = str(os.getenv("RENDER_SERVICE_NAME") or "")[:40]
    except Exception:                                              # noqa: BLE001
        pass
    return out


def _pagetime(arg: str) -> Dict:
    """감독 12-09 아침 1~3 — 화면을 **서버 안에서** 열어 걸린 시간과 구간(Server-Timing)을 잰다(GET만 · 읽기 화면만).
    `누구|화면,화면…[|반복[|q 또는 c]]` (`q` = DB를 부른 자리 · `c` = 끝에 같은 화면들을 **동시에** 한 번 더) — 누구 = `admin`(관리자) · `u-<계정 앞 6자>`(그 계정 · 관리자 아님) · `anon`(로그인 없음).
    로그인하지 않는다 — 세션 값만 넣어 화면을 그린다(계정의 마지막 로그인 시각 등 아무것도 바뀌지 않는다).
    `fn-today-<스토어>`는 화면이 아니라 `owner_today.screen_data` 한 번의 시간(대시보드가 예전에 요청 안에서 부르던 것).
    결과: 화면마다 `[{ms, status, bytes, server_timing}]` — 계정 식별자·화면 내용은 싣지 않는다."""
    import time as _t
    parts = [x.strip() for x in str(arg or "").split("|")]
    who = parts[0] or "admin"
    names = [n for n in (parts[1] if len(parts) > 1 else "dash,m").split(",") if n]
    reps = max(1, min(5, int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 2))
    trace = len(parts) > 3 and parts[3] == "q"                      # `…|q` = DB 조회를 **부른 자리**(파일:함수)까지 — 조회 글자·값은 싣지 않는다
    out: Dict[str, Any] = {"who": who if who in ("admin", "anon") else "user", "reps": reps, "pages": {}}
    out["proc"] = _proc_note()                                     # 재기 **전** 프로세스 상태(어느 프로세스 · 뜬 지 몇 초 · 화면용 기억이 얼마나 묵었나)
    sess: Dict[str, str] = {}
    if who == "admin":
        from src.auth.admin_resolver import admin_user_ids
        ids = sorted(admin_user_ids())
        if not ids:
            return {**out, "error": "관리자 계정을 못 찾음"}
        sess = {"user_id": ids[0], "user_role": "admin"}
    elif who.startswith("u-"):
        from src.db import pg
        uid = ""
        if pg.pg_enabled():
            with pg.query() as cur:
                cur.execute("SELECT user_id FROM password_accounts WHERE left(user_id, 6) = %s AND deleted_at IS NULL LIMIT 1", (who[2:8],))
                r = cur.fetchone()
                uid = str(r[0]) if r else ""
                if not uid:
                    cur.execute("SELECT user_id FROM collect_history WHERE left(user_id, 6) = %s LIMIT 1", (who[2:8],))
                    r = cur.fetchone()
                    uid = str(r[0]) if r else ""
        if not uid:
            return {**out, "error": "그 계정을 못 찾음"}
        sess = {"user_id": uid, "user_role": "seller"}
    if sess.get("user_id"):
        try:
            from src.auth.identity import profile as _prof
            sess["user_email"] = str((_prof(sess["user_id"]) or {}).get("email") or "")
        except Exception:                                          # noqa: BLE001 — 이메일을 못 채워도 화면은 그려진다
            sess["user_email"] = ""
    from src.order_webhook import app
    from src.services import perf_log as _PLh
    out["order"] = names[:8]                                       # 잰 순서(읽는 쪽에서 사전 순서가 바뀌어 보여 첫 화면을 잘못 짚었다)
    for name in names[:8]:
        if name.startswith(("fn-today-", "fn-todayold-")):
            # `fn-todayold-` = 읽기 묶음 없이(12-09 전 방식 — 칸마다 따로 읽기) · `fn-today-` = 지금 방식(한 번에 읽기). 같은 배포에서 전후를 잰다.
            from src.services import owner_today as OT
            old = name.startswith("fn-todayold-")
            fn, store_ = (OT._screen_data, name[12:]) if old else (OT.screen_data, name[9:])
            runs = []
            for _ in range(reps):
                t0 = _t.perf_counter()
                try:
                    d = fn(store_)
                    runs.append({"ms": round((_t.perf_counter() - t0) * 1000, 1), "todo_n": (d.get("today") or {}).get("todo_n")})
                except Exception as exc:                           # noqa: BLE001
                    runs.append({"ms": round((_t.perf_counter() - t0) * 1000, 1), "error": f"{type(exc).__name__}: {str(exc)[:120]}"})
            out["pages"][name] = runs
            continue
        path = _PAGES.get(name)
        if not path:
            out["pages"][name] = [{"error": "모르는 화면 이름"}]
            continue
        runs = []
        for _ in range(reps):
            qlog: list = []
            c = app.test_client()
            if sess:
                with c.session_transaction() as s:
                    s.update(sess)
            t0 = _t.perf_counter()
            try:
                with _query_callers(qlog if trace else None):
                    r = c.get(path, headers={"Accept": "text/html", "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) kgp-pagetime"})
                runs.append({"ms": round((_t.perf_counter() - t0) * 1000, 1), "status": r.status_code, "bytes": len(r.get_data() or b""),
                             "server_timing": str(r.headers.get("Server-Timing") or "")[:600],
                             **({"hosts": _PLh.last_hosts(path.split("?")[0])} if _PLh.last_hosts(path.split("?")[0]) else {}),
                             **({"queries": _tally(qlog)} if trace else {}),
                             **({"to": str(r.headers.get("Location") or "").split("?")[0][:80]} if r.status_code in (301, 302, 303) else {})})
            except Exception as exc:                               # noqa: BLE001
                runs.append({"ms": round((_t.perf_counter() - t0) * 1000, 1), "error": f"{type(exc).__name__}: {str(exc)[:160]}"})
        out["pages"][name] = runs
    if len(parts) > 3 and parts[3] == "c":
        # 감독 12-09 아침 3 — 일꾼 1개에서 **같은 순간** 여러 화면을 열면 얼마나 밀리나. 위에서 하나씩 잰 값과 나란히 본다.
        import threading
        paths = [(n, _PAGES[n]) for n in names[:8] if n in _PAGES]
        res: Dict[str, Any] = {}
        gate = threading.Event()

        def _one(n, path):
            c = app.test_client()
            if sess:
                with c.session_transaction() as s_:
                    s_.update(sess)
            gate.wait(5)
            t0 = _t.perf_counter()
            try:
                r = c.get(path, headers={"Accept": "text/html", "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) kgp-pagetime"})
                res[n] = {"ms": round((_t.perf_counter() - t0) * 1000, 1), "status": r.status_code,
                          "server_timing": str(r.headers.get("Server-Timing") or "")[:300]}
            except Exception as exc:                               # noqa: BLE001
                res[n] = {"ms": round((_t.perf_counter() - t0) * 1000, 1), "error": f"{type(exc).__name__}: {str(exc)[:120]}"}
        ths = [threading.Thread(target=_one, args=p, daemon=True) for p in paths]
        for th in ths:
            th.start()
        t_all = _t.perf_counter()
        gate.set()
        for th in ths:
            th.join(60)
        out["together"] = {"n": len(paths), "wall_ms": round((_t.perf_counter() - t_all) * 1000, 1), "pages": res}
    if len(parts) > 3 and parts[3] == "b":
        out["during_bg"] = _during_bg(app, sess, [n for n in names[:4] if n in _PAGES])
    out["proc_after"] = {k: v for k, v in _proc_note().items() if k in ("swr_ages", "swr_stats", "swr_errors")}
    return out


#: 「뒤에서 담기」 흉내에 쓰는 공개 상품 주소(읽기만 · 저장 0 · 번역 0). 진단 인자에는 주소를 못 실어 여기 둔다.
_BG_URLS = ("https://www.amazon.com/dp/B08N5WRWNW", "https://www.amazon.co.jp/dp/B08N5WRWNW",
            "https://www.allbirds.com/products/mens-tree-runners", "https://books.toscrape.com/catalogue/a-light-in-the-attic_1000/index.html")


def _during_bg(app, sess: Dict, names: list) -> Dict:
    """감독 12-09 밤 4 — 일꾼 1개에서 **뒤에서 담기가 도는 동안** 다른 화면이 얼마나 밀리나.

    실제 담기(`share_inbox.process`)는 줄을 저장하고 푸시를 보내므로 여기서 돌리지 않는다. 대신 담기가 쓰는 **읽기·해석 코어**
    (`_collect_real_draft` · 번역 끔 · 저장 없음)를 같은 프로세스의 뒤 스레드에서 공개 상품 주소 넷에 차례로 돌리고,
    그동안 화면을 이어서 연다. 먼저 뒤 작업 없이 3번 연 값(`baseline`)을 재 둔다."""
    import threading
    import time as _t
    from urllib.parse import urlparse

    def _open(path: str) -> float:
        c = app.test_client()
        if sess:
            with c.session_transaction() as s_:
                s_.update(sess)
        t0 = _t.perf_counter()
        c.get(path, headers={"Accept": "text/html", "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) kgp-pagetime"})
        return round((_t.perf_counter() - t0) * 1000, 1)

    names = names or ["m"]
    res: Dict[str, Any] = {"baseline": {n: [_open(_PAGES[n]) for _ in range(3)] for n in names}, "during": {n: [] for n in names}}
    steps: list = []

    def _bg() -> None:
        from src.seller_console.views import _collect_real_draft
        for u in _BG_URLS:
            t0 = _t.perf_counter()
            try:
                d = _collect_real_draft(u, translate=False)
                steps.append({"host": urlparse(u).netloc, "ms": round((_t.perf_counter() - t0) * 1000, 1), "read": bool(d),
                              "images": len((d or {}).get("images") or [])})
            except Exception as exc:                               # noqa: BLE001
                steps.append({"host": urlparse(u).netloc, "ms": round((_t.perf_counter() - t0) * 1000, 1), "error": type(exc).__name__})

    th = threading.Thread(target=_bg, name="diag-bg-collect", daemon=True)
    t_all = _t.perf_counter()
    th.start()
    n_open = 0
    while th.is_alive() and n_open < 60 and _t.perf_counter() - t_all < 45:
        for n in names:
            res["during"][n].append(_open(_PAGES[n]))
            n_open += 1
        _t.sleep(0.15)
    th.join(50)
    res["bg"] = {"total_ms": round((_t.perf_counter() - t_all) * 1000, 1), "steps": steps, "still_running": th.is_alive()}

    def _summ(v: list) -> Dict:
        return {"n": len(v), "min": min(v), "median": sorted(v)[len(v) // 2], "max": max(v)} if v else {"n": 0}
    res["summary"] = {n: {"baseline": _summ(res["baseline"][n]), "during": _summ(res["during"][n])} for n in names}
    return res


def _perflog(arg: str) -> Dict:
    """감독 12-09 아침 1~3 — 느린 요청·지켜보는 화면 기록(`perf:log`)의 요약과 마지막 줄들(계정 식별자 없음).
    인자 = 경로 앞부분 이름(`dash`·`m`·…) 또는 빈 값(전부)."""
    from src.services import perf_log as PL
    rows = PL.rows()
    want = _PAGES.get(str(arg or "").strip(), "").split("?")[0]
    if want:
        rows = [r for r in rows if str(r.get("path") or "").startswith(want)]
    by: Dict[str, Dict] = {}
    for r in rows:
        k = f"{r.get('m')} {r.get('path')} · {r.get('who')}"
        b = by.setdefault(k, {"n": 0, "ms": []})
        b["n"] += 1
        b["ms"].append(float(r.get("ms") or 0))
    summ = {k: {"n": v["n"], "min": min(v["ms"]), "median": sorted(v["ms"])[len(v["ms"]) // 2], "max": max(v["ms"])} for k, v in by.items()}
    busy = [r for r in rows if int(r.get("inflight") or 0) > 0]
    return {"n": len(rows), "inflight_now": PL.inflight(), "by_path": summ,
            "with_others_inflight": {"n": len(busy), "median_ms": (sorted(float(r.get("ms") or 0) for r in busy)[len(busy) // 2] if busy else None)},
            "last": rows[-60:]}


_FLIP_RUNS = ("ss_sale_fix:run:{}", "ss_price_relist:run:{}", "smartstore_relist:run:{}", "ss_ship_switch:run:{}", "ss_cat_fix:run:{}",
              "ss_rep:run:{}", "ss_rereg:run:{}", "owner_today:chain:{}", "ss_sale_margin:auto:{}")


def _flip_records(store: str) -> List[Dict]:
    """우리 앱 실행 기록(작업마다 지난 실행 · 도는 실행 · 지켜보기)을 한 번씩 읽어 둔다 — 줄 대조용."""
    from src.db import image_translate_queue_pg as st
    from src.services import ss_sale_margin as SM
    keys = [SM.LAST_KEY.format(store, m) for m in SM.MODES] + [k.format(store) for k in _FLIP_RUNS] + ["ss_relist_watch:rows"]
    out = []
    for k in keys:
        try:
            v = st.state_get(k) or {}
        except Exception:                                          # noqa: BLE001
            v = {}
        if v:
            out.append({"key": k, "v": v})
    return out


def _flip_ours(recs: List[Dict], channel_no: str, origin_no: str = "") -> List[Dict]:
    """그 줄이 우리 실행 기록에 있나 — `[{key, list, ok, skipped, revert, started_at, finished_at, raw}]`(없으면 빈 목록)."""
    hits = []
    for rec in recs:
        v = rec["v"]
        for name in ("done", "rows", "targets", "log"):
            for d in v.get(name) or [] if isinstance(v.get(name), list) else []:
                if not isinstance(d, dict):
                    continue
                if str(d.get("channel_no") or "") == channel_no or (origin_no and str(d.get("origin_no") or "") == origin_no):
                    hits.append({"key": rec["key"], "list": name, "ok": d.get("ok"), "skipped": d.get("skipped"), "mode": d.get("mode") or v.get("mode"),
                                 "revert": v.get("revert"), "started_at": v.get("started_at") or v.get("at"),
                                 "finished_at": v.get("finished_at") or v.get("done_at"), "row_at": d.get("at") or d.get("on_at"),
                                 "raw": str(d.get("raw") or "")[:80]})
    return hits


def _ssflip(arg: str) -> Dict:
    """감독 12-10 밤 1·3 (읽기만 — 네이버 목록 조회 · 저장된 기록) — 인자 `스토어|채널번호,채널번호|probe`.

    ① 지금 판매중 목록을 다시 읽어 「판정 때 판매중 목록 − 자리 비우기 성공 + 값 올려 켜기 성공」과 견준다 → 그 뒤 판매중이 된 줄·빠진 줄.
       줄마다 네이버 수정 시각(`modifiedDate`)과 우리 실행 기록에 있는지. ② 채널 번호를 주면 그 줄도 같은 표로.
    ③ `probe`: GitHub 「KOHGANE Naver Sync」가 보내는 조회 조건과 조건 최소를 한 쪽씩 보내 상태·건수만 본다(왜 0건인지)."""
    from src.seller_console import smartstore_routing as R
    from src.services import ss_address_audit as A, ss_sale_margin as SM, ss_price_relist as PR, smartstore_relist as SR
    from src.db import image_translate_queue_pg as st
    parts = [x.strip() for x in str(arg or "").split("|")]
    store = parts[0] or "chezgoga"
    if store not in R.STORES:
        return {"error": f"그런 스토어가 없어요: {store[:20]}"}
    extra = [c for c in (parts[1].split(",") if len(parts) > 1 else []) if c.strip().isdigit()]
    up = A._up(store)
    out: Dict[str, Any] = {"store": store, "read_at": _now()}
    if len(parts) > 2 and parts[2] == "probe":
        pr = {}
        for label, body in (("naver_sync", {"searchKeywordType": "CHANNEL_PRODUCT_NO", "productStatusTypes": ["SALE"], "page": 1, "size": 1, "orderType": "NO"}),
                            ("minimal", {"productStatusTypes": ["SALE"], "page": 1, "size": 1})):
            res = up._api_request("POST", "/v1/products/search", data=body)
            if isinstance(res, dict) and "error" not in res:
                cs = res.get("contents") or []
                pr[label] = {"http": 200, "totalElements": res.get("totalElements"), "contents": len(cs), "keys": sorted(res.keys()),
                             "row_keys": sorted(cs[0].keys()) if cs else [],
                             "channel_keys": sorted(((cs[0].get("channelProducts") or [{}])[0]).keys()) if cs else []}
            else:
                pr[label] = {"http": (res or {}).get("http_status") if isinstance(res, dict) else None,
                             "error": str((res or {}).get("error") if isinstance(res, dict) else res)[:200],
                             "body": str((res or {}).get("body") or "")[:300] if isinstance(res, dict) else ""}
        out["probe"] = pr
    plan = st.state_get(SM.PLAN_KEY.format(store)) or {}
    was = {str(r.get("channel_no")): r for r in plan.get("rows") or [] if isinstance(r, dict)}
    free = st.state_get(SM.LAST_KEY.format(store, "free")) or {}
    freed = {str(d.get("channel_no")) for d in free.get("done") or [] if isinstance(d, dict) and d.get("ok") and not free.get("revert")}
    pon = st.state_get(PR.RUN_KEY.format(store)) or {}
    turned = {str(d.get("channel_no")) for d in pon.get("done") or [] if isinstance(d, dict) and d.get("ok") and not pon.get("revert")}
    now = SM.fetch_sale(up)
    rows = {str(r.get("channel_no")): r for r in now.get("rows") or []}
    expect = (set(was) - freed) | turned
    recs = _flip_records(store)
    counts = st.state_get(SR.COUNTS_KEY.format(store)) or {}
    out.update(plan_at=plan.get("at"), plan_sale=len(was), freed=len(freed), free_finished_at=free.get("finished_at"),
               price_on=len(turned), price_on_finished_at=pon.get("finished_at"), expect=len(expect), now_sale=len(rows),
               now_total=now.get("total"), fetch_error=now.get("error") or "", counts=counts,
               records_read=[{"key": r["key"], "state": r["v"].get("state"), "mode": r["v"].get("mode"), "revert": r["v"].get("revert"),
                              "started_at": r["v"].get("started_at") or r["v"].get("at"), "finished_at": r["v"].get("finished_at") or r["v"].get("done_at"),
                              "tally": r["v"].get("tally"), "by_set": bool(r["v"].get("by") or r["v"].get("by_uid")),
                              "n": len(r["v"].get("done") or r["v"].get("rows") or [])} for r in recs])

    def line(c: str, r: Dict) -> Dict:
        prev = "자리 비우기로 판매중지(우리 앱)" if c in freed else ("판정 때 판매중 목록에 없음" if c not in was else "판매중")
        return {"channel_no": c, "origin_no": r.get("origin_no"), "name": str(r.get("name") or "")[:50], "prev": prev,
                "list_price": r.get("list_price"), "buyer_price": r.get("sale_price"), "modified": r.get("modified"), "reg": r.get("reg"),
                "ours": _flip_ours(recs, c, str(r.get("origin_no") or ""))}
    out["on"] = [line(c, rows[c]) for c in sorted(set(rows) - expect)]
    out["off"] = [{"channel_no": c, "name": str((was.get(c) or {}).get("name") or "")[:50],
                   "ours": _flip_ours(recs, c, str((was.get(c) or {}).get("origin_no") or ""))} for c in sorted(expect - set(rows))][:40]
    ex = []
    for c in extra[:10]:
        r = rows.get(c)
        if r is None:                                              # 판매중이 아니면 그 번호만 따로 읽는다
            res = up._api_request("POST", "/v1/products/search", data={"searchKeywordType": "CHANNEL_PRODUCT_NO", "channelProductNos": [int(c)],
                                                                         "page": 1, "size": 5})
            for x in (res.get("contents") or []) if isinstance(res, dict) else []:
                for ch in (x or {}).get("channelProducts") or []:
                    if str(ch.get("channelProductNo")) == c:
                        r = {"origin_no": str(x.get("originProductNo") or ""), "name": ch.get("name"), "list_price": ch.get("salePrice"),
                             "sale_price": ch.get("discountedPrice") or ch.get("salePrice"), "modified": str(ch.get("modifiedDate") or ""),
                             "reg": str(ch.get("regDate") or ""), "status": ch.get("statusType")}
        if r is None:
            ex.append({"channel_no": c, "error": "못 읽음"})
            continue
        w = was.get(c) or {}
        ex.append({**line(c, r), "status": r.get("status") or "SALE", "plan_list_price": w.get("list_price"), "plan_buyer_price": w.get("sale_price"),
                   "plan_fit_price": w.get("fit_price"), "plan_send_price": w.get("send_price")})
    out["extra"] = ex
    return out


def _body_line(res: Dict) -> Dict:
    """원상품 몸통에서 「다시 등록」이 걸리는 칸만 — 한글 칸 이름(개인정보 가림이 `customs`·`address` 가 든 칸 이름을 지운다). 값은 코드·숫자뿐."""
    op = (res or {}).get("originProduct") or {}
    ch = (res or {}).get("smartstoreChannelProduct") or {}
    da = op.get("detailAttribute") or {}
    di = op.get("deliveryInfo") or {}
    si = da.get("naverShoppingSearchInfo") or {}
    certs = [c for c in da.get("productCertificationInfos") or [] if isinstance(c, dict)]
    return {"status": op.get("statusType"), "전시": ch.get("channelProductDisplayStatusType"), "leaf": str(op.get("leafCategoryId") or ""),
            "name": str(op.get("name") or "")[:50], "판매가": op.get("salePrice"),
            "출고지": (di.get("claimDeliveryInfo") or {}).get("shippingAddressId"), "배송방법": di.get("deliveryType"),
            "관부가세칸": da.get("customsTaxType") if "customsTaxType" in da else "(칸 없음)",
            "KC특례칸": da.get("certificationTargetExcludeContent") if "certificationTargetExcludeContent" in da else "(칸 없음)",
            "인증정보": [{"id": c.get("certificationInfoId"), "종류": c.get("certificationKindType")} for c in certs][:4],
            "모델명": str(si.get("modelName") or "")[:40] or "(없음)", "브랜드": str(si.get("brandName") or "")[:30] or "(없음)",
            # 감독 12-15 14:25 편지 6(라이터 3줄): 스스 성인 인증 표시 = 「미성년자 구매 가능」 칸(false 면 성인 인증 상품). 칸이 없으면 없다고 적는다(지어내지 않음)
            "미성년자구매": da.get("minorPurchasable") if "minorPurchasable" in da else "(칸 없음)",
            # 같은 상품이 두 줄로 올라가 있는지 가리는 값(우리가 등록 때 넣는 관리 코드 — 손님 정보 아님)
            "관리코드": str(((da.get("sellerCodeInfo") or {}).get("sellerManagementCode")) or "")[:40] or "(없음)",
            "등록일": str(ch.get("regDate") or op.get("regDate") or "")[:10], "수정": str(ch.get("modifiedDate") or op.get("modifiedDate") or "")[:19]}


def _ssbody(arg: str) -> Dict:
    """감독 12-10 밤 ② 1·2 (읽기만 — 네이버 GET) — 인자 `스토어|채널번호,채널번호…(최대 40)|리프번호,리프번호…(최대 6)`.

    ① 채널 번호마다 지금 상태와 「다시 등록」이 걸리는 칸(출고지 · 관부가세 칸 · KC 특례 칸 · 인증 정보 종류 · 모델명).
    ② 리프마다 네이버 카테고리 조회의 특례 표시(`exceptionalCategories`)와, 그 리프에 **이미 판매중인 우리 상품**(전수 집계에서 찾음 · 최대 3건)이
       어떤 값으로 올라가 있는지 — 새 등록 몸통에 실을 값을 지어내지 않고 대조하려고."""
    from src.seller_console import smartstore_routing as R
    from src.services import ss_address_audit as A
    from src.uploaders import naver_categories as NC, naver_kc as KC
    parts = [x.strip() for x in str(arg or "").split("|")]
    store = parts[0] or "gocosmos"
    if store not in R.STORES:
        return {"error": f"그런 스토어가 없어요: {store[:20]}"}
    chans = [c for c in (parts[1].split(",") if len(parts) > 1 else []) if c.strip().isdigit()][:40]
    leaves = [c for c in (parts[2].split(",") if len(parts) > 2 else []) if c.strip().isdigit()][:6]
    up = A._up(store)
    out: Dict[str, Any] = {"store": store, "read_at": _now(), "rows": [], "leaves": []}

    def read(no: str) -> Dict:
        res = up._api_request("GET", f"/v2/products/channel-products/{no}")
        err = A._err(res)
        return {"channel_no": no, "error": err[:160]} if err else {"channel_no": no, **_body_line(res)}
    out["rows"] = [read(c) for c in chans]
    cr = A.census_rows(store) if leaves else {}
    for lid in leaves:
        d = KC.detail(lid, up)
        path = NC.name_of(lid) or ""
        ours = [t for t in cr.get("rows") or [] if path and str(t.get("g") or "") == path and str(t.get("s")) == "SALE"]
        out["leaves"].append({"leaf": lid, "path": path, "exceptional": (d or {}).get("exceptionalCategories") if d is not None else "(조회 못 함)",
                              "인증종류": [str(c.get("name") or "")[:30] for c in (d or {}).get("certificationInfos") or []][:8],
                              "KC대상": KC.kc_required(lid, up), "우리_판매중_수": len(ours),
                              "우리_판매중": [read(str(t.get("c"))) for t in ours[:3]]})
    return out


def _ssfee(arg: str) -> Dict:
    """감독 12-15 밤 ③ (읽기만) — 스마트스토어 수수료: 앱이 쓰는 값과 출처 · 최근 주문의 실제 정산 수수료 · 다른 수수료율이면 판정이 어떻게 달라지나.

    인자 `스토어|대조할 수수료%(기본 6)|올린 날짜(기본 2026-12-10)|주문 읽을 날 수(기본 45 · 최대 120)|직접 읽을 주문번호(쉼표 · 최대 20)`. **식은 그대로**(`src/price.py` 의 같은 함수에
    수수료율만 바꿔 넣는다). 주문은 금액 칸만 읽는다(손님 칸은 읽지 않는다 — 상품주문번호도 싣지 않는다)."""
    import os
    import time as _t
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    from decimal import Decimal as _D
    from src import price as PR
    from src.seller_console import smartstore_routing as R
    from src.services import ss_orders as SO, ss_sale_margin as SM
    parts = [x.strip() for x in str(arg or "").split("|")]
    store = parts[0] or "gocosmos"
    if store not in R.STORES:
        return {"error": f"그런 스토어가 없어요: {store[:20]}"}
    try:
        alt = float(parts[1]) if len(parts) > 1 and parts[1] else 6.0
        days = max(1, min(120, int(parts[3]))) if len(parts) > 3 and parts[3] else 45
    except ValueError:
        return {"error": "수수료율·날 수를 숫자로 읽지 못했어요"}
    day = parts[2] if len(parts) > 2 and parts[2] else "2026-12-10"
    now_pct, why = PR.commission_pct("smartstore")
    env_name = "MARKET_COMMISSION_PCT_SMARTSTORE"
    out: Dict[str, Any] = {"store": store, "read_at": _now(), "대조_수수료": alt,
                           "앱이_쓰는_값": None if now_pct is None else float(now_pct),
                           "출처": (f"운영 환경변수 {env_name}" if os.getenv(env_name) not in (None, "") else
                                   "코드 실측 상수" if now_pct is not None else f"없음({why})"),
                           "목표마진_27": float(PR.loss_raise_margin_pct())}
    if now_pct is None:
        return out
    now_pct = float(now_pct)

    def landed_of(x):
        if domestic_krw(x):
            return None
        try:
            if x.get("ship_krw") is not None:
                return PR.policy_landed_cost_krw(x["cost"], x.get("currency") or "", x["ship_krw"])
            return PR.landed_cost_krw(x["cost"], x.get("currency") or "")
        except Exception:                                          # noqa: BLE001 — 통화·원가가 식에 안 맞는 줄은 세지 않는다
            return None

    def margin(price, landed, pct):
        m = PR.net_margin_pct(_D(str(price or 0)), landed, "smartstore", commission=pct)
        return None if m is None else float(round(m, 1))

    # ① 지금 판정 — 같은 줄을 두 수수료율로
    rows = [x for x in (SM.plan(store) or {}).get("rows") or [] if isinstance(x, dict) and not x.get("dup_of")]
    diff = {"판매중_판정_줄": len(rows), "원가_있는_줄": 0}
    for label, known in (("운임_잰_줄", True), ("운임_못_잰_줄(예전_식)", False)):
        g = {"줄": 0, "손해_지금": 0, "손해_대조": 0, "지금만_손해": 0, "27값_합_지금": 0, "27값_합_대조": 0, "올릴_금액_합_지금": 0, "올릴_금액_합_대조": 0}
        flips: List[Dict] = []
        for x in rows:
            if x.get("cost") in (None, "") or (x.get("ship_krw") is not None) != known or not x.get("sale_price"):
                continue
            ld = landed_of(x)
            if ld is None:
                continue
            ma, mb = margin(x["sale_price"], ld, now_pct), margin(x["sale_price"], ld, alt)
            if ma is None or mb is None:
                continue
            g["줄"] += 1
            diff["원가_있는_줄"] += 1
            for tag, m, pct in (("지금", ma, now_pct), ("대조", mb, alt)):
                if m < 0:
                    g["손해_" + tag] += 1
                    try:
                        p27 = int(PR.policy_sell_price(ld, "smartstore", PR.loss_raise_margin_pct(), commission=pct))
                    except Exception:                              # noqa: BLE001
                        continue
                    g["27값_합_" + tag] += p27
                    g["올릴_금액_합_" + tag] += max(0, p27 - int(float(x["sale_price"])))
            if ma < 0 <= mb:
                g["지금만_손해"] += 1
                if len(flips) < 12:
                    flips.append({"channel_no": x.get("channel_no"), "값": x.get("sale_price"), "마진_지금": ma, "마진_대조": mb,
                                  "name": str(x.get("name") or "")[:30]})
        g["지금만_손해_예"] = flips
        diff[label] = g
    out["판정_차이"] = diff

    # ② 그날 「판매중 값 맞추기」로 올린 줄 — 올리기 전 값이 대조 수수료율로는 어땠나(그때 식 = 기본 운임 식)
    done = [d for d in SM.done_rows(store) if str(d.get("at") or "")[:10] == day and str(d.get("mode") or "").startswith("price")
            and not d.get("reverted")]
    rz = {"날짜": day, "올린_줄": len(done), "원가_없어_못_센_줄": 0, "셈한_줄": 0, "그때_손해(지금_수수료)": 0, "대조로도_손해": 0,
          "대조로는_손해_아님": 0, "대조로_마진_25_이상": 0}
    for d in done:
        if domestic_krw(d):
            rz["원화_원가_보류"] = rz.get("원화_원가_보류", 0) + 1
            continue
        try:
            ld = PR.landed_cost_krw(d["cost"], d.get("currency") or "") if d.get("cost") not in (None, "") else None
        except Exception:                                          # noqa: BLE001
            ld = None
        p0 = d.get("before_price") or d.get("sale_price")
        if ld is None or not p0:
            rz["원가_없어_못_센_줄"] += 1
            continue
        ma, mb = margin(p0, ld, now_pct), margin(p0, ld, alt)
        if ma is None or mb is None:
            rz["원가_없어_못_센_줄"] += 1
            continue
        rz["셈한_줄"] += 1
        rz["그때_손해(지금_수수료)"] += 1 if ma < 0 else 0
        rz["대조로도_손해"] += 1 if mb < 0 else 0
        rz["대조로는_손해_아님"] += 1 if mb >= 0 else 0
        rz["대조로_마진_25_이상"] += 1 if mb >= 25 else 0
    out["그날_올린_줄"] = rz

    # ③ 실제 정산 수수료 — 주문의 금액 칸만(네이버 상품주문 조회)
    #   감독 12-16 낮 3: 12-15 판은 「결제완료로 바뀐 주문」(lastChangedType=PAYED)만 물어 45일 0건이 나왔다. 네이버 문서의 그 칸은 **최종** 변경 구분이라,
    #   결제 뒤 발송·구매확정으로 넘어간 주문은 PAYED 로는 안 잡힌다(12-09 주문이 있었는데도 0건). 여기서는 구분 없이 변경 내역을 읽고(구분별로 센다),
    #   주문번호를 직접 주면(다섯째 인자) 그 주문도 읽는다. 손님 칸·주문번호는 싣지 않는다.
    from collections import Counter as _C
    from urllib.parse import urlencode as _ue
    from src.order_alerts import naver_order_poller as NP
    st = {"읽은_날": days, "변경_내역": 0, "최종_변경_구분": {}, "주문_상태": {}, "주문": 0, "수수료_칸_있는_주문": 0, "결제_합": 0, "수수료_합": 0,
          "정산예정_합": 0, "예": [], "채널별_주문": {}}
    want_ids = [x for x in (parts[4].split(",") if len(parts) > 4 else []) if x.strip().isdigit()][:20]

    def _rows(node, acc):
        if isinstance(node, dict):
            if "productOrderId" in node and ("lastChangedType" in node or "productOrderStatus" in node):
                acc.append(node)
            for v in node.values():
                _rows(v, acc)
        elif isinstance(node, list):
            for v in node:
                _rows(v, acc)
        return acc

    def _take(row):
        po = (row or {}).get("productOrder") or {}
        amt = float(po.get("totalPaymentAmount") or 0)
        fees = {k: float(po.get(k) or 0) for k in ("paymentCommission", "knowledgeShoppingSellingInterlockCommission",
                                                   "saleCommission", "channelCommission") if po.get(k) not in (None, "")}
        st["주문"] += 1
        ch = str(po.get("productId") or "")
        if ch and len(st["채널별_주문"]) < 300:
            # 어느 상품(채널 번호)에 주문이 있었나 — 되돌릴 후보의 「그 뒤 주문 유무」(감독 12-16 낮 1). 채널 번호·결제일·상태뿐(손님 칸 없음)
            c = st["채널별_주문"].setdefault(ch, {"n": 0, "결제일": [], "상태": []})
            c["n"] += 1
            c["결제일"].append(str(((row or {}).get("order") or {}).get("paymentDate") or "")[:10])
            c["상태"].append(str(po.get("productOrderStatus") or ""))
        if amt > 0 and fees:
            st["수수료_칸_있는_주문"] += 1
            st["결제_합"] += amt
            st["수수료_합"] += sum(fees.values())
            st["정산예정_합"] += float(po.get("expectedSettlementAmount") or 0)
            if len(st["예"]) < 20:
                st["예"].append({"결제": int(amt), **{k: int(v) for k, v in fees.items()}, "정산예정": po.get("expectedSettlementAmount"),
                                 "배송비": po.get("deliveryFeeAmount"), "수수료_유형": po.get("commissionRatingType"), "유입": po.get("inflowPath"),
                                 "율": round(100 * sum(fees.values()) / amt, 2), "상태": po.get("productOrderStatus"),
                                 "결제일": str(((row or {}).get("order") or {}).get("paymentDate") or "")[:10]})
    try:
        poller = SO._poller(store)
        end = _dt.now(_tz(_td(hours=9)))
        cur, deadline = end - _td(days=days), _t.time() + 60
        ids: List[str] = []
        kinds, states = _C(), _C()
        while cur < end and _t.time() < deadline:
            nxt = min(cur + _td(hours=24), end)
            more = None
            for _ in range(10):
                q = {"lastChangedFrom": NP._ts(cur), "lastChangedTo": NP._ts(nxt)}
                if more:
                    q["moreSequence"] = more
                res = poller._api("GET", f"{NP._CHANGED_PATH}?{_ue(q)}")
                for r in _rows(res, []):
                    st["변경_내역"] += 1
                    kinds[str(r.get("lastChangedType"))] += 1
                    states[str(r.get("productOrderStatus"))] += 1
                    if str(r["productOrderId"]) not in ids:
                        ids.append(str(r["productOrderId"]))
                nx = next(iter(NP._walk(res, "moreSequence")), None)
                if not nx or nx == more:
                    break
                more = nx
            cur = nxt
        st["읽은_데까지"] = cur.date().isoformat()
        st["최종_변경_구분"], st["주문_상태"] = dict(kinds), dict(states)
        st["PAYED_로만_물으면"] = kinds.get("PAYED", 0)
        for row in (poller.product_orders(ids[:300]) if ids else []):
            _take(row)
        if want_ids:
            got = poller.product_orders(want_ids)
            direct = {"물은_번호_수": len(want_ids), "상품주문번호로_읽힌_수": len(got), "주문번호로_찾은_상품주문_수": 0}
            if not got:
                for oid in want_ids:                               # 상품주문번호가 아니라 주문번호일 수 있다 — 주문의 상품주문 목록(문서: 상품 주문 목록 조회)
                    r2 = poller._api("GET", f"/v1/pay-order/seller/orders/{oid}/product-order-ids")
                    pids = [str(x) for x in (r2.get("data") or []) if str(x).isdigit()] if isinstance(r2.get("data"), list) else []
                    direct["주문번호로_찾은_상품주문_수"] += len(pids)
                    got += poller.product_orders(pids) if pids else []
            for row in got:
                if str(((row or {}).get("productOrder") or {}).get("productOrderId") or "") not in ids:
                    _take(row)
            direct["읽힌_주문_상태"] = [str(((r or {}).get("productOrder") or {}).get("productOrderStatus")) for r in got][:10]
            st["직접_조회"] = direct
        st["실제_수수료율"] = round(100 * st["수수료_합"] / st["결제_합"], 2) if st["결제_합"] else None
        st["정산예정_기준_율"] = round(100 * (1 - st["정산예정_합"] / st["결제_합"]), 2) if st["결제_합"] and st["정산예정_합"] else None
    except Exception as exc:                                       # noqa: BLE001 — 조회 실패는 원문 그대로(0건으로 꾸미지 않는다)
        st["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
    out["정산"] = st
    return out


def _pt_code6(code) -> List[str]:
    """퍼센티 관리 코드(24자 16진)를 6자씩 — 개인정보 가림이 숫자 10~11자리 줄을 전화번호 꼴로 보고 지우지 않게(읽는 쪽이 이어 붙인다)."""
    c = str(code or "")
    return [c[i:i + 6] for i in range(0, len(c), 6)]


def _pt_row(r: Dict) -> Dict:
    """넘겨받기 도구의 줄을 진단 칸에 싣는 꼴로 — 값은 그대로, 칸 이름 둘만 바꾼다(읽는 쪽이 되돌린다).

    `seller_code` → `seller_code_6`(위) · `discount_hash` → `discount_hash_6` · `buyer_price` → `paid_price`(개인정보 가림이 `buyer` 가 든 칸을 이름째 지운다 — 이 칸은 손님이 내는 값이지 손님 정보가 아니다)."""
    out = {k: v for k, v in r.items() if k not in ("seller_code", "buyer_price", "discount_hash")}
    if "seller_code" in r:
        out["seller_code_6"] = _pt_code6(r.get("seller_code"))
    if "discount_hash" in r:
        out["discount_hash_6"] = _pt_code6(r.get("discount_hash"))        # 64자 16진 지문 — 같은 까닭으로 6자씩
    if "buyer_price" in r:
        out["paid_price"] = r.get("buyer_price")
    return out


def _ptinv(arg: str) -> Dict:
    """감독 12-15 편지 A1 (읽기만 — 네이버 POST search) — 퍼센티 넘겨받기 도구의 `naver-inventory` 를 운영 키·릴레이로 **그대로** 돌린다.

    `scripts/percenty_takeover.py naver-inventory` 와 같은 코드(`NaverTakeover.listings` — 판매중 전 쪽 · 총건수 대조 · 재시도 없음).
    쪽 수·건수가 안 맞거나 요청이 실패하면 도구가 내는 보류 사유를 그대로 싣는다(부분 목록을 완성본처럼 주지 않는다)."""
    from src.services import ss_address_audit as A
    from src.services.percenty_takeover import Hold
    from src.services.percenty_takeover_naver import NaverTakeover
    store = str(arg or "").strip()
    if store not in ("gocosmos", "chezgoga"):
        return {"error": f"그런 스토어가 없어요: {store[:20]}"}
    now = int(time.time())
    try:
        rows = NaverTakeover(A._up(store)).listings(now=now)
    except Hold as exc:
        return {"store": store, "ok": False, "hold": str(exc), "observed_at": now}
    return {"store": store, "ok": True, "observed_at": now, "n": len(rows), "complete": True,
            "rows": [_pt_row(r) for r in rows]}


def _ptdetail(arg: str) -> Dict:
    """감독 12-15 편지 A3 (읽기만 — 네이버 GET) — 인자 `스토어|원상품번호,…(최대 120)`. 도구의 `naver-detail` 과 같은 코드(`NaverTakeover.read`).

    줄마다 지금 판매가·손님 값·상태·관리 코드·즉시할인 지문. 옵션이 있거나 못 읽은 줄은 도구가 내는 보류 사유(`detail_hold`)."""
    from src.services import ss_address_audit as A
    from src.services.percenty_takeover import Hold
    from src.services.percenty_takeover_naver import NaverTakeover
    parts = [x.strip() for x in str(arg or "").split("|")]
    store = parts[0]
    if store not in ("gocosmos", "chezgoga"):
        return {"error": f"그런 스토어가 없어요: {store[:20]}"}
    ids = [c for c in (parts[1].split(",") if len(parts) > 1 else []) if c.strip().isdigit()][:120]
    drv, rows = NaverTakeover(A._up(store)), []
    for origin in ids:
        row = {"market": "naver", "account": store, "listing_id": origin}
        try:
            _, state = drv.read(row)
            rows.append(_pt_row({**row, **state, "observed_at": int(time.time()), "variant_coverage": "exact"}))
        except Hold as exc:
            rows.append({**row, "variant_coverage": "unverified", "detail_hold": str(exc), "observed_at": int(time.time())})
    return {"store": store, "n": len(rows), "held": sum(1 for r in rows if r.get("detail_hold")), "rows": rows}


_BUILDERS = {"ssfee": _ssfee, "ptinv": _ptinv, "ptdetail": _ptdetail, "ssbody": _ssbody, "ssflip": _ssflip, "pagetime": _pagetime, "perflog": _perflog, "restarts": _restarts, "sources": _sources, "relist": _relist, "reenrich": _reenrich, "stores": _stores,
             "item": _item, "prevalidate": _prevalidate, "jobs": _jobs, "blacklist": _blacklist_diag, "taobao": _taobao_diag,
             "ssaddr": _ssaddr, "sscat": _sscat, "ssprod": _ssprod, "ssship": _ssship, "ssshipdry": _ssshipdry, "ssfail": _ssfail, "ssmodel": _ssmodel, "sscan": _sscan, "relgap": _relgap, "sscatfix": _sscatfix, "ssrereg": _ssrereg, "ssimgs": _ssimgs, "ssopts": _ssopts,
             "sssale": _sssale, "ssrep": _ssrep, "tbsearch": _tbsearch, "sstoday": _sstoday, "envready": _envready, "ssaudit": _ssaudit}


def build(name: str, arg: str = "") -> Dict:
    if name not in NAMES:
        raise ValueError(f"모르는 진단: {name}")
    return _BUILDERS[name](str(arg or ""))


def snapshot(name: str, arg: str = "") -> Dict:
    """계산 → 개인정보 지움 → `diag:snap:<name>[:<arg>]`에만 적는다. 결과 `{ok, key, bytes}` 또는 `{ok: False, why}`."""
    if name not in NAMES:
        return {"ok": False, "why": f"모르는 진단({str(name)[:30]})"}
    rec: Dict[str, Any] = {"name": name, "arg": str(arg or "")[:80], "at": _now()}
    try:
        rec["data"] = sanitize(build(name, arg))
        rec["ok"] = True
    except Exception as exc:                                       # noqa: BLE001 — 실패도 원문째 남긴다(조용히 사라지지 않게)
        logger.warning("[운영 진단] %s 실패: %s", name, exc)
        rec.update(ok=False, error=f"{type(exc).__name__}: {str(exc)[:300]}")
    body = json.dumps(rec, ensure_ascii=False, default=str)
    if len(body.encode("utf-8")) > MAX_BYTES:
        rec = {**{k: rec[k] for k in ("name", "arg", "at")}, "ok": rec.get("ok", False), "truncated": True,
               "data_head": body[:MAX_BYTES // 2]}
        body = json.dumps(rec, ensure_ascii=False, default=str)
    from src.db import image_translate_queue_pg as st
    st.state_set(key_for(name, arg), json.loads(body))
    return {"ok": bool(rec.get("ok")), "key": key_for(name, arg), "bytes": len(body.encode("utf-8"))}


def read(name: str, arg: str = "") -> Optional[Dict]:
    from src.db import image_translate_queue_pg as st
    return st.state_get(key_for(name, arg))
