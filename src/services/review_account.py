"""감독 12-04 저녁 3 — 앱스토어 **심사용 계정**: 견본 상품 6개 심기 · 심사 메모 3단계(로그인 → 사파리 공유 → 수집한 상품)를 서버 기록으로 확인.

- 계정은 이메일로 찾는다(소셜 가입 = 사용자 저장소 · 이메일 가입 = 비밀번호 계정). 결과엔 이메일을 싣지 않는다(가린 꼴만).
- 견본 상품은 **수집 기록만**(사진·제목·원문 제목·값). 마켓 등록 기록(「판매중」 숫자)은 심지 않는다 — 실제 마켓에 없는 번호를
  운영 계정에 적으면 가짜 데이터다(정직 데이터). 출처는 `sample`(견본)로 적어 누가 봐도 견본이다.
- 같은 견본을 두 번 심어도 한 번만(주소 = 상품 키 유니크).
- `go`가 아니면 무엇을 심을지만 돌려준다(운영 DB 쓰기 0)."""
from __future__ import annotations

import logging
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

_CL = "https://res.cloudinary.com/demo/image/upload/w_800,h_800,c_fill/samples/"
#: (한국어 제목, 원문 제목, 값, 통화, 사진 경로) — 12-05 오후 3: 한국어 제목은 쿠팡 상품명 20자 넘게(편집 화면 첫 칸에 빨간 「20자보다 짧아요」가 안 뜨게)
SAMPLES = (
    ("핸드드립 커피 원두 200g 미디엄 로스트 싱글오리진 홀빈", "ハンドドリップ コーヒー豆 200g ミディアムロースト", "1680", "JPY", "coffee.jpg"),
    ("세라믹 머그컵 350ml 매트 화이트 무광 도자기 커피잔", "Ceramic Mug 350ml Matte White", "18.00", "USD", "cup-on-a-table.jpg"),
    ("빈티지 가죽 브리프케이스 그레이 소가죽 서류가방 노트북가방", "ヴィンテージ レザー ブリーフケース グレー", "24800", "JPY", "ecommerce/leather-bag-gray.jpg"),
    ("캔버스 데일리 숄더백 내추럴 코튼 에코백 대용량 가방", "Canvas Daily Shoulder Bag Natural", "42.00", "USD", "ecommerce/accessories-bag.jpg"),
    ("경량 러닝화 메시 퍼플 여성 운동화 통기성 런닝슈즈", "Lightweight Mesh Running Shoes Purple", "59.90", "USD", "ecommerce/shoes.jpg"),
    ("향신료 6종 세트 유리병 시즈닝 스파이스 키친 선물세트", "スパイス 6種セット ガラス瓶", "2400", "JPY", "food/spices.jpg"),
)


def _mask(email: str) -> str:
    e = str(email or "")
    name, _, dom = e.partition("@")
    return (name[:2] + "…@" + dom) if dom else "…"


def find_account(email: str) -> Dict:
    """이메일 → 이 계정의 식별자들(`user_id`·로그인 이메일)과 가입 경로. 못 찾으면 ok=False."""
    mail = str(email or "").strip().lower()
    out: Dict = {"ok": False, "email": _mask(mail), "ids": [], "via": []}
    if not mail:
        out["why"] = "이메일 없음"
        return out
    try:
        from src.auth.user_store import get_store
        u = get_store().find_by_email(mail)
        if u:
            out["ids"].append(str(u.user_id))
            out["via"].append("소셜:" + ",".join(str(s.get("provider") or "") for s in (u.social_accounts or [])) or "소셜")
            out["created_at"] = str(u.created_at or "")
    except Exception as exc:                                     # noqa: BLE001
        out["user_store_error"] = f"{type(exc).__name__}"
    try:
        from src.auth import password_accounts as pa
        acc = pa.find(mail)
        if acc:
            uid = str(acc.get("user_id") or "")
            if uid and uid not in out["ids"]:
                out["ids"].append(uid)
            out["via"].append("이메일 가입")
            out["last_login_at"] = str(acc.get("last_login_at") or "")
            out.setdefault("created_at", str(acc.get("created_at") or ""))
    except Exception as exc:                                     # noqa: BLE001
        out["password_store_error"] = f"{type(exc).__name__}"
    out["ok"] = bool(out["ids"])
    if not out["ok"]:
        out["why"] = "그 이메일로 가입한 계정을 못 찾음"
    return out


def seed(email: str, go: bool = False) -> Dict:
    acc = find_account(email)
    if not acc["ok"]:
        return acc
    uid = acc["ids"][0]
    plan = [{"title": t, "price": p, "currency": c} for t, _o, p, c, _f in SAMPLES]
    if not go:
        return {**acc, "go": False, "would_add": plan}
    from src.seller_console import collect_history_store as chs
    added: List[str] = []
    for i, (ko, orig, price, cur, img) in enumerate(SAMPLES):
        extra = {"images": [_CL + img], "title_ko": ko, "title_en": orig, "price": price, "currency": cur, "price_status": "ok",
                 "vendor_sku": f"SAMPLE-{i + 1:04d}", "options": [{"name": "색상", "values": ["기본"]}],
                 "description": "심사용 견본 상품입니다. 소재와 크기는 상세 이미지를 참고해 주세요.", "sample": True}
        r = chs.append(source="sample", url=f"https://shop.example.com/products/sample-{i + 1}", title=ko, image=_CL + img,
                       price=price, currency=cur, extra=extra, seller_id=uid, return_durable=True)
        iid, durable = (r if isinstance(r, tuple) else (r, True))
        if iid and durable:
            added.append(str(iid))
    return {**acc, "go": True, "added": len(added), "item_ids": added}


def check(email: str) -> Dict:
    """심사 메모 3단계를 서버 기록으로 — ① 로그인(계정 있음·마지막 로그인) ② 사파리 공유(source=share 기록) ③ 수집한 상품(목록에 보이는 수)."""
    acc = find_account(email)
    if not acc["ok"]:
        return acc
    from src.seller_console import collect_history_store as chs
    ids = set(acc["ids"])
    rows = chs.list_items(seller_ids=ids, days=3650, lean=True) or []
    share = [r for r in rows if str(r.get("source") or "") == "share"]
    return {**acc,
            "step1_login": {"account": True, "last_login_at": acc.get("last_login_at") or "(소셜 로그인은 서버에 남기지 않음)"},
            "step2_share": {"n": len(share), "latest": [{"at": str(r.get("collected_at") or "")[:16], "domain": r.get("domain"),
                                                         "status": r.get("status")} for r in share[:5]]},
            "step3_list": {"n": len(rows), "by_source": {s: sum(1 for r in rows if r.get("source") == s)
                                                         for s in sorted({str(r.get("source") or "") for r in rows})}}}


def limits(email: str, go: bool = False) -> Dict:
    """감독 12-05 오후 3: 심사 계정 한도를 넉넉하게 — 요금제 Pro(번역·사전검증·수집 무제한)로. 심사가 한도에 막히지 않게.
    면제(`usage_meter.is_exempt`)는 쓰지 않는다 — 면제는 오너 마켓 키 공유와 같은 판정이라 심사자가 오너 가게에 닿는다.
    결제 없이 올린 것이니 기록에 `review_grant`로 남긴다(누가 봐도 심사용)."""
    acc = find_account(email)
    if not acc["ok"]:
        return acc
    from src.seller_console import billing_store as bs, usage_meter as um
    before = {uid: str((bs.get_account(uid) or {}).get("plan") or "free") for uid in acc["ids"]}
    if not go:
        return {**acc, "go": False, "plan_before": before, "would_set": "pro"}
    after = {}
    for uid in acc["ids"]:
        r = bs.set_plan(uid, "pro")
        um.forget_plan(uid)
        after[uid[:6] + "…"] = {"plan": r.get("plan"), "durable": r.get("durable"),
                                "limits": {k: um.limit_for(uid, k) for k in um.KINDS}}
    return {**acc, "go": True, "plan_before": {k[:6] + "…": v for k, v in before.items()}, "after": after, "review_grant": True}


#: 5화면(앱 하단 탭 + 대시보드·마켓 연동) — 감독 12-05 오후 3
SCREENS = (("대시보드", "/seller/dashboard"), ("목록", "/seller/collect/history"), ("주문", "/seller/orders"),
           ("마켓 연동", "/seller/markets/connect"), ("더보기", "/seller/m?tab=more"))
#: 오너 가게·계정 이름(화면에 나오면 안 됨)
OWNER_MARKS = ("고코스모스", "셰고가", "고가네", "우주대행", "gocosmos", "chezgoga", "woojoo", "gogane")
ADMIN_MARKS = ('href="/admin', "href='/admin", 'href="/seller/admin', "관리자 화면", "관리자 전용", "/seller/ops")


def screens(email: str) -> Dict:
    """심사 계정으로 로그인한 세션을 서버 안에서 만들어 5화면을 그려(앱 웹뷰와 같은 `?app=1`) — 관리자 링크·오너 가게 이름·
    남의 데이터(내 것이 아닌 상품 번호·주문 줄)가 있는지 센다. 읽기만(그리는 것뿐 · 쓰기 0)."""
    import re
    acc = find_account(email)
    if not acc["ok"]:
        return acc
    from src.order_webhook import app
    from src.seller_console import collect_history_store as chs
    uid = acc["ids"][0]
    mine = {str(r.get("id") or r.get("item_id") or "") for r in (chs.list_items(seller_ids=set(acc["ids"]), days=3650, lean=True) or [])}
    rows = []
    with app.test_client() as c:
        with c.session_transaction() as s:
            s.update(user_id=uid, user_email=str(email).strip().lower(), user_name="", user_role="seller")
        for name, path in SCREENS:
            r = c.get(path + ("&" if "?" in path else "?") + "app=1", follow_redirects=True,
                      headers={"User-Agent": "Mozilla/5.0 (iPhone) gogabridj-ios"})
            html = r.get_data(as_text=True)
            if path == "/seller/collect/history":
                # 12-05 오후 3: 목록은 첫 화면에 행이 없고 `fmt=rows`(무한 스크롤)로 채운다 — 그 행도 같은 세션으로 받아 센다
                rr = c.get(path + "?fmt=rows&app=1", headers={"User-Agent": "Mozilla/5.0 (iPhone) gogabridj-ios"})
                html = html + rr.get_data(as_text=True)
            ids = set(re.findall(r"/seller/(?:collect/preview|m/item)/([A-Za-z0-9_-]{6,})", html)) | set(re.findall(r'data-item-id="([A-Za-z0-9_-]{6,})"', html))
            other = sorted(i for i in ids if i not in mine)
            # 아래 사업자 정보(「상호 고가네」 — 전자상거래법 표시 의무)는 가게 데이터가 아니다 — 따로 세고 본문에서만 오너 가게 이름을 찾는다
            foot = html.count("상호 고가네")
            vis = re.sub(r"<script[\s\S]*?</script>|<style[\s\S]*?</style>|<!--[\s\S]*?-->", "", html)   # 화면에 보이는 마크업만(스크립트 주석 제외)
            low = vis.replace("상호 고가네", "").lower()
            rows.append({"screen": name, "path": path, "status": r.status_code, "final": r.request.path,
                         "login_page": "/auth/login" in r.request.path,
                         "admin": [m for m in ADMIN_MARKS if m.lower() in low],
                         "owner_names": [m for m in OWNER_MARKS if m.lower() in low],
                         "items_shown": len(ids), "items_not_mine": len(other), "mine_shown": len(ids & mine),
                         "order_rows": html.count("data-order-row="), "biz_footer": foot, "bytes": len(html)})
    clean = all(r["status"] == 200 and not r["login_page"] and not r["admin"] and not r["owner_names"] and not r["items_not_mine"]
                and not r["order_rows"] for r in rows)
    return {**acc, "mine": len(mine), "rows": rows, "clean": clean}


def share_sim(email: str, url: str = "https://www.amazon.com/dp/B0BSHF7WHW", page: Optional[Dict] = None) -> Dict:
    """심사자가 사파리에서 아마존 상품 1개를 공유한 것처럼 — 그 계정 세션으로 앱 공유 확장과 같은 요청
    (`POST /seller/collect/share` · X-KG-Source ios-share · Accept json)을 서버 안에서 보낸다. 결과 원문 그대로(가짜 성공 0).
    이건 진짜 수집이다(그 계정 목록에 1줄 생김 — 심사 계정에만)."""
    acc = find_account(email)
    if not acc["ok"]:
        return acc
    from src.order_webhook import app
    from src.seller_console import collect_history_store as chs
    uid = acc["ids"][0]
    before = len(chs.list_items(seller_ids=set(acc["ids"]), days=3650, lean=True) or [])
    with app.test_client() as c:
        with c.session_transaction() as s:
            s.update(user_id=uid, user_email=str(email).strip().lower(), user_name="", user_role="seller")
        # 감독 12-05 밤 2: `page` = 공유 확장이 사파리 화면에서 읽어 넘기는 값(price·currency·title·image·jsonld) — 앱과 같은 칸 이름(page_*)
        _pg = {"page_" + k: str(v) for k, v in (page or {}).items() if k in ("price", "currency", "title", "image", "jsonld") and v}
        r = c.post("/seller/collect/share", data={"text": url, "url": url, "title": "", "src": "ios-share", **_pg},
                   headers={"Accept": "application/json", "X-KG-Source": "ios-share", "User-Agent": "Mozilla/5.0 (iPhone) gogabridj-ios"})
        body = r.get_data(as_text=True)
    try:
        import json as _j
        j = _j.loads(body)
    except Exception:                                            # noqa: BLE001
        j = None
    after_rows = chs.list_items(seller_ids=set(acc["ids"]), days=3650, lean=True) or []
    new = [x for x in after_rows if str(x.get("source") or "") == "share"][:1]
    return {**acc, "status": r.status_code, "final": r.headers.get("Location", ""), "json": j if isinstance(j, dict) else None,
            "body_head": "" if isinstance(j, dict) else body[:300], "list_before": before, "list_after": len(after_rows),
            "newest_share": [{k: x.get(k) for k in ("id", "domain", "status", "title", "price", "currency", "collected_at")} for x in new]}
