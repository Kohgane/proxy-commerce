"""감독 12-04 저녁 3 — 앱스토어 **심사용 계정**: 견본 상품 6개 심기 · 심사 메모 3단계(로그인 → 사파리 공유 → 수집한 상품)를 서버 기록으로 확인.

- 계정은 이메일로 찾는다(소셜 가입 = 사용자 저장소 · 이메일 가입 = 비밀번호 계정). 결과엔 이메일을 싣지 않는다(가린 꼴만).
- 견본 상품은 **수집 기록만**(사진·제목·원문 제목·값). 마켓 등록 기록(「판매중」 숫자)은 심지 않는다 — 실제 마켓에 없는 번호를
  운영 계정에 적으면 가짜 데이터다(정직 데이터). 출처는 `sample`(견본)로 적어 누가 봐도 견본이다.
- 같은 견본을 두 번 심어도 한 번만(주소 = 상품 키 유니크).
- `go`가 아니면 무엇을 심을지만 돌려준다(운영 DB 쓰기 0)."""
from __future__ import annotations

import logging
from typing import Dict, List

logger = logging.getLogger(__name__)

_CL = "https://res.cloudinary.com/demo/image/upload/w_800,h_800,c_fill/samples/"
#: (한국어 제목, 원문 제목, 값, 통화, 사진 경로)
SAMPLES = (
    ("핸드드립 커피 원두 200g 미디엄 로스트", "ハンドドリップ コーヒー豆 200g ミディアムロースト", "1680", "JPY", "coffee.jpg"),
    ("세라믹 머그컵 350ml 매트 화이트", "Ceramic Mug 350ml Matte White", "18.00", "USD", "cup-on-a-table.jpg"),
    ("빈티지 가죽 브리프케이스 그레이", "ヴィンテージ レザー ブリーフケース グレー", "24800", "JPY", "ecommerce/leather-bag-gray.jpg"),
    ("캔버스 데일리 숄더백 내추럴", "Canvas Daily Shoulder Bag Natural", "42.00", "USD", "ecommerce/accessories-bag.jpg"),
    ("경량 러닝화 메시 퍼플", "Lightweight Mesh Running Shoes Purple", "59.90", "USD", "ecommerce/shoes.jpg"),
    ("향신료 6종 세트 유리병", "スパイス 6種セット ガラス瓶", "2400", "JPY", "food/spices.jpg"),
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
