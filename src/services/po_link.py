"""결제창 직행 짧은 주소(오너 브리프 2026-12-16 21:14 · 3).

손님 이름·주소·전화를 링크에 싣지 않는다. 서버(주문 카드)가 결제에 쓸 값을 앱에 맡기면 앱은 **암호화해** 두고
짧은 주소(`/go/<토큰>`)만 돌려준다. 오너가 로그인한 채 누르는 그 순간에만 가게 결제 주소를 만들어 넘긴다.

  · 한 번 쓰면 만료: 처음 연 로그인만 `VIEW_MIN` 분 동안 다시 볼 수 있다(결제창이 안 떴을 때 칸별 값으로 가는 길).
    다른 로그인이 열면 그 자리에서 지운다. 창이 지나면 지운다. 안 연 주소는 `TTL_H` 시간 뒤 지운다.
  · 암호화 키가 없으면 저장하지 않는다(평문 저장 금지) — 거짓 성공 대신 사유를 돌려준다.
  · 엔진별로만 갈린다(`collectors.site_engine`): Shopify = 장바구니 퍼머링크(변형 ID·수량·배송지 사전 입력) ·
    WooCommerce = 장바구니 담기 주소(배송지는 확장이 채움) · 그 밖 = 변형 링크 + 칸별 값.
마켓 전송 0 · 결제 버튼은 누르지 않는다(주소를 넘길 뿐이다).
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional
from urllib.parse import urlencode

from src.collectors import site_engine as SE

KEY = "po_link:{}"
INDEX = "po_link:index"
TTL_H = 48
VIEW_MIN = 30
MAX_ITEMS = 10

#: 배송지 칸 — 받는 이름 그대로가 아니라 **결제 폼의 표준 칸 이름**(autocomplete 토큰과 같은 뜻)으로만 받는다.
# 배대지 신청서(몰테일 등)에 적는 받는 분 — 가게 결제 폼의 배송지(ship)와 따로다(배대지 경유면 ship = 배대지 창고 주소)
CONSIGNEE_FIELDS = ("name", "phone", "zip", "address1", "address2")
SHIP_FIELDS = ("first_name", "last_name", "company", "address1", "address2", "city", "province", "zip", "country", "phone")
_HOST = re.compile(r"^[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?$")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _st():
    from src.db import image_translate_queue_pg as st
    return st


def _fernet():
    from src.seller_console import market_credentials as mc
    return mc._fernet()


def _h(token: str) -> str:
    return hashlib.sha256(str(token).encode()).hexdigest()[:40]


def _clean(payload: Dict) -> Dict:
    """받은 값을 허용 칸만 남겨 정리한다. 빠지면 안 되는 것이 없으면 ValueError."""
    dom = str(payload.get("dom") or "").lower().strip().strip("/")
    dom = re.sub(r"^https?://", "", dom).split("/")[0]
    if not _HOST.match(dom) or "." not in dom:
        raise ValueError("가게 주소(dom) 꼴이 아니에요")
    items: List[Dict] = []
    for it in (payload.get("items") or [])[:MAX_ITEMS]:
        vid = str((it or {}).get("variant_id") or "").strip()
        try:
            qty = int((it or {}).get("qty") or 1)
        except (TypeError, ValueError):
            qty = 0
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", vid) or not 1 <= qty <= 99:
            raise ValueError("변형 ID·수량 꼴이 아니에요")
        items.append({"variant_id": vid, "qty": qty})
    if not items:
        raise ValueError("살 상품(items)이 없어요")
    ship = {k: str((payload.get("ship") or {}).get(k) or "").strip()[:200] for k in SHIP_FIELDS}
    ship = {k: v for k, v in ship.items() if v}
    eng = str(payload.get("engine") or "").lower()
    if eng not in SE.ENGINES:
        eng = SE.detect_engine(str(payload.get("src_url") or f"https://{dom}/"), str(payload.get("html") or ""))["engine"]
    chk = payload.get("check") or {}
    cons = {k: str((payload.get("consignee") or {}).get(k) or "").strip()[:200] for k in CONSIGNEE_FIELDS}
    cons = {k: v for k, v in cons.items() if v}
    return {
        "consignee": cons,
        "dom": dom, "engine": eng, "items": items, "ship": ship,
        "email": str(payload.get("email") or "").strip()[:200],
        "ref": str(payload.get("ref") or "").strip()[:60],                      # 주문번호 꼬리표(KG-…) — 손님 정보 아님
        "route": "fwd" if str(payload.get("route") or "") == "fwd" else "direct",
        "pccc": str(payload.get("pccc") or "").strip()[:20],                    # 통관부호 — 주문자 명의(브리프 4)
        "pccc_name": str(payload.get("pccc_name") or "").strip()[:60],
        "variant_url": str(payload.get("variant_url") or "").strip()[:600],
        # 결제 직전 대조용(브리프 4): 카드에 적힌 상품·옵션·수량·합계 — 확장이 화면과 견준다
        "check": {"name": str(chk.get("name") or "")[:200], "option": str(chk.get("option") or "")[:200],
                  "qty": sum(i["qty"] for i in items), "total": str(chk.get("total") or "")[:40],
                  "currency": str(chk.get("currency") or "")[:8], "card_last4": str(chk.get("card_last4") or "0603")[:4]},
    }


def build_url(p: Dict) -> Optional[str]:
    """엔진별 결제 직전 주소. 직행 길이 없는 엔진이면 None(칸별 값 화면으로)."""
    dom, items = p["dom"], p["items"]
    if p.get("engine") == SE.SHOPIFY:
        q = {"checkout[email]": p.get("email") or ""}
        for k, v in (p.get("ship") or {}).items():
            q[f"checkout[shipping_address][{k}]"] = v
        if p.get("ref"):
            c = q.get("checkout[shipping_address][company]", "")
            q["checkout[shipping_address][company]"] = (c + " " + p["ref"]).strip()
        q = {k: v for k, v in q.items() if v}
        return f"https://{dom}/cart/" + ",".join(f"{i['variant_id']}:{i['qty']}" for i in items) + ("?" + urlencode(q) if q else "")
    if p.get("engine") == SE.WOO and len(items) == 1:
        return f"https://{dom}/?" + urlencode({"add-to-cart": items[0]["variant_id"], "quantity": items[0]["qty"]})
    return None


def _purge(idx: Dict) -> Dict:
    now = _now().isoformat()
    keep = {}
    for h, exp in (idx.get("rows") or {}).items():
        if str(exp) > now:
            keep[h] = exp
        else:
            _st().state_delete(KEY.format(h))
    return {"rows": keep}


def put(payload: Dict, *, by: str = "") -> Dict:
    """결제 값을 맡긴다 → `{ok, token, path, expires_at, engine, direct}`. 평문으로는 저장하지 않는다."""
    try:
        p = _clean(payload or {})
    except ValueError as exc:
        return {"ok": False, "why": str(exc)}
    f = _fernet()
    if f is None:
        return {"ok": False, "why": "암호화 키가 없어 저장하지 않았어요(SECRET_KEY 또는 MARKET_CRED_ENC_KEY)"}
    token = secrets.token_urlsafe(18)
    exp = (_now() + timedelta(hours=TTL_H)).isoformat(timespec="seconds")
    _st().state_set(KEY.format(_h(token)), {
        "enc": f.encrypt(json.dumps(p, ensure_ascii=False).encode()).decode(), "exp": exp,
        "created": _now().isoformat(timespec="seconds"), "by": str(by or "")[:40], "opened": None,
        "dom": p["dom"], "engine": p["engine"], "ref": p["ref"]})
    idx = _purge(dict(_st().state_get(INDEX) or {}))
    idx["rows"][_h(token)] = exp
    _st().state_set(INDEX, idx)
    return {"ok": True, "token": token, "path": f"/go/{token}", "expires_at": exp, "engine": p["engine"],
            "direct": build_url(p) is not None}


def _drop(h: str) -> None:
    _st().state_delete(KEY.format(h))
    idx = dict(_st().state_get(INDEX) or {})
    rows = dict(idx.get("rows") or {})
    if rows.pop(h, None) is not None:
        _st().state_set(INDEX, {"rows": rows})


def open_link(token: str, *, who: str) -> Dict:
    """주소를 연다. `who` = 연 로그인(정본 user_id). 처음이면 `first=True` + `redirect`(직행 길이 있을 때).

    `{ok: False, why: "gone"}` = 없는·만료된·이미 다른 로그인이 쓴 주소(그 자리에서 지운다).
    """
    h = _h(token)
    rec = dict(_st().state_get(KEY.format(h)) or {})
    if not rec.get("enc"):
        return {"ok": False, "why": "gone"}
    now = _now()
    who_h = hashlib.sha256(str(who).encode()).hexdigest()[:16]
    if str(rec.get("exp") or "") <= now.isoformat():
        _drop(h)
        return {"ok": False, "why": "gone"}
    opened = rec.get("opened")
    first = not opened
    if opened:
        try:
            t0 = datetime.fromisoformat(str(opened.get("at")))
        except (TypeError, ValueError):
            t0 = now - timedelta(days=1)
        if opened.get("who") != who_h or now - t0 > timedelta(minutes=VIEW_MIN):
            _drop(h)
            return {"ok": False, "why": "gone"}
    f = _fernet()
    try:
        p = json.loads(f.decrypt(str(rec["enc"]).encode()).decode()) if f else None
    except Exception:                                                   # noqa: BLE001 — 키가 바뀌었으면 못 푼다
        p = None
    if not isinstance(p, dict):
        _drop(h)
        return {"ok": False, "why": "gone"}
    if first:
        rec["opened"] = {"at": now.isoformat(timespec="seconds"), "who": who_h}
        _st().state_set(KEY.format(h), rec)
        t0 = now
    left = max(0, int((t0 + timedelta(minutes=VIEW_MIN) - now).total_seconds() // 60))
    return {"ok": True, "first": first, "payload": p, "redirect": build_url(p), "minutes_left": left,
            "paths": SE.checkout_paths(p.get("engine") or SE.OTHER)}


def fields(p: Dict) -> List[Dict]:
    """칸별 값(칸마다 따로 복사) — 결제 폼의 표준 칸 순서. 빈 칸은 뺀다."""
    s = p.get("ship") or {}
    rows = [("이메일", "email", p.get("email")), ("성", "family-name", s.get("last_name")), ("이름", "given-name", s.get("first_name")),
            ("회사", "organization", ((s.get("company") or "") + " " + (p.get("ref") or "")).strip()),
            ("주소 1", "address-line1", s.get("address1")), ("주소 2", "address-line2", s.get("address2")),
            ("도시", "address-level2", s.get("city")), ("주/도", "address-level1", s.get("province")),
            ("우편번호", "postal-code", s.get("zip")), ("나라", "country", s.get("country")), ("전화", "tel", s.get("phone")),
            ("통관부호(주문자 명의)", "pccc", p.get("pccc")), ("통관부호 명의", "pccc-name", p.get("pccc_name"))]
    c = p.get("consignee") or {}
    rows += [("신청서 · 받는 분", "consignee-name", c.get("name")), ("신청서 · 연락처", "consignee-tel", c.get("phone")),
             ("신청서 · 우편번호", "consignee-zip", c.get("zip")), ("신청서 · 주소", "consignee-address1", c.get("address1")),
             ("신청서 · 상세주소", "consignee-address2", c.get("address2"))]
    return [{"label": a, "ac": b, "value": str(c)} for a, b, c in rows if c]
