"""감독 12-05 밤 3·5 — ① 이름과 대표 사진이 서로 다른 상품: 「상품 확인 필요」 재고 0 후보(오늘 누를 것 맨 위 · 값은 안 건드림)
② 즉시할인 줄: 원상품 GET으로 할인 꼴(원·율)을 확정해 화면의 「약」을 실제 보낼 판매가로 · 할인이 판매가의 40%↑면 등록 때 값·지금 값·원가 나란히."""
from src.services import ss_sale_margin as SM


def _plan(mem, monkeypatch, rows):
    from src.db import image_translate_queue_pg as st
    monkeypatch.setattr(st, "state_get", lambda k: dict(mem.get(k) or {}))
    monkeypatch.setattr(st, "state_set", lambda k, v: mem.__setitem__(k, dict(v)))
    mem[SM.PLAN_KEY.format("chezgoga")] = {"ok": True, "at": "A", "rows": rows}


def test_conflict_row_is_confirm_target_and_not_price_target(monkeypatch):
    mem = {}
    base = {"origin_no": "o1", "name": "스노우피크 IGT 4 Unit Standing Set", "stock": 99, "sale_price": 1160800, "list_price": 1160800,
            "below": True, "cost_live": True, "fit_price": 1300000, "fit_pct": 12.0, "margin": 10, "floor": 25}
    conflict = "이름은 IGT 4 Unit인데 대표 사진은 3 Unit"
    _plan(mem, monkeypatch, [{**base, "channel_no": "13894708037", "conflict": conflict, "odd": "상품 확인 필요 — " + conflict},
                             {**base, "origin_no": "o2", "channel_no": "13800000001", "conflict": "", "odd": ""}])
    c = SM.targets("chezgoga", "confirm")
    assert [x["channel_no"] for x in c] == ["13894708037"] and c[0]["conflict"] == conflict
    assert [x["channel_no"] for x in SM.targets("chezgoga", "price")] == ["13800000001"]      # 확인 필요 줄은 값 맞추기에서 빠짐
    assert "confirm" in SM.STOCK_MODES and SM.MODES[0] == "confirm"


def test_ledger_passes_conflict(monkeypatch):
    from src.services import relist_ledger as RL
    mem = {}
    monkeypatch.setattr(RL, "_update", lambda store, fn: mem.__setitem__(store, fn(mem.get(store) or {})))
    r = RL.load_photo_check("chezgoga", [{"channel_no": "13894708037", "origin_no": "13832000000", "bad_url": "https://snowpeak.com/products/x",
                                          "dist": 12, "conflict": "이름은 4 Unit · 사진은 3 Unit"}])
    assert r["n"] == 1
    ent = mem["chezgoga"]["rows"]["ch:13894708037"][RL.PHOTO_SRC]
    assert ent["conflict"] == "이름은 4 Unit · 사진은 3 Unit"
    L = RL.find(mem["chezgoga"]["rows"], {"channel_no": "13894708037", "origin_no": "13832000000", "name": "x", "seller_code": ""})
    assert L and L.get("conflict") == "이름은 4 Unit · 사진은 3 Unit" and L.get("photo_mismatch")


def test_today_puts_confirm_first():
    from src.services import owner_today as OT
    d = {"plan": {}, "auth": {}, "sale": {"modes": {"confirm": {"n": 1}, "free": {"n": 2}, "price": {"n": 3}}, "run": {}, "auth": {}}}
    s = OT.steps(d)["steps"]
    assert s[0]["key"] == "confirm" and s[0]["n"] == 1 and s[0]["no"] == 1 and "재고 0" in s[0]["label"]
    d["sale"]["modes"]["confirm"] = {"n": 0}
    assert OT.steps(d)["steps"][0]["key"] == "free"                    # 없으면 줄 자체가 안 생긴다


class Up:
    def __init__(self, pol):
        self.pol, self.calls = pol, []

    def _api_request(self, method, path, data=None):
        self.calls.append((method, path))
        no = path.rsplit("/", 1)[-1]
        return {"originProduct": {"salePrice": 1, "customerBenefit": {"immediateDiscountPolicy": self.pol.get(no)} if self.pol.get(no) else {}}}


def test_fill_discount_sets_actual_send_price():
    rows = [{"origin_no": "o1", "channel_no": "13180879972", "disc": "즉시할인", "fit_price": 572200, "fit_pct": 4.8, "below": True},
            {"origin_no": "o2", "channel_no": "c2", "disc": "즉시할인", "fit_price": 98000, "fit_pct": 9.0, "below": True},
            {"origin_no": "o3", "channel_no": "c3", "disc": "", "fit_price": 52000, "fit_pct": 4.0, "below": True}]
    up = Up({"o1": {"discountMethod": {"value": 503900, "unitType": "WON"}}, "o2": {"discountMethod": {"value": 15, "unitType": "PERCENT"}}})
    r = SM.fill_discount(up, rows)
    assert r == {"checked": 2, "left": 0, "candidates": 2} and all(m == "GET" for m, _ in up.calls)       # 읽기만
    assert (rows[0]["disc_kind"], rows[0]["send_price"]) == ("WON", 1076100)                               # 572,200 + 503,900
    assert (rows[1]["disc_kind"], rows[1]["send_price"]) == ("PERCENT", 115300)                            # 98,000 ÷ 0.85 → 10원 올림
    assert "send_price" not in rows[2]
    # 시간 안에 못 본 줄은 「약」으로 남는다(send_price 없음)
    rows2 = [dict(rows[0], send_price=None)]
    assert SM.fill_discount(Up({}), rows2, budget_sec=-1)["left"] == 1


def test_big_discount_shows_three_values_on_screen(monkeypatch):
    import os
    os.environ["SELLER_CONSOLE_AUTH"] = "0"
    from src.order_webhook import app
    from src.seller_console import views as V
    from src.db import image_translate_queue_pg as st
    row = {"origin_no": "o1", "channel_no": "13180879972", "name": "요시다포터 캐주얼", "stock": 99, "sale_price": 545900, "list_price": 1049800,
           "below": True, "cost_live": True, "fit_price": 572200, "fit_up": 26300, "fit_pct": 4.8, "margin": 22.1, "floor": 25.0, "cost": 199.16,
           "currency": "USD", "odd": "", "check": "", "disc": "즉시할인 걸림", "disc_kind": "WON", "disc_value": 503900, "send_price": 1076100,
           "disc_big": True, "reg_price": {}, "conflict": "", "src_state": "", "dup_of": "", "rereg": False, "neg": False}
    mem = {SM.PLAN_KEY.format("gocosmos"): {"ok": True, "at": "2026-12-05T10:00:52+00:00", "rows": [row], "total": 1, "read": 1},
           "smartstore_relist:plan:gocosmos": {"ok": True, "at": "A", "rows": [], "room": None, "on": 0, "skip": 0, "limit": 1000, "now_count": 1, "by_reason": {}}}
    monkeypatch.setattr(st, "state_get", lambda k: dict(mem.get(k) or {}))
    monkeypatch.setattr(st, "state_set", lambda k, v: mem.__setitem__(k, dict(v)))
    monkeypatch.setattr(V, "_is_admin_user", lambda: True)
    with app.test_client() as c:
        h = c.get("/seller/admin/smartstore-relist?store=gocosmos", headers={"Accept": "text/html"}).get_data(as_text=True)
    assert "판매가 1,076,100원" in h and "원 할인 확인" in h and "판매가 약" not in h
    assert "할인이 판매가의 48%" in h and "등록 때 값 우리 기록 없음" in h and "원가 199.16 USD" in h


def test_reg_price_from_our_upload_record():
    o = {"ex": {"uploaded": [{"market": "smartstore:gocosmos", "channel_product_no": "777", "price": {"sell_krw": 120000, "at": "2026-11-20T01:00:00+00:00"}}]}}
    assert SM._reg_price(o, "777") == {"krw": 120000, "at": "2026-11-20"} and SM._reg_price(o, "778") == {} and SM._reg_price(None, "1") == {}


def test_photo_flag_can_be_cleared_after_eye_check(monkeypatch):
    """감독 12-05 밤 4 — 해시 거리 12~39로 「사진 다름」에 넣었던 줄을 눈으로 보니 같은 상품(배경만 흰색 · 같은 제품 사진) → 표시를 지운다."""
    from src.services import relist_ledger as RL
    mem = {}
    monkeypatch.setattr(RL, "_update", lambda store, fn: mem.__setitem__(store, fn(mem.get(store) or {})))
    RL.load_photo_check("chezgoga", [{"channel_no": "13894694731", "origin_no": "1", "bad_url": "https://snowpeak.com/products/hard-rock-coller-40qt", "dist": 18}])
    assert RL.PHOTO_SRC in mem["chezgoga"]["rows"]["ch:13894694731"]
    r = RL.load_photo_check("chezgoga", [{"channel_no": "13894694731", "clear": True}])
    assert r["cleared"] == 1 and RL.PHOTO_SRC not in mem["chezgoga"]["rows"]["ch:13894694731"]


def test_every_oneshot_handler_is_allowed():
    """감독 12-05 밤: `photo_check_load` 처리 갈래는 있었는데 허용 목록(OPS)에 빠져 운영에서 「모르는 작업」으로 버려졌다.
    처리 갈래에 나오는 작업 이름은 전부 OPS 에 있어야 한다(같은 유형 재발 방지)."""
    import re
    from src.services import oneshot_ops as O
    src = open(O.__file__, encoding="utf-8").read()
    body = src[src.index("def _run("):]
    names = set(re.findall(r'op == "([a-z_0-9]+)"', body))
    for m in re.findall(r"op in \(([^)]*)\)", body):
        names |= set(re.findall(r'"([a-z_0-9]+)"', m))
    assert names and not (names - set(O.OPS)), sorted(names - set(O.OPS))


def test_photo_check_load_runs_through_queue(monkeypatch):
    from src.services import oneshot_ops as O, relist_ledger as RL
    seen = {}
    monkeypatch.setattr(RL, "load_photo_check", lambda store, rows: seen.update(store=store, n=len(rows)) or {"ok": True, "n": len(rows)})
    out = O._run({"op": "photo_check_load", "item_id": "x:1", "store": "gocosmos",
                  "rows": [{"channel_no": "13279348393", "bad_url": "https://example.com/p/a", "dist": 27}]})
    assert out.get("ok") and seen == {"store": "gocosmos", "n": 1}
