"""출시 막는 일 3 — 오너·공유가 아닌 셀러의 쿠팡 등록에 **오너 상호**(고가네·우주대행)가 수입자로 실리지 않는다.

예전: `importer_name = env COUPANG_IMPORTER_NAME or 계정 상호 or '고가네'` — 남의 셀러는 격리로 env가 가려져 늘 「고가네」였다.
지금: 격리 중인 셀러는 「마켓 연동 › 쿠팡」에 넣은 자기 상호만. 비면 전송 전에 보류(사유 + 연동 화면 주소). 오너·공유는 그대로.

오너 몸통은 시작 커밋(54237a2d)에서 같은 재료로 뽑아 둔 `fixtures/launch_coupang_owner_body.json`과 글자 그대로 견준다.
전부 오프라인 — 쿠팡 호출은 `_api_request` 목이 받고, 자격 저장소는 임시 폴더 파일이다.
"""
from __future__ import annotations

import json
import os
import re
import socket
from pathlib import Path
from unittest.mock import patch

import pytest

from src.uploaders.coupang_uploader import CoupangUploader

pytestmark = pytest.mark.coupang_precheck          # 깊은 판정(precheck)을 실제로 돈다 — conftest의 「안 쟀다」를 끈다

GOLDEN = Path(__file__).parent / "fixtures" / "launch_coupang_owner_body.json"
CONNECT = "/seller/markets/connect/coupang"
IMPORTER = "COUPANG_IMPORTER_NAME"
NOTICE = "제조자/수입자"

KEYS = {"COUPANG_ACCESS_KEY": "ak", "COUPANG_SECRET_KEY": "sk", "COUPANG_VENDOR_ID": "A0001"}
SHIP = {
    "COUPANG_VENDOR_USER_ID": "wing", "COUPANG_RETURN_CENTER_CODE": "1000",
    "COUPANG_OUTBOUND_SHIPPING_PLACE_CODE": "22796911", "COUPANG_OVERSEAS_OUTBOUND_SHIPPING_PLACE_CODE": "25099966",
    "COUPANG_RETURN_ZIP_CODE": "06236", "COUPANG_RETURN_ADDRESS": "서울특별시 강남구 테헤란로 123",
    "COUPANG_RETURN_CHARGE_NAME": "CS", "COUPANG_COMPANY_CONTACT_NUMBER": "02-123-4567",
}
META = {
    "attributes": [],
    "noticeCategories": [{"noticeCategoryName": "기타 재화", "noticeCategoryDetailNames": [
        {"noticeCategoryDetailName": "품명 및 모델명", "required": "MANDATORY"},
        {"noticeCategoryDetailName": NOTICE, "required": "MANDATORY"},
        {"noticeCategoryDetailName": "수입자", "required": "MANDATORY"},
        {"noticeCategoryDetailName": "제조국(원산지)", "required": "MANDATORY"},
        {"noticeCategoryDetailName": "A/S 책임자와 전화번호", "required": "MANDATORY"}]}],
    "requiredDocumentNames": [],
}
PRODUCT = {"sku": "617129397971", "title": "수행방패 휴대용 방패", "price": 24000,
           "images": ["https://img.example.invalid/1.jpg"], "brand": "TORRAS", "origin": "중국",
           "options": [], "description_html": "<p>상세</p>"}
_ALL = tuple(KEYS) + tuple(SHIP) + (IMPORTER, "COUPANG_DELIVERY_COMPANY_CODE", "COUPANG_IMAGE_SCREEN")


def _stub(up):
    """쿠팡 응답 목 — 메타·출고지 조회에 답하고 POST 몸통을 모은다. 밖으로 나가는 요청 0."""
    posts = []

    def _api(method, path, data=None):
        if method == "POST":
            posts.append(data)
            return {"code": "SUCCESS", "data": 123}
        if "shipping-place/outbound" in path:
            if "placeCodes=" not in path:
                return {"data": []}
            return {"data": [{"outboundShippingPlaceCode": path.split("placeCodes=")[-1], "addressType": "OVERSEA"}]}
        if "category-related-metas" in path:
            return {"data": META}
        return {"code": "SUCCESS", "data": None}

    up._api_request = _api
    up.predict_category = lambda *a, **k: "1001"
    return posts


def owner_bodies(setenv, delenv) -> dict:
    """오너 서버 환경(무접두 = 고가네, 접두 = 계정별)에서 고정 상품 하나의 등록 몸통 — 계정 없음·고가네·우주대행.
    시작 커밋에서도 이 함수 그대로 돌려 정답지를 만들었다(`setenv`·`delenv`만 바꿔 끼워서)."""
    for k in _ALL:
        delenv(k)
    for k, v in {**KEYS, **SHIP, "COUPANG_DELIVERY_COMPANY_CODE": "CJGLS", "COUPANG_IMAGE_SCREEN": "0"}.items():
        setenv(k, v)
        for pfx in ("COUPANG_GOGANE_", "COUPANG_WOOJOO_"):
            setenv(pfx + k[len("COUPANG_"):], v)
    out = {}
    for name, account in (("none", None), ("gogane", "gogane"), ("woojoo", "woojoo")):
        up = (CoupangUploader(overseas_purchased=True) if account is None else
              CoupangUploader(access_key="ak", secret_key="sk", vendor_id="A0001", account=account, overseas_purchased=True))
        posts = _stub(up)
        res = up.upload_product(dict(PRODUCT))
        assert res.get("success") and len(posts) == 1, res
        out[name] = posts[0]
    return json.loads(json.dumps(out, ensure_ascii=False, sort_keys=True))


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    """밖으로 나가는 길을 전부 막는다 — 소켓 연결·이름 풀이, 그리고 카테고리 경로 표 받기(따로 만든 업로더로 쿠팡을 부르는 백그라운드 스레드)."""
    def _blocked(*_a, **_k):
        raise OSError("network blocked in test")
    monkeypatch.setattr(socket.socket, "connect", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.setattr(socket, "getaddrinfo", _blocked)
    from src.uploaders import coupang_categories as cc
    monkeypatch.setattr(cc, "path_of", lambda code: "")


def _notices(body) -> dict:
    return {n["noticeCategoryDetailName"]: n["content"] for n in body["items"][0]["notices"]}


@pytest.fixture
def clean(monkeypatch):
    for k in list(os.environ):
        if k.startswith("COUPANG_"):
            monkeypatch.delenv(k, raising=False)
    for k in ("DATABASE_URL", "ADMIN_EMAILS", "ADMIN_USER_IDS", "FAMILY_EMAILS", "MARKET_CRED_ENC_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("COUPANG_IMAGE_SCREEN", "0")
    monkeypatch.setenv("COUPANG_DELIVERY_COMPANY_CODE", "CJGLS")
    return monkeypatch


@pytest.fixture
def store(clean, tmp_path):
    """파일 자격 저장소(임시 폴더) + 오너 서버 값이 깔린 환경 — 남의 셀러에겐 안 보여야 하는 값들."""
    from src.seller_console import market_credentials as mc
    clean.setattr(mc, "_DATA_DIR", str(tmp_path), raising=False)
    clean.setenv("SECRET_KEY", "unit-test-secret")
    for k, v in {**KEYS, **SHIP}.items():
        clean.setenv(k, "owner-" + v)
    mc._shared_cache.clear()
    with patch.object(mc, "_pg_links", return_value=None):
        yield mc
    mc._shared_cache.clear()


# ── 오너·공유: 값도 몸통도 그대로 ─────────────────────────────────────────────

def test_owner_request_body_is_identical_to_the_start_commit(clean):
    bodies = owner_bodies(clean.setenv, lambda k: clean.delenv(k, raising=False))
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    for name, body in bodies.items():                       # 판매 시작일은 「올린 날 0시」라 날마다 다르다 — 모양만 보고 맞춘다
        assert re.fullmatch(r"\d{4}-\d\d-\d\dT00:00:00", body["saleStartedAt"])
        golden[name]["saleStartedAt"] = body["saleStartedAt"]
    assert bodies == golden
    assert _notices(bodies["none"])["수입자"] == "고가네" and _notices(bodies["gogane"])["수입자"] == "고가네"
    assert _notices(bodies["woojoo"])["수입자"] == "우주대행"
    assert _notices(bodies["woojoo"])[NOTICE] == "TORRAS / 우주대행"


def test_owner_env_override_still_wins_and_owner_is_never_held(clean):
    assert CoupangUploader(account="woojoo").importer_hold() == "" and not CoupangUploader.importer_missing()
    clean.setenv(IMPORTER, "오너가 정한 상호")
    assert CoupangUploader(account="woojoo").importer_name == "오너가 정한 상호"


def test_shared_people_do_not_get_the_field_and_shipping_profile_is_unchanged(store):
    """오너·공유(서버 자격을 쓰는 사람)의 연동 화면엔 칸이 없다 — 계정 배송 프로필 칸 목록에도 안 낀다."""
    from src.auth.identity import OWNER_USER_ID
    assert IMPORTER not in store.COUPANG_SHIPPING_ENVS
    for sid in ("", "default", OWNER_USER_ID):
        assert IMPORTER not in [f["env"] for f in store.status(sid, "coupang")["fields"]]
    with pytest.raises(ValueError):
        store.save_account_profile(OWNER_USER_ID, "woojoo", {IMPORTER: "아무개"})


# ── 그 밖의 셀러: 자기 상호만, 없으면 보류 ────────────────────────────────────

@pytest.mark.parametrize("owner_override", ["", "오너가 정한 상호"])
def test_plain_seller_without_importer_is_held_and_nothing_is_sent(store, monkeypatch, owner_override):
    if owner_override:
        monkeypatch.setenv(IMPORTER, owner_override)            # 오너 서버의 덮어쓰기 값도 남에겐 안 보인다
    store.save("plain-1", "coupang", {**KEYS, **SHIP})
    with store.seller_market_env("plain-1", ["coupang"]):
        assert CoupangUploader.importer_missing()
        up = CoupangUploader(overseas_purchased=True)
        assert up.importer_name == ""
        posts = _stub(up)
        res = up.upload_product(dict(PRODUCT))
        assert res["success"] is False and res["held"] is True and posts == []
        assert res["error_code"] == "coupang_importer_missing" and res["action_url"] == CONNECT
        assert "수입자" in res["error"] and "마켓 연동" in res["error"] and "COUPANG_" not in res["error"]
        chk = up.precheck(dict(PRODUCT))
        assert chk["ok"] is False and res["error"] in chk["holds"] and posts == []
        # 계정 이름을 넘겨도(오너 계정 접두 값은 격리로 안 보인다) 오너 상호로 내려가지 않고, 아무것도 안 나간다
        acct = CoupangUploader(access_key="ak", secret_key="sk", vendor_id="A0001", account="woojoo")
        posts2 = _stub(acct)
        res2 = acct.upload_product(dict(PRODUCT))
        assert acct.importer_name == "" and acct.importer_hold() == res["error"]
        assert res2["success"] is False and res2["held"] is True and posts2 == []
        for owner_name in ("고가네", "우주대행", "오너가 정한 상호"):
            assert owner_name not in json.dumps([res, res2, chk["holds"]], ensure_ascii=False)


def test_plain_seller_with_importer_sends_their_own_name(store):
    store.save("plain-2", "coupang", {**KEYS, **SHIP, IMPORTER: "별빛상회"})
    with store.seller_market_env("plain-2", ["coupang"]):
        up = CoupangUploader(overseas_purchased=True)
        assert up.importer_name == "별빛상회" and up.importer_hold() == "" and not CoupangUploader.importer_missing()
        posts = _stub(up)
        res = up.upload_product(dict(PRODUCT))
    assert res.get("success") and len(posts) == 1, res
    n = _notices(posts[0])
    assert n["수입자"] == "별빛상회" and n[NOTICE] == "TORRAS / 별빛상회"
    sent = json.dumps(posts[0], ensure_ascii=False)
    assert "고가네" not in sent and "우주대행" not in sent and "owner-" not in sent


def test_prevalidation_holds_with_reason_and_connect_link(store):
    from src.seller_console.upload_dispatcher import UploadDispatcher
    item = {"title": "수행방패", "price": 9900, "images": ["/seller/static/icon-512.png"]}
    store.save("plain-3", "coupang", {**KEYS, **SHIP})
    with store.seller_market_env("plain-3", ["coupang"]):
        res = UploadDispatcher().prevalidate(dict(item), ["coupang"])[0]
    assert res.ok is False and res.hold is True and res.error_code == "coupang_importer_missing"
    assert res.action_url == CONNECT and "수입자" in res.message and "COUPANG_" not in res.message
    assert res.missing_envs == [IMPORTER]


def test_register_path_raises_held_without_calling_coupang(store):
    """등록 버튼 경로(`channel_sync.coupang_uploader.upload`) — 보류로 끝나고 쿠팡 호출 0."""
    from src.channel_sync import coupang_uploader as cu
    from src.channel_sync._channel_bridge import ChannelUploadError
    calls = []
    store.save("plain-4", "coupang", {**KEYS, **SHIP})
    with patch.object(CoupangUploader, "_api_request", lambda self, *a, **k: calls.append(a) or {"code": "SUCCESS"}):
        with store.seller_market_env("plain-4", ["coupang"]):
            with pytest.raises(ChannelUploadError) as ei:
                cu.upload({"title": "수행방패 휴대용 방패", "price": 24000, "price_krw": 24000, "currency": "KRW",
                           "sku": "617129397971", "images": ["https://img.example.invalid/1.jpg"],
                           "url": "https://item.taobao.com/item.htm?id=617129397971"})
    assert ei.value.held is True and ei.value.action_url == CONNECT and "수입자" in str(ei.value)
    assert not [c for c in calls if c and c[0] == "POST"]


# ── 연동 화면: 저장하고 다시 보인다(한국어·영어) ──────────────────────────────

@pytest.fixture
def client(store, monkeypatch):
    from src.order_webhook import app
    from src.seller_console import views
    app.config["TESTING"] = True
    monkeypatch.setattr(views, "_AUTH_ENABLED", True)
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = "u_launch_importer"
        s["user_email"] = "launch-importer@example.invalid"
    return c


def test_connect_form_saves_and_shows_the_importer_field(client, store):
    page = client.get("/seller/markets/connect")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert f'name="{IMPORTER}"' in html and "수입자 상호 (상품정보제공고시)" in html
    assert "owner-" not in html                                 # 오너 서버 값은 남의 화면에 없다

    r = client.post(CONNECT, json={"values": {IMPORTER: "  별빛상회  "}})
    assert r.status_code == 200 and r.get_json()["ok"] is True
    field = [f for f in r.get_json()["status"]["fields"] if f["env"] == IMPORTER][0]
    assert field["display"] == "별빛상회" and field["has_value"] and not field["from_global"] and not field["secret"]
    assert store.get("u_launch_importer", "coupang")[IMPORTER] == "별빛상회"
    assert 'value="별빛상회"' in client.get("/seller/markets/connect").get_data(as_text=True)

    client.set_cookie("kgp_lang", "en")
    en = client.get("/seller/markets/connect").get_data(as_text=True)
    assert "Importer business name (product information notice)" in en and "수입자 상호" not in en
    assert "It is sent as the “importer” in Coupang’s product information notice." in en
