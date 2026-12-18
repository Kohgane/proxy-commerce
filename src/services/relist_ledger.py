"""오너 11-27 11:51 — 판매 재개 목록이 원가·소싱처를 **볼트 장부에서도** 찾는다(읽기 전용 참조).

1,679줄이 전부 「원본 주소 없음」이었다 — 앱의 수집 기록에는 없고, 원가·원본은 볼트 장부(소싱맵 · 가격 가드 원가표
`radar/cost_pin.json` · 등록 체인 카탈로그 · 쿠팡 미러 장부)에만 있었다. 그 장부를 상품 단위 요약으로 받아 캐시한다.

받는 길: 볼트 오라클 작업이 요약을 조각(`MAX_ROWS_PER_PART`줄)으로 나눠 `ops:oneshot:queue`에
`{op: relist_ledger_load, store, part, parts, src, rows: [...]}`를 **덧붙인다**(오너가 허용한 운영 DB 쓰기 그대로) →
10분 틱이 `load_part`로 이 캐시(`relist:ledger:<store>`)에 합친다.

한 줄에 싣는 것 = 상품번호(스스 채널 번호 또는 쿠팡 `CP-` 번호) · 원가 · 통화 · 소싱처 주소 · 갱신일 · 출처 · 볼트 사유
(판매중지 때 그 작업이 남긴 사유) · 쿠팡 판매 건수 · 소싱처 상품명(12-03 — 묶음·세트 판정). **그 밖의 칸은 버린다**(손님 정보·비밀값이 섞여 와도 저장 안 함).
오너가 화면에서 넣은 원가는 출처 「오너 입력」으로 같은 캐시에 들어가고, 장부를 다시 받아도 덮이지 않는다.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

KEY = "relist:ledger:{}"
MAX_ROWS_PER_PART = 400
OWNER_SRC = "오너 입력"
#: 출처 이름 — 볼트 장부 이름을 화면 말로(모르는 이름은 받은 그대로 40자)
SRC_KO = {"sourcing_map": "볼트 소싱맵", "sourcing_map_name": "볼트 소싱맵(이름으로 찾음)", "cost_pin": "원가표",
          "catalog": "등록 체인 카탈로그", "coupang_mirror": "쿠팡 미러 장부", "vault_log": "볼트 작업 기록", "owner": OWNER_SRC,
          "source_live": "소싱처 실측", "ship_live": "운임 실측", "name_match": "이름 일치(확인 필요)",
          # 오너 11-28 감독 3: 브랜드 공식몰에서 **품번이 정확히 하나로 맞은** 상품의 오늘 가격 — 이름 일치와 달리 그 상품이 맞다(실측과 같게 본다)
          "code_match": "품번 일치(공식몰)",
          # 오너 12-01 감독 4: 이름으로 찾은 공식몰 상품의 대표 사진이 우리 대표 사진과 지각 해시로 맞으면 — 그 상품이 맞다(원가 사용)
          "name_photo_match": "이름+사진 일치(공식몰)",
          # 오너 12-02 오후 감독 5: 관리 코드가 퍼센티 상품 id(24자리)인 줄 — 퍼센티가 적어 둔 원본 주소(가격 없음 · 원가는 실측으로)
          "percenty_src": "퍼센티 원본 주소",
          # 오너 12-02 오후 감독 5: 요시다카반 고정 정가 — 6월 멀티샵(PT Porter) 품번·엔화가(없으면 판매가 ÷ 9.5×1.10 역산) · 현재가 미확인
          "porter_june": "포터 5월 정가(멀티샵)",
          # 오너 12-04 별건(포터 원가 정정): 위 「5월 정가」는 판매가 ÷ (9.5×1.10) 역산이라 원가로 안 씀 → 요시다카반 공식몰(정규 판매) 품번 페이지의
          #   税込 정가(엔)를 품번이 정확히 맞는 줄에만 다시 채운다 — 정규 판매점 갤러리아몰 오늘 값(품번이 상품명에 든 칸 하나)이 먼저,
          #   없으면 공식몰 품번 인덱스(08-31) · 둘 다 없으면 원가 없음(역산 안 함 · 이름으로 잇지 않음)
          "porter_galleria": "포터 정가(갤러리아몰 税込)",
          "porter_official": "포터 정가(공식몰 税込)",
          # 오너 12-03 감독 1: 실측 주소의 상품명(값 맞추기 30%↑ 검증 — 묶음·세트 상품인지) · 원가 없음
          "src_title": "소싱처 상품명",
          # 오너 12-03 감독 6: 퍼센티 id가 11-23 내보내기에 없는 줄 — 같은 내보내기의 **상품명이 정규화해 같은** 줄의 원본 주소(가격 없음 · 원가는 실측으로)
          "percenty_name": "퍼센티 원본 주소(이름 일치)"}
#: 오너 11-27 15:18 0-3: 원가가 여럿이면 오너 입력 → 소싱처 실측(오늘 가격) → 그 밖 장부 순
_SRC_RANK = {OWNER_SRC: 0, "소싱처 실측": 1, "품번 일치": 2, "이름+사진 일치": 2}   # 비교는 `_base_src`(괄호 앞)로
_CUR = re.compile(r"^[A-Z]{3}$")
_NO = re.compile(r"^\d{5,15}$")
_SKU = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{1,39}$")
#: 볼트 사유 중 「다시 켜면 안 되는 것」 — 반려·소명·상표·금지로 내린 상품
_HARD_VAULT = ("반려", "소명", "상표", "금지", "지재권", "침해", "판매불가", "KC", "오매칭")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _get(store: str) -> Dict:
    from src.db import image_translate_queue_pg as st
    return dict(st.state_get(KEY.format(store)) or {})


def _update(store: str, fn) -> Dict:
    from src.db import image_translate_queue_pg as st
    upd = getattr(st, "state_update", None)
    if callable(upd):
        out = {}

        def _wrap(cur):
            new = fn(dict(cur or {}))
            out.update(new)
            return new
        upd(KEY.format(store), _wrap)
        return out
    new = fn(_get(store))
    st.state_set(KEY.format(store), new)
    return new


def norm_code(s) -> str:
    """판매자 관리 코드 정규화 — 오라클 미러는 `CP-<sid>`(nv_winners) 또는 `CP<sid>`(nv_mirror, 하이픈 없음) · 등록 체인은 품번(SKU)."""
    t = str(s or "").strip()
    m = re.match(r"^CP-?(\d{5,15})$", t, re.I)
    if m:
        return "CP-" + m.group(1)
    if re.match(r"^CP-?\d", t, re.I):                                # 미러 꼴인데 번호가 짧다 — 미러로도 품번으로도 안 친다
        return ""
    return t if _SKU.match(t) else ""


def clean_row(raw) -> Optional[Dict]:
    """받은 한 줄 → 허용 칸만. 잇는 번호(채널 번호 · 원상품 번호 · 판매자 관리 코드) 하나도 없으면 None(버림)."""
    if not isinstance(raw, dict):
        return None
    out: Dict = {}
    for k in ("channel_no", "origin_no"):
        v = str(raw.get(k) or "").strip()
        if _NO.match(v):
            out[k] = v
    code = norm_code(raw.get("code") or raw.get("cp") or raw.get("seller_code") or "")
    if not code and _NO.match(str(raw.get("sid") or "").strip()):
        code = "CP-" + str(raw.get("sid")).strip()
    if code:
        out["code"] = code
    if not any(k in out for k in ("channel_no", "origin_no", "code")):
        return None
    try:
        c = Decimal(str(raw.get("cost") if raw.get("cost") is not None else "").replace(",", "").strip())
        cur = str(raw.get("currency") or "").strip().upper()
        if c > 0 and _CUR.match(cur):
            out["cost"], out["currency"] = float(c), cur
    except (InvalidOperation, ValueError):
        pass
    url = str(raw.get("url") or raw.get("source_url") or "").strip()
    if url.startswith("http") and len(url) <= 1000 and " " not in url:
        out["url"] = url
    st = str(raw.get("src_state") or "").strip().lower()
    if st in ("ok", "soldout", "gone"):
        out["src_state"] = st
    for k, n in (("updated", 32), ("vault_reason", 80), ("vault_job", 60), ("via", 60), ("title", 160)):
        v = str(raw.get(k) or "").strip()
        if v:
            out[k] = v[:n]
    try:
        n = int(raw.get("cp_sold") or 0)
        if n > 0:
            out["cp_sold"] = min(n, 100000)
    except (TypeError, ValueError):
        pass
    # 감독 12-15 14:25 편지 1: 줄별로 잰 해외배송(원) · 어떻게 쟀나 · 화면이 보여 준 수입 비용 예치금(원 — 아마존 미국 화면만). 어림값은 받지 않는다
    #   (보내는 쪽이 「추정」 줄을 싣지 않는다 — 여기서는 꼴만 본다: 0 이상 · 상한).
    try:
        if raw.get("ship_krw") is not None and str(raw.get("ship_krw")).strip() != "":
            sk = float(raw.get("ship_krw"))
            if 0 <= sk <= 3_000_000 and str(raw.get("ship_src") or "").strip():
                out["ship_krw"], out["ship_src"] = round(sk), str(raw.get("ship_src")).strip()[:40]
                if raw.get("duty_krw") is not None and str(raw.get("duty_krw")).strip() != "":
                    dk = float(raw.get("duty_krw"))
                    if 0 <= dk <= 5_000_000:
                        out["duty_krw"] = round(dk)
    except (TypeError, ValueError):
        pass
    if not any(k in out for k in ("cost", "url", "vault_reason", "cp_sold", "src_state", "title", "ship_krw")):     # 번호만 있고 쓸 게 없는 줄
        return None
    return out


def _key(r: Dict) -> str:
    for k, pre in (("channel_no", "ch:"), ("origin_no", "or:"), ("code", "cd:")):
        if r.get(k):
            return pre + str(r[k])
    return ""


#: 12-03 오후 감독 5(같은 유형 전수): 한 출처를 통째로 바꾸는 넣기가 장부를 갈아 끼워 줄이는 사고(12-03 매일 실측 첫 회 — 790줄 → 92줄)를
#:   **서버가** 막는다 — 보내는 쪽 가드가 빠져도. 옛 줄이 이만큼 이상이고 새 줄이 그 절반 미만이면 바꾸지 않고 원문을 남긴다.
SHRINK_MIN_OLD = 50
SHRINK_RATIO = 0.5


def _src_count(idx: Dict, src_ko: str) -> int:
    return sum(1 for v in idx.values() if isinstance(v, dict) and src_ko in v)


def load_part(store: str, part: int, parts: int, src: str, rows: List, *, allow_shrink: bool = False) -> Dict:
    """장부 조각 하나를 합친다 — 같은 출처의 이전 줄은 새로 받은 조각으로 바뀐다.
    12-03 오후 감독 5: 조각은 **모아 두었다가 마지막 조각이 오면 한 번에 바꾼다**(조각 1이 오자마자 그 출처를 비우던 길 — 중간에 끊기면 장부가 반쪽).
    바꾸기 전 줄 수 가드: 옛 줄 ≥ `SHRINK_MIN_OLD`인데 새 줄이 그 `SHRINK_RATIO` 미만이면 안 바꾸고 `refused`(옛 줄 그대로 · `allow_shrink`로만 통과).
    「오너 입력」 줄은 건드리지 않는다."""
    from src.seller_console import smartstore_routing as R
    if store not in R.STORES:
        return {"ok": False, "why": "그런 스토어가 없어요"}
    try:
        part, parts = int(part), int(parts)
    except (TypeError, ValueError):
        return {"ok": False, "why": "조각 번호 꼴이 아니에요"}
    src_ko = SRC_KO.get(str(src or ""), str(src or "볼트 장부")[:40])
    if src_ko == OWNER_SRC:
        return {"ok": False, "why": "「오너 입력」은 화면에서만 넣어요"}
    got = [x for x in (clean_row(r) for r in (rows or [])[:MAX_ROWS_PER_PART]) if x]
    for x in got:
        x["src"] = src_ko
    dropped = len(rows or []) - len(got)
    res: Dict = {}

    def _fn(cur):
        idx = {k: dict(v) for k, v in (cur.get("rows") or {}).items() if isinstance(v, dict)}
        srcs = dict(cur.get("sources") or {})
        stage_all = dict(cur.get("staged") or {})
        stg = {"rows": {}, "parts_seen": []} if part <= 1 else dict(stage_all.get(src_ko) or {"rows": {}, "parts_seen": []})
        stg_rows = dict(stg.get("rows") or {})
        for x in got:
            stg_rows[_key(x)] = x
        seen = sorted(set(list(stg.get("parts_seen") or []) + [part]))
        if not set(range(1, max(parts, 1) + 1)) <= set(seen):        # 아직 다 안 옴 — 모아만 둔다(장부는 그대로)
            stage_all[src_ko] = {"rows": stg_rows, "parts_seen": seen, "parts": parts, "at": _now()}
            res.update(applied=False, waiting=sorted(set(range(1, parts + 1)) - set(seen)))
            return {**cur, "store": store, "rows": idx, "sources": srcs, "staged": stage_all}
        stage_all.pop(src_ko, None)
        old_n, new_n = _src_count(idx, src_ko), len(stg_rows)
        if not allow_shrink and old_n >= SHRINK_MIN_OLD and new_n < old_n * SHRINK_RATIO:
            info = {"at": _now(), "old": old_n, "new": new_n, "why": f"새 줄 {new_n}이 옛 줄 {old_n}의 절반 미만 — 갈아 끼우지 않음(옛 줄 그대로)"}
            srcs[src_ko] = {**(srcs.get(src_ko) or {}), "refused": info}
            res.update(applied=False, refused=info)
            return {**cur, "store": store, "rows": idx, "sources": srcs, "staged": stage_all}
        for k in list(idx):
            idx[k].pop(src_ko, None)
            if not idx[k]:
                del idx[k]
        for x in stg_rows.values():
            idx.setdefault(_key(x), {})[src_ko] = x
        srcs[src_ko] = {"at": _now(), "parts_seen": seen, "parts": parts, "rows": new_n, "prev_rows": old_n}
        res.update(applied=True, rows=new_n, prev_rows=old_n)
        return {"store": store, "at": _now(), "rows": idx, "sources": srcs, "staged": stage_all}
    _update(store, _fn)
    logger.info("[재개 장부] %s %s 조각 %d/%d — %d줄 받음 · %d줄 버림 · %s", store, src_ko, part, parts, len(got), dropped, res)
    out = {"ok": not res.get("refused"), "store": store, "src": src_ko, "part": part, "parts": parts, "kept": len(got), "dropped": dropped, **res}
    if res.get("refused"):
        out["why"] = res["refused"]["why"]
    return out


def set_owner_cost(store: str, channel_no: str, cost, currency: str, url: str = "") -> Dict:
    """오너가 화면에서 넣은 원가 — 출처 「오너 입력」 · 그 줄만."""
    row = clean_row({"channel_no": channel_no, "cost": cost, "currency": currency, "url": url, "updated": _now()[:10]})
    if not row or "cost" not in row or "channel_no" not in row:
        return {"ok": False, "error": "원가(0보다 큰 숫자)와 통화(KRW·USD·JPY·CNY 같은 세 글자)를 넣어 주세요."}
    row["src"] = OWNER_SRC

    def _fn(cur):
        idx = {k: dict(v) for k, v in (cur.get("rows") or {}).items() if isinstance(v, dict)}
        idx.setdefault(_key(row), {})[OWNER_SRC] = row
        return dict(cur, store=store, rows=idx, at=cur.get("at") or _now())
    _update(store, _fn)
    return {"ok": True, "row": row}


def index(store: str) -> Dict[str, Dict[str, Dict]]:
    """잇는 번호(`ch:`·`or:`·`cd:`) → {출처: 줄}."""
    return dict(_get(store).get("rows") or {})


def find(idx: Dict[str, Dict], row: Dict) -> Optional[Dict]:
    """판매중지 한 줄 → 장부 줄. 「오너 입력」이 먼저, 그다음 채널 번호 → 원상품 번호 → 판매자 관리 코드 순.
    여러 장부가 같은 상품을 말하면 원가 있는 줄을 먼저 쓴다."""
    if not idx:
        return None
    keys = ["ch:" + str(row.get("channel_no") or ""), "or:" + str(row.get("origin_no") or "")]
    code = norm_code(row.get("seller_code"))
    if code:
        keys.append("cd:" + code)
    hits = [r for k in keys for r in (idx.get(k) or {}).values() if isinstance(r, dict)]
    if not hits:
        return None
    # 오너 12-04 별건(포터): 판매가에서 거꾸로 계산한 원가(「멀티샵 판매가 ÷ (9.5×1.10) 역산」)는 1.44~1.50배 부풀었다(감독 대조:
    #   994-25002 역산 ¥94,641 ↔ 정가 ¥64,900) — 원가로 쓰지 않는다(「원가 의심」 · 판정에서 뺌). 주소·볼트 사유 같은 다른 칸은 그대로 쓴다.
    doubt = ""
    clean = []
    for h in hits:
        if h.get("cost") and is_reverse_cost(h):
            doubt = doubt or str(h.get("via") or h.get("src") or "")
            h = {k: v for k, v in h.items() if k not in ("cost", "currency")}
        clean.append(h)
    hits = clean
    # 감독 12-05 오후 4: 이름으로만 이은 주소가 사진 대조에서 「다른 상품」으로 나온 줄 — 그 주소에서 나온 원가(이름 일치 장부 · 그 주소의
    #   소싱처 실측)는 원가로 안 쓴다(「원가 의심」 · 판정에서 뺌). 사진까지 맞춘 새 주소(「이름+사진 일치」)가 있으면 그걸 쓴다.
    bad = {str(h.get("bad_url")) for h in hits if h.get("photo_mismatch") and h.get("bad_url")}
    pdoubt = ""
    conflict = ""                                                    # 감독 12-05 밤 3: 이름과 대표 사진이 서로 다른 상품(손님이 다른 상품을 받을 수 있음)
    if bad:
        clean = []
        for h in hits:
            if h.get("photo_mismatch"):
                pdoubt = pdoubt or f"이름으로 이은 소싱처 사진이 우리 사진과 다름(거리 {h.get('dist')})"
                conflict = conflict or str(h.get("conflict") or "")
                continue
            if str(h.get("url") or "") in bad:
                h = {k: v for k, v in h.items() if k not in ("cost", "currency", "url")}
            clean.append(h)
        hits = clean
        if not hits:
            return {"cost_doubt": f"원가 의심 — {pdoubt} · 판정에서 뺌", "photo_mismatch": True, **({"conflict": conflict} if conflict else {})}
    # 11-28: 원가 없는 줄(소싱처 실측 품절·내려감 · 통화 못 쓰는 실측)이 순위만으로 다른 장부의 원가를 가리지 않게 — 원가 있는 줄 먼저,
    #   그 안에서 오너 입력 → 소싱처 실측 → 품번 일치 → 그 밖. 원가 없는 줄의 품절·내려감(src_state)은 아래에서 채워 넣는다.
    hits.sort(key=lambda v: (not v.get("cost"), _SRC_RANK.get(_base_src(v.get("src")), 5)))
    best = dict(hits[0])
    for h in hits[1:]:                                              # 원가 줄에 없는 칸(주소·볼트 사유·쿠팡 판매)은 다른 장부에서 채운다
        for k in ("url", "vault_reason", "vault_job", "cp_sold", "src_state", "updated", "title"):
            if not best.get(k) and h.get(k):
                best[k] = h[k]
    # 오너 12-03 오후 감독 2: 실측 주소를 **이름으로만** 찾았는가 — 같은 주소를 말하는 다른 장부가 이름 일치 갈래뿐이면(사진·품번·볼트 소싱맵 확정 줄 없음)
    #   같은 상품인지 대조 전이다. 인상 30%↑ 묶음 검증이 이 표시로 뺀다(알레시 MSA32 = 「볼트 소싱맵(이름으로 찾음)」 주소 → 다른 상품일 수 있음).
    u = str(best.get("url") or "")
    if u:
        same = [str(h.get("src") or "") for h in hits if str(h.get("url") or "") == u and _base_src(h.get("src")) != "소싱처 실측"]
        best["url_by_name"] = bool(same) and all(_name_only_src(x) for x in same)
    # 오너 11-29 감독 3: 실측 원가가 옛 장부 원가와 너무 다르면(가격비 0.5~2 밖) 「실측 가격 이상」으로 빼게 — 옛 원가를 곁에 둔다
    if best.get("cost") and _base_src(best.get("src")) in ("소싱처 실측", "품번 일치", "이름+사진 일치"):
        for h in hits[1:]:
            if h.get("cost") and _base_src(h.get("src")) not in ("소싱처 실측", "품번 일치", "이름+사진 일치", OWNER_SRC, "이름 일치"):
                best["prev"] = {"cost": h["cost"], "currency": h.get("currency", ""), "src": h.get("src", ""), "updated": h.get("updated", "")}
                break
    # 감독 12-15 14:25 편지 1: 줄별로 잰 해외배송 — 어느 장부 줄에 실려 왔든 가장 최근에 잰 값(날짜 같으면 「운임 실측」 조각)
    ships = [h for h in hits if h.get("ship_krw") is not None]
    if ships:
        sh = max(ships, key=lambda h: (str(h.get("updated") or "")[:10], _base_src(h.get("src")) == "운임 실측"))
        best["ship_krw"], best["ship_src"], best["ship_at"] = sh["ship_krw"], str(sh.get("ship_src") or ""), str(sh.get("updated") or "")[:10]
        if sh.get("duty_krw") is not None:
            best["duty_krw"] = sh["duty_krw"]
        else:
            best.pop("duty_krw", None)
    if doubt and not best.get("cost"):
        best["cost_doubt"] = f"원가 의심 — 판매가에서 거꾸로 계산한 원가({doubt[:50]}) · 판정에서 뺌"
    if conflict:
        best["conflict"] = conflict
    if pdoubt:
        best["photo_mismatch"] = True
        if not best.get("cost"):
            best["cost_doubt"] = f"원가 의심 — {pdoubt} · 판정에서 뺌"
    return best


PHOTO_SRC = "사진 다름(이름 일치 줄)"
FOUND_SRC = "이름+사진 일치(오라클 사진 대조)"


def load_photo_check(store: str, rows: List) -> Dict:
    """감독 12-05 오후 4 — 이름으로만 이은 줄 사진 대조 결과 넣기(오라클 읽기만 결과 → 앱 장부 · 마켓 전송 0).
    줄: {channel_no, origin_no, bad_url, dist, found?:{url, price, currency, via?}, conflict?} — bad_url에서 나온 원가는 안 씀 · found는 「이름+사진 일치」 원가.
    `conflict`(감독 12-05 밤 3) = 이름과 대표 사진이 서로 다른 상품이라는 한 줄 — 판매중이면 「상품 확인 필요」(재고 0 후보 · 오늘 누를 것 맨 위)."""
    ok, n_found = [], 0
    clear = []                                                       # 감독 12-05 밤 4: 눈으로 보니 같은 상품 — 「사진 다름」 표시를 지운다(원가를 다시 쓴다)
    for r in rows or []:
        if isinstance(r, dict) and r.get("clear") and _NO.match(str(r.get("channel_no") or "")):
            clear.append(str(r["channel_no"]))
            continue
        if not isinstance(r, dict) or not _NO.match(str(r.get("channel_no") or "")) or not str(r.get("bad_url") or "").startswith("http"):
            continue
        ent = {"channel_no": str(r["channel_no"]), "origin_no": str(r.get("origin_no") or ""), "photo_mismatch": True,
               "bad_url": str(r["bad_url"])[:1000], "dist": r.get("dist"), "updated": _now()[:10], "src": PHOTO_SRC,
               **({"conflict": str(r["conflict"])[:240]} if str(r.get("conflict") or "").strip() else {})}
        f = r.get("found") if isinstance(r.get("found"), dict) else None
        fe = None
        if f and str(f.get("url") or "").startswith("http") and _CUR.match(str(f.get("currency") or "")):
            try:
                pr = float(f.get("price") or 0)
            except (TypeError, ValueError):
                pr = 0
            if pr > 0:
                fe = {"channel_no": ent["channel_no"], "origin_no": ent["origin_no"], "cost": round(pr, 2), "currency": str(f["currency"]),
                      "url": str(f["url"])[:1000], "updated": _now()[:10],
                      "via": str(f.get("via") or f"사진 대조 거리 {f.get('dist')}")[:120], "src": FOUND_SRC}
                n_found += 1
        ok.append((ent, fe))

    def _fn(cur):
        idx = {k: dict(v) for k, v in (cur.get("rows") or {}).items() if isinstance(v, dict)}
        for ent, fe in ok:
            k = "ch:" + ent["channel_no"]
            idx.setdefault(k, {})[PHOTO_SRC] = ent
            if fe:
                idx[k][FOUND_SRC] = fe
        for ch in clear:
            (idx.get("ch:" + ch) or {}).pop(PHOTO_SRC, None)
        return dict(cur, store=store, rows=idx, at=cur.get("at") or _now())
    if ok or clear:
        _update(store, _fn)
    return {"ok": True, "store": store, "n": len(ok), "found": n_found, "cleared": len(clear)}


#: 오너 12-04 별건 5(같은 유형 전수): 「판매가에서 거꾸로 계산한 원가」를 알아보는 낱말 — 장부 줄의 `via`(어떻게 얻었나)
_REVERSE_VIA = re.compile(r"역산|÷|판매가에서|거꾸로")
#: 출처 통째로 원가 의심 — 「포터 5월 정가(멀티샵)」는 운영 장부에 `via`가 안 실려(12-04 실측: 셰고가 94 · 고코스모스 26 전부 via 빈칸)
#:   CSV 엔화가 줄과 역산 줄을 가를 수 없다 → 출처 전체를 원가로 안 씀. 정가는 갤러리아몰(정규 판매점) 税込로 다시 채운 새 출처가 대신한다.
_REVERSE_SRC = ("포터 5월 정가(멀티샵)",)


def is_reverse_cost(entry: Optional[Dict]) -> bool:
    e = entry or {}
    return _base_src(e.get("src")) in _REVERSE_SRC or str(e.get("src") or "") in _REVERSE_SRC \
        or bool(_REVERSE_VIA.search(str(e.get("via") or "")))


#: 이름만으로 주소를 이은 장부(같은 상품인지 사진·품번으로 확인 안 됨) — 「이름+사진 일치」·「품번 일치」는 확인된 것이라 빠진다
_NAME_ONLY = ("볼트 소싱맵(이름으로 찾음)", "이름 일치(확인 필요)", "퍼센티 원본 주소(이름 일치)")


def _name_only_src(src) -> str:
    return str(src or "") in _NAME_ONLY


def _base_src(src) -> str:
    return str(src or "").split("(")[0].strip()


def src_label(entry: Optional[Dict]) -> str:
    """화면 출처 — 소싱처 실측은 날짜까지(「소싱처 실측(11-27)」)."""
    e = entry or {}
    src = str(e.get("src") or "")
    if src == "소싱처 실측" and e.get("updated"):
        return f"소싱처 실측({str(e['updated'])[5:10]})"
    if src == "품번 일치(공식몰)" and e.get("updated"):
        return f"품번 일치(공식몰 {str(e['updated'])[5:10]})"
    return src


def hard_vault_reason(entry: Optional[Dict]) -> str:
    v = str((entry or {}).get("vault_reason") or "")
    return v if any(w in v for w in _HARD_VAULT) else ""


def summary(store: str) -> Dict:
    cur = _get(store)
    rows = cur.get("rows") or {}
    by: Dict[str, int] = {}
    for per in rows.values():
        for src in (per or {}):
            by[src] = by.get(src, 0) + 1
    return {"at": cur.get("at"), "rows": len(rows),
            "with_cost": sum(1 for per in rows.values() if any((v or {}).get("cost") for v in (per or {}).values())),
            "by_src": by, "sources": cur.get("sources") or {}}
