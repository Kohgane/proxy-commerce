"""오너 브리프 2026-12-16 21:14 · 2·3 — 엔진 판별 한 함수 · 결제창 직행 짧은 주소(손님 값은 링크에 없다 · 한 번 쓰면 만료)."""
import json
from datetime import datetime, timedelta, timezone

import pytest


# ── 2. 엔진 판별 ────────────────────────────────────────────────────────────────────────────────

def test_engine_by_markers_not_by_site_name():
    from src.collectors import site_engine as SE
    assert SE.detect_engine("https://www.amazon.co.jp/dp/B0TEST1234")["engine"] == "amazon"
    assert SE.detect_engine("https://a.co/d/abc")["engine"] == "amazon"
    s = SE.detect_engine("https://shop.example/products/x", '<script src="https://cdn.shopify.com/s/x.js"></script><script>window.Shopify={};Shopify.shop="x.myshopify.com"</script>')
    assert s["engine"] == "shopify" and s["sure"]
    w = SE.detect_engine("https://store.example/product/x", '<body class="woocommerce-no-js"><link href="/wp-content/plugins/woocommerce/a.css">')
    assert w["engine"] == "woocommerce" and w["sure"]
    assert SE.detect_engine("https://x.example/item/1", "<html>plain</html>")["engine"] == "other"
    # 주소 꼴만으로는 확정하지 않는다
    weak = SE.detect_engine("https://shop.example/products/x")
    assert weak["engine"] == "other" and not weak["sure"]
    assert SE.detect_engine("https://shop.example/", headers={"X-ShopId": "1"})["engine"] == "shopify"


def test_engine_probe_confirms_and_tolerates_failure():
    from src.collectors import site_engine as SE
    asked = []

    def probe(u):
        asked.append(u)
        return (200, '{"products":[{"id":1}]}') if u.endswith("/products.json?limit=1") else (404, "")
    r = SE.detect_engine("https://shop.example/products/x", probe=probe)
    assert r["engine"] == "shopify" and r["sure"] and asked == ["https://shop.example/products.json?limit=1"]

    def boom(u):
        raise OSError("blocked")
    assert SE.detect_engine("https://shop.example/x", probe=boom)["engine"] == "other"
    assert SE.checkout_paths("shopify")[0] == "cart_permalink" and SE.checkout_paths("amazon")[0] == "extension_fill"
    assert SE.checkout_paths("???") == SE.checkout_paths("other")


# ── 3. 짧은 결제 주소 ───────────────────────────────────────────────────────────────────────────

@pytest.fixture
def store(monkeypatch):
    from src.db import image_translate_queue_pg as st
    mem = {}
    monkeypatch.setattr(st, "state_get", lambda k: dict(mem.get(k) or {}))
    monkeypatch.setattr(st, "state_set", lambda k, v: mem.__setitem__(k, json.loads(json.dumps(v))))
    monkeypatch.setattr(st, "state_delete", lambda k: mem.pop(k, None))
    monkeypatch.setenv("SECRET_KEY", "test-secret-key-for-po-link")
    monkeypatch.delenv("MARKET_CRED_ENC_KEY", raising=False)
    return mem


PAYLOAD = {"dom": "shop.example", "engine": "shopify", "items": [{"variant_id": "44784121282696", "qty": 2}],
           "email": "buyer-contact@example.com", "ref": "KG-1001", "route": "direct",
           "ship": {"last_name": "홍길동", "address1": "서울특별시 종로구 세종대로 1", "city": "종로구", "zip": "03154",
                    "country": "KR", "phone": "01012345678", "junk": "x"},
           "pccc": "P123456789012", "pccc_name": "홍길동", "variant_url": "https://shop.example/products/x?variant=44784121282696",
           "check": {"name": "Donut Bed", "option": "M / Gray", "total": "129.00", "currency": "USD"}}


def test_put_stores_only_ciphertext_and_link_has_no_customer_value(store):
    from src.services import po_link as PL
    out = PL.put(PAYLOAD)
    assert out["ok"] and out["path"].startswith("/go/") and out["direct"] is True
    blob = json.dumps(store, ensure_ascii=False)
    for secret in ("홍길동", "세종대로", "01012345678", "P123456789012", "buyer-contact"):
        assert secret not in blob and secret not in out["path"]
    assert out["token"] not in blob                                     # 토큰도 해시로만 둔다


def test_open_once_redirects_with_exact_variant_then_same_login_sees_card_others_kill_it(store):
    from src.services import po_link as PL
    tok = PL.put(PAYLOAD)["token"]
    a = PL.open_link(tok, who="owner-1")
    assert a["ok"] and a["first"] and a["redirect"].startswith("https://shop.example/cart/44784121282696:2?")
    assert "checkout%5Bshipping_address%5D%5Bzip%5D=03154" in a["redirect"] and "KG-1001" in a["redirect"]
    assert "junk" not in a["redirect"]
    b = PL.open_link(tok, who="owner-1")
    assert b["ok"] and not b["first"] and b["minutes_left"] <= PL.VIEW_MIN
    labels = [r["label"] for r in PL.fields(b["payload"])]
    assert "우편번호" in labels and "통관부호(주문자 명의)" in labels
    assert PL.open_link(tok, who="someone-else") == {"ok": False, "why": "gone"}
    assert PL.open_link(tok, who="owner-1") == {"ok": False, "why": "gone"}      # 지워졌다
    assert not [k for k in store if k.startswith("po_link:") and k != PL.INDEX]


def test_view_window_and_ttl_expire(store):
    from src.services import po_link as PL
    tok = PL.put(PAYLOAD)["token"]
    key = PL.KEY.format(PL._h(tok))
    assert PL.open_link(tok, who="o")["ok"]
    store[key]["opened"]["at"] = (datetime.now(timezone.utc) - timedelta(minutes=PL.VIEW_MIN + 1)).isoformat()
    assert not PL.open_link(tok, who="o")["ok"] and key not in store
    tok2 = PL.put(PAYLOAD)["token"]
    key2 = PL.KEY.format(PL._h(tok2))
    store[key2]["exp"] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    assert not PL.open_link(tok2, who="o")["ok"] and key2 not in store
    assert PL.open_link("no-such-token", who="o") == {"ok": False, "why": "gone"}


def test_refuses_plaintext_and_bad_input(store, monkeypatch):
    from src.services import po_link as PL
    assert not PL.put({**PAYLOAD, "items": []})["ok"]
    assert not PL.put({**PAYLOAD, "dom": "javascript:alert(1)"})["ok"]
    assert not PL.put({**PAYLOAD, "items": [{"variant_id": "1 OR 1", "qty": 1}]})["ok"]
    monkeypatch.setattr(PL, "_fernet", lambda: None)
    out = PL.put(PAYLOAD)
    assert not out["ok"] and "암호화" in out["why"] and not [k for k in store if k.startswith("po_link:")]


def test_engine_decides_the_path_not_the_site(store):
    from src.services import po_link as PL
    woo = PL.open_link(PL.put({**PAYLOAD, "engine": "woocommerce", "items": [{"variant_id": "812", "qty": 1}]})["token"], who="o")
    assert woo["redirect"] == "https://shop.example/?add-to-cart=812&quantity=1" and "홍길동" not in woo["redirect"]
    amz = PL.open_link(PL.put({**PAYLOAD, "engine": "amazon"})["token"], who="o")
    assert amz["redirect"] is None and amz["paths"][0] == "extension_fill"
    unk = PL.put({**PAYLOAD, "engine": "", "src_url": "https://shop.example/item/1"})
    assert unk["engine"] == "other" and unk["direct"] is False


# ── 길(라우트) ──────────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def client(store, monkeypatch):
    monkeypatch.setenv("CRON_SECRET", "cron-s3cret")
    from src.order_webhook import app
    app.config["TESTING"] = True
    return app.test_client()


def test_put_route_needs_server_secret_and_returns_only_short_url(client):
    assert client.post("/api/po-link", json=PAYLOAD).status_code == 401
    r = client.post("/api/po-link", json=PAYLOAD, headers={"X-Cron-Secret": "cron-s3cret"})
    d = r.get_json()
    assert r.status_code == 200 and d["ok"] and "/go/" in d["url"] and d["telegram"]["disable_web_page_preview"] is True
    assert "홍길동" not in r.get_data(as_text=True) and "token" not in d
    assert client.post("/api/po-link", json={"dom": "x"}, headers={"X-Cron-Secret": "cron-s3cret"}).status_code == 400


def test_go_needs_owner_login_and_first_click_goes_to_the_shop(client):
    url = client.post("/api/po-link", json=PAYLOAD, headers={"X-Cron-Secret": "cron-s3cret"}).get_json()["url"]
    path = "/go/" + url.rsplit("/go/", 1)[1]
    r = client.get(path)
    assert r.status_code == 302 and r.headers["Location"].startswith("/auth/login?next=/go/")      # 로그인 없이는 닳지 않는다
    with client.session_transaction() as s:
        s["user_id"], s["user_role"] = "seller-1", "seller"
    assert client.get(path).status_code == 403                                                       # 운영자만
    with client.session_transaction() as s:
        s["user_id"], s["user_role"] = "owner-1", "admin"
    r = client.get(path)
    assert r.status_code == 302 and r.headers["Location"].startswith("https://shop.example/cart/44784121282696:2?")
    assert r.headers["Cache-Control"] == "no-store" and r.headers["Referrer-Policy"] == "no-referrer"
    r2 = client.get(path)
    assert r2.status_code == 302 and r2.headers["Location"].startswith("/seller/po/")                # 두 번째는 칸별 값 화면
    page = client.get(r2.headers["Location"])
    html = page.get_data(as_text=True)
    assert page.status_code == 200 and "칸마다 따로 복사" in html and "03154" in html and "결제 버튼은 직접" in html
    assert html.count('po-copy"') >= 5 and "끝자리 0603" in html
    gone = client.get("/seller/po/gone")
    assert gone.status_code == 410 and "이미 썼거나" in gone.get_data(as_text=True)


def test_forwarder_recipient_is_kept_apart_from_the_shop_address_and_never_in_the_shop_link(store):
    """배대지 경유: 가게 결제 폼에는 창고 주소(ship)만 — 받는 분(consignee)은 신청서 칸으로만 나가고 가게 주소엔 안 실린다."""
    from src.services import po_link as PL
    pay = dict(PAYLOAD, route="fwd",
               ship={"first_name": "Gil", "last_name": "Hong", "address1": "1 Warehouse Rd", "city": "Portland", "zip": "97230", "country": "US"},
               consignee={"name": "홍길동", "phone": "010-1234-5678", "zip": "03154", "address1": "서울 종로구 세종대로 1", "junk": "x"})
    out = PL.put(pay)
    got = PL.open_link(out["token"], who="u1")
    assert got["ok"] and "Warehouse" in got["redirect"]
    for v in ("홍길동", "03154", "010-1234-5678"):
        assert v not in __import__("urllib.parse", fromlist=["unquote"]).unquote(got["redirect"])
    p = PL.open_link(out["token"], who="u1")["payload"]
    assert p["consignee"] == {"name": "홍길동", "phone": "010-1234-5678", "zip": "03154", "address1": "서울 종로구 세종대로 1"}
    labels = {r["ac"]: r["value"] for r in PL.fields(p)}
    assert labels["consignee-name"] == "홍길동" and labels["consignee-zip"] == "03154" and labels["postal-code"] == "97230"
    assert "홍길동" not in json.dumps(store, ensure_ascii=False)
