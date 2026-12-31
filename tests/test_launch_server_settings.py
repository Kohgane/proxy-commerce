"""출시 막는 일 6 — 오너·공유가 아닌 셀러(격리 중)의 등록이 **오너가 검증한 길 그대로** 나간다.

예전: 격리가 마켓 접두 이름을 통째로 가려, 자격이 아닌 서버 배선(네이버 전용 고정 IP 릴레이 주소·API 주소·기능 스위치)까지
남의 셀러에겐 「없음」이었다. 지금은 셋으로 가른다.
  (가) 자격·오너 신원 — 가려진 그대로            (나) 서버 배선 — 이름을 하나씩 적은 허용 목록만 보인다
  (다) 셀러마다 달라야 하는 사업 값(주소·전화·상호) — 가려진 그대로, 셀러에게 묻고 비면 보류(오너 값으로 내려가지 않는다)

전부 오프라인 — 릴레이로 나가는 봉투는 `market_relay.requests.post` 목이 받고, 자격 저장소는 임시 폴더 파일이다.
"""
from __future__ import annotations

import base64
import json
import os
import re
import socket
from unittest.mock import patch

import pytest

from src import market_relay as relay
from src.uploaders.naver_uploader import NaverSmartStoreUploader

RELAY_URL = "https://192.0.2.9/mkt"
RELAY_KEY = "relay-shared-secret-7f3a"                     # 화면·응답 어디에도 나오면 안 되는 값
NAVER = "https://api.commerce.naver.com/external"
CONNECT = "/seller/markets/connect/smartstore"
SHIP, RET = "NAVER_SHIP_ADDRESS_ID", "NAVER_RETURN_ADDRESS_ID"
MY_KEYS = {"NAVER_CLIENT_ID": "my-id", "NAVER_CLIENT_SECRET": "my-sec"}
MY_ADDR = {SHIP: "901", RET: "902"}
PRODUCT = {"sku": "S1", "title": "테스트 상품 머그컵", "price": 30000, "images": ["https://img.example.invalid/1.jpg"],
           "brand": "B", "description_html": "<p>상세 설명입니다</p>", "category_id": "50000803", "options": []}

#: (가)·(다) — 허용 목록에 **올라오면 안 되는** 이름(오너 서버에 있어도 남의 셀러에겐 「없음」이어야 한다)
MUST_STAY_HIDDEN = (
    # 자격·오너 신원
    "COUPANG_ACCESS_KEY", "COUPANG_SECRET_KEY", "COUPANG_VENDOR_ID", "COUPANG_GOGANE_ACCESS_KEY", "COUPANG_WOOJOO_SECRET_KEY",
    "COUPANG_SEARCH_API_KEY", "NAVER_CLIENT_ID", "NAVER_CLIENT_SECRET", "NAVER_COMMERCE_CLIENT_ID",
    "NAVER_COMMERCE_CLIENT_SECRET", "NAVER_CHEZGOGA_CLIENT_SECRET", "NAVER_GOCOSMOS_CLIENT_ID", "NAVER_CHANNEL_ID",
    "NAVER_SHOPPING_SEARCH_CLIENT_SECRET", "ELEVENST_API_KEY", "SHOPIFY_SHOP", "SHOPIFY_ACCESS_TOKEN", "SHOPIFY_AUTO_TOKEN",
    "SHOPIFY_CLIENT_SECRET", "SHOPIFY_LOCATION_ID", "WC_URL", "WC_KEY", "WC_SECRET", "WOO_BASE_URL", "WOO_CK", "WOO_CS",
    "WOO_WEBHOOK_SECRET", "SHOPEE_PARTNER_KEY", "SHOPEE_SHOP_ID",
    # 셀러마다 달라야 하는 사업 값 — 출고지·반품지·전화·상호·택배사·가격·통화
    "COUPANG_VENDOR_USER_ID", "COUPANG_OUTBOUND_SHIPPING_PLACE_CODE", "COUPANG_OVERSEAS_OUTBOUND_SHIPPING_PLACE_CODE",
    "COUPANG_RETURN_CENTER_CODE", "COUPANG_RETURN_ZIP_CODE", "COUPANG_RETURN_ADDRESS", "COUPANG_RETURN_ADDRESS_DETAIL",
    "COUPANG_RETURN_CHARGE_NAME", "COUPANG_COMPANY_CONTACT_NUMBER", "COUPANG_RETURN_CHARGE", "COUPANG_INVOICE_DOCUMENT_URL",
    "COUPANG_IMPORTER_NAME", "COUPANG_GOGANE_RETURN_CENTER_CODE", "COUPANG_DELIVERY_COMPANY_CODE", "COUPANG_DELIVERY_METHOD",
    "COUPANG_LIST_MARKUP", "COUPANG_MARGIN_ADJUST", "NAVER_AS_PHONE", "NAVER_CHEZGOGA_AS_PHONE", SHIP, RET,
    "NAVER_CHEZGOGA_SHIP_ADDRESS_ID", "NAVER_DELIVERY_COMPANY", "NAVER_STORE_SLUG", "NAVER_MARGIN_ADJUST",
    "ELEVENST_DISP_CTGR_NO", "SHOPIFY_STORE_CURRENCY", "SHOPIFY_SHOP_CURRENCY", "SHOPIFY_SHOP_LOCALE", "SHOPIFY_FEE_RATE",
    "SHOPEE_FEE_PCT",
)
#: 이름에 이 조각이 있으면 자격·신원으로 본다(허용 목록 금지 — 서버 전용 비밀로 따로 적은 릴레이 키만 예외)
_CREDENTIAL_PART = re.compile(r"ACCESS_KEY|SECRET|TOKEN(?!S)|PASSWORD|PASSWD|CLIENT_ID|VENDOR|PARTNER|API_KEY|SHOP_ID|_KEY$|_CK$|_CS$"
                              r"|^SHOPIFY_SHOP$|^WC_URL$|^WOO_BASE_URL$|LOCATION_ID|CHANNEL_ID")
_OWNER_ACCOUNT = ("COUPANG_GOGANE_", "COUPANG_WOOJOO_", "NAVER_CHEZGOGA_", "NAVER_GOCOSMOS_")
_BUSINESS_PART = re.compile(r"ADDRESS|PHONE|CONTACT|IMPORTER|RETURN_|OUTBOUND|DELIVERY|MARGIN_ADJUST|MARKUP|_FEE|_CURRENCY|LOCALE|SLUG|ZIP")


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    """밖으로 나가는 길을 전부 막는다 — 소켓, 직결 요청. 릴레이 봉투는 테스트마다 목이 받는다."""
    def _blocked(*_a, **_k):
        raise OSError("network blocked in test")
    monkeypatch.setattr(socket.socket, "connect", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.setattr(socket, "getaddrinfo", _blocked)
    monkeypatch.setattr(relay.requests, "request", lambda *a, **k: pytest.fail("direct request — relay skipped"))
    monkeypatch.setattr(relay.requests, "post", lambda *a, **k: pytest.fail("unexpected relay call"))
    monkeypatch.setattr(relay, "_RELAY_IP_CACHE", {"ip": None})


@pytest.fixture
def store(monkeypatch, tmp_path):
    """파일 자격 저장소(임시 폴더) + **오너 서버 환경** — 네이버 전용 릴레이·오너 커머스 키·오너 주소·전화."""
    from src.seller_console import market_credentials as mc
    for k in list(os.environ):
        if k.startswith(mc.MARKET_ENV_PREFIXES) or k.startswith("MARKET_"):
            monkeypatch.delenv(k, raising=False)
    for k in ("DATABASE_URL", "ADMIN_EMAILS", "ADMIN_USER_IDS", "FAMILY_EMAILS", "MARKET_CRED_ENC_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(mc, "_DATA_DIR", str(tmp_path), raising=False)
    monkeypatch.setenv("SECRET_KEY", "unit-test-secret")
    for k, v in {"NAVER_API_RELAY_URL": RELAY_URL, "NAVER_API_RELAY_KEY": RELAY_KEY, "NAVER_IMAGE_UPLOAD": "0",
                 "NAVER_COMMERCE_CLIENT_ID": "owner-id", "NAVER_COMMERCE_CLIENT_SECRET": "owner-sec",
                 SHIP: "owner-111", RET: "owner-222", "NAVER_AS_PHONE": "02-000-0000",
                 "NAVER_CHEZGOGA_CLIENT_ID": "owner-cz", "NAVER_CHEZGOGA_CLIENT_SECRET": "owner-cz-sec"}.items():
        monkeypatch.setenv(k, v)
    from src.seller_console.market_adapters import smartstore_adapter as sa
    monkeypatch.setattr(sa, "_naver_signature", lambda *a: "sig")
    # 설정 저장소는 DB 없이 메모리 — 진짜 저장·읽기를 그대로 탄다(읽는 쪽을 목으로 바꾸면 범위가 어긋나도 안 보인다)
    from src.db import image_translate_queue_pg as st
    monkeypatch.setattr(st, "_MEM_STATE", {})
    mc._shared_cache.clear()
    with patch.object(mc, "_pg_links", return_value=None):
        yield mc
    mc._shared_cache.clear()


def _relay_stub(monkeypatch):
    """릴레이 목 — 봉투를 모으고 네이버 답(토큰·등록)을 돌려준다. `[{relay_url, relay_key, method, url, body, redirects}]`."""
    calls = []

    class _R:
        status_code = 200

        def __init__(self, body):
            self._b = body

        def json(self):
            return {"status": 200, "content_type": "application/json",
                    "body_b64": base64.b64encode(json.dumps(self._b).encode()).decode()}

    def post(url, **kw):
        env = kw["json"]
        assert "X-KGP-Relay-Key" not in env["headers"]                       # 릴레이 키는 봉투 헤더에만(마켓 원 요청엔 안 싣는다)
        calls.append({"relay_url": url, "relay_key": kw["headers"].get("X-KGP-Relay-Key"), "method": env["method"],
                      "url": env["url"], "body": base64.b64decode(env["body_b64"]).decode("utf-8"),
                      "redirects": kw.get("allow_redirects")})
        if "oauth2/token" in env["url"]:
            return _R({"access_token": "tok", "expires_in": 3600})
        if env["url"].endswith("/v2/products"):
            return _R({"originProductNo": 1, "smartstoreChannelProductNo": 2})
        return _R({})

    monkeypatch.setattr(relay.requests, "post", post)
    return calls


def _wire(calls):
    """봉투에서 「어느 릴레이로 · 어떤 키로 · 어떤 요청을」만 — 내용(몸통)은 뺀 길 모양."""
    return [(c["relay_url"], c["relay_key"], c["method"], c["url"], c["redirects"])
            for c in calls if "oauth2/token" in c["url"] or c["url"].endswith("/v2/products")]


# ── (나) 허용 목록: 이름 하나에 이유 한 줄, 자격은 없다 ───────────────────────────

def test_every_allow_listed_name_has_a_one_line_reason_and_is_not_a_credential(store):
    fields = {f["env"] for fs in store.MARKET_CRED_FIELDS.values() for f in fs}
    fields |= set(store._GLOBAL_ENV_NAME.values())
    assert store.SERVER_SETTING_ENVS, "허용 목록이 비었다"
    for name, why in store.SERVER_SETTING_ENVS.items():
        assert name.startswith(store.MARKET_ENV_PREFIXES) and not name.startswith(store._MARKET_ENV_KEEP), name
        assert isinstance(why, str) and len(why.strip()) >= 8 and "\n" not in why, name
        assert name not in fields, f"{name} — 「마켓 연결」 칸(셀러 자기 값)은 허용 목록에 올리지 않는다"
        assert not name.startswith(_OWNER_ACCOUNT), f"{name} — 오너 계정 접두"
        assert not _BUSINESS_PART.search(name), f"{name} — 셀러마다 달라야 하는 값으로 보인다"
        if name not in store.SERVER_ONLY_SECRET_ENVS:
            assert not _CREDENTIAL_PART.search(name), f"{name} — 자격·신원으로 보인다"
        assert not store._is_market_env(name)
    # 값이 비밀인 이름은 릴레이 공유 키 하나뿐이고(늘리려면 이 테스트를 고쳐야 한다), 짝인 주소와 함께 올라 있다
    assert store.SERVER_ONLY_SECRET_ENVS == {"NAVER_API_RELAY_KEY"}
    assert store.SERVER_ONLY_SECRET_ENVS <= set(store.SERVER_SETTING_ENVS) and "NAVER_API_RELAY_URL" in store.SERVER_SETTING_ENVS
    for name in MUST_STAY_HIDDEN:
        assert name not in store.SERVER_SETTING_ENVS and store._is_market_env(name), name


def test_isolated_seller_reads_server_settings_but_not_credentials_or_owner_business_values(store, monkeypatch):
    for name in store.SERVER_SETTING_ENVS:
        monkeypatch.setenv(name, "srv:" + name)
    for name in MUST_STAY_HIDDEN:
        monkeypatch.setenv(name, "owner:" + name)
    with store.isolated_market_env({}):
        assert store.isolation_active()
        seen = dict(os.environ)                                              # 훑어도 같은 답
        for name in store.SERVER_SETTING_ENVS:
            assert os.getenv(name) == "srv:" + name and os.environ[name] == "srv:" + name and name in os.environ
            assert seen[name] == "srv:" + name
        for name in MUST_STAY_HIDDEN:
            assert os.getenv(name) is None and name not in os.environ and name not in seen, name
        assert not [v for v in seen.values() if str(v).startswith("owner:")]
    for name in MUST_STAY_HIDDEN:                                            # 격리 밖(오너·서버 자신)은 그대로
        assert os.getenv(name) == "owner:" + name


def test_seller_values_cannot_replace_a_server_setting(store):
    """셀러가 무엇을 넣든 릴레이 주소·키는 서버 값이다 — 남의 요청을 자기 서버로 돌리거나 키를 바꿔 끼울 수 없다."""
    with store.isolated_market_env({"NAVER_API_RELAY_URL": "https://evil.example.invalid/x", "NAVER_API_RELAY_KEY": "mine",
                                    "NAVER_COMMERCE_API_BASE": "https://evil.example.invalid"}):
        assert relay._naver_endpoint() == (RELAY_URL, RELAY_KEY)
        assert os.getenv("NAVER_COMMERCE_API_BASE") is None                  # 서버에 없으면 없음(코드 기본 주소)
    with pytest.raises(ValueError):
        store.save("plain-x", "smartstore", {"NAVER_API_RELAY_URL": "https://evil.example.invalid/x"})


def test_relay_route_is_the_same_for_owner_and_isolated_seller(store):
    owner = (relay._naver_endpoint(), relay.route_for("smartstore", NAVER + "/v2/products"), relay.relay_outbound_ip("smartstore"))
    with store.isolated_market_env({}):
        mine = (relay._naver_endpoint(), relay.route_for("smartstore", NAVER + "/v2/products"), relay.relay_outbound_ip("smartstore"))
    assert owner == mine and owner[0] == (RELAY_URL, RELAY_KEY)
    assert owner[1]["via"] == "relay" and owner[2] == "192.0.2.9"
    assert RELAY_KEY not in json.dumps(owner[1], ensure_ascii=False, default=str)   # 길 안내(화면용)에 키는 없다


# ── 통째 등록: 남의 셀러도 오너와 같은 릴레이 길로 ─────────────────────────────

def test_isolated_seller_upload_goes_through_the_relay_exactly_like_the_owners(store, monkeypatch):
    from urllib.parse import parse_qs
    from src.uploaders import naver_as, naver_categories

    # 카테고리 갱신 스레드의 별도 오너 인증이 상품 등록 릴레이 기록에 섞이지 않게 한다.
    tree = naver_categories._pack([{"id": PRODUCT["category_id"], "name": "머그컵", "last": True}])
    monkeypatch.setattr(naver_categories, "_MEM", {"data": tree})
    calls = _relay_stub(monkeypatch)
    up = NaverSmartStoreUploader()
    res = up.upload_product(dict(PRODUCT))
    assert res.get("success"), res
    owner = list(calls)
    owner_body = json.loads([c for c in owner if c["url"].endswith("/v2/products")][0]["body"])
    claim = owner_body["originProduct"]["deliveryInfo"]["claimDeliveryInfo"]
    assert (claim["shippingAddressId"], claim["returnAddressId"]) == ("owner-111", "owner-222")   # 오너는 서버 값 그대로
    assert owner_body["originProduct"]["detailAttribute"]["afterServiceInfo"]["afterServiceTelephoneNumber"] == "02-000-0000"

    calls.clear()
    store.save("plain-1", "smartstore", {**MY_KEYS, **MY_ADDR})
    naver_as.save({"default": "010-1234-5678"}, seller_id="plain-1", shared=False)   # 그 셀러가 연동 화면에 넣은 A/S 전화
    with store.seller_market_env("plain-1", ["smartstore"]):
        assert store.isolation_active() and NaverSmartStoreUploader.address_missing() == []
        mine_up = NaverSmartStoreUploader()
        assert (mine_up.client_id, mine_up.ship_address_id, mine_up.return_address_id) == ("my-id", "901", "902")
        res2 = mine_up.upload_product(dict(PRODUCT))
    assert res2.get("success"), res2
    mine = list(calls)

    # 같은 길: 같은 릴레이 주소·같은 릴레이 키·같은 네이버 주소·같은 방식(토큰 → 등록), 직결 0(자동 픽스처가 막는다)
    #   (토큰을 몇 번 받는지는 프로세스 안 토큰 캐시에 달려 있어 견주지 않는다 — 어느 길로 나갔는지를 견준다.)
    token_leg = (RELAY_URL, RELAY_KEY, "POST", NAVER + "/v1/oauth2/token", False)
    create_leg = (RELAY_URL, RELAY_KEY, "POST", NAVER + "/v2/products", False)
    for legs in (_wire(owner), _wire(mine)):
        assert set(legs) == {token_leg, create_leg} and legs[0] == token_leg and legs[-1] == create_leg
        assert legs.count(create_leg) == 1
    assert {(c["relay_url"], c["relay_key"]) for c in owner + mine} == {(RELAY_URL, RELAY_KEY)}   # 다른 호출도 전부 같은 릴레이
    tokens = [parse_qs(c["body"]) for c in mine if "oauth2/token" in c["url"]]
    assert tokens and all(token.get("client_id") == ["my-id"] for token in tokens)
    body = json.loads([c for c in mine if c["url"].endswith("/v2/products")][0]["body"])
    claim = body["originProduct"]["deliveryInfo"]["claimDeliveryInfo"]
    assert (claim["shippingAddressId"], claim["returnAddressId"]) == (901, 902)
    assert body["originProduct"]["detailAttribute"]["afterServiceInfo"]["afterServiceTelephoneNumber"] == "010-1234-5678"
    sent = json.dumps([c["body"] for c in mine], ensure_ascii=False)
    assert "owner-" not in sent and "02-000-0000" not in sent and RELAY_KEY not in sent
    assert RELAY_KEY not in json.dumps([res, res2], ensure_ascii=False, default=str)

    # 몸통은 셀러 값이 들어가는 자리(주소 둘·A/S 전화)만 다르다 — 나머지는 오너가 검증한 모양 그대로
    for b in (owner_body, body):
        b["originProduct"]["deliveryInfo"]["claimDeliveryInfo"].update(shippingAddressId=0, returnAddressId=0)
        b["originProduct"]["detailAttribute"]["afterServiceInfo"]["afterServiceTelephoneNumber"] = ""
    assert json.dumps(body, ensure_ascii=False, sort_keys=True).replace("010-1234-5678", "") == \
        json.dumps(owner_body, ensure_ascii=False, sort_keys=True).replace("02-000-0000", "")


# ── (다) 스마트스토어 출고지·반품지: 셀러에게 묻고, 비면 보류 ──────────────────────

@pytest.mark.parametrize("saved_addr", [{}, {SHIP: "901"}, {RET: "902"}])
def test_isolated_seller_without_addresses_is_held_before_anything_is_sent(store, monkeypatch, saved_addr):
    calls = _relay_stub(monkeypatch)
    store.save("plain-2", "smartstore", {**MY_KEYS, **saved_addr})
    with store.seller_market_env("plain-2", ["smartstore"]):
        assert NaverSmartStoreUploader.address_missing() == [e for e in (SHIP, RET) if e not in saved_addr]
        up = NaverSmartStoreUploader()
        assert (up.ship_address_id, up.return_address_id) == (saved_addr.get(SHIP, ""), saved_addr.get(RET, ""))
        res = up.upload_product(dict(PRODUCT))
        # 오너 스토어 이름을 넘겨도(오너 스토어 키는 격리로 안 보인다) 오너 스토어의 실증 주소로 내려가지 않는다
        cz = NaverSmartStoreUploader(account="chezgoga")
        assert (cz.ship_address_id, cz.return_address_id) == (saved_addr.get(SHIP, ""), saved_addr.get(RET, ""))
        assert cz.client_id == "" and cz.address_hold() == res["error"]
    assert res["success"] is False and res["held"] is True and calls == []
    assert res["reason_code"] == "smartstore_address_missing" and res["action_url"] == CONNECT
    assert "출고지 주소록 번호" in res["error"] and "마켓 연결" in res["error"] and "NAVER_" not in res["error"]
    assert "owner-" not in json.dumps(res, ensure_ascii=False) and "107519271" not in json.dumps(res, ensure_ascii=False)


def test_prevalidation_holds_with_reason_and_connect_link(store, monkeypatch):
    from src.seller_console import upload_dispatcher as ud
    monkeypatch.setattr(ud, "smartstore_approved", lambda *a, **k: True)     # 토큰 실측은 이 테스트의 관심사가 아니다
    item = {"title": "테스트 상품 머그컵", "price": 30000, "images": ["/seller/static/icon-512.png"]}
    store.save("plain-3", "smartstore", dict(MY_KEYS))
    with store.seller_market_env("plain-3", ["smartstore"]):
        res = ud.UploadDispatcher().prevalidate(dict(item), ["smartstore"])[0]
    assert res.ok is False and res.hold is True and res.error_code == "smartstore_address_missing", res
    assert res.action_url == CONNECT and "출고지" in res.message and "NAVER_" not in res.message
    assert res.missing_envs == [SHIP, RET]


def test_owner_and_shared_are_unchanged(store, monkeypatch):
    """오너·공유: 연동 화면에 새 칸이 없고, 주소는 서버 값·스토어 실증값 그대로이며, 새 보류는 걸리지 않는다."""
    from src.auth.identity import OWNER_USER_ID
    for sid in ("", "default", OWNER_USER_ID):
        envs = [f["env"] for f in store.status(sid, "smartstore")["fields"]]
        assert envs == ["NAVER_CLIENT_ID", "NAVER_CLIENT_SECRET", "NAVER_CHANNEL_ID"]
    assert not store.isolation_active() and NaverSmartStoreUploader.address_missing() == []
    assert NaverSmartStoreUploader().ship_address_id == "owner-111"
    monkeypatch.delenv(SHIP)
    monkeypatch.delenv(RET)
    cz = NaverSmartStoreUploader(account="chezgoga")
    assert (cz.ship_address_id, cz.return_address_id) == ("107519271", "107519270")          # 스토어 실증값
    bare = NaverSmartStoreUploader()                                         # 주소가 없어도 오너 쪽은 예전처럼 새 보류 없이 간다
    assert (bare.ship_address_id, bare.return_address_id) == ("", "") and bare.address_hold() == ""
    assert NaverSmartStoreUploader.address_missing() == []


# ── 연동 화면: 새 칸이 보이고 저장되며, 릴레이 키는 어디에도 없다 ────────────────────

@pytest.fixture
def client(store, monkeypatch):
    from src.order_webhook import app
    from src.seller_console import views
    app.config["TESTING"] = True
    monkeypatch.setattr(views, "_AUTH_ENABLED", True)
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = "u_launch_settings"
        s["user_email"] = "launch-settings@example.invalid"
    return c


def test_connect_form_asks_for_addresses_and_never_shows_the_relay_secret(client, store):
    page = client.get("/seller/markets/connect")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert f'name="{SHIP}"' in html and f'name="{RET}"' in html and "출고지 주소록 번호" in html
    assert "owner-" not in html and "02-000-0000" not in html               # 오너 서버 값은 남의 화면에 없다

    r = client.post(CONNECT, json={"values": {**MY_KEYS, SHIP: " 901 ", RET: "902"}})
    assert r.status_code == 200 and r.get_json()["ok"] is True, r.get_data(as_text=True)
    got = {f["env"]: f for f in r.get_json()["status"]["fields"]}
    assert got[SHIP]["display"] == "901" and got[RET]["display"] == "902" and not got[SHIP]["from_global"]
    assert store.get("u_launch_settings", "smartstore")[SHIP] == "901"
    again = client.get("/seller/markets/connect").get_data(as_text=True)
    assert 'value="901"' in again and 'value="902"' in again

    client.set_cookie("kgp_lang", "en")
    en = client.get("/seller/markets/connect").get_data(as_text=True)
    assert "Ship-from address book number" in en and "Return and exchange address book number" in en
    assert "출고지 주소록 번호" not in en and "반품·교환지 주소록 번호" not in en

    # 릴레이 공유 키: 서버 코드는 읽지만(위 등록 테스트) 화면·응답에는 한 글자도 없다. 릴레이 주소도 싣지 않는다.
    client.set_cookie("kgp_lang", "ko")
    seen = [html, again, en, r.get_data(as_text=True)]
    for path in ("/seller/markets", "/seller/markets/connect/smartstore", "/seller/markets/connect/coupang",
                 "/seller/markets/integration-diagnostics", "/seller/diagnostics", "/seller/"):
        resp = client.get(path)
        assert resp.status_code < 500, (path, resp.status_code)
        seen.append(resp.get_data(as_text=True) + json.dumps(dict(resp.headers), ensure_ascii=False))
    blob = "\n".join(seen)
    assert RELAY_KEY not in blob and RELAY_URL not in blob and "NAVER_API_RELAY_KEY" not in blob
    assert RELAY_KEY not in json.dumps(store.all_status("u_launch_settings"), ensure_ascii=False)


def test_relay_failure_text_does_not_carry_the_secret(store, monkeypatch):
    """릴레이가 죽거나 거절해도 오류 문장(셀러 화면에 그대로 나간다)에 릴레이 키·주소가 없다."""
    class _Bad:
        status_code = 200

        def json(self):
            return {"error": f"denied key={RELAY_KEY} at {RELAY_URL}"}

    def _boom(*a, **k):
        raise relay.requests.exceptions.ConnectionError(f"cannot reach {RELAY_URL} with {RELAY_KEY}")

    for stub in (lambda *a, **k: _Bad(), _boom):
        monkeypatch.setattr(relay.requests, "post", stub)
        with store.isolated_market_env({"NAVER_COMMERCE_CLIENT_ID": "my-id", "NAVER_COMMERCE_CLIENT_SECRET": "my-sec", **MY_ADDR}):
            up = NaverSmartStoreUploader()
            res = up.upload_product(dict(PRODUCT))
            text = json.dumps(res, ensure_ascii=False, default=str) + str(up.token_error)
        assert res.get("success") is not True
        assert RELAY_KEY not in text and RELAY_URL not in text, text


# ── 셀러별 설정(A/S 전화·고시 기본값): 저장한 범위를 읽는다 — 진짜 저장 길로 ───────────────

AS_SAVE = "/seller/markets/naver-as"
PLANTED = "010-0000-9999"                                   # `default` 한 벌에 남아 있던 번호(단일 사용자 시절 — 오너 것일 수 있다)


def _as_phone_sent(calls):
    body = json.loads([c for c in calls if c["url"].endswith("/v2/products")][-1]["body"])
    op = body["originProduct"]
    return op["detailAttribute"]["afterServiceInfo"]["afterServiceTelephoneNumber"], json.dumps(body, ensure_ascii=False)


def test_seller_as_phone_saved_on_the_connect_page_is_shown_and_used(client, store, monkeypatch):
    """화면에서 저장한 A/S 전화가 화면에 다시 보이고, 그 셀러의 등록(요청 안 · 요청 밖 잡)에 실린다."""
    from src.seller_console import upload_dispatcher as ud
    from src.uploaders import naver_as
    me, phone = "u_launch_settings", "031-555-0101"
    store.save(me, "smartstore", {**MY_KEYS, **MY_ADDR})
    monkeypatch.setattr(ud, "smartstore_approved", lambda *a, **k: True)
    item = {"title": "테스트 상품 머그컵", "price": 30000, "images": ["/seller/static/icon-512.png"]}
    with store.seller_market_env(me, ["smartstore"]):                        # 저장 전: A/S 전화가 없어 보류된다
        before = ud.UploadDispatcher().prevalidate(dict(item), ["smartstore"])[0]
    assert before.hold is True and "A/S" in before.message and before.action_url == CONNECT + "#naver-as"

    r = client.post(AS_SAVE, json={"values": {"default": phone}})
    assert r.status_code == 200 and r.get_json()["ok"] is True, r.get_data(as_text=True)
    assert [(x["account"], x["value"]) for x in r.get_json()["rows"]] == [("default", phone)]
    assert f'value="{phone}"' in client.get(CONNECT).get_data(as_text=True)
    assert naver_as.get_all(me, False) == {"default": phone}

    calls = _relay_stub(monkeypatch)
    for ctx in (store.seller_market_env(me, ["smartstore"]), store.job_market_env(me)):
        with ctx:
            assert NaverSmartStoreUploader().as_phone() == phone
            after = ud.UploadDispatcher().prevalidate(dict(item), ["smartstore"])[0]
            assert "A/S" not in (after.message or ""), after
            assert NaverSmartStoreUploader().upload_product(dict(PRODUCT)).get("success")
        sent, _body = _as_phone_sent(calls)
        assert sent == phone
    with client:                                                             # 그 셀러의 요청 안(자격 컨텍스트 밖)에서도 자기 번호
        client.get("/seller/markets")
        assert NaverSmartStoreUploader().as_phone() == phone


def test_one_sellers_listing_never_carries_a_number_from_the_unscoped_record(store, monkeypatch):
    """`naver_as:default`·`naver_notice:default`에 무엇이 남아 있든 다른 셀러 등록에는 실리지 않는다."""
    from src.auth.identity import OWNER_USER_ID
    from src.db import image_translate_queue_pg as st
    from src.uploaders import naver_as, naver_notice
    st.state_set("naver_as:default", {"default": PLANTED})
    st.state_set("naver_notice:default", {"manufacturer": "OWNER-TRADE-NAME"})
    for sid in ("u_a", "u_b"):
        store.save(sid, "smartstore", {**MY_KEYS, **MY_ADDR})
    naver_as.save({"default": "070-1111-2222"}, seller_id="u_a", shared=False)
    naver_notice.save_settings("u_a", {"manufacturer": "A-MAKER"}, shared=False)
    calls = _relay_stub(monkeypatch)

    with store.job_market_env("u_a"):
        assert NaverSmartStoreUploader().as_phone() == "070-1111-2222"
        assert naver_notice.get_settings()["manufacturer"] == "A-MAKER"
        assert NaverSmartStoreUploader().upload_product(dict(PRODUCT)).get("success")
    sent, body = _as_phone_sent(calls)
    assert sent == "070-1111-2222" and PLANTED not in body and "OWNER-TRADE-NAME" not in body

    with store.job_market_env("u_b"):                                        # 자기 번호가 없는 셀러 — 남의 번호 대신 「없음」
        assert NaverSmartStoreUploader().as_phone() == ""
        assert naver_notice.get_settings()["manufacturer"] == naver_notice.DEFAULTS["manufacturer"]
        notice = json.dumps(naver_notice.build(dict(PRODUCT), as_phone=NaverSmartStoreUploader().as_phone()), ensure_ascii=False)
    assert PLANTED not in notice and "070-1111-2222" not in notice and "OWNER-TRADE-NAME" not in notice
    with store.isolated_market_env({}):                                      # 격리 중인데 주인을 모르는 컨텍스트도 닫는다
        assert naver_as.saved() == ""

    # 오너·서버 자신은 예전 그대로 — 주인 없는 컨텍스트와 오너 잡은 `default` 한 벌을 읽는다
    assert naver_as.saved() == PLANTED
    assert naver_notice.get_settings()["manufacturer"] == "OWNER-TRADE-NAME"
    with store.job_market_env(OWNER_USER_ID), store.seller_market_env(OWNER_USER_ID, ["smartstore"]):
        assert not store.isolation_active() and naver_as.saved() == PLANTED


# ── 새 칸의 값 모양: 마켓에 그대로 나가는 값이라 저장할 때 본다 ──────────────────────

@pytest.mark.parametrize("env,bad", [(SHIP, "abc-주소"), (SHIP, "<script>alert(1)</script>"), (SHIP, "9" * 400), (RET, "-5")])
def test_address_book_number_takes_digits_only(client, store, env, bad):
    ok = {**MY_KEYS, **MY_ADDR}
    r = client.post(CONNECT, json={"values": {**ok, env: bad}})
    assert r.status_code == 400 and r.get_json()["ok"] is False, r.get_data(as_text=True)
    assert "숫자만" in r.get_json()["error"] and "NAVER_" not in r.get_json()["error"]
    assert store.get("u_launch_settings", "smartstore") == {}                 # 틀린 값이 섞이면 아무것도 저장하지 않는다
    assert client.post(CONNECT, json={"values": ok}).get_json()["ok"] is True

    client.set_cookie("kgp_lang", "en")
    en = client.post(CONNECT, json={"values": {env: bad}}, headers={"Referer": "http://localhost/seller/markets/connect"}).get_json()
    assert en["ok"] is False and "takes digits only" in en["error"] and not re.search(r"[가-힣]", en["error"]), en


@pytest.mark.parametrize("bad,word", [("가" * 600, "50자 이내"), ("<b>별</b><img src=x onerror=alert(1)>", "꺾쇠"),
                                      ("고가네", "내 상호"), (" 우주 대행 ", "내 상호")])
def test_importer_name_is_short_plain_text_and_not_the_owners(client, store, bad, word):
    url = "/seller/markets/connect/coupang"
    r = client.post(url, json={"values": {"COUPANG_IMPORTER_NAME": bad}})
    assert r.status_code == 400 and word in r.get_json()["error"], r.get_data(as_text=True)
    assert "COUPANG_IMPORTER_NAME" not in store.get("u_launch_settings", "coupang")
    assert client.post(url, json={"values": {"COUPANG_IMPORTER_NAME": "별빛상사 (주)"}}).get_json()["ok"] is True
    assert store.get("u_launch_settings", "coupang")["COUPANG_IMPORTER_NAME"] == "별빛상사 (주)"
    # 오너·공유는 새 검사에 걸리지 않는다(자기 상호를 그대로 쓴다)
    assert store.save("", "coupang", {"COUPANG_IMPORTER_NAME": "고가네"})["COUPANG_IMPORTER_NAME"] == "고가네"


def test_new_hold_sentences_have_english(store):
    """새 보류 두 문장은 수집 화면(영어)에서 영어로 나간다 — 사전에 통째로 있다."""
    from src.seller_console import i18n, user_messages as um
    for ko in (um.smartstore_address_missing(), um.coupang_importer_missing()):
        en = i18n.lookup(ko, ["manual_collect"])
        assert en and not re.search(r"[가-힣]", en), ko


# ── 오너 자체몰 주소는 다른 셀러의 화면·요청에 없다 ───────────────────────────

def test_owner_shop_address_is_not_shown_or_sent_for_other_sellers(client, store, monkeypatch):
    from src.seller_console import market_guide
    from src.seller_console.market_adapters import woocommerce_adapter as wa
    owner_shop = "kohganemultishop.org"
    for path in ("/seller/markets/connect", "/seller/markets/connect/woocommerce", "/seller/markets/guide"):
        page = client.get(path)
        assert page.status_code == 200 and owner_shop not in page.get_data(as_text=True), path
    with store.isolated_market_env({}):
        assert owner_shop not in wa._request_headers()["User-Agent"] and wa._request_headers()["User-Agent"]
    # 오너·공유·인증 꺼진 화면은 예전 그대로
    assert owner_shop in wa._request_headers()["User-Agent"]
    assert market_guide.guide_map()["woocommerce"]["official_url"].endswith(owner_shop + "/wp-admin")
    assert market_guide.get_guide() is market_guide.MARKET_GUIDE



def test_smartstore_change_requires_confirmation_and_fresh_secret(client, store):
    original = {**MY_KEYS, SHIP: "901", RET: "902", "NAVER_CHANNEL_ID": "31"}
    assert client.post(CONNECT, json={"values": original}).json["ok"]
    changed = {**original, "NAVER_CLIENT_ID": "second", "NAVER_CLIENT_SECRET": "fresh-secret"}
    for extra in ({}, {"replace_store": True}, {"expected_client_id": "my-id"},
                  {"replace_store": True, "expected_client_id": "wrong"}):
        assert client.post(CONNECT, json={"values": changed, **extra}).status_code == 400
    change = dict(expected_client_id="my-id", replace_store=True)
    assert client.post(CONNECT, json={**change, "values": {"NAVER_CLIENT_ID": "second"}}).status_code == 400
    assert store.get("u_launch_settings", "smartstore") == original
    result = client.post(CONNECT, json={**change, "values": changed})
    assert result.json["ok"] and "fresh-secret" not in result.text
    new = {"NAVER_CLIENT_ID": "second", "NAVER_CLIENT_SECRET": "fresh-secret"}
    assert store.get("u_launch_settings", "smartstore") == new
    assert client.post(CONNECT + "/disconnect", json=change).status_code == 409
    assert client.post(CONNECT + "/test", json=change).status_code == 409
    assert client.post(CONNECT + "/test", json={"expected_client_id": "second", "values": {"NAVER_CLIENT_ID": "third"}}).status_code == 400
    # Old tab must not be able to save a stale address or switch the store back.
    for stale in ({SHIP: "901"}, original):
        assert client.post(CONNECT, json={**change, "values": stale}).status_code == 400
    assert store.get("u_launch_settings", "smartstore") == new
    assert client.post(CONNECT, json={"expected_client_id": "second", "values": {SHIP: "123"}}).json["ok"]
    assert store.get("u_launch_settings", "smartstore") == {**new, SHIP: "123"}


def test_stale_smartstore_lookup_never_calls_market(client, store, monkeypatch):
    from src.uploaders.naver_uploader import NaverSmartStoreUploader
    calls = []
    def read(self, method, path):
        calls.append((method, self.client_id))
        return {"addressBooks": [{"addressBookNo": 33, "addressType": "RELEASE"}]}
    monkeypatch.setattr(NaverSmartStoreUploader, "_api_request", read)
    assert client.post(CONNECT, json={"values": MY_KEYS}).json["ok"]
    stale = client.post(CONNECT + "/lookup", json={"expected_client_id": "other"})
    assert stale.status_code == 409 and not calls and "my-id" not in stale.text
    fresh = client.post(CONNECT + "/lookup", json={"expected_client_id": "my-id"})
    assert fresh.json["ship"] == "33" and calls == [("GET", "my-id")]


def test_smartstore_diagnostic_uses_only_new_store_keys(client, store, monkeypatch):
    from src.seller_console import market_integration_diagnostics as diag
    original = {**MY_KEYS, SHIP: "901", RET: "902", "NAVER_CHANNEL_ID": "31"}
    assert client.post(CONNECT, json={"values": original}).json["ok"]
    seen = []

    def inspect_env(market):
        seen.append([os.getenv(k) for k in ("NAVER_COMMERCE_CLIENT_ID", "NAVER_COMMERCE_CLIENT_SECRET",
                                            "NAVER_CHANNEL_ID", SHIP, RET)])
        return {"ok": True}

    monkeypatch.setattr(diag, "run_market_diagnostic", inspect_env)
    changed = {**original, "NAVER_CLIENT_ID": "second", "NAVER_CLIENT_SECRET": "fresh-secret"}
    body = {"expected_client_id": "my-id", "values": changed}
    assert client.post(CONNECT + "/test", json=body).json["ok"]
    assert seen == [["second", "fresh-secret", None, None, None]]
    assert store.get("u_launch_settings", "smartstore") == original
    assert client.post(CONNECT + "/disconnect", json={"expected_client_id": "my-id"}).json["removed"]


def test_switch_during_order_import_discards_old_results(client, store, monkeypatch):
    from src.db import image_translate_queue_pg as state
    from src.seller_console.orders import sync_service as sync
    from src.seller_console.orders.scope import OrderViewer
    from src.seller_console.market_adapters.smartstore_adapter import SmartStoreAdapter
    from tests.test_seller_own_orders import _order

    monkeypatch.setattr(state, "_enabled", lambda: False)
    owner = "u_launch_settings"
    key = sync._sync_key(owner)
    assert client.post(CONNECT, json={"values": MY_KEYS}).json["ok"]
    state.state_set(key, {"auto": True, "bad": {"smartstore": "before"}})
    claim = sync._claim_own_sync(owner)
    assert claim
    body = {"expected_client_id": "my-id", "values": {SHIP: "123"}}
    assert client.post(CONNECT, json=body).json["ok"]
    assert sync._claim_current(owner, claim)
    change = {**body, "replace_store": True, "values": {"NAVER_CLIENT_ID": "next"}}
    assert client.post(CONNECT, json=change).status_code == 400
    assert state.state_get(key)["auto"] and sync._claim_current(owner, claim)

    def switch(self, **kwargs):
        assert self.order_store.client_id == "my-id"
        change["values"]["NAVER_CLIENT_SECRET"] = "next-secret"
        assert client.post(CONNECT, json=change).json["ok"]
        return [_order("2026122500001", "smartstore")]

    monkeypatch.setattr(SmartStoreAdapter, "fetch_orders_unified", switch)
    service = sync.OrderSyncService(viewer=OrderViewer(shared=False, ids=frozenset({owner}), owner=owner))
    monkeypatch.setattr(service.sheets, "bulk_upsert", lambda *a, **k: pytest.fail("old order saved"))
    with state.read_scope():
        result = service.sync_one("smartstore", claim=claim)
    assert result["error"] == sync._SYNC_STOPPED
    sync.record_sync({"smartstore": {"status": "ok"}}, owner, claim=claim)
    info = state.state_get(key)
    assert info["auto"] is False and not info["bad"] and "active_sync" not in info
    assert store.get(owner, "smartstore") == change["values"]


CP_CONNECT = "/seller/markets/connect/coupang"
CP_ORIGINAL = {"COUPANG_VENDOR_ID": "A100", "COUPANG_ACCESS_KEY": "old-access",
               "COUPANG_SECRET_KEY": "old-secret", "COUPANG_RETURN_CENTER_CODE": "123",
               "COUPANG_VENDOR_USER_ID": "wing-old", "COUPANG_IMPORTER_NAME": "테스트상사",
               "COUPANG_INVOICE_DOCUMENT_URL": "https://example.org/old.pdf"}
CP_NEXT = {"COUPANG_VENDOR_ID": "A200", "COUPANG_ACCESS_KEY": "new-access", "COUPANG_SECRET_KEY": "new-secret"}


def test_coupang_vendor_switch_replaces_profile_and_stops_old_sync(client, store, monkeypatch):
    from src.db import image_translate_queue_pg as state
    from src.seller_console.orders import sync_service as sync
    from src.seller_console import market_integration_diagnostics as diag, coupang_shipping_lookup as lookup
    monkeypatch.setattr(state, "_enabled", lambda: False)
    owner = "u_launch_settings"
    assert client.post(CP_CONNECT, json={"values": CP_ORIGINAL}).json["ok"]
    key = sync._sync_key(owner)
    state.state_set(key, {"auto": True, "active_sync": "old"})
    body = {"values": {**CP_ORIGINAL, **CP_NEXT}, "expected_client_id": "A100"}
    assert client.post(CP_CONNECT, json=body).status_code == 400
    body["replace_store"] = True
    for field in ("COUPANG_ACCESS_KEY", "COUPANG_SECRET_KEY"):
        partial = {**body, "values": {**CP_NEXT, field: ""}}
        for suffix in ("", "/test"):
            assert client.post(CP_CONNECT + suffix, json=partial).status_code == 400
    assert state.state_get(key)["auto"]
    seen = []
    monkeypatch.setattr(diag, "run_market_diagnostic", lambda market: seen.append(
        {k: os.getenv(k) for k in CP_ORIGINAL if os.getenv(k)}) or {"ok": True})
    assert client.post(CP_CONNECT + "/test", json=body).json["ok"]
    assert seen == [CP_NEXT]
    assert store.get(owner, "coupang") == CP_ORIGINAL
    assert client.post(CP_CONNECT, json=body).json["ok"]
    assert state.state_get(key) == {"auto": False, "bad": {}}
    monkeypatch.setattr(lookup, "_fetch_one", lambda *a, **kw: pytest.fail("stale lookup sent"))
    for path, code in (("", 400), ("/disconnect", 409), ("/test", 409), ("/lookup", 409)):
        assert client.post(CP_CONNECT + path, json=body).status_code == code
    assert store.get(owner, "coupang") == CP_NEXT


def test_coupang_invoice_never_attaches_to_replacement(client, store, monkeypatch):
    from src.seller_console import coupang_invoice as invoice
    from src.db import image_translate_queue_pg as state
    monkeypatch.setattr(state, "_enabled", lambda: False)
    import io
    assert client.post(CP_CONNECT, json={"values": CP_ORIGINAL}).json["ok"]
    calls = []

    def switch(*args):
        calls.append(True)
        store.save("u_launch_settings", "coupang", CP_NEXT, expected_client_id="A100", replace_store=True)
        return {"ok": True, "secure_url": "https://example.org/late.pdf"}

    monkeypatch.setattr(invoice, "upload_invoice", switch)
    for _ in range(2):
        result = client.post(CP_CONNECT + "/invoice", data={"expected_client_id": "A100",
                                                           "file": (io.BytesIO(b"test"), "invoice.pdf")})
        assert result.json["ok"] is False
    assert len(calls) == 1
    assert store.get("u_launch_settings", "coupang") == CP_NEXT


def test_old_tab_without_store_identity_cannot_act_on_connected_store(client, store, monkeypatch):
    from src.seller_console import coupang_invoice, coupang_shipping_lookup
    import io

    def unexpected(*a, **kw):
        pytest.fail("old tab triggered an external request")

    from src.seller_console import market_integration_diagnostics as diag
    monkeypatch.setattr(diag, "run_market_diagnostic", unexpected)
    monkeypatch.setattr(coupang_invoice, "upload_invoice", unexpected)
    monkeypatch.setattr(coupang_shipping_lookup, "_fetch_one", unexpected)
    for route, values in ((CP_CONNECT, CP_ORIGINAL), (CONNECT, MY_KEYS)):
        assert client.post(route, json={"values": values}).json["ok"]
        for body in ({}, {"expected_client_id": None}, {"expected_client_id": ""}):
            field = SHIP if route == CONNECT else "COUPANG_RETURN_CENTER_CODE"
            update = {**body, "values": {field: "4820"}}
            assert client.post(route, json=update).status_code == 400
            assert client.post(route + "/test", json=update).status_code == 409
            for action in ("/disconnect", "/lookup"):
                assert client.post(route + action, json=body).status_code == 409
        assert store.get("u_launch_settings", route.split("/")[-1]) == values
    result = client.post(CP_CONNECT + "/invoice", data={"file": (io.BytesIO(b"test"), "invoice.pdf")})
    assert result.json["ok"] is False


@pytest.mark.parametrize("route, keys, identity", [(CP_CONNECT, CP_ORIGINAL, "A100"), (CONNECT, MY_KEYS, "my-id")])
def test_disconnect_requires_sync_pause(client, store, monkeypatch, route, keys, identity):
    from src.db import image_translate_queue_pg as state
    from src.seller_console.orders import sync_service as sync
    monkeypatch.setattr(state, "_enabled", lambda: False)
    owner = "u_launch_settings"
    market = route.split("/")[-1]
    assert client.post(route, json={"values": keys}).json["ok"]
    key = sync._sync_key(owner)
    prior = {"auto": True, "active_sync": "pending", "bad": {market: "before"}}
    state.state_set(key, prior)
    path = route + "/disconnect"
    payload = {"expected_client_id": identity}
    calls = []
    real_stop = sync.stop_auto

    def pause(*args, **kwargs):
        calls.append(args[0])
        if len(calls) == 1:
            raise RuntimeError("private-storage-detail")
        real_stop(*args, **kwargs)

    monkeypatch.setattr(sync, "stop_auto", pause)
    assert client.post(path, json={"expected_client_id": "stale"}).status_code == 409
    assert not calls
    with monkeypatch.context() as patch:
        for backend, degraded in (("file", True), ("pg", False)):
            patch.setattr(store, "backend_state", lambda: {"backend": backend, "degraded": degraded})
            assert client.post(path, json=payload).status_code == 503
            assert store.get(owner, market) == keys and not calls
    failed = client.post(path, json=payload)
    assert failed.status_code == 503 and not failed.json["ok"]
    assert "private-storage-detail" not in failed.text
    assert store.get(owner, market) == keys
    assert state.state_get_fresh(key) == prior
    assert client.post(path, json=payload).json["removed"]
    assert calls == [owner, owner]
    assert store.get(owner, market) == {}
    sync.record_sync({market: {"status": "ok"}}, owner, claim="pending")
    assert state.state_get_fresh(key) == {"auto": False, "bad": {}}
