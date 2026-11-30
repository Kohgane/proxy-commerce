#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SRCLIVE2 — 오너 11-27 15:18 0-3: 셰고가 판매중지 줄의 소싱처 **지금 가격·재고**(출처 「소싱처 실측(날짜)」) — 1판(SRCLIVE1127)의 고친 판.

1판이 12시간 돌고 기록 0줄로 끝났다(출력이 버퍼에 갇힌 채 잡이 끝나 결과를 다 잃음 · Shopify가 IP 단위로 429).
고친 것:
  · Shopify 가게는 상품마다 `.js`(1,008번) 대신 **가게 전체 목록 `/products.json?limit=250&page=N`** 몇 번으로 — 핸들로 맞춘다
    (variants 가격은 소수 문자열 · available 재고). 가게 통화는 `/cart.js` 한 번.
  · 목록에 없는 핸들만 `<주소>.js` 한 번(404 = 내려감).
  · 모든 요청 사이 전체 간격(기본 2.5초 · 가게가 달라도 Shopify는 같은 IP로 막는다) · 429면 Retry-After만큼 쉼.
  · 가게 하나 끝날 때마다 중간 저장(~/kg/ora_state/srclive2_<store>.json) — 다시 띄우면 오늘 읽은 줄은 건너뛴다.
  · 줄 단위 출력(bg 기록에 진행이 바로 보임) · `--max-min N`(기본 100분) 넘으면 멈추고 읽은 만큼만 넣는다.
  · 아마존 = 서버에서 막힘 → 「실측 못 함(아마존)」으로만 센다(지어내지 않음).
쓰기: `ops:oneshot:queue`에 `relist_ledger_load`(src=source_live) 덧붙이기 **하나뿐**(허용된 운영 DB 쓰기) · 마지막 조각이 목록 다시 만들기(읽기만).
사용: src_live2_1127.py chezgoga [--dry] [--no-rebuild] [--max-min N] [--gap 2.5]
"""
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone, timedelta
from urllib.parse import urlparse

try:
    import requests
except ImportError:                                                    # 블루호스트엔 requests가 없을 수 있다 — urllib로 같은 꼴
    requests = None

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"
PER = 400
MAX_PAGES = 40
TODAY = (datetime.now(timezone.utc) + timedelta(hours=9)).strftime("%Y-%m-%d")
SQL = ("BEGIN; INSERT INTO app_state (key, value, updated_at) VALUES ('ops:oneshot:queue', '{}'::jsonb, now()) "
       "ON CONFLICT (key) DO NOTHING; "
       "SELECT 1 FROM app_state WHERE key='ops:oneshot:queue' FOR UPDATE; "
       "UPDATE app_state SET value = jsonb_set(value, '{rows}', COALESCE(value->'rows', '[]'::jsonb) || %(row)s::jsonb), "
       "updated_at = now() WHERE key='ops:oneshot:queue' AND NOT EXISTS ("
       "SELECT 1 FROM jsonb_array_elements(COALESCE(value->'rows', '[]'::jsonb)) r "
       "WHERE r->>'op' = 'relist_ledger_load' AND r->>'item_id' = %(item)s); COMMIT;")

HDR = {"User-Agent": UA, "Accept": "application/json,text/html,*/*", "Accept-Language": "en-US,en;q=0.8"}


class _UResp:
    def __init__(self, code, body, headers):
        self.status_code, self.headers, self.ok = code, headers, code < 400
        self.text = body.decode("utf-8", "replace")

    def json(self):
        return json.loads(self.text)


class _USession:
    """requests 없는 곳(블루호스트)용 — get(url, timeout)만."""
    def get(self, url, timeout=25, headers=None, allow_redirects=True):
        import urllib.request as U
        import urllib.error as UE

        class _NoRedir(U.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        op = U.build_opener() if allow_redirects else U.build_opener(_NoRedir)
        try:
            with op.open(U.Request(url, headers={**HDR, **(headers or {})}), timeout=timeout) as r:
                return _UResp(r.status, r.read(), {k.title(): v for k, v in r.headers.items()})
        except UE.HTTPError as e:
            return _UResp(e.code, e.read() or b"", {k.title(): v for k, v in (e.headers or {}).items()})


if requests is not None:
    S = requests.Session()
    S.headers.update(HDR)
else:
    S = _USession()
GAP = [2.5]
_LAST = [0.0]
STATS = {"요청": 0, "429": 0, "429로 포기": 0}
BLOCKED = [0]
SHOP_GAP = [0.0]                                                       # 11-29: 가게 사이 쉼(초) — Shopify가 IP 단위로 막아 가게를 이어 두드리지 않게
BLOCK_STOP = [2]                                                       # 연속 이만큼 가게가 429면 이 IP는 쉼(나머지는 다음 회차)
#: 11-28 블루호스트 실측: 쿠키 없으면 가게가 그 IP의 나라 시장(유럽 EUR 등)으로 값을 보인다 — `localization=<나라>` 쿠키로 시장을 고른다.
#   장부 원가가 그 통화로 적혀 있던 시장(대부분 미국 USD)으로 읽어야 옛 원가와 견줄 수 있고, 관부가세·배송비는 마진 계산이 따로 더한다
#   (한국 시장 값은 관부가세가 들어간 값일 수 있어 두 번 더해진다). EUR은 나라 하나로 못 정해 가게 기본값.
CUR2CC = {"USD": "US", "JPY": "JP", "GBP": "GB", "SGD": "SG", "SEK": "SE", "TWD": "TW", "CAD": "CA", "AUD": "AU",
          "CNY": "CN", "HKD": "HK", "CHF": "CH", "DKK": "DK", "NOK": "NO", "KRW": "KR"}
COOKIE = [""]
CART = {}
VARS = {}                                                              # (가게, 핸들) → 변형 목록(제목·SKU·값·재고)
VSTAT = {}                                                             # 변형 고르기 집계(사유별)
ADDON = re.compile(r"pack|refill|scent|replacement|spare|sample|cover|accessor|filter|bulb|strap only|add-?on", re.I)


def pick_variant(host, handle, row):
    """11-30 감독 4(creative.lighting 19.95 = 「Liquid Scent 3-pack」을 집음): 최저가 변형이 아니라 장부의 변형 값.
    ① 주소 ?variant= ② SKU = 장부 코드(앞자리) ③ 부속 변형(팩·리필·향·교체…) 빼기 ④ 남은 값이 하나 ⑤ 장부 옛 원가와 같은 값의 변형
    → `(값, 재고, 사유)` · 못 정하면 `(None, None, "변형 못 정함 …")`."""
    vs = VARS.get((host, handle)) or []
    vs = [v for v in vs if v["price"] > 0]
    if not vs:
        return None, None, "변형 없음"
    m = re.search(r"[?&]variant=(\d+)", str(row.get("url") or ""))
    if m:
        hit = [v for v in vs if v["id"] == m.group(1)]
        if hit:
            return hit[0]["price"], hit[0]["av"], "주소의 variant"
    code = str(row.get("code") or "").lower()
    if code:
        hit = [v for v in vs if v["sku"].lower() == code or (len(code) >= 8 and v["sku"].lower().startswith(code))]
        if len({v["price"] for v in hit}) == 1:
            return hit[0]["price"], any(v["av"] for v in hit), "SKU = 장부 코드"
    main = [v for v in vs if not ADDON.search(v["title"])] or vs
    prices = sorted({v["price"] for v in main})
    if len(prices) == 1:
        return prices[0], any(v["av"] for v in main), ("값 하나" if len(main) == len(vs) else "부속 변형 빼고 값 하나")
    on = sorted({v["price"] for v in main if v["av"]})
    if len(on) == 1:
        return on[0], True, "재고 있는 변형 값 하나"
    try:
        old = round(float(row.get("cost") or 0), 2)
    except (TypeError, ValueError):
        old = 0
    hit = [v for v in main if old and abs(v["price"] - old) < 0.011]
    if hit:
        return hit[0]["price"], hit[0]["av"], "장부 옛 원가와 같은 변형"
    return None, None, f"변형 못 정함(값 {len(prices)}가지 {prices[:4]})"                                                              # 가게 → 같은 쿠키로 cart.js가 돌려준 통화
APP_CUR = {"USD", "EUR", "JPY", "CNY", "KRW"}                         # src/price.py DEFAULT_FX_RATES — 앱이 원화로 바꿀 수 있는 통화
MKT = [""]                                                          # 429가 끝까지 안 풀린 가게 수 — 2곳이면 이 IP는 Shopify가 막은 것


def _lit(s):
    return "'" + str(s).replace("'", "''") + "'"


def psql(sql):
    r = subprocess.run(["sudo", "-n", "-u", "postgres", "psql", "-d", "gogadb", "-XtAq", "-v", "ON_ERROR_STOP=1", "-f", "-"],
                       input=sql, capture_output=True, text=True, timeout=120)
    return r.stdout.strip() if r.returncode == 0 else ("ERR " + r.stderr.strip()[:300])


def _get_follow(url, timeout):
    """11-30 감독 4: Shopify cart.js가 www↔apex로 301을 준다 — 리다이렉트를 손으로 따라가며 **같은 쿠키를 다시** 붙인다
    (requests는 다른 호스트로 넘어갈 때 Cookie 머리글을 버린다 → cart.js가 쿠키 없는 손님 통화(EUR)를 말했다). 최대 3홉."""
    hdr = {"Cookie": COOKIE[0]} if COOKIE[0] else None
    for _ in range(4):
        try:
            r = S.get(url, timeout=timeout, headers=hdr, allow_redirects=False)
        except TypeError:                                              # 시험용 가짜 세션(리다이렉트 인자 없음)
            return S.get(url, timeout=timeout, headers=hdr)
        loc = (r.headers.get("Location") or r.headers.get("location") or "") if r.status_code in (301, 302, 303, 307, 308) else ""
        if not loc:
            return r
        from urllib.parse import urljoin
        url = urljoin(url, loc)
        HOPS.append(f"{r.status_code}→{urlparse(url).hostname}")
    return r


HOPS = []


def _get(url, timeout=25):
    """모든 요청 사이 전체 간격 · 429면 Retry-After(없으면 30·60·90초) 쉬고 최대 3번 다시."""
    r = None
    for k in range(4):
        w = GAP[0] - (time.time() - _LAST[0])
        if w > 0:
            time.sleep(w)
        _LAST[0] = time.time()
        STATS["요청"] += 1
        r = _get_follow(url, timeout)
        if r.status_code != 429:
            return r
        if k == 3:
            STATS["429로 포기"] += 1
            return r
        STATS["429"] += 1
        try:
            w = min(180, int(r.headers.get("Retry-After") or 0)) or 30 * (k + 1)
        except ValueError:
            w = 30 * (k + 1)
        print(f"    429 {urlparse(url).hostname} — {w}초 쉼")
        time.sleep(w)
        _LAST[0] = time.time()
    return r


def handle_of(url):
    m = re.search(r"/products/([^/?#]+)", str(url or ""))
    return re.sub(r"\.js$", "", m.group(1).lower()) if m else ""


def shop_catalog(host):
    """{handle: (최저가(재고 있는 것 우선), 재고 있음?)} · 통화 · 목록 완주했나. JSON이 아니면 None."""
    cat, done, allp = {}, False, {}
    for page in range(1, MAX_PAGES + 1):
        r = _get(f"https://{host}/products.json?limit=250&page={page}")
        if not r.ok or "json" not in (r.headers.get("Content-Type") or ""):
            return (None if page == 1 else cat), "", False, f"products.json HTTP {r.status_code}"
        prods = (r.json() or {}).get("products") or []
        for p in prods:
            vs = [v for v in p.get("variants") or [] if isinstance(v, dict)]
            av = [v for v in vs if v.get("available")]
            prices = []
            for v in (av or vs):
                try:
                    prices.append(float(str(v.get("price") or "0").replace(",", "")))
                except ValueError:
                    pass
            prices = [x for x in prices if x > 0]
            if p.get("handle") and prices:
                cat[str(p["handle"]).lower()] = (round(min(prices), 2), bool(av))
                VARS[(host, str(p["handle"]).lower())] = [{"id": str(v.get("id") or ""), "title": str(v.get("title") or ""),
                                                           "sku": str(v.get("sku") or ""), "av": bool(v.get("available")),
                                                           "price": round(float(str(v.get("price") or "0").replace(",", "") or 0), 2)}
                                                          for v in vs]
                allp[str(p["handle"])] = {round(x, 2) for x in prices}
        if len(prods) < 250:
            done = True
            break
    # 11-28 3차: 상품 페이지 JSON-LD는 테마가 가게 기본 통화로 찍는 곳이 많아(506줄 확인 불가) 그것만으론 못 쓴다.
    #   SHOPMKT1128 탐침(가게 6곳): 쿠키에 localization+cart_currency를 **둘 다** 주면 cart.js 통화와 products.json 값이 늘 같은 맥락이었다.
    #   → 요청한 cart_currency를 cart.js가 **그대로** 돌려줄 때만 그 통화를 쓴다. 아니면 JSON-LD 대조로 · 그것도 안 맞으면 확인 불가.
    want = (re.search(r"cart_currency=([A-Z]{3})", COOKIE[0] or "") or [None, ""])[1]
    if want:
        try:
            c = _get(f"https://{host}/cart.js", timeout=15)
            got = str((c.json() or {}).get("currency") or "") if c.ok else ""
        except Exception:                                              # noqa: BLE001
            got = ""
        CART[host] = got
        if got == want:
            return cat, want, done, ""
        # 11-29 SHOPCUR1129 탐침(블루호스트 · 가게 6곳 × 쿠키 3): cart_currency를 줬는데 가게가 그 통화를 안 받으면(mungo&maud GBP · liewood EUR)
        #   cart.js는 그 세션의 실제 통화를 돌려주고, products.json·상품 .js(센트)도 같은 값이었다 → cart.js 통화를 **상품 .js 센트가 목록 값×100과
        #   같을 때만**(같은 맥락 확인) 쓴다. 안 맞으면 아래 JSON-LD 대조로.
        if got and allp:
            h0, pr0 = next(iter(allp.items()))
            try:
                j = _get(f"https://{host}/products/{h0}.js", timeout=15)
                cents = {int(v.get("price") or 0) for v in (j.json() or {}).get("variants") or []} if j.ok else set()
            except Exception:                                          # noqa: BLE001
                cents = set()
            if cents & {int(round(x * 100)) for x in pr0}:
                return cat, got, done, ""
        cur, why = verified_currency(host, allp)
        return cat, cur, done, (why + f" · cart.js {got or '못 읽음'}/요청 {want}") if why else why
    cur, why = verified_currency(host, allp)
    if not cur and allp:
        m = meta_currency(host, allp)
        if m:
            return m[0], m[1], m[2], ""
    return cat, cur, done, why


def meta_currency(host, allp):
    """11-30 감독 4 — 쿠키 없이 가는 길: 가게 공개 정보 /meta.json의 currency(가게 기본 통화)가 쿠키 없는 cart.js 통화와 같고
    쿠키 없는 products.json 첫 상품 값×100이 쿠키 없는 상품 .js 센트와 같을 때만 → 쿠키 없이 다시 받은 목록을 그 통화로. 아니면 None."""
    keep = COOKIE[0]
    COOKIE[0] = ""
    try:
        return _meta_currency(host)
    except Exception as e:                                             # noqa: BLE001 — 안 되면 그 길은 버린다(지어내지 않음)
        print(f"    meta.json 길 안 됨 {host}: {type(e).__name__}")
        return None
    finally:
        COOKIE[0] = keep


def _meta_currency(host):
    if True:
        mj = _get(f"https://{host}/meta.json", timeout=15)
        M = str((mj.json() or {}).get("currency") or "") if mj.ok else ""
        c = _get(f"https://{host}/cart.js", timeout=15)
        C = str((c.json() or {}).get("currency") or "") if c.ok else ""
        if not M or C != M:
            print(f"    meta.json 길 안 됨 {host}: meta {M or '?'} · cart {C or '?'}")
            return None
        r = _get(f"https://{host}/products.json?limit=250&page=1")
        prods = (r.json() or {}).get("products") or [] if r.ok else []
        if not prods:
            return None
        h0 = prods[0].get("handle")
        p0 = {round(float(v.get("price") or 0) * 100) for v in prods[0].get("variants") or []}
        j = _get(f"https://{host}/products/{h0}.js", timeout=15)
        cents = {int(v.get("price") or 0) for v in (j.json() or {}).get("variants") or []} if j.ok else set()
        if not (p0 & cents):
            print(f"    meta.json 길 안 됨 {host}: 목록 값과 .js 센트가 다름")
            return None
        cat, ok_all = {}, True
        page = 1
        while page <= MAX_PAGES:
            rr = _get(f"https://{host}/products.json?limit=250&page={page}")
            ps = (rr.json() or {}).get("products") or [] if rr.ok else []
            for p in ps:
                vs = [v for v in p.get("variants") or [] if isinstance(v, dict)]
                av = [v for v in vs if v.get("available")]
                pr = [float(str(v.get("price") or "0").replace(",", "")) for v in (av or vs)]
                pr = [x for x in pr if x > 0]
                if p.get("handle") and pr:
                    cat[str(p["handle"]).lower()] = (round(min(pr), 2), bool(av))
                    VARS[(host, str(p["handle"]).lower())] = [{"id": str(v.get("id") or ""), "title": str(v.get("title") or ""),
                                                               "sku": str(v.get("sku") or ""), "av": bool(v.get("available")),
                                                               "price": round(float(str(v.get("price") or "0").replace(",", "") or 0), 2)} for v in vs]
            if len(ps) < 250:
                break
            page += 1
        print(f"    meta.json 길로 확인 {host}: 통화 {M}(meta = 쿠키 없는 cart.js · 목록 값 = .js 센트)")
        return cat, M, True


def verified_currency(host, allp, tries=3):
    """가게 통화를 **목록 가격과 같은 맥락에서** 확인한다(11-28 실측: cart.js 통화가 목록 가격과 어긋났다 — harvestlabel 「18,700 EUR」).
    같은 쿠키로 상품 페이지 하나를 열어 JSON-LD Offer 가격이 그 상품의 목록(products.json) 가격 중 하나와 **같을 때만** 그 priceCurrency를 쓴다.
    최대 `tries`개 상품을 본다. 못 맞추면 '' — 그 가게 줄은 「통화 확인 불가」(지어내지 않음)."""
    for h, prices in list(allp.items())[:tries]:
        try:
            r = _get(f"https://{host}/products/{h}", timeout=20)
        except Exception:                                              # noqa: BLE001
            continue
        if not r.ok:
            continue
        for blob in re.findall(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', r.text or "", re.S | re.I):
            try:
                data = json.loads(blob.strip())
            except Exception:                                          # noqa: BLE001
                continue
            stack = data if isinstance(data, list) else [data]
            while stack:
                x = stack.pop()
                if isinstance(x, list):
                    stack += x
                    continue
                if not isinstance(x, dict):
                    continue
                if "@graph" in x:
                    stack += x["@graph"] if isinstance(x["@graph"], list) else [x["@graph"]]
                offers = x.get("offers")
                for o in (offers if isinstance(offers, list) else [offers] if offers else []):
                    if not isinstance(o, dict) or not o.get("priceCurrency"):
                        continue
                    for k in ("price", "lowPrice", "highPrice"):
                        try:
                            v = round(float(str(o.get(k) or "").replace(",", "")), 2)
                        except ValueError:
                            continue
                        if v > 0 and any(abs(v - q) < 0.011 for q in prices):
                            return str(o["priceCurrency"]).upper(), ""
    return "", "통화 확인 불가(상품 페이지 가격이 목록 가격과 안 맞음)"


def read_js(url, cur):
    base = url.split("?")[0].split("#")[0].rstrip("/")
    r = _get(base + ".js")
    if r.status_code == 404:
        return {"state": "gone", "why": "상품 페이지 404"}
    if not r.ok or "json" not in (r.headers.get("Content-Type") or ""):
        return {"state": "unknown", "why": f".js HTTP {r.status_code}"}
    d = r.json() or {}
    vs = [v for v in d.get("variants") or [] if isinstance(v, dict)]
    av = [v for v in vs if v.get("available")]
    ps = [int(v.get("price") or 0) for v in (av or vs) if int(v.get("price") or 0) > 0]
    if not ps or not cur:
        return {"state": "unknown", "why": "가격·통화 못 읽음"}
    return {"cost": round(min(ps) / 100.0, 2), "currency": cur, "state": "ok" if av else "soldout", "via": f"shopify .js(시장 {MKT[0] or '가게 기본'})"}


def read_jsonld(url):
    r = _get(url)
    if r.status_code in (404, 410):
        return {"state": "gone", "why": f"HTTP {r.status_code}"}
    if not r.ok:
        return {"state": "unknown", "why": f"HTTP {r.status_code}"}
    for blob in re.findall(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', r.text, re.S | re.I):
        try:
            data = json.loads(blob.strip())
        except Exception:                                              # noqa: BLE001
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            x = stack.pop()
            if isinstance(x, list):
                stack += x
                continue
            if not isinstance(x, dict):
                continue
            if "@graph" in x:
                stack += x["@graph"] if isinstance(x["@graph"], list) else [x["@graph"]]
            offers = x.get("offers")
            for o in (offers if isinstance(offers, list) else [offers] if offers else []):
                if isinstance(o, dict) and (o.get("price") or o.get("lowPrice")) and o.get("priceCurrency"):
                    try:
                        p = float(str(o.get("price") or o.get("lowPrice")).replace(",", ""))
                    except ValueError:
                        continue
                    av = str(o.get("availability") or "")
                    st = "soldout" if ("OutOfStock" in av or "SoldOut" in av or "Discontinued" in av) else "ok"
                    return {"cost": round(p, 2), "currency": str(o["priceCurrency"]).upper(), "state": st, "via": "JSON-LD"}
    return {"state": "unknown", "why": "가격 표기(JSON-LD) 없음"}


def _bh_write(kg, store, done):
    """블루호스트 모드: 읽은 결과를 볼트 srv_snap/apply_out/srclive2_data_<store>.txt(내용 JSON)에 — 러너가 늘 올리는 폴더 · DB 쓰기 0."""
    dst = os.path.join(kg, "vault", "srv_snap", "apply_out", f"srclive2_data_{store}.txt")
    keep = {k: v for k, v in done.items() if v.get("state") in ("ok", "soldout", "gone")}
    json.dump({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "day": TODAY, "rows": keep}, open(dst + ".tmp", "w"), ensure_ascii=False)
    os.replace(dst + ".tmp", dst)


def read_amazon(host, url):
    """아마존 상품 화면 하나 — amz_http(한 손님 세션 · 확인 화면이면 단추 한 번) → offer(화면에 적힌 값·재고만).
    값 칸이 다른 옵션(ASIN)이면 쓰지 않는다 · 404 = 내려감 · 끝내 막히면 unknown(지어내지 않음)."""
    try:
        # 11-29: 러너가 스크립트를 다른 자리에서 돌린다(블루호스트 bg 등) — 볼트 scripts/ 자리를 차례로 본다
        kg = os.environ.get("KG_HOME") or os.path.expanduser("~")
        for d in (os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."), os.path.join(kg, "vault", "scripts"),
                  os.path.expanduser("~/vault/scripts"), os.path.expanduser("~/kg/vault/scripts"), "/home1/ikymximy/vault/scripts"):
            if os.path.exists(os.path.join(d, "amz_http.py")) and d not in sys.path:
                sys.path.insert(0, d)
        import amz_http
    except Exception as e:                                             # noqa: BLE001
        return {"state": "unknown", "why": f"아마존 — amz_http 못 불러옴 {type(e).__name__}"}
    m = re.search(r"/(?:dp|gp/product)/([A-Z0-9]{10})", url)
    if not m:
        return {"state": "unknown", "why": "아마존 — 주소에 ASIN 없음"}
    asin = m.group(1)
    S = AMZ.get(host)
    if S is None:
        S = AMZ[host] = amz_http.Sess(dom=host)
    try:
        h = S.get(f"https://{host}/dp/{asin}") or ""
    except Exception as e:                                             # noqa: BLE001
        return {"state": "unknown", "why": f"아마존 열기 실패 {type(e).__name__}"}
    if S.code == 404:
        return {"state": "gone", "via": "아마존 화면 404"}
    if not h:
        return {"state": "unknown", "why": f"아마존 — 막힘({str(S.last or '')[:40]})"}
    o = amz_http.offer(h, asin=asin)
    if o.get("other"):
        return {"state": "unknown", "why": f"아마존 — 값 칸이 다른 옵션({o['other']})"}
    if o.get("p") and o.get("cur"):
        return {"cost": float(o["p"]), "currency": o["cur"], "state": "ok" if o.get("ok") else "soldout",
                "via": f"아마존 화면(offer · {o.get('av') or '재고 문구 없음'})"}
    if re.search(r"unavailable|out of stock", str(o.get("av") or ""), re.I):
        return {"state": "soldout", "via": f"아마존 화면({o.get('av')})"}
    return {"state": "unknown", "why": f"아마존 — 값 못 읽음({o.get('av') or '값 칸 없음'})"}


AMZ = {}


def rowkey(r):
    return str(r.get("channel_no") or r.get("origin_no") or r.get("code") or "")


def load_rows(store):
    kg = os.environ.get("KG_HOME") or "/home1/ikymximy"
    path = os.path.join(kg, "vault", "srv_snap", "apply_out", f"relistledger_data_{store}.txt")
    if not os.path.exists(path):
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "srv_snap", "apply_out", f"relistledger_data_{store}.txt")
    doc = json.load(open(path))
    rows = [r for v in (doc.get("parts") or {}).values() for r in v if isinstance(r, dict) and str(r.get("url") or "").startswith("http")]
    seen, todo = set(), []
    for r in rows:
        k = rowkey(r)
        if k and k not in seen:
            seen.add(k)
            todo.append(r)
    return todo


def main(argv):
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:                                                  # noqa: BLE001
        pass
    if not argv:
        print(__doc__)
        return 2
    store = argv[0]
    dry = "--dry" in argv
    max_min = float(argv[argv.index("--max-min") + 1]) if "--max-min" in argv else 100.0
    if "--gap" in argv:
        GAP[0] = float(argv[argv.index("--gap") + 1])
    if "--shop-gap" in argv:
        SHOP_GAP[0] = float(argv[argv.index("--shop-gap") + 1])
    if "--block-stop" in argv:
        BLOCK_STOP[0] = int(argv[argv.index("--block-stop") + 1])
    t0 = time.time()
    kg = os.environ.get("KG_HOME") or os.path.expanduser("~")
    os.makedirs(os.path.join(kg, "ora_state"), exist_ok=True)
    ck_path = os.path.join(kg, "ora_state", f"srclive2_{store}.json")
    try:
        ck = json.load(open(ck_path))
    except Exception:                                                  # noqa: BLE001
        ck = {}
    retry = "--retry-unknown" in argv
    if retry and ck.get("rows"):
        # 11-29 감독 5: 어제 잰 줄은 그 날짜로 두고(장부에 날짜 그대로) 못 잰 줄(아마존·Shopify 429·403…)만 다시
        for v in ck["rows"].values():
            v.setdefault("day", ck.get("day") or TODAY)
        mt = argv[argv.index("--retry-match") + 1] if "--retry-match" in argv else ""
        # --retry-match 글자: 못 잰 줄 중 사유에 그 글자가 든 것만 다시(예: 「아마존」) — 나머지 못 잰 줄은 그대로 둔다
        ck["rows"] = {k: v for k, v in ck["rows"].items()
                      if v.get("state") in ("ok", "soldout", "gone") or (mt and mt not in str(v.get("why") or ""))}
        ck["day"] = TODAY
        print("못 잰 줄만 다시 — 어제 잰 줄", len(ck["rows"]), "줄은 그대로(날짜 유지)")
    elif ck.get("day") != TODAY or "--fresh" in argv:
        ck = {"day": TODAY, "rows": {}}
    done = ck["rows"]
    for k in [k for k, v in done.items() if "429" in str(v.get("why") or "")]:
        del done[k]                                                    # 429로 못 읽은 줄은 다음 실행(다른 IP 포함)이 다시 읽는다
    if "--from-file" in argv:                                          # 블루호스트(다른 IP)가 읽은 결과 — 볼트 srv_snap/apply_out/srclive2_data_<store>.txt
        fp = argv[argv.index("--from-file") + 1]
        got = json.load(open(fp))
        n = 0
        for k, v in (got.get("rows") or {}).items():
            # --prefer-file(11-30): 다른 IP가 새로 읽은 줄이 이긴다(Shopify 변형·통화 고친 판) — 그 파일에 없는 줄(오라클 아마존)은 그대로
            if isinstance(v, dict) and v.get("state") in ("ok", "soldout", "gone") and (
                    "--prefer-file" in argv or done.get(k, {}).get("state") not in ("ok", "soldout", "gone")):
                done[k] = v
                n += 1
        print("다른 IP 결과 합침", n, "줄 ·", fp, "·", got.get("at"))
    todo = load_rows(store)
    by_host = {}
    for r in todo:
        by_host.setdefault((urlparse(r["url"]).hostname or "").lower(), []).append(r)
    print(store, "소싱처 주소 줄", len(todo), "· 가게", len(by_host), "· 오늘 이미 읽은 줄", len(done), "· 시작", TODAY)
    stopped = ""
    market = argv[argv.index("--market") + 1] if "--market" in argv else "auto"
    for hi, (host, rs) in enumerate(sorted(by_host.items(), key=lambda kv: -len(kv[1]))):
        cc = ""
        if market == "auto":
            curs = {}
            for r in rs:
                if r.get("currency"):
                    curs[str(r["currency"]).upper()] = curs.get(str(r["currency"]).upper(), 0) + 1
            cc = CUR2CC.get(max(curs, key=curs.get), "") if curs else ""
        elif market not in ("none", ""):
            cc = market.upper()
        # 11-28 2차 실측: localization만 주면 상품 페이지는 그 시장 값, products.json은 가게 기본 통화 값이라 둘이 어긋났다
        #   (SHOPMKT1128 탐침은 cart_currency까지 줄 때 둘이 맞았다) → 그 시장 통화도 같이 준다.
        CC2CUR = {v: k for k, v in CUR2CC.items()}
        COOKIE[0] = (f"localization={cc}" + (f"; cart_currency={CC2CUR[cc]}" if cc in CC2CUR else "")) if cc else ""
        MKT[0] = cc
        left = [r for r in rs if rowkey(r) not in done]
        if not left:
            continue
        if (time.time() - t0) / 60 > max_min:
            stopped = f"{max_min:.0f}분 넘음 — 가게 {len(by_host) - hi}곳 남김"
            break
        if "amazon." in host:
            # 11-29 감독 5: 이미 있는 아마존 수집 길(amz_http 한 손님 세션 · offer = 화면에 적힌 값만)로 가격·재고만 — 막히면 「실측 못 함」
            for r in left:
                done[rowkey(r)] = read_amazon(host, r["url"])
            n_ok = sum(1 for r in left if done[rowkey(r)].get("state") in ("ok", "soldout", "gone"))
            print(f"  {host}: 아마존 {len(left)}줄 · 읽음 {n_ok} · 막힘·못 읽음 {len(left) - n_ok}")
            json.dump(ck, open(ck_path + ".tmp", "w"), ensure_ascii=False)
            os.replace(ck_path + ".tmp", ck_path)
            if "--bh" in argv:
                _bh_write(kg, store, done)
            continue
        try:
            shop = [r for r in left if "/products/" in r["url"]]
            other = [r for r in left if "/products/" not in r["url"]]
            # 11-29 감독 5: 한 가게가 429여도 다른 가게는 계속 — 가게 사이 간격을 벌리고(--shop-gap) 그 가게만 다음 회차.
            #   연속 BLOCK_STOP곳이 다 429면 그때만 이 IP를 쉬게 한다(예전엔 2곳이면 나머지 전부 건너뜀).
            if shop and BLOCKED[0] >= BLOCK_STOP[0]:
                for r in shop:
                    done.setdefault(rowkey(r), {"state": "unknown", "why": "Shopify 429 — 이 IP 연속 막힘(다음 회차)"})
                print(f"  {host}: {len(shop)}줄 다음 회차(연속 {BLOCKED[0]}곳 429)")
                shop = []
            if shop:
                if SHOP_GAP[0] > 0:
                    time.sleep(SHOP_GAP[0])
                cat, cur, complete, why = shop_catalog(host)
                if cat is None and "429" in why:                       # 목록부터 429로 막힘 → 상품마다 다시 두드리지 않는다 · 그 가게만 다음 회차
                    BLOCKED[0] += 1
                    for r in shop:
                        done.setdefault(rowkey(r), {"state": "unknown", "why": "Shopify 429 — 이 가게 다음 회차"})
                    print(f"  {host}: {len(shop)}줄 — 목록 429(연속 {BLOCKED[0]}곳째 · 이 가게만 다음 회차)")
                    shop = []
                    cat = {}
                elif cat is not None:
                    BLOCKED[0] = 0
                miss = []
                for r in shop:
                    h = handle_of(r["url"])
                    if cat is not None and h in cat and cur:
                        price, av, how = pick_variant(host, h, r)
                        VSTAT[how.split("(")[0]] = VSTAT.get(how.split("(")[0], 0) + 1
                        if price is None:
                            done[rowkey(r)] = {"state": "unknown", "why": how}
                            continue
                        done[rowkey(r)] = {"cost": price, "currency": cur, "state": "ok" if av else "soldout",
                                           "via": f"shopify products.json(시장 {MKT[0] or '가게 기본'} · {how})"}
                    else:
                        miss.append(r)
                for r in miss:                                         # 목록에 없거나 목록 못 읽음 → 그 상품만 한 번
                    done[rowkey(r)] = read_js(r["url"], cur) if cur or cat is None else {"state": "unknown", "why": why or "가게 통화 못 읽음"}
                    if done[rowkey(r)].get("state") == "unknown" and cat is None:
                        done[rowkey(r)] = read_jsonld(r["url"])
                if shop:
                    print(f"  {host}: {len(shop)}줄 · 목록 {len(cat or {})}개{'(완주)' if complete else ''} {why} · 따로 읽음 {len(miss)} · 통화 {cur or '?'} · 시장 {MKT[0] or '가게 기본'}")
            for r in other:
                done[rowkey(r)] = read_jsonld(r["url"])
            if other:
                print(f"  {host}: 그 밖 {len(other)}줄(JSON-LD)")
        except Exception as e:                                         # noqa: BLE001
            print(f"  {host}: 열기 실패 {type(e).__name__} — 다음 가게")
            for r in left:
                done.setdefault(rowkey(r), {"state": "unknown", "why": f"열기 실패 {type(e).__name__}"})
        json.dump(ck, open(ck_path + ".tmp", "w"), ensure_ascii=False)
        os.replace(ck_path + ".tmp", ck_path)
        if "--bh" in argv:
            _bh_write(kg, store, done)
    for v in done.values():
        v.setdefault("day", TODAY)                                     # 오늘 읽은 줄 = 오늘 날짜(어제 줄은 위에서 그 날짜)
    tally, why = {}, {}
    out = []
    for r in todo:
        got = done.get(rowkey(r))
        if not got:
            tally["안 읽음(시간)"] = tally.get("안 읽음(시간)", 0) + 1
            continue
        st = got.get("state")
        tally[st] = tally.get(st, 0) + 1
        if st == "unknown":
            why[got.get("why")] = why.get(got.get("why"), 0) + 1
            continue
        row = {k: r[k] for k in ("channel_no", "origin_no", "code") if r.get(k)}
        row.update(url=r["url"], updated=got.get("day") or TODAY, src_state=st, via=got.get("via") or got.get("why") or "")
        if got.get("cost") and str(got.get("currency") or "").upper() not in APP_CUR:
            # 11-28: 앱 마진 계산이 아는 통화(USD·EUR·JPY·CNY·KRW)만 원가로 — 그 밖(SGD·HKD·TWD·SEK·GBP…)은 원가를 싣지 않고
            #   재고 상태만(품절·내려감은 그대로 뺌) · 원가는 옛 장부 값(「현재가 미확인」)으로 남는다.
            tally["통화 앱 밖(원가 안 실음)"] = tally.get("통화 앱 밖(원가 안 실음)", 0) + 1
            row["via"] = f"{row['via']} · 현재가 {got['cost']:g} {got['currency']}(앱 환율 없음 — 원가로 안 씀)"
        elif got.get("cost"):
            row.update(cost=got["cost"], currency=got["currency"])
            old = r.get("cost")
            try:
                if old and r.get("currency") == got["currency"] and abs(got["cost"] - float(old)) / float(old) >= 0.05:
                    tally["가격 바뀜 ±5%+"] = tally.get("가격 바뀜 ±5%+", 0) + 1
            except (TypeError, ValueError, ZeroDivisionError):
                pass
        out.append(row)
    print("HTTP 도구", "requests" if requests is not None else "urllib", "· 리다이렉트 손으로 따라감", len(HOPS), "번", HOPS[:6])
    print("변형 고르기", VSTAT)
    print("결과", tally, "· 요청", STATS, "·", f"{(time.time() - t0) / 60:.0f}분", "·", stopped or "끝까지")
    print("못 읽은 이유", dict(sorted(why.items(), key=lambda kv: -kv[1])))
    for x in out[:12]:
        print("  예", json.dumps(x, ensure_ascii=False)[:220])
    if "--bh" in argv:
        _bh_write(kg, store, done)
        print("📌 결과: SRCLIVE2 블루호스트 — 읽은 결과", sum(1 for v in done.values() if v.get("state") in ("ok", "soldout", "gone")), "줄을 볼트 파일에(DB 쓰기 0)")
        return 0
    if dry or not out:
        print("📌 결과: SRCLIVE2", "(드라이 — 중간 저장만, 다음 실행이 이어씀)" if dry else "(넣을 줄 없음)", len(out))
        return 0
    parts = max(1, (len(out) + PER - 1) // PER)
    at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M")
    for p in range(parts):
        chunk = out[p * PER:(p + 1) * PER]
        item = f"{store}:source_live:{p + 1}:{at}"
        row = {"op": "relist_ledger_load", "item_id": item, "store": store, "part": p + 1, "parts": parts, "src": "source_live",
               "rows": chunk, "rebuild": p == parts - 1 and "--no-rebuild" not in argv, "why": "SRCLIVE2 소싱처 실측",
               "queued_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        res = psql(SQL % {"row": _lit(json.dumps(row, ensure_ascii=False)), "item": _lit(item)})
        print("  조각", p + 1, "/", parts, len(chunk), "줄 →", "줄에 넣음" if not res.startswith("ERR") else res)
    print("📌 결과: SRCLIVE2", store, "실측", len(out), "줄 · 조각", parts)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
